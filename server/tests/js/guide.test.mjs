// «Как работает портал» (S19): текст справки, таблица ролей и прав, «что доступно вам» по /api/me.permissions, открыт ли блок при первом входе
import assert from "node:assert/strict";
import test from "node:test";

import {
  BOOKMARK_HASH, CANNOT, CAN, GUIDE_ROLES, ROLE_PERMS, RULES, SECTIONS, guideKey, guideOpen, markGuideSeen, myRights, rightsTable, versionLine,
} from "../../web/js/guide.js";
import { ROLE_TITLES } from "../../web/js/nav-model.js";

const can = (...perms) => (p) => perms.includes(p);
const ALL_TEXT = JSON.stringify({ SECTIONS, RULES, CAN, CANNOT });

test("разделы справки идут сверху вниз: что делает, кто что может, правила, умеет и не умеет", () => {
  assert.deepEqual(SECTIONS.map((s) => s.id), ["what", "roles", "rules", "can"]);
  assert.deepEqual(SECTIONS.map((s) => s.title), ["Что делает портал", "Кто что видит и может", "Правила", "Что портал умеет и чего не умеет"]);
  assert.ok(SECTIONS[0].paragraphs.length >= 3);
});

test("в таблице прав — четыре роли в порядке спеки и подписи, как в «Доступе»", () => {
  assert.deepEqual(GUIDE_ROLES, ["recruiter", "head_recruiter", "hiring_manager", "director"]);
  const table = rightsTable();
  assert.deepEqual(table.columns.map((c) => c.title), GUIDE_ROLES.map((r) => ROLE_TITLES[r]));
  assert.ok(table.rows.length >= 12);
  for (const row of table.rows) {
    assert.equal(row.cells.length, 4, row.title);
    assert.ok(row.title.length > 5, row.title);
    for (const cell of row.cells) assert.ok(cell.text.length > 0, row.title);
  }
});

test("таблица совпадает с матрицей прав из спеки: кто что может", () => {
  const byTitle = (part) => rightsTable().rows.find((r) => r.title.includes(part));
  const yes = (row) => row.cells.map((c) => c.yes);
  assert.deepEqual(yes(byTitle("Вся база")), [true, true, false, false]);
  assert.deepEqual(yes(byTitle("Открыть контакт")), [true, true, false, false]);
  assert.deepEqual(yes(byTitle("Загрузить резюме")), [true, true, false, false]);
  assert.deepEqual(yes(byTitle("Утвердить портрет")), [false, true, false, false]);
  assert.deepEqual(yes(byTitle("Выдать код")), [true, true, false, false]);
  assert.deepEqual(yes(byTitle("Роли и доступ")), [false, true, false, false]);
  assert.deepEqual(yes(byTitle("Передать")), [false, false, true, true]);
  assert.deepEqual(yes(byTitle("Решить по передачам")), [true, true, false, false]);
  assert.deepEqual(yes(byTitle("Журнал изменений")), [false, true, false, true]);   // report.read: у директора остаётся
  assert.deepEqual(yes(byTitle("Править портрет")), [true, true, true, true]);
  assert.deepEqual(yes(byTitle("мой балл")), [true, true, true, true]);
});

test("у руководителя и директора права названы со своей границей, без контактов", () => {
  const rows = rightsTable().rows;
  const base = rows.find((r) => r.title.includes("Вся база"));
  assert.match(base.cells[2].text, /нет/);
  const portrait = rows.find((r) => r.title.includes("Править портрет"));
  assert.match(portrait.cells[2].text, /своего подразделения/);
  assert.match(portrait.cells[3].text, /всей компании/);
  const mine = rows.find((r) => r.title.includes("Посмотреть людей"));
  assert.match(mine.cells[2].text, /своего подразделения/);
  assert.match(mine.cells[2].text, /без контактов/);
});

test("матрица прав: только отдел персонала видит всю базу и грузит резюме; руководители — нет", () => {
  for (const role of ["recruiter", "head_recruiter"]) {
    assert.ok(ROLE_PERMS[role].includes("base.all"), role);
    assert.ok(ROLE_PERMS[role].includes("collect.run"), role);
    assert.ok(ROLE_PERMS[role].includes("contact.open"), role);
  }
  for (const role of ["hiring_manager", "director"]) {
    for (const perm of ["base.all", "collect.run", "contact.open", "dossier.export", "person.take", "profile.approve", "access.manage"]) assert.equal(ROLE_PERMS[role].includes(perm), false, `${role} ${perm}`);
    assert.ok(ROLE_PERMS[role].includes("handoff.create"), role);
  }
  assert.ok(ROLE_PERMS.head_recruiter.includes("access.manage"));
  assert.equal(ROLE_PERMS.recruiter.includes("access.manage"), false);
  assert.equal(ROLE_PERMS.recruiter.includes("profile.approve"), false);
  assert.ok(ROLE_PERMS.director.includes("report.read"));
});

test("правила — с цифрами из спеки", () => {
  const text = RULES.join(" ");
  for (const part of ["любой длины", "50 знаков", "72 часа", "500 просмотров", "18:00", "с понедельника на вторник", "платный контакт", "новая версия", "руководитель отдела персонала"]) {
    assert.ok(text.includes(part) || ALL_TEXT.includes(part), part);
  }
  assert.ok(RULES.length >= 9);
});

test("правило о версии: где номер и что обновление ничего не теряет (releases S11)", () => {
  const rule = RULES.find((r) => r.startsWith("Номер версии портала"));
  assert.ok(rule);
  for (const part of ["внизу этой справки", "до 8:00", "сохраняются"]) assert.ok(rule.includes(part), part);
});

test("умеет и не умеет: главные границы названы прямо", () => {
  const cannot = CANNOT.join(" ").toLowerCase();
  for (const part of ["сам не пишет людям", "не открывает контакты без человека", "в обход", "не пишет в 1С", "бота"]) assert.ok(cannot.includes(part.toLowerCase()), part);
  assert.ok(CAN.length >= 5);
  assert.ok(CAN.join(" ").includes("балл считает программа"));
});

test("«Что доступно вам» — только из прав, которые пришли в /api/me", () => {
  assert.deepEqual(myRights(can()), []);
  const manager = myRights(can("base.read", "profile.edit", "handoff.create", "tweak.own", "feedback.write"));
  assert.ok(manager.length >= 3);
  assert.ok(manager.every((text) => !/контакт/.test(text) || /без контактов/.test(text)));
  const hr = myRights(can("base.read", "base.all", "contact.open", "collect.run", "access.manage"));
  assert.ok(hr.some((t) => /контакт/.test(t)));
  assert.ok(hr.some((t) => /Загрузить резюме/.test(t)));
  assert.ok(hr.some((t) => /роли и коды/.test(t) || /доступ/i.test(t)));
  assert.equal(myRights(can("settings.edit")).length, 1);
  assert.deepEqual(myRights(can("неведомое.право")), []);
});

test("блок открыт при первом входе и свёрнут потом; хранилище закрыто — не навязываем", () => {
  const store = new Map();
  const storage = { getItem: (k) => (store.has(k) ? store.get(k) : null), setItem: (k, v) => store.set(k, String(v)) };
  assert.equal(guideKey({ id: 7 }), "hrGuideSeen:7");
  assert.equal(guideOpen(storage, { id: 7 }), true);
  markGuideSeen(storage, { id: 7 });
  assert.equal(guideOpen(storage, { id: 7 }), false);
  assert.equal(guideOpen(storage, { id: 8 }), true);   // другой человек на этом компьютере — свой первый вход
  const broken = { getItem() { throw new Error("закрыто"); }, setItem() { throw new Error("закрыто"); } };
  assert.equal(guideOpen(broken, { id: 7 }), false);
  assert.doesNotThrow(() => markGuideSeen(broken, { id: 7 }));
  assert.equal(guideOpen(null, { id: 7 }), false);
});

test("S21: правила — недельная сводка замечаний по пятницам, в Телеграм и на почту, без имён кандидатов; личное обучение видит и руководитель", () => {
  const weekly = RULES.find((r) => r.includes("недельная сводка замечаний"));
  assert.ok(weekly, "правило про недельную сводку замечаний");
  for (const part of ["пятниц", "18:30", "по Москве", "Телеграм", "почту", "руководителю", "без имён кандидатов", "контактов"]) assert.ok(weekly.includes(part), part);
  const personal = RULES.find((r) => r.startsWith("Личное обучение"));
  assert.ok(/замечания.*видите вы, агент и руководитель — в недельной сводке/.test(personal), "замечания видит и руководитель — в недельной сводке");
  assert.ok(personal.includes("поправки"), "поправки остаются личными");
  assert.equal(RULES.join(" ").includes("видны вам и агенту"), false);
});

test("releases S1: внизу справки — номер и дата версии из /api/version", () => {
  assert.equal(versionLine({ version: "v1.1.0", date: "2026-11-10" }), "Версия v1.1.0 · 10.11.2026");
  assert.equal(versionLine({ version: "v1.1.0", date: null }), "Версия v1.1.0");
  assert.equal(versionLine({ version: "unknown", date: null }), null);
  assert.equal(versionLine(null), null);
});

test("semantic-search: синонимы правят рекрутер и руководитель ОП, руководители подразделений только видят", () => {
  const row = rightsTable().rows.find((r) => r.title.includes("Синонимы"));
  assert.equal(row.perm, "profile.synonyms");
  assert.deepEqual(row.cells.map((c) => c.yes), [true, true, false, false]);
  assert.match(row.cells[2].text, /только видят/);
  assert.match(row.cells[3].text, /только видят/);
  assert.ok(myRights(can("profile.synonyms")).some((t) => /синоним/i.test(t)));
  assert.equal(myRights(can("base.read", "profile.edit")).some((t) => /синоним/i.test(t)), false);
});

test("semantic-search: правила о синонимах, близости по смыслу и суточных пределах — с цифрами из спеки", () => {
  const text = RULES.join(" ");
  for (const part of ["300 полных резюме", "500 раз в сутки", "не больше 300", "не меньше 200", "100 раз", "без утверждения", "откатить", "Близость по смыслу", "02:30", "не учтено", "только видят"]) {
    assert.ok(text.includes(part), part);
  }
  assert.ok(CAN.some((t) => /по смыслу/.test(t)));
});

test("funnel-report: права воронки — утверждает наборы и отменяет любую отметку только руководитель ОП, руководители — доска только для чтения", () => {
  const rows = rightsTable().rows;
  const approve = rows.find((r) => r.perm === "stage.approve");
  assert.ok(approve, "строка о праве stage.approve");
  assert.deepEqual(approve.cells.map((c) => c.yes), [false, true, false, false]);
  assert.ok(ROLE_PERMS.head_recruiter.includes("stage.approve"));
  for (const role of ["recruiter", "hiring_manager", "director"]) assert.equal(ROLE_PERMS[role].includes("stage.approve"), false, role);
  const mark = rows.find((r) => r.title.startsWith("Итог этапа"));
  assert.deepEqual(mark.cells.map((c) => c.yes), [true, true, false, false]);
  assert.match(mark.cells[2].text, /только для чтения/);
  const report = rows.find((r) => r.title.startsWith("Отчёт воронки"));
  assert.deepEqual(report.cells.map((c) => c.yes), [true, true, false, false]);
  assert.match(report.cells[0].text, /только свой/);
  assert.match(report.cells[1].text, /весь отдел/);
  assert.ok(myRights(can("stage.approve")).some((t) => /наборы этапов/.test(t)));
  assert.equal(myRights(can("base.read", "profile.edit")).some((t) => /этап/.test(t)), false);
});

test("funnel-report: правила воронки — этапы и 8 строк, утверждение набора, причины, отмена в тот же день, пауза, видимость отчётов", () => {
  const text = RULES.join(" ");
  for (const part of ["8 строк", "Отобранные резюме", "Пришедшие в 1 день", "утверждает руководитель отдела персонала", "отозвать",
    "нет в наборе", "назад и через этап нельзя", "«другое» — с комментарием", "Отказ от оффера", "в тот же день по Москве", "Причина отмены обязательна",
    "дни паузы", "новых людей брать нельзя", "только свой отчёт", "сравнение рекрутеров", "без модели", "v1.3.0"]) {
    assert.ok(text.includes(part), part);
  }
  assert.ok(CAN.some((t) => /воронку вакансии, рекрутера и отдела/.test(t)));
  assert.ok(CANNOT.some((t) => /этапы и итоги воронки/.test(t)));
});

test("hh-integration S8: комментарий обязателен, но без минимума — ни «200 знаков», ни «100 знаков» в справке", () => {
  const text = JSON.stringify({ SECTIONS, RULES, CAN, CANNOT, rows: rightsTable().rows });
  for (const stale of ["200 знаков", "100 знаков", "от 200", "от 100"]) assert.equal(text.includes(stale), false, stale);
  const rule = RULES.find((r) => r.startsWith("«Временно отложить»"));
  for (const part of ["закрытие вакансии", "«Другое»", "любой длины"]) assert.ok(rule.includes(part), part);
});

test("hh-integration S1–S4: правило об откликах hh — связь, «Отобранные резюме», часы опроса, на hh ничего не отправляется, причина в «Схеме»", () => {
  const rule = RULES.find((r) => r.startsWith("Отклики hh"));
  assert.ok(rule, "правило об откликах hh");
  for (const part of ["«hh: …»", "«Отобранные резюме»", "«отклик hh»", "08:00 до 20:00", "по Москве", "30 минут", "до связи, не берутся",
    "в «Сегодня» не попадает", "«Открыть контакт»", "ничего не отправляет", "«Схеме»"]) assert.ok(rule.includes(part), part);
  assert.ok(RULES.join(" ").includes("Итог для выбранных"));
  assert.ok(RULES.join(" ").includes("до 200 людям"));
  assert.ok(RULES.join(" ").includes("не чаще раза в секунду"));
  assert.ok(CAN.some((t) => /отклики и приглашения с hh/.test(t)));
  assert.ok(CANNOT.some((t) => /Не отвечает на отклики hh/.test(t)));
});

test("hh-integration S5–S7: закладка «В портал» — где поставить, только номер резюме, просмотр только по «Добавить»; ссылка на страницу закладки", () => {
  const rule = RULES.find((r) => r.startsWith("Закладка «В портал»"));
  assert.ok(rule, "правило о закладке");
  for (const part of ["«Закладка для hh»", "«добавлен с hh»", "только номер резюме", "страницу hh не читает", "ничего не тратит", "1 просмотр hh",
    "«Добавить»", "«уже в воронке»"]) assert.ok(rule.includes(part), part);
  assert.equal(BOOKMARK_HASH, "#/hh-bookmark");
  const row = rightsTable().rows.find((r) => r.title.includes("закладкой «В портал»"));
  assert.equal(row.perm, "person.take");
  assert.deepEqual(row.cells.map((c) => c.yes), [true, true, false, false]);
  assert.ok(myRights(can("person.take")).some((t) => /В портал/.test(t)));
});

test("hh-integration S9–S11: закрытие с вопросом о поиске, «не засчитано», досье по месту открытия, поиск по фамилии — только отдел персонала", () => {
  const text = RULES.join(" ");
  for (const part of ["«Продолжать поиск людей по должности?»", "«поиск остановлен»", "«Открыть заново» включают поиск", "«Не засчитано»",
    "ни одного её ключевого слова", "откуда его открыли", "«Ещё подходит: N»", "Поиск по фамилии", "от 2 букв", "ё = е", "ФИО известно порталу",
    "без текста запроса"]) assert.ok(text.includes(part), part);
  const link = rightsTable().rows.find((r) => r.title.startsWith("Связать вакансию с hh"));
  assert.equal(link.perm, "vacancy.edit");
  assert.deepEqual(link.cells.map((c) => c.yes), [true, true, false, false]);
  const byName = rightsTable().rows.find((r) => r.title.startsWith("Поиск по фамилии"));
  assert.equal(byName.perm, "base.all");
  assert.deepEqual(byName.cells.map((c) => c.yes), [true, true, false, false]);
  assert.match(byName.cells[2].text, /только у отдела персонала/);
  assert.equal(myRights(can("base.read", "profile.edit", "handoff.create")).some((t) => /фамили/.test(t)), false);
  const mark = rightsTable().rows.find((r) => r.title.startsWith("Итог этапа"));
  assert.match(mark.title, /сразу нескольким/);
});
