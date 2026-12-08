# Журнал: one-step-upgrade

<!-- Здесь факты, а не планы. Статусы задач — только в plan.md. -->

## Handoff

<!-- Перезаписывается в конце каждой сессии и итерации. Здесь всё, что нужно следующей сессии с чистым контекстом. -->

- Этап: 3 — ревью пройдено (request-changes), находки M1, M2, m1–m9 исправлены 2026-12-08 (журнал «ревью-фиксы»); дальше — повторная проверка фиксов главной сессией, затем Этап 4. Было: этап 2 завершён, дальше 3 — ревью (Гейт 1 пройден 2026-12-08: выбор человека «один скрипт», работа автономно до выпуска v1.4.1; plan-reviewer — approve, 16 замечаний внесены)
- Последнее сделанное: T8 — документы выпуска v1.4.1: `ОБНОВЛЕНИЕ_портала.md` раздел 0 «Обновление одной командой»
  (0.1–0.9) и пометки «справка для ручного пути» у разделов 3, 7, 8, 9; `CHANGELOG.md` v1.4.1; `VERSION` = v1.4.1;
  `# руками v1.4.1: первый запуск строкой из тега` в `upgrade.sh`; дополнение AD-8 в `docs/rules/architecture.md`.
  Все задачи T1–T8 — `[x]`. `release.sh v1.4.1 --dry-run` зелёный (журнал T8)
- Следующий шаг: Этап 3 — ревью (`code-reviewer` в свежем контексте: дифф `main...feature/one-step-upgrade`,
  спека S1–S10, безопасность, тесты). Отдельно показать ревью находку T8 о tmux (журнал T8, допущение 4).
  Затем Этап 4: человек/админ прогоняет `upgrade.sh` на пробной установке (v1.3.0 → v1.4.1, повтор, обрыв SSH) —
  агент на сервере ничего не делает; Этап 5 — новый раздел 0 человек читает до тега; письмо человеку (ниже)
- Устройство `upgrade.sh` для следующих задач: действия шагов — `do_step` (`case` по имени шага); строка `STEPS` — `шаг|с версии|раздел|что`; проверка «уже сделано» —
  `status_<шаг>` (таймеры — `status_timer <job>`, юниты в `TIMER_UNIT`), ставит `ST` = done/need/manual/after и
  `ST_NOTE`; статус проверяется заново прямо перед шагом; отчёт — массивы `DONE`/`ALREADY`/`CHECKED`/`MANUAL`
  (`left <раздел> <что>`); вопросы — `ask` (нет ответа/обрыв — «нет»), `TTY_GONE` после HUP; `hr` — hr.cli кодом
  установки с `.env` в окружении вызова, `env_val` — значение .env без вывода. В тестах «изменяющие» вызовы —
  `CHANGING` в `test_upgrade.py`, подмены — `FAKES`; вопросы в терминале — `_pty`/`_env_pty` (ответ — по
  появлению подстроки вопроса), `run` даёт stdin не терминал.
- Важно знать:
  - В конце — письмо человеку на ehnvad84@gmail.com с инструкцией для сисадмина, ссылками, описанием.
  - На сервере разработки систему не меняем: docker, systemctl, sudo, tmux — только подменённые в тестах (образец — tests/test_update.py). Сеть hh не используется.
  - Тесты: `cd server && DATABASE_URL=postgresql://postgres@127.0.0.1:55432/ruware_hr_main_test qa-test .venv/bin/pytest -q -p no:warnings -o addopts=""`; JS — `node --test tests/js/*.test.mjs`; линтер `.venv/bin/ruff check .`; shell — `bash -n`. База — `~/.local/pg16`, порт 55432.
  - С T8 весь набор зелёный: VERSION = v1.4.1, раздел v1.4.1 в `CHANGELOG.md`. Выпуск позже 2026-12-08 — поправить дату раздела до `release.sh`.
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
- 2026-12-08 · T3 · шаг `env` в `server/scripts/upgrade.sh`: `do_env` — недостающие имена (`env_missing`, разбор в
  bash) по одному; подсказка — ближайший комментарий над переменной в `.env.example` цели (`# --- база` → `# база`);
  `ENV_DEFAULTS` из 7.3 (`EMBED_MODEL`, `EMBED_TIMEOUT_S`, `LLM_BASE_URL`, `LLM_MODEL`), `EMBED_BASE_URL` —
  `http://127.0.0.1:$TEI_PORT/v1` только у ответившей службы; секрет (`DATABASE_URL`, `*KEY*|*SECRET*|*TOKEN*|
  *PASSWORD*`) — `read -rs`, без умолчания; `env_bad`: `'`, `\`, управляющие знаки — повтор, `EMBED_BASE_URL`/
  `LLM_BASE_URL` — только `http(s)://`; Enter без умолчания — «руками 7.3: <имя>»; `env_append` — копия + строка
  `ИМЯ='значение'` → 600 → `mv`; без терминала или после обрыва — «руками 7.3: <имя> — нет терминала»; в отчёт —
  только имена («сделано: строки server/.env: дописаны …»). 12 тестов `test_s5_*` в `test_upgrade.py` · коммит
  «T3: шаг env…» · отклонения/допущения: `EMBED_*` не спрашиваются, пока служба не ответила (спека S4, критерий
  T4), в отчёт — «руками 7.3: EMBED_… — после службы bge-m3 (7.1)»; перевод строки в `read -r` попасть не может —
  тест вводит `^V^M` (литерал CR), отказ на любые управляющие знаки; NUL bash в переменной не держит; `read`
  провалился (конец ввода, обрыв) — у имени «руками 7.3 … нет ответа», следующие имена спрашиваются так же;
  `.env` без перевода строки в конце — перед дозаписью добавляется `\n`; в фикстуре `run` stdin — пустой канал
  (не терминал pytest); `test_s10_yes_tmux_without_question` отвечает на вопросы `.env`. Красное: `pytest
  tests/test_upgrade.py -k "s5 or yes_tmux"` — 12 failed, 1 passed. Доказательство: `pytest tests/test_upgrade.py` —
  36 passed; полный `pytest` — 1034 passed in 221.05s; JS — pass 539, fail 0; `ruff check .` — All checks passed!;
  `bash -n scripts/upgrade.sh` — ок
- 2026-12-08 · T4 · константы выпуска (сеть, без docker, 2026-12-08): `TEI_TAG=cpu-1.9.4` — выпуск TEI v1.9.4 от
  2026-09-15T09:28Z (api.github.com/repos/huggingface/text-embeddings-inference/releases; v1.10.0 от 2026-11-25 —
  13 дней, моложе двух недель; v1.10.1 — 2026-12-02); `TEI_DIGEST=sha256:2538ea1c9640d3763b15af668039d24172d063b42337b0c27796fc2be180c78d`
  — заголовок `Docker-Content-Digest` манифеста `cpu-1.9.4` в ghcr.io (анонимный токен `ghcr.io/token`, Accept — OCI
  index/manifest list); тот же digest у `cpu-1.9`; это OCI index (linux/amd64 + attestation), sha256 тела совпал с
  заголовком; `BGE_REVISION=5617a9f61b028005a4858fdac845db406aefb181` — поле `sha` huggingface.co/api/models/BAAI/bge-m3
  (lastModified 2024-07-03). Шаг `tei` в `server/scripts/upgrade.sh`: `do_tei` — `docker info` без sudo (нет Docker
  или прав — «руками 7.1», дальше), `docker inspect` состояния `ruware-bge-m3` (есть, не `running` — `docker start`
  без `pull` и trivy), порт занят чужим по `ss -ltn` — «руками 7.1», `pull` по digest с одним повтором, `tei_trivy`,
  `mkdir -p TEI_DATA`, `run` по спеке (`-p 127.0.0.1:PORT:80`, `--cpus`, `--revision`), `docker port` не только
  127.0.0.1 — `rm -f` (свой) или `stop` (прежний), `/health` раз в 10 с до `TEI_WAIT_MIN`, проба `/embeddings`;
  `update.conf`: `TEI_WAIT_MIN`/`TEI_CPUS`/`TEI_DATA` с проверкой (иначе выход 2), умолчания по спеке;
  `update.conf.example` — раздел bge-m3 с четырьмя закомментированными строками. 22 теста `test_s4_*`; подмены
  docker/trivy/ss/curl `/health` в `FAKES` (служба «запущена» — файл `$CALLS.tei`) · коммит «T4: шаг tei…» ·
  отклонения/допущения: trivy — один прогон `--severity CRITICAL,HIGH --format template` (шаблон считает CRITICAL и
  HIGH, по документации trivy, Context7) без `--exit-code 1`: иначе находки и сбой базы trivy не различить (оба —
  выход 1); у отвечающей службы `docker inspect` не вызывается (критерий плана сильнее строки спеки «в отчёт — её
  digest»); HIGH — в «проверено» со словом «проверить» (не в «осталось руками» — иначе выход 3 почти всегда);
  принятый CRITICAL — в «проверено» «запуск принят админом (риск)»; `docker port` проверяется и у запущенного заново
  прежнего контейнера (тот же риск AML.T0024), прежний не удаляется, а останавливается; настоящий trivy шаблон на
  сервере разработки не прогонялся (trivy нет, систему не меняем) — проверка на пробной установке (Этап 4).
  Красное: `pytest tests/test_upgrade.py` — 21 failed, 37 passed (`test_s4_service_answers_no_docker` зелёный сразу:
  проверка «уже сделано» была с T2). Доказательство: `pytest tests/test_upgrade.py tests/test_update.py` — 84 passed;
  полный `pytest` — 1056 passed in 220.00s; JS — pass 539, fail 0; `ruff check .` — All checks passed!; `bash -n
  scripts/upgrade.sh` — ок
- 2026-12-08 · T5 · `server/scripts/upgrade.sh`: шаг `update` — `bash server/scripts/update.sh $LATEST` с выводом на
  экран и в `$BACKUP_DIR/.update-out.*` (tee с игнорируемым HUP), выход ≠ 0 — «руками 3: update.sh не прошёл (выход
  N): <последняя строка>», дальше шаги не идут, отчёт с разделом «вывод update.sh», выход 1; «уже установлена» и
  дописан `.env` — `STOP_CMD`, `START_CMD`, ожидание `CHECK_URL` версией `LATEST` до `START_WAIT_S`; таймеры —
  `systemctl --user show -p FragmentPath --value ruware-hh-daily.service`, копия с новой `Description` и `hr.cli run
  <задача>` вместо `collect_hh_daily`, `.timer` из `TIMER_SPEC`, `daemon-reload`, `enable --now`; юнит есть
  (FragmentPath или файл в `~/.config/systemd/user`) — только `enable --now`; образца нет — «руками 7.4»; `TIMERS` —
  только включённые, одна строка `TIMERS=` (`"…"`, `'…'`, слово), `bash -n` нового файла, копия
  `$BACKUP_DIR/update.conf.bak` 600, подмена через временный файл в `server/` и `mv`, 600; `rescore_all` — по `job-done`
  (0 — уже сделано, 6 — `hr.cli run rescore_all` с игнорируемым HUP, 1 — «руками 9.4»), «уже идёт» — «руками 9.4 …
  повторите upgrade.sh». 13 тестов `test_s6_*`/`test_s7_*`; в фикстуре — заглушка update.sh («уже установлена» по
  `git describe`, `UPDATE_SWITCH` переключает код и venv, `UPDATE_RC` — причина в stderr), подменённый `systemctl`
  (`show`, `enable` → `$CALLS.enabled`), `curl` `/api/version` (`API_VERSION`), `hr.cli run` (`RUN_BUSY`) · коммит
  «T5: …» · отклонения/допущения: `status_update` — «нужно» и при отметке `.releases/updating` (прерванный update.sh,
  `update.sh:146-157`) и при дописанном `.env` у стоящей версии (иначе перезапуск не случился бы); перезапуск не
  прошёл — «руками 3», шаги после идут дальше; `TIMERS` при выключенном таймере не меняется и отдельной строки
  «руками» не даёт (её уже дал шаг таймера); юниты пишутся 644 (как обычно у systemd); rescore_all и tee игнорируют
  HUP — обрыв SSH не прерывает переоценку, у update.sh обработка обрыва своя (не меняли). Красное: `pytest
  tests/test_upgrade.py` — 10 failed, 62 passed (4 новых зелёные сразу: `job-done` 0/1, нет строки `TIMERS=`, без
  правки `.env` нет перезапуска — проверки статуса были с T2). Доказательство: `pytest tests/test_upgrade.py
  tests/test_update.py` — 98 passed; полный `pytest` — 1070 passed in 247.94s; JS — pass 539, fail 0; `ruff check .`
  — All checks passed!; `bash -n scripts/upgrade.sh` — ок
- 2026-12-08 · T6 · `server/scripts/upgrade.sh`: после шагов (если update.sh прошёл) — `hr.cli version` (код =
  `LATEST` и «неприменённых нет», иначе «руками 3»); `hr.cli hh-selftest` разбором строк: нет «hh отвечает, токен
  действует» — «руками 9.2 … hh-auth», «Отклики … ЗАКРЫТЫ» — «руками 9.2: у учётки hh нет групп <группы>», «Поиск …
  ЗАКРЫТ» — 9.2, в «проверено» — только «Услуга API …» и «Просмотров резюме …» (счётчики для 9.5); векторы (цель ≥
  v1.2.0): по `EMBED_BASE_URL`, пуст при ответившей службе — «руками 7.3», не отвечает — 7.1 (если 7.1 уже есть — не
  дублируется); модель — если `LLM_BASE_URL` задан: `curl -sf -m 10 -K - <url>/models`, ключ строкой `header =
  "Authorization: Bearer …"` из stdin, `LLM_MODEL` среди `"id"` — иначе «руками 7.5»; `systemctl --user list-timers
  --no-legend` — таймеры STEPS для `LATEST` и все из `TIMERS` (после дозаписи), нет — «руками 7.4/9.3»; журнал
  установки `hr.cli job-record upgrade --stats '{from,to,steps:{шаг:итог},tei_digest,bge_revision,trivy}'`; отчёт —
  постоянная строка «руками: 7.5, 8.2, 8.4 (…funnel-carry), 9.1 (…), 9.5 (…), 9.6 (…)» последней в «осталось
  руками» и строка образа@digest, весов, trivy. 15 тестов `test_s8_*` и `test_s6_update_fails_no_checks_*` ·
  коммит «T6: …» · отклонения/допущения: постоянная строка выхода 3 не даёт (иначе «всё прошло — выход 0» из
  критерия недостижим); при `FAILED` проверки не идут (стоит прежняя версия), журнал — `job-record --failed`;
  ошибка `job-record` без `FAILED` — «руками 3»; текст ошибки `hh-selftest` в отчёт не идёт (только группы и
  счётчики, спека «Безопасность»); значения `.env` (адреса, модель) в отчёт не пишутся; в фикстуре `ENV_FULL` теперь
  с `EMBED_BASE_URL='http://127.0.0.1:8081/v1'` (иначе «всё сделано» давало 7.3), проверки «trivy не вызывался» —
  по строкам `trivy …` журнала (в `job-record` есть ключ `"trivy"`). Красное: `pytest tests/test_upgrade.py` — 14
  failed, 72 passed. Доказательство: `pytest tests/test_upgrade.py tests/test_update.py` — 112 passed; полный
  `pytest` — 1084 passed in 292.93s; JS — pass 539, fail 0; `ruff check .` — All checks passed!; `bash -n
  scripts/upgrade.sh` — ок
- 2026-12-08 · T7 · `server/tests/test_upgrade.py`: фикстура разделена — `_install(tmp_path, real_update)`, `up` и
  `up_real` (настоящий `update.sh` в тегах, venv с `.ruware-requirements`, `CHECK_URL` file://, `START_WAIT_S=0`);
  подмена hr.cli: `migrate` (`MIGRATE_SLEEP`), `run` (`RUN_SLEEP`, отметка `$CALLS.ran`). 4 теста:
  `test_s3_real_update_from_v130_all_steps_then_rerun_nothing` (pty, ответы .env; выход 0, все шаги в «сделано»,
  `release-record --kind update --from v1.3.0`; второй прогон — выход 0, `_changes` пуст, нет stop/start/migrate,
  все `STEPS` в «уже сделано», .env, update.conf и юниты байт в байт), `test_s10_hangup_during_rescore_all_…` (pty,
  мастер закрыт, SIGHUP группе во время `hr.cli run rescore_all`), `test_s10_killed_during_update_sh_rerun_finishes`
  (SIGKILL группе на миграции: код на v1.4.1, отметка `.releases/updating`, портал остановлен; повтор — «доведено»,
  `--from v1.3.0`, отметки нет, start один), `test_s3_lock_steps_cover_changelog_manual_steps`. `server/scripts/
  upgrade.sh`: у `rescore_all` `trap '' HUP` — первой командой самой подстановки; `do_update` при `CUR` = `LATEST` —
  «код и база: установка vX доведена»; пометка `# руками v1.3.0: проверка «Воронки» и «Отчёта» (8.2), мануалы` ·
  коммит «T7: …» · отклонения/допущения: пометка `# руками v1.3.0` по плану — в T8, поставлена здесь: без неё замок
  T7 красный, а критерий T7 — полный pytest зелёный; `# руками v1.4.1` оставлена T8 (v1.4.1 в `CHANGELOG.md` ещё нет);
  «Ручные шаги» из одного «Нет.»/«—» замок считает пустыми; повтор после SIGHUP: первый прогон сам доводит
  переоценку до конца (выход 0), повтор — «уже сделано». Красное: `pytest tests/test_upgrade.py -k "real_update or
  hangup_during_rescore or killed_during or lock_steps"` — 3 failed, 1 passed (SIGHUP: выход 3, «руками 9.4:
  переоценка базы не прошла (выход 129)» при дошедшей переоценке; убитый: «код и база: v1.4.1 → v1.4.1»; замок:
  «v1.3.0: «Ручные шаги» в CHANGELOG.md, а в upgrade.sh нет шага или пометки»; сквозной с настоящим update.sh зелёный
  сразу). Доказательство: `pytest tests/test_upgrade.py tests/test_update.py` — 116 passed; полный `pytest` — 1088
  passed in 284.50s; JS — pass 539, fail 0; `ruff check .` — All checks passed!; `bash -n scripts/upgrade.sh` — ок
- 2026-12-08 · T8 · `ОБНОВЛЕНИЕ_портала.md`: шапка (с v1.4.1 — одна команда, разделы 3 и 7–9 — справка; репетиция
  была у `update.sh`/`rollback.sh`, `upgrade.sh` на настоящем сервере ещё не прогонялся) и новый раздел 0 «Обновление
  одной командой» перед разделом 1 (номера 1–9 не сдвигались: на них ссылаются отчёт `upgrade.sh` и тесты): совет —
  сначала пробная установка; 0.1 что нужно заранее (v1.1.0+, `update.conf`, ключ GitHub, пользователь служб, Docker
  без sudo, tmux, trivy, время, необязательные `TEI_*`); 0.2 первый запуск строкой из тега v1.4.1; 0.3 обычный
  запуск и `--yes`, «Установлена последняя версия»; 0.4 вопросы — tmux, план и «Начать? [д/Н]», строки `.env`
  (умолчание, секреты без эха, Enter — «руками 7.3», отказ на `'` `\`, `http(s)://`), CRITICAL у trivy; 0.5 таблица
  шагов и чего скрипт не делает; 0.6 отчёт (путь, как открыть последний, разделы) и коды 0/3/1/2 с признаками в
  отчёте; 0.7 таблица «руками <раздел> → что делать», постоянная строка 7.5, 8.2, 8.4, 9.1, 9.5, 9.6 с расшифровкой,
  отказы до начала (выход 1 и 2); 0.8 обрыв SSH (`tmux attach -t ruware-upgrade`, без tmux — `upgrade.log`,
  убитый — повторный запуск); 0.9 только на сайте hh (группы 1 и 3 — администратор аккаунта hh, токен — `hh-auth`,
  поиск — менеджер hh). У разделов 3, 7, 8, 9 — строка «Справка для ручного пути». `CHANGELOG.md` — раздел v1.4.1
  (что нового; миграций нет; `.env` — новых нет, необязательные `TEI_*` в `update.conf`; ручной шаг — первый запуск
  строкой из тега; откат на v1.4.0 — да, служба и таймеры остаются). `VERSION` = v1.4.1. `server/scripts/upgrade.sh`
  — пометка `# руками v1.4.1: первый запуск строкой из тега` (замок T7 её требует). `docs/rules/architecture.md` —
  дополнение AD-8 (выпуск с «Ручными шагами» → строка `STEPS` или `# руками`, замок-тест). Справка `guide.js` и
  мануалы рекрутера и руководителя не менялись — инструмент админа, портал тот же (решение спеки, исключение из
  conventions.md) · коммит «T8: …» · отклонения/допущения: (1) дополнение AD-8 внесено в `docs/rules/architecture.md`
  сейчас, а не на ретро, как писал план, — по поручению главной сессии (решение спеки «→ architecture.md»);
  (2) `VERSION` записан в коммите задачи, хотя план говорит «руками не править», — как v1.4.0 (T16 hh-integration) и
  раньше: без этого `test_s10_changelog_matches_version` красный, `release.sh` допускает VERSION = тегу; (3) новый
  раздел — номер 0, чтобы не сдвигать номера разделов, на которые ссылаются строки отчёта; (4) находка для ревью (код
  не менялся, T8 — документы): `exec tmux new -A -s ruware-upgrade … bash <копия>` — по концу скрипта окно tmux
  закрывается сразу (у tmux `remain-on-exit` выключен), отчёт с экрана пропадает, а код выхода остаётся у
  внутреннего процесса; в разделе 0.6 — как открыть последний отчёт файлом и как узнать итог по отчёту без кода
  выхода; поправить ли скрипт (ждать Enter в конце внутри tmux) — решить на ревью; (5) дата раздела v1.4.1 —
  2026-12-08 (день сборки). Доказательство: замок `pytest tests/test_upgrade.py -k lock_steps` — 1 passed;
  полный `pytest` — 1088 passed in 304.75s; JS — tests 539, pass 539, fail 0; `ruff check .` — All checks passed!;
  `pip-audit -r requirements.txt` — No known vulnerabilities found; `bash -n scripts/upgrade.sh` — ок.
  Выпуск (после коммита задачи, `DATABASE_URL` на `ruware_hr_main_test`): `bash server/scripts/release.sh v1.4.1
  --dry-run` — rc=0: `раздел есть; новые миграции: нет` · `прошлый тег: v1.4.0; VERSION: v1.4.1` · `All checks
  passed!` · `1088 passed, 1 warning in 294.83s` · `No known vulnerabilities found` · `исключено законных падений: 11
  (server/tests/compat_skip.txt)` · `980 passed, 10 deselected` · `Совместимость: тесты v1.4.0 зелёные на миграциях
  HEAD` · `новых миграций нет` · `проверка без коммита (--dry-run): все шаги прошли, VERSION и замок возвращены`;
  после прогона `git status --porcelain` пусто. Журнал дописан в коммит T8 через `--amend` (dry-run требует чистое
  дерево).
- 2026-12-08 · ревью-фиксы Этапа 3 (debugger) · коммиты: «docs one-step-upgrade: ревью Этапа 3»; M1 «fix: upgrade.sh в
  tmux — код выхода и причина доходят до внешней команды» — tmux без `exec`, итог через `$BACKUP_DIR/.upgrade-rc`
  (код, «причина: …», «отчёт: …»), внутри `trap on_exit EXIT` с `read -t 3600` «Enter — закрыть окно», внешняя
  команда печатает «upgrade.sh в tmux закончил: выход N» и выходит с N; файла нет (окно отключили) — выход 1 и
  `tmux attach`; подменённый tmux, как настоящий, возвращает 0; M2 «fix: код нового тега upgrade.sh исполняется
  только после «д»» — если `upgrade.sh` в теге `LATEST` отличается от запущенного (`cmp`), до `exec` строка «стоит vA →
  последняя vX (коммит <short>, тег от <дата>)» и `[д/Н]`, «н» — выход 0; m1 — запись в `server/` и каталог `.env`
  до изменений, закрытый `~/.config/systemd/user` — «руками 7.4»; m2 — `TIMERS='…'` остаётся в одинарных кавычках;
  m3 — раздел 0.8 и CHANGELOG: без tmux обрыв во время `update.sh` отменяет обновление (выход 1), повтор доводит;
  в отчёте причина теперь «обрыв SSH — обновление отменено» и путь к `update.log` (раньше — последняя строка до
  обрыва «== 6/9 …»); m6 — `tei_digest` в отчёте и `job-record` — образ работающей службы (`docker inspect` +
  `RepoDigests`, иначе «неизвестен»), digest выпуска — `tei_release_digest`; группа m4, m5, m7, m8, m9 — строка
  первого запуска через `mktemp`, «нет доступа к GitHub или тег переписан», статус спеки, советы про Docker ≥ 28 и
  каталог весов в 0.1. Каждый фикс — с тестом, красным без него (кроме m5, m8, m9 — только документы). Отклонения:
  (1) `test_s4_service_answers_no_docker` ослаблен до «нет изменяющих вызовов docker» — прежний тест требовал
  отсутствия `docker inspect`, что противоречило S4; (2) на «н» в вопросе о новом теге — выход 0 (по поручению), на
  «н» в «Начать?» — по-прежнему 1; (3) подпись тегов (`git verify-tag`) и ключ `--to vX.Y.Z` не делались — отдельное
  решение. Доказательство: полный `pytest` — 1102 passed in 326.96s; JS — tests 539, pass 539, fail 0;
  `ruff check .` — All checks passed!; `bash -n scripts/*.sh` — ок.
