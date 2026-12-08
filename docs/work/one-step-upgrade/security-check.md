# Security-check: one-step-upgrade

**Вердикт:** fail. Один пункт fail: OWASP A08 (находка M2, уровень major, не blocker). Остальное — pass или n/a.

Область проверки: `server/scripts/upgrade.sh`, `hr.cli job-done` (`release.job_done_after_crossing`),
`update.conf.example`, `ОБНОВЛЕНИЕ_портала.md` раздел 0. Портал, маршруты, роли и вызовы LLM в диффе не
менялись. Файлы `.env*` не читались; имена секретов сверены по `hr/config.py`.

## Базовый минимум

- [x] В диффе и истории ветки нет секретов. В тестах только метки вроде `метка-секрет` и `k`. Адрес
  `10.20.10.6:11434` (внутренняя модель заказчика) — умолчание `LLM_BASE_URL`, он уже был в
  `ОБНОВЛЕНИЕ_портала.md` на main, это не секрет.
- [x] `.env` не в индексе. `.gitignore` (`.env`, `.env.*`, `!.env.example`), `.cursorignore` и deny
  `Read(./.env)`, `Read(./.env.*)` в `.claude/settings.json` на месте. Временный `server/.env.upgrade.*` закрыт
  `.env.*`.
- [x] Нет доступа к продакшну: агент `upgrade.sh` по-настоящему не запускал (тесты на подменах, `HOME` и `PATH`
  временные). Прод-ключей и команд деплоя нет. Запуск на сервере — дело админа (Этап 4).
- [x] Права минимальные: `sudo` не вызывается (в тестах подмена `sudo` роняет тест); systemd только `--user`;
  Docker только для пользователя, уже состоящего в группе `docker` (это права root — решение админа, описано в
  спеке и 0.1). Отчёт, копия `update.conf.bak`, `update.conf`, `.env`, `upgrade.log` — 600 (`umask 077`). Ключ
  модели передаётся через `curl -K -` из stdin, в `ps` его нет (тест `test_s8_model_ok_key_via_stdin_not_args`).
- [x] Сканеры запущены (ниже). Snyk не запускался.

## Сканеры

| Инструмент | Команда | Результат |
|---|---|---|
| Snyk — зависимости (SCA) | `snyk test` | не запускался: Snyk не установлен и заменён `pip-audit` решением человека 2026-10-29 (security.md п. 5) |
| Snyk — код (SAST) | `snyk code test` | не запускался (то же) |
| pip-audit | `pip-audit -r requirements.txt` (из `server/`) | No known vulnerabilities found; новых зависимостей нет |
| shellcheck | `shellcheck scripts/upgrade.sh` | не запускался: не установлен; `bash -n` — ок |
| agentshield | `agentshield scan --path .` | не требуется: `.claude/`, хуки, MCP, скиллы и плагины в диффе не менялись |
| trivy (образ TEI) | `trivy image … @sha256:2538ea1c…` | не запускался: trivy на сервере разработки нет. Шаблон подсчёта CRITICAL/HIGH на настоящем trivy не проверен — Этап 4 |
| Claude Code Security / `/security-review` | запускает главная сессия | — |

## OWASP Top 10 (2021)

| Пункт | Результат | Где |
|---|---|---|
| A01 Broken Access Control | n/a | маршруты и `role_permission` не менялись |
| A02 Cryptographic Failures | pass | секреты `.env` вводятся без эха (`read -rs`), файл 600, атомарный `mv`; значения не попадают в вывод, отчёт и журнал подмен (`test_s5_secret_and_database_url_not_echoed`, `test_s8_*`) |
| A03 Injection | pass | ввод в `.env` пишется как `ИМЯ='…'`, `'`, `\` и управляющие знаки отклоняются (`env_bad`, `upgrade.sh:369-377`; тест `test_s5_value_not_executed`); SQL в `job_done_after_crossing` — плейсхолдеры `%s`; имена тегов фильтруются по `^v[0-9]+\.[0-9]+\.[0-9]+$`. Замечание m2: `TIMERS='…$…'` переписывается в двойные кавычки (файл админа, minor) |
| A04 Insecure Design | pass | граница «агент не трогает прод» соблюдена; trivy CRITICAL — запуск только по явному «д» человека |
| A05 Security Misconfiguration | pass | служба только `127.0.0.1`, `docker port` проверяется, иначе контейнер удаляется или останавливается; `update.conf` с записью для других не исполняется (выход 2). Нужна проверка m5: Docker < 28 и доступ к `127.0.0.1`-порту из соседнего сегмента |
| A06 Vulnerable and Outdated Components | pass | образ TEI по digest выпуска (`pull` и `run` только `…@sha256:`), trivy до запуска; pip-audit чист |
| A07 Identification and Authentication Failures | n/a | аутентификация портала не менялась |
| A08 Software and Data Integrity Failures | **fail (major, M2)** | `upgrade.sh:85-91`: код наибольшего неподписанного тега с GitHub исполняется до плана и до подтверждения; мера спеки «номер и коммит в плане до подтверждения» (`feature-spec.md:206`) не работает. Вес выпуска закреплён по ревизии, образ — по digest (pass) |
| A09 Security Logging and Monitoring Failures | pass | `hr.cli job-record upgrade` (digest, ревизия, итог trivy, итог шагов), отчёт-файл 600, хранятся 10; принятый CRITICAL записывается в отчёт и журнал |
| A10 SSRF | n/a | адреса (`EMBED_BASE_URL`, `LLM_BASE_URL`) задаёт админ; для двух адресов — только `http(s)://` |

## OWASP LLM Top 10 (2025)

| Пункт | Результат | Где |
|---|---|---|
| LLM01 Prompt Injection | n/a | новых вызовов модели нет; `GET /models` без данных |
| LLM02 Sensitive Information Disclosure | pass | отчёт без ФИО, контактов и значений `.env`; из `hh-selftest` в отчёт идут только группы и счётчики (`upgrade.sh:668-687`); проба векторов шлёт слово «проверка» |
| LLM03 Supply Chain | pass | `TEI_DIGEST` (OCI index cpu-1.9.4, выпуск не моложе двух недель), `BGE_REVISION` — полный коммит; `update.conf` их не переопределяет (`test_s4_constants_format`, `test_s4_pull_and_run_by_digest_localhost_only`). Замечание: при сбое trivy служба запускается без проверки CRITICAL — так решено в спеке, в отчёте «руками 7.2» |
| LLM04 Data and Model Poisoning | pass | `--revision $BGE_REVISION` закрепляет веса BAAI/bge-m3 |
| LLM05 Improper Output Handling | n/a | — |
| LLM06 Excessive Agency | n/a | агентов и инструментов модели в диффе нет |
| LLM07 System Prompt Leakage | n/a | — |
| LLM08 Vector and Embedding Weaknesses | pass | служба векторов только на `127.0.0.1` с проверкой `docker port`; нужна проверка m5 (Docker < 28) |
| LLM09 Misinformation | n/a | — |
| LLM10 Unbounded Consumption | pass | `--cpus $TEI_CPUS` (все ядра, кроме двух), ожидание ограничено `TEI_WAIT_MIN`, `curl -m` везде |

## OWASP Agentic AI Threats

| Пункт | Результат | Где |
|---|---|---|
| T1 Memory Poisoning | n/a | память агентов не менялась |
| T2 Tool Misuse | n/a | инструментов агента в диффе нет |
| T3 Privilege Compromise | pass | `sudo` не вызывается; права только пользователя служб; Docker — только если пользователь уже в группе `docker` |
| T4 Resource Overload | pass | ограничение ядер у службы, замок `.upgrade.lock` — один запуск на установку |
| T5 Cascading Hallucination Attacks | n/a | — |
| T6 Intent Breaking & Goal Manipulation | n/a | — |
| T7 Misaligned & Deceptive Behaviors | n/a | — |
| T8 Repudiation & Untraceability | pass | `job-record upgrade`, отчёт-файл, `release-record` в `update.sh`; решение человека о CRITICAL записывается |
| T9 Identity Spoofing & Impersonation | n/a | — |
| T10 Overwhelming Human in the Loop | pass | вопрос только на CRITICAL; HIGH уходит в «проверить» без вопроса (решение спеки) |
| T11 Unexpected RCE and Code Attacks | pass | значения `.env` не исполняются (тест), `update.conf` проверяется на права до `source`. RCE через подмену тега отнесена к A08 (M2) |
| T12 Agent Communication Poisoning | n/a | — |
| T13 Rogue Agents in Multi-Agent Systems | n/a | — |
| T14 Human Attacks on Multi-Agent Systems | n/a | — |
| T15 Human Manipulation | n/a | — |

## MITRE ATLAS (модель угроз спеки)

| Техника | Результат | Где |
|---|---|---|
| AML.T0010 ML Supply Chain Compromise | pass | образ по digest, trivy до запуска, CRITICAL — только по «д» человека |
| AML.T0018 Backdoor ML Model | pass | ревизия весов закреплена полным коммитом, пишется в отчёт и журнал |
| AML.T0024 Exfiltration via ML Inference API | pass, нужна проверка | `-p 127.0.0.1:…` и проверка `docker port`; версия Docker на сервере (m5) |

## Находки

| # | Уровень | Где | Проблема и риск | Минимальный фикс |
|---|---|---|---|---|
| M2 | major | `server/scripts/upgrade.sh:85-91`; `feature-spec.md:206`; `ОБНОВЛЕНИЕ_портала.md:76` | Код наибольшего неподписанного тега `v*` исполняется до плана и до подтверждения. Тот, кто может пушить теги (утёкший токен разработчика), получает исполнение кода на рабочем сервере под пользователем служб из группы `docker` при следующем `upgrade.sh`, даже если админ ответит «н». Мера спеки «номер и коммит в плане до подтверждения» не работает | До `exec` из тега — строка «последняя версия: vX (коммит …), стоит vA» и `[д/Н]` (с `--yes` — без вопроса); при желании `--to vX.Y.Z` и `git verify-tag`. Модель угроз в спеке поправить |
| m4 | minor | `ОБНОВЛЕНИЕ_портала.md:51`; `CHANGELOG.md:41` | фиксированное имя `/tmp/ruware-upgrade.sh` в строке первого запуска; нужна проверка: есть ли на сервере другие локальные пользователи и `fs.protected_regular` | `f=$(mktemp) && git show … >"$f" && bash "$f"` |
| m5 | minor | `server/scripts/upgrade.sh:339-351` | нужна проверка: Docker < 28 мог открывать опубликованный на `127.0.0.1` порт соседям по сегменту | проверить `docker version`, если меньше 28 — «проверить» в отчёте |
| m2 | minor | `server/scripts/upgrade.sh:534,540` | `TIMERS='…$…'` → двойные кавычки → раскрытие при `source` | сохранять одинарные кавычки или отказывать |
