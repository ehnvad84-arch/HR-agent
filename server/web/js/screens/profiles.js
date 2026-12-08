// «База должностей» (S25–S28, S39; П:372–393, 1456–1585): список профилей с поиском и состояниями версий, редактор профиля,
// предпросмотр, утверждение, замена должностной инструкции, «Кто утверждает». Адрес редактора — #/profiles/<id>.
// Всё из API выводится только текстом (h(), textContent).
import { chipsInput } from "../chips.js";
import { h, mount, uid } from "../dom.js";
import { absoluteDay, plural } from "../format.js";
import { chip, personHref } from "../people.js";
import { hashFor } from "../router.js";
import { confirmSheet, emptyCard, errorCard, errorLine, field, loadingLine, mountAsync, sheet, toast } from "../ui.js";
import { synonymsCard } from "./synonyms-ui.js";
import { loadResumesButton } from "../hh-load.js";
import { isCabinet } from "../nav-model.js";
import { openImportSheet } from "../import-sheet.js";
import { fitAvailability, fitQuery, pausedText } from "./base-model.js";
import { myPositionsNote, positionStatus, saveLabel } from "./manager-model.js";
import { weightControl } from "../weight-input.js";
import {
  allUnitIds, breakdownLines, buildTree, canLoadPosition, filterTree, orgFileError, orgHeading, orgResultText, positionLink, positionState, rateText, rootOptions,
  syncText, treeCounts,
} from "./org-model.js";
import {
  FEATURES, GEO_OPTIONS, changesFor, docError, extraFeatures, formFromProfile, groupByDept, previewText, roleTitle, rowSub, stateInfo,
  validateForm, weightShare, weightSum, weightSumText,
} from "./profiles-model.js";

const DEBOUNCE_MS = 350;

/** «Поиск остановлен»: последняя вакансия должности закрыта с ответом «нет» (hh-integration S9); причина и дата — в подсказке. */
const stoppedChip = (paused) => (paused ? chip("поиск остановлен", "o", pausedText(paused)) : null);
let notice = null;   // {id, text}: итог прошлого действия, который показывает экран версии после перехода

/**
 * «Подходящие кандидаты» (S49): «База», отфильтрованная по баллу этой должности, лучшие сверху. Видна у каждой должности: рабочая у
 * действующего портрета, у остальных неактивна (aria-disabled, не disabled — чтобы работала подсказка, почему). Нужно только право
 * base.read, как у самого экрана. На узкой ширине подпись короче. state — состояние портрета или null, если портрета у должности нет.
 */
function fitButton(ctx, code, title, state, variant = "tint rowbtn") {
  const { active, tip } = fitAvailability(state);
  return h("button.b", { type: "button", class: [variant, active ? null : "inactive"], "data-tip": tip, "aria-disabled": active ? null : "true",
    "aria-label": `Подходящие кандидаты: ${title}`,
    onClick: (event) => {
      event.preventDefault();
      if (active && code) ctx.go("base", {}, fitQuery(code));
    } }, h("span.fitfull", "Подходящие кандидаты"), h("span.fitshort", "Подходящие"));
}

// ------------------------------------------------------------------ окна

/** «Обновить из 1С» (S47): окно выгрузки оргструктуры — общее с «Доступом» (import-sheet.js). После успеха onDone(reply) перерисовывает список. */
function orgSheet({ api, signal, sync, onDone }) {
  openImportSheet({ api, signal, title: "Обновить из 1С", syncText: syncText(sync), refreshPath: "/api/org/refresh", uploadPath: "/api/org/upload",
    hint: "Оргструктура берётся из отчёта 1С «Организационная структура». Сотрудники из файла не читаются и не хранятся: сохраняется только число ставок.",
    resultText: orgResultText, fileError: orgFileError, onDone });
}

/** «Кто утверждает» (S39): роли с правом profile.approve и люди с этими ролями; только чтение. */
function approversSheet(api, signal) {
  const win = sheet({ title: "Кто утверждает", width: "480px",
    hint: "Новую версию профиля утверждает роль с правом «утверждать профили». Права ролей меняются в системе, а не на экране; " +
      "до обмена с 1С список только для чтения." });
  const body = h("div", h("p.loading", "Загружаю…"));
  win.body.append(body);
  win.show();
  api.get("/api/approvers", { signal }).then((reply) => {
    mount(body,
      h("p.t2", { style: "margin:0 0 10px" }, `Роли: ${(reply.roles || []).map(roleTitle).join(", ") || "не назначены"}`),
      (reply.users || []).length ? h("div.list", { style: "box-shadow:none" }, reply.users.map((u) =>
        h("div.li", { style: "cursor:default" }, h("div", h("div", { style: "font-weight:600" }, u.full_name), h("div.sub", roleTitle(u.role))))))
        : h("p.t2", "Пользователей с этим правом нет."),
      h("div.sheetfoot.end", h("button.b", { type: "button", onClick: () => win.close("ok") }, "Закрыть")));
  }).catch((error) => {
    if (error && error.name === "AbortError") return;
    const status = errorLine();
    status.show(error);
    mount(body, status.el);
  });
}

/** «Заменить должностную инструкцию» (S28): файл .docx или .pdf и редакция → черновая версия профиля. */
function docSheet({ api, signal, profile, onDone }) {
  const win = sheet({ title: "Заменить должностную инструкцию", width: "520px",
    hint: `Профиль «${profile.title}». Из файла создаётся черновая версия профиля: её нужно отредактировать и отправить на утверждение, молча профиль не меняется.` });
  const fileId = uid("di");
  const file = h("input", { id: fileId, type: "file", accept: ".docx,.pdf", required: true });
  const revision = field({ label: "Редакция (необязательно)", name: "revision", placeholder: `ред. от ${new Date().toLocaleDateString("ru-RU")}` });
  const status = errorLine();
  const save = h("button.b.blue", { type: "submit" }, "Загрузить");
  const form = h("form", { novalidate: true }, h("div.form",
    h("div.field", h("label", { for: fileId }, "Файл инструкции (.docx или .pdf)"), file), revision.root),
  status.el, h("div.sheetfoot.end", h("button.b", { type: "button", onClick: () => win.close("cancel") }, "Отмена"), save));
  let created = null;
  form.addEventListener("submit", async (event) => {
    event.preventDefault();
    status.clear();
    const chosen = file.files && file.files[0];
    const problem = docError(chosen);
    if (problem) {
      status.show(problem);
      return;
    }
    const data = new FormData();
    data.append("file", chosen);
    if (revision.input.value.trim()) data.append("revision", revision.input.value.trim());
    save.disabled = true;
    try {
      created = await api.upload(`/api/profile/${encodeURIComponent(profile.id)}/doc`, data, { signal });
      win.close("ok");
    } catch (error) {
      if (error && error.name === "AbortError") { win.close("cancel"); return; }
      status.show(error);   // 422 «нужен файл .docx или .pdf» и т. п.
      save.disabled = false;
    }
  });
  win.body.append(form);
  win.show(file);
  win.closed.then((outcome) => { if (outcome === "ok" && created) onDone(created); });
}

// ------------------------------------------------------------------ список

function listScreen(box, ctx) {
  const { api, signal, session } = ctx;
  const canMap = session.can("org.map");
  const cabinet = isCabinet(session.user);   // «Мои должности»: дерево подразделения руководителя, правка — на утверждение
  let q = "";
  let dept = "";
  let total = null;
  let depts = new Map();
  let current = null;
  let timer = null;
  let org = null;          // ответ GET /api/org: последняя выгрузка 1С и подразделения; нет — прежний плоский список
  let forest = [];         // дерево подразделений с должностями (пустые скрыты)
  const collapsed = new Set();
  const expanded = new Set();   // строки должностей, у которых раскрыта разбивка по подразделениям
  let items = [];

  const heading = h("div.t1");
  const search = h("input.search", { id: "profile-q", type: "search", "data-tip": "profile-search", placeholder: "Поиск должности: электронщик, ОТК, продажи, бухгалтер…", autocomplete: "off",
    onInput: () => { clearTimeout(timer); timer = setTimeout(() => { q = search.value.trim(); if (forest.length) draw(); else load(); }, DEBOUNCE_MS); } });
  const deptSelect = h("select.search", { "aria-label": "Подразделение", style: "flex:0 0 240px", onChange: () => { dept = deptSelect.value; draw(); } });
  const found = h("span.hint", { role: "status" });
  const results = h("div");
  const foldButtons = h("span", { style: "display:contents" });

  const header = h("div.card",
    heading,
    h("div.t2", cabinet
      ? "Должности вашего подразделения и вложенных и их портреты поиска. Правка создаёт новую версию с вашим именем; её утверждает руководитель отдела персонала, до утверждения балл считается по прежней версии."
      : "Справочник должностей компании и портретов поиска по каждой. Изменившаяся должность правится: портрет любой должности правит любой рекрутер; "
        + "сохранение создаёт новую версию с вашим именем и уходит руководителю отдела персонала на утверждение, до утверждения выдача считается по прежней версии."),
    h("div.btns",
      // оргструктуру обновляет тот, у кого есть право сопоставлять её с портретами (руководитель подбора)
      canMap ? h("button.b.fill", { type: "button", onClick: () => orgSheet({ api, signal, sync: org && org.sync, onDone: () => init() }) }, "Обновить из 1С") : null,
      session.can("report.read") ? h("button.b", { type: "button", onClick: () => ctx.go("logs") }, "Журнал изменений") : null,
      cabinet ? null : h("button.b.tint", { type: "button", onClick: () => approversSheet(api, signal) }, "Кто утверждает")));
  const tools = h("form.tools", { role: "search", style: "margin-top:14px", onSubmit: (e) => e.preventDefault() },
    h("label.sr-only", { for: "profile-q" }, "Поиск должности"), search, deptSelect, foldButtons, found);

  const drawFlat = () => {
    const shown = dept ? items.filter((p) => p.dept_code === dept) : items;
    found.textContent = `${shown.length} из ${total ?? items.length} показано`;
    const count = total ?? items.length;
    heading.textContent = `База должностей: ${count} ${plural(count, "карточка", "карточки", "карточек")}`;
    mount(foldButtons);
    mount(deptSelect, [h("option", { value: "" }, "Все подразделения"),
      ...[...depts.entries()].sort((a, b) => a[1].localeCompare(b[1], "ru")).map(([code, title]) => h("option", { value: code }, title))]);
    deptSelect.value = dept;
    if (!shown.length) {
      mount(results, emptyCard(q || dept ? "Ничего не найдено" : "Профилей пока нет"));
      return;
    }
    mount(results, groupByDept(shown).map((group) => h("div", { style: "margin-top:14px" },
      h("h2.sechead", group.dept),
      h("div.list", group.items.map((p) => {
        const info = stateInfo(p.state);
        // «Загрузить резюме HH.ru» — у утверждённых должностей и только с правом settings.edit; строка целиком по-прежнему открывает должность
        const load = p.state === "approved" ? loadResumesButton({ api, signal, session, variant: "tint rowbtn", role: { id: p.id, title: p.title, geo: p.geo } }) : null;
        return h("div.li.stretch",
          h("div", h("div", { style: "font-weight:600" }, h("a.main", { href: hashFor("profiles", { id: p.id }) }, p.title)), h("div.sub", rowSub(p))),
          p.pending_id ? chip("есть версия, ждёт утверждения", "o") : null,
          stoppedChip(p.sourcing_paused),
          h("span.pill", { class: info.pill }, info.text), h("div.rowbtns", fitButton(ctx, p.code, p.title, p.state), load), h("span.chev", "›"));
      })))));
  };

  // ---------------- дерево подразделений как в 1С (S47)
  const positionRow = (p) => {
    const info = positionState(p);
    const mine = cabinet && p.profile ? positionStatus(p.profile) : null;   // «утверждён» / «ждёт утверждения — правка …»
    const link = positionLink(p);
    const load = canLoadPosition(p) ? loadResumesButton({ api, signal, session, variant: "tint rowbtn", role: { id: p.profile.id, title: p.profile.title || p.title, geo: p.profile.geo } }) : null;
    // должность из нескольких подразделений — одна строка; разбивка по подразделениям раскрывается кнопкой и не открывает портрет
    const lines = breakdownLines(p);
    const open = lines.length > 0 && expanded.has(p.key);
    const listId = uid("brk");
    const toggle = lines.length ? h("button.breaktoggle", { type: "button", "aria-expanded": open, "aria-controls": listId, dataset: { row: p.key },
      onClick: (event) => {
        event.preventDefault();
        if (expanded.has(p.key)) expanded.delete(p.key);
        else expanded.add(p.key);
        draw();
        const again = [...results.querySelectorAll("[data-row]")].find((el) => el.dataset.row === p.key);
        if (again) again.focus();
      } }, "по подразделениям") : null;
    const row = h(link ? "div.li.stretch" : "div.li", { style: link ? null : "cursor:default" },
      h("div", h("div", { style: "font-weight:600" }, link ? h("a.main", { href: hashFor("profiles", { id: link }) }, p.title) : p.title),
        h("div.sub", rateText(p), toggle ? [" ", toggle] : null)),
      !mine && p.profile && p.profile.pending_id ? chip("есть версия, ждёт утверждения", "o") : null,
      stoppedChip(p.profile ? p.profile.sourcing_paused : null),
      mine ? chip(mine.text, mine.tone) : h("span.pill", { class: info.pill }, info.text),
      h("div.rowbtns", fitButton(ctx, p.profile ? p.profile.code : null, p.title, p.profile ? p.profile.state : null), load),
      link ? h("span.chev", "›") : null);
    return h("div.posbox", row, open ? h("ul.breakdown", { id: listId, "aria-label": `Подразделения: ${p.title}` }, lines.map((line) => h("li", line))) : null);
  };
  const unitNode = (node, forced) => {
    const open = forced || !collapsed.has(node.id);   // при поиске всё найденное развёрнуто
    const toggle = () => {
      if (collapsed.has(node.id)) collapsed.delete(node.id);
      else collapsed.add(node.id);
      draw();
      const again = results.querySelector(`[data-unit="${node.id}"]`);
      if (again) again.focus();
    };
    return h("div.orgnode",
      h("button.orghead", { type: "button", "aria-expanded": open, "data-tip": "org-unit", dataset: { unit: node.id }, disabled: forced ? true : null, onClick: toggle },
        h("span.orgchev", { "aria-hidden": "true" }, open ? "▾" : "▸"), h("span.orgtitle", node.title),
        h("span.orgcount", `${node.count} ${plural(node.count, "должность", "должности", "должностей")}`)),
      open ? h("div.orgbody", node.positions.length ? h("div.list", node.positions.map(positionRow)) : null, node.children.map((child) => unitNode(child, forced))) : null);
  };
  const drawTree = () => {
    const all = treeCounts(forest);
    heading.textContent = cabinet ? orgHeading(all).replace("База должностей", "Мои должности") : orgHeading(all);
    const shown = filterTree(forest, { q, deptId: dept });
    found.textContent = `${treeCounts(shown).positions} из ${all.positions} показано`;
    mount(deptSelect, [h("option", { value: "" }, "Все подразделения"), ...rootOptions(forest).map((o) => h("option", { value: String(o.id) }, o.title))]);
    deptSelect.value = dept;
    mount(foldButtons,
      h("button.b", { type: "button", onClick: () => { allUnitIds(forest).forEach((id) => collapsed.add(id)); draw(); } }, "Свернуть всё"),
      h("button.b", { type: "button", onClick: () => { collapsed.clear(); draw(); } }, "Развернуть всё"));
    mount(results, shown.length ? h("div.orgtree", shown.map((node) => unitNode(node, Boolean(q)))) : emptyCard("Ничего не найдено"));
  };
  const draw = () => (forest.length ? drawTree() : drawFlat());

  async function load() {
    if (forest.length) {   // дерево строится из GET /api/org: плоский список не нужен
      draw();
      return;
    }
    if (current) current.abort();
    const controller = new AbortController();
    current = controller;
    signal.addEventListener("abort", () => controller.abort(), { once: true });
    try {
      const reply = await api.get("/api/profiles", { query: { q }, signal: controller.signal });
      if (current !== controller) return;
      items = reply.items || [];
      if (!q) {   // полный список — основа для числа должностей и выбора подразделения
        total = items.length;
        depts = new Map(items.map((p) => [p.dept_code, p.dept]));
      }
      draw();
    } catch (error) {
      if (current !== controller || (error && error.name === "AbortError")) return;
      mount(results, errorCard(error, { onRetry: load }));
    }
  }

  /** Оргструктура 1С: нет права, нет выгрузки или сбой — остаётся прежний плоский список. */
  async function loadOrg() {
    org = null;
    forest = [];
    if (!cabinet && !session.can("org.read")) return;
    try {
      // руководителю — дерево только его поддерева (/api/my/positions), остальным — вся оргструктура
      org = await api.get(cabinet ? "/api/my/positions" : "/api/org", { signal });
      forest = buildTree(org.units);
    } catch (error) {
      if (error && error.name === "AbortError") throw error;
    }
    dept = "";
  }

  async function init() {
    mount(results, loadingLine());
    try {
      await loadOrg();
    } catch {
      return;   // ушли с экрана
    }
    await load();
  }

  mount(box, header, tools, results);
  init();
}

// ------------------------------------------------------------------ редактор версии

function editorScreen(box, ctx, id) {
  const { api, signal, session } = ctx;
  const canEdit = session.can("profile.edit");
  const canApprove = session.can("profile.approve");
  const cabinet = isCabinet(session.user);   // руководитель: «Отправить на утверждение», без «Утвердить»
  const pid = encodeURIComponent(id);

  const load = async () => {
    try {
      const [profile, list] = await Promise.all([api.get(`/api/profile/${pid}`, { signal }), api.get("/api/profiles", { signal })]);
      return { profile, list: list.items || [] };
    } catch (error) {
      if (error && error.status === 404) return null;
      throw error;
    }
  };

  const view = (data) => {
    if (!data) return emptyCard("Профиль не найден", h("a.link", { href: "#/profiles" }, "К списку должностей"));
    const { profile, list } = data;
    const info = stateInfo(profile.state);
    const sibling = list.find((p) => p.code === profile.code);
    const approvedRow = sibling && sibling.id !== profile.id ? sibling : null;   // действующая версия, если открыта не она
    const pendingId = sibling && sibling.id === profile.id ? sibling.pending_id : null;
    const status = errorLine();
    const saveStatus = errorLine();

    // ---------------- поля
    const title = field({ label: "Название должности", name: "title", value: profile.title, required: true });
    const form0 = formFromProfile(profile);
    const must = field({ label: "Обязательные требования (по строке на условие)", kind: "textarea", name: "must_have", value: form0.must_have });
    const nice = field({ label: "Желательно", kind: "textarea", name: "nice_to_have", value: form0.nice_to_have });
    const stop = field({ label: "Стоп-факторы", kind: "textarea", name: "stop_factors", value: form0.stop_factors });
    const keywords = chipsInput({ label: "Ключевые слова и синонимы, как они встречаются в резюме", values: form0.keywords, disabled: !canEdit,
      placeholder: "слово и Enter", hint: "Enter или запятая добавляют слово, × убирает." });
    const donors = chipsInput({ label: "Компании-доноры", values: form0.donor_companies, disabled: !canEdit, placeholder: "компания и Enter" });
    const geoId = uid("geo");
    const geo = h("select", { id: geoId }, GEO_OPTIONS.map(([code, label]) => h("option", { value: code }, label)));
    geo.value = form0.geo;
    const min = field({ label: "Вилка от, ₽", kind: "number", name: "salary_min", value: form0.salary_min });
    const max = field({ label: "Вилка до, ₽", kind: "number", name: "salary_max", value: form0.salary_max });
    for (const f of [min, max]) f.input.min = "0";
    // вес стоит рядом со своим признаком; сумма и доли пересчитываются при любой правке
    const weightValues = () => Object.fromEntries(FEATURES.map(([key]) => [key, weightInputs[key].input.value]));
    const sum = h("p.weightsum", { role: "status" });
    const redraw = () => {
      const values = weightValues();
      sum.textContent = weightSumText(weightSum(values));
      for (const [key] of FEATURES) weightInputs[key].share(weightShare(values, key));
    };
    const weightInputs = Object.fromEntries(FEATURES.map(([key, label]) =>
      [key, weightControl({ key, label, value: String(form0.weights[key] ?? 0), disabled: !canEdit, onInput: redraw })]));
    redraw();
    // «условия» — невысокие поля, которые сами растут по мере ввода
    const grow = (el) => { el.style.height = "auto"; el.style.height = `${el.scrollHeight}px`; };
    const textareas = [must, nice, stop].map((f) => f.input);
    for (const el of textareas) {
      el.rows = 1;
      el.classList.add("autogrow");
      el.addEventListener("input", () => grow(el));
    }
    requestAnimationFrame(() => textareas.forEach(grow));   // высота известна только после вставки в страницу
    window.addEventListener("resize", () => textareas.forEach(grow), { signal });
    const inputs = [title, must, nice, stop, min, max].map((f) => f.input);
    if (!canEdit) [...inputs, geo].forEach((el) => { el.disabled = true; });

    const readForm = () => ({
      title: title.input.value, geo: geo.value, salary_min: min.input.value, salary_max: max.input.value,
      keywords: keywords.values, donor_companies: donors.values,
      must_have: must.input.value, nice_to_have: nice.input.value, stop_factors: stop.input.value,
      weights: weightValues(),
    });

    // ---------------- действия
    const save = h("button.b.blue", { type: "button", "data-tip": saveLabel(cabinet), onClick: async () => {
      saveStatus.clear();
      const form = readForm();
      const problem = validateForm(form);
      if (problem) {
        saveStatus.show(problem);
        return;
      }
      const changes = changesFor(profile, form);
      if (!Object.keys(changes).length) {
        saveStatus.show("Нет изменений: поправьте поля и сохраните");
        return;
      }
      save.disabled = true;
      try {
        const created = await api.post(`/api/profile/${pid}`, changes, { signal });
        notice = { id: String(created.id), text: `Сохранено версией ${created.version} и ждёт утверждения. До утверждения выдача считается по прежней версии; запись ушла в журнал изменений.` };
        toast(`Версия ${created.version} сохранена и ждёт утверждения`);
        ctx.go("profiles", { id: created.id });
      } catch (error) {
        if (error && error.name === "AbortError") return;
        // 403 у руководителя: должность не из его подразделения; 422 — текст проверки; введённое остаётся
        saveStatus.show(cabinet && error && error.status === 403 ? "Эту должность править нельзя: она не в вашем подразделении" : error);
        save.disabled = false;
      }
    } }, saveLabel(cabinet));

    const previewBox = h("div", { "aria-live": "polite" });
    const previewButton = h("button.b.fill", { type: "button", onClick: async () => {
      previewButton.disabled = true;
      mount(previewBox, h("p.loading", "Считаю предпросмотр…"));
      try {
        const p = await api.get(`/api/profile/${pid}/preview`, { signal });
        mount(previewBox, previewCard(p, id));
      } catch (error) {
        if (error && error.name === "AbortError") return;
        mount(previewBox, errorCard(error, { title: "Предпросмотр не получился" }));
      } finally {
        previewButton.disabled = false;
      }
    } }, "Предпросмотр изменений");

    const isEmpty = profile.state === "empty";   // портрет-заготовка из 1С: критериев ещё нет, утвердить нельзя
    const approve = h("button.b.fill", { type: "button", disabled: isEmpty, onClick: async () => {
      const agreed = await confirmSheet({ title: `Утвердить версию ${profile.version}?`, confirmText: "Утвердить",
        hint: "Версия начнёт действовать: выдача перейдёт на новые настройки, а вся база будет пересчитана в фоне. Действие записывается в журнал изменений." });
      if (!agreed) return;
      status.clear();
      approve.disabled = true;
      try {
        await api.post(`/api/profile/${pid}/approve`, {}, { signal });
        notice = { id: String(profile.id), text: `Версия ${profile.version} действует. База пересчитывается в фоне.`, link: true };
        toast("Версия действует, база пересчитывается в фоне");
        await refresh();
      } catch (error) {
        if (error && error.name === "AbortError") return;
        status.show(error);
        approve.disabled = false;
      }
    } }, "Утвердить");

    // «Загрузить резюме HH.ru» по этой должности: берётся действующий (утверждённый) портрет — свой или соседней версии
    const loadId = profile.state === "approved" ? profile.id : (approvedRow && approvedRow.state === "approved" ? approvedRow.id : null);
    const loadButton = loadId ? loadResumesButton({ api, signal, session, variant: "tint", role: { id: loadId, title: profile.title, geo: profile.geo } }) : null;

    // ---------------- части экрана
    const section = (heading, text, ...children) => h("section.card.pgroup", h("h2.t1", heading), h("p.pdesc", text), children);
    const row = (left, weight) => h("div.prow", h("div.pfield", left), weight.root);
    const mine = notice && notice.id === String(profile.id) ? notice : null;
    notice = null;
    const banners = [
      cabinet && myPositionsNote(Boolean(profile.shared)) ? h("div.note", { role: "note" }, myPositionsNote(true)) : null,   // общая должность: один портрет на всех
      profile.state === "pending" && profile.author ? h("div.note", { role: "note" }, `Автор правки: ${profile.author}${profile.created_at ? `, ${absoluteDay(profile.created_at)}` : ""}.`) : null,
      mine ? h("div.note", { role: "status" }, mine.text, mine.link ? [" ", h("a.link", { href: hashFor("arch") }, "Ход пересчёта — в «Схеме»")] : null) : null,
      isEmpty ? h("div.note", { role: "note" }, "Критерии ещё не заполнены — заполните и отправьте на утверждение. Пока портрет пустой, подбор по этой должности не идёт.")
        : profile.state !== "approved" ? h("div.note", { role: "note" },
          `Версия ${profile.version}${profile.state === "draft" ? " собрана из новой инструкции и" : ""} ждёт утверждения: выдача пока считается по `,
          approvedRow ? [`версии ${approvedRow.version} (`, h("a.link", { href: hashFor("profiles", { id: approvedRow.id }) }, "открыть"), ")"] : "прежней версии", ".") : null,
      pendingId ? h("div.note", { role: "note" }, "Есть версия, ждёт утверждения: ",
        h("a.link", { href: hashFor("profiles", { id: pendingId }) }, "открыть версию"), ".") : null,
    ].filter(Boolean);

    const diLine = h("div.fileline", h("div.ic", "DI"),
      h("div.grow", h("div", { style: "font-weight:600" }, profile.di_file || "Инструкция не загружена"),
        h("div.hint", [profile.di_revision ? (/^ред/i.test(profile.di_revision) ? profile.di_revision : `ред. ${profile.di_revision}`) : null, profile.di_uploaded_at ? `загружена ${absoluteDay(profile.di_uploaded_at)}` : null]
          .filter(Boolean).join(" · ") || "Данных о загрузке нет")),
      canEdit ? h("button.b.blue", { type: "button", onClick: () => docSheet({ api, signal, profile, onDone: (created) => {
        notice = { id: String(created.draft_version_id), text: "Инструкция загружена: создана черновая версия профиля. Отредактируйте её и отправьте на утверждение; до утверждения выдача считается по прежней версии." };
        toast("Инструкция загружена, создана черновая версия");
        ctx.go("profiles", { id: created.draft_version_id });
      } }) }, "Заменить должностную инструкцию") : null);

    return [
      h("p", { style: "margin:0 6px 10px" }, h("a.link", { href: "#/profiles" }, "← К списку должностей")),
      h("div.card", h("div.row", h("div.grow", h("h2.t1", profile.title),
        h("div.t2", `${profile.dept} · версия ${profile.version}`),
        h("div.chips", h("span.pill", { class: info.pill }, info.text))),
      ), h("div.t2", { style: "margin-top:10px" },
        "Правка портрета. Сохранение создаёт новую версию с вашим именем и уходит руководителю отдела персонала на утверждение; до утверждения выдача считается по прежней версии."),
      banners.length ? h("div.stack", { style: "margin-top:12px" }, banners) : null,
      loadId || profile.state !== "approved" ? h("div.btns", profile.state !== "approved" && !isEmpty && canEdit ? previewButton : null,
        profile.state !== "approved" && canApprove ? approve : null, isEmpty && canApprove ? h("span.hint", "Сначала заполните критерии") : null,
        fitButton(ctx, profile.code, profile.title, loadId ? "approved" : profile.state, "tint"), loadButton) : null,
      status.el, previewBox),
      // портрет собран по смыслу: «Кто нужен» → «Как ищем» (у каждого поля свой вес) → «Ещё признаки»; кнопка сохранения закреплена внизу
      h("div.pedit",
        section("Кто нужен", "Название и условия отбора: что обязательно, что желательно и что исключает человека.",
          h("div.form", title.root, must.root, h("div.two", nice.root, stop.root))),
        section("Как ищем", "По чему агент находит и оценивает людей. Рядом с каждым полем стоит вес: насколько этот признак влияет на балл.",
          h("div.wsum", sum, form0.usingDefaultWeights
            ? h("p.hint", { style: "margin:2px 0 0" }, "Веса в профиле не заданы: показаны стандартные для подразделения. Если их не менять, они не отправляются.") : null),
          row(keywords.root, weightInputs.keywords),
          synonymsCard({ api, signal, pid }),
          row(donors.root, weightInputs.donor_company),
          row(h("div.field", h("label", { for: geoId }, "География"), geo), weightInputs.geo),
          row(h("div.two", min.root, max.root), weightInputs.salary)),
        section("Ещё признаки", "Эти признаки агент считает по резюме сам, отдельного поля у них нет: правится только вес.",
          extraFeatures().map(([key, label, hint]) => row(h("div", h("div", { style: "font-weight:600" }, label), h("div.hint", { style: "margin-top:2px" }, hint)), weightInputs[key]))),
        h("div.savebar", canEdit ? save : h("p.hint", { style: "margin:0" }, "У вас нет права править профили: поля только для чтения."),
          h("span.hint", cabinet ? "До утверждения балл считается по прежней версии" : "Выдача считается по прежней версии до утверждения."), saveStatus.el)),
      h("div.card", { style: "margin-top:14px" }, h("div.t1", { style: "margin-bottom:10px" }, "Должностная инструкция"), diLine,
        h("p.hint", { style: "margin:8px 0 0" },
          "Загрузили новую редакцию — создаётся черновая версия профиля, молча профиль не меняется: её нужно отредактировать и отправить на утверждение.")),
    ];
  };

  const refresh = async () => {
    try {
      const data = await load();
      if (signal.aborted) return;
      mount(box, view(data));
    } catch (error) {
      if (error && error.name === "AbortError") return;
      toast(error && error.message ? error.message : "Не удалось обновить");
    }
  };
  return mountAsync(box, load, view, { signal });
}

/** Предпросмотр (S26): сколько людей проходит порог сейчас и по новой версии, кто войдёт и кто выпадет. */
function previewCard(p, roleProfileId = null) {
  const rows = (list, className) => (list.length ? h("div.list", { style: "box-shadow:none;margin-top:6px" }, list.map((row) =>
    h("a.li", { href: personHref(row.person_id, roleProfileId) },
      h("div", h("div", { style: "font-weight:600" }, row.label || `Человек № ${row.person_id}`)),
      h("span.num", { class: className }, `${row.score_now} → ${row.score_new}`)))) : h("p.hint", { style: "margin:4px 0 0" }, "Никого."));
  return h("div.card.inset", { style: "margin-top:12px" }, h("div.t1", { style: "font-size:15px" }, previewText(p)),
    p.enter.length === 0 && p.leave.length === 0 ? h("p.hint", { style: "margin:6px 0 0" }, "Состав выдачи не изменится.") : null,
    h("div.t2", { style: "margin-top:10px;font-weight:600" }, `Войдут в выдачу: ${p.enter.length}`), rows(p.enter),
    h("div.t2", { style: "margin-top:10px;font-weight:600" }, `Выпадут из выдачи: ${p.leave.length}`), rows(p.leave),
    h("p.hint", { style: "margin:8px 0 0" }, "Показаны первые 50 человек в каждом списке. Изменения ещё не действуют."));
}

export function render(box, ctx) {
  const id = ctx.params.id;
  if (id) return editorScreen(box, ctx, id);
  return listScreen(box, ctx);
}
