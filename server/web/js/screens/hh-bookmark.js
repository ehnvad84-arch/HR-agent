// «Закладка для hh» (hh-integration S5, макет U4): кнопку «В портал» перетаскивают на панель закладок браузера. Закладка берёт из
// адреса страницы hh только id резюме (страницу не читает) и открывает портал на #/add-hh?resume=<id>. Адрес закладки зашит
// из адреса, по которому открыт портал. h() адреса javascript: отбрасывает, поэтому href ставим сами, по фиксированному шаблону.
import { copyText, selectText, COPY_FALLBACK } from "../clipboard.js";
import { h, mount } from "../dom.js";
import { announce, emptyCard, toast } from "../ui.js";
import { BOOKMARK_LABEL, COPY_STEPS, DRAG_HINT, PICTURE, STEPS, bookmarkHref } from "./hh-add-model.js";

/**
 * Узлы страницы. origin — адрес портала (location.origin). Щелчок по кнопке внутри портала CSP блокирует и закладке не нужен:
 * он только напоминает «перетащите на панель закладок».
 */
export function view({ origin }) {
  const href = bookmarkHref(origin);
  if (!href) {
    return [h("h2.sechead", "Закладка для hh"),
      emptyCard("Не удалось собрать закладку: адрес портала в браузере необычный. Откройте портал по обычному адресу и повторите.")];
  }
  const hint = h("p.t2.bookhint", { role: "status" });
  const fallback = h("div.bookfallback", { hidden: true });
  const link = h("a.b.fill.bookmark", { title: "Перетащите на панель закладок" }, BOOKMARK_LABEL);
  link.setAttribute("href", href);   // не через h(): dom.js отбрасывает javascript:
  link.setAttribute("draggable", "true");
  link.addEventListener("click", (event) => {
    event.preventDefault();   // внутри портала CSP не даст выполнить код; человеку нужно перетащить кнопку
    hint.textContent = DRAG_HINT;
    announce(DRAG_HINT);
  });

  const copy = async () => {
    if (await copyText(href)) {
      fallback.hidden = true;
      toast("Адрес закладки скопирован");
      return;
    }
    const field = h("input.bookaddr", { type: "text", readonly: true, value: href, "aria-label": "Адрес закладки" });
    fallback.hidden = false;
    fallback.replaceChildren(h("p.t2", COPY_FALLBACK), field);
    selectText(field);
  };
  return [
    h("h2.sechead", "Закладка для hh"),
    h("div.card.bookcard",
      h("p.t2", { style: "margin:0 0 14px" }, "Добавляет человека с hh в воронку вакансии одним нажатием. Страницу hh закладка не читает: она передаёт порталу только номер резюме из адреса."),
      h("div.bookrow", link, h("span.t2", "← перетащите эту кнопку на панель закладок браузера")),
      hint,
      h("ol.booksteps", STEPS.map((text) => h("li", text))),
      h("pre.bookpic", { "aria-hidden": "true" }, PICTURE),
      h("div.btns",
        h("button.b", { type: "button", onClick: copy }, "Скопировать адрес закладки")),
      fallback,
      h("details.bookcopy", h("summary", "Не перетаскивается?"),
        h("ol.booksteps", COPY_STEPS.map((text) => h("li", text)))),
      h("p.hint", { style: "margin:14px 0 0" }, `Закладка знает адрес портала: ${origin}. Если открываете портал по другому адресу, поставьте закладку заново с этой страницы.`)),
  ];
}

export function render(box) {
  mount(box, view({ origin: window.location.origin }));
}
