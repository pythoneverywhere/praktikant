"""Маскировка персональных данных перед отправкой текста во внешний ИИ-сервис.

Любой текст для ИИ проходит через mask(): ФИО, телефоны, email, ИНН/СНИЛС/паспорт
и прочие длинные номера заменяются метками [ФИО_1], [ТЕЛЕФОН_1] …
Таблица соответствия остаётся на нашем сервере, обратно метки разворачивает unmask().
"""

import re
from dataclasses import dataclass, field

_CYR_UP = "А-ЯЁ"
_CYR = "а-яё"
SURNAME = rf"[{_CYR_UP}][{_CYR}]+(?:-[{_CYR_UP}][{_CYR}]+)?"
INITIALS = rf"[{_CYR_UP}]\.\s?(?:[{_CYR_UP}]\.)?"
PATRONYMIC = rf"[{_CYR_UP}][{_CYR}]+(?:вич|вна|вны|вне|вной|вича|вичу|вичем|ична|ичной|ичны|ичне|оглы|кызы)"

PATTERNS: list[tuple[str, re.Pattern]] = [
    ("EMAIL", re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")),
    ("ТЕЛЕФОН", re.compile(r"(?<!\d)(?:\+7|8)[\s(-]*\d{3}[\s)-]*\d{3}[\s-]*\d{2}[\s-]*\d{2}(?!\d)")),
    ("СНИЛС", re.compile(r"(?<!\d)\d{3}-\d{3}-\d{3}[\s-]\d{2}(?!\d)")),
    ("ПАСПОРТ", re.compile(r"(?<!\d)\d{2}\s?\d{2}\s?№?\s?\d{6}(?!\d)")),
    ("НОМЕР", re.compile(r"(?<![\d.])\d{10,}(?![\d.])")),
    # Фамилия Имя Отчество (по окончанию отчества), Фамилия И.О., И.О. Фамилия
    ("ФИО", re.compile(rf"\b{SURNAME}\s+[{_CYR_UP}][{_CYR}]+\s+{PATRONYMIC}\b")),
    ("ФИО", re.compile(rf"\b{SURNAME}\s+{INITIALS}(?![{_CYR}])")),
    ("ФИО", re.compile(rf"(?<![{_CYR_UP}{_CYR}]){INITIALS}\s?{SURNAME}\b")),
]


@dataclass
class Masker:
    """Одна маскировка на один запрос: одинаковые значения получают одинаковые метки."""

    known: dict[str, str] = field(default_factory=dict)  # значение → тип (ФИО, ОРГАНИЗАЦИЯ …)
    mapping: dict[str, str] = field(default_factory=dict)  # метка → исходное значение
    _by_value: dict[str, str] = field(default_factory=dict)
    _counters: dict[str, int] = field(default_factory=dict)

    def add_known(self, value: str, kind: str) -> None:
        """Известные значения из анкеты (ФИО студента, руководителей, название ИП и т. п.)."""
        value = (value or "").strip()
        if len(value) >= 3:
            self.known[value] = kind

    def _tag(self, value: str, kind: str) -> str:
        key = value.strip().lower()
        if key in self._by_value:
            return self._by_value[key]
        self._counters[kind] = self._counters.get(kind, 0) + 1
        tag = f"[{kind}_{self._counters[kind]}]"
        self._by_value[key] = tag
        self.mapping[tag] = value
        return tag

    def mask(self, text: str) -> str:
        if not text:
            return text
        for value in sorted(self.known, key=len, reverse=True):
            text = re.sub(re.escape(value), lambda m, k=self.known[value]: self._tag(m.group(0), k), text, flags=re.IGNORECASE)
        for kind, rx in PATTERNS:
            text = rx.sub(lambda m, k=kind: self._tag(m.group(0), k), text)
        return text

    def unmask(self, text: str) -> str:
        for tag, value in self.mapping.items():
            text = text.replace(tag, value)
        return text


PD_LEAK_RE = re.compile("|".join(f"(?:{rx.pattern})" for kind, rx in PATTERNS if kind != "НОМЕР"))


def looks_clean(text: str) -> bool:
    """Последняя проверка перед отправкой: в тексте не осталось очевидных персональных данных."""
    return not PD_LEAK_RE.search(text or "")
