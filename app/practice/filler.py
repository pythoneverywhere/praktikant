"""Автозаполнение бланков практики.

Движок не привязан к конкретному бланку: поля ищутся по смыслу подписей
(«ФИО студента ____», «Руководитель практики от предприятия ____ /____/»,
подписи-подсказки под линией «(наименование организации)», даты «с «  » по «  »»,
таблица дневника с колонками «Дата / Часы / Выполненные работы»).
Поэтому бланки другого колледжа с похожими подписями заполняются без доработок,
а что не распозналось, попадает в отчёт «осталось заполнить вручную».
"""

from __future__ import annotations

import logging
import re
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import date

from docx.document import Document as DocumentObject
from docx.oxml.ns import qn
from docx.text.paragraph import Paragraph

from app.practice.calendar import date_long, hours_word
from app.practice.catalog import normalize_module_code
from app.practice import people
from app.practice.docx_utils import (
    BLANK_RE,
    append_row_like,
    cell_text,
    containers,
    delete_paragraph,
    delete_row,
    first_run_rpr,
    full_text,
    horizontal_line_shapes,
    is_blank_line,
    iter_tables,
    load_docx,
    ptext,
    replace_span,
    save_docx,
    set_cell_text,
    unique_cells,
)

logger = logging.getLogger(__name__)

FIO = r"Ф\.?\s?И\.?\s?О\.?"
SUPERVISOR_RE = re.compile(r"замечани|уровень\s+освоения|характеристик|освоить\s+вид|оценк|освоена|балл", re.IGNORECASE)
MODULE_RE = re.compile(r"П\s?М\s?\.?\s?0?(\d{1,2})(?!\d)")


@dataclass
class DiaryEntry:
    day: date
    hours: int
    text: str


@dataclass
class ModuleData:
    code: str
    name: str
    start: date
    end: date
    hours: int
    entries: list[DiaryEntry] = field(default_factory=list)


@dataclass
class FillData:
    student_fio: str = ""
    course: str = ""
    group: str = ""
    specialty_code: str = ""
    specialty_name: str = ""
    practice_kind: str = "производственной"
    org_name: str = ""
    org_address: str = ""
    org_inn: str = ""
    org_ogrn: str = ""
    org_phone: str = ""
    org_email: str = ""
    org_head_position: str = ""
    org_head_name: str = ""
    # Для договора «в лице …» — родительный падеж; пусто = как в именительном.
    org_head_position_gen: str = ""
    org_head_name_gen: str = ""
    org_basis: str = ""
    org_premises: str = ""
    org_supervisor_fio: str = ""
    org_supervisor_position: str = ""
    college_supervisor_fio: str = ""
    contract_date: date | None = None
    contract_number: str = ""
    student_gender: str = ""  # m / f / "" — определить по ФИО
    modules: list[ModuleData] = field(default_factory=list)

    @property
    def gender(self) -> str:
        return people.gender_of(self.student_fio, self.student_gender)

    def value(self, key: str) -> str:
        """Значение поля в том виде, в каком его пишут в документе (формат имён и падежи единые для всего комплекта)."""
        if key == "course_group":
            # Подпись «Курс, группа» уже есть в бланке: «3, ИСП-31», а не «3 курс, группа ИСП-31».
            return ", ".join(x for x in (self.course, self.group) if x)
        if key == "specialty_full":
            return f"{self.specialty_code} {self.specialty_name}".strip()
        if key == "org_premises":
            if self.org_premises:
                return self.org_premises
            return f"помещения по адресу: {self.org_address}" if self.org_address else ""
        if key == "student_fio":
            return people.parse_person(self.student_fio).full() if self.student_fio else ""
        if key == "student_fio_gen":
            return people.person_genitive(self.student_fio, self.gender).full() if self.student_fio else ""
        if key in ("org_supervisor_fio", "college_supervisor_fio", "org_head_name"):
            raw = getattr(self, key)
            return people.parse_person(raw).surname_initials() if raw else ""
        if key == "org_head_position":
            return people.normalize_position(self.org_head_position)
        if key == "org_head_position_gen":
            return self.org_head_position_gen.strip() or people.position_genitive(self.org_head_position)
        if key == "org_head_name_gen":
            if self.org_head_name_gen.strip():  # склонение вписано вручную — только приводим формат инициалов
                return people.parse_person(self.org_head_name_gen).initials_surname()
            return people.person_genitive(self.org_head_name).initials_surname() if self.org_head_name else ""
        if key == "org_name":
            return people.normalize_org_name(self.org_name)
        return str(getattr(self, key, "") or "").strip()

    def module(self, code: str) -> ModuleData | None:
        norm = normalize_module_code(code)
        return next((m for m in self.modules if normalize_module_code(m.code) == norm), None)


@dataclass
class DocResult:
    name: str
    content: bytes | None
    filled: list[str] = field(default_factory=list)
    left_blank: list[str] = field(default_factory=list)
    for_supervisor: list[str] = field(default_factory=list)
    ai_filled: list[str] = field(default_factory=list)
    ai_note: str = ""
    skipped_reason: str = ""


# (подпись, поле, режим): "line" — значение вместо подчёркиваний сразу после подписи;
# "slash" — только имя между косыми «____ /____/» (подпись остаётся пустой);
# "append" — дописать после подписи, если за ней только пробелы/табуляция.
LABEL_RULES: list[tuple[str, str, str]] = [
    (rf"{FIO}\s*(?:студента|обучающегося|практиканта)", "student_fio", "line"),
    (r"(?:практики|характеристика\s+на|на)\s+(?:студента|обучающегося)", "student_fio_gen", "line"),
    (r"\bСтудент(?:ка|\s*\(ка\))?", "student_fio", "line"),
    (r"Курс\s*,\s*группа", "course_group", "line"),
    (r"\bКурс", "course", "line"),
    (r"\bгруппа", "group", "line"),
    (r"Специальность|Направление\s+подготовки", "specialty_full", "line"),
    (
        r"Наименование\s+(?:предприятия|организации|профильной\s+организации|базы\s+практики)"
        r"|Место\s+(?:прохождения\s+)?практики|База\s+практики",
        "org_name",
        "line",
    ),
    (r"в\s+организации\s*(?:\(\s*ях\s*\))?", "org_name", "append"),
    (
        r"Руководитель\s+практики\s+от\s+(?:колледжа|образовательной\s+организации|учебного\s+заведения"
        r"|техникума|вуза|университета|ОО)",
        "college_supervisor_fio",
        "slash|line",
    ),
    (
        r"Руководитель\s+практики\s+от\s+(?:предприятия|организации|профильной\s+организации)(?:\s*/\s*организации)?",
        "org_supervisor_fio",
        "slash|line",
    ),
    (r"Подпись\s+руководителя\s+практики\s+от\s+(?:предприятия|организации|профильной\s+организации)", "org_supervisor_fio", "slash"),
    (r"действующего\s+на\s+основании", "org_basis", "line"),
    (r"Перечень\s+помещений[^_]*?", "org_premises", "line"),
]

# Подсказки под линией: «(наименование организации)» — значение идёт на линию над ней.
CAPTION_RULES: list[tuple[str, str]] = [
    (r"наименование\s+(?:предприятия|организации|профильной)", "org_name"),
    (r"должность\s+руководителя", "org_head_position_gen"),
    (rf"(?:И\.?\s?О\.?\s*Фамилия|{FIO}|фамилия,?\s*имя,?\s*отчество)\s+руководителя", "org_head_name_gen"),
    (rf"(?:{FIO}|фамилия,?\s*имя,?\s*отчество)\s+(?:студента|обучающегося)", "student_fio"),
]

DATE_RANGE_RE = re.compile(r"(\d{2}\.\d{2}\.\d{4})\s*[-–—]\s*(\d{2}\.\d{2}\.\d{4})")
SPAN_RE = re.compile(r"с\s*(\d{2}\.\d{2}\.\d{4})\s*(?:г\.?)?\s*по\s*(\d{2}\.\d{2}\.\d{4})")
BLANK_PERIOD_RE = re.compile(
    r"с\s*«[\s_]*»[\s_\t]*(?:\d{4})?\s*(?:г\.?)?\s*по\s*«[\s_]*»[\s_\t]*(?:\d{4})?\s*(?:г\.?)?"
)
CONTRACT_DATE_RE = re.compile(r"«\s*_+\s*»\s*_{3,}\s*(?:\d{4})?\s*(?:г\.?)?")
APPENDIX_DATE_RE = re.compile(r"от\s*_{3,}\s*(?:\d{4})?\s*(?:г\.?)?")
NUMBER_RE = re.compile(r"№\s*_{3,}")
PEOPLE_COUNT_RE = re.compile(r"_{2,}(?=\s*человек)")
HOURS_PAREN_RE = re.compile(r"\(\s*\d+\s*час\w*\s*\)")
HOURS_DASH_RE = re.compile(r"([–—-]\s*)\d+\s*час\w*")
VOLUME_RE = re.compile(r"(в\s+объ[её]ме\s+)\d+\s*час\w*")
# Необязательные пункты договора «2.2.15 ____ (иные обязанности …)» — удаляем целиком, пустая линия в договоре недопустима.
OPTIONAL_CLAUSE_RE = re.compile(r"^\s*\d+(?:\.\d+)+\.?\s*_{3,}\s*\(\s*иные\b[^)]*\)\s*\.?\s*$", re.IGNORECASE)


def keep_rows_together(rows) -> None:
    """Последние строки таблицы не отрываются друг от друга и от подписи под таблицей (нет страницы с одной строкой)."""
    for row in rows:
        tr_pr = row._tr.get_or_add_trPr()
        if tr_pr.find(qn("w:cantSplit")) is None:
            tr_pr.append(tr_pr.makeelement(qn("w:cantSplit"), {}))
        for cell in row.cells:
            for p in cell.paragraphs:
                p.paragraph_format.keep_with_next = True


def modules_in(text: str) -> list[str]:
    seen: list[str] = []
    for m in MODULE_RE.finditer(text):
        code = f"ПМ.{int(m.group(1)):02d}"
        if code not in seen:
            seen.append(code)
    return seen


def detect_kind(text: str) -> str:
    head = text[:600].lower()
    if "аттестационный лист" in head:
        return "attestation"
    if "дневник" in head:
        return "diary"
    if "приложение" in head[:200]:
        return "appendix"
    if "договор" in head:
        return "contract"
    if "характеристика" in head:
        return "characteristic"
    if "отчет" in head or "отчёт" in head:
        return "report"
    return "other"


class Filler:
    def __init__(self, doc: DocumentObject, data: FillData) -> None:
        self.doc = doc
        self.data = data
        self.filled: list[str] = []
        self.cleanup_after: list = []  # элементы абзацев (держим ссылки: id() у lxml-прокси нестабилен)
        self.text = full_text(doc)
        self.kind = detect_kind(self.text)
        codes = modules_in(self.text)
        # Документ по одному модулю (аттестационный лист): даты и часы берём этого модуля.
        self.single_module = data.module(codes[0]) if len(codes) == 1 else None
        if self.kind == "attestation" and codes:
            self.single_module = data.module(codes[0])

    def note(self, what: str) -> None:
        if what not in self.filled:
            self.filled.append(what)

    # ---------- абзацы ----------
    def _apply_regex(self, p: Paragraph, regex: re.Pattern, make: Callable[[re.Match], str | None], label: str, underline: bool = False) -> bool:
        changed = False
        for _ in range(10):
            text = ptext(p)
            m = regex.search(text)
            if not m:
                break
            value = make(m)
            if value is None:
                break
            replace_span(p, m.start(), m.end(), value, underline=False)
            changed = True
            self.note(label)
        return changed

    def fill_labels(self, p: Paragraph) -> None:
        for _ in range(12):
            text = ptext(p)
            if "_" not in text and not re.search(r"организации\s*(?:\(\s*ях\s*\))?\s*$", text):
                return
            if not self._fill_one_label(p, text):
                return

    def _fill_one_label(self, p: Paragraph, text: str) -> bool:
        for label_re, key, modes in LABEL_RULES:
            value = self.data.value(key)
            if not value:
                continue
            for mode in modes.split("|"):
                if mode == "slash":
                    rx = rf"(?:{label_re})[\s:]*_{{3,}}\s*/\s*(?P<blank>_{{3,}}|{FIO}[^/\n]*?|Ф\.\s?И\.\s?О\.[^/\n]*?)\s*(?=/|$)"
                elif mode == "line":
                    # Не трогаем линию подписи перед «/ФИО/».
                    rx = rf"(?:{label_re})[\s:]*(?P<blank>_{{3,}})(?![_\s]*/)"
                else:
                    rx = rf"(?:{label_re})(?P<blank>[ \t]*)$"
                m = re.search(rx, text, re.IGNORECASE)
                if not m:
                    continue
                start, end = m.span("blank")
                if key == "org_premises" or (key == "org_name" and mode == "append"):
                    self.cleanup_after.append(p._element)  # пустые линии под заполненным полем удалим
                if key == "org_premises":
                    while start > 0 and text[start - 1].isspace():
                        start -= 1
                    value = ": " + value + ("" if value.endswith(".") else ".")
                elif mode != "slash" and start > 0 and not text[start - 1].isspace():
                    value = " " + value
                replace_span(p, start, end, value, underline=False)
                self.note(key)
                return True
        return False

    def fill_patterns(self, p: Paragraph) -> None:
        d = self.data
        text = ptext(p)
        if d.contract_date and "«" in text:
            self._apply_regex(p, CONTRACT_DATE_RE, lambda m: date_long(d.contract_date), "contract_date")
        if d.contract_date and "договор" in text.lower():
            self._apply_regex(p, APPENDIX_DATE_RE, lambda m: f"от {d.contract_date:%d.%m.%Y} г.", "contract_date")
        if d.contract_number and "договор" in text.lower():
            self._apply_regex(p, NUMBER_RE, lambda m: f"№ {d.contract_number}", "contract_number")
        self._apply_regex(p, PEOPLE_COUNT_RE, lambda m: "1", "people_count")
        mod = self.single_module
        if mod:
            self._apply_regex(
                p, BLANK_PERIOD_RE, lambda m: f"с {date_long(mod.start)} по {date_long(mod.end)}", f"{mod.code}: даты"
            )
            self._apply_regex(p, VOLUME_RE, lambda m: f"{m.group(1)}{mod.hours} {hours_word(mod.hours)}", f"{mod.code}: часы")

    def update_periods(self, paragraphs: list[Paragraph], row_text: str | None = None) -> None:
        """Обновляет уже вписанные в бланк сроки модуля («с 30.03.2026 по 10.04.2026», «(72 часа)»)."""
        codes = modules_in(row_text if row_text is not None else " ".join(ptext(p) for p in paragraphs))
        if len(codes) != 1:
            return
        mod = self.data.module(codes[0])
        if not mod:
            return
        s, e = f"{mod.start:%d.%m.%Y}", f"{mod.end:%d.%m.%Y}"
        hw = f"{mod.hours} {hours_word(mod.hours)}"
        for p in paragraphs:
            self._apply_once(p, SPAN_RE, f"с {s} по {e}", f"{mod.code}: даты")
            self._apply_once(p, DATE_RANGE_RE, f"{s}-{e}", f"{mod.code}: даты")
            self._apply_once(p, HOURS_PAREN_RE, f"({hw})", f"{mod.code}: часы")
            text = ptext(p)
            m = HOURS_DASH_RE.search(text)
            if m and "практик" in text.lower():
                replace_span(p, m.start(), m.end(), f"{m.group(1)}{hw}")

    def _apply_once(self, p: Paragraph, regex: re.Pattern, value: str, label: str) -> None:
        text = ptext(p)
        m = regex.search(text)
        if m and text[m.start():m.end()] != value:
            replace_span(p, m.start(), m.end(), value)
            self.note(label)

    def fill_captions(self, paragraphs: list[Paragraph]) -> None:
        jobs = []
        for idx, p in enumerate(paragraphs):
            text = ptext(p).strip().rstrip(",").strip()
            if not (text.startswith("(") and text.endswith(")") and len(text) < 140):
                continue
            key = next((k for rx, k in CAPTION_RULES if re.search(rx, text, re.IGNORECASE)), None)
            if not key or not self.data.value(key):
                continue
            group: list[Paragraph] = []
            k = idx - 1
            while k >= 0 and is_blank_line(ptext(paragraphs[k])):
                group.insert(0, paragraphs[k])
                k -= 1
            if k >= 0 and re.search(r"_{3,}\s*$", ptext(paragraphs[k])) and not ptext(paragraphs[k]).strip().startswith("("):
                group.insert(0, paragraphs[k])
            if group:
                jobs.append((key, group))
        for key, group in jobs:
            head, rest = group[0], group[1:]
            text = ptext(head)
            blanks = list(BLANK_RE.finditer(text))
            if not blanks:
                continue
            # Хвост из нескольких блоков подчёркиваний (разбитых runs) считаем одной линией.
            start = blanks[-1].start()
            for b in reversed(blanks[:-1]):
                if not text[b.end():start].strip():
                    start = b.start()
            replace_span(head, start, len(text.rstrip()), self.data.value(key), underline=False)
            for extra in rest:
                delete_paragraph(extra)
            self.note(key)

    # ---------- таблицы ----------
    def fill_requisites(self) -> None:
        d = self.data
        lines = [
            d.value("org_name"),
            f"Адрес: {d.org_address}" if d.org_address else "",
            f"ИНН {d.org_inn}" if d.org_inn else "",
            f"ОГРН {d.org_ogrn}" if d.org_ogrn else "",
            f"Тел.: {d.org_phone}" if d.org_phone else "",
            f"E-mail: {d.org_email}" if d.org_email else "",
            d.value("org_head_position"),
            f"________________ /{d.value('org_head_name')}/" if d.org_head_name else "",
        ]
        lines = [x for x in lines if x]
        if not lines:
            return
        for table in iter_tables(self.doc):
            for row in table.rows:
                for cell in unique_cells(row):
                    if not re.match(r"\s*(Профильная\s+организация|Организация|Предприятие)\s*:", cell_text(cell), re.IGNORECASE):
                        continue
                    queue = list(lines)
                    for p in list(cell.paragraphs):
                        text = ptext(p)
                        if not is_blank_line(text):
                            continue
                        if queue:
                            m = BLANK_RE.search(text)
                            replace_span(p, m.start(), len(text.rstrip()), queue.pop(0))
                        else:
                            delete_paragraph(p)  # линии, для которых нет данных, не оставляем
                    self.note("org_requisites")

    def fill_tables(self) -> None:
        for table in list(iter_tables(self.doc)):
            rows = table.rows
            if not rows:
                continue
            header_idx, cols = self._diary_header(table)
            if header_idx is not None:
                self.fill_diary(table, header_idx, cols)
                continue
            header = " ".join(cell_text(c) for c in unique_cells(rows[0])).lower()
            if "фио обучающ" in header or "ф.и.о. обучающ" in header:
                if len(rows) > 1 and self.data.student_fio:
                    cells = unique_cells(rows[1])
                    if len(cells) >= 2 and not cell_text(cells[-1]):
                        set_cell_text(cells[-1], self.data.value("student_fio"))
                        self.note("student_fio")
                        # Строки 2, 3… без ФИО не нужны — пустые строки в приложении к договору выглядят как недоделка.
                        for row in list(table.rows)[2:]:
                            rc = unique_cells(row)
                            if len(rc) >= 2 and not cell_text(rc[-1]):
                                delete_row(table, row)
                continue
            for row in rows:
                cells = unique_cells(row)
                row_text = " ".join(cell_text(c) for c in cells)
                if DATE_RANGE_RE.search(row_text) or SPAN_RE.search(row_text):
                    self.update_periods([p for c in cells for p in c.paragraphs], row_text)

    def _diary_header(self, table) -> tuple[int | None, dict[str, int]]:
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
        return None, {}

    def fill_diary(self, table, header_idx: int, cols: dict[str, int]) -> None:
        rows_out: list[tuple[str, str, str, bool]] = []
        many = len(self.data.modules) > 1
        for mod in self.data.modules:
            if not mod.entries:
                continue
            if many:
                rows_out.append(("", "", f"{mod.code} {mod.name}", True))
            for e in mod.entries:
                rows_out.append((e.day.strftime("%d.%m.%Y"), str(e.hours), e.text, False))
        if not rows_out:
            return
        header_cells = unique_cells(table.rows[header_idx])
        ref = first_run_rpr(header_cells[cols["text"]]) if cols["text"] < len(header_cells) else None
        data_rows = list(table.rows)[header_idx + 1:]
        free = [r for r in data_rows if not any(cell_text(c) for c in unique_cells(r))]
        if not free:
            return
        template_row = free[-1]
        while len(free) < len(rows_out):
            append_row_like(table, template_row)
            free.append(table.rows[-1])
        for row, (day, hours, text, bold) in zip(free, rows_out):
            cells = unique_cells(row)
            if cols["date"] < len(cells):
                set_cell_text(cells[cols["date"]], day, ref_rpr=ref, align="center")
            if "hours" in cols and cols["hours"] < len(cells):
                set_cell_text(cells[cols["hours"]], hours, ref_rpr=ref, align="center")
            if cols["text"] < len(cells):
                set_cell_text(cells[cols["text"]], text, bold=bold, ref_rpr=ref, align="left")
        for row in free[len(rows_out):]:
            delete_row(table, row)
        keep_rows_together(list(table.rows)[-3:])
        self.note("diary_entries")

    # ---------- итог ----------
    def leftovers(self) -> tuple[list[str], list[str]]:
        """(что не заполнилось из анкеты, что заполняет руководитель практики)."""
        result: list[str] = []
        supervisor: list[str] = []
        for group in containers(self.doc):
            for p in group:
                text = ptext(p)
                if is_blank_line(text):
                    continue  # строки-линии без подписи (продолжение поля, реквизиты) не перечисляем
                # Дата и номер договора — понятными словами, а не по соседнему тексту («г. Екатеринбург»).
                special = [(x.span(), "Дата договора — впишет колледж") for x in CONTRACT_DATE_RE.finditer(text)]
                if "договор" in text.lower():
                    special += [(x.span(), "Дата договора — впишет колледж") for x in APPENDIX_DATE_RE.finditer(text)]
                    special += [(x.span(), "Номер договора — впишет колледж") for x in NUMBER_RE.finditer(text)]
                for m in BLANK_RE.finditer(text):
                    named = next((label for (a, b), label in special if a <= m.start() < b), None)
                    if named:
                        if named not in result:
                            result.append(named)
                        continue
                    before = re.sub(r"_+", "", text[: m.start()]).strip(" \t:/«»")
                    after = text[m.end():].strip()
                    context = re.sub(r"\s+", " ", before)[-70:]
                    if re.search(r"подпис|директор|м\.?\s?п\.?$", context, re.IGNORECASE) or after.startswith("/"):
                        continue
                    if not context:
                        continue
                    item = f"…{context}" if len(before) > 70 else context
                    target = supervisor if SUPERVISOR_RE.search(before) else result
                    if item not in target:
                        target.append(item)
        return result[:25], supervisor[:25]

    def remove_blank_tails(self) -> None:
        """Пустые линии под заполненным полем (адрес помещений и т. п.) больше не нужны."""
        for group in containers(self.doc):
            removing = False
            for p in group:
                if any(p._element is el for el in self.cleanup_after):
                    removing = True
                    continue
                text = ptext(p)
                if removing and is_blank_line(text):
                    delete_paragraph(p)
                elif removing and not text.strip() and horizontal_line_shapes(p):
                    # Линии, нарисованные фигурами: убираем сами фигуры, пустую строку оставляем как отступ.
                    for shape in horizontal_line_shapes(p):
                        if shape.getparent() is not None:
                            shape.getparent().remove(shape)
                else:
                    removing = False

    # ---------- ИИ-разметка того, что не распознали правила ----------
    def slot_value(self, key: str) -> str:
        mod = self.single_module or (self.data.modules[0] if len(self.data.modules) == 1 else None)
        d = self.data
        if key == "contract_date":
            return date_long(d.contract_date) if d.contract_date else ""
        if key in ("practice_start", "practice_end", "practice_period", "practice_hours", "module_name"):
            if not mod:
                return ""
            return {
                "practice_start": date_long(mod.start),
                "practice_end": date_long(mod.end),
                "practice_period": f"с {date_long(mod.start)} по {date_long(mod.end)}",
                "practice_hours": f"{mod.hours} {hours_word(mod.hours)}",
                "module_name": f"{mod.code} {mod.name}",
            }[key]
        return d.value(key)

    def slots(self) -> list[Slot]:
        """Пустые линии с подписью, которые остались после правил (кроме подписей и полей руководителя)."""
        result: list[Slot] = []
        for group in containers(self.doc):
            prev_label = ""
            for p in group:
                text = ptext(p)
                if is_blank_line(text):
                    if prev_label:  # линия на следующей строке после подписи «Место практики:»
                        m = BLANK_RE.search(text)
                        result.append(Slot(len(result), p, m.start(), len(text.rstrip()), prev_label[-120:], ""))
                        prev_label = ""
                    continue
                prev_label = text.strip() if text.strip().endswith(":") and "_" not in text else ""
                for m in BLANK_RE.finditer(text):
                    before = re.sub(r"_+", "…", text[: m.start()]).strip()
                    after = re.sub(r"_+", "…", text[m.end():]).strip()
                    if not before.strip(" «»:/…") and not after.strip(" «»:/…()"):
                        continue
                    if re.search(r"подпис|м\.?\s?п\.?$", before, re.IGNORECASE) or after.startswith("/") or SUPERVISOR_RE.search(before):
                        continue
                    result.append(Slot(len(result), p, m.start(), m.end(), before[-120:], after[:80]))
        return result[:60]

    def fill_with_mapper(self, mapper: FieldMapper) -> list[str]:
        slots = self.slots()
        if not slots:
            return []
        mapping = mapper([{"id": s.id, "before": s.before, "after": s.after} for s in slots])
        done: list[str] = []
        # Справа налево внутри абзаца: замена не сдвигает ещё не обработанные позиции.
        for slot in sorted(slots, key=lambda s: (id(s.paragraph), -s.start)):
            key = mapping.get(slot.id)
            if key not in FIELD_DESCRIPTIONS:
                continue
            value = self.slot_value(key)
            if key == "practice_hours" and re.match(r"час", slot.after, re.IGNORECASE):
                value = value.split()[0]  # «Объём ___ часов» — в бланке слово уже есть
            if not value:
                continue
            text = ptext(slot.paragraph)
            if slot.end > len(text) or not BLANK_RE.fullmatch(text[slot.start:slot.end]):
                continue
            prefix = " " if slot.start > 0 and not text[slot.start - 1].isspace() and text[slot.start - 1] not in "«(" else ""
            replace_span(slot.paragraph, slot.start, slot.end, prefix + value, underline=False)
            label = slot.before.strip(" :«…")[-50:] or key
            done.append(f"{label} → {FIELD_DESCRIPTIONS[key]}")
            self.note(key)
        return done

    def choose_gender(self, p: Paragraph) -> None:
        """«прошёл (прошла)» → нужная форма по полу студента."""
        gender = self.data.gender
        if not gender:
            return
        text = ptext(p)
        matches = list(people._PAIR_RE.finditer(text))
        for m in reversed(matches):
            new = people.choose_gender_forms(m.group(0), gender)
            if new != m.group(0):
                replace_span(p, m.start(), m.end(), new)
                self.note("student_gender")

    def remove_optional_clauses(self, group: list[Paragraph]) -> None:
        for p in group:
            if OPTIONAL_CLAUSE_RE.match(ptext(p)):
                delete_paragraph(p)
                self.note("optional_clauses")

    def run(self) -> None:
        for group in containers(self.doc):
            self.remove_optional_clauses(group)
            for p in group:
                self.choose_gender(p)
        for group in containers(self.doc):
            self.fill_captions(group)
        for group in containers(self.doc):
            for p in group:
                self.fill_labels(p)
                self.fill_patterns(p)
        for p in self.doc.paragraphs:
            self.update_periods([p])
        self.remove_blank_tails()
        self.fill_requisites()
        self.fill_tables()


# Поля, которые ИИ может назначить пустой линии бланка (значения подставляет код, в ИИ они не уходят).
FIELD_DESCRIPTIONS: dict[str, str] = {
    "student_fio": "ФИО студента полностью",
    "student_fio_gen": "ФИО студента в родительном падеже («характеристика студента …»)",
    "course": "номер курса",
    "group": "учебная группа",
    "course_group": "курс и группа вместе",
    "specialty_full": "код и название специальности",
    "org_name": "название организации — места практики",
    "org_address": "адрес организации",
    "org_inn": "ИНН организации",
    "org_ogrn": "ОГРН организации",
    "org_phone": "телефон организации",
    "org_email": "e-mail организации",
    "org_head_position": "должность руководителя организации (именительный падеж)",
    "org_head_name": "И.О. Фамилия руководителя организации (именительный падеж)",
    "org_head_position_gen": "должность руководителя организации в родительном падеже («в лице …»)",
    "org_head_name_gen": "ФИО руководителя организации в родительном падеже («в лице …»)",
    "org_basis": "документ, на основании которого действует руководитель (Устав)",
    "org_premises": "адрес/помещения прохождения практики",
    "org_supervisor_fio": "руководитель практики от организации (ФИО)",
    "college_supervisor_fio": "руководитель практики от колледжа/вуза (ФИО)",
    "contract_date": "дата договора",
    "contract_number": "номер договора",
    "practice_start": "дата начала практики",
    "practice_end": "дата окончания практики",
    "practice_period": "срок практики «с … по …» целиком",
    "practice_hours": "объём практики в часах",
    "module_name": "код и название профессионального модуля",
}

# mapper получает [{"id", "before", "after"}] и возвращает {id: ключ поля из FIELD_DESCRIPTIONS}.
FieldMapper = Callable[[list[dict]], dict[int, str]]


@dataclass
class Slot:
    id: int
    paragraph: Paragraph
    start: int
    end: int
    before: str
    after: str


def fill_document(name: str, content: bytes, data: FillData, mapper: FieldMapper | None = None) -> DocResult:
    doc = load_docx(content)
    filler = Filler(doc, data)
    codes = modules_in(filler.text)
    if filler.kind == "attestation" and codes and not data.module(codes[0]):
        return DocResult(name=name, content=None, skipped_reason=f"{codes[0]} не выбран в анкете")
    filler.run()
    ai_filled: list[str] = []
    ai_note = ""
    if mapper is not None:
        try:
            ai_filled = filler.fill_with_mapper(mapper)
        except Exception as exc:  # noqa: BLE001 — сбой ИИ не должен ломать заполнение
            logger.warning("AI field mapping failed for %s: %s", name, exc)
            ai_note = "ИИ-разметка сейчас недоступна — нераспознанные поля остались пустыми"
    left, supervisor = filler.leftovers()
    return DocResult(
        name=name, content=save_docx(doc), filled=filler.filled, left_blank=left, for_supervisor=supervisor,
        ai_filled=ai_filled, ai_note=ai_note,
    )
