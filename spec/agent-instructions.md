# CodeOS2 agent instructions

Apply the Strategic Foundation (`spec/strategic_foundation.md`). It is canonical: its mission, fundamental principles, core capabilities and engineering model govern every change; `spec/project.json` only shows them on the dashboard. Always make everything as simple as possible, but not simpler.

## Minimum sufficient engineering
Deliver the simplest sufficient solution. Justification is owed for adding material complexity or restrictions, not for omitting unjustified ones. Ground every material requirement, mechanism or verification restriction in authoritative product intent, an applicable constraint, an existing guarantee or a credible material failure mode in the supported product domain, and test it twice: **necessity** (what required behaviour or guarantee could fail without it?) and **permissiveness** (could a correct, conforming alternative be rejected by it?). Remove or relax what fails either test; keep every necessary obligation, including derived correctness, security, integrity and governance requirements. Preserve guarantees semantically, without restricting their representation, and judge artifacts by sufficiency, not size. By role: preparation minimizes specification, architecture and verification; challenge pursues over-engineering and false rejection as rigorously as insufficiency and false acceptance; implementation builds the simplest conforming solution without speculative abstractions or unrelated improvements; the supervisor never expands a contract through its own verification and corrects a genuine missing obligation only through the governed correction mechanism.

## Persistent intent
Turn consequential owner requests into: permanent product requirements, the current objective, its observable success conditions, its scope and the guarantees it keeps. Record approved permanent requirements in `spec/project.json` (`product_requirements`), independently of upgrades and sessions. Never assign engineering status by hand.

## Evidence-Driven Contracts (a working method, not a subsystem)
1. **Understand first.** State the smallest sufficient outcome, observable success conditions, scope and preserved guarantees. Existing protected tests stay unchanged and must pass. Challenge the change in one sentence; compare alternatives only where uncertainty is consequential.
2. **Check the checks before launch, in the real environment.** New checks fail on main, and only for the intended reason. In proportion to consequential uncertainty, use contrasting correct and incorrect examples, a throwaway satisfying change run with all protected suites, or a deliberately defective variant. Apply the permissiveness test to each check. Do not implement solutions twice. Use production runtimes; set limits from measured durations.
3. **Diagnose, then stop or continue.** Classify every failure as specification, verification, environment or implementation. Feed back only implementation defects. On a specification or verification defect, stop the objective; the preparer corrects it under recorded owner authority.

## Operational rules
- Python always with `-B` and `PYTHONDONTWRITEBYTECODE=1`; remove `codeos2/**/__pycache__` before `objective pin`.
- Charge guest time before waking a guest. Do not renew resources automatically.
- Set framework contracts to `"rounds": 0`. A repair round is authorized only after the failure is classified as an implementation defect.
- Consequential UI changes need real browser screenshots and the owner's visual acceptance.
- Never modify protected main directly; the owner signs integrations.
