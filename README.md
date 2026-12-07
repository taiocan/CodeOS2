# CodeOS2

The universal completion rule lives in [DONE.md](DONE.md). The reservation project's contract and independent black-box checks live under [projects/reservations](projects/reservations). The public repository uses synthetic inputs.

## Local verification and dashboard

Use a trusted checkout of the baseline. Fetch the candidate object without checking it out. Run Docker and Python 3.13 or newer.

```sh
python3 -m codeos2.accept verify projects/reservations BASE_SHA CANDIDATE_SHA receipt.json
python3 -m unittest discover -s tests
python3 -m codeos2.dashboard
```

Open http://127.0.0.1:8765. From a separate terminal, `python3 -m codeos2.watch RUN_ID` records live GitHub job observations. The journal lives under `.codeos2/`.

## GitHub bootstrap

The repository owner needs to establish the trusted initial main commit, install a repository-scoped GitHub App with Contents write, and configure the `promotion` environment for the exact `main` branch. Set `PROMOTION_APP_ID` and the `PROMOTION_APP_PRIVATE_KEY` environment secret. Set a main update ruleset with only the App as a bypass actor and a separate active ruleset blocking force pushes and deletion. Pin the authorized maintainer SSH signer in the project contract before enabling signed maintenance. Confirm the publisher identity cannot write main and a non-main run cannot access the environment before launching agent work.

Dispatch Independent acceptance on main with the project path and full candidate commit. The verify job exports only approved trees and runs the service and oracle in separate containers. The promotion job downloads the receipt from that workflow attempt and checks the exact commit, baseline, authority and results before a non-forced push. An empty maintainer signer setting fails closed for maintenance.

## FreeHand runner

Prepare an isolated VM with FreeHand 0.1.3 and a clone of the protected baseline. Give it only the synthetic workspace and a dedicated reverse SSH tunnel to the host relay on 127.0.0.1:8766. Configure its FreeHand OpenAI Responses base URL to that tunnel's /v1 endpoint. Keep provider and GitHub credentials on the host.

On the host, start the dashboard, then run `python3 -m codeos2.relay MODEL OUTPUT_TOKEN_CAP REQUEST_COST_CAP` with the provider key in the environment. The request cost cap is in millionths of a dollar. Derive it conservatively from the model's full input context, configured output cap, and highest applicable pricing. The relay charges the full reservation even when the provider fails or the stream disconnects. Live access and pricing bounds must be confirmed before execution.

From a dedicated checkout of protected main, run `python3 -m codeos2.runner projects/reservations VM_ALIAS GUEST_CHECKOUT`. The host needs SSH access to the guest and GitHub branch publication and workflow dispatch access. The guest uses native FreeHand session recovery. Remove neither the session file nor the budget journal when recovering an interrupted pilot.
