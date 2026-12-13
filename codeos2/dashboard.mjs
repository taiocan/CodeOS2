const elapsed = value => Number.isFinite(value)
  ? `${Math.floor(value / 60)}m ${Math.floor(value % 60)}s` : "Unavailable";
const portfolioElapsed = value => Number.isFinite(value) && value >= 3600
  ? `${Math.floor(value / 3600)}h ${elapsed(value % 3600)}` : elapsed(value);
const repoLink = url => typeof url === "string" && /^https:\/\/github\.com\/[\w.-]+\/[\w.-]+$/.test(url);

function element(tag, text, className) {
  const node = document.createElement(tag);
  if (text !== undefined) node.textContent = text;
  if (className) node.className = className;
  return node;
}
function link(text, href) {
  const node = element("a", text);
  node.href = href;
  return node;
}
function expandable(title) {
  const details = element("details");
  details.append(element("summary", title));
  return details;
}
function facts(values) {
  const list = element("dl", undefined, "summary");
  for (const [label, value] of values) {
    const item = element("div");
    const description = element("dd");
    if (typeof value === "string") description.textContent = value;
    else description.append(value);
    item.append(element("dt", label), description);
    list.append(item);
  }
  return list;
}
const dollars = new Intl.NumberFormat("en-US", {
  style: "currency", currency: "USD", minimumFractionDigits: 3, maximumFractionDigits: 6,
});
const cost = value => Number.isFinite(value) ? dollars.format(value) : "Unavailable";

function resources({spent_usd, reserved_usd, active_seconds}, {spendPartial, activePartial} = {}) {
  return [["Spend", (spendPartial && Number.isFinite(spent_usd) ? "at least " : "") + cost(spent_usd)],
    ["Reserved cost", cost(reserved_usd)],
    ["Active time", (activePartial && Number.isFinite(active_seconds) ? "at least " : "") + elapsed(active_seconds)]];
}

function overLimit(record) {
  return [[record.spent_usd, record.limit_usd], [record.active_seconds, record.limit_seconds]]
    .some(([used, limit]) => Number.isFinite(used) && Number.isFinite(limit) && used > limit);
}

function evidence(label, {candidate, source}, repository) {
  const value = element("span", label);
  if (candidate) {
    const short = candidate.slice(0, 12);
    const detail = element("small");
    if (repository && /^[0-9a-f]{40}$/.test(candidate)) {
      detail.append(link(short, repository + "/commit/" + candidate), ` · ${source}`);
    } else detail.textContent = `${short} · ${source}`;
    value.append(detail);
  }
  return value;
}

const entryKind = (entry, upgradeId) => entry.kind ??
  (!entry.registered ? "unregistered" : entry.id === upgradeId ? "upgrade" : "objective");

function list(items) {
  const node = element("ul");
  for (const item of items) node.append(element("li", item));
  return node;
}

function relativeFile(path) {
  // Browsers also normalize percent-encoded dot segments and strip tabs and newlines.
  return path && !/[\\\t\r\n]/.test(path) && !/^(?:\/|[a-z][a-z\d+.-]*:)/i.test(path.trimStart()) &&
    !/(?:^|\/)(?:\.|%2e){2}(?:[/?#]|$)/i.test(path.trimEnd());
}

function blobLink(repository, revision, path, text) {
  if (!repository || typeof path !== "string") return null;
  const encoded = path.split("/").map(encodeURIComponent).join("/");
  if (!relativeFile(encoded)) return null;
  return link(text, `${repository}/blob/${revision ?? "main"}/${encoded}`);
}

function referenceValue(entry, key, repository, revision = entry[`${key}_revision`]) {
  if (!(key in entry)) return "—";
  const path = entry[key];
  if (entry.missing_references?.includes(path)) return "missing";
  return blobLink(repository, revision, path, revision ? revision.slice(0, 7) : "main") ?? path;
}

function renderProductRequirements(target, requirements, repository) {
  const summary = element("summary", "Product requirements");
  if (!requirements.length) {
    target.replaceChildren(summary, element("p", "No product requirements"));
    return;
  }
  const items = element("ul");
  for (const {id, statement, links = []} of requirements) {
    const item = element("li", `${id} · ${statement}`);
    for (const path of links) {
      item.append(" · ", repository && relativeFile(path) ? link(path, repository + "/blob/main/" + path) : path);
    }
    items.append(item);
  }
  target.replaceChildren(summary, items);
}

function remaining(records) {
  const open = records.filter(record => record.state === "open");
  const left = (used, limit) => open.every(r => Number.isFinite(r[used]) && Number.isFinite(r[limit]))
    ? open.reduce((sum, r) => sum + r[limit] - r[used], 0) : null;
  return `Remaining investment: ${cost(left("spent_usd", "limit_usd"))} · ${elapsed(left("active_seconds", "limit_seconds"))}`;
}

function renderHighlights(data, {foundation, permanent, current, decisions}, sortedUpgrades) {
  const principles = (data.principles ?? []).map(({title, statement}) => {
    const card = element("section", undefined, "card");
    card.append(element("h2", title), element("p", statement));
    return card;
  });
  foundation?.replaceChildren(...(data.mission != null ? [element("p", data.mission, "mission")] : []), ...principles);
  const cards = (data.objectives ?? []).map(({id, title, statement, direction}) => {
    const card = element("section", undefined, "card");
    const associated = sortedUpgrades.filter(upgrade => upgrade.core_capabilities?.includes(id));
    card.append(element("h2", title), element("p", statement));
    if (associated.length) card.append(list(associated.map(({id, title}) => `${id} · ${title}`)));
    else if (direction != null) card.append(element("p", direction, "muted"));
    return card;
  });
  permanent?.replaceChildren(...(cards.length ? cards : [element("p", "Permanent objectives unavailable")]));
  const active = data.upgrades.flatMap(({objectives}) => objectives
    .filter(entry => entry.authorizations.some(record => record.state === "open"))
    .map(({id, title, outcome, acceptance_conditions: conditions, authorizations}) => {
      const section = element("div");
      section.append(element("h3", `${id} · ${title}`));
      if (outcome != null) section.append(element("p", outcome));
      if (conditions?.length) section.append(element("h4", "Success conditions"), list(conditions));
      section.append(element("p", remaining(authorizations), "muted"));
      return section;
    }));
  const outstanding = data.upgrades.flatMap(({attention}) => (attention ?? [])
    .map(({entry, reason}) => element("p", `${entry} · ${reason}`, "attention")));
  current?.replaceChildren(element("h2", "Current objective"),
    ...(active.length ? active : [element("p", "No active objective", "muted")]));
  decisions?.replaceChildren(element("h2", "Outstanding decisions"),
    ...(outstanding.length ? outstanding : [element("p", "No outstanding decisions", "muted")]));
}

function renderContract(contract) {
  if (!contract) return element("p", "Contract unavailable");
  const section = element("div");
  section.append(element("p", `Contract · ${contract.path}`));
  for (const [key, title] of [["intent", "Intent"], ["scope", "Scope"], ["checks", "Checks"]]) {
    if (!(key in contract)) continue;
    const value = contract[key];
    const items = (Array.isArray(value) ? value : [value])
      .map(item => typeof item === "string" ? item : JSON.stringify(item));
    section.append(element("strong", title), list(items));
  }
  return section;
}

const tableHeaders = ["Specification", "Development", "Verification", "Acceptance", "Resources"];

function renderEntry(entry, kind, open, repository) {
  const row = element("tr");
  row.dataset.entry = entry.id;
  const {verification, acceptance} = entry;
  const kindLabel = {objective: "Objective", upgrade: "Upgrade-level", unregistered: "Unregistered"}[kind];
  const registration = entry.registered ? "Registered" : "Not registered";
  const acceptanceLabel = {none: "Not accepted", integrated: "Integrated", "working baseline": "Working baseline"};
  const specification = element("th");
  specification.setAttribute("scope", "row");
  specification.append(element("strong", `${entry.id} · ${entry.title}`),
    element("small", `${registration} · ${kindLabel}`));
  const development = element("td", entry.development);
  development.append(element("small", `Agent-reported: ${entry.agent?.activity ?? "Unavailable"}`));
  const verified = element("td");
  verified.append(evidence(verification.verdict === "none" ? "No trusted verdict" :
    `Latest trusted verdict: ${verification.verdict}`, verification, repository));
  const accepted = element("td");
  accepted.append(evidence(acceptanceLabel[acceptance.state], acceptance, repository));

  const contractRevision = acceptance.state === "integrated" && typeof acceptance.candidate === "string" &&
    /^[0-9a-f]{40}$/.test(acceptance.candidate) ? acceptance.candidate : entry.contract_revision;
  if (kind === "objective") {
    for (const [label, value] of [["EDC", referenceValue(entry, "contract", repository, contractRevision)],
      ["Architecture", referenceValue(entry, "architecture", repository)]]) {
      const line = element("small");
      line.append(`${label}: `, value);
      specification.append(line);
    }
  }
  const ledger = element("td");
  const details = expandable("Authorization records and verification evidence");
  details.open = open;
  for (const [field, label] of [["outcome", "Outcome"], ["scope", "Scope"],
    ["acceptance_conditions", "Success conditions"], ["constraints", "Preserved guarantees"],
    ["contrasting", "Contrasting outcomes"]]) {
    if (!(field in entry)) continue;
    const value = entry[field];
    details.append(element("strong", label), list(Array.isArray(value) ? value : [value]));
  }
  if ("contract" in entry) {
    const paths = Array.isArray(entry.contract) ? entry.contract : [entry.contract];
    const contract = element("p");
    contract.append(element("strong", "Approved contract"));
    for (const [index, path] of paths.entries()) {
      const reference = entry.missing_references?.includes(entry.contract) ? null
        : blobLink(repository, contractRevision, path, path);
      contract.append(index ? ", " : " ", reference ?? path);
    }
    details.append(contract);
  }
  // The overview exposes entry-level verification, not a verdict per authorization.
  details.append(typeof verification.evidence === "string" && /^https?:\/\/[^\s]+$/i.test(verification.evidence)
    ? link("Entry verification evidence", verification.evidence) : element("p", "No verification evidence link."));
  for (const [index, authorization] of entry.authorizations.entries()) {
    const verification = authorization.purpose === "verification";
    const label = `Authorization ${index + 1}${verification ? " · Verification" : ""}`;
    const record = element("div", undefined, "record");
    if (verification || entry.authorizations.length > 1) record.append(element("small", label));
    const [[, spend], [, reserved], [, active]] = resources(authorization);
    record.append(element("div", `Spend ${spend} · limit ${cost(authorization.limit_usd)}`),
      element("div", `Reserved cost ${reserved}`),
      element("div", `Active time ${active} · limit ${elapsed(authorization.limit_seconds)}`));
    if (["missing", "changed"].includes(authorization.history)) {
      record.append(element("div", `Warning: authorization history ${authorization.history}.`, "attention"));
    }
    if (authorization.state === "closed" && overLimit(authorization)) {
      record.append(element("div", "Exceeded its authorized limits", "attention"));
    }
    ledger.append(record);
    const disclosure = element("section", undefined, "record");
    disclosure.append(element("p", `${label} · ${authorization.state} · ${authorization.journal}`),
      renderContract(authorization.contract));
    details.append(disclosure);
  }
  if (!entry.authorizations.length) ledger.append(element("small", "No authorization records"));
  specification.append(details);
  row.append(specification, development, verified, accepted, ledger);
  return row;
}

function portfolioStatus(upgrade, records, active) {
  if (active) return "Active";
  if (upgrade.disposition === "retired") return "Retired";
  if (upgrade.disposition === "superseded") return `Superseded by ${upgrade.superseded_by}`;
  if (upgrade.disposition === "deferred") return "Deferred";
  if (upgrade.acceptance === "accepted") return "Accepted";
  if (records.length || upgrade.objectives.some(({verification}) => ["pass", "fail", "inconclusive"].includes(verification.verdict))) {
    return "Inactive";
  }
  return upgrade.registered ? "Planned" : "Unregistered";
}

function investment(upgrade, records) {
  const {totals} = upgrade;
  const spendPartial = records.some(record => !Number.isFinite(record.spent_usd));
  const activePartial = !totals.active_complete;
  return {
    spend: {partial: spendPartial, value: !spendPartial || records.some(r => Number.isFinite(r.spent_usd)) ? totals.spent_usd : null},
    time: {partial: activePartial, value: !activePartial || records.some(r => Number.isFinite(r.active_seconds)) ? totals.active_seconds : null},
  };
}

function measured({value, partial}, format) {
  return (partial && Number.isFinite(value) ? "at least " : "") + format(value);
}

function aggregate(measurements) {
  const known = measurements.filter(({value}) => Number.isFinite(value));
  return {
    value: known.length || !measurements.length ? known.reduce((sum, {value}) => sum + value, 0) : null,
    partial: measurements.some(({partial}) => partial),
  };
}

function column(row, label, className) {
  const cell = element("th", label, className);
  cell.setAttribute("scope", "col");
  row.append(cell);
}

function upgradeView(id) {
  const group = element("tbody");
  const row = element("tr");
  row.dataset.upgrade = id;
  const name = element("th");
  name.setAttribute("scope", "row");
  const toggle = element("button", undefined, "upgrade-toggle");
  toggle.type = "button";
  const detail = element("tr", undefined, "upgrade-detail");
  const detailCell = element("td");
  detail.id = `upgrade-detail-${id}`;
  toggle.setAttribute("aria-controls", detail.id);
  detail.append(detailCell);
  let expanded = false;
  const syncDetail = () => {
    detail.hidden = row.hidden || !expanded;
    toggle.setAttribute("aria-expanded", String(expanded));
  };
  const setOpen = open => {
    expanded = open;
    syncDetail();
  };
  toggle.addEventListener("click", () => setOpen(!expanded));
  name.append(toggle);
  row.append(name);
  group.append(row, detail);

  const article = element("article");
  const heading = element("div");
  const content = element("div");
  const scroll = element("div", undefined, "table-scroll");
  scroll.setAttribute("tabindex", "0");
  scroll.setAttribute("aria-label", `${id} entries`);
  const table = element("table");
  const head = element("thead");
  const headings = element("tr");
  for (const label of tableHeaders) column(headings, label);
  head.append(headings);
  const matrix = element("tbody");
  table.append(head, matrix);
  scroll.append(table);
  const accounting = element("div");
  article.append(heading, content, scroll, accounting);
  detailCell.append(article);
  return {group, row, toggle, detailCell, heading, content, matrix, accounting, setOpen, syncDetail};
}

function reference(upgrade, key, label, repository) {
  if (!(key in upgrade)) return element("p", `${label}: not defined`);
  const path = upgrade[key];
  const node = element("p");
  if (upgrade.missing_references?.includes(path)) {
    node.append(`${label}: `, element("span", `${path} · missing`, "attention"));
  } else {
    node.append(blobLink(repository, upgrade[`${key}_revision`], path, label) ?? label, `: ${path}`);
  }
  return node;
}

function renderUpgrade(view, upgrade, capabilities, repository) {
  const {id, title, objectives, totals, attention = []} = upgrade;
  const records = objectives.flatMap(entry => entry.authorizations);
  const active = records.some(record => record.state === "open");
  const status = portfolioStatus(upgrade, records, active);
  const named = objectives.filter(entry => entryKind(entry, id) === "objective");
  const integrated = named.filter(entry => entry.acceptance.state === "integrated").length;
  const baselines = named.filter(entry => entry.acceptance.state === "working baseline").length;
  const notIntegrated = named.filter(entry => entry.registered && entry.acceptance.state === "none").length;
  const markers = [];
  if (objectives.some(entry => entry.verification.verdict === "fail")) markers.push("failed verification");
  if (status === "Accepted" && notIntegrated) markers.push(`${notIntegrated} not integrated`);
  const associations = capabilities.map(({id}) => upgrade.core_capabilities === undefined ? "?" :
    upgrade.core_capabilities.includes(id) ? "✓" : "·");
  const {spend, time} = investment(upgrade, records);
  const statusCell = element("td", status);
  for (const reason of [...markers, ...attention.map(({reason}) => reason)]) {
    statusCell.append(element("small", reason, "attention"));
  }
  const label = `${id} · ${title}`;
  view.toggle.textContent = label;
  for (const cell of Array.from(view.row.children).slice(1)) cell.remove();
  const referenceCells = ["edc", "architecture"].map(key => {
    const cell = element("td");
    cell.append(referenceValue(upgrade, key, repository));
    return cell;
  });
  view.row.append(...associations.map(mark => element("td", mark, "association")), statusCell,
    element("td", records.length ? measured(spend, cost) : "—"),
    element("td", records.length ? measured(time, portfolioElapsed) : "—"), element("td", "Not assessed"), ...referenceCells);
  view.detailCell.setAttribute("colspan", String(capabilities.length + 7));
  if (view.active !== active) view.setOpen(active);
  view.active = active;
  view.searchable = [id, title, ...objectives.flatMap(entry => [entry.id, entry.title])].join(" ").toLowerCase();

  const {heading, content, matrix, accounting} = view;
  const detailStatus = status === "Inactive" || status === "Unregistered"
    ? `Specification: ${upgrade.registered ? "Registered" : "Not registered"}` : status;
  const statusLine = [detailStatus, ...markers].join(" · ");
  heading.replaceChildren(element("h3", label), element("p", statusLine, "muted"));
  if (upgrade.outcome != null) heading.append(element("p", upgrade.outcome));
  content.replaceChildren(element("p", `${integrated} of ${named.length} objectives integrated · ${baselines} with a working baseline`));
  for (const {entry, reason} of attention) {
    content.append(element("p", `Attention: ${entry} · ${reason}`, "attention"));
  }
  if ("edc" in upgrade) content.append(reference(upgrade, "edc", "EDC", repository));
  content.append(reference(upgrade, "architecture", "Architecture", repository));
  for (const [field, label] of [["constraints", "Constraints"], ["edc_revisions", "EDC revisions"],
    ["depends_on", "Depends on"], ["superseded_by", "Superseded by"]]) {
    if (!(field in upgrade)) continue;
    const value = upgrade[field];
    if (Array.isArray(value) && value.length) content.append(element("strong", label), list(value));
    else content.append(element("p", `${label}: ${Array.isArray(value) ? "—" : value}`));
  }
  // Keep entry disclosures open while the overview refreshes.
  const open = new Set(Array.from(matrix.children)
    .filter(row => Array.from(row.children[0].children).at(-1).open).map(row => row.dataset.entry));
  matrix.replaceChildren(...objectives.map(entry => renderEntry(entry, entryKind(entry, id), open.has(entry.id), repository)));
  accounting.replaceChildren(element("h4", `Cumulative totals${totals.complete ? "" : " · incomplete"}`),
    facts(resources({...totals, spent_usd: spend.value, active_seconds: time.value},
      {spendPartial: spend.partial, activePartial: time.partial})));
  return {status, associations, ...(records.length ? {spend, time} : {})};
}

export function startOverview(register, search, status, connection, warnings, read, requirements, highlights = {}) {
  const views = new Map();
  const summary = element("p", undefined, "muted");
  const scroll = element("div", undefined, "table-scroll");
  scroll.setAttribute("tabindex", "0");
  scroll.setAttribute("aria-label", "Portfolio matrix");
  const table = element("table", undefined, "portfolio");
  table.setAttribute("aria-label", "Engineering portfolio");
  const head = element("thead");
  const foot = element("tfoot");
  scroll.append(table);
  const legend = element("div", undefined, "muted");
  register.replaceChildren(summary, scroll, legend);
  let polling = false;
  const filter = () => {
    const query = search.value.trim().toLowerCase();
    let matches = false;
    for (const {row, searchable, syncDetail} of views.values()) {
      row.hidden = !searchable.includes(query);
      syncDetail();
      matches ||= !row.hidden;
    }
    status.textContent = matches ? "" : "No matching upgrades.";
  };
  search.addEventListener("input", filter);

  const refresh = async () => {
    if (polling) return;
    polling = true;
    try {
      const data = await read("/overview");
      const repository = repoLink(data.repository) ? data.repository : null;
      const upgrades = data.upgrades.slice().sort((a, b) => a.id < b.id ? -1 : a.id > b.id ? 1 : 0);
      renderHighlights(data, highlights, upgrades);
      if (highlights.productRequirements) {
        renderProductRequirements(highlights.productRequirements, data.product_requirements ?? [], repository);
      }
      const capabilities = (data.objectives ?? []).map(({id, title}) => ({id, title,
        label: title.replace(/^\d+\. /, "").trim().split(/\s+/).map(word => word[0]).join("").toUpperCase()}));
      const header = element("tr");
      column(header, "Upgrade");
      for (const {label} of capabilities) column(header, label, "association");
      for (const label of ["Status", "Cost", "Agent time", "Semantic fidelity", "EDC", "Architecture"]) column(header, label);
      head.replaceChildren(header);
      legend.replaceChildren(element("p", capabilities.map(({label, title}) => `${label}: ${title}`).join(" · ")),
        element("p", "✓ intended contribution (not proof of achievement) · · none · ? not assessed"));

      const ids = new Set(upgrades.map(({id}) => id));
      for (const id of views.keys()) if (!ids.has(id)) views.delete(id);
      const rows = upgrades.map(upgrade => {
        if (!views.has(upgrade.id)) views.set(upgrade.id, upgradeView(upgrade.id));
        return renderUpgrade(views.get(upgrade.id), upgrade, capabilities, repository);
      });
      const withRecords = rows.filter(({spend}) => spend);
      const spend = aggregate(withRecords.map(({spend}) => spend));
      const totalSpend = measured(spend, cost);
      const totalTime = measured(aggregate(withRecords.map(({time}) => time)), portfolioElapsed);
      const accepted = rows.filter(({status}) => status === "Accepted").length;
      const registered = upgrades.filter(upgrade => upgrade.registered).length;
      const recordedSpend = measured({...spend, value: spend.value ?? 0}, cost);
      summary.textContent = `${registered} registered · ${accepted} accepted · ${recordedSpend} recorded`;
      const totals = element("tr");
      const totalLabel = element("th", "Totals");
      totalLabel.setAttribute("scope", "row");
      totals.append(totalLabel, ...capabilities.map((_, index) => element("td",
        String(rows.filter(({associations}) => associations[index] === "✓").length), "association")),
        element("td"), element("td", totalSpend), element("td", totalTime), element("td"), element("td"), element("td"));
      foot.replaceChildren(totals);
      const sections = [head, ...upgrades.map(({id}) => views.get(id).group), foot];
      if (sections.length !== table.children.length || sections.some((node, index) => node !== table.children[index])) {
        table.replaceChildren(...sections);
      }
      warnings.replaceChildren(...data.warnings.map(warning => element("li", warning)));
      requirements?.replaceChildren(...(data.requirements ?? []).map(({heading, statement}) => {
        const item = element("li");
        item.append(element("strong", heading));
        if (statement != null) item.append(element("p", statement));
        return item;
      }));
      filter();
      connection.textContent = "";
    } catch {
      connection.textContent = "Overview unavailable · data may be stale";
    } finally {
      polling = false;
    }
  };
  refresh();
  setInterval(refresh, 2000);
  return filter;
}

if (typeof document !== "undefined") {
  const read = async url => {
    const response = await fetch(url);
    if (!response.ok) throw new Error(`Unavailable: ${url}`);
    return response.json();
  };
  const find = selector => document.querySelector(selector);
  startOverview(find("#upgrades"), find("#upgrade-search"), find("#upgrade-status"),
    find("#overview-status"), find("#overview-warnings"), read, find("#requirements"), {
      foundation: find("#foundation"), permanent: find("#objectives"), current: find("#current"), decisions: find("#decisions"),
      productRequirements: find("#product-requirements"),
    });
}
