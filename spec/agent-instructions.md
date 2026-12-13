# CodeOS2 agent instructions

Apply the Strategic Foundation (`spec/strategic_foundation.md`). It is canonical: its mission, fundamental principles, core capabilities and engineering model govern every change; `spec/project.json` only shows them on the dashboard. Always make everything as simple as possible, but not simpler.

## Persistent intent
Turn consequential owner requests into: permanent product requirements, the current objective, its observable success conditions, its scope and the guarantees it keeps. Record approved permanent requirements in `spec/project.json` (`product_requirements`), independently of upgrades and sessions. Never assign engineering status by hand.

## Evidence-Driven Contracts (a working method, not a subsystem)
1. **Understand first.** State the smallest sufficient outcome, observable success conditions, scope and preserved guarantees. Existing protected tests stay unchanged and must pass. Challenge the change in one sentence; compare alternatives only where uncertainty is consequential.
2. **Check the checks before launch, in the real environment.** New checks fail on main, and only for the intended reason. In proportion to consequential uncertainty, use contrasting correct and incorrect examples, a throwaway satisfying change run with all protected suites, or a deliberately defective variant. For each check ask: "Could a valid implementation satisfying the approved contract fail this verification check?" Do not implement solutions twice. Use production runtimes; set limits from measured durations.
3. **Diagnose, then stop or continue.** Classify every failure as specification, verification, environment or implementation. Feed back only implementation defects. On a specification or verification defect, stop the objective; the preparer corrects it under recorded owner authority.

## Operational rules
- Python always with `-B` and `PYTHONDONTWRITEBYTECODE=1`; remove `codeos2/**/__pycache__` before `objective pin`.
- Charge guest time before waking a guest. Do not renew resources automatically.
- Set framework contracts to `"rounds": 0`. A repair round is authorized only after the failure is classified as an implementation defect.
- Consequential UI changes need real browser screenshots and the owner's visual acceptance.
- Never modify protected main directly; the owner signs integrations.
