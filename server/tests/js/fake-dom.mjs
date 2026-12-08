// Минимальная подмена DOM для тестов экранов без браузера: хватает h()/mount(), чтения текста, поиска узлов и клика.
// Подключается первым: import "./fake-dom.mjs" (ставит document и Node), дальше экран импортируется динамически.
export class FakeNode {
  constructor(name) {
    this.localName = name; this.children = []; this.attrs = new Map(); this.listeners = {}; this.dataset = {};
    this.style = { setProperty() {} };
  }
  setAttribute(k, v) { this.attrs.set(k, String(v)); }
  getAttribute(k) { return this.attrs.has(k) ? this.attrs.get(k) : null; }
  removeAttribute(k) { this.attrs.delete(k); }
  addEventListener(type, fn) { (this.listeners[type] ||= []).push(fn); }
  append(...c) { this.children.push(...c); }
  appendChild(c) { this.children.push(c); return c; }
  replaceChildren(...c) { this.children = c.flatMap((x) => (x instanceof FakeFragment ? x.children : [x])); }
  get textContent() { return this.children.map((c) => (typeof c === "string" ? c : c.textContent)).join(" "); }
  set textContent(v) { this.children = [String(v)]; }
  querySelectorAll() { return []; }
}
export class FakeFragment extends FakeNode {}
class FakeText { constructor(t) { this.t = t; } get textContent() { return this.t; } }

globalThis.Node = class {};
for (const C of [FakeNode, FakeText]) Object.setPrototypeOf(C.prototype, globalThis.Node.prototype);
globalThis.document = {
  createElement: (n) => new FakeNode(n),
  createElementNS: (_ns, n) => new FakeNode(n),
  createTextNode: (t) => new FakeText(t),
  createDocumentFragment: () => new FakeFragment("#frag"),
};

/** Все элементы поддерева (в глубину), для которых pred истинно. */
export function findAll(node, pred, out = []) {
  if (!node || typeof node === "string" || !node.children) return out;
  if (pred(node)) out.push(node);
  node.children.forEach((c) => findAll(c, pred, out));
  return out;
}
export const click = (node) => (node.listeners.click || []).forEach((fn) => fn({ target: node, preventDefault() {} }));
export const settle = () => new Promise((resolve) => setImmediate(resolve));
