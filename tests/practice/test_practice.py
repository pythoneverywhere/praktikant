"""Тесты документов практики: календарь, маскировка, автозаполнение, проверка, API.

Запуск: .venv/bin/python -m pytest tests/practice -q
(нужны dev-зависимости: pytest, httpx; БД и ключ ИИ не нужны)
"""

import base64
import io
import json
import os
import zipfile
from datetime import date

import pytest

os.environ.setdefault("JWT_SECRET", "test-secret-" + "x" * 40)
os.environ["LLM_API_KEY"] = ""  # тесты не ходят во внешний ИИ

from app.practice.calendar import is_working_day, plan_module, working_days  # noqa: E402
from app.practice.catalog import college_files, module_of  # noqa: E402
from app.practice.checker import check_documents  # noqa: E402
from app.practice.filler import DiaryEntry, FillData, ModuleData, fill_document  # noqa: E402
from app.practice.masking import Masker, looks_clean  # noqa: E402


# ---------- календарь ----------
def test_holidays_2026():
    assert not is_working_day(date(2026, 5, 1))
    assert not is_working_day(date(2026, 5, 11))  # перенос с 9 мая (суббота)
    assert not is_working_day(date(2026, 1, 9))
    assert is_working_day(date(2026, 3, 30))
    assert not is_working_day(date(2026, 4, 4))
    assert is_working_day(date(2026, 4, 4), six_day_week=True)


def test_plan_distributes_hours_exactly():
    p = plan_module("ПМ.01", "x", date(2026, 3, 30), date(2026, 4, 10), 72)
    assert len(p.days) == 10
    assert sum(h for _, h in p.days) == 72
    assert max(h for _, h in p.days) == 8
    p3 = plan_module("ПМ.03", "x", date(2026, 4, 27), date(2026, 5, 8), 72)
    assert date(2026, 5, 1) not in [d for d, _ in p3.days]
    assert any("01.05" in w for w in p3.warnings)


def test_plan_warns_overload():
    p = plan_module("ПМ.01", "x", date(2026, 3, 30), date(2026, 4, 3), 72)
    assert any("лимита" in w for w in p.warnings)


def test_approx_year_flagged():
    p = plan_module("ПМ.01", "x", date(2027, 3, 1), date(2027, 3, 12), 72)
    assert any("приблизительный" in w for w in p.warnings)
    assert date(2027, 3, 8) not in working_days(date(2027, 3, 1), date(2027, 3, 12))


# ---------- маскировка ----------
def test_masking_roundtrip():
    m = Masker()
    m.add_known("ООО Ромашка", "ОРГ")
    text = "Иванов Иван Иванович, Петров П.П., А.А. Сидорова, +7 (900) 123-45-67, a.b@x.ru, ИНН 667012345678, ООО Ромашка"
    masked = m.mask(text)
    for leak in ("Иванов", "Петров", "Сидорова", "900", "a.b@x.ru", "667012345678", "Ромашка"):
        assert leak not in masked
    assert looks_clean(masked)
    assert m.unmask(masked) == text


def test_masking_keeps_work_text():
    m = Masker()
    text = "Разработка модуля авторизации на Python (ПК 2.2) 30.03.2026"
    assert m.mask(text) == text


# ---------- автозаполнение ----------
def sample_data() -> FillData:
    mods = []
    for code, s, e in [("ПМ.01", date(2026, 3, 30), date(2026, 4, 10)), ("ПМ.03", date(2026, 4, 27), date(2026, 5, 8))]:
        m = module_of("09.02.11", code)
        p = plan_module(code, m["name"], s, e, 72)
        mods.append(ModuleData(code, m["name"], s, e, 72, [DiaryEntry(d, h, f"Работы по {code}, день {i + 1}") for i, (d, h) in enumerate(p.days)]))
    return FillData(
        student_fio="Иванов Иван Иванович", course="3", group="ИСП-31", specialty_code="09.02.11",
        specialty_name="Разработка и управление программным обеспечением", org_name="ООО «Ромашка Софт»",
        org_address="г. Екатеринбург, ул. Ленина, 1", org_head_position="Генеральный директор", org_head_name="П.П. Петров",
        org_head_position_gen="генерального директора", org_head_name_gen="П.П. Петрова", org_basis="Устава",
        org_supervisor_fio="Сидоров С.С.", college_supervisor_fio="Кузнецова А.А.", contract_date=date(2026, 3, 20),
        contract_number="15", modules=mods,
    )


def docx_text(content: bytes) -> str:
    from app.practice.docx_utils import full_text, load_docx

    return full_text(load_docx(content))


def test_fill_library_set():
    data = sample_data()
    results = {name: fill_document(name, content, data) for name, content in college_files("kct")}
    assert results["attestation_pm02.docx"].content is None  # ПМ.02 не выбран
    att = docx_text(results["attestation_pm01.docx"].content)
    assert "ФИО студента Иванов Иван Иванович" in att
    assert "с «30» марта 2026 г. по «10» апреля 2026 г." in att
    assert "________________ /Сидоров С.С./" in att  # подпись пустая, имя в скобках
    assert not results["attestation_pm01.docx"].left_blank
    diary = docx_text(results["diary.docx"].content)
    assert "Ф.И.О. студента Иванов" in diary
    assert "01.05.2026" not in diary and "30.03.2026" in diary
    contract = docx_text(results["contract.docx"].content)
    assert "в лице генерального директора" in contract and "П.П. Петрова" in contract
    assert "«20» марта 2026 г." in contract
    appendix = docx_text(results["contract_appendix.docx"].content)
    assert "от 20.03.2026 г. № 15" in appendix and "1 человек" in appendix


def test_filled_set_passes_check_and_errors_found():
    data = sample_data()
    filled = []
    for name, content in college_files("kct"):
        r = fill_document(name, content, data)
        if r.content:
            filled.append((name, r.content))
    report = check_documents(filled)
    assert report["specialty"] == "09.02.11"
    assert report["summary"]["error"] == 0, report["issues"]

    # Портим дневник: праздник и лишние часы.
    from app.practice.docx_utils import load_docx, save_docx

    name, content = next(x for x in filled if x[0] == "diary.docx")
    doc = load_docx(content)
    table = doc.tables[1]
    table.rows[2].cells[0].text = "01.05.2026"
    table.rows[3].cells[1].text = "10"
    broken = [(n, save_docx(doc) if n == name else c) for n, c in filled]
    messages = " | ".join(i["message"] for i in check_documents(broken)["issues"] if i["level"] == "error")
    assert "праздничный" in messages
    assert "74 ч" in messages


# ---------- API ----------
@pytest.fixture
def client():
    from fastapi.testclient import TestClient

    from app.api.deps import current_user_id
    from app.main import app

    app.dependency_overrides[current_user_id] = lambda: 1
    yield TestClient(app, headers={"Origin": "http://testserver"})
    app.dependency_overrides.clear()


def test_api_catalog_plan_fill_check(client):
    cat = client.get("/api/practice/catalog").json()
    assert cat["specialties"][0]["code"] == "09.02.11" and cat["colleges"][0]["slug"] == "kct"

    plan = client.post(
        "/api/practice/plan",
        json={"specialty": "09.02.11", "modules": [{"code": "ПМ.01", "start": "2026-03-30", "end": "2026-04-10", "hours": 72}]},
    ).json()
    days = plan["modules"][0]["days"]
    assert sum(d["hours"] for d in days) == 72

    draft = client.post(
        "/api/practice/diary-draft",
        json={"specialty": "09.02.11", "module": {"code": "ПМ.01", "start": "2026-03-30", "end": "2026-04-10", "hours": 72,
                                                  "entries": [{"date": d["date"], "hours": d["hours"]} for d in days]}},
    ).json()
    assert draft["source"] == "template" and len(draft["entries"]) == len(days)

    form = {
        "college": "kct", "specialty": "09.02.11", "studentFio": "Иванов Иван Иванович", "course": "3", "group": "ИСП-31",
        "orgName": "ООО «Ромашка Софт»",
        "modules": [{"code": "ПМ.01", "start": "2026-03-30", "end": "2026-04-10", "hours": 72,
                     "entries": [{"date": d["date"], "hours": d["hours"], "text": t} for d, t in zip(days, draft["entries"])]}],
    }
    res = client.post("/api/practice/fill", data={"data": json.dumps(form, ensure_ascii=False)})
    assert res.status_code == 200, res.text
    body = res.json()
    zf = zipfile.ZipFile(io.BytesIO(base64.b64decode(body["zip"])))
    names = zf.namelist()
    assert "Дневник практики.docx" in names and "Аттестационный лист ПМ.01.docx" in names
    assert not any("ПМ.02" in n for n in names)

    files = [("files", (n, zf.read(n), "application/octet-stream")) for n in names]
    check = client.post("/api/practice/check", files=files, data={"specialty": "09.02.11"})
    assert check.status_code == 200, check.text
    assert check.json()["summary"]["error"] == 0, check.json()["issues"]


def test_api_rejects_non_docx(client):
    res = client.post("/api/practice/check", files=[("files", ("a.pdf", b"%PDF-1.4", "application/pdf"))])
    assert res.status_code == 400
    res = client.post("/api/practice/check", files=[("files", ("a.docx", b"not a zip", "application/octet-stream"))])
    assert res.status_code == 200 and res.json()["summary"]["error"] == 1
