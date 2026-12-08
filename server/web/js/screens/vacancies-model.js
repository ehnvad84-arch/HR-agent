// «Вакансии» без DOM (S21–S23, S38): тексты карточек, подсказки окна закрытия, тело запроса новой вакансии.
// Тексты — из прототипа (VACS, REASONS.closeVacancy, SHEET_HINTS.closeVacancy).
import { absoluteDay, plural } from "../format.js";

export const CLOSE_REASONS = ["человек вышел на работу", "потребность закрыта внутренним переводом", "заявка отозвана заказчиком",
  "ставка заморожена бюджетом", "требования изменились, нужен другой профиль"];
export const CLOSE_HINT = "Опишите, чем закрыта потребность и что стоит учесть в следующий раз по этой должности. "
  + "Ниже ответьте, продолжать ли поиск людей по должности: от ответа зависит, будет ли агент копить подходящих в базу знаний на будущее.";
const CONTINUES = "профиль активен, наблюдение не остановлено.";

// S9: вопрос «Продолжать поиск людей по должности?» — без умолчания; у последней открытой вакансии должности он обязателен
export const sourcingLegend = (title) => `Продолжать поиск людей по должности «${title}»?`;
export const SOURCING_YES = "Да — люди копятся для следующей вакансии";
export const SOURCING_NO = "Нет — не собирать и не показывать, пока по должности нет открытой вакансии";
export const sourcingContinues = (other) => `По должности открыта «${other.title}» — поиск продолжится`;

/**
 * Другая открытая (или на паузе) вакансия той же должности — тогда вопрос не задаётся, поиск и так идёт. Должность — по role_code
 * (GET /api/vacancies); без кода не гадаем: null, вопрос задаётся, а решает сервер.
 */
export function otherOpen(vacancy, open) {
  if (!vacancy || !vacancy.role_code) return null;
  return (open || []).find((v) => v.id !== vacancy.id && v.role_code === vacancy.role_code && (v.state === "open" || v.state === "on_hold")) || null;
}

/** Тело POST /api/vacancy/{id}/close: ответ на вопрос уходит, только если он был задан (true/false). */
export function closePayload(text, keep) {
  const payload = { comment: String(text ?? "").trim() };
  if (keep === true || keep === false) payload.keep_sourcing = keep;
  return payload;
}

export function closeResult(length, keep = true) {
  const head = `Вакансия закрыта, комментарий на ${length} ${plural(length, "знак", "знака", "знаков")} записан.`;
  return keep === false
    ? `${head} Поиск людей по должности остановлен: он включится с новой вакансией по должности.`
    : `${head} Подбор по должности продолжается: ${CONTINUES}`;
}
export const CLOSE_TOAST = "Вакансия закрыта, подбор по позиции продолжается";
export const CLOSE_STOP_TOAST = "Вакансия закрыта, поиск людей по должности остановлен";
export const REOPEN_TOAST = "Вакансия открыта заново, наблюдение уже велось";
const RESUMED = "Поиск людей по должности снова включён";
export const createdToast = (resumed) => (resumed ? `Вакансия заведена. ${RESUMED}` : "Вакансия заведена");
export const reopenToast = (resumed) => (resumed ? `Вакансия открыта заново. ${RESUMED}` : REOPEN_TOAST);

const ORIGINS = { recruiter: "завёл рекрутер", request_1c: "заявка из 1С", hh_publication: "публикация на hh" };
export const originText = (origin) => ORIGINS[origin] || String(origin ?? "");

/** Дата «2026-11-15» без времени как местная дата (а не полночь по UTC). */
function dateOnly(value) {
  const match = /^(\d{4})-(\d{2})-(\d{2})/.exec(String(value ?? ""));
  return match ? new Date(Number(match[1]), Number(match[2]) - 1, Number(match[3])) : null;
}

export function daysBetween(from, to) {
  const a = dateOnly(from);
  const b = dateOnly(to);
  return a && b ? Math.round((Date.UTC(b.getFullYear(), b.getMonth(), b.getDate()) - Date.UTC(a.getFullYear(), a.getMonth(), a.getDate())) / 86400000) : null;
}

export const vacancyTitle = (v) => `${v.title} · ${v.headcount} ${plural(v.headcount, "ставка", "ставки", "ставок")}`;

/** Вакансия «голодает»: открыта дольше нормы. */
export const isStarving = (v) => typeof v.norm_days === "number" && v.open_days > v.norm_days;

export function openText(v, now = new Date()) {
  const days = `${v.open_days} ${plural(v.open_days, "день", "дня", "дней")}`;
  const parts = [`Открыта ${days}${v.norm_days ? ` из ${v.norm_days}` : ""}`,
    `в работе ${v.in_work ?? 0} ${plural(v.in_work ?? 0, "человек", "человека", "человек")}`];
  const target = dateOnly(v.target_date);
  if (target) parts.push(`срок до ${absoluteDay(target, now)}`);
  parts.push(`источник: ${originText(v.origin)}`);
  return parts.join(" · ");
}

/** Поиск по должности остановлен именно при закрытии этой вакансии (ответ «нет»), и новой вакансии с тех пор нет. */
export const sourcingStopped = (v) => Boolean(v) && v.keep_sourcing === false && v.sourcing_paused === true;

export function closedText(v, now = new Date()) {
  const closed = dateOnly(v.closed_at);
  const days = daysBetween(v.opened_at, v.closed_at);
  const head = closed ? `Закрыта ${absoluteDay(closed, now)}${days === null ? "" : `, была открыта ${days} ${plural(days, "день", "дня", "дней")}`}` : "Закрыта";
  return sourcingStopped(v) ? `${head}. Поиск людей по должности остановлен: он включится с новой вакансией по должности.`
    : `${head}. Подбор по позиции продолжается: ${CONTINUES}`;
}

/** Утверждённые профили для «Новой вакансии»: по подразделению и названию. */
export function profileChoices(items) {
  return (items || []).filter((p) => p.state === "approved")
    .sort((a, b) => String(a.dept).localeCompare(String(b.dept), "ru") || String(a.title).localeCompare(String(b.title), "ru"))
    .map((p) => ({ id: p.id, title: p.title, label: p.dept ? `${p.title} — ${p.dept}` : p.title }));
}

export const MANAGER_HINT = "Выберите вручную";

/** Сотрудники для выбора в форме (GET /api/staff): подпись с подразделением; selected — «я», если я в списке. */
export function staffChoices(items, meId = null) {
  const options = (items || []).map((u) => ({ id: u.id, label: u.org_unit ? `${u.full_name} — ${u.org_unit}` : u.full_name }));
  return { options, selected: options.some((o) => o.id === meId) ? meId : null };
}

/** Поля формы → тело POST /api/vacancy; ошибка заполнения — текстом по-русски. */
export function buildVacancy({ profileId, title, headcount, targetDate, recruiterId, hiringManagerId }) {
  if (!/^\d+$/.test(String(profileId ?? ""))) return { ok: false, error: "Выберите профиль должности" };
  const name = String(title ?? "").trim();
  if (!name) return { ok: false, error: "Введите название вакансии" };
  if (!/^\d+$/.test(String(headcount ?? "")) || Number(headcount) < 1) return { ok: false, error: "Ставок должно быть не меньше одной" };
  if (!/^\d+$/.test(String(recruiterId ?? ""))) return { ok: false, error: "Выберите ответственного HR" };
  if (!/^\d+$/.test(String(hiringManagerId ?? ""))) return { ok: false, error: "Выберите руководителя-заказчика" };
  const payload = { role_profile_id: Number(profileId), title: name, headcount: Number(headcount) };
  if (targetDate) payload.target_date = targetDate;
  payload.recruiter_id = Number(recruiterId);
  payload.hiring_manager_id = Number(hiringManagerId);
  return { ok: true, payload };
}

// ------------------------------------------------------------------ пауза и набор этапов (funnel-report S3, S4, S14)

export const pauseLabel = (v) => (v.state === "on_hold" ? "Снять с паузы" : "Поставить на паузу");
export const PAUSE_TITLE = "Поставить на паузу?";
export const PAUSE_HINT = "Дни паузы не войдут в срок ведения. Отмечать итоги этапов на паузе можно, новых людей брать нельзя.";
export const PAUSE_TOAST = "Вакансия на паузе";
export const RESUME_TOAST = "Пауза снята";

/** Плашки состояния набора этапов: ждёт утверждения у руководителя ОП или отклонён (комментарий — на вкладке «Этапы»). */
export function stageChips(v) {
  const chips = [];
  if (v.stages_pending) chips.push({ text: "этапы ждут утверждения", tone: "o" });
  if (v.stages_declined) chips.push({ text: "набор отклонён", tone: "r" });
  return chips;
}
