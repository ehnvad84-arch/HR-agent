// Общий итог нескольким людям на этапе (hh-integration S3, макет U3) без DOM: выбор флажками, подписи, тело POST …/marks, итог.
// Выбор живёт на одном этапе: флажок другого этапа снимает прежний выбор. Данные из API выводятся только текстом.
import { plural } from "../format.js";
import { buildMark, OTHER_MIN } from "./outcome-model.js";

/** Сколько людей сервер принимает в одном запросе (POST /api/vacancy/{id}/marks). */
export const MAX_PICK = 200;
export const MARKS_HINT = "На hh ничего не отправляется";

export const emptySelection = () => ({ slot: null, ids: [] });

/**
 * Флажок человека: on — выбрать, иначе снять. Другой этап — прежний выбор снимается (droppedSlot — откуда).
 * capped — упёрлись в MAX_PICK, человек не добавлен.
 */
export function togglePick(selection, slot, id, on) {
  const same = selection.slot === slot;
  if (!on) {
    if (!same || !selection.ids.includes(id)) return { selection, droppedSlot: null, capped: false };
    const ids = selection.ids.filter((x) => x !== id);
    return { selection: ids.length ? { slot, ids } : emptySelection(), droppedSlot: null, capped: false };
  }
  const base = same ? selection.ids : [];
  const droppedSlot = !same && selection.ids.length ? selection.slot : null;
  if (base.includes(id)) return { selection, droppedSlot: null, capped: false };
  if (base.length >= MAX_PICK) return { selection, droppedSlot: null, capped: true };
  return { selection: { slot, ids: [...base, id] }, droppedSlot, capped: false };
}

/** «Выбрать всех на этапе»: on — первые MAX_PICK человек этапа, иначе выбор этапа очищается. */
export function pickAll(selection, slot, ids, on) {
  if (!on) return { selection: selection.slot === slot ? emptySelection() : selection, droppedSlot: null, capped: false };
  const droppedSlot = selection.slot !== slot && selection.ids.length ? selection.slot : null;
  const take = ids.slice(0, MAX_PICK);
  return { selection: take.length ? { slot, ids: take } : emptySelection(), droppedSlot, capped: ids.length > MAX_PICK };
}

/** Флажок «Выбрать всех»: all — отмечен, some — частично (indeterminate), none. total — людей на этапе. */
export function pickState(selection, slot, total) {
  const count = selection.slot === slot ? selection.ids.length : 0;
  if (!count || !total) return "none";
  return count >= total ? "all" : "some";
}

/** Доска перерисована: в выборе остаются только те, кто всё ещё на этом этапе (ушёл, отмечен или этапа нет — снимаются). */
export function pruneSelection(selection, stages) {
  const stage = (stages || []).find((s) => s.slot === selection.slot);
  if (!stage) return emptySelection();
  const present = new Set(stage.people.map((p) => p.candidate_id));
  const ids = selection.ids.filter((id) => present.has(id));
  return ids.length ? { slot: selection.slot, ids } : emptySelection();
}

export const pickedIn = (selection, slot) => (selection.slot === slot ? selection.ids : []);

export const selectLabel = (name) => `Выбрать: ${name}`;
export const selectAllLabel = (count) => `Выбрать всех на этапе (${count})`;
export const barText = (count) => `Выбрано: ${count}`;
export const droppedNote = (title) => `Выбор на этапе «${title}» снят: общий итог можно отметить только людям одного этапа`;
export const cappedNote = `Выбрано ${MAX_PICK} человек — больше за раз отметить нельзя`;
export const marksTitle = (count) => `Итог этапа: ${count} ${plural(count, "человек", "человека", "человек")}`;
export const marksSave = (count) => `Сохранить итог для ${count}`;

/**
 * Поля окна → тело POST /api/vacancy/{v}/marks: те же правила, что у одного человека (buildMark), но без даты встречи;
 * ошибка заполнения — текстом по-русски.
 */
export function buildMarks({ items, slot, outcome, reason = "", comment = "", fixedReason = "", min = OTHER_MIN }) {
  if (!items || !items.length) return { ok: false, error: "Выберите людей на этапе" };
  if (items.length > MAX_PICK) return { ok: false, error: `За раз можно отметить не больше ${MAX_PICK} человек` };
  const built = buildMark({ slot, outcome, reason, comment, fixedReason, min });
  if (!built.ok) return built;
  const { slot: _slot, scheduled_at: _when, ...rest } = built.payload;
  return { ok: true, payload: { items: items.map((id) => ({ candidate_id: id, slot })), ...rest } };
}

const FAILED = { stale: "этап кандидата уже другой — обновите страницу" };

/**
 * Ответ сервера → итог на доске: «Итог сохранён для N» и строки по несохранённым «Имя: причина».
 * names — Map candidate_id → имя; причину берём из ответа сервера, без неё — по коду.
 */
export function marksNotice(reply, names) {
  const saved = (reply && reply.saved ? reply.saved : []).length;
  const failures = ((reply && reply.failed) || []).map((f) =>
    `${names.get(f.candidate_id) || "Человек"}: ${f.message || FAILED[f.error] || "не сохранён"}`);
  return { text: saved ? `Итог сохранён для ${saved}` : "Итог не сохранён ни для кого", failures, saved };
}
