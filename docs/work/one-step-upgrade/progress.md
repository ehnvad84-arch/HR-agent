# Журнал: one-step-upgrade

<!-- Здесь факты, а не планы. Статусы задач — только в plan.md. -->

## Handoff

<!-- Перезаписывается в конце каждой сессии и итерации. Здесь всё, что нужно следующей сессии с чистым контекстом. -->

- Этап: 2 — разработка (Гейт 1 пройден 2026-12-08: выбор человека «один скрипт», работа автономно до выпуска v1.4.1; plan-reviewer — approve, 16 замечаний внесены)
- Последнее сделанное: T2 — каркас `server/scripts/upgrade.sh` (ключи, update.conf, запись, fetch, повтор из тега,
  tmux, замок `.upgrade.lock` fd 8, HUP → `upgrade.log`, таблица `STEPS` со статусами по факту, план, отчёт) и
  фикстура `server/tests/test_upgrade.py` (теги v1.0.0…v1.4.1, подмены в `fakebin`, журнал `calls.log`, `_pty`)
- Следующий шаг: T3 — шаг `env`: заменить в `upgrade.sh` заглушку `do_step` для `env` (сейчас все действия шагов —
  «руками <раздел>»); T4–T5 так же заменяют `tei`, `update`, таймеры, `timers_conf`, `rescore_all`
- Устройство `upgrade.sh` для следующих задач: строка `STEPS` — `шаг|с версии|раздел|что`; проверка «уже сделано» —
  `status_<шаг>` (таймеры — `status_timer <job>`, юниты в `TIMER_UNIT`), ставит `ST` = done/need/manual/after и
  `ST_NOTE`; статус проверяется заново прямо перед шагом; отчёт — массивы `DONE`/`ALREADY`/`CHECKED`/`MANUAL`
  (`left <раздел> <что>`); вопросы — `ask` (нет ответа/обрыв — «нет»), `TTY_GONE` после HUP; `hr` — hr.cli кодом
  установки с `.env` в окружении вызова, `env_val` — значение .env без вывода. В тестах «изменяющие» вызовы —
  `CHANGING` в `test_upgrade.py`, подмены — `FAKES`.
- Важно знать:
  - В конце — письмо человеку на ehnvad84@gmail.com с инструкцией для сисадмина, ссылками, описанием.
  - На сервере разработки систему не меняем: docker, systemctl, sudo, tmux — только подменённые в тестах (образец — tests/test_update.py). Сеть hh не используется.
  - Тесты: `cd server && DATABASE_URL=postgresql://postgres@127.0.0.1:55432/ruware_hr_main_test qa-test .venv/bin/pytest -q -p no:warnings -o addopts=""`; JS — `node --test tests/js/*.test.mjs`; линтер `.venv/bin/ruff check .`; shell — `bash -n`. База — `~/.local/pg16`, порт 55432.
  - До задачи документов ожидаемо может быть красным `test_s10_changelog_matches_version`.
  - Тяжёлые команды — только с префиксом `qa-test`. `.env*` агентам закрыт.
  - Не убивать процессы `pkill -f`/`kill $(pgrep -f …)` с шаблоном, совпадающим со своей командной строкой.

## Журнал

<!-- Только добавлять, сверху вниз: дата · задача · что сделано · коммит · отклонения от плана или спеки. -->
- 2026-12-08 · T1 · `hr.cli job-done <job> --after-crossing vX.Y.Z` → `release.job_done_after_crossing` (статус
  `not_needed`/`done`/`needed`), `release.parse_version`; 8 тестов `test_s*_job_done_*` в `test_release.py` ·
  коммит «T1: hr.cli job-done --after-crossing» · допущения: прогон в счёт, если начат (`started_at`) позже
  `finished_at` перехода, удачен и завершён — прогон, начатый до перехода, шёл на старом коде; неверная версия в
  аргументе — выход 2 (argparse), записи журнала с нечисловой версией переходом не считаются; база недоступна —
  `psycopg.Error` (в т.ч. `PoolTimeout`) → выход 1, текст без адреса базы. Доказательство:
  `pytest tests/test_release.py -k job_done` — 8 passed; полный `pytest` — 998 passed in 191.30s; JS — pass 539,
  fail 0; `ruff check .` — All checks passed!
- 2026-12-08 · T2 · каркас `server/scripts/upgrade.sh` (755): `--yes` (иное — 2), корень и `update.conf` как
  `update.sh` (нет — 2 и раздел 2.6), `test -w` для `ROOT`, `.env`, `BACKUP_DIR` (ближайший существующий каталог) до
  изменений, `git fetch` (провал — «GitHub … 2.1», выход 1), `LATEST` по `sort -V`, повтор из тега `LATEST`, отказы
  `CUR` (нет тега, < v1.1.0, `.venv` не ссылка — раздел 2; `CUR` > `LATEST`), tmux до замка (`exec tmux new -A -s
  ruware-upgrade -c ROOT env … bash <копия> <ключи>`), `flock -n` fd 8 на `.upgrade.lock`, HUP → `upgrade.log`,
  план со статусами `STEPS` по факту и при `CUR` = `LATEST`, `[д/Н]`, отчёт `upgrade-<дата>.txt` 600, хранится 10,
  выход 0/3; `test_upgrade.py` — 24 теста · коммит «T2: каркас upgrade.sh…» · допущения: действия шагов в T2 —
  заглушка «руками <раздел>: <что>» (наполняют T3–T5); статус `update` «уже сделано» — `HEAD` = `LATEST` и ссылка
  `.venv` на `.venvs/LATEST`; `rescore_all` до обновления — «проверю после обновления» (`job-done` есть только с
  v1.4.1); подтверждение спрашивается, только если есть «нужно»; при «н» отчёт не пишется; ответ читается из stdin
  и без терминала (конец ввода — «нет»); каталог `BACKUP_DIR` создаётся перед замком (после вопросов о tmux);
  временная копия из тега удаляется при выходе, а при `-A` к уже идущей сессии остаётся в `TMPDIR`; tmux получает
  `RUWARE_*` через `env` в команде (сервер tmux окружение клиента не берёт); тест «tmux нет» — PATH из подмен и
  ссылок на системные команды без tmux. Тесты и скрипт писались в одной итерации (красное — отсутствие скрипта).
  Доказательство: `pytest tests/test_upgrade.py` — 24 passed; полный `pytest` — 1022 passed in 214.12s; JS — pass
  539, fail 0; `ruff check .` — All checks passed!; `bash -n scripts/upgrade.sh` — ок
