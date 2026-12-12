// CO2-002-A page behaviour. Written by Claude Code, held on the host. Same minimal, HTML-free DOM as
// tests/test_dashboard_render.mjs; the real page module runs against a fixed overview.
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
const A = "a".repeat(40), B = "b".repeat(40);
const none = {verdict: "none", candidate: null, source: null, evidence: null, ts: null};
const unaccepted = {state: "none", candidate: null, source: null, ts: null};
const entry = (id, title, kind, more = {}) => ({id, title, kind, registered: kind !== "unregistered", development: "Closed",
  verification: none, acceptance: unaccepted, agent: null, authorizations: [], ...more});
const grant = (journal, more = {}) => ({journal, state: "closed", limit_usd: 2, limit_seconds: 600, spent_usd: 1.25,
  reserved_usd: 0, active_seconds: 125, history: "linked", ...more});
const totals = {spent_usd: 3.25, reserved_usd: 0, active_seconds: 900, active_complete: true, complete: true};
const overview = {warnings: [], requirements: [
  {document: "charter.md", heading: "8. Universal Simplicity Principle", statement: "Always strive to make everything as simple as possible, but not simpler."},
  {document: "charter.md", heading: "Minimum Sufficient Complexity", statement: "Treat every additional mechanism as a liability until its contribution is demonstrated."}],
  upgrades: [
  {id: "ZED-9", title: "Synthetic", registered: true, acceptance: null, totals,
   attention: [{entry: "ZED-9-Q", reason: "awaiting decision"}],
   objectives: [
    entry("ZED-9-Q", "Verified only", "objective", {verification: {...none, verdict: "pass", candidate: A, source: "Host verifier", evidence: "https://example.invalid/evidence/q", ts: 1},
      authorizations: [grant("q/events.sqlite3")]}),
    entry("ZED-9-R", "Landed", "objective", {verification: {...none, verdict: "pass", candidate: B, source: "GitHub Actions", ts: 1},
      acceptance: {state: "integrated", candidate: B, source: "GitHub main", ts: 2}}),
    entry("ZED-9", "Upgrade-wide work", "upgrade", {authorizations: [grant("upgrade-level/events.sqlite3", {spent_usd: null})]}),
    entry("side", "Side work", "unregistered", {authorizations: [grant("side/events.sqlite3", {spent_usd: 4, active_seconds: 700})]})]},
  {id: "ABC-1", title: "Plain", registered: true, acceptance: "accepted", attention: [], totals,
   objectives: [entry("ABC-1", "Plain", "upgrade", {verification: {...none, verdict: "pass", candidate: A, source: "GitHub Actions", ts: 1},
     acceptance: {state: "integrated", candidate: A, source: "GitHub main", ts: 2}})]}]};
const spec = {title: "x", direction: ["charter.md"], repository: "https://github.com/x/y", pilot_upgrade: "ABC-1", upgrades: []};
const visual = {layers: ["direction", "intelligence", "trust"].map(id => ({id, title: id, description: id})), loops: []};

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
  const body = {"/specification": spec, "/visual-specification": visual, "/overview": overview}[url];
  return {ok: body !== undefined, status: body ? 200 : 404, json: async () => structuredClone(body)};
};
const settle = () => new Promise(resolve => realTimeout(resolve, 30));
const tick = async () => { for (const [callback] of timers.slice()) await callback(); await settle(); };
const all = node => [node, ...node.children.flatMap(all)];
const articles = () => all(query("#upgrades")).filter(node => node.tag === "article");
const article = id => articles().find(node => node.textContent.includes(id));

await import(process.env.MODULE);
await settle();
await tick();

test("outstanding decisions are visible from the overview", () => {
  const text = article("ZED-9").visible;
  assert.match(text, /Attention:\W+ZED-9-Q\W+awaiting decision/);
  assert.doesNotMatch(article("ABC-1").visible, /awaiting decision/i);
});

test("protected upgrade acceptance is shown apart from integration", () => {
  assert.match(article("ABC-1").visible, /\bAccepted\b/);
  assert.match(article("ABC-1").visible, /Integrated/);
  assert.doesNotMatch(article("ZED-9").visible, /\bAccepted\b/);
});

test("upgrade-level and unregistered work are labelled and not counted as objectives", () => {
  const text = article("ZED-9").visible;
  assert.match(text, /upgrade-level/i);
  assert.match(text, /unregistered/i);
  assert.ok(text.includes("1 of 2 objectives integrated"), text);
});

test("missing spend is never shown as zero", () => {
  const holders = all(article("ZED-9")).filter(node => node.textContent.includes("Upgrade-wide work")
    && !node.textContent.includes("Verified only") && !node.textContent.includes("Side work"));
  const row = holders[0];
  assert.ok(row, "The upgrade-level entry has its own element");
  assert.match(row.visible, /Spend\W+Unavailable/, "The unknown spend reads Unavailable");
  assert.doesNotMatch(row.visible, /Spend\W+\$0\.000\b/, "The unknown spend is not shown as zero");
  assert.match(article("ZED-9").visible, /at least \W*\$/i, "Totals with an unknown spend are lower bounds");
});

test("a closed authorization over its limit stays visible as history, not as a decision", () => {
  const text = article("ZED-9").visible;
  assert.match(text, /Exceeded its authorized limits/);
  assert.equal((text.match(/Attention:/g) ?? []).length, 1, "Only the outstanding decision needs attention");
  assert.doesNotMatch(article("ABC-1").visible, /Attention:/);
});

test("details expand inline and all evidence stays reachable", () => {
  const section = article("ZED-9");
  assert.ok(!section.visible.includes("q/events.sqlite3"), "Authorization records are collapsed by default");
  assert.ok(section.textContent.includes("q/events.sqlite3"));
  const reachable = node => node.textContent.includes("https://example.invalid/evidence/q")
    || Object.values(node.attributes ?? {}).includes("https://example.invalid/evidence/q") || node.href === "https://example.invalid/evidence/q";
  assert.ok(all(section).some(reachable), "The evidence link is in the entry, as text or as a link target");
  const holder = all(section).find(node => node.tag === "details" && node.textContent.includes("q/events.sqlite3"));
  assert.ok(holder, "An expandable element holds the authorization record");
  holder.open = true;
  assert.ok(section.visible.includes("q/events.sqlite3"));
});

test("protected architectural requirements are listed", () => {
  const text = query("#requirements").visible;
  assert.ok(text.includes("Minimum Sufficient Complexity"), text);
  assert.ok(text.includes("Treat every additional mechanism as a liability"));
  assert.ok(text.includes("Universal Simplicity Principle"));
});
