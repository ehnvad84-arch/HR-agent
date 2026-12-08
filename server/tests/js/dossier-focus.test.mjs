// hh-integration S10: досье по месту открытия — сверху разбор должности из адреса, остальные свёрнуты, модель — по раскрытию
import assert from "node:assert/strict";
import test from "node:test";

import { FakeNode, click, findAll, settle } from "./fake-dom.mjs";
import {
  dossierMatches, headerScore, notCountedText, otherRowText, othersTitle, roleParam,
} from "../../web/js/screens/person-model.js";
import { personHref } from "../../web/js/people.js";

const { view, render } = await import("../../web/js/screens/person.js");

const person = { person_id: 7, watch: "none", label: "Инженер, Краснодар", best_score: 91 };
const mk = (id, title, score, extra = {}) => ({ role_profile_id: id, role_title: title, role_code: `c${id}`, profile_version: "v1",
  score, features: [], model: "template", explanation: `Шаблон ${title}`, ...extra });
const A = mk(11, "Инженер-электронщик", 91);
const B = mk(12, "Схемотехник", 74);
const C = mk(13, "Конструктор", 63);
const data = (extra) => ({ person, matches: [A, B, C], observations: [], social: [], candidate: null, events: [], decisions: [],
  llm_assist_enabled: true, ...extra });
const env = () => ({ explained: new Map(), session: { user: { role: "recruiter" }, can: () => false }, api: {}, signal: null });
const text = (built) => built.nodes.map((n) => n.textContent).join("\n");

// ------------------------------------------------------------------ модель

test("S10: ссылка на досье несёт должность — #/person/<id>?role=<role_profile_id>; без неё — прежний адрес", () => {
  assert.equal(personHref(7, 12), "#/person/7?role=12");
  assert.equal(personHref(7), "#/person/7");
  assert.equal(personHref(7, null), "#/person/7");
});

test("S10: role из адреса — только число, мусор не доходит до API", () => {
  assert.equal(roleParam({ role: "12" }), 12);
  for (const bad of ["", "abc", "-1", "1.5", "12; drop", undefined]) assert.equal(roleParam({ role: bad }), null);
  assert.equal(roleParam(undefined), null);
});

test("S10: засчитанная должность из адреса — сверху, остальные свёрнуты без неё", () => {
  const layout = dossierMatches(data({ focus: { ...B, counted: true } }));
  assert.equal(layout.top.role_profile_id, 12);
  assert.equal(layout.counted, true);
  assert.deepEqual(layout.others.map((m) => m.role_profile_id), [11, 13]);
});

test("S10: не засчитанная должность из адреса — тоже сверху, все засчитанные — в «Ещё подходит»", () => {
  const focus = mk(14, "Кладовщик", 0, { counted: false, features: { _no_core: { label: "Не засчитано" } } });
  const layout = dossierMatches(data({ focus }));
  assert.equal(layout.top.role_profile_id, 14);
  assert.equal(layout.counted, false);
  assert.deepEqual(layout.others.map((m) => m.role_profile_id), [11, 12, 13]);
});

test("S10: без должности в адресе — сверху лучший балл; нет оценок — пусто", () => {
  const layout = dossierMatches(data({ focus: null }));
  assert.equal(layout.top.role_profile_id, 11);
  assert.deepEqual(layout.others.map((m) => m.role_profile_id), [12, 13]);
  assert.deepEqual(dossierMatches(data({ matches: [], focus: null })), { top: null, counted: false, others: [] });
});

test("S10: focus без совпадения в оценках (score: null) — не засчитан", () => {
  const focus = mk(14, "Кладовщик", null, { counted: false, features: {}, explanation: null, model: null });
  assert.equal(dossierMatches(data({ focus })).counted, false);
});

test("S10: тексты — «Ещё подходит: N», строка «должность · балл», «не подходит»", () => {
  assert.equal(othersTitle(2), "Ещё подходит: 2");
  assert.equal(otherRowText(B), "Схемотехник · 74");
  assert.equal(notCountedText("Кладовщик"), "По должности «Кладовщик» не подходит: не совпали ни навыки, ни название");
});

test("S10: значок балла в шапке — по должности из адреса; без неё — лучший", () => {
  assert.equal(headerScore(data({ focus: { ...B, counted: true } })), 74);
  assert.equal(headerScore(data({ focus: mk(14, "Кладовщик", 0, { counted: false }) })), 0);
  assert.equal(headerScore(data({ focus: mk(14, "Кладовщик", null, { counted: false }) })), null);
  assert.equal(headerScore(data({ focus: null })), 91);
});

// ------------------------------------------------------------------ экран

test("S10: на экране сверху разбор должности из адреса, «Ещё подходит: 2» свёрнут, в нём строки «должность · балл»", () => {
  const built = view(data({ focus: { ...B, counted: true } }), env());
  const first = built.nodes[1].children.find((c) => c.textContent.includes("Из чего сложился балл"));   // правая колонка начинается с разбора
  assert.ok(first);
  const right = findAll(built.nodes[1], (n) => n.getAttribute("class") === "stack")[1];
  assert.match(right.children[0].textContent, /«Схемотехник»/);
  assert.doesNotMatch(right.children[0].textContent, /Инженер-электронщик/);
  const others = findAll(built.nodes[1], (n) => n.localName === "details" && /Ещё подходит: 2/.test(n.children[0].textContent));
  assert.equal(others.length, 1);
  assert.equal(others[0].getAttribute("open"), null, "свёрнут");
  const rows = findAll(others[0], (n) => n.localName === "summary").map((s) => s.textContent);
  assert.ok(rows.some((r) => r.includes("Инженер-электронщик · 91")));
  assert.ok(rows.some((r) => r.includes("Конструктор · 63")));
});

test("S10: не засчитанная должность — текст «не подходит», разбора моделью у неё нет", () => {
  const focus = mk(14, "Кладовщик", 0, { counted: false, features: { _no_core: {} }, explanation: null, model: null });
  const built = view(data({ focus }), env());
  assert.match(text(built), /По должности «Кладовщик» не подходит: не совпали ни навыки, ни название/);
  assert.match(text(built), /Ещё подходит: 3/);
  assert.equal(built.slots.has(14), false);
});

test("S10: нет оценок и нет должности — прежняя подсказка «Оценок пока нет»", () => {
  assert.match(text(view(data({ matches: [], focus: null }), env())), /Оценок пока нет/);
});

// ------------------------------------------------------------------ загрузка и модель по раскрытию

function open({ query = {}, reply = {}, session } = {}) {
  const posts = [];
  const gets = [];
  const api = {
    get: async (url, options) => { gets.push([url, options && options.query]); return data(reply); },
    post: async (url, body) => { posts.push([url, body]); return { text: `Разбор модели ${body.role_profile_id}`, by: "model" }; },
  };
  const ac = new AbortController();
  globalThis.window = { addEventListener() {}, removeEventListener() {} };
  const box = new FakeNode("div");
  const ctx = { api, signal: ac.signal, params: { id: "7" }, query, session: session || env().session };
  return render(box, ctx).then(() => settle()).then(() => ({ posts, gets, box }));
}

test("S10: role из адреса уходит в запрос досье как role_profile_id; без него — запрос прежний", async () => {
  const withRole = await open({ query: { role: "12" }, reply: { focus: { ...B, counted: true } } });
  assert.deepEqual(withRole.gets[0], ["/api/person/7/dossier", { role_profile_id: 12 }]);
  const junk = await open({ query: { role: "abc" } });
  assert.equal(junk.gets[0][0], "/api/person/7/dossier");
  assert.equal(junk.gets[0][1], undefined);
});

test("S10: разбор моделью — сразу только у верхней; остальные — по раскрытию, один раз", async () => {
  const { posts, box } = await open({ query: { role: "12" }, reply: { focus: { ...B, counted: true } } });
  assert.deepEqual(posts, [["/api/person/7/explain", { role_profile_id: 12 }]]);
  const rows = findAll(box, (n) => n.localName === "summary" && n.textContent.includes("Конструктор · 63"));
  assert.equal(rows.length, 1);
  click(rows[0]);
  await settle();
  assert.deepEqual(posts[1], ["/api/person/7/explain", { role_profile_id: 13 }]);
  assert.match(box.textContent, /Разбор модели 13/);
  click(rows[0]);
  await settle();
  assert.equal(posts.length, 2, "повторное раскрытие не просит модель снова");
});

test("S10: llm_assist_enabled=false — ни сверху, ни по раскрытию запросов к модели нет", async () => {
  const { posts, box } = await open({ query: { role: "12" }, reply: { focus: { ...B, counted: true }, llm_assist_enabled: false } });
  click(findAll(box, (n) => n.localName === "summary" && n.textContent.includes("Конструктор · 63"))[0]);
  await settle();
  assert.deepEqual(posts, []);
});

test("S10: не засчитанная — модель не просим и по ней; верхней нет, остальные ждут раскрытия", async () => {
  const focus = mk(14, "Кладовщик", 0, { counted: false, features: { _no_core: {} }, explanation: null, model: null });
  const { posts } = await open({ query: { role: "14" }, reply: { focus } });
  assert.deepEqual(posts, []);
});
