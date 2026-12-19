"""Низкоуровневая работа с .docx: обход абзацев, замена текста с сохранением оформления, ячейки таблиц."""

import copy
import io
import re
import zipfile
from collections.abc import Iterator

from docx import Document
from docx.document import Document as DocumentObject
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.oxml.ns import qn
from docx.table import Table, _Cell
from docx.text.paragraph import Paragraph
from docx.text.run import Run

MAX_DOCX_BYTES = 5 * 1024 * 1024
MAX_UNPACKED_BYTES = 60 * 1024 * 1024
BLANK_RE = re.compile(r"_{3,}")


class DocxError(ValueError):
    pass


def load_docx(data: bytes) -> DocumentObject:
    """Открывает .docx из байтов с защитой от слишком больших и «zip-бомб» файлов."""
    if len(data) > MAX_DOCX_BYTES:
        raise DocxError("файл больше 5 МБ")
    if not data.startswith(b"PK"):
        raise DocxError("это не .docx (старый формат .doc не поддерживается — пересохраните файл в .docx)")
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as zf:
            if sum(info.file_size for info in zf.infolist()) > MAX_UNPACKED_BYTES:
                raise DocxError("файл слишком большой после распаковки")
            if "word/document.xml" not in zf.namelist():
                raise DocxError("это не документ Word")
        return Document(io.BytesIO(data))
    except DocxError:
        raise
    except Exception as exc:  # noqa: BLE001 — повреждённый архив, битый XML и т. п.
        raise DocxError("не удалось прочитать документ") from exc


def unpacked_size(data: bytes) -> int:
    """Размер .docx после распаковки (0, если это не zip) — для общего лимита на запрос."""
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as zf:
            return sum(info.file_size for info in zf.infolist())
    except Exception:  # noqa: BLE001
        return 0


def horizontal_line_shapes(p: Paragraph) -> list:
    """Нарисованные горизонтальные линии (фигуры высотой ~0), которыми в бланках чертят место для записи."""
    found = []
    for drawing in p._p.iter(qn("w:drawing")):
        extent = next(drawing.iter("{http://schemas.openxmlformats.org/drawingml/2006/wordprocessingDrawing}extent"), None)
        if extent is None:
            continue
        cx, cy = int(extent.get("cx", 0)), int(extent.get("cy", 0))
        if cx > 1_000_000 and cy < 20_000:
            # Фигура может быть обёрнута в mc:AlternateContent (с VML-копией) — удаляем обёртку целиком.
            node = drawing
            while node.getparent() is not None and node.getparent().tag != qn("w:p"):
                node = node.getparent()
            if not any(node is f for f in found):
                found.append(node)
    return found


def save_docx(doc: DocumentObject) -> bytes:
    buf = io.BytesIO()
    doc.save(buf)
    return buf.getvalue()


def unique_cells(row) -> list[_Cell]:
    cells, seen = [], set()
    for cell in row.cells:
        if id(cell._tc) in seen:
            continue
        seen.add(id(cell._tc))
        cells.append(cell)
    return cells


def iter_tables(doc: DocumentObject) -> Iterator[Table]:
    def walk(tables):
        for table in tables:
            yield table
            for row in table.rows:
                for cell in unique_cells(row):
                    yield from walk(cell.tables)

    yield from walk(doc.tables)


def containers(doc: DocumentObject) -> Iterator[list[Paragraph]]:
    """Списки абзацев по порядку: тело документа, затем каждая ячейка каждой таблицы."""
    yield list(doc.paragraphs)
    for table in iter_tables(doc):
        for row in table.rows:
            for cell in unique_cells(row):
                yield list(cell.paragraphs)


def all_paragraphs(doc: DocumentObject) -> Iterator[Paragraph]:
    for group in containers(doc):
        yield from group


def ptext(p: Paragraph) -> str:
    return "".join(r.text for r in p.runs)


def full_text(doc: DocumentObject) -> str:
    return "\n".join(ptext(p) for p in all_paragraphs(doc))


def is_blank_line(text: str) -> bool:
    """Строка только из подчёркиваний и пробелов."""
    return bool(BLANK_RE.search(text)) and not text.replace("_", "").strip()


def _clone_run_after(run: Run, paragraph: Paragraph, text: str) -> Run:
    new_r = copy.deepcopy(run._r)
    run._r.addnext(new_r)
    new_run = Run(new_r, paragraph)
    new_run.text = text
    return new_run


def replace_span(p: Paragraph, start: int, end: int, new_text: str, underline: bool | None = None) -> None:
    """Заменяет символы [start, end) текста абзаца (по runs) на new_text.

    Значение получает собственный run с оформлением того места, куда вставлено;
    underline=True — подчеркнуть значение (как вписанное «на линии»).
    """
    runs = p.runs
    if not runs:
        r = p.add_run(new_text)
        if underline is not None:
            r.underline = underline
        return
    spans, pos = [], 0
    for r in runs:
        spans.append((r, pos, pos + len(r.text)))
        pos += len(r.text)
    total = pos
    start, end = max(0, min(start, total)), max(0, min(end, total))

    first = next((i for i, (_, rs, re_) in enumerate(spans) if rs <= start < re_), None)
    if first is None:  # вставка в самый конец
        first = max((i for i, (r, _, _) in enumerate(spans) if r.text), default=len(spans) - 1)
    last = first
    if end > start:
        last = next((i for i, (_, rs, re_) in enumerate(spans) if rs < end <= re_), first)

    run_first, rs_first, _ = spans[first]
    run_last, rs_last, _ = spans[last]
    prefix = run_first.text[: start - rs_first]
    suffix = run_last.text[end - rs_last:] if end > start else run_first.text[start - rs_first:]

    run_first.text = prefix
    value_run = _clone_run_after(run_first, p, new_text)
    if underline is not None:
        value_run.underline = underline
    # Линию в бланке часто набирают крупнее текста — значение берёт размер шрифта подписи перед ним.
    if not prefix:
        label_run = next((r for r, _, _ in reversed(spans[:first]) if r.text.strip()), None)
        if label_run is not None and label_run.font.size and label_run.font.size != value_run.font.size:
            value_run.font.size = label_run.font.size
    for i in range(first + 1, last + 1):
        spans[i][0].text = ""
    if last == first:
        if suffix:
            _clone_run_after(value_run, p, suffix).underline = run_first.underline
    else:
        run_last.text = suffix


def delete_paragraph(p: Paragraph) -> None:
    el = p._element
    parent = el.getparent()
    if parent is not None:
        parent.remove(el)


def first_run_rpr(cell: _Cell):
    """Оформление первого непустого run ячейки (например, заголовка таблицы)."""
    for p in cell.paragraphs:
        for r in p.runs:
            if r.text.strip() and r._r.rPr is not None:
                return r._r.rPr
    return None


def set_cell_text(cell: _Cell, text: str, bold: bool = False, ref_rpr=None, align: str | None = None) -> None:
    """Текст ячейки. ref_rpr — взять оформление (шрифт, размер) у образца и обнулить отступы абзаца:
    пустые строки бланков часто наследуют стиль с жирным шрифтом и висячим отступом."""
    paragraphs = cell.paragraphs
    p = paragraphs[0]
    for extra in paragraphs[1:]:
        delete_paragraph(extra)
    for r in list(p.runs):
        r._r.getparent().remove(r._r)
    run = p.add_run(text)
    ppr = p._p.pPr
    mark_rpr = ppr.find(qn("w:rPr")) if ppr is not None else None
    if ref_rpr is not None:
        run._r.insert(0, copy.deepcopy(ref_rpr))
        pf = p.paragraph_format
        pf.left_indent = pf.first_line_indent = pf.right_indent = 0
        if align:
            pf.alignment = {"left": WD_ALIGN_PARAGRAPH.LEFT, "center": WD_ALIGN_PARAGRAPH.CENTER}[align]
    elif mark_rpr is not None:
        rpr = copy.deepcopy(mark_rpr)
        for child in list(rpr):
            if child.tag.endswith("}ins") or child.tag.endswith("}del"):
                rpr.remove(child)
        run._r.insert(0, rpr)
    run.bold = True if bold else (False if ref_rpr is not None else None)


def cell_text(cell: _Cell) -> str:
    return "\n".join(ptext(p) for p in cell.paragraphs).strip()


def append_row_like(table: Table, row) -> None:
    new_tr = copy.deepcopy(row._tr)
    table._tbl.append(new_tr)
    new_row = table.rows[-1]
    for cell in unique_cells(new_row):
        set_cell_text(cell, "")


def delete_row(table: Table, row) -> None:
    table._tbl.remove(row._tr)
