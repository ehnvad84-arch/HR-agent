// hh-integration S3, S8: выбор нескольких людей на этапе и общий итог (U3) без DOM
import assert from "node:assert/strict";
import test from "node:test";

import {
  MARKS_HINT, MAX_PICK, barText, buildMarks, droppedNote, emptySelection, marksNotice, marksSave, marksTitle, pickAll, pickState,
  pickedIn, pruneSelection, selectAllLabel, selectLabel, togglePick,
} from "../../web/js/screens/marks-model.js";

test("S3: флажок — выбор копится на одном этапе", () => {
  let r = togglePick(emptySelection(), 1, 11, true);
  assert.deepEqual(r.selection, { slot: 1, ids: [11] });
  assert.equal(r.droppedSlot, null);
  r = togglePick(r.selection, 1, 12, true);
  assert.deepEqual(r.selection, { slot: 1, ids: [11, 12] });
  r = togglePick(r.selection, 1, 11, false);
  assert.deepEqual(r.selection, { slot: 1, ids: [12] });
  r = togglePick(r.selection, 1, 12, false);
  assert.deepEqual(r.selection, emptySelection());   // последний снят — выбора нет
});

test("S3: флажок другого этапа снимает прежний выбор и сообщает, где он был", () => {
  const first = togglePick(emptySelection(), 1, 11, true).selection;
  const r = togglePick(first, 2, 21, true);
  assert.deepEqual(r.selection, { slot: 2, ids: [21] });
  assert.equal(r.droppedSlot, 1);
  assert.equal(droppedNote("Отобранные резюме"),
    "Выбор на этапе «Отобранные резюме» снят: общий итог можно отметить только людям одного этапа");
});

test("S3: повторный флажок не задваивает человека; снять невыбранного — ничего не меняет", () => {
  const sel = togglePick(emptySelection(), 1, 11, true).selection;
  assert.deepEqual(togglePick(sel, 1, 11, true).selection, sel);
  assert.deepEqual(togglePick(sel, 1, 99, false).selection, sel);
  assert.deepEqual(togglePick(sel, 2, 99, false).selection, sel);   // чужой этап: выбор не трогаем
});

test("S3: «Выбрать всех на этапе» — все, частично (indeterminate), никого; снять — очищает", () => {
  const ids = [1, 2, 3];
  const all = pickAll(emptySelection(), 1, ids, true);
  assert.deepEqual(all.selection, { slot: 1, ids: [1, 2, 3] });
  assert.equal(pickState(all.selection, 1, 3), "all");
  const some = togglePick(all.selection, 1, 2, false).selection;
  assert.equal(pickState(some, 1, 3), "some");
  assert.equal(pickState(some, 2, 3), "none");   // на другом этапе — ничего
  assert.equal(pickState(emptySelection(), 1, 3), "none");
  assert.equal(pickState(emptySelection(), 1, 0), "none");   // пустой этап
  assert.deepEqual(pickAll(all.selection, 1, ids, false).selection, emptySelection());
  assert.equal(pickAll(all.selection, 2, [7, 8], true).droppedSlot, 1);
  assert.deepEqual(pickAll(all.selection, 2, [7, 8], true).selection, { slot: 2, ids: [7, 8] });
});

test("S3: за раз не больше 200 человек — «выбрать всех» берёт первых 200 и говорит об этом", () => {
  assert.equal(MAX_PICK, 200);
  const ids = Array.from({ length: 250 }, (_, i) => i + 1);
  const all = pickAll(emptySelection(), 1, ids, true);
  assert.equal(all.selection.ids.length, 200);
  assert.equal(all.capped, true);
  assert.equal(pickState(all.selection, 1, 250), "some");
  const full = { slot: 1, ids: ids.slice(0, 200) };
  const one = togglePick(full, 1, 201, true);
  assert.equal(one.selection.ids.length, 200);
  assert.equal(one.capped, true);
  assert.equal(pickAll(emptySelection(), 1, ids.slice(0, 5), true).capped, false);
});

test("S3: pickedIn — выбранные только на этом этапе", () => {
  const sel = { slot: 2, ids: [5, 6] };
  assert.deepEqual(pickedIn(sel, 2), [5, 6]);
  assert.deepEqual(pickedIn(sel, 1), []);
});

test("S3: подписи — флажок карточки, «выбрать всех», полоса, окно, кнопка", () => {
  assert.equal(selectLabel("Иванов Пётр"), "Выбрать: Иванов Пётр");
  assert.equal(selectAllLabel(200), "Выбрать всех на этапе (200)");
  assert.equal(barText(2), "Выбрано: 2");
  assert.equal(marksTitle(1), "Итог этапа: 1 человек");
  assert.equal(marksTitle(2), "Итог этапа: 2 человека");
  assert.equal(marksTitle(18), "Итог этапа: 18 человек");
  assert.equal(marksSave(18), "Сохранить итог для 18");
  assert.equal(MARKS_HINT, "На hh ничего не отправляется");
});

test("S3: тело POST …/marks — люди с этапом, общий итог, причина, комментарий", () => {
  const items = [11, 12];
  assert.deepEqual(buildMarks({ items, slot: 1, outcome: "passed" }),
    { ok: true, payload: { items: [{ candidate_id: 11, slot: 1 }, { candidate_id: 12, slot: 1 }], outcome: "passed" } });
  assert.deepEqual(buildMarks({ items, slot: 1, outcome: "passed", comment: " Хорошо ", when: "2026-12-10T10:00" }).payload,
    { items: [{ candidate_id: 11, slot: 1 }, { candidate_id: 12, slot: 1 }], outcome: "passed", comment: "Хорошо" });   // даты встречи в общем итоге нет
  assert.deepEqual(buildMarks({ items, slot: 4, outcome: "failed", reason: "skills" }).payload,
    { items: [{ candidate_id: 11, slot: 4 }, { candidate_id: 12, slot: 4 }], outcome: "failed", reason: "skills" });
  assert.deepEqual(buildMarks({ items, slot: 8, outcome: "refused", fixedReason: "no_first_day" }).payload.reason, "no_first_day");
});

test("S3: ошибки заполнения — нет людей, нет итога, нет причины, «Другое» без комментария", () => {
  assert.equal(buildMarks({ items: [], slot: 1, outcome: "passed" }).error, "Выберите людей на этапе");
  assert.equal(buildMarks({ items: [1], slot: 1, outcome: "" }).error, "Выберите итог");
  assert.equal(buildMarks({ items: [1], slot: 1, outcome: "failed" }).error, "Выберите причину");
  assert.equal(buildMarks({ items: [1], slot: 1, outcome: "failed", reason: "other", min: 1 }).error, "Опишите причину: комментарий обязателен");
  assert.equal(buildMarks({ items: [1], slot: 1, outcome: "failed", reason: "other", comment: ".", min: 1 }).ok, true);   // S8: хватает одного знака
  const many = Array.from({ length: 201 }, (_, i) => i + 1);
  assert.equal(buildMarks({ items: many, slot: 1, outcome: "passed" }).error, "За раз можно отметить не больше 200 человек");
});

test("S3: итог — «Итог сохранён для 18», не сохранённые — с именем и причиной сервера", () => {
  const names = new Map([[1, "Иванов Пётр"], [2, "Петров Сергей"], [3, "Сидоров Антон"]]);
  const ok = marksNotice({ saved: [1, 2, 3], failed: [] }, names);
  assert.deepEqual(ok, { text: "Итог сохранён для 3", failures: [], saved: 3 });
  const part = marksNotice({ saved: [1, 2], failed: [{ candidate_id: 3, error: "stale", message: "этап кандидата уже другой — обновите страницу" }] }, names);
  assert.equal(part.text, "Итог сохранён для 2");
  assert.deepEqual(part.failures, ["Сидоров Антон: этап кандидата уже другой — обновите страницу"]);
  const none = marksNotice({ saved: [], failed: [{ candidate_id: 9, error: "not_found" }] }, names);
  assert.equal(none.text, "Итог не сохранён ни для кого");
  assert.deepEqual(none.failures, ["Человек: не сохранён"]);   // имени и текста нет — запасные
});

test("S3: после перерисовки доски выбор оставляет только тех, кто ещё на этом этапе", () => {
  const stages = [{ slot: 1, people: [{ candidate_id: 1 }, { candidate_id: 3 }] }, { slot: 2, people: [{ candidate_id: 2 }] }];
  assert.deepEqual(pruneSelection({ slot: 1, ids: [1, 2, 3] }, stages), { slot: 1, ids: [1, 3] });   // 2 ушёл на другой этап
  assert.deepEqual(pruneSelection({ slot: 1, ids: [9] }, stages), emptySelection());
  assert.deepEqual(pruneSelection({ slot: 7, ids: [1] }, stages), emptySelection());   // этапа больше нет
  assert.deepEqual(pruneSelection(emptySelection(), stages), emptySelection());
});
