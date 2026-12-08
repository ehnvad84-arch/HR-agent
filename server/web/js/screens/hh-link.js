// Связь вакансии с hh (hh-integration S1, S4; макеты U1, U2): строка «hh: …» у вакансии и окно «Вакансия на hh».
// К hh экран не ходит: список вакансий приходит с портала (GET /api/hh/vacancies), на hh ничего не отправляется.
// Всё из API выводится только текстом (h(), textContent).
import { h, mount, uid } from "../dom.js";
import { confirmSheet, errorLine, sheet, toast } from "../ui.js";
import { SEARCH_FROM, hhLinkInfo, hhRows, linkActionText, linkFailText, loadFailText, unlinkHint } from "./hh-model.js";

const isAbort = (error) => Boolean(error) && error.name === "AbortError";

/**
 * Строка hh у вакансии (div.t2): «hh: «название», город · откликов N · сбор ЧЧ:ММ» и «Сменить»; без связи — «hh: не связана»
 * и «Связать с hh». Сбор сломан — плашка .chip.o с причиной в подсказке. Кнопки — только у vacancy.edit и у открытой вакансии.
 * onOpen — открыть окно связи.
 */
export function hhLine({ vacancy, link, canEdit, closed = false, now = new Date(), onOpen }) {
  const info = hhLinkInfo(link, now);
  const action = linkActionText(link);
  return h("div.t2.hhline", { "data-hh": info.linked ? "linked" : "none" }, info.text,
    info.broken ? [" · ", h("span.chip.o.tip", { tabindex: 0, "data-tip": info.reason }, info.chip, h("span.sr-only", ` — ${info.reason}`))] : null,
    canEdit && !closed ? [" · ", h("button.link", { type: "button", "aria-label": `${action}: вакансия на hh для «${vacancy.title}»`,
      "data-tip": info.linked ? "Выбрать другую вакансию на hh или отвязать эту. Принятые отклики останутся в воронке."
        : "Выбрать вакансию на hh: её отклики сами придут на этап «Отобранные резюме».", onClick: onOpen }, action)] : null);
}

/**
 * Окно «Вакансия на hh» (sheet 520px): список активных вакансий компании на hh, поиск от 10 вакансий, «Связать», «Отвязать».
 * vacancy: {id, title}; link — действующая связь или null. Возвращает Promise<{changed, text}>.
 */
export function hhLinkSheet({ api, signal, vacancy, link }) {
  const win = sheet({ title: `Вакансия на hh: ${vacancy.title}`, width: "520px",
    hint: "Отклики с выбранной вакансии hh будут сами приходить на этап «Отобранные резюме». На hh ничего не отправляется." });
  const body = h("div");
  win.body.append(body);
  const state = { items: [], selected: null, current: null, query: "", changed: false, text: "" };
  const ui = { list: h("div"), group: uid("hhvac"), send: null };
  const vacancyUrl = `/api/vacancy/${encodeURIComponent(vacancy.id)}/hh-link`;
  const status = errorLine();
  const close = h("button.b", { type: "button", onClick: () => win.close("cancel") }, "Отмена");

  const unlink = async () => {
    status.clear();
    const agreed = await confirmSheet({ title: "Отвязать вакансию от hh?", hint: unlinkHint(link), confirmText: "Отвязать" });
    if (!agreed) return;
    try {
      await api.delete(vacancyUrl, { signal });
    } catch (error) {
      if (isAbort(error)) { win.close("cancel"); return; }
      status.show(linkFailText(error));
      return;
    }
    state.changed = true;
    state.text = "Вакансия отвязана от hh: принятые отклики остались в воронке";
    toast(state.text);
    win.close("unlinked");
  };
  const unlinkButton = link ? h("button.b.danger", { type: "button", onClick: unlink }, "Отвязать") : null;

  function failed(message, retry) {
    mount(body, h("p.formerror", { role: "alert" }, message),
      h("div.sheetfoot", unlinkButton, h("span", { style: "flex:1" }), close, retry ? h("button.b.fill", { type: "button", onClick: retry }, "Повторить") : null));
    (retry ? body.querySelector(".fill") : close).focus();
  }

  async function load() {
    mount(body, h("p.loading", { role: "status" }, "Загружаю вакансии hh…"));
    try {
      state.items = await api.get("/api/hh/vacancies", { signal });
    } catch (error) {
      if (isAbort(error)) { win.close("cancel"); return; }
      failed(loadFailText(error), error && error.code === "hh_unavailable" ? load : null);
      return;
    }
    if (!state.items.length) {
      mount(body, h("p.t2", { role: "status" }, "Активных вакансий компании на hh нет"),
        h("div.sheetfoot", unlinkButton, h("span", { style: "flex:1" }), close));
      close.focus();
      return;
    }
    const { group, list } = ui;
    const here = hhRows(state.items, { vacancyId: vacancy.id }).find((r) => r.current);
    state.current = here ? here.id : null;
    state.selected = state.current;   // действующая связь отмечена: «Связать» ждёт другой выбор
    // поле поиска живёт вне перерисовки списка: фокус и позиция курсора не теряются
    const search = state.items.length >= SEARCH_FROM ? h("div.field", h("label.sr-only", { for: `${group}-q` }, "Найти по названию"),
      h("input", { id: `${group}-q`, type: "search", placeholder: "Найти по названию…", autocomplete: "off",
        onInput: (event) => { state.query = event.target.value; draw(); } })) : null;
    mount(body, search, list, status.el);
    draw();
    if (!search) (list.querySelector("input:checked") || list.querySelector("input:not(:disabled)") || close).focus();
    else search.querySelector("input").focus();
  }

  /** Список и кнопки; выбранная строка хранится между перерисовками (поиск, отказ сервера). */
  function draw() {
    const { group, list } = ui;
    const rows = hhRows(state.items, { vacancyId: vacancy.id, query: state.query });
    if (!rows.some((r) => r.id === state.selected && !r.disabled)) state.selected = state.current;   // скрытое поиском или занятое — не выбрано
    const send = h("button.b.fill", { type: "submit" }, "Связать");
    const sync = () => { send.disabled = !state.selected || state.selected === state.current; };
    ui.send = send;
    sync();
    const choices = rows.map((r) => h("label.choice", { class: r.disabled ? "off" : null },
      h("input", { type: "radio", name: group, value: r.id, disabled: r.disabled, checked: r.id === state.selected,
        onChange: () => { state.selected = r.id; status.clear(); sync(); } }),
      h("span", h("b", r.title), h("span.t2", r.meta))));
    mount(list, h("form", { novalidate: true, onSubmit: (event) => { event.preventDefault(); if (!send.disabled) submit(); } },
      h("div.hhlist", h("fieldset.choices", h("legend.sr-only", "Вакансии компании на hh"),
        choices.length ? choices : h("p.t2", { role: "status" }, "По этому названию ничего нет"))),
      h("div.sheetfoot", unlinkButton, h("span", { style: "flex:1" }), close, send)));
  }

  async function submit() {
    const picked = state.items.find((v) => String(v.hh_id) === state.selected);
    if (!picked) return;
    status.clear();
    ui.send.disabled = true;
    try {
      await api.put(vacancyUrl, { hh_vacancy_id: picked.hh_id }, { signal });
    } catch (error) {
      if (isAbort(error)) { win.close("cancel"); return; }
      if (error && error.code === "hh_linked_elsewhere") {   // заняла другая вакансия портала: пометить строку и выбрать заново
        picked.linked_vacancy = { vacancy_id: error.data ? error.data.vacancy_id ?? null : null, title: error.data ? error.data.title ?? null : null };
      } else if (error && error.code === "not_active") {
        state.items = state.items.filter((v) => v !== picked);   // снята на hh, пока окно было открыто
      }
      state.selected = state.current;
      draw();
      status.show(linkFailText(error));
      return;
    }
    state.changed = true;
    state.text = `Вакансия связана с hh: «${picked.name}». Отклики появятся на этапе «Отобранные резюме»`;
    toast(state.text);
    win.close("linked");
  }

  win.show();
  load();
  return win.closed.then(() => ({ changed: state.changed, text: state.text }));
}
