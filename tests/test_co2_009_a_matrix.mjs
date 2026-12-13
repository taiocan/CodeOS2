import test from "node:test";
import assert from "node:assert/strict";
const { startOverview } = await import(process.env.MODULE);

// Minimal DOM: search and expand must use ordinary DOM operations, not HTML insertion.
class Element {
  constructor(tag) { this.tag = tag; this.children = []; this.dataset = {}; this.hidden = false; this.listeners = {}; }
  append(...nodes) { for (const node of nodes) { this.children.push(node); if (node instanceof Element) node.parent = this; } }
  remove() { this.parent.children = this.parent.children.filter(node => node !== this); }
  replaceChildren(...nodes) { this.children = []; this.append(...nodes); }
  setAttribute() {}
  addEventListener(event, callback) { this.listeners[event] = callback; }
  get textContent() { return [this.text ?? "", ...this.children.map(node => node.textContent ?? node)].join(" ").trim(); }
  set textContent(value) { this.text = String(value); this.children = []; }
}

const descendants = node => [node, ...node.children.filter(n => n instanceof Element).flatMap(descendants)];

test("entry search hides nonmatching matrix rows and restores the open detail", async () => {
  const register = new Element("div"), search = new Element("input"), status = new Element("p");
  search.value = "";
  const none = {verdict: "none"};
  const totals = {spent_usd: 0, reserved_usd: 0, active_seconds: 0, active_complete: true, complete: true};
  const overview = {
    warnings: [],
    objectives: [{id: "visual", title: "1. Visual Engineering"}],
    upgrades: [
      {id: "ZZZ", title: "Future", registered: true, objectives: [], totals},
      {id: "AAA", title: "First", registered: true, acceptance: "accepted", core_capabilities: ["visual"], totals,
        objectives: [{id: "AAA-A", title: "Needle", kind: "objective", registered: true,
          authorizations: [], verification: {...none, verdict: "fail"}, acceptance: {state: "none"}}]},
    ],
  };
  const realSetInterval = globalThis.setInterval;
  globalThis.document = {createElement: tag => new Element(tag)};
  globalThis.setInterval = () => 0;
  try {
    const indicator = new Element("p");
    startOverview(register, search, status, indicator, new Element("ul"), async () => overview);
    await Promise.resolve();
    assert.equal(indicator.textContent, "");
    const rows = descendants(register).filter(node => node.dataset.upgrade);
    assert.deepEqual(rows.map(row => row.dataset.upgrade), ["AAA", "ZZZ"]);
    const [first, future] = rows;
    const detail = first.parent.children[1];
    assert.match(first.textContent, /Accepted.*failed verification.*1 not integrated/);
    assert.equal(detail.hidden, true);
    first.children[0].children[0].listeners.click();
    assert.equal(detail.hidden, false);
    search.value = "future";
    search.listeners.input();
    assert.equal(first.hidden, true);
    assert.equal(detail.hidden, true);
    assert.equal(future.hidden, false);
    search.value = "needle";
    search.listeners.input();
    assert.equal(first.hidden, false);
    assert.equal(detail.hidden, false);
    assert.equal(future.hidden, true);
  } finally {
    delete globalThis.document;
    globalThis.setInterval = realSetInterval;
  }
});
