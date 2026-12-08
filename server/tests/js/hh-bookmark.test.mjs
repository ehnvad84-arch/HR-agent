// hh-integration S5–S7: закладка «В портал» (адрес закладки, проверка id) и экран добавления с hh (превью, итоги, возврат после входа)
import assert from "node:assert/strict";
import test from "node:test";
import vm from "node:vm";

import { hashFor, parseHash, startRouter } from "../../web/js/router.js";
import { activeTab } from "../../web/js/nav-model.js";
import { SCREENS } from "../../web/js/screens/index.js";
import {
  BOOKMARK_LABEL, COPY_STEPS, DRAG_HINT, NO_ID_TEXT, addFailure, addedText, bookmarkHref, bookmarkletCode, busyText, downloadText, lastVacancy,
  noOpenText, rememberVacancy, resumeView, validResumeId,
} from "../../web/js/screens/hh-add-model.js";

const RID = "0123456789abcdef0123456789abcdef01234567";
const ORIGIN = "http://localhost:8011";
const NOW = new Date(2026, 11, 8, 12, 0, 0);

// ------------------------------------------------------------------ S5: закладка

/** Запускает код закладки так, как его выполнит браузер: на странице hh с этим адресом. */
function press(href, pathname) {
  assert.ok(href.startsWith("javascript:"), "это адрес javascript:");
  const code = decodeURIComponent(href.slice("javascript:".length));
  const opened = [];
  const sandbox = { location: { pathname, origin: "https://hh.ru" }, window: { open: (...args) => { opened.push(args); return null; } } };
  sandbox.window.location = sandbox.location;
  const result = vm.runInNewContext(code, sandbox);
  assert.equal(result, undefined, "закладка ничего не возвращает: иначе браузер заменит страницу результатом");
  return opened;
}

test("S5: закладка на странице резюме hh открывает портал с id резюме в новой вкладке", () => {
  const opened = press(bookmarkHref(ORIGIN), `/resume/${RID}`);
  assert.deepEqual(opened, [[`${ORIGIN}/#/add-hh?resume=${RID}`, "_blank", "noopener"]]);
});

test("S5: id берётся только из адреса страницы: после id — слэш, у id нет хвоста; ссылка с текстом после id не подходит", () => {
  assert.equal(press(bookmarkHref(ORIGIN), `/resume/${RID}/`)[0][0], `${ORIGIN}/#/add-hh?resume=${RID}`);
  assert.equal(press(bookmarkHref(ORIGIN), `/resume/${RID}x`)[0][0], `${ORIGIN}/#/add-hh`);
});

test("S7: на другой странице hh портал открывается без id — экран скажет «откройте резюме на hh»", () => {
  for (const path of ["/", "/vacancy/123", "/search/resume", "/resume/short", `/employer/${RID}`, `/x/resume/${RID}`]) {
    assert.deepEqual(press(bookmarkHref(ORIGIN), path), [[`${ORIGIN}/#/add-hh`, "_blank", "noopener"]], path);
  }
});

test("S5: меняется только адрес портала: остальной код закладки одинаков, адрес пишется через JSON.stringify", () => {
  const a = bookmarkletCode("http://localhost:8011");
  const b = bookmarkletCode("https://portal.example.ru");
  assert.equal(a.replace(JSON.stringify("http://localhost:8011"), "ORIGIN"), b.replace(JSON.stringify("https://portal.example.ru"), "ORIGIN"));
  assert.ok(a.includes(JSON.stringify("http://localhost:8011")));
  assert.equal(press(bookmarkHref("https://portal.example.ru:8450"), `/resume/${RID}`)[0][0], `https://portal.example.ru:8450/#/add-hh?resume=${RID}`);
});

test("S5: адрес закладки — javascript: без «%», «#» и пробелов в сыром виде; код читает только путь страницы, не её содержимое", () => {
  const href = bookmarkHref(ORIGIN);
  assert.match(href, /^javascript:[A-Za-z0-9%_.!~*'()-]+$/);
  const code = bookmarkletCode(ORIGIN);
  assert.ok(code.includes("location.pathname"));
  for (const forbidden of ["document", "innerHTML", "cookie", "fetch", "XMLHttpRequest", "localStorage", "querySelector"]) {
    assert.equal(code.includes(forbidden), false, `код не трогает ${forbidden}: страницу hh не читаем`);
  }
});

test("S5: странный адрес портала — закладки нет (null), а не код с чужим адресом", () => {
  for (const bad of ["", null, undefined, "null", "javascript:alert(1)", "http://a b", "http://evil.example/\"+alert(1)+\"", "ftp://x.ru", "http://x.ru/path", "http://x.ru?x=1", "file://"]) {
    assert.equal(bookmarkHref(bad), null, String(bad));
    assert.equal(bookmarkletCode(bad), null, String(bad));
  }
  for (const good of ["http://localhost:8450", "https://portal.example.ru", "http://10.20.10.115:8450", "http://[::1]:8000"]) {
    assert.ok(bookmarkHref(good), good);
  }
});

test("S5: тексты страницы закладки", () => {
  assert.equal(BOOKMARK_LABEL, "В портал");
  assert.equal(DRAG_HINT, "Перетащите кнопку «В портал» на панель закладок: щелчок здесь ничего не делает.");
  assert.equal(COPY_STEPS.length, 3);
  assert.match(COPY_STEPS[0], /Ctrl\+D/);
});

// ------------------------------------------------------------------ S7: проверка id

test("S6/S7: id резюме — 20–64 знака 0-9a-f, иначе «нет id»", () => {
  assert.equal(validResumeId(RID), true);
  assert.equal(validResumeId("a".repeat(20)), true);
  assert.equal(validResumeId("a".repeat(64)), true);
  for (const bad of ["", undefined, null, "a".repeat(19), "a".repeat(65), RID.toUpperCase(), `${RID}\n`, `${RID}/x`, `../${RID}`, `${RID} `, "g".repeat(30), 12345]) {
    assert.equal(validResumeId(bad), false, String(bad));
  }
  assert.equal(NO_ID_TEXT, "Откройте резюме на hh и нажмите закладку ещё раз");
});

// ------------------------------------------------------------------ S6: превью и вакансии

const KNOWN = {
  known: true, views_left: 86,
  person: { person_id: 7, name: "Иванов Пётр Сергеевич", label: "Инженер, Москва", photo: true, city: "Москва", title: "Инженер-схемотехник",
    summary: { exp_years: 9, salary_expect: 250000, skills: ["Altium", "STM32"], updated_at_src: "2026-12-05" } },
  in_funnel: [{ vacancy_id: 3, title: "Монтажник", stage: "Собеседование", outcome: null }],
  open_vacancies: [{ id: 1, title: "Инженер-схемотехник", opened_at: "2026-11-26" }, { id: 2, title: "Конструктор РЭА", opened_at: "2026-12-05" },
    { id: 3, title: "Монтажник", opened_at: "2026-12-05" }],
};
const UNKNOWN = { known: false, person: null, in_funnel: [], views_left: 86, open_vacancies: [{ id: 1, title: "Инженер-схемотехник", opened_at: "2026-11-26" }] };

test("S6: известное резюме — превью (имя, должность · город, «из базы портала»), вакансии со сроком открытия", () => {
  const v = resumeView(KNOWN, { now: NOW });
  assert.equal(v.known, true);
  assert.equal(v.headline, "Иванов Пётр Сергеевич");
  assert.equal(v.sub, "Инженер-схемотехник · Москва");
  assert.equal(v.source, "из базы портала");
  assert.equal(v.download, "");
  assert.deepEqual(v.rows.map((r) => [r.id, r.title, r.meta, r.disabled]), [
    ["1", "Инженер-схемотехник", "открыта 12 дней", false],
    ["2", "Конструктор РЭА", "открыта 3 дня", false],
    ["3", "Монтажник", "уже в воронке · этап «Собеседование»", true],
  ]);
});

test("S6: неизвестное резюме — превью нет, строка «Скачается при «Добавить»: 1 просмотр из лимита (осталось N)»", () => {
  const v = resumeView(UNKNOWN, { now: NOW });
  assert.equal(v.known, false);
  assert.equal(v.headline, "");
  assert.equal(v.download, "Скачается при «Добавить»: 1 просмотр из лимита (осталось 86)");
  assert.equal(downloadText(0), "Скачается при «Добавить»: 1 просмотр из лимита (осталось 0)");
  assert.equal(downloadText(null), "Скачается при «Добавить»: 1 просмотр из лимита");
});

test("S6: имени нет — ярлык; должности или города нет — без точки", () => {
  const p = (extra) => resumeView({ ...KNOWN, person: { ...KNOWN.person, ...extra } }, { now: NOW });
  assert.equal(p({ name: null }).headline, "Инженер, Москва");
  assert.equal(p({ city: null }).sub, "Инженер-схемотехник");
  assert.equal(p({ title: null }).sub, "Москва");
  assert.equal(p({ title: null, city: null }).sub, "");
});

test("S6: выбрана последняя вакансия из localStorage, если она открыта и свободна; иначе единственная свободная; иначе никакая", () => {
  assert.equal(resumeView(KNOWN, { now: NOW, lastVacancyId: "2" }).selected, "2");
  assert.equal(resumeView(KNOWN, { now: NOW, lastVacancyId: "3" }).selected, null, "уже в воронке — не выбрана; свободных две");
  assert.equal(resumeView(KNOWN, { now: NOW, lastVacancyId: "99" }).selected, null);
  assert.equal(resumeView(UNKNOWN, { now: NOW }).selected, "1", "единственная");
  assert.equal(resumeView({ ...KNOWN, open_vacancies: [KNOWN.open_vacancies[0], KNOWN.open_vacancies[2]] }, { now: NOW }).selected, "1", "единственная свободная");
  assert.equal(resumeView(KNOWN, { now: NOW }).canAdd, true);
  assert.equal(resumeView({ ...KNOWN, open_vacancies: [KNOWN.open_vacancies[2]] }, { now: NOW }).canAdd, false, "все открытые — «уже в воронке»");
  assert.equal(resumeView(UNKNOWN, { now: NOW }).canAdd, true);
});

test("S6: нет открытых вакансий — текст и признак; пустые поля API не ломают", () => {
  const v = resumeView({ ...UNKNOWN, open_vacancies: [] }, { now: NOW });
  assert.equal(v.rows.length, 0);
  assert.equal(v.noOpen, noOpenText());
  assert.match(noOpenText(), /Открытых вакансий нет/);
  assert.equal(resumeView({}, { now: NOW }).rows.length, 0);
});

test("S6: «Открыть воронку» ведёт на вакансию, «Открыть досье» — на человека, текст успеха называет вакансию и этап", () => {
  assert.equal(addedText("Инженер-схемотехник"), "Добавлен в «Инженер-схемотехник» на этап «Отобранные резюме».");
  assert.equal(hashFor("funnel", { id: 1 }), "#/vacancy/1/funnel");
  assert.equal(hashFor("person", { id: 7 }), "#/person/7");
});

test("S7: «уже в воронке» — с этапом, если он известен, и без него", () => {
  assert.equal(busyText("Инженер-схемотехник", "Собеседование"), "Уже в воронке «Инженер-схемотехник», этап «Собеседование».");
  assert.equal(busyText("Инженер-схемотехник", null), "Уже в воронке «Инженер-схемотехник».");
});

test("S7: запоминается последняя вакансия; хранилище недоступно или сломано — молча", () => {
  const store = new Map();
  const storage = { getItem: (k) => (store.has(k) ? store.get(k) : null), setItem: (k, v) => store.set(k, String(v)) };
  assert.equal(lastVacancy(storage), null);
  rememberVacancy(storage, 2);
  assert.equal(lastVacancy(storage), "2");
  const broken = { getItem() { throw new Error("denied"); }, setItem() { throw new Error("denied"); } };
  assert.equal(lastVacancy(broken), null);
  assert.doesNotThrow(() => rememberVacancy(broken, 2));
  assert.equal(lastVacancy(null), null);
  assert.doesNotThrow(() => rememberVacancy(null, 2));
});

// ------------------------------------------------------------------ S7: отказы «Добавить»

const err = (status, code, message, data = {}) => Object.assign(new Error(message), { status, code, data: { error: code, message, ...data } });

test("S7: лимит просмотров — красная плашка с текстом сервера, без «Повторить»", () => {
  const f = addFailure(err(429, "view_limit", "Предел просмотров hh на сегодня исчерпан (300 из 300). Добавить можно завтра", { cap: 300 }));
  assert.deepEqual(f, { kind: "limit", tone: "bad", text: "Предел просмотров hh на сегодня исчерпан (300 из 300). Добавить можно завтра", retry: false });
  assert.match(addFailure(err(429, "view_limit", "")).text, /Предел просмотров hh на сегодня исчерпан/);
});

test("S7: резюме скрыто или удалено — «добавить нельзя», без «Повторить»", () => {
  const f = addFailure(err(404, "resume_gone", "Резюме скрыто или удалено на hh"));
  assert.equal(f.kind, "gone");
  assert.equal(f.text, "Резюме скрыто или удалено на hh — добавить нельзя.");
  assert.equal(f.retry, false);
});

test("S7: hh не отвечает — «Повторить»; нет подключения или доступа — «сообщите администратору портала», без «Повторить»", () => {
  const down = addFailure(err(503, "hh_unavailable", "hh сейчас не отвечает"));
  assert.equal(down.kind, "hh");
  assert.equal(down.text, "Портал сейчас не может связаться с hh.");
  assert.equal(down.retry, true);
  for (const code of ["hh_auth", "hh_no_access"]) {
    const f = addFailure(err(503, code, "x"));
    assert.equal(f.retry, false, code);
    assert.match(f.text, /Сообщите администратору портала/, code);
  }
});

test("S7: уже в воронке — отдельный итог; вакансия не открыта и прочее — текст сервера", () => {
  assert.equal(addFailure(err(409, "already_in_funnel", "Человек уже в воронке этой вакансии")).kind, "busy");
  const closed = addFailure(err(409, "vacancy_not_open", "Вакансия не открыта: новых людей в воронку не берут"));
  assert.equal(closed.kind, "plain");
  assert.equal(closed.tone, "bad");
  assert.equal(closed.text, "Вакансия не открыта: новых людей в воронку не берут");
  assert.equal(addFailure(err(404, "not_found", "Вакансия не найдена")).text, "Вакансия не найдена");
  assert.equal(addFailure(err(0, "network", "Сервер недоступен, проверьте подключение")).text, "Сервер недоступен, проверьте подключение");
  assert.equal(addFailure(null).text, "Не удалось добавить");
});

// ------------------------------------------------------------------ адрес и экраны

test("S5/S6: маршруты #/hh-bookmark и #/add-hh?resume=…; подсвечена «Вакансии»; экраны требуют person.take", () => {
  assert.deepEqual(parseHash("#/hh-bookmark"), { name: "hh-bookmark", params: {}, query: {} });
  assert.deepEqual(parseHash(`#/add-hh?resume=${RID}`), { name: "add-hh", params: {}, query: { resume: RID } });
  assert.deepEqual(parseHash("#/add-hh"), { name: "add-hh", params: {}, query: {} });
  assert.equal(hashFor("add-hh", {}, { resume: RID }), `#/add-hh?resume=${RID}`);
  assert.equal(hashFor("hh-bookmark"), "#/hh-bookmark");
  assert.equal(parseHash("#/add-hh/1"), null);
  for (const name of ["hh-bookmark", "add-hh"]) {
    assert.equal(SCREENS[name].perm, "person.take", name);
    assert.equal(typeof SCREENS[name].render, "function", name);
    assert.equal(activeTab(name, { kind: "staff", tabs: ["today", "base", "vacancies"] }), "vacancies", name);
  }
});

test("S7: после входа роутер открывает тот же #/add-hh?resume=… (хэш не теряется, вход его не меняет)", () => {
  const hash = `#/add-hh?resume=${RID}`;
  const seen = [];
  const listeners = {};
  const location = { hash };
  globalThis.window = {
    location, history: { replaceState: (_s, _t, url) => { location.hash = url; } },
    addEventListener: (name, fn) => { listeners[name] = fn; }, removeEventListener() {},
  };
  // страница входа открыта, роутер ещё не запущен (app.js: router стартует в enterApp, после входа): хэш остался как был
  assert.equal(location.hash, hash);
  const router = startRouter((route) => seen.push(route));
  assert.deepEqual(seen, [{ name: "add-hh", params: {}, query: { resume: RID } }]);
  router.stop();
  delete globalThis.window;
});
