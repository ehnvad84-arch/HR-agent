# Журнал: hh-integration

<!-- Здесь факты, а не планы. Статусы задач — только в plan.md. -->

## Handoff

<!-- Перезаписывается в конце каждой сессии и итерации. Здесь всё, что нужно следующей сессии с чистым контекстом. -->

- Этап: 2 — разработка (Гейт 1 пройден 2026-12-08: человек поручил работать автономно до выпуска v1.4.0; plan-reviewer — blocker Б1 и 13 замечаний внесены)
- Последнее сделанное: T1 — миграции 014 и 015, compat_skip, правка тестов под порог комментария 1
- Следующий шаг: первая задача `[ ]` в plan.md (T2 — hh-клиент и шлюз `ops.rate_gate`)
- Важно знать:
  - В конце — письмо человеку на ehnvad84@gmail.com: протокол, инструкция обновления рабочего сервера, ссылки, описание.
  - Сеть hh на сервере разработки НЕ используется: только заглушки. Настоящие ключи hh из `server/.env` не трогать и не подгружать.
  - Тесты: `cd server && DATABASE_URL=postgresql://postgres@127.0.0.1:55432/ruware_hr_main_test qa-test .venv/bin/pytest -q -p no:warnings -o addopts=""`; JS — `node --test tests/js/*.test.mjs`; линтер `.venv/bin/ruff check .`. База — `~/.local/pg16`, порт 55432, `pg_ctl` вручную.
  - До задачи документов (T16) ожидаемо красный `test_s10_changelog_matches_version` (новые миграции не в CHANGELOG).
  - Тяжёлые команды — только с префиксом `qa-test`. `.env*` агентам закрыт.
  - Из T1 для следующих задач: поиск по ФИО (T10) — только через `ops.fio_norm(candidate.fio)` (`WHERE anonymized_at IS NULL`) и `ops.hh_raw_fio(observation.raw)` (`WHERE raw ? 'last_name'`), иначе индексы не подходят; сшивка по `(raw->'owner'->>'id') = %s`. Формат настроек: `hh_responses_hours` = `["08:00", "20:00"]` (Москва), `hh_responses_days` = `["monday", …, "friday"]` (как `digest_day`). У вакансии портала — одна действующая связь с hh (второй EXCLUDE по `vacancy_id`): смена связи в T3 — сначала `unlinked_at` старой. Курсор опроса — `ops.hh_vacancy_link.cursor_at` (NULL → `linked_at`). Шлюз — строка `ops.rate_gate('hh')` уже есть, `last_at` = `-infinity`. `ruware-agent` — роль `agent`, неактивен, без пароля; id искать по логину.
  - `compat_check.sh v1.3.0` зелёный с 7 новыми строками `compat_skip.txt` (4 из спеки + 3 сверх, см. журнал T1).
  - Профили ОП (для v1.5.0) — `~/hr-data/profiles-2026-12/`, в эту фичу не входят.
  - Не убивать процессы командами вида `pkill -f <шаблон>`/`kill $(pgrep -f …)`, если шаблон может совпасть с собственной командной строкой: обрывает свою же оболочку.

## Журнал

<!-- Только добавлять, сверху вниз: дата · задача · что сделано · коммит · отклонения от плана или спеки. -->

2026-12-08 · T1 · миграции `014_hh_integration.sql` (`ops.hh_vacancy_link` с двумя EXCLUDE в CREATE TABLE, `ops.hh_response`, `ops.rate_gate` со строкой `hh`, `ops.candidate_vacancy.origin` CHECK NULL/`hh_response`/`hh_bookmark`, индексы `observation_owner_idx`, `observation_fio_trgm`, `candidate_fio_norm_trgm` на функциях `ops.fio_norm`/`ops.hh_raw_fio`, `ruware-agent`, 9 настроек через `ops.change_default`) и `015_comment_any_length.sql` (`-- contract:`, CHECK ≥ 1); 9 тестов T1 в `test_migrate.py`; под новый порог 1 поправлены `test_decisions::test_s13`, `test_vacancies::test_s23`, `test_stages::test_s7_other_needs_comment_from_setting` (ставит порог 100 сам), `test_stages_api` (2 теста), `test_migrate::test_s7_other_comment_min_setting`, `scripts/demo_funnel.py` и `test_demo_funnel.py` (шаг «другое без комментария — 422») · коммит: см. `git log` «T1: …» · доказательство: `pytest tests/test_migrate.py tests/test_release.py -k …` → `16 passed, 85 deselected`; полный набор → `1 failed, 813 passed` (красный только ожидаемый `test_s10_changelog_matches_version`); `ruff check .` → `All checks passed!`; `compat_check.sh v1.3.0` → `796 passed, 10 deselected … Совместимость: тесты v1.3.0 зелёные на миграциях HEAD` · отклонения: (1) в `compat_skip.txt` 7 строк вместо 4 спеки — ещё 3 теста v1.3.0 знают порог «Другое» 100 (`test_stages.py::test_s7_other_needs_comment_from_setting`, `test_stages_api.py::test_s7_failed_and_refused_need_reason`, `test_demo_funnel.py::test_s1_s16_demo_funnel_matches_reference`), причина та же, что у строк спеки, поведение v1.3.0 верное — на ревью; (2) допущения: формат `hh_responses_hours`/`_days` (выше, в Handoff), второй EXCLUDE — одна действующая связь у вакансии портала (спека: PUT и `hh_link` в единственном числе), `kind` отклика без CHECK (значения `response`/`invitation` — в комментарии), поле курсора названо `cursor_at`; (3) T1 поправил тесты и demo_funnel под порог 1 — без этого набор красный; тесты «1 знак принят во всех четырёх местах» остаются за T7.
