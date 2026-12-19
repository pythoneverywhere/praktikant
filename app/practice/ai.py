"""Задачи ИИ: черновик записей дневника, смысловая проверка дневника, разметка полей незнакомых бланков.

Единственная точка, откуда текст уходит во внешнюю модель. Правила:
- в запрос попадают только специальность, модуль, ПК, даты/часы и замаскированный текст;
- перед отправкой каждый запрос проверяется looks_clean(): если в нём нашлись
  похожие на персональные данные фрагменты, запрос не отправляется;
- в лог пишется ровно то, что ушло в модель (уже без персональных данных).
"""

import hashlib
import json
import logging
import re
import threading
from collections import OrderedDict
from datetime import date
from typing import Any

from app.practice.masking import Masker, looks_clean
from app.services.llm_client import LLMClient, LLMError, parse_json_reply

logger = logging.getLogger("app.practice.ai")

SYSTEM = (
    "Ты помогаешь студенту колледжа оформить документы производственной практики. "
    "Пиши по-русски, деловым стилем, без выдуманных персональных данных, названий компаний и имён. "
    "Отвечай строго JSON без пояснений."
)


def _send(client: LLMClient, prompt: str, temperature: float, user_part: str) -> Any:
    """user_part — то, что пришло от пользователя (уже замаскированное): его и проверяем на ПД.
    Служебный текст запроса (описания полей, ПК) не проверяется — в нём есть «И.О. Фамилия» как подпись поля."""
    if not looks_clean(user_part):
        raise LLMError("Запрос не отправлен: в тексте остались похожие на персональные данные фрагменты")
    logger.info("LLM request (masked, %d chars): %s", len(prompt), prompt[:2000])
    reply = client.chat([{"role": "system", "content": SYSTEM}, {"role": "user", "content": prompt}], temperature=temperature)
    logger.info("LLM usage: %s", reply.get("usage"))
    return parse_json_reply(reply["text"])


def draft_diary(
    client: LLMClient,
    specialty: str,
    module_code: str,
    module_name: str,
    pk: list[dict[str, str]],
    days: list[tuple[date, int]],
    org_activity: str = "",
) -> list[str]:
    """Возвращает по одной записи «Наименование выполненных работ» на каждый день."""
    if not days:
        return []
    masker = Masker()
    activity = masker.mask(org_activity.strip())[:200]
    payload = {
        "специальность": specialty,
        "модуль": f"{module_code} {module_name}",
        "профессиональные_компетенции": [f"{x['code']} {x['name']}" for x in pk],
        "сфера_организации": activity or "не указана",
        "дни": [{"дата": d.strftime("%d.%m.%Y"), "часов": h} for d, h in days],
    }
    prompt = (
        "Составь записи для колонки «Наименование выполненных работ» дневника практики — по одной на каждый день из списка.\n"
        "Требования:\n"
        "- ровно столько записей, сколько дней, в том же порядке;\n"
        "- безличная форма через отглагольные существительные («Изучение…», «Разработка…», «Тестирование…»), без «я»;\n"
        "- 1–2 предложения, 8–25 слов, конкретные виды работ и инструменты, без повторов;\n"
        "- последовательность от вводного дня (инструктаж по охране труда, знакомство с организацией и задачами) "
        "через работы по всем ПК модуля к итоговому дню (оформление отчёта, подготовка документов);\n"
        "- объём работ соответствует числу часов в день;\n"
        "- в конце записи в скобках код ПК, к которой относится работа, например «(ПК 1.2)»; для вводного и итогового дня — без кода.\n"
        'Формат ответа: {"entries": ["…", "…"]}\n\n'
        f"Данные:\n{json.dumps(payload, ensure_ascii=False, indent=1)}"
    )
    data = _send(client, prompt, temperature=0.7, user_part=activity)
    entries = data.get("entries") if isinstance(data, dict) else data
    if not isinstance(entries, list):
        raise LLMError("ИИ вернул записи в неожиданном формате")
    entries = [str(x).strip() for x in entries if str(x).strip()]
    if not entries:
        raise LLMError("ИИ не вернул записей")
    # Ровно по числу дней: недостающие дни — повтор последней темы, лишнее отрезаем.
    while len(entries) < len(days):
        entries.append(entries[-1])
    return [masker.unmask(x) for x in entries[: len(days)]]


def fallback_diary(pk: list[dict[str, str]], days: list[tuple[date, int]]) -> list[str]:
    """Без ИИ: шаблонные записи по ПК, чтобы дневник не был пустым (студент правит их сам)."""
    if not days:
        return []
    result = []
    n = len(days)
    for i, _ in enumerate(days):
        if i == 0:
            result.append("Инструктаж по охране труда и технике безопасности. Знакомство с организацией, рабочим местом и задачами практики.")
        elif i == n - 1 and n > 2:
            result.append("Подведение итогов практики. Оформление отчёта и дневника, подготовка документов к аттестации.")
        else:
            item = pk[(i - 1) % len(pk)] if pk else {"code": "", "name": "Выполнение работ по программе практики."}
            name = item["name"].rstrip(".")
            result.append(f"Выполнение работ по компетенции: {name[:1].lower()}{name[1:]} ({item['code']}).".replace(" ()", ""))
    return result


def review_diary(client: LLMClient, masker: Masker, module_title: str, pk: list[dict[str, str]], entries: list[tuple[str, str]]) -> list[dict[str, str]]:
    """Смысловая проверка: записи, не относящиеся к ПК модуля, пустые по смыслу или повторяющиеся."""
    if not entries:
        return []
    rows = [{"дата": d, "запись": masker.mask(t)[:400]} for d, t in entries[:80]]
    prompt = (
        "Проверь записи дневника практики по модулю. Найди записи, которые:\n"
        "- не относятся к профессиональным компетенциям модуля;\n"
        "- слишком общие или пустые по смыслу («работа на компьютере», «выполнение заданий»);\n"
        "- дословно или почти дословно повторяют другие записи;\n"
        "- явно не соответствуют объёму рабочего дня.\n"
        "Метки вида [ФИО_1] — скрытые персональные данные, не считай их ошибкой.\n"
        'Формат ответа: {"issues": [{"дата": "дд.мм.гггг", "проблема": "кратко, что не так", "совет": "как исправить"}]} '
        '— только проблемные записи; если всё хорошо — {"issues": []}.\n\n'
        f"Модуль: {module_title}\nПК: {json.dumps([f'{x['code']} {x['name']}' for x in pk], ensure_ascii=False)}\n"
        f"Записи: {json.dumps(rows, ensure_ascii=False)}"
    )
    data = _send(client, prompt, temperature=0.2, user_part=json.dumps(rows, ensure_ascii=False))
    issues = data.get("issues") if isinstance(data, dict) else data
    if not isinstance(issues, list):
        return []
    result = []
    for item in issues[:40]:
        if not isinstance(item, dict):
            continue
        result.append(
            {
                "date": str(item.get("дата") or item.get("date") or ""),
                "problem": masker.unmask(str(item.get("проблема") or item.get("problem") or "")),
                "advice": masker.unmask(str(item.get("совет") or item.get("advice") or "")),
            }
        )
    return result


# ---------- разметка полей незнакомых бланков ----------
# Кеш «подпись → поле»: бланк одного колледжа размечается один раз на всех студентов.
_FIELD_CACHE: "OrderedDict[str, str]" = OrderedDict()
_FIELD_CACHE_MAX = 5000
_cache_lock = threading.Lock()


def _slot_key(before: str, after: str) -> str:
    norm = re.sub(r"\s+", " ", f"{before[-80:]}|{after[:40]}".lower()).strip()
    return hashlib.sha1(norm.encode("utf-8")).hexdigest()


def map_fields(client: LLMClient, slots: list[dict], fields: dict[str, str], known_values: list[str]) -> dict[int, str]:
    """Сопоставляет пустые линии бланка с полями анкеты. Возвращает {id линии: ключ поля}."""
    result: dict[int, str] = {}
    pending: list[dict] = []
    with _cache_lock:
        for s in slots:
            key = _slot_key(s["before"], s["after"])
            if key in _FIELD_CACHE:
                _FIELD_CACHE.move_to_end(key)
                if _FIELD_CACHE[key] in fields:
                    result[s["id"]] = _FIELD_CACHE[key]
            else:
                pending.append(s)
    if not pending:
        return result
    masker = Masker()
    for v in known_values:
        masker.add_known(v, "ДАННЫЕ")
    rows = [{"id": s["id"], "до": masker.mask(s["before"]), "после": masker.mask(s["after"])} for s in pending]
    prompt = (
        "Это пустые линии «…» из бланка документа практики (договор, дневник, аттестационный лист, характеристика). "
        "Для каждой линии по тексту до и после неё определи, какое поле анкеты туда вписывается.\n"
        "Правила:\n"
        "- используй только ключи из списка полей;\n"
        "- если линия для подписи, оценки, отметки руководителя, свободного текста или ты не уверен — ключ \"skip\";\n"
        "- одно поле может подходить нескольким линиям.\n"
        'Формат ответа: {"map": [{"id": 0, "field": "org_name"}]}\n\n'
        f"Поля: {json.dumps(fields, ensure_ascii=False)}\n"
        f"Линии: {json.dumps(rows, ensure_ascii=False)}"
    )
    data = _send(client, prompt, temperature=0.0, user_part=json.dumps(rows, ensure_ascii=False))
    items = data.get("map") if isinstance(data, dict) else data
    answered: dict[int, str] = {}
    for item in items if isinstance(items, list) else []:
        if isinstance(item, dict) and isinstance(item.get("id"), int):
            answered[item["id"]] = str(item.get("field") or "skip")
    with _cache_lock:
        for s in pending:
            field_key = answered.get(s["id"], "skip")
            if field_key not in fields:
                field_key = "skip"
            _FIELD_CACHE[_slot_key(s["before"], s["after"])] = field_key
            if field_key != "skip":
                result[s["id"]] = field_key
        while len(_FIELD_CACHE) > _FIELD_CACHE_MAX:
            _FIELD_CACHE.popitem(last=False)
    return result
