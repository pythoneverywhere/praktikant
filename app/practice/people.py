"""Люди и реквизиты в документах: формат ФИО и инициалов, склонение, пол, проверка ИНН/ОГРН, название организации.

ФИО склоняются по правилам Петровича (pytrovich), должности — морфологическим словарём (pymorphy3).
Если библиотек нет, значения остаются как введены (документ заполнится, но без склонения).
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass
from functools import lru_cache

logger = logging.getLogger(__name__)

NBSP = "\u00a0"
INITIAL_RE = re.compile(r"^([А-ЯЁ])\.?$")
WORD_RE = re.compile(r"^[А-ЯЁ][а-яё]+(?:-[А-ЯЁ][а-яё]+)?$")
PATRONYMIC_SUFFIXES = ("оглы", "кызы", "улы", "кизи")


# ---------- ФИО ----------
@dataclass
class Person:
    surname: str = ""
    first: str = ""  # полное имя или пусто, если введены только инициалы
    middle: str = ""
    first_initial: str = ""
    middle_initial: str = ""

    @property
    def ok(self) -> bool:
        return bool(self.surname)

    def initials(self) -> str:
        parts = [f"{x}." for x in (self.first_initial, self.middle_initial) if x]
        return NBSP.join(parts)

    def surname_initials(self) -> str:
        """«Кузнецов А. А.» — для подписей «/…/» и строк «Руководитель практики …»."""
        ini = self.initials()
        return f"{self.surname}{NBSP}{ini}" if ini else self.surname

    def initials_surname(self) -> str:
        """«А. А. Кузнецов» — там, где бланк просит «И.О. Фамилия»."""
        ini = self.initials()
        return f"{ini}{NBSP}{self.surname}" if ini else self.surname

    def full(self) -> str:
        if self.first:
            return " ".join(x for x in (self.surname, self.first, self.middle) if x)
        return self.surname_initials()


def _split_initials(token: str) -> list[str]:
    """«А.А.» / «А.А» / «А.» → ['А', 'А']."""
    letters = re.findall(r"[А-ЯЁ](?=\.|$)", token)
    return letters if re.fullmatch(r"(?:[А-ЯЁ]\.?){1,2}", token) else []


def parse_person(raw: str) -> Person:
    """Разбирает «Фамилия Имя Отчество», «Фамилия И.О.», «И. О. Фамилия», «Фамилия»."""
    text = re.sub(r"\s+", " ", (raw or "").replace(NBSP, " ")).strip(" ,.;/")
    if not text:
        return Person()
    # «А.А.Кузнецов» → «А.А. Кузнецов»
    text = re.sub(r"([А-ЯЁ]\.)(?=[А-ЯЁ][а-яё])", r"\1 ", text)
    tokens = text.split(" ")
    initials: list[str] = []
    words: list[str] = []
    for tok in tokens:
        ini = _split_initials(tok)
        if ini and not WORD_RE.match(tok):
            initials.extend(ini)
        else:
            words.append(tok)
    p = Person()
    if initials:
        p.surname = " ".join(words)
        p.first_initial = initials[0]
        p.middle_initial = initials[1] if len(initials) > 1 else ""
        return p
    p.surname = words[0]
    if len(words) > 1:
        p.first = words[1]
        p.first_initial = words[1][0]
    if len(words) > 2:
        p.middle = " ".join(words[2:])
        p.middle_initial = words[2][0]
    return p


def person_problem(raw: str, *, need_full: bool = False) -> str:
    """Пусто, если похоже на ФИО; иначе — что не так (для сообщения пользователю)."""
    text = (raw or "").strip()
    if not text:
        return ""
    if re.search(r"[A-Za-z0-9@_]", text):
        return "только русские буквы, без цифр и латиницы"
    p = parse_person(text)
    surname_words = p.surname.split(" ")
    if not p.surname or not all(WORD_RE.match(w) for w in surname_words) or len(surname_words) > 2:
        return "фамилия с заглавной буквы, затем имя и отчество или инициалы"
    if need_full and not p.first:
        return "полностью: фамилия, имя и отчество"
    if not p.first_initial:
        return "добавьте инициалы: например, Петров П. П."
    return ""


def surname_suspicious(raw: str) -> bool:
    """«О.О. Начальник» — вместо фамилии обычное слово из словаря (не фамилия и не имя)."""
    morph = _morph()
    p = parse_person(raw)
    if not morph or not p.surname:
        return False
    for word in p.surname.split("-"):
        parses = morph.parse(word)
        if not any(x.is_known for x in parses):
            return False
        if any({"Surn", "Name", "Patr"} & set(x.tag.grammemes) for x in parses):
            return False
        if any("NOUN" in x.tag or "ADJF" in x.tag for x in parses if x.is_known):
            return True
    return False


# ---------- пол ----------
def gender_of(raw: str, explicit: str = "") -> str:
    """'m' / 'f' / '' — по явному выбору, отчеству, имени или фамилии."""
    if explicit in ("m", "f"):
        return explicit
    p = parse_person(raw)
    middle = p.middle.lower()
    if middle.endswith(("вич", "ич", "оглы", "улы")):
        return "m"
    if middle.endswith(("вна", "чна", "кызы", "кизи")):
        return "f"
    detector = _petrovich()[1]
    if detector and p.first:
        try:
            from pytrovich.enums import Gender

            g = detector.detect(firstname=p.first, middlename=p.middle or None)
            if g == Gender.MALE:
                return "m"
            if g == Gender.FEMALE:
                return "f"
        except Exception:  # noqa: BLE001
            pass
    s = p.surname.lower()
    if s.endswith(("ова", "ева", "ёва", "ина", "ына", "ская", "цкая", "ая")):
        return "f"
    if s.endswith(("ов", "ев", "ёв", "ин", "ын", "ский", "цкий", "ой", "ый")):
        return "m"
    return ""


# ---------- склонение ----------
@lru_cache(maxsize=1)
def _petrovich():
    try:
        from pytrovich.detector import PetrovichGenderDetector
        from pytrovich.maker import PetrovichDeclinationMaker

        return PetrovichDeclinationMaker(), PetrovichGenderDetector()
    except Exception as exc:  # noqa: BLE001
        logger.warning("pytrovich unavailable: %s", exc)
        return None, None


@lru_cache(maxsize=1)
def _morph():
    try:
        import pymorphy3

        return pymorphy3.MorphAnalyzer()
    except Exception as exc:  # noqa: BLE001
        logger.warning("pymorphy3 unavailable: %s", exc)
        return None


def person_genitive(raw: str, gender: str = "") -> Person:
    """ФИО в родительном падеже: «Маслов Анатолий Федорович» → «Маслова Анатолия Федоровича»."""
    p = parse_person(raw)
    maker = _petrovich()[0]
    if not p.ok or not maker:
        return p
    from pytrovich.enums import Case, Gender, NamePart

    g = gender or gender_of(raw)
    pg = Gender.FEMALE if g == "f" else Gender.MALE

    def make(part, word: str) -> str:
        try:
            return "-".join(maker.make(part, pg, Case.GENITIVE, w) for w in word.split("-"))
        except Exception:  # noqa: BLE001
            return word

    out = Person(first_initial=p.first_initial, middle_initial=p.middle_initial)
    out.surname = " ".join(make(NamePart.LASTNAME, w) for w in p.surname.split(" "))
    out.first = make(NamePart.FIRSTNAME, p.first) if p.first else ""
    if p.middle:
        out.middle = p.middle if p.middle.lower().split()[-1] in PATRONYMIC_SUFFIXES else make(NamePart.MIDDLENAME, p.middle)
    return out


POSITION_ALIASES = {
    "гендир": "генеральный директор",
    "ген. директор": "генеральный директор",
    "ген.директор": "генеральный директор",
    "генеральный дир.": "генеральный директор",
    "ген директор": "генеральный директор",
    "дир.": "директор",
    "ип": "индивидуальный предприниматель",
    "и.п.": "индивидуальный предприниматель",
    "зам. директора": "заместитель директора",
    "зам. генерального директора": "заместитель генерального директора",
}
HEAD_WORDS = re.compile(
    r"директор|руководител|управляющ|президент|председател|предпринимател|начальник|заведующ|глава"
    r"|ректор|главный\s+врач|доверенност|управлени|учредител|владел",
    re.IGNORECASE,
)


def normalize_position(raw: str) -> str:
    text = re.sub(r"\s+", " ", (raw or "").strip())
    alias = POSITION_ALIASES.get(text.lower())
    if alias:
        text = alias
    return text[:1].upper() + text[1:] if text else ""


def position_problem(raw: str) -> str:
    text = normalize_position(raw)
    if text and not HEAD_WORDS.search(text):
        return ("договор от организации подписывает её руководитель (директор, генеральный директор, ИП) "
                "или сотрудник по доверенности — укажите его должность")
    return ""


def position_genitive(raw: str) -> str:
    """«Генеральный директор» → «генерального директора»; склоняем до первого существительного."""
    text = normalize_position(raw)
    morph = _morph()
    if not text or not morph:
        return text[:1].lower() + text[1:]
    out, noun_done = [], False
    for word in text.split(" "):
        if noun_done or not re.match(r"^[А-Яа-яЁё-]+$", word):
            out.append(word)
            continue
        parse = morph.parse(word)[0]
        inflected = parse.inflect({"gent"})
        res = inflected.word if inflected else word
        if word.isupper() and len(word) > 1:
            res = word  # аббревиатуры (ООО, ИП) не трогаем
        out.append(res)
        if "NOUN" in parse.tag:
            noun_done = True
    result = " ".join(out)
    return result[:1].lower() + result[1:]


# ---------- «прошёл (прошла)» и подобное ----------
_PAIR_RE = re.compile(r"\b([А-Яа-яЁё]{3,})\s?\(\s*([А-Яа-яЁё]{1,12})\s*\)")


def choose_gender_forms(text: str, gender: str) -> str:
    """«прошёл (прошла)» → «прошёл»/«прошла»; «ознакомлен(а)» → «ознакомлен»/«ознакомлена»."""
    if gender not in ("m", "f"):
        return text

    def repl(m: re.Match) -> str:
        word, alt = m.group(1), m.group(2)
        low_w, low_a = word.lower().replace("ё", "е"), alt.lower().replace("ё", "е")
        if low_a in ("ях", "ов", "ей", "и", "ы"):  # «организации (ях)» — не про пол
            return m.group(0)
        if len(alt) >= 3 and low_a[:2] == low_w[:2]:  # «прошёл (прошла)», «обучающийся (обучающаяся)»
            return word if gender == "m" else alt
        if low_a in ("а", "ка", "на"):  # «ознакомлен(а)», «студент(ка)»
            if gender == "m":
                return word
            if low_a == "а" and low_w.endswith("ел"):
                return word[:-2] + "ла"  # «прошел(а)» → «прошла»
            return word + alt
        return m.group(0)

    return _PAIR_RE.sub(repl, text)


# ---------- организация ----------
LEGAL_FORMS = r"ООО|АО|ПАО|ЗАО|ОАО|НАО|АНО|НКО|ГБУ|ГАУ|МБУ|МАУ|МКУ|ФГУП|ГУП|МУП|ФГБУ|ФГАУ|АНПОО|ЧУ|ТОО|ОДО"


def normalize_org_name(raw: str) -> str:
    """«ООО Ромашка» / «ООО "Ромашка"» → «ООО «Ромашка»»."""
    text = re.sub(r"\s+", " ", (raw or "").strip())
    if not text:
        return ""
    text = re.sub(r'"([^"]+)"', r"«\1»", text)
    m = re.match(rf"^({LEGAL_FORMS})\s+(?![«])(.+)$", text)
    if m:
        text = f"{m.group(1)} «{m.group(2).strip()}»"
    return text


def _check_digits(digits: str, weights: list[int]) -> int:
    return sum(int(d) * w for d, w in zip(digits, weights)) % 11 % 10


def inn_problem(raw: str) -> str:
    inn = re.sub(r"\s", "", raw or "")
    if not inn:
        return ""
    if not inn.isdigit() or len(inn) not in (10, 12):
        return "ИНН организации — 10 цифр (у ИП — 12)"
    if len(inn) == 10:
        ok = _check_digits(inn, [2, 4, 10, 3, 5, 9, 4, 6, 8]) == int(inn[9])
    else:
        ok = (_check_digits(inn, [7, 2, 4, 10, 3, 5, 9, 4, 6, 8]) == int(inn[10])
              and _check_digits(inn, [3, 7, 2, 4, 10, 3, 5, 9, 4, 6, 8]) == int(inn[11]))
    return "" if ok else "ИНН с ошибкой: не сходится контрольная цифра — сверьте с выпиской ЕГРЮЛ"


def ogrn_problem(raw: str) -> str:
    ogrn = re.sub(r"\s", "", raw or "")
    if not ogrn:
        return ""
    if not ogrn.isdigit() or len(ogrn) not in (13, 15):
        return "ОГРН — 13 цифр (ОГРНИП у ИП — 15)"
    if len(ogrn) == 13:
        ok = int(ogrn[:12]) % 11 % 10 == int(ogrn[12])
    else:
        ok = int(ogrn[:14]) % 13 % 10 == int(ogrn[14])
    return "" if ok else "ОГРН с ошибкой: не сходится контрольная цифра — сверьте с выпиской ЕГРЮЛ"
