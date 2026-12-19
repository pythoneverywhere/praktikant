"""Справочники: специальности (ПМ, ПК, ОК по ФГОС) и наборы бланков колледжей."""

import json
import re
from functools import lru_cache
from pathlib import Path
from typing import Any

BASE = Path(__file__).resolve().parent
TEMPLATES_DIR = BASE / "templates"
SLUG_RE = re.compile(r"^[a-z0-9_-]{1,40}$")


@lru_cache
def specialties() -> dict[str, Any]:
    return json.loads((BASE / "data" / "specialties.json").read_text(encoding="utf-8"))


def specialty(code: str) -> dict[str, Any] | None:
    return specialties().get(code)


def module_of(spec_code: str, module_code: str) -> dict[str, Any] | None:
    spec = specialty(spec_code)
    if not spec:
        return None
    norm = normalize_module_code(module_code)
    return next((m for m in spec["modules"] if normalize_module_code(m["code"]) == norm), None)


def normalize_module_code(code: str) -> str:
    """«ПМ.01», «ПМ 1», «пм01» → «ПМ.01»."""
    m = re.search(r"П\s*М\s*\.?\s*0?(\d{1,2})", code or "", re.IGNORECASE)
    return f"ПМ.{int(m.group(1)):02d}" if m else (code or "").strip()


@lru_cache
def colleges() -> dict[str, dict[str, Any]]:
    result: dict[str, dict[str, Any]] = {}
    for meta_path in sorted(TEMPLATES_DIR.glob("*/college.json")):
        slug = meta_path.parent.name
        if not SLUG_RE.match(slug):
            continue
        meta = json.loads(meta_path.read_text(encoding="utf-8"))
        meta["slug"] = slug
        result[slug] = meta
    return result


def college_files(slug: str) -> list[tuple[str, bytes]]:
    meta = colleges().get(slug)
    if not meta:
        return []
    folder = TEMPLATES_DIR / slug
    return [(doc["file"], (folder / doc["file"]).read_bytes()) for doc in meta["documents"]]


def public_catalog() -> dict[str, Any]:
    return {
        "specialties": [
            {
                "code": code,
                "name": spec["name"],
                "group": spec.get("group", ""),
                "modules": [{"code": m["code"], "name": m["name"], "pk": m["pk"]} for m in spec["modules"]],
            }
            for code, spec in specialties().items()
        ],
        "colleges": [
            {"slug": c["slug"], "name": c["name"], "specialties": c["specialties"], "documents": [d["title"] for d in c["documents"]]}
            for c in colleges().values()
        ],
    }
