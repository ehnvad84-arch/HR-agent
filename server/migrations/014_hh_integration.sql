-- 014 (hh-integration): связь вакансии портала с вакансией hh, отклики hh, общий шлюз частоты запросов к hh,
-- пометка, откуда пара кандидат×вакансия, индексы сшивки по owner.id и поиска по ФИО, служебный пользователь агента,
-- умолчания v1.4.0. Только добавляет (AD-8): v1.3.0 этих таблиц не читает; уникальность — ограничениями в CREATE TABLE.

-- S1: связь вакансии портала с вакансией hh. Действующая — без unlinked_at; одна вакансия hh — не больше одной
-- вакансии портала, у вакансии портала — одна действующая связь. Отвязка не удаляет строку: отклики остаются.
-- Курсор опроса cursor_at — hh_created_at последнего полностью пройденного опроса; NULL — с linked_at (отклики до
-- связи не берутся). seen_count — counters.invitations_and_responses при последнем полном проходе.
CREATE TABLE IF NOT EXISTS ops.hh_vacancy_link (
    id            bigserial PRIMARY KEY,
    vacancy_id    bigint NOT NULL REFERENCES vacancy(id) ON DELETE CASCADE,
    hh_vacancy_id text NOT NULL,
    hh_name       text,
    hh_area       text,
    linked_by     integer REFERENCES app_user(id),
    linked_at     timestamptz NOT NULL DEFAULT now(),
    unlinked_at   timestamptz,
    seen_count    integer,
    polled_at     timestamptz,
    poll_error    text,
    cursor_at     timestamptz,
    EXCLUDE USING btree (hh_vacancy_id WITH =) WHERE (unlinked_at IS NULL),
    EXCLUDE USING btree (vacancy_id WITH =) WHERE (unlinked_at IS NULL)
);

-- S2: отклики и приглашения hh по связанным вакансиям; ключ — id отклика hh. kind — response | invitation.
-- repeated — человек уже был кандидатом этой вакансии (повтор, новых отметок нет). full_at — когда скачано полное
-- резюме (предел hh_response_resume_per_day). ФИО и контакты здесь не хранятся: сырой ответ — в observation.raw.
CREATE TABLE IF NOT EXISTS ops.hh_response (
    negotiation_id text PRIMARY KEY,
    link_id        bigint NOT NULL REFERENCES ops.hh_vacancy_link(id) ON DELETE CASCADE,
    resume_id      text,
    owner_id       text,
    candidate_id   bigint REFERENCES candidate(id) ON DELETE SET NULL,
    kind           text NOT NULL,
    employer_state text,
    hh_created_at  timestamptz NOT NULL,
    received_at    timestamptz NOT NULL DEFAULT now(),
    full_at        timestamptz,
    repeated       boolean NOT NULL DEFAULT false
);
CREATE INDEX IF NOT EXISTS hh_response_link_idx ON ops.hh_response (link_id, hh_created_at DESC);
CREATE INDEX IF NOT EXISTS hh_response_candidate_idx ON ops.hh_response (candidate_id);
-- отклики без полного резюме — добирает следующий прогон
CREATE INDEX IF NOT EXISTS hh_response_short_idx ON ops.hh_response (received_at) WHERE full_at IS NULL;

-- AD-9: 1 запрос в секунду к площадке на все процессы (сбор, опрос откликов, закладка). Строка площадки
-- блокируется на время ожидания, last_at — время последнего запроса.
CREATE TABLE IF NOT EXISTS ops.rate_gate (
    source  text PRIMARY KEY,
    last_at timestamptz NOT NULL DEFAULT '-infinity'
);
INSERT INTO ops.rate_gate (source) VALUES ('hh') ON CONFLICT (source) DO NOTHING;

-- S2, S6: откуда пара кандидат×вакансия: NULL — рекрутер из портала, hh_response — отклик или приглашение hh,
-- hh_bookmark — закладка «В портал»
ALTER TABLE ops.candidate_vacancy ADD COLUMN IF NOT EXISTS origin text
    CHECK (origin IN ('hh_response', 'hh_bookmark'));

-- S2: тот же человек другим резюме hh — сшивка по owner.id (docs/reference/hh-api.md)
CREATE INDEX IF NOT EXISTS observation_owner_idx ON observation ((raw->'owner'->>'id'))
    WHERE (raw->'owner'->>'id') IS NOT NULL;

-- S11: поиск по ФИО, только уже хранимому. Ключ поиска — ФИО с ё = е; регистр различает pg_trgm сам.
-- Индексы с 3 знаков (триграммы); запрос обязан звать те же функции, иначе индекс не подойдёт.
CREATE OR REPLACE FUNCTION ops.fio_norm(t text) RETURNS text
LANGUAGE sql IMMUTABLE PARALLEL SAFE
AS $$ SELECT translate(t, 'Ёё', 'Ее') $$;

CREATE OR REPLACE FUNCTION ops.hh_raw_fio(raw jsonb) RETURNS text
LANGUAGE sql IMMUTABLE PARALLEL SAFE
AS $$ SELECT translate(coalesce(raw->>'last_name', '') || ' ' || coalesce(raw->>'first_name', '') || ' '
                       || coalesce(raw->>'middle_name', ''), 'Ёё', 'Ее') $$;

CREATE INDEX IF NOT EXISTS observation_fio_trgm ON observation USING gin (ops.hh_raw_fio(raw) gin_trgm_ops)
    WHERE raw ? 'last_name';
CREATE INDEX IF NOT EXISTS candidate_fio_norm_trgm ON candidate USING gin (ops.fio_norm(fio) gin_trgm_ops)
    WHERE anonymized_at IS NULL;

-- S2: служебный пользователь, от которого агент ставит откликнувшихся на этап. Логин не совпадает ни с одной
-- ролью; неактивен и без пароля — войти им нельзя.
INSERT INTO app_user (login, full_name, role, is_active)
VALUES ('ruware-agent', 'Агент портала (служебный)', 'agent', false)
ON CONFLICT (login) DO NOTHING;

-- ------------------------------------------------------------- настройки (AD-8: через ops.change_default)

SELECT ops.change_default('014', 'hh_responses_every_min', NULL, '30', 'минут между опросами откликов hh');
SELECT ops.change_default('014', 'hh_responses_hours', NULL, '["08:00", "20:00"]',
                          'часы опроса откликов hh, Москва: с и до');
SELECT ops.change_default('014', 'hh_responses_days', NULL,
                          '["monday", "tuesday", "wednesday", "thursday", "friday"]', 'дни опроса откликов hh');
SELECT ops.change_default('014', 'hh_response_resume_per_day', NULL, '300',
                          'полных резюме откликнувшихся hh в сутки');
SELECT ops.change_default('014', 'hh_responses_max_pages', NULL, '100',
                          'страниц откликов одной вакансии за опрос');
SELECT ops.change_default('014', 'core_title_min', NULL, '0.5',
                          'совпадение названия, ниже которого без ключевых навыков резюме не засчитано');
SELECT ops.change_default('014', 'fio_search_min_len', NULL, '2', 'знаков в запросе поиска по фамилии');
-- S8: комментарий обязателен, без минимума (ответ ОП 08.12); правку человека не перетирает
SELECT ops.change_default('014', 'decision_comment_min', '200', '1',
                          'комментарий к закрытию, «отложить» и «не наш» — любой длины');
SELECT ops.change_default('014', 'stage_fail_other_min', '100', '1',
                          'комментарий к причине «Другое» — любой длины');
