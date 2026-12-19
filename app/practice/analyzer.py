"""Анализ загруженных бланков: специальность, модули, ПК и сроки — чтобы заполнить анкету без справочника.

Нужен для колледжей и специальностей, которых нет в библиотеке: всё, что уже напечатано
в бланках (аттестационные листы с ПК, приложение к договору со сроками), берётся оттуда.
"""

import re
from collections import Counter

from app.practice.catalog import normalize_module_code, specialty
from app.practice.checker import extract
from app.practice.docx_utils import DocxError, full_text, load_docx

SPEC_RE = re.compile(r"(?<![\d.])(\d{2}\.\d{2}\.\d{2})(?![\d.])\s+([А-ЯЁ][^\n.;:()«»]{5,140})")
MODULE_NAME_RE = re.compile(r"П\s?М\s?\.?\s?0?(\d{1,2})(?!\d)\.?\s+([А-ЯЁ][^\n:;(]{5,160})")
PK_NUM_RE = re.compile(r"ПК\s*(\d{1,2})\s*\.\s*(\d{1,2})")


def _clean_name(text: str) -> str:
    text = re.split(r"\s[–—-]\s|\s{2,}|\t| производственн| учебн| преддипломн", text)[0]
    return text.strip(" .,:;")


def analyze_blanks(files: list[tuple[str, bytes]]) -> dict:
    spec_votes: Counter = Counter()
    spec_names: dict[str, str] = {}
    module_names: dict[str, Counter] = {}
    periods: dict[str, Counter] = {}
    hours: dict[str, Counter] = {}
    pk: dict[str, dict[str, str]] = {}
    documents = []
    errors = []
    for name, content in files:
        try:
            text = full_text(load_docx(content))
            ex = extract(name, content)
        except DocxError as exc:
            errors.append(f"{name}: {exc}")
            continue
        documents.append({"name": name, "kind": ex.kind, "modules": ex.modules})
        for m in SPEC_RE.finditer(text):
            code = m.group(1)
            spec_votes[code] += 1
            candidate = _clean_name(m.group(2))
            if len(candidate) > len(spec_names.get(code, "")):
                spec_names[code] = candidate
        for m in MODULE_NAME_RE.finditer(text):
            code = f"ПМ.{int(m.group(1)):02d}"
            candidate = _clean_name(m.group(2))
            if len(candidate) >= 5:
                module_names.setdefault(code, Counter())[candidate] += 1
        for code, period in ex.periods.items():
            periods.setdefault(code, Counter())[period] += 1
        for code, h in ex.hours.items():
            hours.setdefault(code, Counter())[h] += 1
        for pk_code, pk_text in ex.pk.items():
            m = PK_NUM_RE.search(pk_code)
            if not m:
                continue
            module_code = f"ПМ.{int(m.group(1)):02d}"
            current = pk.setdefault(module_code, {}).get(pk_code, "")
            clean = re.sub(r"\s+", " ", pk_text).strip(" .") + "."
            if len(clean) > len(current):
                pk[module_code][pk_code] = clean

    spec_code = spec_votes.most_common(1)[0][0] if spec_votes else ""
    catalog_spec = specialty(spec_code) if spec_code else None
    codes = sorted(set(module_names) | set(periods) | set(pk), key=lambda c: normalize_module_code(c))
    modules = []
    for code in codes:
        entry: dict = {"code": code}
        catalog_mod = next((m for m in catalog_spec["modules"] if m["code"] == code), None) if catalog_spec else None
        if catalog_mod:
            entry["name"], entry["pk"] = catalog_mod["name"], catalog_mod["pk"]
        else:
            entry["name"] = module_names[code].most_common(1)[0][0] if code in module_names else ""
            entry["pk"] = [{"code": c, "name": n} for c, n in sorted(pk.get(code, {}).items(), key=lambda kv: [int(x) for x in re.findall(r"\d+", kv[0])])]
        if code in periods:
            (s, e), _ = periods[code].most_common(1)[0]
            entry["start"], entry["end"] = s.isoformat(), e.isoformat()
        if code in hours:
            entry["hours"] = hours[code].most_common(1)[0][0]
        modules.append(entry)
    return {
        "specialty": {"code": spec_code, "name": catalog_spec["name"] if catalog_spec else spec_names.get(spec_code, "")} if spec_code else None,
        "inCatalog": bool(catalog_spec),
        "modules": modules,
        "documents": documents,
        "errors": errors,
    }
