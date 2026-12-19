"""API документов практики: справочник, разбор бланков, расчёт дней, черновик дневника (ИИ), автозаполнение и проверка .docx.

Загруженные файлы и данные анкеты не сохраняются: обрабатываются в памяти и сразу отдаются обратно.
"""

import asyncio
import base64
import io
import json
import logging
import re
import zipfile
from datetime import date
from typing import Annotated

from fastapi import APIRouter, Depends, File, Form, HTTPException, Request, UploadFile
from fastapi.concurrency import run_in_threadpool
from pydantic import BaseModel, Field, StringConstraints, ValidationError

from sqlalchemy.orm import Session

from app.api.deps import current_user_id, db_dep, settings_dep, token_manager_dep
from app.core.request_meta import get_client_ip
from app.core.security import TokenManager
from app.core.config import Settings
from app.core.rate_limit import InMemoryRateLimiter
from app.practice import ai, people
from app.practice.analyzer import analyze_blanks
from app.practice.calendar import plan_module
from app.practice.catalog import college_files, colleges, module_of, normalize_module_code, public_catalog, specialty
from app.practice.checker import check_documents
from app.practice.docx_utils import MAX_DOCX_BYTES, DocxError, unpacked_size
from app.practice.filler import FIELD_DESCRIPTIONS, DiaryEntry, FieldMapper, FillData, ModuleData, fill_document
from app.services.llm_client import LLMClient, LLMError

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/api/practice")
limiter = InMemoryRateLimiter()

MAX_FILES = 12
MAX_UNPACKED_PER_REQUEST = 150 * 1024 * 1024
DAY = 24 * 3600

# Защита от абуза ИИ: кроме часовых лимитов — суточные на аккаунт, на IP (несколько аккаунтов с одного адреса)
# и общий потолок на сервис (PRACTICE_AI_DAILY_BUDGET), чтобы никто не выжег оплаченные запросы.
AI_USER_DAILY = 40
AI_IP_DAILY = 60
AI_BUDGET_NOTE = "Дневной лимит запросов к ИИ исчерпан"

# Разбор .docx — тяжёлая работа (CPU и память). Одновременно — не больше HEAVY_JOBS, остальные ждут в очереди.
HEAVY_JOBS = 4
HEAVY_WAIT_SECONDS = 20
_heavy = asyncio.Semaphore(HEAVY_JOBS)
Short = Annotated[str, StringConstraints(strip_whitespace=True, max_length=200)]
Long = Annotated[str, StringConstraints(strip_whitespace=True, max_length=600)]


def visitor_key(
    request: Request,
    settings: Settings = Depends(settings_dep),
    token_manager: TokenManager = Depends(token_manager_dep),
    db: Session = Depends(db_dep),
) -> str:
    """Ключ лимитов для открытых эндпоинтов: пользователь, если вошёл, иначе IP.
    Расчёт дней и разбор бланков доступны без входа — регистрацию просим при скачивании и проверке."""
    try:
        return f"u{current_user_id(request, settings, token_manager, db)}"
    except HTTPException:
        return f"ip{get_client_ip(request)}"


def ai_budget_allows(user_id: int, request: Request, settings: Settings) -> bool:
    """Можно ли сейчас обратиться к ИИ: суточные лимиты на аккаунт, IP и весь сервис."""
    ip = get_client_ip(request)
    for key, count in ((f"ai-day:u{user_id}", AI_USER_DAILY), (f"ai-day:ip{ip}", AI_IP_DAILY),
                       ("ai-day:all", settings.practice_ai_daily_budget)):
        allowed, _ = limiter.allow(key, limit=count, window_seconds=DAY)
        if not allowed:
            if key == "ai-day:all":
                logger.warning("practice AI daily budget exhausted (%s)", count)
            return False
    return True


async def run_heavy(fn, *args):
    """Тяжёлую обработку файлов — через очередь: при наплыве запросов сервер не упадёт по памяти."""
    try:
        await asyncio.wait_for(_heavy.acquire(), HEAVY_WAIT_SECONDS)
    except TimeoutError as exc:
        raise HTTPException(status_code=503, detail="Сейчас много обращений — попробуйте через минуту", headers={"Retry-After": "60"}) from exc
    try:
        return await run_in_threadpool(fn, *args)
    finally:
        _heavy.release()


def limit(key: str, user_id: int | str, count: int, window: int, message: str) -> None:
    allowed, retry = limiter.allow(f"{key}:{user_id}", limit=count, window_seconds=window)
    if not allowed:
        raise HTTPException(status_code=429, detail=message, headers={"Retry-After": str(retry)})


# ---------- схемы ----------
class DiaryEntryIn(BaseModel):
    date: date
    hours: int = Field(ge=0, le=24)
    text: Long = ""


class PkIn(BaseModel):
    code: Annotated[str, StringConstraints(strip_whitespace=True, max_length=12)]
    name: Annotated[str, StringConstraints(strip_whitespace=True, max_length=300)] = ""


class ModuleIn(BaseModel):
    code: Annotated[str, StringConstraints(strip_whitespace=True, max_length=12)]
    # Для специальности не из справочника: название модуля и ПК (например, извлечённые из бланков).
    name: Short = ""
    pk: list[PkIn] = Field(default_factory=list, max_length=30)
    start: date
    end: date
    hours: int = Field(ge=1, le=1000)
    entries: list[DiaryEntryIn] = Field(default_factory=list, max_length=150)


class PlanIn(BaseModel):
    specialty: Short
    specialtyName: Short = ""
    sixDayWeek: bool = False
    maxHoursPerDay: int = Field(default=8, ge=1, le=12)
    modules: list[ModuleIn] = Field(min_length=1, max_length=10)


class DiaryDraftIn(BaseModel):
    specialty: Short
    specialtyName: Short = ""
    orgActivity: Short = ""
    module: ModuleIn


class FillIn(BaseModel):
    college: Short = ""  # slug набора бланков; пусто — бланки загружены пользователем
    specialty: Short
    specialtyName: Short = ""
    studentFio: Short = ""
    course: Annotated[str, StringConstraints(strip_whitespace=True, max_length=10)] = ""
    group: Short = ""
    orgName: Short = ""
    orgAddress: Short = ""
    orgInn: Annotated[str, StringConstraints(strip_whitespace=True, max_length=20)] = ""
    orgOgrn: Annotated[str, StringConstraints(strip_whitespace=True, max_length=20)] = ""
    orgPhone: Annotated[str, StringConstraints(strip_whitespace=True, max_length=40)] = ""
    orgEmail: Annotated[str, StringConstraints(strip_whitespace=True, max_length=120)] = ""
    orgHeadPosition: Short = ""
    orgHeadName: Short = ""
    orgHeadPositionGen: Short = ""
    orgHeadNameGen: Short = ""
    orgBasis: Short = ""
    orgPremises: Short = ""
    orgSupervisorFio: Short = ""
    collegeSupervisorFio: Short = ""
    contractDate: date | None = None
    contractNumber: Annotated[str, StringConstraints(strip_whitespace=True, max_length=30)] = ""
    studentGender: Annotated[str, StringConstraints(pattern=r"^(m|f)?$")] = ""
    sixDayWeek: bool = False
    modules: list[ModuleIn] = Field(min_length=1, max_length=10)


class DeclineIn(BaseModel):
    position: Short = ""
    name: Short = ""


def form_problems(form: FillIn) -> list[str]:
    """Что в анкете точно не пройдёт проверку в колледже: невозможные реквизиты, не-ФИО, пустой дневник."""
    problems = []
    for label, value, full in (
        ("ФИО студента", form.studentFio, True),
        ("Руководитель практики от колледжа", form.collegeSupervisorFio, False),
        ("Руководитель практики от организации", form.orgSupervisorFio, False),
        ("Руководитель организации", form.orgHeadName, False),
    ):
        issue = people.person_problem(value, need_full=full)
        if issue:
            problems.append(f"{label}: {issue}")
    for issue in (people.position_problem(form.orgHeadPosition), people.inn_problem(form.orgInn), people.ogrn_problem(form.orgOgrn)):
        if issue:
            problems.append(issue[:1].upper() + issue[1:])
    for m in form.modules:
        empty = [e.date.strftime("%d.%m") for e in m.entries if len(e.text.strip()) < 10]
        if empty:
            shown = ", ".join(empty[:5]) + (f" и ещё {len(empty) - 5}" if len(empty) > 5 else "")
            problems.append(f"Дневник {m.code}: нет записей о работе за {shown} — впишите их или нажмите «Черновик записей»")
    return problems


def fill_warnings(form: FillIn) -> list[str]:
    """Не ошибки, но стоит проверить глазами."""
    warnings = []
    for label, value in (("Руководитель организации", form.orgHeadName), ("Руководитель практики от организации", form.orgSupervisorFio),
                         ("Руководитель практики от колледжа", form.collegeSupervisorFio)):
        if value and people.surname_suspicious(value):
            warnings.append(f"{label}: «{people.parse_person(value).surname}» не похоже на фамилию — проверьте")
    if form.studentFio and not people.gender_of(form.studentFio, form.studentGender):
        warnings.append("Не удалось определить пол по ФИО — в формах «прошёл (прошла)» оставлены оба варианта; укажите пол в анкете")
    if not form.contractDate or not form.contractNumber:
        warnings.append("Дата и номер договора не указаны — их впишет колледж (в договоре и приложениях оставлены линии)")
    return warnings


# ---------- вспомогательное ----------
def resolve_specialty(code: str, name: str) -> str:
    """Название специальности: из справочника, иначе — переданное (специальность из бланков пользователя)."""
    spec = specialty(code)
    if spec:
        return spec["name"]
    if not name.strip():
        raise HTTPException(status_code=400, detail="Специальность не найдена в справочнике — укажите её название")
    return name.strip()


def resolve_module(spec_code: str, m: "ModuleIn") -> tuple[str, str, list[dict[str, str]]]:
    norm = normalize_module_code(m.code)
    mod = module_of(spec_code, norm)
    if mod:
        return norm, mod["name"], mod["pk"]
    # Модули и ПК есть в справочнике не для всех специальностей — тогда берём их из бланков пользователя.
    if not m.name.strip():
        raise HTTPException(status_code=400, detail=f"{norm}: укажите название модуля")
    return norm, m.name.strip(), [{"code": x.code, "name": x.name} for x in m.pk if x.code]


async def read_uploads(files: list[UploadFile]) -> list[tuple[str, bytes]]:
    if len(files) > MAX_FILES:
        raise HTTPException(status_code=400, detail=f"Не больше {MAX_FILES} файлов за раз")
    result = []
    for f in files:
        name = re.sub(r"[^\w.\- ()]", "_", (f.filename or "document.docx"))[-80:]
        if not name.lower().endswith(".docx"):
            raise HTTPException(status_code=400, detail=f"«{name}»: нужен файл .docx (документ Word). Файлы .doc и .pdf пересохраните в .docx")
        data = await f.read(MAX_DOCX_BYTES + 1)
        if len(data) > MAX_DOCX_BYTES:
            raise HTTPException(status_code=400, detail=f"«{name}»: файл больше 5 МБ")
        result.append((name, data))
    if sum(unpacked_size(d) for _, d in result) > MAX_UNPACKED_PER_REQUEST:
        raise HTTPException(status_code=400, detail="Файлы слишком большие после распаковки — загрузите их частями")
    return result


def llm(settings: Settings) -> LLMClient:
    return LLMClient(settings)


# ---------- эндпоинты ----------
@router.get("/catalog")
def catalog(settings: Settings = Depends(settings_dep)):
    data = public_catalog()
    data["aiEnabled"] = llm(settings).enabled
    return data


@router.post("/plan")
def plan(payload: PlanIn, visitor: str = Depends(visitor_key)):
    limit("plan", visitor, 120, 3600, "Слишком много расчётов, попробуйте позже")
    resolve_specialty(payload.specialty, payload.specialtyName)
    result = []
    for m in payload.modules:
        code, name, _ = resolve_module(payload.specialty, m)
        if (m.end - m.start).days > 366:
            raise HTTPException(status_code=400, detail=f"{code}: срок практики больше года")
        p = plan_module(code, name, m.start, m.end, m.hours, payload.sixDayWeek, payload.maxHoursPerDay)
        result.append(
            {
                "code": code,
                "name": name,
                "start": m.start.isoformat(),
                "end": m.end.isoformat(),
                "hours": m.hours,
                "days": [{"date": d.isoformat(), "hours": h} for d, h in p.days],
                "warnings": p.warnings,
            }
        )
    return {"modules": result}


@router.post("/diary-draft")
def diary_draft(
    payload: DiaryDraftIn,
    request: Request,
    user_id: int = Depends(current_user_id),
    settings: Settings = Depends(settings_dep),
):
    spec_name = resolve_specialty(payload.specialty, payload.specialtyName)
    code, name, pk = resolve_module(payload.specialty, payload.module)
    days = [(e.date, e.hours) for e in payload.module.entries]
    if not days:
        raise HTTPException(status_code=400, detail="Сначала рассчитайте дни практики")
    client = llm(settings)
    if not client.enabled:
        return {"entries": ai.fallback_diary(pk, days), "source": "template", "note": "ИИ не подключён — подставлены шаблонные записи по ПК"}
    limit("diary-ai", user_id, 12, 3600, "Лимит черновиков от ИИ — 12 в час. Попробуйте позже")
    if not ai_budget_allows(user_id, request, settings):
        return {"entries": ai.fallback_diary(pk, days), "source": "template",
                "note": f"{AI_BUDGET_NOTE} — подставлены шаблонные записи по ПК, их стоит отредактировать"}
    try:
        entries = ai.draft_diary(client, f"{payload.specialty} {spec_name}", code, name, pk, days, payload.orgActivity)
    except LLMError as exc:
        logger.warning("diary draft failed: %s", exc)
        return {
            "entries": ai.fallback_diary(pk, days),
            "source": "template",
            "note": "ИИ сейчас недоступен — подставлены шаблонные записи по ПК, их стоит отредактировать",
        }
    return {"entries": entries, "source": "ai"}


@router.post("/fill")
async def fill(
    request: Request,
    data: str = Form(...),
    files: list[UploadFile] = File(default=[]),
    user_id: int = Depends(current_user_id),
    settings: Settings = Depends(settings_dep),
):
    limit("fill", user_id, 30, 3600, "Слишком много запросов на заполнение, попробуйте позже")
    try:
        form = FillIn.model_validate(json.loads(data))
    except (ValueError, ValidationError) as exc:
        raise HTTPException(status_code=422, detail="Проверьте поля анкеты") from exc
    problems = form_problems(form)
    if problems:
        raise HTTPException(status_code=400, detail="Исправьте анкету: " + "; ".join(problems[:4]))
    spec_name = resolve_specialty(form.specialty, form.specialtyName)

    if form.college:
        if form.college not in colleges():
            raise HTTPException(status_code=400, detail="Набор бланков не найден")
        blanks = college_files(form.college)
    else:
        blanks = await read_uploads(files)
        if not blanks:
            raise HTTPException(status_code=400, detail="Загрузите свои бланки в формате .docx")

    modules = []
    for m in form.modules:
        code, name, _ = resolve_module(form.specialty, m)
        entries = [DiaryEntry(e.date, e.hours, e.text) for e in m.entries]
        modules.append(ModuleData(code=code, name=name, start=m.start, end=m.end, hours=m.hours, entries=entries))
    fd = FillData(
        student_fio=form.studentFio,
        course=form.course,
        group=form.group,
        specialty_code=form.specialty,
        specialty_name=spec_name,
        org_name=form.orgName,
        org_address=form.orgAddress,
        org_inn=form.orgInn,
        org_ogrn=form.orgOgrn,
        org_phone=form.orgPhone,
        org_email=form.orgEmail,
        org_head_position=form.orgHeadPosition,
        org_head_name=form.orgHeadName,
        org_head_position_gen=form.orgHeadPositionGen,
        org_head_name_gen=form.orgHeadNameGen,
        org_basis=form.orgBasis,
        org_premises=form.orgPremises,
        org_supervisor_fio=form.orgSupervisorFio,
        college_supervisor_fio=form.collegeSupervisorFio,
        contract_date=form.contractDate,
        contract_number=form.contractNumber,
        student_gender=form.studentGender,
        modules=modules,
    )

    titles = {d["file"]: d["title"] for d in colleges().get(form.college, {}).get("documents", [])}
    # ИИ-разметка — только для бланков пользователя: библиотечные полностью покрыты правилами.
    mapper = None
    client = llm(settings)
    if not form.college and client.enabled:
        allowed, _ = limiter.allow(f"fill-ai:{user_id}", limit=20, window_seconds=3600)
        if allowed and ai_budget_allows(user_id, request, settings):
            known = [v for v in vars(fd).values() if isinstance(v, str) and len(v) >= 3]

            def mapper(slots: list[dict]) -> dict[int, str]:
                return ai.map_fields(client, slots, FIELD_DESCRIPTIONS, known)

    result = await run_heavy(build_package, blanks, fd, titles, bool(form.college), mapper)
    result["warnings"] = fill_warnings(form)
    return result


def build_package(
    blanks: list[tuple[str, bytes]], fd: FillData, titles: dict[str, str], from_library: bool, mapper: FieldMapper | None = None
) -> dict:
    report = []
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        for name, content in blanks:
            title = titles.get(name, name)
            try:
                res = fill_document(name, content, fd, mapper)
            except DocxError as exc:
                report.append({"file": name, "title": title, "status": "error", "message": str(exc)})
                continue
            if res.content is None:
                report.append({"file": name, "title": title, "status": "skipped", "message": res.skipped_reason})
                continue
            out_name = f"{title}.docx" if from_library else name
            zf.writestr(out_name, res.content)
            report.append(
                {
                    "file": out_name,
                    "title": title,
                    "status": "ok",
                    "filledCount": len(res.filled),
                    "leftBlank": res.left_blank,
                    "forSupervisor": res.for_supervisor,
                    "aiFilled": res.ai_filled,
                    "aiNote": res.ai_note,
                }
            )
    if not any(r["status"] == "ok" for r in report):
        raise HTTPException(status_code=400, detail="Ни один документ не удалось заполнить: " + "; ".join(r.get("message", "") for r in report))
    return {"report": report, "zip": base64.b64encode(buf.getvalue()).decode("ascii"), "zipName": "Документы практики.zip"}


@router.post("/check")
async def check(
    request: Request,
    files: list[UploadFile] = File(...),
    specialty_code: str = Form(default="", alias="specialty"),
    six_day_week: bool = Form(default=False, alias="sixDayWeek"),
    use_ai: bool = Form(default=False, alias="useAi"),
    user_id: int = Depends(current_user_id),
    settings: Settings = Depends(settings_dep),
):
    limit("check", user_id, 30, 3600, "Слишком много проверок, попробуйте позже")
    if use_ai:
        limit("check-ai", user_id, 10, 3600, "Лимит проверок с ИИ — 10 в час. Можно проверить без ИИ")
        if not ai_budget_allows(user_id, request, settings):
            raise HTTPException(status_code=429, detail=f"{AI_BUDGET_NOTE}. Снимите галочку «ИИ» — проверка без него работает")
    uploads = await read_uploads(files)
    if not uploads:
        raise HTTPException(status_code=400, detail="Загрузите документы .docx")
    if specialty_code and not specialty(specialty_code[:20]):
        specialty_code = ""
    # Проверка (и запросы к ИИ) — в пуле потоков, чтобы не блокировать остальные запросы.
    return await run_heavy(
        check_documents, uploads, specialty_code[:20], six_day_week, use_ai, llm(settings) if use_ai else None
    )


@router.post("/decline")
def decline(payload: DeclineIn, visitor: str = Depends(visitor_key)):
    """Как руководитель попадёт в договор «в лице …» — для подсказки в анкете."""
    limit("decline", visitor, 300, 3600, "Слишком много запросов, попробуйте позже")
    position = people.position_genitive(payload.position) if payload.position else ""
    name = people.person_genitive(payload.name).initials_surname() if payload.name else ""
    return {
        "positionGen": position,
        "nameGen": name,
        "position": people.normalize_position(payload.position),
        "problems": [x for x in (people.position_problem(payload.position), people.person_problem(payload.name)) if x],
    }


@router.post("/analyze")
async def analyze(files: list[UploadFile] = File(...), visitor: str = Depends(visitor_key)):
    """Разбор загруженных бланков: специальность, модули, ПК и сроки — для автозаполнения анкеты."""
    limit("analyze", visitor, 30, 3600, "Слишком много запросов, попробуйте позже")
    uploads = await read_uploads(files)
    if not uploads:
        raise HTTPException(status_code=400, detail="Загрузите бланки .docx")
    return await run_heavy(analyze_blanks, uploads)
