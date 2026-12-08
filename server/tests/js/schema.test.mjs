// «Схема» (S34): живые цифры базы и последние прогоны фоновых задач из ops.job_run
import assert from "node:assert/strict";
import test from "node:test";

import {
  JOBS, STALE_HOURS, countTiles, durationText, hasRunning, jobRows, jobTitle, profilesLabel, quotaTiles, runInfo, schemaNotices, statFacts, zonesTitle,
} from "../../web/js/screens/schema-model.js";

const NOW = new Date(2026, 9, 29, 15, 0, 0);
const at = (d, h, m, s = 0) => new Date(2026, 9, d, h, m, s).toISOString();   // время в часовом поясе, где идёт проверка

const ZERO = { seen: 0, new: 0, changed: 0, persons: 0, alerts: 0, skipped: 0, errors: 0, pages: 0, limit_reached: false, note: null, extra: {} };

test("задачи — четырнадцать, по-русски, в порядке пути данных", () => {
  assert.deepEqual(JOBS.map(([code]) => code), ["collect_hh", "collect_hh_responses", "import_files", "mark_gone", "score", "alerts", "collect_social", "photos",
    "digest", "apply_digest", "digest_mail", "weekly_report", "rescore_profile", "reembed_night"]);
  assert.deepEqual(JOBS.map(([, title]) => title), ["Сбор с hh", "Отклики hh", "Выгрузки из кабинетов", "Проверка пропавших", "Оценка и разборы", "Сигналы",
    "Следы в сети", "Фото", "Недельная сводка", "Применение решений", "Утренний дайджест", "Недельный отчёт", "Пересчёт по профилю", "Пересчёт векторов"]);
  assert.equal(jobTitle("rescore_profile"), "Пересчёт по профилю");
  assert.equal(jobTitle("новая_задача"), "новая_задача");
});

test("сколько длилась задача", () => {
  assert.equal(durationText(at(29, 13, 0, 0), at(29, 13, 0, 0)), "меньше секунды");
  assert.equal(durationText(at(29, 13, 0, 0), at(29, 13, 0, 2)), "2 с");
  assert.equal(durationText(at(29, 13, 0, 0), at(29, 13, 1, 30)), "1 мин 30 с");
  assert.equal(durationText(at(29, 13, 0, 0), at(29, 13, 12, 0)), "12 мин");
  assert.equal(durationText(at(29, 13, 0, 0), at(29, 14, 5, 10)), "1 ч 5 мин");
  assert.equal(durationText(at(29, 13, 0, 0), at(29, 15, 0, 0)), "2 ч");
  assert.equal(durationText(at(29, 13, 0, 5), at(29, 13, 0, 0)), "");
  assert.equal(durationText(null, at(29, 13, 0, 0)), "");
  assert.equal(durationText("не дата", "тоже"), "");
});

test("цифры прогона словами: только ненулевые, в порядке конвейера", () => {
  const stats = { ...ZERO, new: 99, seen: 100, pages: 90, alerts: 8, changed: 1, persons: 55 };
  assert.deepEqual(statFacts("collect_hh", stats), ["просмотрено 100", "новых 99", "изменилось 1", "карточек 55", "сигналов 8", "страниц 90"]);
  assert.deepEqual(statFacts("collect_hh", { ...stats, skipped: 3, errors: 2 }).slice(-2), ["пропущено 3", "ошибок 2"]);
  assert.deepEqual(statFacts("alerts", ZERO), []);
  assert.deepEqual(statFacts("alerts", null), []);
  assert.deepEqual(statFacts("alerts", {}), []);
});

test("у отдельных задач — свои слова: цифры не должны вводить в заблуждение", () => {
  assert.deepEqual(statFacts("rescore_profile", { ...ZERO, seen: 57, skipped: 142, persons: 2 }),
    ["пересчитано людей 57", "новых карточек 2", "наблюдений без карточки 142"]);
  assert.deepEqual(statFacts("photos", { ...ZERO, seen: 55, new: 44 }), ["просмотрено 55", "загружено фото 44"]);
  assert.deepEqual(statFacts("digest", { ...ZERO, seen: 3, new: 1 }), ["сообщений в чате 3", "предложений 1"]);
  assert.deepEqual(statFacts("apply_digest", { ...ZERO, seen: 1, changed: 1 }), ["принятых предложений 1", "применено 1"]);
  assert.deepEqual(statFacts("weekly_report", { ...ZERO, changed: 1 }), ["писем отправлено 1"]);
  assert.deepEqual(statFacts("digest_mail", { ...ZERO, changed: 1 }), ["писем отправлено 1"]);
  assert.deepEqual(statFacts("import_files", { ...ZERO, skipped: 2 }), ["файлов пропущено 2"]);
});

test("векторы поиска и предел страниц", () => {
  assert.deepEqual(statFacts("score", { ...ZERO, extra: { vectors: 5, vector_errors: 2 } }), ["векторов 5", "ошибок векторов 2"]);
  assert.deepEqual(statFacts("score", { ...ZERO, extra: { vectors: 0, vector_errors: 0 } }), []);
  assert.deepEqual(statFacts("collect_hh", { ...ZERO, seen: 10, limit_reached: true }), ["просмотрено 10", "достигнут предел страниц"]);
  assert.deepEqual(statFacts("collect_hh", { ...ZERO, seen: 10, limit_reached: true, note: "достигнут предел 110 страниц за прогон" }), ["просмотрено 10"]);
});

const ROW = { job: "collect_hh", started_at: at(29, 13, 18, 27), finished_at: at(29, 13, 19, 57), ok: true, stats: { ...ZERO, new: 99, seen: 100, pages: 90 }, error: null };

test("S34: готовый прогон — когда, сколько длился, итог, цифры", () => {
  const run = runInfo(ROW, NOW);
  assert.equal(run.job, "collect_hh");
  assert.equal(run.title, "Сбор с hh");
  assert.equal(run.never, false);
  assert.equal(run.status, "ok");
  assert.equal(run.statusText, "готово");
  assert.equal(run.tone, "g");
  assert.equal(run.when, "сегодня, 13:18");
  assert.equal(run.duration, "1 мин 30 с");
  assert.deepEqual(run.facts, ["просмотрено 100", "новых 99", "страниц 90"]);
  assert.equal(run.note, "");
  assert.equal(run.error, "");
});

test("S34: прогон без цифр — пометка вместо пустоты; note — отдельно с заглавной", () => {
  const quiet = runInfo({ ...ROW, job: "alerts", stats: ZERO }, NOW);
  assert.deepEqual(quiet.facts, []);
  assert.equal(quiet.empty, "без изменений");
  const withNote = runInfo({ ...ROW, job: "score", stats: { ...ZERO, note: "модель не настроена — разбор по шаблону" } }, NOW);
  assert.equal(withNote.note, "Модель не настроена — разбор по шаблону");
  assert.equal(withNote.empty, "");   // пустоту объясняет note
});

test("S34: ошибка — красный итог и текст ошибки", () => {
  const run = runInfo({ ...ROW, ok: false, error: "HhAuthError" }, NOW);
  assert.equal(run.status, "error");
  assert.equal(run.statusText, "ошибка");
  assert.equal(run.tone, "r");
  assert.equal(run.error, "HhAuthError");
});

test("S34: прогон готов, но часть записей не принята — итог «готово», замечание видно", () => {
  const run = runInfo({ ...ROW, error: "3 записей не принято" }, NOW);
  assert.equal(run.status, "ok");
  assert.equal(run.error, "3 записей не принято");
});

test("площадка показала проверку — «остановлена», а не просто ошибка", () => {
  const run = runInfo({ ...ROW, ok: false, error: "площадка показала проверку", stats: { ...ZERO, blocked: true } }, NOW);
  assert.equal(run.status, "blocked");
  assert.equal(run.statusText, "остановлена");
  assert.equal(run.tone, "o");
});

test("ход: задача идёт — длительность с начала до сейчас, цифр ещё нет", () => {
  const run = runInfo({ job: "rescore_profile", started_at: at(29, 14, 56, 30), finished_at: null, ok: null, stats: {}, error: null }, NOW);
  assert.equal(run.status, "running");
  assert.equal(run.statusText, "идёт");
  assert.equal(run.tone, "b");
  assert.equal(run.duration, "идёт 3 мин 30 с");
  assert.deepEqual(run.facts, []);
  assert.equal(run.empty, "Идёт сейчас, экран обновляется сам");
});

test("задача «идёт» давно: считаем прерванной, а не ждём вечно", () => {
  assert.equal(STALE_HOURS, 3);
  const run = runInfo({ job: "collect_hh", started_at: at(29, 8, 0), finished_at: null, ok: null, stats: {}, error: null }, NOW);
  assert.equal(run.status, "stale");
  assert.equal(run.statusText, "не завершилась");
  assert.equal(run.tone, "o");
  assert.match(run.error, /7 ч/);
  assert.equal(hasRunning([{ job: "collect_hh", started_at: at(29, 8, 0), finished_at: null, ok: null }], NOW), false);
});

test("S34: все задачи списком — незапускавшиеся помечены, незнакомые добавлены в конец", () => {
  const rows = jobRows([ROW, { ...ROW, job: "photos" }, { ...ROW, job: "тайная_задача" }], NOW);
  assert.equal(rows.length, 15);
  assert.deepEqual(rows.slice(0, 4).map((r) => r.job), ["collect_hh", "collect_hh_responses", "import_files", "mark_gone"]);
  assert.equal(rows[0].never, false);
  assert.equal(rows[2].never, true);
  assert.equal(rows[2].statusText, "ещё не запускалась");
  assert.equal(rows[2].title, "Выгрузки из кабинетов");
  assert.equal(rows[2].when, "");
  assert.equal(rows.find((r) => r.job === "photos").never, false);
  assert.equal(rows.at(-1).job, "тайная_задача");
  assert.equal(rows.at(-1).title, "тайная_задача");
  assert.equal(jobRows([], NOW).length, 14);
  assert.equal(jobRows(null, NOW).every((r) => r.never), true);
});

test("идёт ли что-то сейчас (для обновления экрана)", () => {
  const running = { job: "rescore_profile", started_at: at(29, 14, 59), finished_at: null, ok: null };
  assert.equal(hasRunning([ROW, running], NOW), true);
  assert.equal(hasRunning([ROW], NOW), false);
  assert.equal(hasRunning(null, NOW), false);
});

test("живые цифры базы: подписи и пробелы между тысячами", () => {
  const tiles = countTiles({ observations: 1240, persons: 55, candidates: 3, profiles: 2, signals: 8 });
  assert.deepEqual(tiles.map((t) => [t.key, t.label, t.value]), [
    ["observations", "Резюме в базе", "1 240"], ["persons", "Карточек людей", "55"], ["candidates", "Кандидатов", "3"],
    ["profiles", "Действующих профилей", "2"], ["signals", "Новых сигналов", "8"]]);
  assert.deepEqual(countTiles(null).map((t) => t.value), ["—", "—", "—", "—", "—"]);
});

test("надписи на самой схеме берут цифры из базы", () => {
  assert.equal(profilesLabel(83), "4. Оценка по 83 профилям");
  assert.equal(profilesLabel(1), "4. Оценка по 1 профилю");
  assert.equal(profilesLabel(21), "4. Оценка по 21 профилю");
  assert.equal(profilesLabel(2), "4. Оценка по 2 профилям");
  assert.equal(profilesLabel(undefined), "4. Оценка по профилям должностей");
  assert.equal(zonesTitle({ observations: 100, persons: 55, candidates: 1 }), "База на сервере компании — две зоны: 100 резюме, 55 карточек, 1 кандидат");
  assert.equal(zonesTitle({ observations: 1240, persons: 22, candidates: 3 }), "База на сервере компании — две зоны: 1 240 резюме, 22 карточки, 3 кандидата");
  assert.equal(zonesTitle(null), "База на сервере компании — две зоны");
});

// ------------------------------------------------------------------ S8, S10–S12: предупреждения и плитки пределов

const VEC = { model: "bge-m3", pending: 0, total: 15000, down_since: null };
const QUOTA = { hh_full_resume: { used: 214, limit: 300 }, llm: { used: 12, limit: 500 } };

test("S11, S12: плитки пределов — «сегодня N / предел»; нет данных — плиток нет", () => {
  assert.deepEqual(quotaTiles(QUOTA).map((t) => [t.key, t.label, t.value]), [
    ["hh_full_resume", "Полных резюме hh сегодня", "214 / 300"], ["llm", "Запросов к модели сегодня", "12 / 500"]]);
  assert.deepEqual(quotaTiles({ llm: { used: 1200, limit: 5000 } }).map((t) => t.value), ["1 200 / 5 000"]);
  assert.deepEqual(quotaTiles(undefined), []);
  assert.deepEqual(quotaTiles({}), []);
});

test("предупреждений нет, пока всё в порядке", () => {
  assert.deepEqual(schemaNotices({ vectors: VEC, quota: QUOTA }), []);
  assert.deepEqual(schemaNotices({}), []);
});

test("S8: модель векторов недоступна — время отказа и последствия", () => {
  const notes = schemaNotices({ vectors: { ...VEC, down_since: at(29, 14, 5) }, quota: QUOTA });
  assert.equal(notes.length, 1);
  assert.equal(notes[0].key, "embed_down");
  assert.match(notes[0].text.replace(/[  ]/g, " "), /^Модель векторов недоступна с 14:05: балл считается без смысла, поиск по смыслу не работает\. Сбор идёт\.$/);
});

test("S10: пересчёт векторов — сколько осталось из скольких и полоса хода", () => {
  const notes = schemaNotices({ vectors: { ...VEC, pending: 12400 }, quota: QUOTA });
  assert.equal(notes.length, 1);
  assert.equal(notes[0].key, "vectors_pending");
  assert.equal(notes[0].text, "Пересчёт векторов базы: осталось 12 400 из 15 000 резюме. Идёт ночью по частям; до пересчёта человек оценивается без смысла.");
  assert.deepEqual(notes[0].progress, { now: 2600, max: 15000, percent: 17 });
});

test("S11: предел полных резюме hh исчерпан — только при used >= limit", () => {
  assert.equal(schemaNotices({ quota: { hh_full_resume: { used: 299, limit: 300 } } }).length, 0);
  const notes = schemaNotices({ quota: { hh_full_resume: { used: 300, limit: 300 } } });
  assert.deepEqual(notes.map((n) => n.key), ["hh_full_cap"]);
  assert.equal(notes[0].text, "Предел полных резюме hh на сегодня исчерпан: 300 из 300. Остальные подходящие — в завтрашнем сборе.");
  assert.equal(schemaNotices({ quota: { hh_full_resume: { used: 0, limit: 0 } } }).length, 0);   // предела нет — не исчерпан
});

test("несколько условий — несколько строк, по порядку важности", () => {
  const notes = schemaNotices({ vectors: { ...VEC, pending: 10, down_since: at(29, 3, 0) }, quota: { hh_full_resume: { used: 5, limit: 5 } } });
  assert.deepEqual(notes.map((n) => n.key), ["embed_down", "vectors_pending", "hh_full_cap"]);
});

// ------------------------------------------------------------------ hh-integration S4: «Отклики hh»

const RESP_OK = { job: "collect_hh_responses", started_at: at(29, 13, 0), finished_at: at(29, 13, 0, 4), ok: true, error: null,
  stats: { ...ZERO, new: 41, changed: 5, skipped: 1, extra: { vacancies: 3, new: 41, repeated: 2, known: 7, no_resume: 0, full: 5 } } };
const RESP_DOWN = { job: "collect_hh_responses", started_at: at(29, 14, 0), finished_at: at(29, 14, 0, 2), ok: false, error: "hh не отвечает",
  stats: { ...ZERO, extra: { vacancies: 3 } } };

test("S4: итог задачи «Отклики hh» — вакансий, новых откликов, повторных словами", () => {
  assert.deepEqual(statFacts("collect_hh_responses", RESP_OK.stats),
    ["вакансий 3", "новых откликов 41", "повторных 2", "полных резюме 5", "вакансий пропущено 1"]);
  assert.deepEqual(statFacts("collect_hh_responses", { ...ZERO, extra: { vacancies: 2, new: 0, repeated: 0 } }), ["вакансий 2"]);
  assert.equal(runInfo(RESP_OK, NOW).title, "Отклики hh");
});

test("ревью M3: резюме откликов, скрытые или удалённые на hh, — в итоге прогона", () => {
  assert.deepEqual(statFacts("collect_hh_responses", { ...ZERO, extra: { vacancies: 1, full: 2, unavailable: 1 } }),
    ["вакансий 1", "полных резюме 2", "резюме недоступно 1"]);
});

test("S4: пропущенный опрос — чип «пропущен» и причина, а не «ошибка»", () => {
  const run = runInfo(RESP_DOWN, NOW);
  assert.equal(run.statusText, "пропущен");
  assert.equal(run.tone, "o");
  assert.equal(run.error, "hh не отвечает");
  assert.equal(runInfo({ ...RESP_OK }, NOW).statusText, "готово");
  assert.equal(runInfo({ ...RESP_DOWN, job: "collect_hh" }, NOW).statusText, "ошибка");   // у других задач слово прежнее
});

test("S4: «Схема» предупреждает, что отклики не собираются, и причину; когда последний опрос удался — молчит", () => {
  const notes = schemaNotices({ jobs: [RESP_DOWN] });
  assert.deepEqual(notes.map((n) => n.key), ["hh_responses_down"]);
  assert.equal(notes[0].text, "Отклики с hh не собираются: hh не отвечает. Остальное работает.");
  assert.equal(schemaNotices({ jobs: [RESP_OK] }).length, 0);
  assert.equal(schemaNotices({ jobs: [] }).length, 0);
  assert.equal(schemaNotices({ jobs: [{ ...RESP_DOWN, finished_at: null, ok: null }] }).length, 0);   // идёт сейчас
  assert.equal(schemaNotices({ jobs: [{ ...RESP_DOWN, error: "нет доступа к откликам hh: сообщите администратору." }] })[0].text,
    "Отклики с hh не собираются: нет доступа к откликам hh: сообщите администратору. Остальное работает.");
  assert.equal(schemaNotices({ jobs: [{ ...RESP_DOWN, error: null }] })[0].text, "Отклики с hh не собираются. Остальное работает.");
});
