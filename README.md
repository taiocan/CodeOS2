# CodeOS2

The universal completion rule lives in [DONE.md](DONE.md). The reservation project's contract and independent black-box checks live under [projects/reservations](projects/reservations). The public repository uses synthetic inputs.

## Local verification and dashboard

Use a trusted checkout of the baseline. Fetch the candidate object without checking it out. Run Docker and Python 3.13 or newer.

```sh
python3 -m codeos2.accept verify projects/reservations BASE_SHA CANDIDATE_SHA receipt.json
python3 -m unittest discover -s tests
python3 -m codeos2.dashboard
```

Open http://127.0.0.1:8767. From a separate terminal, `python3 -m codeos2.watch RUN_ID` records live GitHub job observations. Journals live under `.codeos2/`.

The upgrade register refreshes every two seconds from `/overview`. It combines `spec/project.json` with read-only `events.sqlite3` journals under `.codeos2/` (including archived journals in subdirectories). The latest `direction` authorization in each journal assigns that ledger to an upgrade or objective. The register separates development, trusted verification, owner acceptance, protected integration on main, and agent-reported activity. It also separates settled spend from open reservations and flags missing or changed ledger history and unavailable active time. Older journals without an authorization remain available in the pilot journal view but do not contribute to the register.

## GitHub bootstrap

The repository owner needs to establish the trusted initial main commit, install a repository-scoped GitHub App with Contents write, and configure the `promotion` environment for the exact `main` branch. Set `PROMOTION_APP_ID` and the `PROMOTION_APP_PRIVATE_KEY` environment secret. Set a main update ruleset with only the App as a bypass actor and a separate active ruleset blocking force pushes and deletion. Pin the authorized maintainer SSH signer in the project contract before enabling signed maintenance. Confirm the publisher identity cannot write main and a non-main run cannot access the environment before launching agent work.

Dispatch Independent acceptance on main with the project path and full candidate commit. The verify job exports only approved trees and runs the service and oracle in separate containers. The promotion job downloads the receipt from that workflow attempt and checks the exact commit, baseline, authority and results before a non-forced push. An empty maintainer signer setting fails closed for maintenance.

## CO2-001 guest and runner

Use a dedicated clean checkout of the independently accepted baseline. Obtain the Ubuntu 24.04 amd64 cloud image and verify its checksum against Canonical's signed manifest. Generate a dedicated SSH key and run:

```sh
scripts/setup-guest /absolute/path/to/ubuntu.img VERIFIED_SHA256 /absolute/path/to/pilot-key
```

Add an SSH alias with host `127.0.0.1`, port `2226`, user `pilot`, that key as `IdentityFile`, `IdentitiesOnly yes`, and the checkout's absolute `.codeos2/guest/known_hosts` as `UserKnownHostsFile`. Use strict host key checking. Check the restricted guest has no external or host-network access, no sudo and no provider or GitHub credentials. Check the pinned FreeHand version. For product work, seed the workspace from current protected main. Preserve `.codeos2` and the guest disk across interruption.

Set host-only `OPENAI_API_KEY`, `CODEOS2_MODEL`, `CODEOS2_OUTPUT_TOKEN_CAP`, and `CODEOS2_REQUEST_COST_CAP`. The standard maximum configurations are:

| Model | Output tokens | Request reservation (microdollars) | Body limit | Provider idle limit |
| --- | ---: | ---: | ---: | ---: |
| `gpt-5.4-mini-2026-03-17` | 8192 | 380000 | 1,000,000 bytes | 60 seconds |
| `gpt-6.2-sol` (text only) | 32768 | 1108448 | 256,000 bytes | 180 seconds |

The relay forces the Standard tier, reserves before each request, and reconciles verified final usage with a 10% regional margin, even if the guest disconnected. Unverifiable requests retain their full reservation. FreeHand uses medium effort and automatic compaction; bodies over the model limit get HTTP 413. The host can lower the defaults of 25,000,000 microdollars and 7,200 active seconds with `CODEOS2_BUDGET_CAP` and `CODEOS2_ACTIVE_SECONDS`; keep these values unchanged when resuming. The runner identifies QEMU by its pidfile lock and suspends it at the time cutoff and on exit. An unconfirmed stop remains chargeable. The owner confirms the prerequisites and writes the approved host `HEAD` to `.codeos2/live-approved-base`. Never copy the host key or approval file into the guest.

```sh
python3 -m codeos2.runner projects/reservations codeos2-pilot /home/pilot/workspace
python3 -m codeos2.runner projects/reservations codeos2-pilot /home/pilot/workspace --resume
```

The runner prints the dashboard URL and starts the read-only dashboard in a separate process if needed. The dashboard remains available after the runner exits. Start it beforehand from the same checkout with `python3 -m codeos2.dashboard`. It reads the existing SQLite journal and canonical specification. Resuming a pending hosted run reads its result before starting the private relay or using the model. Use `--resume` after interruption. If dispatch is ambiguous, inspect the hosted workflow for the exact candidate and baseline. Resume to recover the existing run once visible. If there is no authoritative run, stop and resolve the dispatch with the repository owner before proceeding.

### Local framework objectives

Pass a host directory whose `contract.json` specifies `mode: "framework"`, `intent`, `interface`, `checks`, `scope` (repository-relative files or directory prefixes ending in `/`), `verifier` (relative Bash script), and `rounds` (maximum feedback rounds after the first attempt; zero permits one attempt). Start on the approved `HEAD`, descended from protected main, with a fresh guest home and no guest-owned temporary files. The runner seeds only baseline history and requires a ledger without a wall expiry; it refuses an existing expiring ledger without changing it. It runs the trusted verifier as `bash VERIFIER offline CANDIDATE` with the guest suspended, then as `bash VERIFIER guest CANDIDATE` with the guest active. Neither mode has model access or the provider key. A pass leaves `candidates/CANDIDATE` locally; nothing is pushed or dispatched. A maintainer reviews and signs any framework commit submitted for standing acceptance.

### Standing framework acceptance

Dispatch the existing workflow in `framework` mode with `projects/reservations` and an exact, maintainer-signed commit whose only parent is current protected main. Review the complete diff before signing, including any changes to the specification, verifier, tests, workflow or promotion policy. Verification and promotion read the signer from the existing protected project contract. Framework mode cannot edit that contract, project products or project oracles. The one exception is registering a genuinely new project: a signed framework candidate whose every change lies in one `projects/<name>/` directory that is absent from main and which adds its `contract.json`. Afterwards that project changes only through product and signed maintenance acceptance; maintenance also covers its authoritative `intent.md`. Product mode cannot edit framework paths. The framework receipt binds the approved verifier and framework tests as well as the existing project authority, runtime, baseline and candidate. The workflow runs approved framework tests with candidate code isolated in Docker and keeps the complete approved reservation suite. Candidate tests and proposed workflow code do not establish acceptance authority for the same change.

Checks in `tests/staged/` are not part of the baseline's own test run. Framework acceptance applies them, in addition to `tests/`, to the next framework candidate, which activates them by moving them into `tests/`.

Hosted acceptance runs only the Python checks. The maintainer runs the rest before signing a framework commit that affects what they cover, and keeps their output with the review: `node --test tests/*.mjs` for the dashboard projection and page, and, with the isolated guest prepared, the guest checks `test_b1_guest_termination.py` and `test_c_engine.py` and the real QEMU suspension and migration check `qemu_check.py`. `test_b2_workflow.py` checks that the protected workflow puts the hosted operation identity in the run title and passes the cutoff to promotion. These four are kept on the maintainer host under `.codeos2/`, outside the repository and the agent's reach. A missing result is an open obligation, not a pass.

### Execution structure

Guest time is charged only by QEMU supervision in `codeos2/vm.py`, and hosted verification time only by `codeos2/hosted.py`. Apart from the ledger (`codeos2/budget.py`), which remains the only accounting authority, they are the only modules that write activity intervals. `hosted.py` owns each hosted operation: its identity binds the candidate, the baseline, the workflow at that baseline and the authorization with its cutoff. It saves and charges the operation before dispatching it at most once, never dispatches on recovery, charges the run until GitHub records its end, cancels it at the cutoff and does not accept a promotion that GitHub records after the cutoff. An unidentified run, an authorization incident or an unknown promotion time stays in the checkpoint and blocks further autonomous work until the owner reconciles it. Promotion itself starts only with at least 60 seconds left before the cutoff and is stopped after 30. `codeos2/runner.py` keeps two loops: the product path in `run()`, whose verification step is hosted, and the framework loop, whose step is the local verifier. Both record a trusted pass or fail for the exact candidate. Merging them was considered and deliberately not done: it would add no guarantee and would retire real-guest and recovery checks that bind the product path. `tests/test_boundaries.py` keeps lower modules independent of orchestration.

### Acceptance conditions for the one-time bootstrap

Current main cannot admit framework commits. In the owner-controlled protected GitHub Actions workflow outside this candidate's authority, pin current main, the exact reviewed bootstrap SHA and the external checks and invocation before verification. Require the candidate to be a direct child of the pinned baseline. Review the exact changes to admission, execution and credentials, including the initial public SSH allowed-signers entry. Challenge unsigned and wrong-signer changes, product attempts to alter authority, stale baselines, missing checks, changed check identities and substituted receipts. Verify the approved bootstrap checks against the candidate in a credential-free environment and retain their output from the protected workflow. Run the existing reservation oracle from the pinned baseline against the known reservations fixture `1c8d1408e94933315aaaef53994ac8f9b6a20963` to preserve product guarantees before reservations is on main. Keep that fixture separate from the bootstrap candidate. Once reservations is integrated, require the full reservation suite for standing framework changes.

The external workflow must produce evidence bound to the exact candidate, baseline and approved checks. Use its protected promotion job to validate that receipt and current main before the App's non-forced push. Recheck the integrated SHA. Keep signing keys, App credentials and provider credentials outside the candidate and pilot guest. A local review or test result cannot authorize promotion.

### Owner actions before bootstrap or live execution

1. Create a dedicated GitHub App with repository **Contents: Read and write**. Install it on this repository only. Set the **Independent promotion only** update ruleset bypass list to that App alone, with always-allow bypass. Keep the separate force-push and deletion ruleset active with no bypass.
2. In the repository's `promotion` environment, retain the exact `main` branch policy. Set `PROMOTION_APP_ID` as an environment variable and `PROMOTION_APP_PRIVATE_KEY` as an environment secret. Grant a separate publisher identity candidate-ref publication, Actions dispatch and artifact read access. Verify that publisher cannot advance `main` and that a non-main run cannot obtain promotion credentials.
3. Inspect the existing run in the Actions UI as owner for an account or runner scheduling notice. Repository Actions and the workflow are enabled, and the workflow requests GitHub-hosted Ubuntu. Correct a restriction only if GitHub identifies one. If the run still shows no jobs or reason, ask GitHub Support to investigate the run ID. Require successful hosted execution and downloadable evidence before promotion.
4. Identify the authorized maintainer SSH signer. In an owner-controlled protected GitHub Actions workflow outside candidate authority, pin the approved baseline, bootstrap checks and exact reviewed bootstrap candidate. Independently verify the candidate and required owner authorizations. Promote only that verified SHA with the dedicated App after validating its receipt and current baseline. Keep the bootstrap authorization and result linked to the hosted run.
5. On the integrated baseline, verify the standing admission path and hosted acceptance prerequisites and approve the model and conservative pricing bound. Then authorize the isolated live pilot for that exact baseline.

## Reusable framework objectives (CO2-002-B)

Run the objective command from the trusted maintainer checkout. The mechanism
uses protected `origin/main` as the baseline for candidate work. Keep the objective
directory, independent checks, and any reference implementation on the owner host.
Do not put reference code in the baseline or the candidate's reachable history.

Create `contract.json` and `checks/` in an owner-held directory, typically under the
repository's untracked `.codeos2/`. The location does not confer authority: candidate
changes under `.codeos2/` or the objective directory are forbidden regardless of scope.
For example, a test-only objective could declare:

```json
{
  "mode": "framework",
  "objective": "CO2-002-B",
  "intent": "Add a regression test for objective verification",
  "interface": "Keep the maintainer CLI unchanged",
  "checks": ["Regression cases pass"],
  "scope": ["tests/"],
  "rounds": 1,
  "guest_checks": {"omit": true, "justification": "Only regression tests are added"},
  "authorization": {
    "limit_usd": 2, "limit_seconds": 300,
    "model": "gpt-5.4-mini-2026-03-17", "previous": "archives/prior/events.sqlite3"
  }
}
```

Put independent Python `test_*.py` and/or Node `*.mjs` tests in `checks/`.
Guest checks run by default; omit them only with a justification and scope entries
that are explicit files or `tests/`. A scope entry ending in `/` permits changes
under that directory. Existing tests cannot be changed or removed.

```sh
objective=.codeos2/owner-objective
python3 -B -m codeos2.objective pin "$objective"
python3 -B -m codeos2.objective open "$objective"
python3 -B -m codeos2.objective boot "$objective"
python3 -B -m codeos2.objective clear "$objective"
python3 -B -m codeos2.objective run "$objective"
# After interruption, use the same authorization and checkpoint:
python3 -B -m codeos2.objective run "$objective" --resume
# To verify a candidate by hand, make its full commit available in Git first:
python3 -B -m codeos2.objective verify "$objective" offline "$candidate"
python3 -B -m codeos2.objective verify "$objective" guest "$candidate"
python3 -B -m codeos2.objective close "$objective"
```

`pin` covers the contract, checks, and every file in the installed `codeos2`
package running the command. An open authorization cannot be repinned, and its
steps refuse to proceed if any of those files or the recorded manifest change.
`open` fetches protected main and records the pin digest, caps, and totals from
`authorization.previous`, relative to the maintainer checkout's `.codeos2/`.
Keep each closed ledger unchanged. For a later authorization, preserve the closed
`checkout/.codeos2/events.sqlite3` under the maintainer checkout's `.codeos2/`
archive and reference that file in `previous`. The live objective dashboard reads
the dedicated checkout's journal; use `CODEOS2_PORT` if another journal's dashboard
already occupies the default port.

Use the restricted guest and strict `codeos2-pilot` SSH alias described above,
with the dedicated private key at `.codeos2/ubuntu/pilot-key`. `boot` leaves the
reachable guest suspended; `clear` is for a dirty guest and writes a verified
`guest-before.tar` before deleting the selected material. Neither operation renews
any allowance. Use the same guest and checkout when resuming. `run` is the only
step that needs `OPENAI_API_KEY`.

Verification uses Docker with digest-pinned Python and Node images fixed in the
protected code. Guest verification also needs host `socat`. Protected test
definitions are read from the commit recorded at opening. Logs are under
`evidence/<candidate SHA>/`; run feedback does not include independent check output.
A valid guest omission records its justification without waking the guest.

### Preparation measurement

The first offline fixture (`tests/test_objective.py`) took **0.40 seconds** on a
local fixture remote with synthesized inputs: 0.17 seconds to write the contract
and one check and pin them, and 0.23 seconds to open. It uses two owner-authored
files, one generated pin manifest, and **zero per-objective executable scripts**.
CO2-002-A used owner-held copies of transition and verifier scripts in addition
to the objective inputs; that script preparation is eliminated. Its host-held
scripts and historical timing are not in this checkout, so this is an artifact
comparison, not a measured wall-clock speedup over CO2-002-A. The fixture timing
excludes authoring time, infrastructure setup, and live runner activity.
