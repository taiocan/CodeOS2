import test from "node:test";
import assert from "node:assert/strict";
import {project} from "../codeos2/dashboard.mjs";

const candidate = "a".repeat(40);
const start = {ts: 100, layer: "intelligence", status: "FreeHand running", deadline: 7300,
  model_entry: "vscode", resume: false};
const hosts = {ts: 120, layer: "trust", source: "Host admission", status: "Rejected before hosted verification"};
const verify = {ts: 130, layer: "trust", source: "GitHub Actions", status: "Independently verified", candidate};
const integrate = {ts: 135, layer: "trust", source: "GitHub main", status: "Integrated", candidate};

test("host rejection cannot establish an independent verification outcome", () => {
  const view = project([start, hosts], "CO2-001", 129);
  assert.equal(view.verification, "No evidence");
  assert.match(view.timeline[1].label, /Host admission/);
});
test("integrated product freezes execution time without accepting the upgrade", () => {
  const events = [start, verify, integrate];
  const view = project(events, "CO2-001", 900);
  assert.equal(view.elapsed, 35);
  assert.equal(project(events, "CO2-001", 1800).elapsed, 35);
  assert.equal(view.status, "In progress");
  assert.equal(view.verification, "Passed");
  assert.equal(view.integration, candidate);
});
test("whole-upgrade acceptance requires trusted integration of the same verified candidate", () => {
  const completion = {...integrate, scope: "upgrade", upgrade: "CO2-001"};
  assert.equal(project([start, verify, completion], "CO2-001", 140).status, "Accepted");
  assert.notEqual(project([start, verify, {...completion, candidate: "b".repeat(40)}], "CO2-001", 140).status, "Accepted");
});
test("unreconciled reservations stay separate from completed usage", () => {
  const events = [
    start,
    {source: "budget relay", status: "active model request", request_id: "one", reservation_usd: .38, charged_usd: .38, remaining_usd: 24.62},
    {source: "budget relay", status: "Model usage reconciled", request_id: "one", actual_usd: .02, charged_usd: .02, remaining_usd: 24.98},
    {source: "budget relay", status: "active model request", request_id: "two", reservation_usd: .38, charged_usd: .4, remaining_usd: 24.6},
  ];
  const view = project(events, "CO2-001", 140);
  assert.equal(view.reconciled, .02);
  assert.equal(view.reserved, .38);
  assert.equal(view.remaining, 24.6);
  assert.equal(view.requests, 2);
});
test("historical ledger remains readable without per-request identifiers", () => {
  const view = project([
    start,
    {source: "budget relay", status: "active model request", charged_usd: .38, remaining_usd: 24.62},
    {source: "budget relay", status: "Model usage reconciled", charged_usd: .05, remaining_usd: 24.95},
    verify, integrate,
  ], "CO2-001", 140);
  assert.equal(view.reconciled, .05);
  assert.equal(view.reserved, 0);
});

test("a later pilot execution on a new baseline has its own duration", () => {
  const events = [
    {layer: "direction", ts: 99, baseline: "first", intent: "Pilot"},
    start, verify, integrate,
    {layer: "direction", ts: 209, baseline: "second", intent: "Repair"},
    {...start, ts: 210, resume: true},
    {...verify, ts: 220}, {...integrate, ts: 225},
  ];
  assert.equal(project(events, "CO2-001", 600).elapsed, 15);
});

test("repair clears the blocker and preserves history and feedback", () => {
  const events = [
    {layer: "direction", ts: 99, baseline: "first", intent: "Pilot"},
    start,
    {source: "budget relay", status: "active model request", charged_usd: .38, remaining_usd: 24.62},
    {source: "budget relay", status: "Model usage reconciled", charged_usd: .05, remaining_usd: 24.95},
    {layer: "intelligence", ts: 115, status: "NOT DONE", blocker: "CalledProcessError"},
    {layer: "direction", ts: 120, baseline: "second", intent: "Repair"},
    {layer: "trust", ts: 121, source: "GitHub Actions", status: "Rejected by hosted verification",
      run_id: "42", failures: "approved/journey"},
    {...start, ts: 122, resume: true},
    {source: "budget relay", status: "active model request", charged_usd: .43, remaining_usd: 24.57},
    {source: "budget relay", status: "Model usage reconciled", charged_usd: .07, remaining_usd: 24.93},
    verify, integrate,
  ];
  const view = project(events, "CO2-001", 900);
  assert.equal(view.blocker, undefined);
  assert.ok(view.timeline.some(x => x.event.blocker === "CalledProcessError"));
  assert.equal(view.timeline.find(x => x.feedback).feedback.run_id, "42");
  assert.equal(view.elapsed, 13);
  assert.equal(view.pilotElapsed, 35);
  assert.equal(view.executionExpenditure.toFixed(3), "0.020");
  assert.equal(view.reconciled, .07);
});
