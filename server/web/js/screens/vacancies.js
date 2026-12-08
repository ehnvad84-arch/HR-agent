// «Вакансии» (S21–S23, S38; П:342–370): открытые и закрытые, «Показать подходящих», воронка, закрытие с комментарием,
// «Открыть заново», «Новая вакансия». Данные — GET /api/vacancies. Всё из API выводится только текстом.
// Блоки «Заявка из 1С» и «Публикация на hh» из прототипа не показываются: заявки и публикация — отдельные фичи.
import { actBtn, actionCard, perform } from "../cards.js";
import { h, mount, uid } from "../dom.js";
import { isCabinet } from "../nav-model.js";
import { chip } from "../people.js";
import { emptyCard, errorLine, field, mountAsync, sheet, toast } from "../ui.js";
import { hhLine, hhLinkSheet } from "./hh-link.js";
import { renderList as renderManagerList } from "./manager-vacancies.js";
import {
  buildVacancy, closedText, createdToast, isStarving, openText, MANAGER_HINT, profileChoices, reopenToast, sourcingStopped, staffChoices,
  stageChips, vacancyTitle,
} from "./vacancies-model.js";
import { closeVacancy, togglePause } from "./vacancy-actions.js";

// ------------------------------------------------------------------ новая вакансия (S21)

/**
 * Окно «Новая вакансия»: профиль из базы должностей (только утверждённые), название, ставки, срок, ответственный HR (по умолчанию я)
 * и руководитель-заказчик (подставляется по должности; не нашёлся — пусто с подсказкой «Выберите вручную»). Возвращает Promise<{id, resumed} | null>: resumed — поиск людей по должности снова включён (S9).
 */
export function newVacancySheet({ api, signal, session }) {
  const win = sheet({ title: "Новая вакансия", width: "520px",
    hint: "Должность берётся из базы должностей: вакансия работает по её утверждённому профилю. Агент сразу покажет подходящих из накопленной базы." });
  const body = h("div", h("p.loading", "Загружаю профили…"));
  win.body.append(body);
  win.show();

  Promise.all([api.get("/api/profiles", { signal }), api.get("/api/staff", { query: { kind: "hr" }, signal }),
    api.get("/api/staff", { query: { kind: "managers" }, signal })]).then(([reply, hrReply, managersReply]) => {
    const choices = profileChoices(reply.items);
    if (!choices.length) {
      mount(body, h("p.t2", "Утверждённых профилей нет: сначала утвердите профиль в «Базе должностей»."),
        h("div.sheetfoot.end", h("button.b", { type: "button", onClick: () => win.close("cancel") }, "Закрыть")));
      return;
    }
    const profileId = uid("profile");
    const profile = h("select", { id: profileId, required: true },
      h("option", { value: "" }, "Выберите профиль…"), choices.map((c) => h("option", { value: c.id }, c.label)));
    const title = field({ label: "Название вакансии", name: "title", required: true });
    const headcount = field({ label: "Ставок", kind: "number", name: "headcount", value: "1", required: true });
    headcount.input.min = "1";
    const date = field({ label: "Срок закрытия (необязательно)", kind: "date", name: "target_date" });
    const hr = staffChoices(hrReply.items, session.user ? session.user.id : null);
    const managers = staffChoices(managersReply.items);
    const recruiterId = uid("recruiter");
    const recruiter = h("select", { id: recruiterId, required: true },
      h("option", { value: "" }, "Выберите ответственного…"), hr.options.map((o) => h("option", { value: o.id, selected: o.id === hr.selected }, o.label)));
    const managerId = uid("manager");
    const manager = h("select", { id: managerId, required: true, "aria-describedby": `${managerId}-hint` },
      h("option", { value: "" }, "Выберите руководителя…"), managers.options.map((o) => h("option", { value: o.id }, o.label)));
    const managerHint = h("p.hint", { id: `${managerId}-hint`, style: "margin:6px 0 0", role: "status" },
      "Заполнится по должности: руководитель её подразделения.");
    let managerTouched = false;   // руководителя выбрали руками: смена должности его не перетирает
    manager.addEventListener("change", () => { managerTouched = true; managerHint.textContent = ""; });
    const suggestManager = async () => {
      if (managerTouched || !profile.value) return;
      managerHint.textContent = "";
      let found = null;
      try {
        found = await api.get("/api/vacancy/defaults", { query: { role_profile_id: profile.value }, signal });
      } catch (error) {
        if (error && error.name === "AbortError") return;
      }
      if (managerTouched) return;
      const known = found && managers.options.some((o) => o.id === found.hiring_manager_id);
      manager.value = known ? String(found.hiring_manager_id) : "";
      managerHint.textContent = known ? `По подразделению должности: ${found.hiring_manager}` : MANAGER_HINT;
    };
    const status = errorLine();
    const save = h("button.b.fill", { type: "submit" }, "Создать вакансию");
    let autoTitle = "";   // название, подставленное из профиля: пока человек его не правил, оно следует за выбором
    profile.addEventListener("change", () => {
      const chosen = choices.find((c) => String(c.id) === profile.value);
      if (!title.input.value.trim() || title.input.value === autoTitle) {
        autoTitle = chosen ? chosen.title : "";
        title.input.value = autoTitle;
      }
      suggestManager();
    });
    const form = h("form", { novalidate: true }, h("div.form",
      h("div.field", h("label", { for: profileId }, "Профиль должности"), profile), title.root,
      h("div.two", headcount.root, date.root),
      h("div.field", h("label", { for: recruiterId }, "Ответственный HR"), recruiter),
      h("div.field", h("label", { for: managerId }, "Руководитель-заказчик"), manager, managerHint)), status.el,
    h("div.sheetfoot.end", h("button.b", { type: "button", onClick: () => win.close("cancel") }, "Отмена"), save));
    form.addEventListener("submit", async (event) => {
      event.preventDefault();
      status.clear();
      const built = buildVacancy({ profileId: profile.value, title: title.input.value, headcount: headcount.input.value, targetDate: date.input.value,
        recruiterId: recruiter.value, hiringManagerId: manager.value });
      if (!built.ok) {
        status.show(built.error);
        return;
      }
      save.disabled = true;
      try {
        const created = await api.post("/api/vacancy", built.payload, { signal });
        win.created = { id: created.id, resumed: Boolean(created.sourcing_resumed) };
        win.close("created");
      } catch (error) {
        if (error && error.name === "AbortError") { win.close("cancel"); return; }
        status.show(error);   // 422 «Проверьте: профиль не утверждён» и т. п. — в окне, введённое остаётся
        save.disabled = false;
      }
    });
    mount(body, form);
    profile.focus();
  }).catch((error) => {
    if (error && error.name === "AbortError") return;
    const status = errorLine();
    status.show(error);
    mount(body, status.el, h("div.sheetfoot.end", h("button.b", { type: "button", onClick: () => win.close("cancel") }, "Закрыть")));
  });
  return win.closed.then((outcome) => (outcome === "created" ? win.created : null));
}

// ------------------------------------------------------------------ карточки

function openCard(v, env) {
  const go = (name, params, query) => () => env.go(name, params, query);
  const onHold = v.state === "on_hold";
  const close = async () => {
    const result = await closeVacancy({ api: env.api, signal: env.signal, vacancy: v, open: env.open });
    if (!result.saved) return;
    env.notes.set(v.id, result.text);
    await env.refresh();
  };
  // пауза (S14): ставит с подтверждением, снимает сразу; отмена окна карточку не меняет
  const pause = () => perform(card, () => togglePause({ api: env.api, signal: env.signal, vacancy: v }), async (changed) => {
    if (!changed) { card.busy(false); return; }
    env.notes.set(v.id, onHold ? "Пауза снята: дни паузы в срок ведения не входят" : "Вакансия на паузе: дни паузы в срок ведения не входят");
    await env.refresh();
  });
  const link = async () => {
    const result = await hhLinkSheet({ api: env.api, signal: env.signal, vacancy: v, link: v.hh_link });
    if (!result.changed) return;
    env.notes.set(v.id, result.text);
    await env.refresh();
  };
  const chips = [isStarving(v) ? chip("дольше нормы", "o") : null, onHold ? chip("на паузе") : null,
    ...stageChips(v).map((c) => chip(c.text, c.tone))].filter(Boolean);
  const people = [v.recruiter ? `Ответственный HR: ${v.recruiter}` : null, v.hiring_manager ? `Заказчик: ${v.hiring_manager}` : null].filter(Boolean).join(" · ");
  const card = actionCard(({ btns, status }) => [h("div.t1", vacancyTitle(v)), h("div.t2", openText(v)), people ? h("div.t2", people) : null,
    hhLine({ vacancy: v, link: v.hh_link, canEdit: env.canEdit, onOpen: link }),
    chips.length ? h("div.chips", chips) : null, btns, status], [
    h("button.b.fill", { type: "button", onClick: go("base", {}, { vacancy: v.id }) }, "Показать подходящих"),
    h("button.b.tint", { type: "button", onClick: go("funnel", { id: v.id }) }, "Воронка"),
    h("button.b", { type: "button", onClick: go("funnel", { id: v.id }, { view: "stages" }) }, "Этапы"),
    env.canEdit && onHold ? actBtn("", "Снять с паузы", pause) : null,
    env.canEdit && !onHold ? actBtn("", "Поставить на паузу", pause) : null,
    env.canEdit ? actBtn("danger", "Закрыть вакансию", close) : null,
  ]);
  return card.el;
}

function closedCard(v, env) {
  const reopen = () => perform(card, () => env.api.post(`/api/vacancy/${encodeURIComponent(v.id)}/reopen`, {}, { signal: env.signal }),
    async (reply) => {
      const resumed = Boolean(reply && reply.sourcing_resumed);
      env.notes.set(v.id, `Вакансия открыта заново: воронка и накопленные кандидаты сохранены, запись в журнале доступа${resumed ? ". Поиск людей по должности снова включён" : ""}`);
      toast(reopenToast(resumed));
      await env.refresh();
    });
  const card = actionCard(({ btns, status }) => [h("div.t1", vacancyTitle(v)), h("div.chips", { style: "margin:6px 0 0" }, chip("закрыта"), sourcingStopped(v) ? chip("поиск остановлен", "o") : null),
    h("div.t2", closedText(v)),
    v.close_comment ? h("details", { style: "margin-top:6px" }, h("summary.link", "Комментарий при закрытии"),
      h("div.t2.lines", v.close_comment)) : null, btns, status], [
    h("button.b.tint", { type: "button", onClick: () => env.go("base", {}, { vacancy: v.id }) }, "Кто накопился по позиции"),
    env.canEdit ? actBtn("", "Открыть заново", reopen) : null,
  ]);
  return card.el;
}

/** Итог прошлого действия показывается на карточке, которая перерисовалась (закрыта или открыта заново). */
function withNote(node, id, env) {
  const text = env.notes.get(id);
  if (!text) return node;
  const result = node.querySelector(".result");
  result.textContent = `✓ ${text}`;
  env.focusAfter = result;
  return node;
}

// ------------------------------------------------------------------ экран

export function view(data, env) {
  const open = data.open || [];
  env.open = open;   // закрытие: есть ли другая открытая вакансия по должности (S9)
  const closed = [...(data.closed || [])].sort((a, b) => String(b.closed_at).localeCompare(String(a.closed_at)) || b.id - a.id);
  const newButton = env.canEdit ? h("button.b.fill", { type: "button", onClick: () => env.create() }, "Новая вакансия") : null;
  return [
    h("div.sectionbar", h("h2.sechead", "Открытые вакансии"), newButton),
    h("div.stack", open.length ? open.map((v) => withNote(openCard(v, env), v.id, env))
      : emptyCard("Открытых вакансий нет", newButton && h("button.b.fill", { type: "button", onClick: () => env.create() }, "Новая вакансия"))),
    h("h2.sechead", "Закрытые вакансии"),
    closed.length ? h("div.stack", closed.map((v) => withNote(closedCard(v, env), v.id, env))) : h("p.hint", { style: "margin:0 6px" }, "Закрытых вакансий пока нет."),
    h("h2.sechead", "Откуда люди попадают в воронку"),
    h("div.stack",
      h("div.card", h("div.t1", "Рекрутер заводит сам"),
        h("div.t2", "Должность из базы должностей, число ставок, срок. Агент сразу показывает подходящих из накопленной базы.")),
      h("div.card", h("div.t1", "Отклики и приглашения с hh"),
        h("div.t2", "Свяжите вакансию с hh (строка «hh: …» на карточке): новые отклики сами приходят на этап «Отобранные резюме» с пометкой «отклик hh».")),
      env.canTake ? h("div.card", h("div.t1", "Закладка для hh"),
        h("div.t2", "Нашли человека на hh сами? Закладка «В портал» на панели браузера добавляет его в воронку вакансии одним нажатием."),
        h("div.btns", h("button.b", { type: "button", onClick: () => env.go("hh-bookmark") }, "Закладка для hh"))) : null),
  ];
}

export function render(box, ctx) {
  if (isCabinet(ctx.session.user)) return renderManagerList(box, ctx);   // «Мои вакансии»: без «Новой вакансии» и «Закрыть»
  const { api, signal, session } = ctx;
  const env = { api, signal, go: ctx.go, canEdit: session.can("vacancy.edit"), canTake: session.can("person.take"), notes: new Map(), focusAfter: null };
  const draw = (data) => {
    ctx.setBadge("vacancies", data.open.length || "");
    env.focusAfter = null;
    const nodes = view(data, env);
    queueMicrotask(() => {
      if (env.focusAfter) env.focusAfter.focus({ preventScroll: false });
      env.notes.clear();
    });
    return nodes;
  };
  env.refresh = async () => {
    try {
      const data = await api.get("/api/vacancies", { signal });
      if (signal.aborted) return false;
      mount(box, draw(data));
      return true;
    } catch (error) {
      if (error && error.name === "AbortError") return false;
      toast(error && error.message ? error.message : "Не удалось обновить список");
      return false;
    }
  };
  env.create = async () => {
    const created = await newVacancySheet({ api, signal, session: ctx.session });
    if (!created) return;
    env.notes.set(created.id, `Вакансия заведена: «Показать подходящих» откроет людей из накопленной базы${created.resumed ? ". Поиск людей по должности снова включён" : ""}`);
    toast(createdToast(created.resumed));
    await env.refresh();
  };
  return mountAsync(box, () => api.get("/api/vacancies", { signal }), draw, { signal });
}
