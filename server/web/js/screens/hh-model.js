// Связь вакансии с hh и пометки отклика без DOM (hh-integration S1, S2, S4): строка «hh: …» у вакансии, строки окна
// «Вакансия на hh», тексты отказов, пометки «отклик hh» / «добавлен с hh». Данные — hh_link из GET /api/vacancies,
// GET /api/hh/vacancies и origin пары из GET /api/vacancy/{id}/funnel. Всё из API выводится только текстом.
import { dayLabel, timeLabel } from "../format.js";

export const NO_LINK_TEXT = "hh: не связана";
/** Столько вакансий hh и больше — над списком поле «Найти по названию». */
export const SEARCH_FROM = 10;
export const BROKEN_CHIP = "отклики не собираются — причина в «Схеме»";

const ORIGINS = { hh_response: { text: "отклик hh", tone: "b" }, hh_bookmark: { text: "добавлен с hh", tone: "v" } };

/** Пометка пары «откуда в воронке»: отклик с hh или добавлен закладкой; обычная пара — без пометки. */
export const originChip = (origin) => ORIGINS[origin] || null;

export const linkActionText = (link) => (link ? "Сменить" : "Связать с hh");

const toDate = (value) => {
  const date = value ? new Date(value) : null;
  return date && !Number.isNaN(date.getTime()) ? date : null;
};

function pollText(polledAt, now) {
  const date = toDate(polledAt);
  if (!date) return "ещё не опрашивалась";
  const day = dayLabel(date, now);
  return `сбор ${day === "сегодня" ? timeLabel(date) : `${day}, ${timeLabel(date)}`}`;
}

/** Строка hh у вакансии: {linked, text, broken, chip, reason}. Сбор сломан — вместо времени сбора плашка с причиной. */
export function hhLinkInfo(link, now = new Date()) {
  if (!link) return { linked: false, text: NO_LINK_TEXT, broken: false, chip: "", reason: "" };
  const name = `hh: «${link.name ?? ""}»${link.area ? `, ${link.area}` : ""} · откликов ${link.responses ?? 0}`;
  const broken = Boolean(link.error);
  return { linked: true, text: broken ? name : `${name} · ${pollText(link.polled_at, now)}`, broken,
    chip: broken ? BROKEN_CHIP : "", reason: broken ? `Причина: ${link.error}` : "" };
}

// ------------------------------------------------------------------ окно «Вакансия на hh»

const norm = (text) => String(text ?? "").toLowerCase().replaceAll("ё", "е");
const publishedText = (value) => {
  const match = /^(\d{4})-(\d{2})-(\d{2})/.exec(String(value ?? ""));
  return match ? `опубликована ${match[3]}.${match[2]}` : "";
};

/**
 * Строки списка вакансий hh: {id, title, meta, note, disabled, current}. Связанная с другой открытой вакансией
 * портала недоступна («связана с «…»»), с закрытой — доступна (связь перейдёт), с этой — помечена; query — поиск по названию.
 */
export function hhRows(items, { vacancyId, query = "" } = {}) {
  const needle = norm(query).trim();
  return (items || []).filter((item) => !needle || norm(item.name).includes(needle)).map((item) => {
    const owner = item.linked_vacancy;
    const current = Boolean(owner) && owner.vacancy_id !== null && String(owner.vacancy_id) === String(vacancyId);
    const closed = Boolean(owner) && !current && owner.closed === true;   // ревью M2: закрытая связь не держит
    const elsewhere = Boolean(owner) && !current && !closed;
    const note = current ? "связана с этой вакансией"
      : closed ? (owner.title ? `была у закрытой «${owner.title}» — связь перейдёт сюда` : "была у закрытой вакансии портала — связь перейдёт сюда")
        : elsewhere ? (owner.title ? `связана с «${owner.title}»` : "связана с другой вакансией портала") : "";
    const parts = [item.area, publishedText(item.published_at),
      typeof item.responses === "number" ? `откликов ${item.responses}` : "", note].filter(Boolean);
    return { id: String(item.hh_id), title: item.name, meta: parts.join(" · "), note, disabled: elsewhere, current };
  });
}

const LOAD_FAIL = {
  hh_auth: "Портал не подключён к hh: вход не пройден. Сообщите администратору портала.",
  hh_no_access: "У портала нет доступа к вакансиям и откликам hh. Сообщите администратору портала.",
  hh_unavailable: "hh сейчас не отвечает. Попробуйте позже.",
};

/** Отказ при загрузке списка вакансий hh: причина по коду, «сообщите администратору портала» там, где человек не поможет. */
export const loadFailText = (error) => LOAD_FAIL[error && error.code] || (error && error.message) || "Не удалось загрузить вакансии hh";

/** Отказ при связывании: 409/422 — текст сервера («уже связана с «…»»), отказ hh — как при загрузке. */
export const linkFailText = (error) => LOAD_FAIL[error && error.code] || (error && error.message) || "Не удалось связать вакансию";

export const unlinkHint = (link) => `Новые отклики с «${link.name}» приходить не будут. Принятые отклики останутся в воронке.`;
