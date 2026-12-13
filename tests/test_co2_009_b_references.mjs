import test from "node:test";
import assert from "node:assert/strict";
const {startOverview} = await import(process.env.MODULE);

class Element {
  constructor(tag) { this.tag = tag; this.nodes = []; this.dataset = {}; this.attributes = {}; this.hidden = false; }
  get children() { return this.nodes.filter(node => node instanceof Element); }
  append(...nodes) { for (const node of nodes) { this.nodes.push(node); if (node instanceof Element) node.parent = this; } }
  replaceChildren(...nodes) { this.nodes = []; this.append(...nodes); }
  remove() { this.parent.nodes = this.parent.nodes.filter(node => node !== this); }
  addEventListener(event, callback) { this[event] = callback; }
  setAttribute(name, value) { this.attributes[name] = value; }
  set textContent(value) { this.nodes = [value]; }
  get textContent() { return this.nodes.map(node => node.textContent ?? node).join(""); }
}

const all = node => [node, ...node.children.flatMap(all)];
const anchors = node => all(node).filter(node => node.tag === "a");
const repository = "https://github.com/owner/repo";
const A = "0abcdef" + "a".repeat(33), B = "1234567" + "b".repeat(33);
const totals = {complete: true, active_complete: true, spent_usd: 0, active_seconds: 0};
const entry = (id, fields) => ({id, title: id, kind: "objective", registered: true,
  acceptance: {state: "none"}, verification: {verdict: "none"}, authorizations: [], ...fields});

async function withOverview(data, check) {
  const realSetInterval = globalThis.setInterval;
  const register = new Element("div"), search = new Element("input"), indicator = new Element("p");
  search.value = "";
  globalThis.document = {createElement: tag => new Element(tag)};
  globalThis.setInterval = () => 0;
  try {
    startOverview(register, search, new Element("p"), indicator, new Element("ul"), async () => data);
    await Promise.resolve();
    assert.equal(indicator.textContent, "");
    check(register);
  } finally {
    globalThis.setInterval = realSetInterval;
    delete globalThis.document;
  }
}

const expectLink = (node, ref, path) => {
  const [anchor] = anchors(node);
  assert.ok(anchor);
  assert.equal(anchor.href, `${repository}/blob/${ref}/${path}`);
  assert.equal(anchor.textContent, ref.slice(0, 7));
};

const data = {repository, warnings: [], upgrades: [
  {id: "CO2-1", totals, edc: "spec/edc.md", edc_revision: B, architecture: "spec/architecture.md",
    objectives: [
      entry("integrated", {contract: "spec/contract.md", contract_revision: B,
        acceptance: {state: "integrated", candidate: A, source: "GitHub main"},
        architecture: "spec/objective.md", architecture_revision: B}),
      entry("baseline", {contract: "spec/baseline.md", contract_revision: B,
        acceptance: {state: "working baseline", candidate: A, source: "Owner"}}),
      entry("invalid-candidate", {contract: "spec/fallback.md", contract_revision: B,
        acceptance: {state: "integrated", candidate: A.toUpperCase(), source: "GitHub main"}}),
      entry("unresolved", {contract: "spec/unresolved.md", architecture: "absent.md", missing_references: ["absent.md"]}),
    ]},
  {id: "CO2-2", totals, architecture: "/invalid", missing_references: ["/invalid"], objectives: []},
]};

test("matrix references are available with details collapsed", async () => {
  await withOverview(data, register => {
    const [first, second] = all(register).filter(node => node.dataset.upgrade);
    const [edc, architecture] = first.children.slice(-2);
    assert.ok(first.parent.children[1].hidden);
    assert.deepEqual(all(register).find(node => node.tag === "thead").children[0].children
      .slice(-2).map(node => node.textContent), ["EDC", "Architecture"]);
    assert.equal(first.parent.children[1].children[0].attributes.colspan, String(first.children.length));
    assert.equal(all(register).find(node => node.tag === "tfoot").children[0].children.length, first.children.length);
    expectLink(edc, B, "spec/edc.md");
    expectLink(architecture, "main", "spec/architecture.md");
    assert.deepEqual(second.children.slice(-2).map(node => node.textContent), ["—", "missing"]);
    assert.deepEqual(anchors(second), []);
  });
});

test("objective references are outside evidence details and preserve the integrated candidate", async () => {
  await withOverview(data, register => {
    const upgrade = all(register).find(node => node.dataset.upgrade === "CO2-1");
    upgrade.children[0].children[0].click();
    const specification = id => all(register).find(node => node.dataset.entry === id).children[0];
    const refs = id => specification(id).children.filter(node => node.tag !== "details").slice(-2);
    const [edc, architecture] = refs("integrated");
    expectLink(edc, A, "spec/contract.md");
    expectLink(architecture, B, "spec/objective.md");
    assert.ok(!specification("integrated").children.find(node => node.tag === "details").open);
    expectLink(refs("baseline")[0], B, "spec/baseline.md");
    expectLink(refs("invalid-candidate")[0], B, "spec/fallback.md");
    assert.equal(refs("baseline")[1].textContent, "Architecture: —");
    expectLink(refs("unresolved")[0], "main", "spec/unresolved.md");
    assert.equal(refs("unresolved")[1].textContent, "Architecture: missing");
    assert.deepEqual(anchors(refs("unresolved")[1]), []);
  });
});

test("a repository rejected by the product-requirement rule leaves valid paths as text", async () => {
  await withOverview({...data, repository: `${repository}/tree/main`}, register => {
    const upgrade = all(register).find(node => node.dataset.upgrade === "CO2-1");
    assert.deepEqual(upgrade.children.slice(-2).map(node => node.textContent), ["spec/edc.md", "spec/architecture.md"]);
    const objective = all(register).find(node => node.dataset.entry === "integrated");
    assert.match(objective.textContent, /EDC: spec\/contract\.md/);
    assert.deepEqual(anchors(register), []);
  });
});
