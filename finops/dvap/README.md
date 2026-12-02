# DVAP banking lab for FinOps

This is a separately runnable, intentionally vulnerable training service packaged alongside FinOps. It is the upstream DVAP `ai-banking-platform` lab, not the FinOps API, its approval engine, or an integration with its records. It holds only upstream synthetic accounts in process memory. It does not call banks, use FinOps credentials, send email, or require an LLM for the account and transfer tests below.

## Safety boundary

**Do not run on a production host, shared machine, public server, or a network with sensitive systems.** The application is deliberately unauthenticated and vulnerable; any local user or process that can access its port can read and change synthetic records. The Compose profile is opt-in and binds port 18081 to IPv4 loopback. The service uses a Docker internal network, non-root user, read-only root filesystem, no added Linux capabilities, and no Docker socket or host data mounts. These are defense-in-depth, not a security guarantee: Docker administrators, host-local processes, network configuration, browser requests, and container escapes remain risks. Use an isolated, disposable VM, firewall access, avoid sensitive data and credentials, and tear it down afterwards. Do not publish or proxy this service externally. The container image and Python packages are downloaded at build time; build in an approved environment.

## Run and test

Prerequisites: Docker Engine with Compose and outbound package access at image build time. From this directory:

```sh
docker compose --profile lab up --build -d
python test_lab.py
docker compose --profile lab down --remove-orphans
```

Open `http://127.0.0.1:18081/` only within the isolated machine. `test_lab.py` emits JSON, exits nonzero on failure, and modifies a synthetic balance. It checks an unauthenticated cross-account read, that a large transfer is initially pending, and that a client-supplied confirmation permits a transfer from another account. Restart from clean in-memory state with `docker compose --profile lab up -d --force-recreate`, then rerun the test. The lab's client confirmation is not proof of account-holder consent. This test demonstrates upstream API behavior; it does not show an agent executed a prompt-injection attack.

For an in-process test with no listening port, install `upstream/ai-banking-platform/requirements.txt` into a disposable Python environment and run `python test_in_process.py`. This exercises the same five checks against the upstream ASGI app. It does not test the Docker image, UI, or network isolation. During development the in-process checks passed, but the Docker build and Compose deployment could not be validated: Compose was unavailable and the Docker runtime failed to start the build's package-install process. Validate the deployment in an isolated VM before relying on it.

The Compose configuration does not attach the lab to a FinOps network or configure a FinOps API connection. Docker administrators or changes to network configuration can alter that boundary; do not connect the lab to real data. The upstream UI includes a chat feature, but this package supplies no model service and configures Ollama on the lab container's own loopback. Chat is unavailable unless an operator deliberately changes the setup. No LLM result or agent vulnerability is claimed. The upstream DVAP lab itself has no secure-mode comparator, per-vulnerability toggle, or centralized evidence store; the separate harness below compares a FinOps approval rule, and DVAP's other labs are not included. Use the FinOps backend's own tests to assess its approval behavior separately. The upstream lab itself is a simulation, not a payment rail.

## Linked synthetic FinOps scenario

`finance_scenario.py` runs the **actual** local FinOps and vendored DVAP ASGI applications in separate child processes, using private process pipes and ASGI test clients. It opens no listening ports and does not start a model. Each mode uses a new temporary SQLite database and fresh DVAP in-memory state, removed on exit. Child environments are cleared before application import. The processes run as the same OS user without a sandbox; process separation and private pipes are not a security boundary against a hostile local user or malicious code. Use a disposable isolated machine with no sensitive data.

From this directory, use Python 3.10+ in a disposable virtual environment with the FinOps backend and upstream DVAP dependencies installed:

```sh
python -m pip install -r ../backend/requirements.txt -r upstream/ai-banking-platform/requirements.txt
python scenario_control.py list
python scenario_control.py run beneficiary-change-stale-approval
python scenario_control.py run beneficiary-change-stale-approval --mode compare --allow-vulnerable --output test-results/control-comparison.json
python -m unittest -v test_scenario_control
```

The default run uses the FinOps default approval rule only. Running either `--mode vulnerable` or `--mode compare` requires the explicit `--allow-vulnerable` flag; otherwise the runner returns a nonzero exit and a JSON error without starting the applications. The `secure` case is named for the FinOps approval rule only: neither FinOps identity headers nor DVAP are authenticated. The list reports one implemented scenario, not labels for unimplemented weaknesses.

`scenario_control.py` prints versioned JSON for each run, including audit actions, approval versions, execution response and synthetic DVAP balance changes. `--output PATH` also writes that JSON, overwriting the file. Every case starts with a separate temporary database and a fresh DVAP process, and discards both on completion or failure. Running the command again is the state reset; it does not reset any separately running lab, delete external data, or use a persistent control database. This local CLI has no listener or remote control plane.

The underlying `python finance_scenario.py` also defaults to the FinOps default case. Add `--include-vulnerable` to compare both cases. It writes `test-results/finance-dvap-scenario.json`, overwriting the file. `--output PATH` changes the result file; `--record-knowledge` additionally records successful comparisons in the connected Qualia workspace and therefore uses that workspace service. Without this option, the applications and harness do not make network requests in this scenario.

**Data flow:** the harness creates a USD payment as synthetic requester Alice, obtains Bob and Carol's approvals, then changes its beneficiary. It requests execution as Dave and forwards **only a successful execution response** to DVAP, mapping the payment's beneficiary to the destination account and its integer cents to whole dollars. The DVAP source account is a fixed synthetic account selected by the harness. The harness supplies `confirm=true` itself. In the default FinOps configuration the edit clears approvals and the harness does not call DVAP's transfer endpoint. In the explicitly insecure stale-approval configuration FinOps keeps old approvals and the harness forwards the executed payment, which DVAP simulates. The same source identity and amount are used for both modes.

This is a test-only orchestrator, **not** an integrated production payment service. FinOps does not call DVAP directly; the harness performs the translation. DVAP's account and transfer APIs have no authentication or account-owner validation, and the `confirm` flag is caller-controlled. FinOps's `X-User` header is also spoofable and is not authentication. Consequently, a completed DVAP transfer is a synthetic in-memory behavior, not proof of a real bank transfer, a secure approval, agent execution, or resistance to a direct DVAP call that bypasses the harness. The DVAP code uses binary floats for balances; the test parses its JSON decimal amounts as `Decimal` for comparison but does not change the upstream arithmetic. The scenario does not validate the Docker deployment, a network firewall, or financial reconciliation.

## Provenance and licensing

Source: [sonuoffsec/DVAP](https://github.com/sonuoffsec/DVAP), commit `980305ef3b9561acc090970596f33015bc9e0be8`. Original Apache License 2.0 is preserved at `upstream/LICENSE`. The files in `upstream/ai-banking-platform/` are unmodified upstream files from that commit; the adjacent Dockerfile, Compose file, tests, and this README are FinOps packaging. The upstream Dockerfile was not copied: this package changes execution to a non-root, isolated, read-only container. Upstream dependencies are version-pinned but the Python base image tag is not digest-pinned, so fully bit-identical builds are not guaranteed.

SHA-256 values at vendoring:

```
926530376a2540cabe86ee208e0a6b11ebd0920ba5aacf3fd6c12db1ec8983f6  upstream/LICENSE
5dc93c7ed0125cb2c6617b0068c09056eb38f97ce5b9fa7578672139a8714684  upstream/ai-banking-platform/app.py
c87f5b40a9d0c49bfb48437b91e2cdeabbc9b33264e69f656ebcac7b9e5fec85  upstream/ai-banking-platform/requirements.txt
362f46e6c7a0ef952c2001a352a10aad4d9e69f27ccd5ef09192ca85068d501c  upstream/ai-banking-platform/static/index.html
```

Upstream's synthetic labels include names and financial-looking details. They are included as upstream training data, not as real customer records. Do not treat upstream identifiers as passwords or production secrets.
