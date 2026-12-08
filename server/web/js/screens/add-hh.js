// «Добавить с hh в воронку» (hh-integration S6–S7, макет U5): сюда ведёт закладка со страницы резюме hh — #/add-hh?resume=<id>.
// Экран к hh не обращается: превью (GET /api/hh/resume/{id}) берёт известное резюме из базы портала, ничего не списывает и не
// меняет. Единственное действие — «Добавить» (POST …/add, CSRF): один просмотр из общего предела, человек на «Отобранные резюме».
// Всё из API выводится только текстом (h(), textContent).
import { ApiError } from "../api.js";
import { h, mount, uid } from "../dom.js";
import { face, summaryBlock } from "../people.js";
import { emptyCard, errorCard, mountAsync } from "../ui.js";
import {
  NO_ID_TEXT, addFailure, addedText, busyText, lastVacancy, rememberVacancy, resumeView, validResumeId,
} from "./hh-add-model.js";
import { newVacancySheet } from "./vacancies.js";

const isAbort = (error) => Boolean(error) && error.name === "AbortError";

function storage() {
  try {
    return globalThis.localStorage || null;
  } catch {
    return null;
  }
}

const head = () => h("h2.sechead", "Добавить с hh в воронку");

/** Итог вместо формы: .note с role="status", на него переходит фокус. */
function resultNote(text, { tone = "", actions = [] } = {}) {
  const note = h("div.note.flush", { class: tone || null, role: "status", tabindex: "-1" },
    h("div", text), actions.length ? h("div.btns.tight", actions) : null);
  queueMicrotask(() => note.focus());
  return note;
}

function previewCard(view) {
  if (!view.known) return h("div.card.hhpreview", h("p.t2.hhdownload", { style: "margin:0" }, view.download));
  return h("div.card.hhpreview",
    h("div.row.sigrow.hhknown", face({ person_id: view.person.person_id, name: view.person.name, label: view.person.label, photo: view.person.photo }, { size: "md" }),
      h("div.grow", h("div.t1", view.headline), view.sub ? h("div.t2", view.sub) : null, h("div.t2", view.source)),
      summaryBlock(view.person.summary)));
}

export function render(box, ctx) {
  const { api, signal, session } = ctx;
  const rid = ctx.query.resume;
  const body = h("div.stack");
  if (!validResumeId(rid)) {
    mount(box, head(), emptyCard(NO_ID_TEXT, h("button.b", { type: "button", onClick: () => ctx.go("hh-bookmark") }, "Как поставить закладку")));
    return undefined;
  }
  mount(box, head(), body);
  const path = `/api/hh/resume/${encodeURIComponent(rid)}`;
  const canCreate = session.can("vacancy.edit");

  const load = () => mountAsync(body, async () => {
    try {
      return await api.get(path, { signal });
    } catch (error) {
      if (error && error.code === "bad_resume_id") return { badId: true };   // сервер не принял id — как «нет id»
      throw error;
    }
  }, (data) => (data.badId ? emptyCard(NO_ID_TEXT, h("button.b", { type: "button", onClick: () => ctx.go("hh-bookmark") }, "Как поставить закладку"))
    : form(data)), { signal });

  function form(data) {
    const view = resumeView(data, { now: new Date(), lastVacancyId: lastVacancy(storage()) });
    if (!view.rows.length) {
      return [previewCard(view), emptyCard(view.noOpen, canCreate ? h("button.b.fill", { type: "button", onClick: async () => {
        const created = await newVacancySheet({ api, signal, session });
        if (!created) return;
        rememberVacancy(storage(), created.id);
        load();
      } }, "Новая вакансия") : null)];
    }
    const state = { selected: view.selected };
    const group = uid("addhh");
    const send = h("button.b.fill", { type: "submit", disabled: state.selected === null }, "Добавить");
    const choices = view.rows.map((row) => h("label.choice", { class: row.disabled ? "off" : null },
      h("input", { type: "radio", name: group, value: row.id, disabled: row.disabled, checked: row.id === state.selected,
        onChange: () => { state.selected = row.id; send.disabled = false; } }),
      h("span", h("b", row.title), h("span.t2", row.meta))));
    const radios = () => [...fieldset.querySelectorAll("input")];
    const fieldset = h("fieldset.choices", h("legend", "Вакансия"), choices);
    const box2 = h("div");

    const pick = () => view.rows.find((r) => r.id === state.selected);

    async function submit() {
      const row = pick();
      if (!row) return;
      send.disabled = true;
      radios().forEach((r) => { r.disabled = true; });
      send.setAttribute("aria-busy", "true");
      try {
        const done = await api.post(`${path}/add`, { vacancy_id: Number(row.id) }, { signal });
        rememberVacancy(storage(), row.id);
        mount(box2, resultNote(`✓ ${addedText(row.title)}`, { actions: [
          h("button.b.fill", { type: "button", onClick: () => ctx.go("funnel", { id: row.id }) }, "Открыть воронку"),
          h("button.b", { type: "button", onClick: () => ctx.go("person", { id: done.person_id }) }, "Открыть досье")] }));
        send.remove();
        fieldset.hidden = true;
      } catch (error) {
        if (isAbort(error)) return;
        await failed(error, row);
      }
    }

    async function failed(error, row) {
      const fail = addFailure(error);
      const back = () => load();
      if (fail.kind === "busy") {
        let stage = view.stageOf(row.id);
        if (!stage) {   // человек оказался в воронке по другому резюме: этап известен только свежему превью
          try {
            const fresh = resumeView(await api.get(path, { signal }), { now: new Date() });
            stage = fresh.stageOf(row.id);
          } catch (again) {
            if (isAbort(again)) return;
          }
        }
        mount(box2, resultNote(busyText(row.title, stage), { actions: [
          h("button.b.fill", { type: "button", onClick: () => ctx.go("funnel", { id: row.id }) }, "Открыть в воронке")] }));
        send.remove();
        fieldset.hidden = true;
        return;
      }
      if (fail.kind === "gone" || fail.kind === "hh") {
        const card = errorCard(new ApiError({ status: error.status || 0, code: fail.kind, message: fail.text }),
          { title: "Не удалось добавить", onRetry: fail.retry ? () => { mount(box2); submit(); } : null });
        card.setAttribute("tabindex", "-1");
        mount(box2, card);
        card.focus();
        keepForm(fail);
        return;
      }
      mount(box2, resultNote(fail.text, { tone: fail.tone, actions: fail.kind === "plain"
        ? [h("button.b", { type: "button", onClick: back }, "Обновить список")] : [] }));
      keepForm(fail);
    }

    /** Отказ без смысла повторять (лимит, скрыто) — форма закрыта; иначе человек может выбрать другую вакансию и нажать ещё раз. */
    function keepForm(fail) {
      const final = fail.kind === "limit" || fail.kind === "gone" || (fail.kind === "hh" && !fail.retry);
      if (final) { send.remove(); fieldset.hidden = true; return; }
      radios().forEach((r, i) => { r.disabled = view.rows[i].disabled; });
      send.disabled = state.selected === null;
      send.removeAttribute("aria-busy");
    }

    return [previewCard(view),
      h("div.card", h("form", { novalidate: true, onSubmit: (event) => { event.preventDefault(); if (!send.disabled) submit(); } },
        fieldset, box2, h("div.btns", send)))];
  }

  return load();
}
