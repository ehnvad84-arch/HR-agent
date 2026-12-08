// Действия над вакансией, общие для «Вакансий» и экрана вакансии: закрыть (комментарий обязателен, вопрос «Продолжать поиск людей
// по должности?») и пауза (S9, S14; hh-integration S8, S9).
import { openCommentSheet } from "../decisions.js";
import { h, uid } from "../dom.js";
import { confirmSheet, toast } from "../ui.js";
import {
  CLOSE_HINT, CLOSE_REASONS, CLOSE_STOP_TOAST, CLOSE_TOAST, PAUSE_HINT, PAUSE_TITLE, PAUSE_TOAST, RESUME_TOAST, SOURCING_NO, SOURCING_YES,
  closePayload, closeResult, otherOpen, sourcingContinues, sourcingLegend,
} from "./vacancies-model.js";

const CLOSE_PLACEHOLDER = "Чем закрыта потребность, кто вышел на работу, что стоит учесть агенту в следующий раз по этой должности.";

/** Вопрос «Продолжать поиск людей по должности «…»?»: два ответа, умолчания нет. Возвращает {node, answer()}. */
function sourcingQuestion(title, update) {
  const name = uid("sourcing");
  const row = (value, text) => {
    const input = h("input", { type: "radio", name, value, onChange: update });
    return { input, node: h("label.choice", input, h("span", text)) };
  };
  const yes = row("yes", SOURCING_YES);
  const no = row("no", SOURCING_NO);
  return { node: h("fieldset.choices", { style: "margin-bottom:12px" }, h("legend", sourcingLegend(title)), yes.node, no.node),
    answer: () => (yes.input.checked ? true : no.input.checked ? false : null) };
}

/**
 * Окно закрытия вакансии. open — открытые вакансии (GET /api/vacancies → open): есть другая по этой должности — вопрос не
 * задаётся, пишем «поиск продолжится»; иначе ответ обязателен (кнопка не активна, пока не выбран).
 * Возвращает Promise<{saved, text}>: text — итог для карточки, toast показан.
 */
export async function closeVacancy({ api, signal, vacancy, open = [] }) {
  const known = vacancy.role_code ? vacancy : open.find((v) => v.id === vacancy.id) || vacancy;
  const other = otherOpen(known, open);
  let question = null;
  const result = await openCommentSheet({
    title: `Закрыть вакансию: ${vacancy.title}`, hint: CLOSE_HINT, reasons: CLOSE_REASONS, saveLabel: "Закрыть вакансию",
    placeholder: CLOSE_PLACEHOLDER,
    before: (update) => {
      if (other) return h("p.t2", { style: "margin:0 0 12px" }, sourcingContinues(other));
      question = sourcingQuestion(vacancy.title, update);
      return question.node;
    },
    ready: () => !question || question.answer() !== null,
    send: (text) => api.post(`/api/vacancy/${encodeURIComponent(vacancy.id)}/close`, closePayload(text, question ? question.answer() : null), { signal }),
  });
  if (!result.saved) return { saved: false };
  const keep = question ? question.answer() : true;
  toast(keep === false ? CLOSE_STOP_TOAST : CLOSE_TOAST);
  return { saved: true, text: closeResult(result.length, keep) };
}

/**
 * Пауза: «Поставить на паузу» — с подтверждением, «Снять с паузы» — сразу. Ошибка — исключением (её покажет вызывающий).
 * Возвращает Promise<boolean>: состояние изменилось.
 */
export async function togglePause({ api, signal, vacancy }) {
  const id = encodeURIComponent(vacancy.id);
  if (vacancy.state === "on_hold") {
    await api.post(`/api/vacancy/${id}/resume`, {}, { signal });
    toast(RESUME_TOAST);
    return true;
  }
  const agreed = await confirmSheet({ title: PAUSE_TITLE, hint: PAUSE_HINT, confirmText: "Поставить на паузу" });
  if (!agreed) return false;
  await api.post(`/api/vacancy/${id}/pause`, {}, { signal });
  toast(PAUSE_TOAST);
  return true;
}
