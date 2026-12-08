# Агент подбора персонала «Рувер»

<!-- Этот файл описывает проект «как есть», не больше 200 строк. Правила «как надо» — в docs/rules/.
Как устроены эти файлы — .workflow/WORKFLOW.md, раздел «Где что живёт». -->

## WHAT — стек и структура

- Стек: Python 3.12, FastAPI, PostgreSQL 16 + pgvector + pg_trgm, psycopg 3, aiogram 3 (бот), faster-whisper (расшифровка голоса), docker compose. Интерфейс — статический HTML + JS без сборки.
- Документы-источники (корень репозитория):
  - `Агент_подбора_архитектура_v1.1.md` — что за система, источники, формула балла, решения заказчика
  - `ТЗ_для_инженеров_развёртывание.md` — стек, контур, переменные окружения, эндпойнты, приёмка из 48 пунктов (раздел 12)
  - `schema_recruiting.sql` — схема базы, разворачивается как есть; дополнения MVP — только миграциями в `server/migrations/`
  - `Рабочее_место_рекрутера.html` — прототип интерфейса, эталон экранов и текстов
  - `Мануал_рекрутера.md`, `Презентация_для_рекрутеров.pdf` — для заказчика; `.docx` и `.pdf` собираются скриптами `build_docx.py`, `build_deck_recruiters.py`, руками не правятся
- `server/` — код: `hr/` — бизнес-логика и API, `migrations/` — дополнения к схеме (служебное в схеме `ops`), `tests/`
- `docs/` — PRD, правила (`docs/rules/`), рабочие папки фич (`docs/work/<slug>/`)
- `.workflow/` — процесс разработки. Не редактировать: обновляется из Vadims workflow.

## WHY — назначение

Внутренняя система отдела персонала: каждое утро собирает резюме с площадок, сравнивает с профилями 83 должностей, следит за изменениями у людей в базе и показывает рекрутеру короткий список с объяснением. Действия с людьми агент только готовит, решает человек.

- сбор и конвейер — наполняют базу наблюдения без участия рекрутера
- рабочее место — экраны рекрутера и руководителя отдела персонала
- обмен с 1С — пользователи, заявки, оргструктура приходят файлами на чтение
- телеграм-бот — начальники отделов готовят черновики заявок

## HOW — команды

Все команды — из `server/`.

- Установка: `uv venv -p 3.12 .venv && uv pip install -r requirements.txt`
- База: PostgreSQL 16 с pgvector и pg_trgm (`docker run -p 5432:5432 pgvector/pgvector:pg16`; без Docker — сборка из исходников, при gcc ≥ 15 нужен `CFLAGS=-std=gnu17`). Адрес — в `DATABASE_URL`.
- Схема и миграции: `python -m hr.cli migrate`
- Тесты: `DATABASE_URL=postgresql://…/ruware_hr_test pytest` — имя базы обязано оканчиваться на `_test`, фикстура пересоздаёт её схемы · один тест: `pytest tests/test_migrate.py::test_sources_seeded`
- Линтер: `ruff check .` (настройки в `pyproject.toml`)
- Проверка зависимостей: `pip-audit -r requirements.txt` — до каждого мержа и при новой зависимости
- Фоновая задача вручную: `python -m hr.cli run <collect_hh|collect_hh_responses|import_files|mark_gone|score|rescore_all|alerts|collect_social>`
- hh: `python -m hr.cli gen-key` → `SECRETS_KEY` в `.env`; `python -m hr.cli hh-auth` — ссылка авторизации; `python -m hr.cli hh-selftest` — проверка
- Сквозной прогон без сети на вымышленных данных: `DATABASE_URL=postgresql://…/ruware_hr_demo python scripts/demo_core.py`

## Правила проекта

Прочитай в начале сессии, если их ещё нет в контексте: docs/rules/conventions.md, docs/rules/architecture.md, docs/rules/never.md, docs/rules/security.md.

## Как работаем

Процесс описан в .workflow/WORKFLOW.md. Целиком его не читай: открой docs/work/<slug>/plan.md и раздел «Handoff» в progress.md, определи этап и прочитай только его раздел.
Новая фича: `.workflow/feature.sh <slug>`.
