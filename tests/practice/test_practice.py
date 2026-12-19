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

    return full_text(load_docx(content)).replace("\xa0", " ")


def test_fill_library_set():
    data = sample_data()
    results = {name: fill_document(name, content, data) for name, content in college_files("kct")}
    assert results["attestation_pm02.docx"].content is None  # ПМ.02 не выбран
    att = docx_text(results["attestation_pm01.docx"].content)
    assert "ФИО студента Иванов Иван Иванович" in att
    assert "с «30» марта 2026 г. по «10» апреля 2026 г." in att
    assert "________________ /Сидоров С. С./" in att  # подпись пустая, имя в скобках
    assert "/Кузнецова А. А./" in att  # единый формат инициалов
    assert "студента Иванова Ивана Ивановича" in att  # характеристика — родительный падеж
    assert "успешно прошёл производственную" in att and "(прошла)" not in att
    assert not results["attestation_pm01.docx"].left_blank
    diary = docx_text(results["diary.docx"].content)
    assert "Ф.И.О. студента Иванов" in diary
    assert "Курс, группа 3, ИСП-31" in diary  # без «3 курс, группа» после подписи «Курс, группа»
    assert "01.05.2026" not in diary and "30.03.2026" in diary
    contract = docx_text(results["contract.docx"].content)
    assert "в лице генерального директора" in contract and "П. П. Петрова" in contract
    assert "иные обязанности" not in contract and "иные права" not in contract  # пустые необязательные пункты удалены
    assert "/Петров П. П./" in contract
    assert "«20» марта 2026 г." in contract
    appendix = docx_text(results["contract_appendix.docx"].content)
    assert "от 20.03.2026 г. № 15" in appendix and "1 человек" in appendix
    assert "к настоящему Договору: помещения по адресу: г. Екатеринбург, ул. Ленина, 1." in appendix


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
    specs = {x["code"]: x for x in cat["specialties"]}
    assert specs["09.02.11"]["modules"] and cat["colleges"][0]["slug"] == "kct"
    assert specs["38.02.01"]["group"] == "Экономика и управление" and specs["38.02.01"]["modules"] == []
    # направления, с которыми не работаем
    assert not any(c[:2] in {"05", "14", "18", "20", "22", "24", "25", "26", "31", "32", "33", "34", "44", "49"} for c in specs)
    assert "40.02.02" not in specs and "40.02.04" not in specs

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


# ---------- свои бланки: разбор и ИИ-разметка ----------
def relabel_specialty(content: bytes, old: str = "09.02.11", new: str = "09.02.99") -> bytes:
    """Копия бланка с кодом специальности, которой нет в справочнике."""
    from app.practice.docx_utils import all_paragraphs, load_docx, save_docx

    doc = load_docx(content)
    for p in all_paragraphs(doc):
        for r in p.runs:
            if old in r.text:
                r.text = r.text.replace(old, new)
    return save_docx(doc)


def test_analyze_blanks_without_catalog():
    from app.practice.analyzer import analyze_blanks

    files = [(n, relabel_specialty(c)) for n, c in college_files("kct")]
    r = analyze_blanks(files)
    assert r["specialty"]["code"] == "09.02.99" and not r["inCatalog"]
    assert r["specialty"]["name"].startswith("Разработка и управление")
    mods = {m["code"]: m for m in r["modules"]}
    assert set(mods) == {"ПМ.01", "ПМ.02", "ПМ.03"}
    assert mods["ПМ.01"]["name"] == "Разработка, администрирование и защита баз данных"
    assert mods["ПМ.01"]["start"] == "2026-03-30" and mods["ПМ.01"]["hours"] == 72
    assert [p["code"] for p in mods["ПМ.03"]["pk"]] == [f"ПК 3.{i}" for i in range(1, 8)]


def foreign_blank() -> bytes:
    import docx

    from app.practice.docx_utils import save_docx

    d = docx.Document()
    for line in ["Обучающийся: ____________________", "Наставник от организации ____________________",
                 "Объём практики ______ часов", "Оценка __________", "Подпись наставника __________ М.П."]:
        d.add_paragraph(line)
    return save_docx(d)


def test_mapper_fills_unknown_labels_and_never_sees_values():
    data = sample_data()
    data.modules = data.modules[:1]
    seen = []

    def fake_mapper(slots):
        seen.extend(slots)
        by_label = {"Обучающийся:": "student_fio", "Наставник от организации": "org_supervisor_fio", "Объём практики": "practice_hours"}
        return {s["id"]: by_label.get(s["before"], "skip") for s in slots}

    r = fill_document("f.docx", foreign_blank(), data, fake_mapper)
    text = docx_text(r.content)
    assert "Обучающийся: Иванов Иван Иванович" in text
    assert "Наставник от организации Сидоров С. С." in text
    assert "Объём практики 72 часов" in text  # слово «часов» уже в бланке
    assert "Оценка __________" in text and "Подпись наставника __________" in text
    assert [s["before"] for s in seen] == ["Обучающийся:", "Наставник от организации", "Объём практики"]
    assert "Иванов" not in json.dumps(seen, ensure_ascii=False)


def test_mapper_failure_keeps_document():
    def broken(_slots):
        raise RuntimeError("network down")

    r = fill_document("f.docx", foreign_blank(), sample_data(), broken)
    assert r.content and "недоступна" in r.ai_note and "network" not in r.ai_note


def test_map_fields_uses_cache(monkeypatch):
    from app.practice import ai
    from app.practice.filler import FIELD_DESCRIPTIONS

    calls = []

    def fake_send(client, prompt, temperature, user_part):
        calls.append(user_part)
        return {"map": [{"id": 0, "field": "student_fio"}, {"id": 1, "field": "bogus"}]}

    monkeypatch.setattr(ai, "_send", fake_send)
    ai._FIELD_CACHE.clear()
    slots = [{"id": 0, "before": "Слушатель курсов:", "after": ""}, {"id": 1, "before": "Что-то ещё", "after": ""}]
    assert ai.map_fields(None, slots, FIELD_DESCRIPTIONS, []) == {0: "student_fio"}
    assert ai.map_fields(None, slots, FIELD_DESCRIPTIONS, []) == {0: "student_fio"}
    assert len(calls) == 1  # второй раз — из кеша, неизвестный ключ закеширован как skip


def test_custom_specialty_fill_via_api(client):
    files = [(n, relabel_specialty(c)) for n, c in college_files("kct")]
    analysis = client.post("/api/practice/analyze", files=[("files", (n, c, "application/octet-stream")) for n, c in files]).json()
    m1 = next(m for m in analysis["modules"] if m["code"] == "ПМ.01")
    module = {"code": "ПМ.01", "name": m1["name"], "pk": m1["pk"], "start": m1["start"], "end": m1["end"], "hours": m1["hours"]}
    spec = {"specialty": "09.02.99", "specialtyName": analysis["specialty"]["name"]}
    plan = client.post("/api/practice/plan", json={**spec, "modules": [module]}).json()
    days = plan["modules"][0]["days"]
    module["entries"] = [{**d, "text": "Работа с базой данных"} for d in days]
    form = {"college": "", **spec, "studentFio": "Иванов Иван Иванович", "modules": [module]}
    res = client.post("/api/practice/fill", data={"data": json.dumps(form, ensure_ascii=False)},
                      files=[("files", (n, c, "application/octet-stream")) for n, c in files])
    assert res.status_code == 200, res.text
    names = zipfile.ZipFile(io.BytesIO(base64.b64decode(res.json()["zip"]))).namelist()
    assert "diary.docx" in names and "attestation_pm01.docx" in names and "attestation_pm02.docx" not in names
    # без названия специальности не из справочника — понятная ошибка
    bad = client.post("/api/practice/plan", json={"specialty": "09.02.99", "modules": [module]})
    assert bad.status_code == 400


def test_catalog_specialty_without_modules_takes_them_from_blanks(client):
    module = {"code": "ПМ.02", "name": "Ведение бухгалтерского учёта источников формирования активов",
              "pk": [{"code": "ПК 2.1", "name": "Формировать бухгалтерские проводки"}],
              "start": "2026-03-30", "end": "2026-04-10", "hours": 72}
    res = client.post("/api/practice/plan", json={"specialty": "38.02.01", "modules": [module]})
    assert res.status_code == 200, res.text
    assert sum(d["hours"] for d in res.json()["modules"][0]["days"]) == 72
    nameless = {**module, "name": ""}
    assert client.post("/api/practice/plan", json={"specialty": "38.02.01", "modules": [nameless]}).status_code == 400


def test_ai_daily_budget_falls_back_to_templates(client, monkeypatch):
    from app.api import practice_routes as pr

    monkeypatch.setattr(pr, "llm", lambda s: type("C", (), {"enabled": True})())
    monkeypatch.setattr(pr.ai, "draft_diary", lambda *a, **k: (_ for _ in ()).throw(AssertionError("ИИ вызван сверх лимита")))
    monkeypatch.setattr(pr, "ai_budget_allows", lambda *a: False)
    body = {"specialty": "09.02.11", "module": {"code": "ПМ.01", "start": "2026-03-30", "end": "2026-03-31", "hours": 16,
            "entries": [{"date": "2026-03-30", "hours": 8}, {"date": "2026-03-31", "hours": 8}]}}
    res = client.post("/api/practice/diary-draft", json=body).json()
    assert res["source"] == "template" and "лимит" in res["note"].lower()
    check = client.post("/api/practice/check", files=[("files", ("a.docx", b"x", "application/octet-stream"))], data={"useAi": "true"})
    assert check.status_code == 429


def test_ai_budget_counts_per_ip_and_globally(monkeypatch):
    from app.api import practice_routes as pr
    from app.core.rate_limit import InMemoryRateLimiter

    monkeypatch.setattr(pr, "limiter", InMemoryRateLimiter())
    monkeypatch.setattr(pr, "get_client_ip", lambda r: "1.2.3.4")
    settings = type("S", (), {"practice_ai_daily_budget": 1000})()
    # разные аккаунты с одного IP упираются в лимит IP
    results = [pr.ai_budget_allows(uid, None, settings) for uid in range(pr.AI_IP_DAILY + 5)]
    assert results.count(True) == pr.AI_IP_DAILY
    monkeypatch.setattr(pr, "get_client_ip", lambda r: "5.6.7.8")
    settings.practice_ai_daily_budget = 0
    assert not pr.ai_budget_allows(999, None, settings)


# ---------- качество заполнения ----------
def test_people_formatting_and_declension():
    from app.practice import people

    assert people.parse_person("Кузнецов А.А").surname_initials().replace("\xa0", " ") == "Кузнецов А. А."
    assert people.parse_person("А.А.Кузнецов").initials_surname().replace("\xa0", " ") == "А. А. Кузнецов"
    assert people.person_genitive("Маслов Анатолий Федорович").full() == "Маслова Анатолия Федоровича"
    assert people.person_genitive("Иванова Мария Петровна").full() == "Ивановой Марии Петровны"
    assert people.position_genitive("гендир") == "генерального директора"
    assert people.gender_of("Иванова Мария Петровна") == "f" and people.gender_of("Маслов Анатолий Федорович") == "m"
    assert people.choose_gender_forms("успешно прошёл (прошла)", "f") == "успешно прошла"
    assert people.choose_gender_forms("в организации (ях)", "f") == "в организации (ях)"
    assert people.normalize_org_name("ООО ТмывДенег") == "ООО «ТмывДенег»"
    assert people.person_problem("Пертов") and not people.person_problem("Петров П. П.")
    assert people.position_problem("тестировщик") and not people.position_problem("Генеральный директор")
    assert people.surname_suspicious("О.О. Начальник") and not people.surname_suspicious("Кузнецов А. А.")


def test_inn_ogrn_checksums():
    from app.practice import people

    assert not people.inn_problem("7707083893") and not people.ogrn_problem("1027700132195")
    assert people.inn_problem("11111111111111111111") and people.inn_problem("7707083890")
    assert people.ogrn_problem("22222222222222222222") and people.ogrn_problem("1027700132190")


def test_pre_holiday_day_is_shorter():
    p = plan_module("ПМ.03", "x", date(2026, 4, 27), date(2026, 5, 8), 64)
    hours = dict(p.days)
    assert hours[date(2026, 4, 30)] < hours[date(2026, 4, 27)] and sum(hours.values()) == 64
    tight = plan_module("ПМ.03", "x", date(2026, 4, 27), date(2026, 5, 8), 72)
    assert any("предпраздничный" in w for w in tight.warnings)  # 72 ч в 9 дней не ужать — предупреждаем


def test_fill_rejects_bad_form(client):
    days = [{"date": "2026-03-30", "hours": 8, "text": ""}]
    form = {"college": "kct", "specialty": "09.02.11", "studentFio": "Иванов Иван Иванович", "orgInn": "11111111111111111111",
            "orgHeadPosition": "тестировщик", "orgHeadName": "Пертов",
            "modules": [{"code": "ПМ.01", "start": "2026-03-30", "end": "2026-03-30", "hours": 8, "entries": days}]}
    res = client.post("/api/practice/fill", data={"data": json.dumps(form, ensure_ascii=False)})
    assert res.status_code == 400
    msg = res.json()["error"]
    assert "ИНН" in msg and "руководитель" in msg and "инициалы" in msg and "Дневник ПМ.01" in msg


def test_requisites_have_no_leftover_lines_and_rows():
    data = sample_data()
    for name, content in college_files("kct"):
        r = fill_document(name, content, data)
        if not r.content:
            continue
        from app.practice.docx_utils import cell_text, iter_tables, load_docx, unique_cells

        doc = load_docx(r.content)
        for t in iter_tables(doc):
            for row in t.rows:
                for c in unique_cells(row):
                    text = cell_text(c)
                    if text.startswith("Профильная организация:"):
                        assert not any(p.text.strip() and not p.text.replace("_", "").strip() for p in c.paragraphs), name
            header = " ".join(cell_text(c) for c in unique_cells(t.rows[0])).lower()
            if "фио обучающ" in header:
                assert len(t.rows) == 2, "пустые строки в таблице обучающихся"
