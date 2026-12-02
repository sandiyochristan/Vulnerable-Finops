# Identity verification and proposed downstream contract

## Current status

`main.py` defaults to disabled finance tools. The optional `assertion_prototype` mode combines `identity_verifier.py` and `secure_bridge.py` with the backend's separate assertion-only mode. Local tests use temporary keys, a TLS JWKS endpoint and a TLS-wrapped synthetic finance backend. The separately started local MCP/demo servers still use the impersonable `X-User` header and are not connected to this bridge. No real IdP, AWS deployment, active employee directory, managed signing service, or production integration has been configured or validated.

The verifier accepts a Bearer JWT and validates its fixed RS256 algorithm and signature using the `kid` from an operator-configured HTTPS JWKS URL. It checks exact issuer, audience, required `exp`, `iat`, `nbf`, and `sub`, non-coercible integer times, maximum lifetime and configured additional exact string claims, such as an IdP's access-token marker. It rejects duplicate JSON fields, unknown or ambiguous key IDs, private/weak keys, and token-controlled key URLs or embedded keys. It maps the verified `sub`, under the one configured issuer, through an operator-supplied immutable snapshot to an employee ID. Signed employee, role or other caller-provided claims are not used for that mapping. Verification failure is generic and the component does not log tokens.

The verifier accepts a bearer token and does not implement token revocation checking, proof-of-possession, or replay prevention for the inbound JWT; use protected transport and a deployment-specific token/revocation policy. The JWKS fetch uses normal TLS certificate/hostname validation, no redirects, no environment proxies, a timeout and size limit. The URL is configured by an operator, not taken from token data; restrict egress to the approved IdP and protect configuration/mapping changes. Keys are fetched on each verification, with no caching or retry. IdP outages therefore fail closed and can affect availability. The component is synchronous; a future async endpoint must avoid blocking the event loop. `requirements-auth.txt` installs its dependency. Tests generate ephemeral RSA keys and a local TLS certificate; they do not contact a real identity provider.

An example configuration for an **isolated local test only**:

```python
from identity_verifier import JWTVerifier

verifier = JWTVerifier(
    issuer="https://issuer.example.test/tenant",
    audience="finance-runtime",
    jwks_url="https://issuer.example.test/tenant/keys",
    subject_to_employee={"example-subject": "employee-123"},
    required_claims={"token_use": "access"},
    max_lifetime_seconds=3600,
)
# principal = verifier.verify_bearer(authorization_header)
# principal.employee_id derives only from the trusted mapping.
```

Configure required claims according to the actual IdP and token profile. The example names and endpoints do not exist. `Authorization` belongs in a request header, never in the prompt or JSON payload; do not log bearer tokens or exception contents. AgentCore JWT deployments require a `CUSTOM_JWT` authorizer and explicit `Authorization` forwarding in `requestHeaderAllowlist` ([AWS instructions](https://docs.aws.amazon.com/bedrock-agentcore/latest/devguide/runtime-header-allowlist.html)). Independent in-process verification remains necessary wherever the container can be reached outside that enforcement boundary. SigV4 invocation does not by itself establish this end-user JWT identity.

## Proposed runtime-to-finance assertion, not implemented

The following is a design for an eventual separate authenticated backend integration; it is not a claim that an authenticated bridge exists.

1. Provision a unique runtime issuer identifier and finance-service audience for the deployment. The finance backend receives an operator-controlled `kid` to RSA public-key map. The runtime signs RS256 with the matching private key through an appropriately restricted key service or protected secret. Never accept a key, URL, or algorithm from the caller. Plan key rotation and overlapping trusted key versions.
2. Every request carries a short-lived JWT assertion in its downstream `Authorization: Bearer` header. The signed claims are `iss` (runtime issuer), `aud` (finance audience), `sub` (mapped employee ID), integer `iat`, `nbf`, `exp` (maximum 60-second lifetime), and a cryptographically random unique `jti`. The assertion also carries `htm` (uppercase HTTP method), `htu` (exact allowed canonical ASCII path without query), and `body_sha256` (lowercase hex SHA-256 of the exact transmitted body bytes, with the empty byte string for a bodyless request). The backend compares each to the actual request before it processes it. Define and enforce one path canonicalization rule and reject query strings or ambiguous paths; do not derive signing fields from caller-supplied headers.
3. The backend verifies signature, configured algorithm, trusted key ID, issuer, audience, all required claims, strict times and request binding. It independently looks up the signed employee in its active employee and role store, authorizes the requested operation and enforces workflow/separation rules. The backend rejects or ignores `X-User` and does not accept authorization roles from the assertion. Unknown/inactive employees fail closed.
4. After validation, the backend atomically reserves the `jti` in a durable, shared replay store before processing, retaining it through expiry plus any allowed clock skew. A duplicate fails closed across all replicas and restarts. Operations with database side effects must coordinate reservation and mutation transactionally; external side effects require a separately designed idempotency/outbox protocol. Retries need a new assertion and an explicit idempotency policy. Check lifetime and skew consistently on both sides.
5. Protect the channel with authenticated TLS, restrict network paths and service authorization, keep signing keys out of source and logs, and audit verification/authorization decisions without recording bearer tokens or sensitive claims. Verify key rotation, compromised-key removal, request tampering, expired tokens, replays, concurrent requests, mapping changes and permission denials with controlled keys before deployment.

No setup flag should switch to this mode until all components, including the backend's trusted assertion verification and shared replay store, exist and have been tested together. A frontend or service with access to an insecure demo endpoint must not be able to bypass the authenticated backend.
