# Autonomous Verified Engineering — System Definition and Pilot

## 1. Mission

Deliver independently verified software with substantially less engineering effort while maintaining human understanding, control and long-term maintainability.

Build and demonstrate a minimal, high-performance AI software development framework inspired by FreeHand.

Maximize correctly delivered product value per unit of human attention, elapsed time and total economic cost.

**Freedom in execution. Rigor in acceptance. Discipline in complexity.**

Always strive to make everything as simple as possible, but not simpler.

Do not recreate CodeOS or develop another comprehensive governance framework.

## 2. Foundational Principles

- **Intent:** Define what must be achieved, not how intelligence must achieve it.
- **Autonomy:** Maximize agent freedom within authorized boundaries.
- **Verification:** Establish correctness through executable evidence wherever possible.
- **Authority:** Only trusted, current evidence and authorized decisions establish acceptance.
- **Observability:** Make development progress, performance and uncertainty continuously visible.
- **Simplicity:** Minimize total complexity without compromising essential guarantees.
- **Learning:** Continuously strengthen verification, improve knowledge and eliminate unnecessary complexity.

These principles apply to the framework itself and every project developed using it.

### Permanent objectives

Three permanent objectives, defined with their essential capabilities in `spec/project.json`: **Understand** (persistent intent, standardized engineering transparency), **Deliver** (productive autonomous delivery), **Evolve** (atomic architecture, localized changes, decreasing maintenance effort). Understanding precedes delivery. They and their capabilities remain continuously visible in the dashboard and available to engineering agents. Upgrades are temporary and serve them. Preserve established Trust guarantees.

**Cumulative Engineering Intelligence** is a strategic direction under Evolve, not active development: turn engineering experience into reusable, model-independent knowledge under the owner's control, so that it measurably improves future outcomes. Models and providers stay replaceable; proprietary experience, evaluation and learning stay under owner control.

## 3. Architecture

Three architectural layers, two feedback loops and one acceptance boundary.

### Layer 1 — Direction

Human-controlled engineering knowledge:

- Product intent and requirements.
- Critical invariants.
- Architecture and constraints.
- Observable acceptance conditions.

Maintain each authoritative fact once. Scale documentation to actual complexity, uncertainty and risk.

Define the destination, not the implementation process.

### Layer 2 — Intelligence

Autonomous problem-solving through:

- **Model:** capable, interchangeable reasoning models.
- **Environment:** general-purpose tools, accessible engineering knowledge and isolated execution.
- **Memory:** agent-managed working context and persistent engineering knowledge.

Let agents determine their own strategy, decomposition, tool usage, implementation, testing, coordination and repair.

Externally control permissions, resource budgets, approved product meaning and material architectural constraints.

**Inner feedback loop:** observe → reason → act → verify → adapt.

Use FreeHand as the preferred experimental execution harness. Pin the evaluated version. Do not reimplement it. Keep models and execution harnesses replaceable.

### Layer 3 — Trust

One independent acceptance boundary:

- Protected executable verification.
- Current evidence bound to the exact candidate and applicable requirements.
- Risk-based independent review where executable verification is insufficient.
- Authorization checks for consequential changes.

**Accept:** integrate the verified candidate.

**Reject:** return actionable evidence for autonomous repair or human escalation.

The implementation agent cannot unilaterally weaken acceptance conditions, fabricate authoritative evidence or authorize integration.

Prefer established Git and protected CI infrastructure over a custom acceptance engine.

### Outer feedback loop

Observed failures → stronger verification → better knowledge → reduced complexity.

Convert escaped defects into reproducible regression protection. Retain useful engineering knowledge. Eliminate mechanisms whose costs exceed their demonstrated benefits.

### Contract-defined architecture

Preserve the engineering chain: intent, contract, architecture and interfaces, implementation, independent evidence. Project, upgrade, task and session are views of authoritative information, not separate governance systems. Restore persistent intent from the protected specification whenever engineering context is reconstructed.

Apply atomic architecture to CodeOS2 and every downstream project. Organize modules by responsibility. Define each significant module through its intent, contract, interface, implementation and verification. Use existing artifacts wherever sufficient. Commands request actions, queries return authoritative information and events convey established facts. Producers own authoritative meaning and consumers use those interfaces and published facts directly. Prefer direct interfaces unless events provide material value.

Keep canonical specifications identifiable and separate from implementation. Protect the shared visual architecture and derive dashboard views from specifications and authoritative facts. Dependency inspection discovers impact. Reusing evidence requires mechanically established isolation and unchanged relevant inputs, followed by successful shadow comparison and measured economic benefit before activation.

## 4. Universal Definition of Done

The framework shall apply a universal Definition of Done to every project and every independently deliverable development element, including features, fixes, components, integrations, architectural changes and infrastructure.

The definition applies throughout the product lifecycle, not only during the framework pilot.

### Completion conditions

Every development element must have:

- A defined intended outcome.
- Applicable requirements, invariants and constraints.
- Observable acceptance conditions established before implementation.

Reuse existing specifications and acceptance conditions wherever applicable. Add only what is necessary to define successful completion unambiguously.

A development element is DONE only when:

- Its intended outcome is delivered and demonstrated.
- Applicable mandatory acceptance conditions and critical invariants are satisfied.
- Relevant functional, integration, regression, security and architectural checks pass.
- Authoritative verification applies to the exact candidate and applicable approved requirements.
- Required independent review and human authorization are complete.
- Affected engineering knowledge remains accurate.
- No unresolved material defect or missing mandatory evidence remains.
- The solution is as simple as possible without compromising its requirements or maintainability.
- The verified result is integrated into the authoritative project baseline where integration is applicable.

### Completion authority

Prefer executable acceptance conditions. Where correctness cannot be adequately established mechanically, require explicit evidence and appropriate judgment.

The implementation agent cannot unilaterally weaken acceptance conditions or declare unsupported completion.

Stopping, exhausting a budget, producing an implementation, passing self-verification or requesting human assistance does not constitute DONE.

Local development commits and intermediate outputs are permissible before completion.

An integrated product increment must satisfy its own acceptance conditions; completion of its constituent elements alone is insufficient.

The trusted acceptance boundary establishes completion. The dashboard reports it.

Apply the Definition of Done proportionately to the scope and risk of the development element. Do not introduce mandatory documentation, reviews or lifecycle stages where existing evidence is sufficient.

## 5. Verification Engineering

Derive verification from intended behavior, not existing implementation.

Select the smallest sufficient combination of:

- Real end-to-end product journeys.
- Unit and integration tests.
- Property-based and negative tests.
- Regression, differential and mutation tests.
- Security, architecture and performance checks.
- Focused independent semantic review.

Prefer real execution over simulated success. Challenge plausible incorrect implementations, not merely expected behavior.

When repairing a defect, identify the violated guarantee, inspect materially relevant paths, repair confirmed defects and verify the affected guarantee.

Separate agent self-verification from authoritative acceptance verification.

Protect authoritative checks, execution environments and evidence from unauthorized modification. Untrusted candidate execution must not compromise the verification boundary.

Failed, missing or outdated mandatory evidence prevents acceptance.

Bound unsuccessful repair attempts by resource budgets. Escalate unresolved blockers without declaring success.

### Human Visual Acceptance

**A consequential user-facing visual change is accepted only by explicit human visual approval of the exact verified candidate.**

- Establish the intended user experience and its observable acceptance conditions before implementation.
- Implement and verify with actual browser rendering. Render candidates inside the verification boundary.
- Present before and after screenshots under equivalent rendering conditions, and the rendered candidate for direct inspection where practical.
- Record the approval through the existing acceptance mechanism, bound to the exact candidate. A later change that materially affects the approved presentation invalidates it.
- Automated checks, screenshot comparisons and AI visual assessments support the human decision but do not replace it.

Layout measurements are acceptance conditions of the specific interface, not universal requirements.

## 6. Integrated Real-Time Dashboard

The dashboard is a primary framework capability available to every project developed with it. Implement observability from the first pilot execution.

Use the three-layer reference architecture as the primary visual representation. Display active execution, feedback loops and acceptance outcomes.

### Direction

- Permanent objectives and their capabilities, current project objectives and development elements.
- Intended outcomes and applicable acceptance conditions.
- Constraints and unresolved human decisions.

### Intelligence

- Active agents, models and workspaces.
- Current activities and execution status.
- Agent-reported strategy and progress, where available.
- Tool activity, verification attempts and repair loops.
- Elapsed time, resource consumption and blockers.

### Trust

- Current candidate identity.
- Required verification and actual results.
- Independent review findings.
- Evidence currency.
- Definition of Done satisfaction for each development element.
- Acceptance, rejection or escalation status.

### Continuous improvement

- Detected defects and recurring failure mechanisms.
- Regression protection added.
- Development performance and harness-induced failures.

### Performance indicators

| Indicator | Measurement |
|---|---|
| Delivery | Verified and accepted development elements and product increments |
| Time | Elapsed time per accepted outcome |
| Human effort | Intervention time and decisions |
| Cost | Tokens, API cost and execution resources |
| Quality | Verification failures and escaped defects |
| Rework | Repair attempts and repeated findings |
| Reliability | Harness failures, interruptions and recovery |

### Dashboard principles

- Clearly distinguish activity, implementation, verification and acceptance. These are observations, not prescribed lifecycle stages.
- Reuse WorkFlowLive capabilities wherever this reduces effort.
- Prefer existing execution telemetry, Git state and CI results. Add minimal adapters only where necessary.
- Stream events in real time. Retain sufficient history for replay and reconnection.
- Collect independently of browser availability.
- Separate agent-reported information from independently established facts.
- Derive status from authoritative sources rather than maintaining duplicate workflow state.
- Explicitly display unavailable, stale or uncertain information.
- Never fabricate completion percentages, costs or verification results.
- Measure dashboard accuracy, completeness and update latency.
- Keep the dashboard observational. It must not become another workflow authority.

The user must continuously understand what is happening, what has been achieved, what remains incomplete or blocked and how efficiently development is progressing without inspecting agent terminals.

## 7. Non-Negotiable Guarantees

| Guarantee | Requirement |
|---|---|
| Authority | No unauthorized changes to approved meaning, constraints or acceptance conditions. |
| Correctness | Accepted outputs have sufficient evidence of conformance to applicable requirements. |
| Completion integrity | No development element is declared DONE without satisfying its applicable Definition of Done. |
| Trust | Acceptance evidence is independently controlled, current, reproducible and auditable. |
| Isolation | Concurrent or untrusted execution cannot compromise authoritative state. |
| Recoverability | Interrupted or failed work can resume, repair or escalate without false acceptance. |
| Observability | Actual progress, performance, failures and uncertainty remain visible. |

## 8. Universal Simplicity Principle

**Always strive to make everything as simple as possible, but not simpler.**

Apply this principle to the framework and every product developed with it, including requirements, architecture, implementation, interfaces, data models, verification, documentation, coordination, infrastructure, dashboard and user experience.

- Eliminate before adding.
- Reuse before building.
- Derive before recording.
- Consolidate before duplicating.
- Prefer direct solutions over unnecessary abstractions.
- Prefer general capabilities over specialized mechanisms.
- Introduce complexity only when justified by actual requirements, observed failures or consequential risks.
- Remove complexity when its justification no longer holds.

Never simplify away essential correctness, security, authority, verification, recoverability or observability.

Treat complexity as a recurring economic cost.

Do not introduce mandatory lifecycle stages, DBA equivalents, custom policy engines, redundant evidence stores, mandatory agent roles or speculative orchestration.

Simplification is continuous engineering behavior, not a separate workflow stage, approval gate or documentation obligation.

### Complexity containment

- **Outcomes, not mechanisms.** Prescribe outcomes and guarantees; let engineering choose mechanisms.
- **Subtractive review.** Before the owner approves a consequential proposal, an independent agent context challenges it concisely: necessity, alignment with the permanent objectives, materially simpler alternatives, removable scope and expected value. Prefer eliminating problems over introducing mechanisms to manage them. The review is advisory; the owner decides.
- **Bounded investment.** Each framework improvement has a limited total investment, including its corrective work. When it is exhausted, stop or reduce scope; never compromise required guarantees. Stop expanding an upgrade once its outcome is achieved and its guarantees are established.
- **One delivery at a time.** Do not make improvements to implementation mechanisms prerequisites for product value when a proven alternative exists. Defer infrastructure until a demonstrated operational need justifies it.

These are applied through the existing specification, authorization, review and dashboard; no complexity-management subsystem, review artifact or gate.

### Minimum Sufficient Complexity

A permanent, cross-cutting architectural requirement of CodeOS2 and of every engineering execution it performs:

**Treat every additional mechanism as a liability until its contribution to required system properties or engineering economics is demonstrated.**

- **Comparative engineering.** For a consequential decision, compare selectively, wherever it gives the most value at the least cost (specification, architecture, implementation or verification), an existing solution, the direct solution, radical simplification and an atomic alternative with locality of change. Judge them against the same required outcome, preserved guarantees and total lifecycle effort; select the simplest sufficient one rather than accumulate mechanisms. Do not routinely build multiple complete implementations. Keep concise evidence of the comparison with the change it belongs to.
- State whether an architectural claim is a mechanically verified invariant, enforced by a check that fails when it is violated, or a qualitative judgment. Do not present a judgment as an invariant.
- This requirement adds no governance subsystem, mandatory review artifact, compliance score or lifecycle gate.

## 9. Pilot

The pilot (CO2-001) is accepted. Its scope, challenges and acceptance criteria remain in the protected history. Do not modify CodeOS or existing production projects.

## 10. Execution Mandate

Implement autonomously within the approved scope and resource budget.

Build reusable framework capabilities, not pilot-specific shortcuts.

Choose the simplest suitable technologies. Reuse before building. Do not prescribe unnecessary intermediate stages.

Prioritize delivered product value over architectural completeness.

Escalate only consequential ambiguities, authority conflicts, resource constraints or unresolved blockers.

Conclude with a working demonstration, measured results, remaining risks and the smallest justified next improvement.

Do not optimize the harness for its own sake.

**Optimize the capability to continuously deliver verified software.**