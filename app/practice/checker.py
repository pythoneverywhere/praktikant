"""Проверка заполненных документов практики.

Сначала из каждого .docx извлекаются данные (ФИО, организация, сроки модулей, строки дневника),
затем обычным кодом сверяется согласованность между документами и с производственным календарём.
Смысловую проверку записей дневника (по желанию) делает ИИ — по замаскированному тексту.
"""

import logging
import re
from collections import Counter
from dataclasses import dataclass, field
from datetime import date, datetime

from app.practice import ai
from app.practice.calendar import MONTHS_GEN, hours_word, is_holiday, is_pre_holiday, working_days
from app.practice.catalog import module_of, specialties, specialty
from app.practice.docx_utils import DocxError, cell_text, full_text, iter_tables, load_docx, ptext, unique_cells, all_paragraphs
from app.practice.filler import BLANK_RE, FIO, SUPERVISOR_RE, detect_kind, modules_in
from app.practice.masking import Masker
from app.services.llm_client import LLMClient, LLMError

logger = logging.getLogger(__name__)

KIND_TITLES = {
    "attestation": "Аттестационный лист",
    "diary": "Дневник",
    "appendix": "Приложение к договору",
    "contract": "Договор",
    "characteristic": "Характеристика",
    "report": "Отчёт",
    "other": "Документ",
}
DATE_RE = re.compile(r"(\d{1,2})\.(\d{1,2})\.(\d{2,4})")
LONG_DATE_RE = re.compile(r"«\s*(\d{1,2})\s*»\s*([а-яё]+)\s*(\d{4})", re.IGNORECASE)
RANGE_RE = re.compile(
    r"(?:с\s*)?(\d{1,2}\.\d{1,2}\.\d{2,4})\s*(?:г\.?)?\s*(?:[-–—]|по)\s*(\d{1,2}\.\d{1,2}\.\d{2,4})", re.IGNORECASE
)
LONG_RANGE_RE = re.compile(
    r"с\s*«\s*(\d{1,2})\s*»\s*([а-яё]+)\s*(\d{4})\s*г?\.?\s*по\s*«\s*(\d{1,2})\s*»\s*([а-яё]+)\s*(\d{4})", re.IGNORECASE
)
HOURS_RE = re.compile(r"(\d{2,3})\s*час", re.IGNORECASE)
PK_RE = re.compile(r"ПК\s*(\d{1,2})\s*\.\s*(\d{1,2})")

FIELD_LABELS = {
    "student_fio": [rf"{FIO}\s*(?:студента|обучающегося|практиканта)"],
    "org_name": [
        r"Наименование\s+(?:предприятия|организации|профильной\s+организации|базы\s+практики)",
        r"в\s+организации\s*\(\s*ях\s*\)",
    ],
    "group": [r"\bгруппа"],
}
FIELD_TITLES = {"student_fio": "ФИО студента", "org_name": "организация", "group": "группа"}


@dataclass
class Issue:
    level: str  # error | warning | info (всё хорошо) | notice (служебное)
    doc: str
    message: str

    def as_dict(self) -> dict[str, str]:
        return {"level": self.level, "doc": self.doc, "message": self.message}


@dataclass
class DiaryRow:
    raw_date: str
    day: date | None
    hours: float | None
    text: str
    module: str | None = None


@dataclass
class Extracted:
    name: str
    kind: str
    title: str
    fields: dict[str, str] = field(default_factory=dict)
    periods: dict[str, tuple[date, date]] = field(default_factory=dict)
    hours: dict[str, int] = field(default_factory=dict)
    modules: list[str] = field(default_factory=list)
    pk: dict[str, str] = field(default_factory=dict)  # «ПК 1.1» → текст
    diary: list[DiaryRow] = field(default_factory=list)
    blanks: list[str] = field(default_factory=list)
    margins_mm: tuple[float, float, float, float] | None = None
    fonts: Counter = field(default_factory=Counter)


def parse_date(raw: str) -> date | None:
    m = DATE_RE.search(raw or "")
    if not m:
        return None
    d, mo, y = (int(x) for x in m.groups())
    if y < 100:
        y += 2000
    try:
        return date(y, mo, d)
    except ValueError:
        return None


def parse_long(day: str, month: str, year: str) -> date | None:
    month = month.lower()
    idx = next((i for i, name in enumerate(MONTHS_GEN) if month.startswith(name[:3])), None)
    if idx is None:
        return None
    try:
        return date(int(year), idx + 1, int(day))
    except ValueError:
        return None


def _clean_value(text: str) -> str:
    value = BLANK_RE.sub("", text).strip(" \t:/,.")
    value = re.split(r"\s{3,}|\t|/", value)[0].strip()
    return value


def extract(name: str, content: bytes) -> Extracted:
    doc = load_docx(content)
    text = full_text(doc)
    kind = detect_kind(text)
    ex = Extracted(name=name, kind=kind, title=f"{KIND_TITLES[kind]} ({name})", modules=modules_in(text))
    sec = doc.sections[0] if doc.sections else None
    if sec is not None and sec.left_margin is not None:
        ex.margins_mm = tuple(round(x.mm, 1) if x is not None else 0.0 for x in (sec.left_margin, sec.right_margin, sec.top_margin, sec.bottom_margin))

    for p in all_paragraphs(doc):
        t = ptext(p)
        for r in p.runs:
            if r.text.strip():
                ex.fonts[r.font.name or (doc.styles["Normal"].font.name or "")] += len(r.text)
        for key, labels in FIELD_LABELS.items():
            if key in ex.fields or t.strip().startswith("("):  # «(наименование организации)» — подсказка, не поле
                continue
            for label in labels:
                # Последнее вхождение подписи: «Курс, группа 3 курс, группа ИСП-31» → «ИСП-31».
                matches = list(re.finditer(rf"(?:{label})[\s:]*", t, re.IGNORECASE))
                m = re.match(r"(.*)$", t[matches[-1].end():]) if matches else None
                if m:
                    value = _clean_value(m.group(1))
                    if key == "group":
                        value = value.split(",")[0].strip()
                    if value and len(value) > 1:
                        ex.fields[key] = value
                    break
        # Сроки модулей: «по ПМ.01 …: 72 часа … с 30.03.2026 по 10.04.2026»
        codes = modules_in(t)
        if len(codes) == 1:
            _take_period(ex, codes[0], t)
        if kind == "attestation" and ex.modules:
            m = LONG_RANGE_RE.search(t)
            if m:
                s, e = parse_long(*m.groups()[:3]), parse_long(*m.groups()[3:])
                if s and e:
                    ex.periods.setdefault(ex.modules[0], (s, e))
            hm = re.search(r"в\s+объ[её]ме\s+(\d+)\s*час", t, re.IGNORECASE)
            if hm:
                ex.hours.setdefault(ex.modules[0], int(hm.group(1)))
        for m in PK_RE.finditer(t):
            code = f"ПК {int(m.group(1))}.{int(m.group(2))}"
            rest = t[m.end():].strip(" .:")[:200]
            if len(rest) > 3:  # в таблице код и текст ПК — в разных ячейках, их соберём ниже
                ex.pk.setdefault(code, rest)
        for m in BLANK_RE.finditer(t):
            before = t[: m.start()].strip(" \t:/")
            after = t[m.end():].strip()
            if before and not after.startswith("/") and not re.search(r"подпис|директор|м\.?\s?п", before, re.IGNORECASE):
                if not SUPERVISOR_RE.search(before):
                    ex.blanks.append(re.sub(r"\s+", " ", before)[-60:])

    for table in iter_tables(doc):
        rows = table.rows
        diary_cols = _diary_columns(table)
        if diary_cols:
            hdr, cols = diary_cols
            current: str | None = None
            for row in list(rows)[hdr + 1:]:
                cells = [cell_text(c) for c in unique_cells(row)]
                get = lambda k: cells[cols[k]] if k in cols and cols[k] < len(cells) else ""  # noqa: E731
                raw_date, raw_hours, work = get("date"), get("hours"), get("text")
                if not raw_date and not work:
                    continue
                codes = modules_in(work)
                if not raw_date and codes:
                    current = codes[0]
                    continue
                hours = None
                hm = re.search(r"\d+(?:[.,]\d+)?", raw_hours)
                if hm:
                    hours = float(hm.group(0).replace(",", "."))
                ex.diary.append(DiaryRow(raw_date=raw_date, day=parse_date(raw_date), hours=hours, text=work, module=current))
            continue
        for row in rows:
            cells = [cell_text(c) for c in unique_cells(row)]
            row_text = " ".join(cells)
            codes = modules_in(row_text)
            if len(codes) == 1:
                _take_period(ex, codes[0], row_text)
            if "фио обучающ" in row_text.lower() or "ф.и.о. обучающ" in row_text.lower():
                continue
            for c in cells:
                for m in PK_RE.finditer(c):
                    code = f"ПК {int(m.group(1))}.{int(m.group(2))}"
                    rest = " ".join(x for x in cells if x != c)[:200]
                    if not ex.pk.get(code):
                        ex.pk[code] = (c[m.end():].strip(" .:") or rest)[:200]
    return ex


def _take_period(ex: Extracted, code: str, text: str) -> None:
    m = RANGE_RE.search(text)
    if m:
        s, e = parse_date(m.group(1)), parse_date(m.group(2))
        if s and e:
            ex.periods.setdefault(code, (s, e))
    hm = HOURS_RE.search(text)
    if hm:
        ex.hours.setdefault(code, int(hm.group(1)))


def _diary_columns(table) -> tuple[int, dict[str, int]] | None:
    for idx, row in enumerate(table.rows[:3]):
        cells = [cell_text(c).lower() for c in unique_cells(row)]
        cols: dict[str, int] = {}
        for i, t in enumerate(cells):
            if "дата" in t and "date" not in cols:
                cols["date"] = i
            elif "час" in t and "hours" not in cols:
                cols["hours"] = i
            elif ("работ" in t or "содержание" in t or "выполн" in t) and "text" not in cols:
                cols["text"] = i
        if "date" in cols and "text" in cols:
            return idx, cols
    return None


def _norm(s: str) -> str:
    return re.sub(r"[^a-zа-яё0-9]", "", (s or "").lower().replace("ё", "е"))


def _fmt(d: date) -> str:
    return d.strftime("%d.%m.%Y")


def check_documents(
    files: list[tuple[str, bytes]],
    specialty_code: str = "",
    six_day_week: bool = False,
    use_ai: bool = False,
    client: LLMClient | None = None,
    known_names: list[str] | None = None,
) -> dict:
    issues: list[Issue] = []
    docs: list[Extracted] = []
    for name, content in files:
        try:
            docs.append(extract(name, content))
        except DocxError as exc:
            issues.append(Issue("error", name, f"Не удалось открыть: {exc}"))

    if not specialty_code:
        all_text_codes = {c for d in docs for c in d.modules}
        for code, spec in specialties().items():
            if all_text_codes and all(module_of(code, c) for c in all_text_codes):
                specialty_code = code
                break

    _check_consistency(docs, issues)
    periods, declared_hours = _check_periods(docs, issues)
    for d in docs:
        if d.kind == "diary":
            _check_diary(d, periods, declared_hours, six_day_week, issues)
        if d.kind == "attestation":
            _check_pk(d, specialty_code, issues)
        if d.blanks:
            uniq = list(dict.fromkeys(d.blanks))
            issues.append(Issue("warning", d.title, "Не заполнено: " + "; ".join(uniq[:12]) + ("…" if len(uniq) > 12 else "")))
        if d.kind == "report":
            _check_report_format(d, issues)

    ai_status = "off"
    if use_ai:
        ai_status = _ai_review(docs, specialty_code, client, known_names or [], issues)

    order = {"error": 0, "warning": 1, "info": 2, "notice": 3}
    issues.sort(key=lambda i: order.get(i.level, 3))
    return {
        "documents": [
            {
                "name": d.name,
                "kind": d.kind,
                "title": KIND_TITLES[d.kind],
                "modules": d.modules,
                "diaryRows": len(d.diary),
            }
            for d in docs
        ],
        "specialty": specialty_code,
        "issues": [i.as_dict() for i in issues],
        "summary": {lvl: sum(1 for i in issues if i.level == lvl) for lvl in ("error", "warning", "info")},
        "ai": ai_status,
    }


def _check_consistency(docs: list[Extracted], issues: list[Issue]) -> None:
    for key in ("student_fio", "org_name", "group"):
        values = {}
        for d in docs:
            v = d.fields.get(key)
            if v:
                values.setdefault(_norm(v), []).append((d, v))
        if len(values) > 1:
            parts = [f"«{items[0][1]}» — {', '.join(x[0].title for x in items)}" for items in values.values()]
            issues.append(Issue("error", "Все документы", f"Разное значение поля «{FIELD_TITLES[key]}»: " + "; ".join(parts)))


def _check_periods(docs: list[Extracted], issues: list[Issue]) -> tuple[dict[str, tuple[date, date]], dict[str, int]]:
    periods: dict[str, tuple[date, date]] = {}
    hours: dict[str, int] = {}
    for code in sorted({c for d in docs for c in d.periods}):
        seen = {}
        for d in docs:
            if code in d.periods:
                seen.setdefault(d.periods[code], []).append(d.title)
        if len(seen) > 1:
            parts = [f"{_fmt(s)}–{_fmt(e)} ({', '.join(titles)})" for (s, e), titles in seen.items()]
            issues.append(Issue("error", "Все документы", f"{code}: сроки практики не совпадают: " + "; ".join(parts)))
        periods[code] = max(seen.items(), key=lambda kv: len(kv[1]))[0]
        s, e = periods[code]
        if e < s:
            issues.append(Issue("error", "Все документы", f"{code}: дата окончания раньше даты начала"))
    for code in sorted({c for d in docs for c in d.hours}):
        seen_h = {}
        for d in docs:
            if code in d.hours:
                seen_h.setdefault(d.hours[code], []).append(d.title)
        if len(seen_h) > 1:
            parts = [f"{h} ч ({', '.join(t)})" for h, t in seen_h.items()]
            issues.append(Issue("error", "Все документы", f"{code}: объём часов не совпадает: " + "; ".join(parts)))
        hours[code] = max(seen_h.items(), key=lambda kv: len(kv[1]))[0]
    return periods, hours


def _check_diary(d: Extracted, periods: dict, declared: dict, six_day_week: bool, issues: list[Issue]) -> None:
    if not d.diary:
        issues.append(Issue("warning", d.title, "Таблица дневника пустая"))
        return
    # Модуль строки: по заголовку «ПМ.0x» в таблице, иначе по попаданию даты в срок модуля.
    for row in d.diary:
        if row.module is None and row.day:
            row.module = next((c for c, (s, e) in periods.items() if s <= row.day <= e), None)
    dates = Counter(r.day for r in d.diary if r.day)
    for day, n in dates.items():
        if n > 1:
            issues.append(Issue("error", d.title, f"{_fmt(day)}: дата встречается {n} раза"))
    sat_warned = False
    for row in d.diary:
        if not row.day:
            issues.append(Issue("error", d.title, f"Не распознана дата «{row.raw_date or 'пусто'}» (запись: {row.text[:50]}…)"))
            continue
        if is_holiday(row.day):
            issues.append(Issue("error", d.title, f"{_fmt(row.day)} — праздничный нерабочий день"))
        elif row.day.weekday() == 6:
            issues.append(Issue("error", d.title, f"{_fmt(row.day)} — воскресенье"))
        elif row.day.weekday() == 5 and not six_day_week and not sat_warned:
            issues.append(Issue("warning", d.title, f"{_fmt(row.day)} — суббота. Если у вас шестидневка, отметьте это при проверке."))
            sat_warned = True
        if row.module and row.module in periods:
            s, e = periods[row.module]
            if not s <= row.day <= e:
                issues.append(Issue("error", d.title, f"{_fmt(row.day)}: дата вне срока {row.module} ({_fmt(s)}–{_fmt(e)})"))
        if row.hours is None:
            issues.append(Issue("warning", d.title, f"{_fmt(row.day)}: не указано количество часов"))
        elif row.hours > 8:
            issues.append(Issue("warning", d.title, f"{_fmt(row.day)}: {row.hours:g} ч — больше 8 часов в день"))
        elif row.hours >= 8 and is_pre_holiday(row.day, six_day_week):
            issues.append(Issue("warning", d.title, f"{_fmt(row.day)}: {row.hours:g} ч в предпраздничный день — по ст. 95 ТК он на час короче"))
        if len(row.text.strip()) < 10:
            issues.append(Issue("warning", d.title, f"{_fmt(row.day)}: пустая или слишком короткая запись о работе"))
    # Повторы считаем внутри модуля: вводный инструктаж и итоги в начале и конце каждого ПМ — норма.
    texts = Counter((r.module, _norm(r.text)) for r in d.diary if len(r.text.strip()) >= 10)
    repeated = [t for t, n in texts.items() if n > 2]
    if repeated:
        n = len(repeated)
        what = "одна запись повторяется" if n == 1 else f"{n} записи повторяются" if n < 5 else f"{n} записей повторяются"
        issues.append(Issue("warning", d.title, f"Одинаковые записи: {what} больше двух раз — проверяющие это замечают"))
    by_module: dict[str, float] = {}
    for row in d.diary:
        if row.module and row.hours:
            by_module[row.module] = by_module.get(row.module, 0) + row.hours
    for code, total in by_module.items():
        need = declared.get(code)
        if need and abs(total - need) > 0.01:
            issues.append(Issue("error", d.title, f"{code}: в дневнике {total:g} ч, а по документам {need} {hours_word(need)}"))
        elif need:
            issues.append(Issue("info", d.title, f"{code}: сумма часов сходится — {need} {hours_word(need)}"))
    for code, (s, e) in periods.items():
        if code not in by_module:
            continue
        have = {r.day for r in d.diary if r.module == code and r.day}
        missing = [day for day in working_days(s, e, six_day_week) if day not in have]
        if missing:
            shown = ", ".join(x.strftime("%d.%m") for x in missing[:10])
            issues.append(Issue("warning", d.title, f"{code}: нет записей за рабочие дни {shown}{'…' if len(missing) > 10 else ''}"))


def _check_pk(d: Extracted, specialty_code: str, issues: list[Issue]) -> None:
    if not d.modules or not specialty_code:
        return
    spec = specialty(specialty_code)
    if not spec or not spec["modules"]:
        return  # модулей этой специальности нет в справочнике — сверять не с чем
    module = module_of(specialty_code, d.modules[0])
    if not module:
        issues.append(Issue("warning", d.title, f"{d.modules[0]} нет в справочнике специальности {specialty_code}"))
        return
    expected = {x["code"]: x["name"] for x in module["pk"]}
    found = set(d.pk)
    missing = [c for c in expected if c not in found]
    extra = [c for c in found if c not in expected]
    if missing:
        issues.append(Issue("error", d.title, f"Нет компетенций {', '.join(missing)} (по ФГОС {specialty_code} для {module['code']})"))
    if extra:
        issues.append(Issue("error", d.title, f"Лишние компетенции {', '.join(sorted(extra))} — не относятся к {module['code']}"))
    for code in found & set(expected):
        if _norm(expected[code])[:25] not in _norm(d.pk[code]):
            issues.append(Issue("warning", d.title, f"{code}: формулировка отличается от ФГОС («{expected[code]}»)"))


def _check_report_format(d: Extracted, issues: list[Issue]) -> None:
    if d.margins_mm:
        left, right, top, bottom = d.margins_mm
        if abs(left - 30) > 2 or abs(right - 15) > 5 or abs(top - 20) > 2 or abs(bottom - 20) > 2:
            issues.append(
                Issue("warning", d.title, f"Поля {left:g}/{right:g}/{top:g}/{bottom:g} мм (лев/прав/верх/ниж); по ГОСТ 7.32 обычно 30/15/20/20")
            )
    if d.fonts:
        main_font = d.fonts.most_common(1)[0][0]
        if main_font and "times" not in main_font.lower():
            issues.append(Issue("warning", d.title, f"Основной шрифт «{main_font}» — обычно требуют Times New Roman"))


def _ai_review(docs: list[Extracted], specialty_code: str, client: LLMClient | None, known_names: list[str], issues: list[Issue]) -> str:
    if client is None or not client.enabled:
        issues.append(Issue("notice", "Проверка ИИ", "Смысловая проверка ИИ не подключена"))
        return "unavailable"
    masker = Masker()
    for d in docs:
        for v in d.fields.values():
            masker.add_known(v, "ДАННЫЕ")
    for n in known_names:
        masker.add_known(n, "ФИО")
    checked = 0
    try:
        for d in docs:
            if d.kind != "diary" or not d.diary:
                continue
            groups: dict[str, list[DiaryRow]] = {}
            for row in d.diary:
                groups.setdefault(row.module or "", []).append(row)
            for code, rows in groups.items():
                module = module_of(specialty_code, code) if code and specialty_code else None
                pk = module["pk"] if module else []
                title = f"{code} {module['name']}" if module else (code or "модуль не определён")
                found = ai.review_diary(client, masker, title, pk, [(r.raw_date, r.text) for r in rows])
                checked += len(rows)
                for item in found:
                    msg = f"{item['date']}: {item['problem']}" + (f" — {item['advice']}" if item["advice"] else "")
                    issues.append(Issue("warning", f"{d.title} · ИИ", msg))
    except LLMError as exc:
        logger.warning("AI review failed: %s", exc)
        issues.append(Issue("notice", "Проверка ИИ", "Смысловая проверка ИИ сейчас недоступна — остальные проверки выполнены. Попробуйте позже."))
        return "failed"
    if checked:
        issues.append(Issue("info", "Проверка ИИ", f"ИИ проверил {checked} записей дневника (персональные данные скрыты)"))
    return "done"
