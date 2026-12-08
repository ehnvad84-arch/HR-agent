# Security-check: hh-integration

Ревьюер: code-reviewer (Claude Opus 5.5) · Дифф: main...feature/hh-integration (f9b31f6) · Дата: 2026-12-08

**Вердикт:** pass <!-- fail-пунктов нет; minor-находки — ниже -->

Применимы (docs/rules/security.md): OWASP Top 10, OWASP LLM Top 10, OWASP Agentic AI Threats; MITRE ATLAS — таблица
мер в feature-spec.md, сверена ниже; NIST AI RMF — в PRD, этой фичей не меняется.

## Базовый минимум

- [x] В диффе и истории ветки нет секретов — грепом по `+`-строкам диффа ключей/токенов/паролей нет; `demo_hh.py`
  генерирует `SECRETS_KEY`/`SESSION_KEY`/пароль на запуск (`secrets`, `Fernet.generate_key`), не хранит.
- [x] `.env` не в индексе (`git ls-files` пусто; `server/.env` игнорируется `.gitignore:10`); `.cursorignore` на месте;
  deny в `.claude/settings.json` есть, но только для корня — старый долг D1 в review.md.
- [x] Нет доступа к продакшну: прод-адресов и команд деплоя в диффе нет; таймер ставит человек
  (`install_autostart.sh`, `ОБНОВЛЕНИЕ_портала.md` §9).
- [x] Минимальные права: `ruware-agent` — `is_active=false`, без пароля, роль `agent` (только `base.read`), скрыт из
  списков (`access.py:59`, `staff_1c.py:95`); к hh только GET (замок `test_hh_client.py::test_s04_lock_every_hh_request_passes_the_gate`, не-GET — только `POST /token`).
- [x] Сканеры запущены (ниже).

## Сканеры

| Инструмент | Команда | Результат |
|---|---|---|
| Snyk — зависимости (SCA) | `snyk test` | не запускался: Snyk не установлен; заменён `pip-audit` решением человека 2026-10-29 (security.md п.5) |
| Snyk — код (SAST) | `snyk code test` | не запускался: Snyk не установлен |
| pip-audit (замена SCA) | `.venv/bin/pip-audit -r requirements.txt` | `No known vulnerabilities found`; новых зависимостей в диффе нет |
| agentshield | `agentshield scan --path .` | не требуется: `.claude/`, хуки, MCP, скиллы, плагины в диффе не менялись |
| Claude Code Security / `/security-review` | запускает главная сессия | — |

## Проверки, названные в задаче

| Пункт | Результат | Где |
|---|---|---|
| Закладка: CSRF | pass | превью — GET без побочных действий (`hh_add.preview`), «Добавить» — POST: CSRF-заголовок + `Origin`/`Referer` (`auth.py:182`, `require` на не-SAFE методах); cookie `SameSite=Lax` с hh на POST не уйдёт; тест `test_hh_add.py::test_s06_without_csrf_refused` |
| Закладка: открытый редирект | pass | код закладки — фиксированный шаблон, адрес портала через `JSON.stringify` после проверки `ORIGIN` (`hh-add-model.js:36-47`); `window.open(…, "noopener")`; возврат после входа — только внутренний хэш `#/…` (роутер); внешних редиректов в диффе нет |
| Закладка: подмена id | pass | `rid` — `^[0-9a-f]{20,64}$` на клиенте и сервере до любого запроса (`hh_add.py:25`, `api/hh_add.py`), путь `{rid:path}`, чтобы `%2F` давал 422; тест `test_s07_bad_rid_422_and_not_in_path`; подсунутый id стоит максимум 1 просмотр, кнопкой, с записью `hh_add` |
| Закладка: чтение страницы hh | pass | из адреса берётся только `/resume/<id>` (`location.pathname`), DOM страницы не читается (never.md) |
| Права и скоуп (AD-7) | pass | новые маршруты — `require_scoped` (`vacancy.edit`, `person.take`, `base.read`); вне скоупа — 404; связанная с невидимой вакансией — без названия; `focus` досье руководителю вне его должностей — `null` (`views.py:171`); поиск по ФИО — 403 без `Scope.all`; тесты `routes_have_permission_and_scope`, `out_of_scope_404` |
| `audit_log` | pass | связь/отвязка — `edit`; «Добавить» — `hh_add` с `charged` и итогом на каждую попытку после проверки вакансии; поиск по ФИО — `search` с числом, без запроса; просмотр досье руководителем — как было |
| Отклики как недоверенный текст | pass | в интерфейсе — только `h()`/`textContent` (греп диффа `web/`: `innerHTML`/`eval` нет); `ai_assistant` и анкеты отклика не сохраняются и в модель не идут; ссылки `resume.url`/`collections[].url` — только https + хост HH_API без userinfo (`hh.py:85-92`, тесты `test_s02_foreign_link_refused_without_request`) |
| Шлюз частоты для ВСЕХ запросов к hh | pass | `pass_gate` перед каждым запросом: `Api.get`, обновление токена, `selftest`, `limits_today`, `/suggests/areas`, фото, OAuth-возврат (`/token`, `/me`); AST-замок на прямые вызовы `hh_api` (`test_s04_lock_direct_hh_calls_are_known`); межпроцессный тест (`test_s04_two_connections_never_send_two_requests_in_one_second`) |
| Бюджет страниц (never.md) | pass | опрос — `crawl_max_pages` на прогон и `hh_responses_max_pages` на вакансию; «Добавить» — 3 попытки; список вакансий — `hh_responses_max_pages`; капча/429 — стоп прогона |
| ФИО/контакты не в логах, модели, векторах | pass | журнал задачи — только числа (`test_s02_fio_and_contacts_not_in_job_log`, `..._not_in_logs`); `person` без ФИО; контакты — только кнопкой «Открыть контакт»; текст вектора — `person_text` без ФИО + `strip_contacts` в `embed.py:57`; промпт `explain` — белый список (`test_explain.py::test_t6_no_name_or_contacts_sent_to_model`). Отдельного теста на путь отклика нет — в списке test-writer, п. 9 |
| Действия с человеком на hh | pass | на hh ничего не отправляется: только GET (замок), общий итог — локально (S3) |

## OWASP Top 10 (редакция 2025)

| Пункт | Результат | Где |
|---|---|---|
| A01 Broken Access Control | pass | см. «Права и скоуп»; `mark_many` — пара кандидат×вакансия проверяется в `stages.mark` |
| A02 Security Misconfiguration | pass | CSP `script-src 'self'`, `frame-ancestors 'none'` (`web.py:23`); стенд `demo_hh --serve` — только 127.0.0.1 |
| A03 Software Supply Chain Failures | pass | новых зависимостей нет; pip-audit чист |
| A04 Cryptographic Failures | pass | токен hh — в `ops.oauth_token` зашифрован (без изменений); новых секретов нет |
| A05 Injection | pass | SQL — плейсхолдеры; `ILIKE` с экранированием `%`/`_`/`\` (`views.py` `_like`); `rid`/`hh_vacancy_id` — регулярки до пути; f-строки в SQL — только константа `CURRENT` |
| A06 Insecure Design | pass | превью без списания, «уже в воронке» до списания, лимит портала до лимита hh |
| A07 Authentication Failures | pass | без изменений входа; служебный пользователь войти не может |
| A08 Software or Data Integrity Failures | pass | миграции под замком `RELEASED.sha256`; ответы hh — только с хоста HH_API |
| A09 Security Logging & Alerting Failures | pass | `audit_log` по спеке; тревога по отказу опроса не чаще `load_alarm_repeat_hours` |
| A10 Mishandling of Exceptional Conditions | pass (minor) | отказ одного резюме/отклика может уронить весь прогон — M3 (403), m2 в review.md; отказом в доступе или утечкой не грозит |

## OWASP LLM Top 10 (2025)

| Пункт | Результат | Где |
|---|---|---|
| LLM01 Prompt Injection | pass | текст резюме откликов — данные в разметке, у модели нет инструментов, ответ — текст (AD-2); анкеты и `ai_assistant` в модель не идут |
| LLM02 Sensitive Information Disclosure | pass | ФИО/контакты не в промпте и векторе (белый список, `strip_contacts`); см. п. 9 test-writer |
| LLM03 Supply Chain | n/a | модель и провайдер не менялись |
| LLM04 Data and Model Poisoning | pass | набивка ключей не даёт входа без решения человека (отклик идёт в воронку при любом балле, S10 обнуляет без совпадений) |
| LLM05 Improper Output Handling | pass | вывод модели — текстом через `h()` |
| LLM06 Excessive Agency | pass | модель ничего не делает; агент на hh только читает |
| LLM07 System Prompt Leakage | n/a | промпты не менялись |
| LLM08 Vector and Embedding Weaknesses | pass | вектор — из `person_text` без ФИО, контакты вычищаются |
| LLM09 Misinformation | pass | балл — код; «Не засчитано» объяснено шаблоном |
| LLM10 Unbounded Consumption | pass (minor) | `llm_calls_per_day`, `hh_response_resume_per_day`, `hh_responses_max_pages`; `rescore_all` перезаписывает разборы шаблоном → всплеск `explain` в пределах `llm_calls_per_day` (m3) |

## OWASP Agentic AI Threats

| Пункт | Результат | Где |
|---|---|---|
| T1 Memory Poisoning | pass | данные hh пишутся в `observation.raw` как данные; решений по ним агент не принимает |
| T2 Tool Misuse | pass | к hh — только GET через `hh.Api` (замок), шлюз и бюджет |
| T3 Privilege Compromise | pass | `ruware-agent` неактивен, без пароля, только `base.read`; ставит на этап только по отклику связанной вакансии |
| T4 Resource Overload | pass (minor) | частота — `ops.rate_gate`, предел полных резюме; растрата предела на «мёртвые» резюме — M3 |
| T5 Cascading Hallucination Attacks | n/a | вывод модели не используется для действий |
| T6 Intent Breaking & Goal Manipulation | pass | текст отклика не меняет задачу: модель не вызывается в опросе |
| T7 Misaligned & Deceptive Behaviors | pass | действия с человеком на hh не выполняются (never.md) |
| T8 Repudiation & Untraceability | pass | `hh_add`, `edit`, `search` в `audit_log`; этапы откликов — от `ruware-agent`, `agent_change` `source`/`rescore` |
| T9 Identity Spoofing & Impersonation | pass | служебный пользователь не может войти; `staff_1c` его не трогает (логин не совпадает с ролью; совпадение логина в файле 1С — маловероятно, сопоставление по `external_id IS NULL` теоретически возможно — не находка) |
| T10 Overwhelming Human in the Loop | pass | общий итог нескольким (S3), отклики без сигналов в «Сегодня» |
| T11 Unexpected RCE and Code Attacks | pass | `javascript:`-закладка — фиксированный шаблон; исполняется на странице hh пользователем, не в портале (CSP блокирует) |
| T12 Agent Communication Poisoning | n/a | один агент |
| T13 Rogue Agents in Multi-Agent Systems | n/a | один агент |
| T14 Human Attacks on Multi-Agent Systems | n/a | один агент |
| T15 Human Manipulation | pass | агент не пишет людям; черновики — только по кнопке (без изменений) |

## MITRE ATLAS (меры спеки)

| Техника | Мера в коде | Результат |
|---|---|---|
| AML.T0051 | текст как данные, модель без инструментов | pass |
| AML.T0057 | белый список полей, `strip_contacts`, журнал — числа | pass (тест на путь отклика — п. 9 test-writer) |
| AML.T0043 | отклик в воронке при любом балле; `_no_core` | pass |
| AML.T0034 | пределы `llm_calls_per_day`, `hh_response_resume_per_day`, `hh_responses_max_pages` | pass (M3 — растрата предела) |

## Находки

| # | Уровень | Где | Проблема и риск | Минимальный фикс |
|---|---|---|---|---|
| 1 | minor | `server/hr/hh_responses.py:355-374` | M3 review.md: отказ по одному резюме тратит предел каждый прогон; 403 роняет прогон с ложной тревогой «нет доступа» | см. M3 |
| 2 | minor | `server/hr/hh_responses.py:312-313` | m2 review.md: один неожиданный отклик останавливает опрос всех связей | см. m2 |
| 3 | minor (старый долг) | `.claude/settings.json:3` | deny не покрывает `server/.env` | см. D1 |
