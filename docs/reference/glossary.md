# Glossary

The platform vocabulary, defined once. [Core concepts](../getting-started/concepts.md) teaches these
in context; every other page uses them consistently.

| Term | Definition |
|---|---|
| access model | How a session's permission came to exist: `standing` (a durable rule), `jit` (an approved time-boxed request), or `breakglass` (the emergency path). Signed into every session's decision context and searchable in the audit stream. |
| Agent | The per-node outbound connector. It dials out to Gateways, holds a renewable mTLS identity, and splices dialed-back sessions to the node's loopback `sshd`, so the node needs no inbound network holes. |
| agentless node | A node with no Agent installed. The Gateway dials its registered address directly and verifies its host identity against enrolled material (a host certificate or a pinned key, never trust-on-first-use). |
| break-glass | The always-available emergency access model, independent of your IdP: a registered FIDO2 key or a pre-issued offline code. Using it fires an alert immediately, forces strict recording, and requires a post-hoc review. A lock still beats it. |
| capability | One policy-gated thing a session may do: `shell`, `exec`, `sftp`, `scp`, `port_forward_local`, `port_forward_remote`, `x11`. The vocabulary also names agent forwarding (`agent_forward`), which is never admitted, by design. Rules and grants name the capabilities they allow. |
| compliance mode | The stricter WORM flavor: the recording object is truly un-deletable until retention expires; even a governance delete is refused. Contrast with governance mode. |
| Control Plane | The Java management component: the REST API, policy and identity storage (Postgres), the certificate authorities, the authorization engine, and the audit stream. It never touches session bytes. |
| correlation id | The value that joins one access story across audit events, sessions, recordings, and traces: the JIT request id, the break-glass activation id, or the session id. |
| customer recording key | The operator-held public/private key pair recordings are sealed to. The platform holds only the public half, so SessionLayer can write recordings it cannot read. |
| data-plane RBAC | The rules deciding who may SSH where, as what login, with which capabilities. Deny overrides allow; a source-IP condition can only narrow a decision. |
| decision context | The signed statement the Control Plane returns on an allowed connection: identity, groups, node, capabilities, access model, grant expiry, idle timeout, policy epoch. The Gateway verifies the signature and re-checks the context on every channel open. |
| decision log | The authorization decisions inside the audit stream: every `authz.decision` event, carrying the matched rule or lock and the full allow snapshot. Not a separate store: search the [audit events](audit-events.md) filtered to `action=authz.decision`. |
| deny wins | The platform's ordering rule: a deny (a deny rule, a lock, a quarantine) beats every allow, grant, or break-glass override. Allows may fail open only in the sense of being refused; denies always take effect. |
| device flow | The browser-based OIDC login for SSH (RFC 8628): the Gateway shows a code and URL, you approve in a browser, the session proceeds. The fallback when certificate, pin, and OTP authentication do not apply. |
| dial-back | The outbound-agent connection pattern: the Gateway signals a connected Agent over its control channel, and the Agent dials back a fresh stream for that one session. |
| dial-back token | The single-use token (`SLDB1` format) authorizing exactly one dial-back; short-TTL and bound to the session. |
| Gateway | The Rust data-plane proxy every session passes through: it terminates the user's SSH connection, authenticates and authorizes via the Control Plane, connects to the node, bridges bytes, records, and enforces locks live. The only component that sees session plaintext. |
| generation counter | A monotonic counter inside each Gateway/Agent mTLS identity, bumped on every renewal. A stale clone renewing with an old generation is detected and the identity is locked. |
| governance mode | The default WORM flavor: retention protects recordings, but a specifically privileged, audited role may erase one (the escape hatch for legal erasure duties). Contrast with compliance mode. |
| group snapshot | The Control Plane's record of an identity's IdP groups: what the IdP asserted in the newest validated token the CP has seen, and when. Every `groups` selector in a rule, lock or session-limit policy matches against it; the Gateway never supplies groups. Fresh for `sessionlayer.groups.snapshot-ttl`; stale or missing membership is unknown, which never satisfies an allow and, by default, does satisfy a deny. See [RBAC](../admin-guides/rbac.md#where-an-identitys-groups-come-from). |
| grant expiry | The moment a session's permission ends: the minimum of the matching rule or grant TTL, policy ceilings, and the identity's credential lifetime. Configurable behavior decides what happens to a live session at expiry; new privileged channels always stop. |
| hash chain | Each audit event carries a hash of its predecessor, and a recording's payload records are chained the same way, with the head sealed in the recording's final frame and held by the Control Plane. Truncation or tampering is detectable by re-walking the chain. |
| host CA | The certificate authority that signs node host certificates, letting clients and Gateways verify hosts with no trust-on-first-use prompts. |
| idle timeout | How long a session may sit inactive before teardown. The Gateway has a static bound; a per-identity policy value tightens it (never loosens) via the signed decision context. |
| inner leg | The Gateway↔node half of a session (an SSH client connection or a spliced agent stream). The user-facing half is the outer leg. |
| JIT access | Just-in-time access: you request a target, principal, capabilities, and duration; a 0–3 level approval chain decides; the grant is time-boxed and revocable. Self-approval is impossible. |
| join token | The single-use, short-TTL, node-scoped credential an Agent presents to enroll. Shown once at issuance; only its hash is stored. The Gateway's equivalent is its enrollment token, provisioned by the operator (config key `bootstrap.enrollment_token`). |
| lease | A live session's slot against a concurrency limit. Leases are extended while the session runs, released at session end, and swept by a reaper if a Gateway dies without reporting. |
| lock | The un-overridable deny primitive: it blocks new sessions matching its target and tears down live ones, pushed to every Gateway over a dedicated stream. Locks keep denying even if the database is lost. |
| node | A Linux host you reach through SessionLayer, running its own stock `sshd`. Reached through an Agent (outbound) or agentlessly (direct dial). |
| node policy | Desired configuration for nodes: labels, connector kind, and declared host-trust references. |
| offline code | A pre-issued, single-use break-glass code for when FIDO2 hardware is unavailable. Issued in batches; only hashes are stored. |
| OTP | A one-time passcode: single-use, short-TTL, issued by an admin for one enrollment or recovery login. |
| outer leg | The client↔Gateway half of a session: the connection your `ssh` command makes. |
| pin | An authentication shortcut binding a public-key fingerprint to an identity (optionally a source CIDR and principals) for a bounded time, so repeat connections skip the browser. |
| platform RBAC | Who may administer SessionLayer itself: roles built from the closed platform-permission vocabulary, bound to users or groups, optionally scoped. |
| policy epoch | A field of the decision context reserved for the policy state a decision was made under. In 1.0 it is always `0`: policy changes take effect through `decision_ttl` re-validation and the pushed lock set. |
| presence | The Control-Plane-recorded fact of which Gateway currently owns a node's agent control channel, heartbeated continuously. Sessions landing elsewhere are relayed to the owner; stale presence reads as "node offline" (fail closed). |
| principal | The Linux login a session runs as on the node (for example `deploy`). Granted by policy, stamped into the session certificate. |
| quarantine | An operator action isolating a node: expressed as a lock on the node, so it blocks new sessions and kills or drains existing ones, fail-closed. |
| recording | The sealed asciicast of a session (terminal I/O, SFTP/SCP file metadata, never file content), encrypted to the customer recording key, hash-chained, and stored in the WORM bucket. |
| relay token | The single-use token (`SLGW1` format) authorizing one Gateway-to-Gateway byte relay for one session. |
| selector | A shape-validated matching object in rules and policies (identity selectors, node label selectors), validated before commit. |
| service account | A first-class machine identity for the API: defined once, issued rotatable credentials, authenticated at the token endpoint with `private_key_jwt` or (discouraged) a static `client_secret`. |
| session | One recorded SSH connection through a Gateway: authenticated, authorized against policy, certificate-issued, bridged, recorded, and audited end to end. |
| session CA | The certificate authority that signs the short-lived per-session certificate the Gateway presents to the node. Nodes trust it via one `TrustedUserCAKeys` line. |
| SLREC2 | The 1.0 recording container format, specified in `contracts/recording/slrec-v2.md` in the Contracts repository. The payload is encrypted in AES-256-GCM frames under a fresh data key, which is sealed to the customer recording key with HPKE (P-256), so only the key holder can decrypt. An authenticated final frame closes the object, so a cut-off object reads as incomplete. The 0.0.x releases wrote `SLREC1`, which 1.0 readers refuse. |
| standing access | The access model backed by a durable data-plane rule: no request or approval, only policy that persists until changed. |
| Tier-0 | The platform's fully-trusted component class: the Gateway (the one process that sees session plaintext) and the certificate authorities. Zero trust relocates trust here rather than eliminating it; Tier-0 is why the [hardening checklist](../security/hardening.md) exists. |
| user CA | The certificate authority that signs user SSH certificates, letting users authenticate to the Gateway with short-lived certificates instead of long-lived keys. |
| WORM | Write-once-read-many object storage (S3 object lock): recordings land in a bucket where they cannot be silently overwritten or deleted. Comes in governance and compliance modes. |

## Next

- [Core concepts](../getting-started/concepts.md)
- [API reference](api.md)
- [Trust model](../security/trust-model.md)
