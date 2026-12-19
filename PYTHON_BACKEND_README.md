# Python Backend (FastAPI + PostgreSQL)

## Что сделано
- Монолитный backend перенесен на Python (`FastAPI`) с модульной архитектурой.
- Слои: `api` -> `services` -> `repositories` -> `models`.
- PostgreSQL через `SQLAlchemy`.
- Добавлены OOP-подходы и паттерны:
  - `Repository pattern`;
  - `Service layer`;
  - `Factory pattern` для email-провайдера.

## Запуск
```bash
bash scripts/run_backend.sh
```

## Важные env-переменные
- `POSTGRES_DSN`
- `JWT_SECRET` (минимум 32 символа)
- `APP_PORT`
- `APP_BASE_URL`
- `ADMIN_EMAILS`

Шаблон: `env.python.example`.

## Документы практики (`/documents.html`, `/api/practice/*`)
Бесплатный инструмент для зарегистрированных пользователей: автозаполнение бланков и проверка документов.

- `app/practice/catalog.py`, `data/specialties.json` — специальности: ПМ, ПК, ОК по ФГОС.
- `app/practice/templates/<slug>/` — библиотека бланков колледжей: `.docx` + `college.json`. Новый колледж = новая папка, код не меняется.
- `app/practice/calendar.py` — производственный календарь (2026 — официальный; другие годы — по ст. 112 ТК, помечаются как приблизительные) и раскладка часов по дням.
- `app/practice/filler.py` — автозаполнение. Поля ищутся по смыслу подписей («ФИО студента ___», «(наименование организации)», «с «  » по «  »», таблица дневника), поэтому работают и загруженные пользователем бланки других колледжей. Что не распознано — в отчёте.
- `app/practice/checker.py` — проверка: согласованность ФИО/организации/сроков между документами, часы и даты дневника (выходные, праздники, вне срока), ПК по ФГОС.
- `app/practice/ai.py` + `masking.py` — единственная точка вызова ИИ (черновик дневника, смысловая проверка). Персональные данные маскируются до отправки; запрос с похожими на ПД фрагментами не отправляется.
- Загруженные файлы и анкета не сохраняются: всё в памяти.

ИИ: `LLM_API_KEY`, `LLM_BASE_URL`, `LLM_MODEL`, `LLM_REASONING_EFFORT` (см. `env.python.example`). Без ключа всё работает, черновик дневника строится по шаблонам ПК. Проверить ключ: `python -m scripts.llm_ping`.

Тесты (БД и ключ ИИ не нужны; dev-зависимости `pytest`, `httpx`):
```bash
.venv/bin/python -m pytest tests/practice -q
```
