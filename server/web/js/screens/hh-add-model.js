// Закладка «В портал» и экран «Добавить с hh в воронку» без DOM (hh-integration S5–S7): код и адрес закладки, проверка id резюме,
// строки вакансий, тексты итогов. Данные — GET /api/hh/resume/{rid}; всё из API выводится только текстом.
import { plural } from "../format.js";
import { personName } from "../people.js";
import { daysBetween } from "./vacancies-model.js";

export const BOOKMARK_LABEL = "В портал";
export const DRAG_HINT = "Перетащите кнопку «В портал» на панель закладок: щелчок здесь ничего не делает.";
export const NO_ID_TEXT = "Откройте резюме на hh и нажмите закладку ещё раз";
export const COPY_STEPS = [
  "Нажмите Ctrl+D на любой странице: браузер предложит добавить закладку.",
  "Нажмите «Изменить» (или «Ещё»), в поле «Адрес» вставьте скопированный адрес, имя — «В портал».",
  "Сохраните. На hh откройте резюме и нажмите «В портал» на панели закладок.",
];
export const STEPS = [
  "Покажите панель закладок: Ctrl+Shift+B (на Mac — Cmd+Shift+B).",
  "Перетащите кнопку «В портал» на панель — как на картинке ниже.",
  "На hh откройте резюме и нажмите «В портал» на панели.",
];
export const PICTURE = [
  "┌ браузер ───────────────────────────────────────────────┐",
  "│ ← → ⟳  hh.ru/resume/…                                   │",
  "│ ★ Почта   ★ 1С   [★ В портал]  <- сюда                  │",
  "└─────────────────────────────────────────────────────────┘",
].join("\n");

// ------------------------------------------------------------------ закладка

export const RESUME_ID = /^[0-9a-f]{20,64}$/;

/** id резюме hh, как его принимает сервер (hh_add.RID): 20–64 знака 0-9a-f. */
export const validResumeId = (id) => typeof id === "string" && RESUME_ID.test(id);

// схема, имя хоста или IPv4 или [IPv6], порт; ни пути, ни запроса, ни кавычек: адрес попадает в код закладки
const ORIGIN = /^https?:\/\/(?:[A-Za-z0-9](?:[A-Za-z0-9.-]*[A-Za-z0-9])?|\[[0-9A-Fa-f:]+\])(?::\d{1,5})?$/;

/**
 * Код закладки. Шаблон фиксирован, меняется только адрес портала (JSON.stringify). Закладка берёт из адреса страницы
 * `/resume/<id>` один id и открывает портал в новой вкладке; страницу hh не читает и ничего не отправляет.
 * Адрес странный — null.
 */
export function bookmarkletCode(origin) {
  if (typeof origin !== "string" || !ORIGIN.test(origin)) return null;
  return `(function(){var p=${JSON.stringify(origin)}+"/#/add-hh";`
    + "var m=/^\\/resume\\/([0-9a-f]{20,64})(?:\\/|$)/.exec(location.pathname);"
    + 'window.open(m?p+"?resume="+m[1]:p,"_blank","noopener");})();';
}

/** Адрес закладки: javascript: и код целиком в процентной записи (без «#» и пробелов). dom.js такие адреса не принимает: href ставит экран сам. */
export function bookmarkHref(origin) {
  const code = bookmarkletCode(origin);
  return code === null ? null : `javascript:${encodeURIComponent(code)}`;
}

// ------------------------------------------------------------------ последняя вакансия

const KEY = "hrAddHhVacancy";

export function lastVacancy(storage) {
  try {
    const value = storage ? storage.getItem(KEY) : null;
    return value === null || value === undefined || value === "" ? null : String(value);
  } catch {
    return null;
  }
}

export function rememberVacancy(storage, id) {
  try {
    if (storage) storage.setItem(KEY, String(id));
  } catch { /* приватный режим: выбор не запоминается */ }
}

// ------------------------------------------------------------------ превью и вакансии

export const downloadText = (left) =>
  `Скачается при «Добавить»: 1 просмотр из лимита${typeof left === "number" ? ` (осталось ${left})` : ""}`;

export const noOpenText = () => "Открытых вакансий нет: добавлять человека некуда. Заведите вакансию и нажмите закладку ещё раз.";

const dayKey = (date) => `${date.getFullYear()}-${String(date.getMonth() + 1).padStart(2, "0")}-${String(date.getDate()).padStart(2, "0")}`;

const openedText = (opened, now) => {
  const days = daysBetween(opened, dayKey(now));
  return days === null || days < 0 ? "открыта" : `открыта ${days} ${plural(days, "день", "дня", "дней")}`;
};

const stageNote = (item) => `уже в воронке · этап «${item.stage ?? ""}»`;

/**
 * Что показать на экране: превью человека (известное резюме) или строку «Скачается…», строки открытых вакансий и выбранную.
 * Где человек уже есть — строка недоступна («уже в воронке · этап «…»»). selected — id строки (строкой) или null.
 */
export function resumeView(data, { now = new Date(), lastVacancyId = null } = {}) {
  const person = data && data.known && data.person ? data.person : null;
  const here = new Map(((data && data.in_funnel) || []).map((item) => [String(item.vacancy_id), item]));
  const rows = ((data && data.open_vacancies) || []).map((v) => {
    const busy = here.get(String(v.id));
    return { id: String(v.id), title: v.title, meta: busy ? stageNote(busy) : openedText(v.opened_at, now), disabled: Boolean(busy), busy: busy || null };
  });
  const free = rows.filter((r) => !r.disabled);
  const last = lastVacancyId === null || lastVacancyId === undefined ? null : free.find((r) => r.id === String(lastVacancyId));
  const selected = last ? last.id : free.length === 1 ? free[0].id : null;
  const sub = person ? [person.title, person.city].filter(Boolean).join(" · ") : "";
  return {
    known: Boolean(person), person,
    headline: person ? personName(person) : "",
    sub, source: person ? "из базы портала" : "",
    download: person ? "" : downloadText(data ? data.views_left : null),
    rows, selected, canAdd: free.length > 0, noOpen: rows.length ? "" : noOpenText(),
    stageOf: (vacancyId) => { const item = here.get(String(vacancyId)); return item ? item.stage ?? null : null; },
  };
}

// ------------------------------------------------------------------ итоги «Добавить»

export const addedText = (title) => `Добавлен в «${title}» на этап «Отобранные резюме».`;

export const busyText = (title, stage) => `Уже в воронке «${title}»${stage ? `, этап «${stage}»` : ""}.`;

const ADMIN = "Сообщите администратору портала.";

/**
 * Отказ «Добавить» → {kind, tone, text, retry}. kind: limit | gone | hh | busy | plain.
 * «Повторить» — только когда повтор может помочь (hh не отвечал); лимит и скрытое резюме повтором не лечатся.
 */
export function addFailure(error) {
  const code = error && error.code;
  const message = error && typeof error.message === "string" ? error.message : "";
  if (code === "view_limit") {
    return { kind: "limit", tone: "bad", text: message || "Предел просмотров hh на сегодня исчерпан. Добавить можно завтра", retry: false };
  }
  if (code === "resume_gone") return { kind: "gone", tone: "bad", text: "Резюме скрыто или удалено на hh — добавить нельзя.", retry: false };
  if (code === "hh_unavailable") return { kind: "hh", tone: "bad", text: "Портал сейчас не может связаться с hh.", retry: true };
  if (code === "hh_auth") return { kind: "hh", tone: "bad", text: `Портал не подключён к hh: вход не пройден. ${ADMIN}`, retry: false };
  if (code === "hh_no_access") return { kind: "hh", tone: "bad", text: `У портала нет доступа к резюме hh. ${ADMIN}`, retry: false };
  if (code === "already_in_funnel") return { kind: "busy", tone: "", text: message, retry: false };
  return { kind: "plain", tone: "bad", text: message || "Не удалось добавить", retry: false };
}
