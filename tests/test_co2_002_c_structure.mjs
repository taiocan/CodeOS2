// CO2-002-C structural corrections: strategic foundation, meaningful current objective, collapsed history.
// Same minimal, HTML-free DOM as tests/test_co2_002_page.mjs; the real page module runs against a fixed overview.
import test from "node:test";
import assert from "node:assert/strict";

class Node {
  constructor(tag) { this.tag = tag; this.childNodes = []; this.listeners = {}; this.hidden = false; this.dataset = {}; this.style = {}; this.attributes = {}; this.value = ""; }
  get children() { return this.childNodes.filter(node => node instanceof Node); }
  append(...nodes) { for (const node of nodes) { if (node instanceof Node) { node.remove(); node.parentNode = this; } this.childNodes.push(node instanceof Node ? node : String(node)); } }
  appendChild(node) { this.append(node); return node; }
  prepend(...nodes) { const old = this.childNodes; this.childNodes = []; this.append(...nodes, ...old); }
  insertBefore(node, before) { const old = this.childNodes; this.childNodes = []; for (const item of old) { if (item === before) this.append(node); this.childNodes.push(item); } if (!before) this.append(node); return node; }
  before(...nodes) { for (const node of nodes) this.parentNode.insertBefore(node, this); }
  after(...nodes) { const siblings = this.parentNode.childNodes; const next = siblings[siblings.indexOf(this) + 1]; for (const node of nodes) this.parentNode.insertBefore(node, next); }
  replaceChildren(...nodes) { this.childNodes = []; this.append(...nodes); }
  replaceWith(...nodes) { this.before(...nodes); this.remove(); }
  remove() { if (this.parentNode) this.parentNode.childNodes = this.parentNode.childNodes.filter(node => node !== this); this.parentNode = undefined; }
  get firstChild() { return this.childNodes[0] ?? null; }
  get nextSibling() { const siblings = this.parentNode?.childNodes ?? []; return siblings[siblings.indexOf(this) + 1] ?? null; }
  addEventListener(name, listener) { (this.listeners[name] ??= []).push(listener); }
  setAttribute(name, value) { this.attributes[name] = String(value); }
  get textContent() { return this.childNodes.map(node => node instanceof Node ? node.textContent : node).join(" "); }
  set textContent(value) { this.childNodes = value === "" ? [] : [String(value)]; }
  set innerHTML(_) { throw new Error("HTML insertion"); }
  set outerHTML(_) { throw new Error("HTML insertion"); }
  insertAdjacentHTML() { throw new Error("HTML insertion"); }
  get visible() {
    if (this.hidden) return "";
    const nodes = this.tag === "details" && !this.open ? this.childNodes.filter(node => node.tag === "summary") : this.childNodes;
    return nodes.map(node => node instanceof Node ? node.visible : node).join(" ").replace(/\s+/g, " ");
  }
}
const A = "a".repeat(40);
const none = {verdict: "none", candidate: null, source: null, evidence: null, ts: null};
const unaccepted = {state: "none", candidate: null, source: null, ts: null};
const entry = (id, title, kind, more = {}) => ({id, title, kind, registered: kind !== "unregistered", development: "Closed",
  verification: none, acceptance: unaccepted, agent: null, authorizations: [], ...more});
const grant = (journal, more = {}) => ({journal, state: "closed", limit_usd: 2, limit_seconds: 600, spent_usd: 1.25,
  reserved_usd: 0, active_seconds: 125, history: "linked", ...more});
const totals = {spent_usd: 1.25, reserved_usd: 0, active_seconds: 125, active_complete: true, complete: true};
const objectives = [
  {id: "understand", title: "Understand", statement: "Persistent transparent intent.", capabilities: ["Persistent engineering intent", "Standardized visual engineering"]},
  {id: "deliver", title: "Deliver", statement: "Verified autonomous delivery.", capabilities: ["Evidence-Driven Contracts"]},
  {id: "evolve", title: "Evolve", statement: "Easier subsequent change.", capabilities: ["Atomic architecture"], direction: "Cumulative Engineering Intelligence (not active)"}];
const contract = {path: "dash/contract.json", intent: "Show every upgrade the same way.", scope: ["codeos2/dashboard.mjs", "tests/"], checks: ["page layout check", "overview check"]};
const overview = {warnings: [], objectives, requirements: [], mission: "Why CodeOS exists.",
  principles: [{id: "simplicity", title: "Simplicity", statement: "Simple enough."}, {id: "sovereignty", title: "Sovereignty", statement: "Own capability."}], upgrades: [
  {id: "ZED-9", title: "Synthetic", registered: true, acceptance: null, outcome: "Owners understand the synthetic upgrade.", totals,
   attention: [{entry: "ZED-9-Q", reason: "awaiting decision"}],
   objectives: [
    entry("ZED-9-Q", "Verified only", "objective", {development: "Active", outcome: "Reality is inspectable.", acceptance_conditions: ["Owner accepts screenshots."],
      verification: {...none, verdict: "pass", candidate: A, source: "Host verifier", evidence: "https://example.invalid/evidence/q", ts: 1},
      authorizations: [grant("dash/checkout/.codeos2/events.sqlite3", {state: "open", contract})]}),
    entry("ZED-9-P", "Old work", "objective", {authorizations: [grant("old/events.sqlite3")]})]},
  {id: "ABC-1", title: "Plain", registered: true, acceptance: "accepted", outcome: "A plain accepted upgrade.", attention: [], totals,
   objectives: [entry("ABC-1", "Plain", "upgrade")]}]};
const spec = {title: "x", direction: [], repository: "https://github.com/x/y", pilot_upgrade: "ABC-1", upgrades: []};
const visual = {layers: ["direction", "intelligence", "trust"].map(id => ({id, title: id, description: id})), loops: []};
let served = overview;
const nodes = new Map(), timers = [];
const query = selector => { if (!nodes.has(selector)) nodes.set(selector, new Node("div")); return nodes.get(selector); };
globalThis.document = {querySelector: query, getElementById: id => query("#" + id), createElement: tag => new Node(tag), createTextNode: String};
globalThis.Node = Node;
globalThis.EventSource = class {};
globalThis.requestAnimationFrame = callback => { callback(); return 1; };
globalThis.setInterval = (callback, delay) => { timers.push([callback, delay]); return timers.length; };
const realTimeout = globalThis.setTimeout;
globalThis.setTimeout = (callback, delay, ...rest) => delay >= 500 ? (timers.push([callback, delay]), 0) : realTimeout(callback, delay, ...rest);
globalThis.fetch = async url => {
  const body = {"/specification": spec, "/visual-specification": visual, "/overview": served}[url];
  return {ok: body !== undefined, status: body ? 200 : 404, json: async () => structuredClone(body)};
};
const settle = () => new Promise(resolve => realTimeout(resolve, 30));
const tick = async () => { for (const [callback] of timers.slice()) await callback(); await settle(); };
const all = node => [node, ...node.children.flatMap(all)];
const article = id => all(query("#upgrades")).filter(node => node.tag === "article").find(node => node.textContent.includes(id));

await import(process.env.MODULE);
await settle();
await tick();

test("the mission and principles stand above the permanent objectives", () => {
  const text = query("#foundation").visible;
  for (const part of ["Why CodeOS exists.", "Simplicity", "Simple enough.", "Sovereignty", "Own capability."])
    assert.ok(text.includes(part), `${part} is missing from: ${text}`);
});

test("the current objective shows its outcome, success conditions and remaining investment", () => {
  const text = query("#current").visible;
  for (const part of ["ZED-9-Q", "Reality is inspectable.", "Success conditions", "Owner accepts screenshots.",
    "Remaining investment: $0.75", "7m 55s"]) assert.ok(text.includes(part), `${part} is missing from: ${text}`);
});

test("only active upgrades are expanded; history stays one click away", () => {
  const register = query("#upgrades").visible;
  assert.ok(register.includes("Old work"), "The active upgrade shows its entries");
  // CO2-009 (owner-approved 2026-12-13) replaced the "Other upgrades" group with one portfolio matrix.
  assert.ok(register.includes("ABC-1"), "Accepted history keeps its row");
  assert.ok(!register.includes("A plain accepted upgrade."), "Accepted history is collapsed");
  assert.ok(article("ABC-1").visible.includes("A plain accepted upgrade."), "and preserved complete");
});
