const labels = new Map([
  ["FreeHand running", "FreeHand started or resumed"],
  ["Rejected before hosted verification", "Host admission rejected the candidate"],
  ["Candidate creation stopped", "Host could not create the candidate"],
  ["Path repair admitted for independent verification", "Host admitted the candidate"],
  ["Implemented candidate", "Host admitted the candidate"],
  ["Resuming existing hosted verification", "Resumed the existing hosted run"],
  ["Rejected by hosted verification", "Independent verification rejected the candidate"],
  ["Independently verified", "Independent verification passed"],
  ["Integrated", "Exact candidate integrated on main"],
  ["Framework candidate independently verified", "Framework candidate independently verified"],
  ["Framework candidate integrated", "Framework candidate integrated"],
  ["NOT DONE", "Execution stopped before acceptance"],
  ["Execution interrupted", "Execution interrupted"],
]);

export function project(events, upgrade, now) {
  const view = {status: "Planned", execution: "Not started", verification: "No evidence",
    integration: "No integrated increment", timeline: [], events, requests: 0};
  const reservations = new Map();
  let firstStart, deadline, stopped, used, available, legacyOpen = 0, legacyKnown = 0;
  let newBaseline = false, pilotStart, executionSpend, rejection;
  let observedBudget = false, explicitActual = 0, vscodeStart = false, terminalResume = false;
  for (const e of events) {
    if (e.layer === "direction" && e.intent) {
      if (view.direction?.baseline && view.direction.baseline !== e.baseline) newBaseline = true;
      view.direction = e;
    }
    if (e.status === "FreeHand running" && e.layer === "intelligence") {
      if (newBaseline || firstStart === undefined) {
        firstStart = e.ts;
        executionSpend = legacyOpen === 0 ? legacyKnown + explicitActual : undefined;
        view.verification = "No evidence";
        view.candidate = undefined;
        newBaseline = false;
      }
      pilotStart ??= Number.isFinite(e.deadline) ? e.deadline - 7200 : e.ts;
      view.blocker = undefined;
      deadline = e.deadline;
      stopped = undefined;
      view.execution = "Active · FreeHand";
      if (view.status !== "Accepted") view.status = "In progress";
      view.repairs = e.repair_attempts;
      vscodeStart ||= e.model_entry === "vscode" && e.resume === false;
      terminalResume ||= e.model_entry === "terminal" && e.resume === true;
    }
    if (e.source === "budget relay" && Number.isFinite(e.charged_usd)) {
      observedBudget = true;
      used = e.charged_usd;
      available = e.remaining_usd;
      if (e.status === "active model request") {
        view.requests++;
        if (e.request_id && Number.isFinite(e.reservation_usd)) reservations.set(e.request_id, e.reservation_usd);
        else legacyOpen++;
      }
      if (e.status === "Model usage reconciled") {
        if (e.request_id && reservations.delete(e.request_id)) explicitActual += e.actual_usd;
        else if (!e.request_id && legacyOpen > 0) legacyOpen--;
        if (!e.request_id && legacyOpen === 0) legacyKnown = used;
      }
    }
    if (e.layer === "trust" && ["Implemented candidate", "Independently verified", "Integrated"].includes(e.status)
        && /^[a-f0-9]{40}$/.test(e.candidate)) view.candidate = e.candidate;
    if (e.layer === "trust" && e.status === "Implemented candidate") {
      view.execution = "Active · hosted acceptance";
      view.verification = "Awaiting independent verification";
    }
    if (e.source === "GitHub Actions" && e.layer === "trust") {
      if (e.status === "Independently verified") {
        view.verification = "Passed";
        view.verifiedCandidate = e.candidate;
        view.evidence = e.evidence;
      } else if (e.status === "Rejected by hosted verification" || /(?:^|, )verify failure(?:,|$)/.test(e.jobs || "")) {
        view.verification = "Rejected";
        if (e.status === "Rejected by hosted verification") rejection = e;
      } else if (e.status === "in_progress" && view.verification !== "Passed") {
        view.verification = "Running";
      }
    }
    if (e.layer === "trust" && e.status === "Integrated" && e.source === "GitHub main") {
      view.integration = e.candidate;
      view.blocker = undefined;
      view.execution = "Completed · integrated";
      stopped = e.ts;
      if (e.scope === "upgrade" && e.upgrade === upgrade && e.candidate === view.verifiedCandidate) {
        view.status = "Accepted";
      }
    }
    if (e.layer === "intelligence" && ["NOT DONE", "Execution interrupted"].includes(e.status)) {
      if (firstStart !== undefined) stopped = e.ts;
      view.execution = e.status === "NOT DONE" ? "Stopped · incomplete" : "Interrupted";
      if (view.status !== "Accepted") view.status = "Blocked";
      view.blocker = e.blocker;
    }
    let label = labels.get(e.status);
    const feedback = e.status === "FreeHand running" ? rejection : undefined;
    if (feedback) {
      label = "FreeHand started with hosted rejection feedback";
      rejection = undefined;
    }
    const previous = view.timeline.at(-1);
    if (label && (previous?.label !== label || previous.event.candidate !== e.candidate)) {
      view.timeline.push({label, event: e, feedback});
    }
  }
  if (firstStart !== undefined) {
    const end = stopped ?? now;
    view.executionEnded = stopped !== undefined;
    const finished = Math.min(end, deadline ?? end);
    view.elapsed = Math.max(0, finished - firstStart);
    view.pilotElapsed = Math.max(0, finished - pilotStart);
    view.timeRemaining = Number.isFinite(deadline) ? Math.max(0, deadline - end) : undefined;
    if (stopped === undefined && view.timeRemaining === 0) view.execution = "Deadline elapsed";
  }
  if (observedBudget) {
    view.reconciled = legacyKnown + explicitActual;
    if (executionSpend !== undefined) view.executionExpenditure = Math.max(0, view.reconciled - executionSpend);
    view.reserved = legacyOpen === 0 ? [...reservations.values()].reduce((sum, amount) => sum + amount, 0) : undefined;
    view.remaining = view.reserved === undefined ? available : Math.max(0, used + available - view.reconciled - view.reserved);
  }
  view.capabilities = [
    vscodeStart && terminalResume ? "VS Code start and terminal resume observed" : "Cross-interface demonstration pending",
    view.requests ? "Model relay and ledger observed" : "Evidence pending",
    view.integration !== "No integrated increment" ? "Exact-SHA integration recorded" : "Integration evidence pending",
    "Canonical specification and journal available",
  ];
  view.earlier = view.timeline.splice(0, Math.max(0, view.timeline.length - 12));
  return view;
}

const money = value => Number.isFinite(value) ? `$${value.toFixed(3)}` : "Unavailable";
const elapsed = value => Number.isFinite(value)
  ? `${Math.floor(value / 60)}m ${Math.floor(value % 60)}s` : "Unavailable";
const runLink = url => typeof url === "string" && /^https:\/\/github\.com\/[\w.-]+\/[\w.-]+\/actions\/runs\/\d+$/.test(url);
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
function renderPilot(spec, visual, panel) {
  const upgrade = spec.upgrades.find(upgrade => upgrade.id === spec.pilot_upgrade);
  if (!upgrade) return;
  const connection = document.querySelector("#connection");
  const events = new Map();
  const state = element("p", "Planned", "muted");
  const capabilities = expandable("Core capabilities");
  const list = element("ul", undefined, "capabilities");
  const outcomes = upgrade.capabilities.map(capability => {
    const row = element("li");
    const result = element("span", "Planned", "muted");
    row.append(element("span", capability + " · "), result);
    list.append(row);
    return result;
  });
  capabilities.append(list);
  const development = expandable("Development and evidence");
  const factsNode = element("div");
  const layers = element("div", undefined, "layers");
  const layerFacts = new Map();
  for (const definition of visual.layers) {
    const layer = element("section", undefined, "layer");
    const current = element("p", "", "muted");
    layer.append(element("h3", definition.title), element("p", definition.description), current);
    layers.append(layer);
    if (definition.outcomes) {
      const outcomes = element("ul");
      for (const outcome of definition.outcomes) outcomes.append(element("li", outcome));
      layer.append(outcomes);
    }
    layerFacts.set(definition.id, current);
  }
  const feedback = element("ul", undefined, "feedback");
  for (const loop of visual.loops) {
    feedback.append(element("li", `${loop.title} · ${loop.steps.join(" → ")} ↺`));
  }
  const references = element("p");
  references.append(link("Project specification", "/specification"), " · ",
    link("Visual specification", "/visual-specification"));
  for (const path of spec.direction) {
    if (["charter.md", "DONE.md"].includes(path)) references.append(" · ", link(path, "/documents/" + path));
  }
  const context = element("p");
  const timeline = element("ol", undefined, "timeline");
  const history = expandable("Earlier timeline entries");
  const earlier = element("ol", undefined, "timeline");
  history.append(earlier);
  const raw = expandable("Raw journal events");
  const payload = element("pre");
  raw.append(payload);
  development.open = true;
  development.append(factsNode, layers, feedback, references, context, element("h3", "Execution timeline"), timeline, history, raw);
  panel.append(element("summary", `Pilot view · ${upgrade.id}`), connection, state, element("p", upgrade.outcome), capabilities, development);
  panel.dataset.searchable = [upgrade.id, upgrade.title, upgrade.outcome, ...upgrade.capabilities].join(" ").toLowerCase();
  panel.hidden = false;

  let lastCount = -1;
  const update = () => {
    const relevant = [...events.values()].filter(event => !event.upgrade || event.upgrade === upgrade.id);
    const view = project(relevant, upgrade.id, Date.now() / 1000);
    state.textContent = view.status;
    outcomes.forEach((value, index) => {
      value.textContent = view.capabilities[index] ?? "Evidence pending";
    });
    factsNode.replaceChildren(facts([
      ["Execution", view.execution], ["Independent verification", view.verification], ["Upgrade acceptance", view.status],
      ["Execution elapsed", elapsed(view.elapsed)], ["Pilot elapsed", elapsed(view.pilotElapsed)],
      ["Execution reconciled expenditure", money(view.executionExpenditure)],
      ["Pilot reconciled expenditure", money(view.reconciled)], ["Pilot reserved cost", money(view.reserved)],
      ["Pilot model budget remaining", money(view.remaining)],
      [view.executionEnded ? "Pilot time remaining at execution end" : "Pilot time remaining", elapsed(view.timeRemaining)],
      ["Pilot model requests", String(view.requests)],
    ]));
    if (relevant.length === lastCount) return;
    lastCount = relevant.length;
    layerFacts.get("direction").textContent = view.direction
      ? `${view.direction.intent} Mandatory checks: ${view.direction.checks}.` : "Approved direction is linked below.";
    layerFacts.get("intelligence").textContent = [view.execution, view.blocker].filter(Boolean).join(" · ");
    layerFacts.get("trust").textContent = view.integration === "No integrated increment"
      ? view.integration : `Integrated increment ${view.integration.slice(0, 12)}`;
    context.replaceChildren();
    if (view.candidate && repoLink(spec.repository)) context.append(link("Candidate " + view.candidate.slice(0, 12), spec.repository + "/commit/" + view.candidate));
    if (runLink(view.evidence)) context.append(context.childNodes.length ? " · " : "", link("Independent verification evidence", view.evidence));
    const addRows = (target, entries) => {
      target.replaceChildren();
      for (const {label, event, feedback} of entries) {
        const row = element("li");
        const time = element("time", new Date(event.ts * 1000).toLocaleTimeString());
        time.dateTime = new Date(event.ts * 1000).toISOString();
        row.append(time, " · ", label);
        const reason = event.reason || event.failures || event.blocker || feedback?.failures;
        if (reason) row.append(" · ", reason);
        if (/^[a-f0-9]{40}$/.test(event.candidate) && repoLink(spec.repository)) {
          row.append(" · ", link(event.candidate.slice(0, 12), spec.repository + "/commit/" + event.candidate));
        }
        const runId = feedback?.run_id || event.run_id;
        if (runLink(event.evidence)) row.append(" · ", link("Evidence", event.evidence));
        else if (repoLink(spec.repository) && /^\d+$/.test(runId)) {
          row.append(" · ", link("Evidence", spec.repository + "/actions/runs/" + runId));
        }
        target.append(row);
      }
    };
    addRows(timeline, view.timeline);
    addRows(earlier, view.earlier);
    history.hidden = !view.earlier.length;
    if (!timeline.childNodes.length) timeline.append(element("li", "No execution recorded."));
    if (raw.open) payload.textContent = JSON.stringify(relevant, null, 2);
  };
  raw.addEventListener("toggle", () => {
    if (raw.open) payload.textContent = JSON.stringify([...events.values()].filter(e => !e.upgrade || e.upgrade === upgrade.id), null, 2);
    else payload.textContent = "";
  });
  let frame = null;
  const stream = new EventSource("/events");
  stream.onopen = () => connection.textContent = "Journal connected";
  stream.onerror = () => connection.textContent = "Journal disconnected · evidence may be stale";
  stream.onmessage = ({lastEventId, data}) => {
    if (events.has(lastEventId)) return;
    events.set(lastEventId, JSON.parse(data));
    if (frame === null) frame = requestAnimationFrame(() => { frame = null; update(); });
  };
  update();
  setInterval(update, 1000);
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

function renderHighlights(data, {foundation, permanent, current, decisions}) {
  const principles = (data.principles ?? []).map(({title, statement}) => {
    const card = element("section", undefined, "card");
    card.append(element("h2", title), element("p", statement));
    return card;
  });
  foundation?.replaceChildren(...(data.mission != null ? [element("p", data.mission, "mission")] : []), ...principles);
  const cards = (data.objectives ?? []).map(({title, statement, capabilities, direction}) => {
    const card = element("section", undefined, "card");
    card.append(element("h2", title), element("p", statement), list(capabilities));
    if (direction != null) card.append(element("p", direction, "muted"));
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
    const ref = acceptance.state === "integrated" && typeof acceptance.candidate === "string" &&
      /^[0-9a-f]{40}$/.test(acceptance.candidate) ? acceptance.candidate : "main";
    const paths = Array.isArray(entry.contract) ? entry.contract : [entry.contract];
    const contract = element("p");
    contract.append(element("strong", "Approved contract"));
    for (const [index, path] of paths.entries()) {
      contract.append(index ? ", " : " ",
        repository && typeof path === "string" && relativeFile(path) ? link(path, `${repository}/blob/${ref}/${path}`) : path);
    }
    details.append(contract);
  }
  // The overview exposes entry-level verification, not a verdict per authorization.
  details.append(typeof verification.evidence === "string" && /^https?:\/\/[^\s]+$/i.test(verification.evidence)
    ? link("Entry verification evidence", verification.evidence) : element("p", "No verification evidence link."));
  for (const [index, authorization] of entry.authorizations.entries()) {
    const label = `Authorization ${index + 1}`;
    const record = element("div", undefined, "record");
    if (entry.authorizations.length > 1) record.append(element("small", label));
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

export function startOverview(register, search, status, connection, warnings, pilot, read, requirements, highlights = {}) {
  const articles = new Map();
  // Accepted, inactive and planned upgrades stay complete, one click away, below the active ones.
  const group = element("details");
  const groupSummary = element("summary");
  const others = element("div");
  group.append(groupSummary, others);
  let polling = false;
  const filter = () => {
    const query = search.value.trim().toLowerCase();
    const pilotMatches = (pilot.dataset.searchable ?? "").includes(query);
    for (const [id, {article, searchable}] of articles) {
      article.hidden = !searchable.includes(query) && !(id === pilot.dataset.upgrade && pilotMatches);
    }
    status.textContent = [...articles.values()].some(({article}) => !article.hidden) ? "" : "No matching upgrades.";
  };
  search.addEventListener("input", filter);

  const refresh = async () => {
    if (polling) return;
    polling = true;
    try {
      const data = await read("/overview");
      const repository = repoLink(data.repository) ? data.repository : null;
      renderHighlights(data, highlights);
      if (highlights.productRequirements) {
        renderProductRequirements(highlights.productRequirements, data.product_requirements ?? [], repository);
      }
      const ids = new Set(data.upgrades.map(({id}) => id));
      for (const [id, {article}] of articles) {
        if (!ids.has(id)) {
          article.remove();
          articles.delete(id);
        }
      }
      const othersList = [];
      for (const upgrade of data.upgrades) {
        const {id, title, registered, objectives, totals} = upgrade;
        if (!articles.has(id)) {
          const article = element("article");
          const heading = element("div");
          const content = element("div");
          const scroll = element("div", undefined, "table-scroll");
          scroll.setAttribute("tabindex", "0");
          scroll.setAttribute("aria-label", `${id} entries`);
          const table = element("table");
          const head = element("thead");
          const headings = element("tr");
          for (const label of tableHeaders) {
            const cell = element("th", label);
            cell.setAttribute("scope", "col");
            headings.append(cell);
          }
          head.append(headings);
          const matrix = element("tbody");
          table.append(head, matrix);
          scroll.append(table);
          const accounting = element("div");
          article.append(heading, content, scroll, accounting);
          articles.set(id, {article, heading, content, matrix, accounting});
        }
        const view = articles.get(id);
        const {article, heading, content, matrix, accounting} = view;
        view.searchable = [id, title, ...objectives.flatMap(entry => [entry.id, entry.title])].join(" ").toLowerCase();
        const named = objectives.filter(entry => entryKind(entry, id) === "objective");
        const integrated = named.filter(entry => entry.acceptance.state === "integrated").length;
        const baselines = named.filter(entry => entry.acceptance.state === "working baseline").length;
        const records = objectives.flatMap(entry => entry.authorizations);
        heading.replaceChildren(element("h3", `${id} · ${title}`),
          element("p", upgrade.acceptance === "accepted" ? "Accepted" :
            records.some(record => record.state === "open") ? "Active" :
            !records.length && registered ? "Planned" :
            `Specification: ${registered ? "Registered" : "Not registered"}`, "muted"));
        if (upgrade.outcome != null) heading.append(element("p", upgrade.outcome));
        content.replaceChildren(element("p", `${integrated} of ${named.length} objectives integrated · ${baselines} with a working baseline`));
        for (const {entry, reason} of upgrade.attention ?? []) {
          content.append(element("p", `Attention: ${entry} · ${reason}`, "attention"));
        }
        // The overview refreshes while the owner is reading an entry's details.
        const open = new Set(Array.from(matrix.children)
          .filter(row => row.children[0].children[2].open).map(row => row.dataset.entry));
        matrix.replaceChildren(...objectives.map(entry => renderEntry(entry, entryKind(entry, id), open.has(entry.id), repository)));
        const spendPartial = records.some(record => !Number.isFinite(record.spent_usd));
        const spendKnown = !spendPartial || records.some(record => Number.isFinite(record.spent_usd));
        const activeKnown = totals.active_complete || records.some(record => Number.isFinite(record.active_seconds));
        accounting.replaceChildren(element("h4", `Cumulative totals${totals.complete ? "" : " · incomplete"}`),
          facts(resources({...totals, spent_usd: spendKnown ? totals.spent_usd : null,
            active_seconds: activeKnown ? totals.active_seconds : null},
          {spendPartial, activePartial: !totals.active_complete})));
        const active = records.some(record => record.state === "open");
        (active ? register : others).append(article);
        if (!active) othersList.push(`${id} · ${upgrade.acceptance === "accepted" ? "Accepted" : records.length ? "Inactive" : "Planned"}`);
      }
      groupSummary.textContent = `Other upgrades: ${othersList.join(", ")}`;
      group.hidden = !othersList.length;
      register.append(group);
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
  const pilot = find("#pilot");
  const filterUpgrades = startOverview(find("#upgrades"), find("#upgrade-search"), find("#upgrade-status"),
    find("#overview-status"), find("#overview-warnings"), pilot, read, find("#requirements"), {
      foundation: find("#foundation"), permanent: find("#objectives"), current: find("#current"), decisions: find("#decisions"),
      productRequirements: find("#product-requirements"),
    });
  Promise.all([read("/specification"), read("/visual-specification")])
    .then(([spec, visual]) => {
      pilot.dataset.upgrade = spec.pilot_upgrade;
      renderPilot(spec, visual, pilot);
      filterUpgrades();
    })
    .catch(() => find("#connection").textContent = "Protected specifications unavailable for the pilot view.");
}
