# AgentCore finance-tool foundation

This is a deterministic HTTP tool router, not an LLM agent, bank integration, or a production identity service. No AWS resources are provisioned by this repository. By default the entrypoint has **no finance backend access**: every finance action fails closed with `backend_disabled` (HTTP 503). An explicitly configured assertion-mode prototype can access the sibling synthetic backend over verified TLS. A separate local demo uses unauthenticated synthetic identities. Neither mode is production-ready or suitable for real data.

## Security boundaries

- AgentCore's inbound IAM or configured JWT authorization does not authenticate an arbitrary employee ID inside a payload. The opt-in runtime independently verifies the bearer JWT, maps its verified issuer and subject through an operator-controlled mapping, and sends only a signed, short-lived request-bound assertion to an HTTPS backend. Payload identity fields and identity headers such as `X-User` are not used. The default mode sends no identity or finance requests.
- An AgentCore user-ID header is not proof of end-user identity. The assertion backend still has synthetic users and SQLite replay state, and the bridge uses a local key file rather than a managed key service. Production requires a real active employee directory, secure key management and rotation, protected network, durable shared replay controls, audits, and review. The synthetic backend's `X-User` header is not a suitable production auth mechanism.
- `local_demo.py` is a different executable, excluded from the container. It binds to `127.0.0.1`, requires an operator-selected fixed synthetic actor at startup, talks only to `127.0.0.1` on the chosen port, rejects browser `Origin` headers, unrecognized Host values, non-loopback peers, redirects, and proxy environment variables. Requests cannot select actors. Run the provided command as-is: disabling proxy-header interpretation is important. Local processes can still invoke it, and any process able to reach the finance backend can spoof any demo role. This is a local lab guard, not a trust boundary against hostile local users. Do not deploy the demo to AWS.
- The bridge has no idempotency keys, durable request tracking, transaction confirmation, or safe automatic retries. Responses identify simulated backend actions; no real payment system is called. Tool arguments are validated and bounded, but the backend applies its own field and workflow validation. Requests and results may contain sensitive fields; use synthetic data only.

## Install and test

Requires Python 3.10+ and the sibling `finops/backend` for the integration test. In this directory:

```sh
python -m pip install -r requirements-test.txt
python -m unittest discover -s tests -v
```

The test suite exercises HTTP routes, rejects identity injection and unsafe routes, checks redirect and local-origin protections, and drives the sibling backend through a simulated create/submit/approve/execute flow using an isolated temporary SQLite database. If the sibling backend is absent, the integration test reports a skip. No AWS account is needed.

## Local runtime protocol

The custom HTTP implementation follows the documented AgentCore HTTP protocol directly; it does not require the AgentCore Python SDK. Start the AWS-mode app locally with:

```sh
uvicorn main:app --host 127.0.0.1 --port 8080 --no-proxy-headers
curl http://127.0.0.1:8080/ping
curl -sS http://127.0.0.1:8080/invocations -H 'Content-Type: application/json' -d '{"action":"capabilities"}'
curl -sS http://127.0.0.1:8080/invocations -H 'Content-Type: application/json' -d '{"action":"list_payments"}'
```

`GET /ping` returns `{"status":"Healthy"}`. `POST /invocations` requires a JSON object and `Content-Type: application/json`. In the default mode, runtime finance actions return HTTP 503; `Healthy` only means the process is ready, not that finance access is enabled. No model is called. Use `Ctrl-C` to stop the server.

## Local finance bridge

Start the backend separately in another terminal, from `finops/backend`, with a disposable database:

```sh
python -m pip install -r requirements.txt
FINOPS_DB_PATH=/tmp/finops-demo-agent.db uvicorn app:app --host 127.0.0.1 --port 8000 --no-proxy-headers
```

From `finops/agentcore`, in another terminal:

```sh
python local_demo.py --actor alice --backend-port 8000 --port 8081
curl -sS http://127.0.0.1:8081/invocations -H 'Content-Type: application/json' -d '{"action":"capabilities"}'
curl -sS http://127.0.0.1:8081/invocations -H 'Content-Type: application/json' -d '{"action":"create_payment","payment":{"beneficiary":"Example supplier","amount_cents":10025,"currency":"USD","memo":"Demo"}}'
curl -sS http://127.0.0.1:8081/invocations -H 'Content-Type: application/json' -d '{"action":"list_payments"}'
```

For a synthetic workflow, restart the demo server with the appropriate fixed actor: `alice` creates, edits and submits, `bob` and `carol` approve in order, `dave` executes the simulation, and `admin` reads audit. Restarting is intentionally an explicit operator action, not end-user authentication. A payment ID is the integer in the create response; for example `{"action":"submit_payment","payment_id":1}`. Replace the ID with the returned value. The supported actions are:

| Action | Additional fields | Backend operation |
| --- | --- | --- |
| `capabilities` | none | local metadata only |
| `list_payments` | none | GET `/api/payments` |
| `get_payment` | `payment_id` | GET `/api/payments/{id}` |
| `create_payment` | `payment` | POST `/api/payments` |
| `update_payment` | `payment_id`, `payment` | PATCH `/api/payments/{id}` |
| `submit_payment` | `payment_id` | POST `/api/payments/{id}/submit` |
| `approve_payment` | `payment_id` | POST `/api/payments/{id}/approve` |
| `execute_payment` | `payment_id` | POST `/api/payments/{id}/execute` |
| `list_audit` | none | GET `/api/audit` |

`payment` supports `beneficiary`, positive integer `amount_cents`, `currency`, and optional `memo`; creates require the first three, while updates accept a nonempty subset. The backend enforces its stricter length, currency and amount limits. Responses wrap the backend JSON in `data` and return HTTP 200 on success, including backend create responses; backend 4xx status codes pass through with a generic error. Other failures become 502. Stop both processes with `Ctrl-C`; after stopping, remove only the disposable SQLite database and its `-wal`/`-shm` files if present.

## Local MCP interface

An official MCP Python SDK v1.30.0 stdio server is available separately in `mcp_demo.py`. Install `requirements-mcp.txt`; the test requirements already include it. Configure a trusted local MCP client to launch the server as a subprocess with the absolute paths to the Python interpreter and this script:

```json
{
  "command": "/absolute/path/to/python",
  "args": ["/absolute/path/to/finops/agentcore/mcp_demo.py", "--actor", "alice", "--backend-port", "8000"]
}
```

The finance backend must already run on loopback as described above. The MCP client manages the subprocess and stdio streams; do not run the server as an HTTP endpoint. It exposes `demo_status` and the same named finance tools listed above. Tool schemas reject unknown arguments, fabricated identity fields, malformed IDs, invalid currency and amounts, and unknown payment fields. Errors use MCP tool error results. A client connected to an `alice` server always acts as the synthetic `alice`; start a separate process with `bob`, `carol`, `dave`, or `admin` for each other demo role. The connected client can invoke mutations available to that actor, and this server does not implement confirmation or authentication. Grant access only to trusted local hosts and clients, do not bridge stdio over a network, and do not use real data. The backend's synthetic `X-User` header remains impersonable. This is not an authenticated MCP deployment and does not change the fail-closed AWS runtime or container.

The MCP integration test uses the official SDK client to negotiate stdio, list tools, reject malformed and identity-bearing calls, and exercise the simulated workflow against the real sibling backend. See `tests/test_mcp.py` for a runnable client example. Run just that test with `python -m unittest discover -s tests -p test_mcp.py -v`.

## Opt-in assertion bridge

`FINOPS_RUNTIME_MODE=assertion_prototype` connects the independently verified IdP JWT to the backend's assertion-only mode. It is disabled by default and fails startup if required configuration or key material is invalid. All finance calls and capabilities in this mode require a valid bearer token; `/ping` is an unauthenticated liveness check. The runtime uses a fixed operator-provisioned subject mapping, sends request-bound assertions over certificate-verified HTTPS, and does not forward the inbound JWT or any `X-User` header. Inbound JWT replay, revocation, live user deactivation, managed signing keys, mTLS and distributed backend replay state are not implemented. This remains a local synthetic-user prototype, not a production integration.

Read `IDENTITY-CONTRACT.md` for all environment variables, test steps, deployment constraints and the backend assertion format. Do not set the mode until an assertion-only backend is protected by an independently configured TLS endpoint; the backend itself does not start TLS. AWS authorization and `Authorization` header forwarding must be configured separately. No live AWS or real IdP integration has been tested.

## AWS build and deployment

The `Dockerfile` packages the runtime, verifier and optional assertion bridge, but not the demo entrypoints. It runs as a non-root user, listens on `0.0.0.0:8080` and implements `GET /ping` and `POST /invocations`; tools remain disabled by default. AWS's default HTTP path and port match these values. For the default ARM64 runtime, with a suitable Docker build environment:

```sh
docker build --platform linux/arm64 -t finops-agentcore:local .
```

A local container build was attempted but failed because the container runtime could not start a build process; the image has not been built successfully or deployed. For platform V2 x86_64, build an appropriate x86_64 image and configure the runtime accordingly. Before deployment, use an existing AWS account, region, appropriately scoped execution role, image registry and approved network setup. Push a versioned image to an authorized private ECR repository and use the current [AWS container deployment instructions](https://docs.aws.amazon.com/bedrock-agentcore/latest/devguide/runtime-configure-invocation.html). Configure IAM invocation restrictions or the documented JWT authorizer and least-privilege execution role. Do not expose a standalone container publicly or attach the local demo backend. The optional assertion bridge is tested only with synthetic users and temporary local TLS material; it has not been assessed or deployed for production. AWS services and storage can incur charges.

For an existing runtime ARN, an authenticated caller can invoke it using the official Boto3 `bedrock-agentcore` `invoke_agent_runtime` API with `contentType="application/json"`, a session ID, and `payload=json.dumps({"action":"capabilities"}).encode()`. Follow the [AWS invocation example](https://docs.aws.amazon.com/bedrock-agentcore/latest/devguide/runtime-configure-invocation.html) for region, credentials and response stream handling. This repository does not create a role, ECR repository, runtime or endpoint.

**Teardown:** stop local processes as above. For a runtime you explicitly created, follow AWS deletion instructions to remove its endpoints and runtime; stop sessions if necessary. If using an AgentCore CLI-managed project, AWS documents `agentcore remove all --yes` followed by `agentcore deploy --yes` from that project. Inventory and delete only resources created for this deployment, including unshared ECR images/repositories, log groups, roles and S3 artifacts; deleting the runtime alone does not guarantee removal of all supporting resources. Preserve shared resources.

References: [HTTP protocol contract](https://docs.aws.amazon.com/bedrock-agentcore/latest/devguide/runtime-http-protocol-contract.html), [serving configuration](https://docs.aws.amazon.com/bedrock-agentcore/latest/devguide/runtime-configure-invocation.html), [inbound authorization](https://docs.aws.amazon.com/bedrock-agentcore/latest/devguide/runtime-oauth.html), and [Python deployment and cleanup](https://docs.aws.amazon.com/bedrock-agentcore/latest/devguide/runtime-get-started-code-deploy-python.html).
