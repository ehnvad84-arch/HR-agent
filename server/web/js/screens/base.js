// «База» (S19, S20, S22; П:327–340): таблица всех карточек с сортировкой и фильтрами, поиск по смыслу, «подходящие к вакансии».
// Сортировка, фильтры и страницы считает сервер (GET /api/base); состояние — в адресе: #/base?city=Томск&sort=city&dir=asc.
// Всё из API выводится только текстом (h(), textContent).
import { h, mount } from "../dom.js";
import { absoluteDay } from "../format.js";
import { chip, face, personHref, personName } from "../people.js";
import { hasFullBase } from "../nav-model.js";
import { handoffControl, loadHandoffMap } from "../handoff.js";
import { loadResumesButton } from "../hh-load.js";
import { hashFor } from "../router.js";
import { emptyCard, errorCard, loadingLine } from "../ui.js";
import { originChip } from "./hh-model.js";
import {
  NAME_EMPTY, NAME_HINT, NAME_PLACEHOLDER, WHERE_VALUES, apiRequest, ariaSort, columnTitle, filtersActive, fitBarText, fitEmptyText,
  fitRoleTitle, nameFoundText, nameRowInfo, nextSort, pageInfo, parseState, pausedText, rowRole, similarityText, sourceTitle,
  vectorsPendingText, stateToQuery, tableColumns, whereTitle,
} from "./base-model.js";

const DEBOUNCE_MS = 400;
const WHERE_PILLS = { candidate: "cand", watched: "watch", observed: "obs" };

export function render(box, ctx) {
  const { api, signal } = ctx;
  const canHandoff = ctx.session.can("handoff.create");   // руководитель: «Передать» в строке
  let hasMy = false;            // есть личные поправки: колонка «Мой балл» после «Балла», сортировка по ней по умолчанию
  let handed = new Map();       // человек → его последняя передача: бейдж вместо кнопки
  const canByName = hasFullBase(ctx.session.user, (permission) => ctx.session.can(permission));   // S11: поиск по фамилии — только отдел персонала
  let state = parseState(ctx.query);
  if (!canByName && state.by) state = { ...state, by: "" };
  let current = null;           // AbortController последнего запроса: новый запрос отменяет прежний
  let loadTimer = null;
  let typing = null;
  const seen = { cities: new Set(), sources: new Set(), depts: new Map(), roles: new Map() };
  let lastPaused = null;        // должность из ?fit= на паузе (S9): {vacancy_id, title, closed_at} из ответа
  let lastItems = [];           // последняя выдача: название должности для плашки, если профили ещё не пришли
  let profiles = [];            // действующие профили: полный список подразделений и должностей для выпадающих списков

  const SEMANTIC_HINT = "Поиск по смыслу: опишите словами, кто нужен, например «схемотехник Altium». Показывается список по близости; фильтры таблицы в нём не действуют.";
  /** Подписи поля и подсказка под ним — по способу поиска (S11). */
  const drawMode = () => {
    const byName = state.by === "name";
    search.placeholder = byName ? NAME_PLACEHOLDER : "Опишите, кто нужен: разработчик печатных плат";
    search.setAttribute("data-tip", byName ? "search-name" : "search");
    searchLabel.textContent = byName ? "Поиск по фамилии" : "Поиск по смыслу";
    searchHint.textContent = byName ? NAME_HINT : SEMANTIC_HINT;
    for (const button of modeButtons) button.setAttribute("aria-pressed", String(button.dataset.by === state.by));
    for (const button of modeButtons) button.classList.toggle("on", button.dataset.by === state.by);
  };

  const syncUrl = () => window.history.replaceState(null, "", hashFor("base", {}, stateToQuery(state)));

  // ---------------------------------------------------------------- каркас

  const search = h("input.search", { id: "base-q", type: "search", name: "q", value: state.q, "data-tip": "search",
    placeholder: "Опишите, кто нужен: разработчик печатных плат", autocomplete: "off" });
  const searchLabel = h("label.sr-only", { for: "base-q" }, "Поиск по смыслу");
  const found = h("span.hint", { role: "status" });
  const vacancyBar = h("div");
  const resetButton = h("button.b", { type: "button", onClick: () => resetAll() }, "Сбросить");
  // S11: переключатель способа поиска — только у отдела персонала; у руководителя подразделения его нет
  const modeButtons = canByName ? [["", "По смыслу"], ["name", "По фамилии"]].map(([by, title]) =>
    h("button", { type: "button", "aria-pressed": "false", dataset: { by }, onClick: () => setBy(by) }, title)) : [];
  const modeSwitch = canByName ? h("div.seg", { role: "group", "aria-label": "Способ поиска" }, modeButtons) : null;
  const tools = h("form.tools", { role: "search" },
    modeSwitch, searchLabel, search,
    h("button.b.fill", { type: "submit" }, "Найти"), resetButton,
    // «Загрузить резюме» — только с правом settings.edit; после запуска ход виден в полосе под вкладками
    loadResumesButton({ api, signal, session: ctx.session }), found);
  const searchHint = h("p.hint", { style: "margin:-4px 6px 12px" });
  const searchBox = h("div", { "aria-live": "polite" });
  const vectorsHint = h("p.hint", { style: "margin:-8px 6px 12px", role: "status" });

  const headerRow = h("tr");
  const filterRow = h("tr.filters");
  const tbody = h("tbody");
  const table = h("table.base", h("caption.sr-only", "Карточки людей: щелчок по заголовку сортирует"), h("thead", headerRow, filterRow), tbody);
  const tableWrap = h("div.tablewrap", table);
  const pager = h("nav.pager", { "aria-label": "Страницы" });
  const tableHint = h("p.hint", { style: "margin:10px 6px" },
    "Щелчок по заголовку сортирует, повторный — в обратную сторону. Строка под заголовками фильтрует по значениям колонки, фильтры складываются. Имя открывает досье этого человека.");
  const tableBox = h("div", vacancyBar, tableWrap, pager, tableHint);

  // ---------------------------------------------------------------- заголовки

  let headerCells = [];
  const buildHeaders = () => {
    headerCells = tableColumns({ hasMy, handoff: canHandoff }).map((column) => {
      const arrow = h("span.dir", { "aria-hidden": "true" }, "↕");
      const label = h("span", column.title);   // у балла при выбранной должности подпись другая
      const th = column.sort
        ? h("th", { scope: "col", "aria-sort": "none", onClick: () => sortBy(column.sort) }, h("button", { type: "button", "data-tip": "sort" }, label, " ", arrow))
        : h("th", { scope: "col" }, h("span.sr-only", column.title));
      return { column, th, arrow, label };
    });
    mount(headerRow, headerCells.map((c) => c.th));
    drawHeaders();
    drawFilterCells();
  };
  const drawHeaders = () => {
    for (const { column, th, arrow, label } of headerCells) {
      if (!column.sort) continue;
      label.textContent = columnTitle(column, state);
      const order = ariaSort(state, column.sort);
      th.setAttribute("aria-sort", order);
      th.classList.toggle("sorted", order !== "none");
      arrow.textContent = order === "ascending" ? "↑" : order === "descending" ? "↓" : "↕";
    }
  };

  // ---------------------------------------------------------------- фильтры

  const options = (list, value) => {
    const items = list.some(([id]) => id === value) || !value ? list : [...list, [value, value]];
    return [h("option", { value: "" }, "все"), ...items.map(([id, label]) => h("option", { value: id }, label))];
  };

  const deptSelect = h("select", { "aria-label": "Фильтр: Подразделение", "data-tip": "filter", onChange: (e) => setFilter("dept", e.target.value) });
  const roleSelect = h("select", { "aria-label": "Фильтр: Должность", "data-tip": "filter", onChange: (e) => setFilter("role", e.target.value) });
  const whereSelect = h("select", { "aria-label": "Фильтр: Где числится", "data-tip": "filter", onChange: (e) => setFilter("where", e.target.value) });
  const sourceSelect = h("select", { "aria-label": "Фильтр: Источник", "data-tip": "filter", onChange: (e) => setFilter("source", e.target.value) });
  const cityList = h("datalist", { id: "base-cities" });
  const cityInput = h("input", { type: "text", list: "base-cities", placeholder: "город", autocomplete: "off", "aria-label": "Фильтр: Город", "data-tip": "filter",
    onInput: (e) => typed(() => setFilter("city", e.target.value.trim())) });
  const scoreInput = h("input", { type: "number", min: 0, max: 100, placeholder: "от", "aria-label": "Фильтр: Балл от", "data-tip": "filter",
    onInput: (e) => typed(() => setFilter("score_min", /^\d{1,3}$/.test(e.target.value) ? e.target.value : "")) });
  const controls = { dept: deptSelect, role: roleSelect, where: whereSelect, source: sourceSelect, city: cityInput, score: scoreInput };
  const drawFilterCells = () => mount(filterRow,
    h("th"), h("th", cityInput, cityList), h("th", roleSelect), h("th", deptSelect), h("th", scoreInput), hasMy ? h("th") : null,
    h("th", whereSelect), h("th", sourceSelect), h("th"), h("th"), canHandoff ? h("th") : null);

  const typed = (action) => {
    clearTimeout(typing);
    typing = setTimeout(action, DEBOUNCE_MS);
  };

  const deptList = () => {
    const map = new Map(seen.depts);
    for (const p of profiles) if (p.dept_code) map.set(p.dept_code, p.dept);
    return [...map.entries()].sort((a, b) => a[1].localeCompare(b[1], "ru"));
  };
  const roleList = () => {   // должности выбранного подразделения; без профилей — те, что встретились в данных
    const map = new Map();
    for (const [code, role] of seen.roles) if (!state.dept || role.dept === state.dept) map.set(code, role.title);
    for (const p of profiles) if (!state.dept || p.dept_code === state.dept) map.set(p.code, p.title);
    return [...map.entries()].sort((a, b) => a[1].localeCompare(b[1], "ru"));
  };
  const drawFilters = () => {
    mount(deptSelect, options(deptList(), state.dept));
    mount(roleSelect, options(roleList(), state.role));
    mount(whereSelect, options(WHERE_VALUES.map((w) => [w, whereTitle(w)]), state.where));
    mount(sourceSelect, options([...new Set([...Object.keys({ hh: 1, trudvsem: 1, habr: 1, avito: 1, manual: 1 }), ...seen.sources])]
      .map((code) => [code, sourceTitle(code)]), state.source));
    mount(cityList, [...seen.cities].sort((a, b) => a.localeCompare(b, "ru")).map((c) => h("option", { value: c })));
    deptSelect.value = state.dept;
    roleSelect.value = state.role;
    whereSelect.value = state.where;
    sourceSelect.value = state.source;
    if (document.activeElement !== cityInput) cityInput.value = state.city;
    if (document.activeElement !== scoreInput) scoreInput.value = state.score_min;
    // для вакансии сервер знает только город и балл; при выборе должности фильтр «Должность» (по лучшему баллу) с ней не сочетается
    for (const key of ["dept", "role", "where", "source"]) {
      const blocked = Boolean(state.vacancy) || (Boolean(state.fit) && key === "role");
      controls[key].disabled = blocked;
      controls[key].title = state.vacancy ? "Для подходящих к вакансии фильтр недоступен" : blocked ? "Для подходящих под должность фильтр «Должность» не нужен" : "";
    }
  };

  // ---------------------------------------------------------------- действия

  function setFilter(key, value) {
    if (state[key] === value) return;
    state = { ...state, [key]: value, page: 0 };
    if (key === "dept" && state.role && !roleList().some(([code]) => code === state.role)) state.role = "";
    changed();
  }
  function sortBy(sortKey) {
    state = { ...state, ...nextSort(state, sortKey) };
    changed();
  }
  function goPage(page) {
    state = { ...state, page };
    changed();
    tableWrap.scrollTop = 0;
  }
  function clearSearch() {   // «Очистить поиск»: назад к таблице, фильтры остаются
    state = { ...state, q: "", page: 0 };
    search.value = "";
    changed();
    search.focus();
  }
  function resetAll() {
    state = { ...parseState({}), by: state.by };   // способ поиска остаётся
    search.value = "";
    changed();
  }
  function setBy(by) {   // S11: «По смыслу» / «По фамилии»; текст запроса остаётся, выдача — по новому способу
    if (state.by === by) return;
    state = { ...state, by, page: 0 };
    changed();
    search.focus();
  }
  function resetFit() {   // «Показать всех»: убрать отбор по должности, остальные фильтры остаются
    state = { ...state, fit: "", page: 0 };
    changed();
  }
  function resetFilters() {   // при выбранной должности «Сбросить» убирает фильтры, а не саму должность
    state = { ...parseState({}), fit: state.fit };
    changed();
  }
  function changed() {
    syncUrl();
    drawMode();
    drawHeaders();
    drawFilters();
    load();
  }
  tools.addEventListener("submit", (event) => {
    event.preventDefault();
    state = { ...state, q: search.value.trim(), page: 0 };
    changed();
    search.focus();
  });

  // ---------------------------------------------------------------- данные

  function remember(items) {
    for (const row of items) {
      if (row.city) seen.cities.add(row.city);
      for (const code of row.sources || []) seen.sources.add(code);
      if (row.dept_code) seen.depts.set(row.dept_code, row.dept);
      if (row.role_code) seen.roles.set(row.role_code, { title: row.role_title, dept: row.dept_code });
    }
  }

  const pill = (where) => h("span.pill", { class: WHERE_PILLS[where] || null, "data-tip": "pill-where" }, whereTitle(where));
  const dash = (value) => (value === null || value === undefined || value === "" ? "—" : value);

  function rowFor(row) {
    const role = rowRole(state, row);   // S10: из «подходящих» досье откроется с разбором этой должности сверху
    const open = () => ctx.go("person", { id: row.person_id }, role ? { role } : {});
    const tr = h("tr.trow", { onClick: (event) => { if (!event.target.closest("a, button")) open(); } },
      h("td.name", h("span.namewrap", face(row, { size: "md" }), h("a.link", { href: personHref(row.person_id, role) }, personName(row)))),
      h("td", dash(row.city)), h("td", dash(row.role_title)), h("td.hint", dash(row.dept)),
      h("td.num", dash(row.score)), hasMy ? h("td.num", { "data-tip": "my-score" }, dash(row.my_score)) : null, h("td", pill(row.where)),
      h("td", (row.sources || []).map(sourceTitle).join(", ") || "—"),
      h("td.num", row.socn || "—"), h("td.hint", row.updated ? absoluteDay(row.updated) : "—"),
      canHandoff ? h("td", handoffControl({ api, signal, session: ctx.session, person: row, existing: handed.get(row.person_id) || null, short: true, variant: "tint" })) : null);
    return tr;
  }

  /** Плашка над таблицей: подходящие к вакансии (S22) или под должность (S49). */
  function drawBar(data) {
    if (state.vacancy) {
      mount(vacancyBar, h("div.filterbar",
        h("span", `Подходящие к вакансии «${data.vacancy ? data.vacancy.title : state.vacancy}»: баллы по профилю вакансии, выше порога наблюдения, по убыванию балла`),
        h("button", { type: "button", onClick: () => resetAll() }, "Показать всю базу")));
    } else if (state.fit) {
      mount(vacancyBar, h("div.filterbar",
        h("span", fitBarText(fitRoleTitle(state.fit, profiles, data ? data.items : lastItems)), lastPaused ? ` · ${pausedText(lastPaused)}` : ""),
        h("button", { type: "button", onClick: () => resetFit() }, "Показать всех")));
    } else {
      mount(vacancyBar, null);
    }
  }

  /** Что писать вместо пустой таблицы. */
  function emptyContent() {
    if (state.fit && lastPaused && !filtersActive(state)) return pausedText(lastPaused);   // S9: пусто, потому что поиск остановлен
    if (state.fit && !filtersActive(state)) {   // по этой должности ещё никого: подсказка, как набрать резюме
      const load = loadResumesButton({ api, signal, session: ctx.session, variant: "fill" });
      return [fitEmptyText(Boolean(load)), load ? h("div", { style: "margin-top:8px" }, load) : null];
    }
    if (filtersActive(state) || state.vacancy) {
      return ["Ничего не нашлось ", h("button.link", { type: "button", onClick: () => (state.fit ? resetFilters() : resetAll()) }, "Сбросить")];
    }
    return "Карточек пока нет: сбор идёт по утрам";
  }

  function showTable(data) {
    remember(data.items);
    if (!hasMy && (data.items || []).some((r) => typeof r.my_score === "number")) { hasMy = true; buildHeaders(); }   // личные поправки появились: колонка «Мой балл»
    searchBox.hidden = true;
    vectorsHint.hidden = true;
    tableBox.hidden = false;
    const info = pageInfo(data);
    if (!data.items.length && data.total > 0 && state.page > 0) {   // страниц стало меньше (сменился фильтр): на последнюю
      state = { ...state, page: info.pages - 1 };
      changed();
      return;
    }
    found.textContent = info.text;
    lastItems = data.items;
    lastPaused = data.paused || null;
    if (!filtersActive(state) && !state.vacancy && !state.fit) ctx.setBadge("base", data.total);

    drawBar(data);
    mount(tbody, data.items.length ? data.items.map(rowFor) : h("tr", h("td.hint", { colspan: headerCells.length }, emptyContent())));

    mount(pager, info.pages > 1 ? [
      h("button.b", { type: "button", disabled: !info.hasPrev, onClick: () => goPage(info.page - 1) }, "← Назад"),
      h("span.hint", `Страница ${info.page + 1} из ${info.pages}`),
      h("button.b", { type: "button", disabled: !info.hasNext, onClick: () => goPage(info.page + 1) }, "Вперёд →"),
    ] : null);
    drawFilters();
  }

  function showSearch(data) {
    tableBox.hidden = true;
    searchBox.hidden = false;
    const items = data.items || [];
    found.textContent = items.length ? `Найдено по смыслу: ${items.length}` : "";
    const pendingText = vectorsPendingText(data.vectors_pending);
    vectorsHint.textContent = pendingText;
    vectorsHint.hidden = !pendingText;
    mount(searchBox, items.length
      ? h("div.list", items.map((row) => h("a.li", { href: personHref(row.person_id) },
        face(row, { size: "md" }),
        h("div", h("div", { style: "font-weight:600" }, personName(row)), h("div.sub", dash(row.city))),
        h("span.chev", { style: "font-size:13px" }, similarityText(row.similarity)))))
      : emptyCard("Похожих нет, попробуйте другими словами"));
  }

  /** S11: выдача по фамилии — как у поиска по смыслу, но под именем «где сейчас» с этапами и пометкой «отклик hh» / «добавлен с hh». */
  function showName(data) {
    tableBox.hidden = true;
    searchBox.hidden = false;
    vectorsHint.hidden = true;
    found.textContent = nameFoundText(data);
    const items = data.items || [];
    mount(searchBox, items.length
      ? h("div.list", items.map((row) => {
        const info = nameRowInfo(row);
        return h("a.li", { href: personHref(row.person_id) },
          face(row, { size: "md" }),
          h("div", h("div", { style: "font-weight:600" }, personName(row)),
            info.sub ? h("div.sub", info.sub) : null,
            info.lines.map((line) => {
              const mark = originChip(line.origin);
              return h("div.sub", line.text, mark ? [" ", chip(mark.text, mark.tone)] : null);
            })));
      }))
      : emptyCard(NAME_EMPTY));
  }

  /** S11: запрос не уходит — поле пустое или слишком короткое; на экране подсказка. */
  function showIdle(text) {
    tableBox.hidden = true;
    searchBox.hidden = false;
    vectorsHint.hidden = true;
    found.textContent = "";
    mount(searchBox, text === NAME_HINT ? null : h("p.hint", { role: "status", style: "margin:4px 6px" }, text));
  }

  function failed(error, retry) {
    found.textContent = "";
    vectorsHint.hidden = true;
    if (state.by === "name" && error && error.status === 422) {   // S11: слишком короткий или длинный запрос — подсказка, а не сбой
      showIdle(error.message || "Запрос не подходит");
      return;
    }
    const embedDown = state.by !== "name" && Boolean(state.q) && Boolean(error) && (error.code === "embed" || error.status === 503);
    const card = embedDown ? errorCard(error, { title: "Поиск по смыслу недоступен" }) : errorCard(error, { onRetry: retry });   // S8
    if (embedDown) card.append(h("div.btns", h("button.b", { type: "button", onClick: clearSearch }, "Очистить поиск")));
    if (state.q || state.by === "name") {
      tableBox.hidden = true;
      searchBox.hidden = false;
      mount(searchBox, card);
    } else {
      tableBox.hidden = false;
      searchBox.hidden = true;
      mount(tbody, h("tr", h("td", { colspan: headerCells.length }, card)));
      mount(pager, null);
    }
  }

  async function load() {
    if (current) current.abort();
    const controller = new AbortController();
    current = controller;
    signal.addEventListener("abort", () => controller.abort(), { once: true });
    clearTimeout(loadTimer);
    const request = apiRequest(state);
    if (request.kind === "idle") {   // S11: запроса к API нет
      current = null;
      box.removeAttribute("aria-busy");
      showIdle(request.text);
      return;
    }
    box.setAttribute("aria-busy", "true");
    loadTimer = setTimeout(() => {
      if (current !== controller) return;
      if (request.kind === "search" || request.kind === "name") { searchBox.hidden = false; tableBox.hidden = true; mount(searchBox, loadingLine()); }
      else mount(tbody, h("tr", h("td.hint", { colspan: headerCells.length }, "Загружаю…")));
    }, 300);
    try {
      const data = await api.get(request.path, { query: request.query, signal: controller.signal });
      if (current !== controller) return;
      if (request.kind === "search") showSearch(data);
      else if (request.kind === "name") showName(data);
      else showTable(data);
    } catch (error) {
      if (current !== controller || (error && error.name === "AbortError")) return;
      failed(error, () => load());
    } finally {
      if (current === controller) {
        clearTimeout(loadTimer);
        box.removeAttribute("aria-busy");
      }
    }
  }

  // ---------------------------------------------------------------- старт

  mount(box, tools, searchHint, vectorsHint, searchBox, tableBox);
  drawMode();
  vectorsHint.hidden = true;
  searchBox.hidden = true;
  buildHeaders();
  drawFilters();
  // личные поправки и передачи нужны до первой выдачи: от них зависят колонки и сортировка по умолчанию; нет ответа — работаем без них
  Promise.all([
    api.get("/api/tweaks", { signal }).catch(() => null),
    canHandoff ? loadHandoffMap(api, signal).catch(() => new Map()) : Promise.resolve(new Map()),
  ]).then(([tweaks, map]) => {
    handed = map;
    if (tweaks && (tweaks.items || []).some((t) => t.state === "active")) {
      hasMy = true;
      if (!ctx.query.sort) state = { ...state, sort: "my", dir: "desc" };   // по умолчанию — по моему баллу
      buildHeaders();
    }
    load();
  });
  // полный список подразделений и должностей — из действующих профилей; не пришёл — берём значения из данных
  api.get("/api/profiles", { signal }).then((reply) => {
    profiles = (reply.items || []).filter((p) => p.state === "approved");
    drawFilters();
    if (state.fit && !state.vacancy) drawBar(null);   // название должности для плашки
  }).catch(() => {});
  return undefined;
}
