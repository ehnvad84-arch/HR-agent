// hh-integration S1, S2, S4: строка hh у вакансии, окно «Вакансия на hh», пометки «отклик hh» / «добавлен с hh»
import assert from "node:assert/strict";
import test from "node:test";

import {
  NO_LINK_TEXT, SEARCH_FROM, hhLinkInfo, hhRows, linkActionText, linkFailText, loadFailText, originChip, unlinkHint,
} from "../../web/js/screens/hh-model.js";

const NOW = new Date(2026, 11, 8, 12, 0, 0);
const LINK = { hh_vacancy_id: "9101", name: "Инженер-схемотехник (Altium)", area: "Москва", linked_at: "2026-12-01T09:00:00",
  polled_at: new Date(2026, 11, 8, 10, 40).toISOString(), error: null, responses: 200 };

test("S1: строка hh у вакансии — название, город, откликов, время сбора", () => {
  const info = hhLinkInfo(LINK, NOW);
  assert.equal(info.linked, true);
  assert.equal(info.text, "hh: «Инженер-схемотехник (Altium)», Москва · откликов 200 · сбор 10:40");
  assert.equal(info.broken, false);
  assert.equal(linkActionText(LINK), "Сменить");
});

test("S1: не связана — «hh: не связана» и «Связать с hh»", () => {
  for (const none of [null, undefined]) {
    const info = hhLinkInfo(none, NOW);
    assert.equal(info.linked, false);
    assert.equal(info.text, NO_LINK_TEXT);
    assert.equal(NO_LINK_TEXT, "hh: не связана");
    assert.equal(linkActionText(none), "Связать с hh");
  }
});

test("S1: сбор в другой день — с днём; опроса ещё не было — «ещё не опрашивалась»; города нет — без запятой", () => {
  assert.equal(hhLinkInfo({ ...LINK, polled_at: new Date(2026, 11, 7, 18, 5).toISOString() }, NOW).text,
    "hh: «Инженер-схемотехник (Altium)», Москва · откликов 200 · сбор вчера, 18:05");
  assert.equal(hhLinkInfo({ ...LINK, polled_at: null, responses: 0 }, NOW).text,
    "hh: «Инженер-схемотехник (Altium)», Москва · откликов 0 · ещё не опрашивалась");
  assert.equal(hhLinkInfo({ ...LINK, area: null }, NOW).text, "hh: «Инженер-схемотехник (Altium)» · откликов 200 · сбор 10:40");
});

test("S4: сбор сломан — плашка «отклики не собираются — причина в «Схеме»», причина — в подсказке", () => {
  const info = hhLinkInfo({ ...LINK, error: "hh не отвечает" }, NOW);
  assert.equal(info.broken, true);
  assert.equal(info.chip, "отклики не собираются — причина в «Схеме»");
  assert.equal(info.reason, "Причина: hh не отвечает");
  assert.equal(info.text, "hh: «Инженер-схемотехник (Altium)», Москва · откликов 200");   // время удачного сбора не показываем
});

test("S2: пометка на карточке — «отклик hh» синяя, «добавлен с hh» фиолетовая, обычной пары нет", () => {
  assert.deepEqual(originChip("hh_response"), { text: "отклик hh", tone: "b" });
  assert.deepEqual(originChip("hh_bookmark"), { text: "добавлен с hh", tone: "v" });
  assert.equal(originChip(null), null);
  assert.equal(originChip(undefined), null);
  assert.equal(originChip("recruiter"), null);
});

// ------------------------------------------------------------------ окно «Вакансия на hh» (U2)

const ITEMS = [
  { hh_id: "9101", name: "Инженер-схемотехник (Altium)", area: "Москва", responses: 200, published_at: "2026-12-01T10:15:30+0300", linked_vacancy: null },
  { hh_id: "9102", name: "Инженер-конструктор", area: "Зеленоград", responses: 37, published_at: "2026-11-20T08:00:00+0300", linked_vacancy: null },
  { hh_id: "9103", name: "Монтажник РЭА", area: "Москва", responses: 5, published_at: null, linked_vacancy: { vacancy_id: 7, title: "Монтажник, цех 2" } },
  { hh_id: "9104", name: "Кладовщик", area: null, responses: null, published_at: null, linked_vacancy: { vacancy_id: null, title: null } },
  { hh_id: "9105", name: "Эта же", area: "Москва", responses: 1, published_at: null, linked_vacancy: { vacancy_id: 3, title: "Эта вакансия" } },
];

test("S1: строка списка — название · город · опубликована ДД.ММ · откликов N", () => {
  const [a, b] = hhRows(ITEMS, { vacancyId: 3 });
  assert.equal(a.title, "Инженер-схемотехник (Altium)");
  assert.equal(a.meta, "Москва · опубликована 01.12 · откликов 200");
  assert.equal(b.meta, "Зеленоград · опубликована 20.11 · откликов 37");
  assert.equal(a.disabled, false);
  assert.equal(a.note, "");
});

test("S1: связанная с другой вакансией — недоступна, «связана с «…»»; с невидимой — без названия", () => {
  const rows = hhRows(ITEMS, { vacancyId: 3 });
  assert.equal(rows[2].disabled, true);
  assert.equal(rows[2].note, "связана с «Монтажник, цех 2»");
  assert.equal(rows[2].meta, "Москва · откликов 5 · связана с «Монтажник, цех 2»");
  assert.equal(rows[3].disabled, true);
  assert.equal(rows[3].meta, "связана с другой вакансией портала");
});

test("ревью M2: связанная с закрытой вакансией — доступна, связь перейдёт сюда", () => {
  const items = [
    { hh_id: "9106", name: "Схемотехник", area: "Москва", responses: 3, published_at: null, linked_vacancy: { vacancy_id: 9, title: "Схемотехник, 2025", closed: true } },
    { hh_id: "9107", name: "Кладовщик", area: null, responses: null, published_at: null, linked_vacancy: { vacancy_id: null, title: null, closed: true } },
  ];
  const [seen, unseen] = hhRows(items, { vacancyId: 3 });
  assert.equal(seen.disabled, false);
  assert.equal(seen.current, false);
  assert.equal(seen.note, "была у закрытой «Схемотехник, 2025» — связь перейдёт сюда");
  assert.equal(unseen.disabled, false);
  assert.equal(unseen.note, "была у закрытой вакансии портала — связь перейдёт сюда");
});

test("S1: связанная с этой вакансией — доступна и помечена как текущая", () => {
  const row = hhRows(ITEMS, { vacancyId: 3 })[4];
  assert.equal(row.disabled, false);
  assert.equal(row.current, true);
  assert.equal(row.note, "связана с этой вакансией");
  assert.equal(hhRows(ITEMS, { vacancyId: 3 }).filter((r) => r.current).length, 1);
});

test("S1: «Найти по названию» — подстрока без регистра, ё = е; от 10 вакансий поле показывается", () => {
  assert.equal(SEARCH_FROM, 10);
  assert.deepEqual(hhRows(ITEMS, { vacancyId: 3, query: "ИНЖЕНЕР" }).map((r) => r.id), ["9101", "9102"]);
  assert.deepEqual(hhRows([{ ...ITEMS[0], name: "Бухгалтер-ревизор Ёлкин" }], { vacancyId: 3, query: "елкин" }).length, 1);
  assert.equal(hhRows(ITEMS, { vacancyId: 3, query: "  " }).length, 5);
  assert.equal(hhRows(ITEMS, { vacancyId: 3, query: "нет такой" }).length, 0);
});

test("S1: отказы hh при загрузке списка — причина и «сообщите администратору портала»", () => {
  assert.equal(loadFailText({ code: "hh_auth" }), "Портал не подключён к hh: вход не пройден. Сообщите администратору портала.");
  assert.equal(loadFailText({ code: "hh_no_access" }), "У портала нет доступа к вакансиям и откликам hh. Сообщите администратору портала.");
  assert.equal(loadFailText({ code: "hh_unavailable" }), "hh сейчас не отвечает. Попробуйте позже.");
  assert.equal(loadFailText({ code: "network", message: "Сервер недоступен, проверьте подключение" }), "Сервер недоступен, проверьте подключение");
  assert.equal(loadFailText({}), "Не удалось загрузить вакансии hh");
});

test("S1: отказы при связывании — текст сервера (409, 422), отказ hh — как при загрузке", () => {
  assert.equal(linkFailText({ status: 409, code: "hh_linked_elsewhere", message: "Эта вакансия hh уже связана с «Монтажник»" }),
    "Эта вакансия hh уже связана с «Монтажник»");
  assert.equal(linkFailText({ status: 422, code: "not_active", message: "Этой вакансии нет среди активных вакансий компании на hh" }),
    "Этой вакансии нет среди активных вакансий компании на hh");
  assert.equal(linkFailText({ status: 503, code: "hh_unavailable", message: "Hh не отвечает" }), "hh сейчас не отвечает. Попробуйте позже.");
  assert.equal(linkFailText({ status: 409, code: "vacancy_closed", message: "" }), "Не удалось связать вакансию");
});

test("S1: отвязка — отклики остаются", () => {
  assert.match(unlinkHint(LINK), /Инженер-схемотехник \(Altium\)/);
  assert.match(unlinkHint(LINK), /Принятые отклики останутся в воронке/);
});
