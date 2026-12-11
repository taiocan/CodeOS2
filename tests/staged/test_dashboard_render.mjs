// The real page module on a minimal DOM that has no way to insert HTML.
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
  addEventListener(name, listener) { (this.listeners[name] ??= []).push(listener); }
  setAttribute(name, value) { this.attributes[name] = String(value); }
  get textContent() { return this.childNodes.map(node => node instanceof Node ? node.textContent : node).join(" "); }
  set textContent(value) { this.childNodes = value === "" ? [] : [String(value)]; }
  set innerHTML(_) { throw new Error("HTML insertion"); }
  set outerHTML(_) { throw new Error("HTML insertion"); }
  insertAdjacentHTML() { throw new Error("HTML insertion"); }
  // Text a person sees without opening anything.
  get visible() {
    if (this.hidden) return "";
    const nodes = this.tag === "details" && !this.open ? this.childNodes.filter(node => node.tag === "summary") : this.childNodes;
    return nodes.map(node => node instanceof Node ? node.visible : node).join(" ").replace(/\s+/g, " ");
  }
}
const A = "a".repeat(40), B = "b".repeat(40);
const none = {verdict: "none", candidate: null, source: null, evidence: null, ts: null};
const unaccepted = {state: "none", candidate: null, source: null, ts: null};
const entry = (id, title, more = {}) => ({id, title, registered: true, development: "Not started", verification: none,
  acceptance: unaccepted, agent: null, authorizations: [], ...more});
const grant = {journal: "x/events.sqlite3", state: "open", limit_usd: 5.91, limit_seconds: 1800, spent_usd: 1.25,
  reserved_usd: 0.5, active_seconds: 125, history: "linked"};
const totals = {spent_usd: 4.5, reserved_usd: 0.5, active_seconds: 3725, active_complete: false, complete: true};
const overview = {warnings: [], upgrades: [
  {id: "ZED-9", title: "Synthetic", registered: true, totals, objectives: [
    entry("ZED-9-Q", "First", {development: "Closed", verification: {...none, verdict: "pass", candidate: A, source: "Host verifier", ts: 1},
      acceptance: {state: "working baseline", candidate: A, source: "Owner", ts: 2}}),
    entry("ZED-9-R", "Landed", {development: "Closed", verification: {...none, verdict: "pass", candidate: B, source: "GitHub Actions", ts: 1},
      acceptance: {state: "integrated", candidate: B, source: "GitHub main", ts: 2}}),
    entry("ZED-9-P", "<b>Second</b>"),
    entry("extra", "Extra work", {registered: false, development: "Active", agent: {activity: "tool_start", ts: 5}, authorizations: [grant]})]},
  {id: "ABC-1", title: "Plain", registered: true, objectives: [], totals: {spent_usd: 0, reserved_usd: 0, active_seconds: 0, active_complete: true, complete: true}}]};
const upgrade = (id, title, objectives) => ({id, title, outcome: "o", capabilities: ["c"], depends_on: [], ...(objectives && {objectives})});
const spec = {title: "x", direction: [], repository: "https://github.com/x/y", pilot_upgrade: "ABC-1",
  upgrades: [upgrade("ZED-9", "Synthetic", ["Q", "R", "P"].map(id => ({id: "ZED-9-" + id, title: id, outcome: "o", depends_on: []}))), upgrade("ABC-1", "Plain")]};
const visual = {layers: ["direction", "intelligence", "trust"].map(id => ({id, title: id, description: id})), loops: []};

const nodes = new Map(), timers = [];
const query = selector => { if (!nodes.has(selector)) nodes.set(selector, new Node("div")); return nodes.get(selector); };
let current = overview, failing = false;
globalThis.document = {querySelector: query, getElementById: id => query("#" + id), createElement: tag => new Node(tag), createTextNode: String};
globalThis.Node = Node;
globalThis.EventSource = class {};
globalThis.requestAnimationFrame = callback => { callback(); return 1; };
globalThis.setInterval = (callback, delay) => { timers.push([callback, delay]); return timers.length; };
const realTimeout = globalThis.setTimeout;
globalThis.setTimeout = (callback, delay, ...rest) => delay >= 500 ? (timers.push([callback, delay]), 0) : realTimeout(callback, delay, ...rest);
globalThis.fetch = async url => {
  if (String(url).includes("overview") && failing) throw new TypeError("down");
  const body = {"/specification": spec, "/visual-specification": visual, "/overview": current}[url];
  return {ok: body !== undefined, status: body ? 200 : 404, json: async () => structuredClone(body)};
};
const settle = () => new Promise(resolve => realTimeout(resolve, 30));
const tick = async () => { for (const [callback] of timers.slice()) await callback(); await settle(); };
const articles = () => { const found = []; const walk = node => { if (node.tag === "article") found.push(node); else node.children.forEach(walk); }; walk(query("#upgrades")); return found; };
const article = id => articles().find(node => node.textContent.includes(id));

await import(process.env.MODULE);
await settle();
await tick();

test("each objective shows four separate states without opening anything", () => {
  const text = article("ZED-9").visible;
  for (const part of ["ZED-9-Q", "First", "ZED-9-R", "Landed", "ZED-9-P", "extra", "Extra work", "Specification", "Development", "Verification",
    "Acceptance", "Registered", "Not registered", "Closed", "Active", "Not started", A.slice(0, 7), B.slice(0, 7), "Host verifier", "Owner", "GitHub main"]) {
    assert.ok(text.includes(part), `${part} is missing from: ${text}`);
  }
  for (const part of ["Latest trusted verdict: pass", "Working baseline", "Integrated", "No trusted verdict", "Not accepted"]) {
    assert.ok(text.includes(part), `${part} is missing`);
  }
});
test("missing evidence never reads as success", () => {
  const section = article("ZED-9").children.flatMap(function all(node) { return [node, ...node.children.flatMap(all)]; })
    .find(node => node.visible.includes("ZED-9-P") && !node.visible.includes("ZED-9-Q"));
  assert.ok(section, "The entry has its own element");
  assert.match(section.visible, /No trusted verdict/);
  assert.doesNotMatch(section.visible, /\bpass|passed|verified|Integrated|Working baseline/i);
});
test("the state line counts accepted objectives instead of guessing", () => {
  assert.ok(article("ZED-9").visible.includes("1 of 3 objectives integrated · 1 with a working baseline"));
});
test("agent activity is labelled as reported by the agent", () => {
  assert.match(article("ZED-9").visible, /Agent-reported\W+tool_start/);
});
test("resources and cumulative totals are visible", () => {
  const text = article("ZED-9").visible;
  for (const part of [/\$1\.25/, /\$0\.50/, /\$5\.91/, /2m 5s/, /30m 0s/, /\$4\.50/, /at least \W*62m 5s/i]) assert.match(text, part);
  assert.doesNotMatch(text, /missing|changed|incomplete|warning/i);
});
test("data is text, never markup", () => {
  assert.ok(article("ZED-9").textContent.includes("<b>Second</b>"));
});
test("new work, broken history and failures appear without a reload", async () => {
  current = structuredClone(overview);
  current.upgrades[0].objectives.push(entry("late", "Late work", {registered: false, development: "Authorized", authorizations: [{...grant, history: "changed"}]}));
  current.warnings = ["Damaged journal: lost/events.sqlite3"];
  current.upgrades[0].totals = {...totals, complete: false};
  current.upgrades.push({id: "NOPE-7", title: "Unplanned", registered: false, totals, objectives: [entry("NOPE-7", "Unplanned", {registered: false, development: "Authorized"})]});
  await tick();
  assert.ok(article("ZED-9").visible.includes("Late work"));
  assert.match(article("ZED-9").visible, /changed/i);
  assert.match(article("NOPE-7").visible, /Not registered/);
  assert.match(article("ZED-9").visible, /incomplete/i);
  assert.ok([...nodes.values()].map(node => node.visible).join(" ").includes("lost/events.sqlite3"), "Warnings are shown");
  assert.equal(articles().length, 3);
  await tick();
  assert.equal(articles().length, 3);
  assert.equal(article("ZED-9").visible.split("Late work").length, 2, "Nothing is duplicated");
  failing = true;
  await tick();
  assert.ok(article("ZED-9").visible.includes("Late work"));
  const page = [...nodes.values()].map(node => node.visible).join(" ");
  assert.match(page, /stale/i);
});
