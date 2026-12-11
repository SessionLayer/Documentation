# Control Plane configuration

Every SessionLayer-specific Control Plane setting lives under the `sessionlayer.*` property
namespace. This page lists all of them (key, type, default, effect), derived from the source and
restated here by hand, with nothing comparing the two. Set them the standard Spring Boot ways: `application.properties`, a config
file, or environment variables via relaxed binding (`sessionlayer.mtls.server.port` becomes
`SESSIONLAYER_MTLS_SERVER_PORT`).

Durations accept ISO-8601 (`PT10M`, `P90D`) or the simple form (`10m`, `90d`). Database and
migration settings (`spring.r2dbc.*`, `spring.flyway.*`) are standard Spring Boot and covered in
[Install the Control Plane](../installation/control-plane.md).

## Compatibility classes

The Class column says what 1.0 promises for each key:

| Class | Promise |
|---|---|
| FROZEN | The name, type and default stay compatible until 2.0. A key is removed only after a deprecation cycle. |
| EXPERIMENTAL | Ships, but can change or go in any minor release. |
| INTERNAL | A test or job switch, or a development escape hatch. Not part of the public surface: it can change or go in any release. |
| DEPRECATED | Still accepted, so existing configuration keeps working, and removed in 2.0. |

Of Spring Boot's own settings, 1.0 promises only the ones its install artifacts set:
`spring.r2dbc.url`, `spring.r2dbc.username`, `spring.r2dbc.password`, `spring.flyway.url`,
`spring.flyway.user`, `spring.flyway.password` and `spring.flyway.placeholders.cpRuntimePassword`
are FROZEN. Every other `spring.*`, `management.*` or `server.*` setting, `JAVA_TOOL_OPTIONS`, and
any `OTEL_*` variable a library reads is honoured but not promised: those names and their behaviour
belong to Spring Boot, the JVM and OpenTelemetry.

## Gateway/Agent mTLS plane (`sessionlayer.mtls.*`)

The mutually-authenticated TLS 1.3 gRPC plane the Gateways and Agents talk to.

| Key | Type | Default | Class | Effect |
|---|---|---|---|---|
| `sessionlayer.mtls.identity-cert-ttl` | duration | `PT24H` | FROZEN | TTL of the renewable Gateway mTLS identity certificate. Renew-ahead is the Gateway's loop; the Control Plane only issues. |
| `sessionlayer.mtls.enrollment-token-ttl` | duration | `PT10M` | FROZEN | TTL of the single-use Gateway enrollment token, when `POST /v1/gateway-enrollment-tokens` omits `ttlSeconds`. |
| `sessionlayer.mtls.enrollment-token-max-ttl` | duration | `PT1H` | FROZEN | Ceiling on an operator-supplied `ttlSeconds`. A longer request is clamped to this, not rejected. |
| `sessionlayer.mtls.session-signing-token-ttl` | duration | `PT120S` | FROZEN | TTL of the single-use session-signing token minted on allow. |
| `sessionlayer.mtls.host-cert-ttl` | duration | `PT1H` | FROZEN | TTL of the Gateway's outer SSH host certificate for one ProxyJump hop. A host CA rotation's drain waits this long after the promote, plus `sessionlayer.ca.sign-timeout`. |
| `sessionlayer.mtls.cert-backdate` | duration | `PT2M` | FROZEN | Backdates issued certificates' not-before for clock skew. |
| `sessionlayer.mtls.rpc-timeout` | duration | `PT15S` | FROZEN | Server-side deadline on every mTLS RPC handler: a hung database surfaces as `DEADLINE_EXCEEDED`, not a hung call. |

### gRPC server binding (`sessionlayer.mtls.server.*`)

| Key | Type | Default | Class | Effect |
|---|---|---|---|---|
| `sessionlayer.mtls.server.enabled` | boolean | `true` | INTERNAL | Whether to start the mTLS gRPC server. |
| `sessionlayer.mtls.server.port` | int | `9443` | FROZEN | The gRPC listen port (`0` = ephemeral, used by tests). The image `EXPOSE`s it, and the Gateway's `cp_mtls_endpoint` and the Agent's `--cp-endpoint` default to it. |
| `sessionlayer.mtls.server.bind-address` | string | `0.0.0.0` | FROZEN | The bind address. The channel is authenticated, so peer identity, not the bind address, is the security boundary. |
| `sessionlayer.mtls.server.hostnames` | list | `localhost,controlplane` | FROZEN | SANs stamped into the Control Plane's gRPC server certificate; Gateways and Agents verify against these. |
| `sessionlayer.mtls.server.max-inbound-message-size` | int (bytes) | `4194304` (4 MiB) | FROZEN | Max inbound message size. The largest message on the plane is a Gateway's `FinalizeRecording`, which carries the session's file-transfer and tunnel audit lists. The Gateway bounds those lists (1.5 MiB together at most), so the default leaves headroom; do not set it below 2 MiB. |
| `sessionlayer.mtls.server.max-inbound-metadata-size` | int (bytes) | `16384` | FROZEN | Max inbound header/metadata size. |
| `sessionlayer.mtls.server.max-concurrent-calls-per-connection` | int | `128` | FROZEN | Cap on in-flight calls per connection. |
| `sessionlayer.mtls.server.handler-threads` | int | max(4, 2 × cores) | FROZEN | Bounded handler-executor thread count. |
| `sessionlayer.mtls.server.permit-keep-alive-time` | duration | `PT30S` | FROZEN | Rejects client keepalive pings faster than this (ping-flood guard). |
| `sessionlayer.mtls.server.max-connection-age` | duration | `PT30M` | FROZEN | Recycles a connection after this age. |
| `sessionlayer.mtls.server.max-connection-age-grace` | duration | `PT30S` | FROZEN | Grace for in-flight RPCs when a connection ages out. |
| `sessionlayer.mtls.server.max-connection-idle` | duration | `PT5M` | FROZEN | Closes a connection idle this long. |
| `sessionlayer.mtls.server.drain-timeout` | duration | `PT10S` | FROZEN | Drain deadline on shutdown before a forced close. |

## ProxyJump host certificates (`sessionlayer.proxy-jump.*`)

ProxyJump is EXPERIMENTAL in 1.0 (see [Known limitations](../known-limitations.md)). The Control
Plane signs the Gateway's host certificate for a hop only against a hop decision: an `Authorize`
with purpose `PROXY_JUMP_HOP` that asks whether the identity may reach the node at all, made by the
same Gateway moments before. Each hop gets its own decision. It is used once, inside `hop-window`
(10 seconds by default), and opens no session. The certificate certifies the node's registered
name and `<name>.<suffix>` for each suffix below, and nothing the Gateway asks for.

A hop is evaluated as a connect is, for no particular login. The node must be registered and
active, and the identity needs at least one login there from a standing grant or a usable JIT
grant. When its credential is scoped to some logins, such as a user certificate's principals, that
login must be one of them. A deny rule that matches the identity and the node refuses the hop, and
so does a matching lock, including one on any login the identity could use there. Break-glass has
no hop: an identity whose only access is break-glass cannot use ProxyJump, and connects without
`-J`.

| Key | Type | Default | Class | Effect |
|---|---|---|---|---|
| `sessionlayer.proxy-jump.host-cert-dns-suffixes` | list of DNS names | empty | EXPERIMENTAL | The suffixes clients dial nodes under, such as `ssh.corp.example` for `web-01.ssh.corp.example`. Lowercase, no leading dot or wildcard, at most 16. A name under any other suffix is never certified, so the client refuses the hop. |
| `sessionlayer.proxy-jump.hop-window` | duration | `PT10S` | EXPERIMENTAL | How long an allowed hop decision can be used for its one host certificate. Between 1 second and 1 minute. |

A hop decision is written to the decision log as an `authz.decision` event with
`purpose: proxy_jump_hop`, allowed or denied, and every host certificate as `gateway.host_cert.sign`,
with the hop's id. A hop decision that is used again, or after its window, signs nothing.

## Agent join (`sessionlayer.agent-join.*`)

The Agent enrollment and renewable-identity plane. See [Install the Agent](../installation/agent.md)
for the join methods themselves.

| Key | Type | Default | Class | Effect |
|---|---|---|---|---|
| `sessionlayer.agent-join.identity-cert-ttl` | duration | `PT24H` | FROZEN | TTL of the renewable Agent mTLS identity certificate. |
| `sessionlayer.agent-join.cert-backdate` | duration | `PT2M` | FROZEN | Not-before backdating for clock skew. |
| `sessionlayer.agent-join.join-token-ttl` | duration | `PT10M` | FROZEN | Default single-use join-token TTL. |
| `sessionlayer.agent-join.join-token-max-ttl` | duration | `PT1H` | FROZEN | Ceiling a per-request join-token TTL override is clamped to. |
| `sessionlayer.agent-join.renewal-receipt-ttl` | duration | `PT5M` | FROZEN | How long a completed `RenewAgentIdentity` result stays replayable to the *same* CSR key. If an Agent's renewal succeeds but its response is lost, the retry presents a now-stale generation; without this window the Control Plane cannot tell that from a cloned credential and locks the identity with no auto-clear. Only needs to outlive an RPC deadline plus one backoff. Keep it short: a longer window widens how long a stolen credential could replay a renewal. A retry with a *different* CSR key is still treated as a clone, whatever this is set to. |

### OIDC join verification (`sessionlayer.agent-join.oidc.*`)

Verifies a workload OIDC token (Kubernetes ServiceAccount, CI runner, cloud workload identity) with
a positive algorithm allow-list (no shared secret).

| Key | Type | Default | Class | Effect |
|---|---|---|---|---|
| `sessionlayer.agent-join.oidc.enabled` | boolean | `false` | FROZEN | Whether the OIDC join method is accepted. |
| `sessionlayer.agent-join.oidc.issuer` | string | none | FROZEN | The workload issuer URL the token's `iss` must equal. |
| `sessionlayer.agent-join.oidc.jwks-uri` | string | none | FROZEN | The issuer's JWKS URI (public signing keys). |
| `sessionlayer.agent-join.oidc.audience` | string | none | FROZEN | The audience the token's `aud` must contain. |
| `sessionlayer.agent-join.oidc.allowed-algs` | list | `RS256,ES256` | FROZEN | Positive JWS algorithm allow-list (`alg:none` and anything unlisted is rejected). |
| `sessionlayer.agent-join.oidc.clock-skew` | duration | `PT60S` | FROZEN | Tolerance for `exp`/`iat`/`nbf`. |
| `sessionlayer.agent-join.oidc.node-claim` | string | `sub` | FROZEN | The verified claim whose value must equal the requested node name. |

### mTLS join verification (`sessionlayer.agent-join.mtls.*`)

| Key | Type | Default | Class | Effect |
|---|---|---|---|---|
| `sessionlayer.agent-join.mtls.enabled` | boolean | `false` | FROZEN | Whether the operator-mTLS join method is accepted. |
| `sessionlayer.agent-join.mtls.operator-ca-pem` | string (PEM) | none | FROZEN | The operator CA trust anchor(s) an operator certificate must chain to. |

## Authentication surface (`sessionlayer.auth.*`)

| Key | Type | Default | Class | Effect |
|---|---|---|---|---|
| `sessionlayer.auth.otp-entropy-bytes` | int | `16` | FROZEN | OTP entropy in bytes (16 = 128 bits). |
| `sessionlayer.auth.otp-verify.max` | int | `5` | FROZEN | Fixed-window rate limit on OTP verification: attempts per window. |
| `sessionlayer.auth.otp-verify.window` | duration | `PT1M` | FROZEN | The OTP-verify rate-limit window. |
| `sessionlayer.auth.token-endpoint.max` | int | `30` | FROZEN | Rate limit on the machine token endpoint, per client address: requests per window. Back-channel logout uses the same limits in a bucket of its own. |
| `sessionlayer.auth.token-endpoint.window` | duration | `PT1M` | FROZEN | The token-endpoint rate-limit window. |
| `sessionlayer.auth.code-entry.max` | int | `10` | FROZEN | Rate limit on user codes entered on the device-flow verification page, per client address: attempts per window. |
| `sessionlayer.auth.code-entry.window` | duration | `PT1M` | FROZEN | The code-entry rate-limit window. |
| `sessionlayer.auth.device-poll.max` | int | `60` | FROZEN | Rate limit on device-flow polling: polls per window. |
| `sessionlayer.auth.device-poll.window` | duration | `PT1M` | FROZEN | The device-poll rate-limit window. |
| `sessionlayer.auth.maintenance.enabled` | boolean | `true` | INTERNAL | Runs the scheduled cleanup of expired auth artifacts. |
| `sessionlayer.auth.maintenance.cron` | cron | `0 7 * * * *` | FROZEN | Schedule of the auth maintenance sweep (Spring 6-field cron). |

Every rate limit keyed by client address counts an IPv4 client per address and an IPv6 client per
`/64`. The client address is the one `sessionlayer.web.trusted-proxies` resolves (see
[REST client address](#rest-client-address-and-request-deadline-sessionlayerweb)).

## Authorization (`sessionlayer.authz.*`)

| Key | Type | Default | Class | Effect |
|---|---|---|---|---|
| `sessionlayer.authz.decision-ttl` | duration | `PT45S` | FROZEN | How long a Gateway may serve per-channel checks from a cached decision context before re-authorizing. The Gateway additionally enforces its own ceiling. |
| `sessionlayer.authz.max-grant-ttl` | duration | `PT1H` | FROZEN | Cluster ceiling on a grant's expiry, and it **always applies**. It is one term of a longer `min` - see [Session limits](../admin-guides/session-limits.md) for the whole formula; restating part of it here is how the eight-hour default came to be documented as achievable when this ceiling silently caps it at one. |
| `sessionlayer.authz.context-signer-cert-ttl` | duration | `PT24H` | FROZEN | Validity of the decision-context signer leaf, re-minted from the internal mTLS CA at startup. Gateways pin the CA, not the leaf. |

## Automatic pinning (`sessionlayer.pins.*`)

| Key | Type | Default | Class | Effect |
|---|---|---|---|---|
| `sessionlayer.pins.auto-pin-max-ttl` | duration | `PT1H` | FROZEN | The longest an automatic pin, made after an OTP or device-flow login, lives: each expires at the earlier of its decision's grant expiry and this cap. Must be positive and at most `sessionlayer.authz.max-grant-ttl`, or the Control Plane refuses to start. See [Authentication](../admin-guides/authentication.md#pinning-why-the-second-login-is-silent). |

## IdP group membership (`sessionlayer.groups.*`)

How data-plane rules, locks and session-limit policies read an identity's IdP
groups. [RBAC](../admin-guides/rbac.md#where-an-identitys-groups-come-from)
explains the snapshot these keys govern.

| Key | Type | Default | Class | Effect |
|---|---|---|---|---|
| `sessionlayer.groups.snapshot-ttl` | duration | `PT12H` | FROZEN | How long a group assertion stays fresh, measured from the token's `iat`. A group allow matches only a fresh snapshot. Minimum `PT1M`; a smaller value refuses startup. |
| `sessionlayer.groups.stale-policy` | `deny` \| `last-known` | `deny` | FROZEN | What stale or missing membership means for group-targeted deny rules, locks and session limits. `deny`: they apply. `last-known`: only the last asserted groups count, so an identity that never signed in escapes them. Group allows never match unknown membership under either value. |
| `sessionlayer.groups.max-lock-expansion` | int | `10000` | FROZEN | The most live identities the CP names in one group lock on one Gateway's lock feed; only that Gateway's sessions count. Past it that Gateway receives the lock for all its sessions (`all`). Must be at least 1. |

## Lock feed (`sessionlayer.locks.*`)

A replica pushes the lock changes made through it to the Gateways streaming from it. A change made
through another replica reaches them in the full snapshot every stream is re-sent from the database
each `resync-interval`.

| Key | Type | Default | Class | Effect |
|---|---|---|---|---|
| `sessionlayer.locks.heartbeat-interval` | duration | `PT10S` | FROZEN | Liveness beat on the lock-push stream. A Gateway that misses beats marks the feed unhealthy and forces per-channel re-validation. |
| `sessionlayer.locks.stream-buffer-capacity` | int | `512` | FROZEN | Per-connection bounded buffer of pending lock events. On overflow the stream fails so the Gateway reconnects and resyncs, never a silently dropped deny. |
| `sessionlayer.locks.resync-interval` | duration | `PT10S` | FROZEN | How often every open lock stream is re-sent a full snapshot read from the database. Bounds how long a lock created or released on one replica takes to reach Gateways streaming from another. Must be positive. |
| `sessionlayer.locks.expired-retention` | duration | `PT60S` | FROZEN | How long an expired lock stays in snapshots and in the table, so a lock that expires between two resyncs still tears its sessions down everywhere. Must be at least twice `resync-interval`, or startup fails. |
| `sessionlayer.locks.prune.enabled` | boolean | `true` | INTERNAL | Runs the scheduled delete of locks expired for longer than `expired-retention`. |
| `sessionlayer.locks.prune.interval` | duration | `PT5M` | FROZEN | Cadence of the expired-lock prune. |

## Session limits (`sessionlayer.session-limits.*`)

Cluster defaults for the three session-limit knobs, plus the lease machinery. Per-identity overrides
live in [session-limit policies](api.md).

A fresh install stores defaults of 10 concurrent sessions per identity, 8 hours per session and 15
minutes idle in the operator settings, where `PUT /v1/operator-settings` can change them. Setting one
of these keys pins that default instead: it is reconciled on every boot, the API refuses to change
it, and it must be at least 1. For a fleet used only by people, 3 concurrent sessions is the hardened
value.

| Key | Type | Default | Class | Effect |
|---|---|---|---|---|
| `sessionlayer.session-limits.default-max-concurrent` | int | unset (stored default `10`) | FROZEN | Pins the cluster-default concurrent-session cap per identity. Break-glass is exempt. |
| `sessionlayer.session-limits.default-max-session-seconds` | int | unset (stored default `28800`, 8 h) | FROZEN | Pins the cluster-default max session duration. It is a hard deadline from the moment the Control Plane first allows a session, signed into the decision context and enforced by the Gateway in every mid-session expiry mode. Re-authorization never moves it, and the grant expiry is never later than it. [Session limits](../admin-guides/session-limits.md#what-bounds-a-sessions-duration) explains how it relates to the grant expiry. |
| `sessionlayer.session-limits.default-idle-timeout-seconds` | int | unset (stored default `900`) | FROZEN | Pins the cluster-default idle timeout, signed into the decision context; the Gateway applies it tighten-only against its own idle bound. |
| `sessionlayer.session-limits.lease-extension` | duration | `PT15M` (floor `PT60S`) | FROZEN | Server-authoritative window a lease extension re-stamps a live session's lease to. Below-floor values are clamped with a warning. |
| `sessionlayer.session-limits.reaper.enabled` | boolean | `true` | INTERNAL | Runs the leaked-lease sweep. |
| `sessionlayer.session-limits.reaper.interval` | duration | `PT1H` | FROZEN | Cadence of the leaked-lease sweep. |
| `sessionlayer.session-limits.reaper.grace` | duration | = lease-extension | FROZEN | How far past a lease's expiry the sweep waits before releasing it. Floored to the lease-extension window so a Gateway's self-heal always outruns the reaper. |
| `sessionlayer.session-limits.gauge-refresh` | duration | `PT1M` | FROZEN | Refresh cadence of the fleet-wide live-lease gauge (see [Metrics](metrics.md)). |

## First-admin bootstrap (`sessionlayer.bootstrap.*`)

| Key | Type | Default | Class | Effect |
|---|---|---|---|---|
| `sessionlayer.bootstrap.enabled` | boolean | `true` | INTERNAL | Runs first-admin bootstrap at startup. Self-disables once a platform admin exists. |
| `sessionlayer.bootstrap.admin-subject` | string | none | FROZEN | An OIDC subject to provision as the initial platform admin. Unset ⇒ a printed-once bootstrap credential is generated instead. |
| `sessionlayer.bootstrap.admin-subject-kind` | string | `user` | FROZEN | The subject kind for the admin subject: `user` or `group`. |

## Break-glass (`sessionlayer.breakglass.*`)

| Key | Type | Default | Class | Effect |
|---|---|---|---|---|
| `sessionlayer.breakglass.grant-ttl` | duration | `PT1H` | FROZEN | Break-glass grant TTL (emergency access is short by design). |
| `sessionlayer.breakglass.token-ttl` | duration | `PT2M` | FROZEN | Validity of the single-use break-glass token between credential resolution and the authorization call. |
| `sessionlayer.breakglass.offline-code-count` | int | `10` | FROZEN | Default batch size for offline-code issuance. |
| `sessionlayer.breakglass.offline-code-ttl` | duration | `P90D` | FROZEN | Default offline-code lifetime. |
| `sessionlayer.breakglass.offline-code-entropy-bytes` | int | `16` | FROZEN | Offline-code entropy in bytes (16 = 128 bits). |
| `sessionlayer.breakglass.review-sla` | duration | `PT72H` | FROZEN | Advisory deadline for the mandatory post-hoc activation review. An unreviewed activation stays a standing signal. It never auto-clears. |

## API behavior

| Key | Type | Default | Class | Effect |
|---|---|---|---|---|
| `sessionlayer.idempotency.ttl` | duration | `PT24H` | FROZEN | How long a recorded `Idempotency-Key` response is replayable; after it a reused key re-executes. |
| `sessionlayer.session.terminate-lock-ttl` | duration | `PT5M` | FROZEN | Lifetime of the identity-scoped lock a session terminate pushes: long enough to reach a briefly disconnected Gateway, short enough that the identity can reconnect afterwards. |

## High availability (`sessionlayer.ha.*`)

| Key | Type | Default | Class | Effect |
|---|---|---|---|---|
| `sessionlayer.ha.presence-staleness` | duration | `PT30S` | FROZEN | How long a node-owner's last-seen may age before the owner is treated as dead (three missed 10-second Gateway heartbeats). Governs both presence takeover and the routing gate: a stale owner reads as "node offline", failing closed. |

## JIT access (`sessionlayer.jit.*`)

| Key | Type | Default | Class | Effect |
|---|---|---|---|---|
| `sessionlayer.jit.approval-window` | duration | `PT30M` | FROZEN | How long a request may sit pending before it expires unapproved. |
| `sessionlayer.jit.max-grant-ttl` | duration | `PT8H` | FROZEN | Cluster ceiling on a JIT grant's TTL (`min` of the policy's TTL and this). The grant clock starts at final approval. |
| `sessionlayer.jit.revoke-lock-ttl` | duration | `PT120S` | FROZEN | Bounded lifetime of the strict lock a revoke emits: its only job is tearing down the live session; the revoked state itself blocks re-authorization. |
| `sessionlayer.jit.lookup-timeout` | duration | `PT0.15S` | FROZEN | Bounds the usable-grant lookup Authorize now runs on every connect. A timeout degrades to "no usable grant" (never widens access) instead of a fleet-wide fail-closed deny if the JIT-request table is degraded. |
| `sessionlayer.jit.expiry.enabled` | boolean | `true` | INTERNAL | Runs the scheduled sweep that expires overdue requests. |
| `sessionlayer.jit.expiry.interval` | duration | `PT5M` | FROZEN | Cadence of the expiry sweep. |

## Machine tokens (`sessionlayer.machine.*`)

| Key | Type | Default | Class | Effect |
|---|---|---|---|---|
| `sessionlayer.machine.issuer` | string | `sessionlayer://cp` | FROZEN | The `iss` stamped into (and required on) machine tokens, and the issuer identifier of the token endpoint. Set it to this Control Plane's own `https` URL with no path, for example `https://cp.example.com`, to accept `private_key_jwt` client assertions (their `aud` must be exactly this value) and to serve RFC 8414 metadata at `/.well-known/oauth-authorization-server`. Any other value refuses every assertion as `invalid_client`, answers the metadata path with `404`, and logs a startup warning. |
| `sessionlayer.machine.audience` | string | `sessionlayer-cp-api` | FROZEN | The `aud` stamped into machine tokens. |
| `sessionlayer.machine.token-ttl` | duration | `PT5M` | FROZEN | Machine-token lifetime. |
| `sessionlayer.machine.clock-skew` | duration | `PT30S` | FROZEN | Tolerance for token expiry validation. |
| `sessionlayer.machine.max-assertion-age` | duration | `PT5M` | FROZEN | How far in the future a `private_key_jwt` client assertion's `exp` may be. A later `exp` is refused as `invalid_client`. |

## Node lifecycle (`sessionlayer.node.*`)

| Key | Type | Default | Class | Effect |
|---|---|---|---|---|
| `sessionlayer.node.enrollment-approval-required` | boolean | `false` | FROZEN | When on, a newly registered agentless node starts `pending` and is excluded from targeting until an operator activates it. |

## OIDC relying party (`sessionlayer.oidc.*`)

The user-facing OIDC login (Dashboard and SSH device flow). See
[Authentication](../admin-guides/authentication.md).

| Key | Type | Default | Class | Effect |
|---|---|---|---|---|
| `sessionlayer.oidc.enabled` | boolean | `false` | FROZEN | Whether the OIDC relying party is configured. |
| `sessionlayer.oidc.issuer` | string | none | FROZEN | The IdP issuer URL the ID token's `iss` must carry. |
| `sessionlayer.oidc.client-id` | string | none | FROZEN | This Control Plane's OIDC client id (the required `aud`). |
| `sessionlayer.oidc.client-secret` | string | none | FROZEN | The client secret, if the IdP requires one at the token endpoint. |
| `sessionlayer.oidc.redirect-uri` | string | none | FROZEN | The public auth-code callback URL. Its origin is also the single source of the device-flow verification URL, never a request `Host` header. |
| `sessionlayer.oidc.scopes` | list | `openid,profile,email` | FROZEN | Requested scopes. |
| `sessionlayer.oidc.alg-allow-list` | list | `RS256,ES256` | FROZEN | Positive JWS algorithm allow-list (`alg:none` rejected). |
| `sessionlayer.oidc.clock-skew` | duration | `PT60S` | FROZEN | Tolerance for `exp`/`iat`/`nbf`. |
| `sessionlayer.oidc.jwks-cache-ttl` | duration | `PT5M` | FROZEN | JWKS cache TTL (key rotation picked up within this window). |
| `sessionlayer.oidc.groups-claim` | string | `groups` | FROZEN | The claim mapped server-side to RBAC groups, never client-chosen. |
| `sessionlayer.oidc.identity-claim` | string | `email` | FROZEN | The claim used as the resolved identity. A token without it is refused; there is no fallback to `sub`. With `email`, the address is case-folded and composed (see [How identities are named](../admin-guides/authentication.md#how-identities-are-named)); any other claim is compared exactly. |
| `sessionlayer.oidc.require-email-verified` | boolean | `true` | FROZEN | With `identity-claim=email`, refuses a token that does not assert `email_verified=true`. `false` also accepts a token that omits the claim, for an IdP that never sends it (Microsoft Entra ID, for one), and logs a warning at startup. A token with `email_verified=false` is refused either way. |
| `sessionlayer.oidc.state-hmac-key` | string (base64) | unset (derived from the KEK) | FROZEN | HMAC key deriving the PKCE verifier and nonce from `state`. Unset, it is derived from `sessionlayer.ca.local.kek-base64`, so every replica sharing the KEK shares it and sign-ins survive a restart. Set, it must decode to at least 32 bytes or startup fails; set it only to keep in-flight sign-ins valid across a KEK change. |
| `sessionlayer.oidc.tls.ca-file` | string (path) | none | FROZEN | A PEM bundle of the CA certificates that may issue the identity provider's TLS certificate, for an IdP behind a private CA. Set, OIDC discovery, the JWKS and the token endpoint are reached through one client that trusts these certificates alone, with host name verification still on, so the bundle must cover every host the discovery document names. Nothing else in the process trusts them. Unset uses the JVM's default trust store. The Control Plane refuses to start when it is set with an `http` issuer, or when the file cannot be read or holds no certificate. The Helm chart sets it from `oidc.tls.caBundle` (a ConfigMap, mounted at `/etc/sessionlayer/oidc-ca/ca.pem`); see [Control Plane installation](../installation/control-plane.md). |

The same identity rule applies wherever an IdP token names a principal: the browser sign-in, an
IdP bearer token on the REST API, and back-channel logout. A refused sign-in writes a `denied`
`oidc.login` audit row whose `reason` is `identity_claim_missing`, `email_not_verified` or
`identity_not_accepted` (an address with a character that could pass for another, or a value
starting with `sa:`).

> **Warning:** `sessionlayer.oidc.require-email-verified=false` accepts an address the IdP has not
> verified. RBAC bindings, pins and audit rows are keyed by that address, and some IdPs let a user
> or tenant set it. Restrict who can sign in at the IdP, or key identities by an immutable claim
> (`identity-claim=sub`, or `oid` on Entra ID).

### Device flow (`sessionlayer.oidc.device.*`)

| Key | Type | Default | Class | Effect |
|---|---|---|---|---|
| `sessionlayer.oidc.device.poll-interval` | duration | `PT5S` | FROZEN | Poll interval advertised to the client. |
| `sessionlayer.oidc.device.expiry` | duration | `PT10M` | FROZEN | How long a device flow stays pending before expiring. |
| `sessionlayer.oidc.device.enforce-source-match` | boolean | `false` | FROZEN | When on, an approving-browser vs SSH source mismatch denies the flow. Off, the mismatch is flagged and audited: legitimate users often approve from a different network. |

## Recordings (`sessionlayer.recording.*`)

| Key | Type | Default | Class | Effect |
|---|---|---|---|---|
| `sessionlayer.recording.signed-url-ttl` | duration | `PT5M` | FROZEN | Lifetime of the single-object replay/export signed URL. Bytes never proxy through the Control Plane. |
| `sessionlayer.recording.retention.enabled` | boolean | `true` | INTERNAL | Runs the scheduled retention prune. |
| `sessionlayer.recording.retention.cron` | cron | `0 0 * * * *` | FROZEN | Schedule of the retention prune (hourly). |
| `sessionlayer.recording.reaper.enabled` | boolean | `true` | INTERNAL | Runs the stuck-recording reaper, which marks `failed` a recording no Gateway will finalize (its Gateway crashed, or sealing failed after the recording began) and writes a `recording.reap` audit row for each. |
| `sessionlayer.recording.reaper.stale-after` | duration | `PT1H` (floor `PT10M`) | FROZEN | A recording still `recording` is reaped once it is older than this and its session shows no sign of life for as long: the session ended that long ago, or it never ended and its lease has not been extended for that long (for a break-glass session, which holds no lease, its grant expired that long ago). Below-floor values are clamped with a warning, so a Gateway still retrying its upload and finalize is never overtaken. |
| `sessionlayer.recording.reaper.interval` | duration | `PT15M` | FROZEN | Cadence of the stuck-recording reaper. |

### WORM object store (`sessionlayer.recording.worm.*`)

The endpoint and the credential have no default. Outside development, the Control Plane refuses to
start when `endpoint` is unset, or when `access-key` or `secret-key` is the development store's
published secret or a deploy example's `REPLACE-ME` placeholder, and the failure names the variables
to set. With `sessionlayer.ca.local.allow-dev-kek=true`, and only then, an unset endpoint and
credential fall back to the development SeaweedFS (`http://localhost:8333`) and its credential, at
the lowest precedence, so anything you set still wins.

For AWS S3, set the endpoint to `https://s3.<region>.amazonaws.com` with `path-style-access=false`.
Either set both `access-key` and `secret-key`, injected from the environment, or leave both unset to
use the AWS default credential chain (an IAM role).

| Key | Type | Default | Class | Effect |
|---|---|---|---|---|
| `sessionlayer.recording.worm.endpoint` | string (URL) | none | FROZEN | The S3 endpoint of the object-lock-enabled store. Required: unset, the Control Plane refuses to start outside development. |
| `sessionlayer.recording.worm.region` | string | `us-east-1` | FROZEN | AWS region (the SDK requires one even when the store ignores it). |
| `sessionlayer.recording.worm.bucket` | string | `sessionlayer-recordings` | FROZEN | The WORM bucket encrypted recordings are written to (object lock on). |
| `sessionlayer.recording.worm.access-key` | string | none | FROZEN | Static access key. Unset or blank ⇒ the AWS default credential provider chain. The development secret or a `REPLACE-ME` placeholder is refused at startup. |
| `sessionlayer.recording.worm.secret-key` | string | none | FROZEN | Static secret key, set together with `access-key`. The development secret or a `REPLACE-ME` placeholder is refused at startup. |
| `sessionlayer.recording.worm.path-style-access` | boolean | `true` | FROZEN | Path-style addressing, used by the development SeaweedFS. Set `false` for AWS S3. |
| `sessionlayer.recording.worm.credential-ttl` | duration | `PT120S` | FROZEN | TTL of the presigned single-object upload credential: it need only cover the PUT, never the session. |
| `sessionlayer.recording.worm.tls.ca-file` | string (path) | none | FROZEN | A PEM bundle of the CA certificates that may issue the store's TLS certificate, for a store behind a private CA. Set, the Control Plane's S3 client trusts these certificates alone, and nothing else in the process trusts them: the identity provider's client has its own `sessionlayer.oidc.tls.ca-file`, and the cloud key services keep the JVM's default trust. Unset uses the JVM's default trust store. The Control Plane refuses to start when it is set with an `http` endpoint, or when the file cannot be read or holds no certificate. The Helm chart sets it from `recording.worm.tls.caBundle` (a ConfigMap, mounted at `/etc/sessionlayer/worm-ca/ca.pem`); see [Control Plane installation](../installation/control-plane.md). |

## REST security (`sessionlayer.rest-security.*`)

> **Warning:** HTTP Basic is not a first-class scheme. Enabling it is a discouraged escape hatch:
> it admits only requests from `allowed-cidrs`, the Control Plane refuses to start when it is enabled
> with an empty or unparseable list, and it logs a warning at every startup while it is on. Prefer
> the two first-class schemes (see the [API reference](api.md)).

| Key | Type | Default | Class | Effect |
|---|---|---|---|---|
| `sessionlayer.rest-security.basic-auth.enabled` | boolean | `false` | FROZEN | Enables the HTTP Basic escape hatch. |
| `sessionlayer.rest-security.basic-auth.allowed-cidrs` | list | empty | FROZEN | Source CIDRs the escape hatch is reachable from (deny-only gate). |
| `sessionlayer.rest-security.basic-auth.username` | string | none | FROZEN | The single operator username. |
| `sessionlayer.rest-security.basic-auth.password-hash` | string | none | FROZEN | BCrypt hash of the operator password, never a raw password. |

## REST client address and request deadline (`sessionlayer.web.*`)

The client address keys the authentication rate limits, gates the Basic escape hatch, correlates a
device-flow approval with its SSH source, and is the audit `sourceIp`. It is the TCP peer, unless
that peer is inside `trusted-proxies`.

| Key | Type | Default | Class | Effect |
|---|---|---|---|---|
| `sessionlayer.web.trusted-proxies` | list of CIDR | empty (trust no proxy) | FROZEN | The reverse proxies (L7 load balancer, ingress) allowed to state the client address. From a peer inside these ranges, `X-Forwarded-For` is read right to left, skipping trusted hops, and the first untrusted hop is the client; scheme, host and port come from `X-Forwarded-Proto`, `X-Forwarded-Host` and `X-Forwarded-Port`. From any other peer every forwarding header is dropped unread. The standard `Forwarded` header and `X-Forwarded-Prefix` are never read. An entry that is not a CIDR, or is shorter than `/8` (IPv4) or `/32` (IPv6), fails startup. Write a single proxy as `/32` or `/128`. |
| `sessionlayer.web.request-timeout` | duration | `PT15S` | FROZEN | Deadline on the whole REST/WebFlux request chain, matching `sessionlayer.mtls.rpc-timeout`'s own default: a query wedged past connection acquisition (a lock wait, a stalled scan) returns a clean `504` instead of hanging the caller forever. |

> **Warning:** with `trusted-proxies` empty, every client that reaches the Control Plane through a
> load balancer is keyed by the balancer's address and shares its rate-limit buckets, so one caller
> can spend the allowance for everyone. Behind a proxy, list its addresses. Any peer inside these
> ranges can name any client address, so never list a range that holds untrusted hosts, such as a
> whole pod network.

The Control Plane reads the forwarding headers itself, so the shipped
`server.forward-headers-strategy=none` stays. Any value other than `none` or `framework` fails
startup: `native` would let the HTTP server rewrite the peer address from any client's headers
before the trusted-proxy check.

## Database timeouts (`sessionlayer.database.*`)

Postgres's `statement_timeout` and `lock_timeout` on the Control Plane's own connections. The
request deadlines stop the caller waiting but not the query: without these, a statement wedged on a
lock or a stalled scan keeps its backend and its pooled connection until Postgres ends it, and a few
of them exhaust the pool. A statement ended by either bound answers as the request deadline does,
only sooner: gRPC `DEADLINE_EXCEEDED`, REST `504`.

| Key | Type | Default | Class | Effect |
|---|---|---|---|---|
| `sessionlayer.database.statement-timeout` | duration | `PT10S` | FROZEN | `statement_timeout` on every pooled runtime connection: the longest one statement may run, lock waits included. Must be shorter than `sessionlayer.mtls.rpc-timeout` and `sessionlayer.web.request-timeout`, so a request whose statement is cut short can still answer. |
| `sessionlayer.database.lock-timeout` | duration | `PT5S` | FROZEN | `lock_timeout` on every pooled runtime connection: the longest a statement may wait for any one row, table or advisory lock. At most the statement timeout. |
| `sessionlayer.database.migration.statement-timeout` | duration | `PT30M` | FROZEN | `statement_timeout` on Flyway's connection, which runs the migrations as the database owner. |
| `sessionlayer.database.migration.lock-timeout` | duration | `PT30S` | FROZEN | `lock_timeout` on Flyway's connection. A migration queued behind a long reader fails instead of holding up every query behind it, and the next start retries it. |

Every value must be at least one millisecond: Postgres reads `0` as no limit. A configuration that
breaks any of these rules fails startup. Values in `spring.flyway.init-sqls` run after the migration
bounds, so they override them.

One read is exempt from the pool's statement timeout: a page of the audit chain verification is a
single long read of up to 50,000 rows, so it runs under its request deadline,
`sessionlayer.web.request-timeout`, instead.

## Audit (`sessionlayer.audit.*`)

| Key | Type | Default | Class | Effect |
|---|---|---|---|---|
| `sessionlayer.audit.search.default-window` | duration | `P90D` | FROZEN | Time window applied to an audit search with no explicit lower bound (keeps partition pruning effective). |
| `sessionlayer.audit.search.max-window` | duration | `P366D` | FROZEN | Widest explicit search range accepted; wider is a `422`. |
| `sessionlayer.audit.partition-maintenance.enabled` | boolean | `true` | INTERNAL | Runs the scheduled audit-partition maintenance. |
| `sessionlayer.audit.partition-maintenance.cron` | cron | `0 0 3 1 * *` | FROZEN | Schedule of partition maintenance (monthly). |

## CA key encryption and cold start

| Key | Type | Default | Class | Effect |
|---|---|---|---|---|
| `sessionlayer.ca.local.kek-base64` | string (base64) | none | FROZEN | The key-encryption key wrapping local-backend CA private keys. Production must set it (32 bytes, base64). |
| `sessionlayer.ca.local.kek-reference` | string | none | FROZEN | An operator-visible label for the KEK in use. |
| `sessionlayer.ca.local.allow-dev-kek` | boolean | `false` | INTERNAL | Marks the deployment as development: allows starting with the built-in dev KEK, and with a published database password (the shipped `cp_runtime` or `sessionlayer`, or a deploy example's `REPLACE-ME` placeholder, compared ignoring case and surrounding blanks) in `spring.r2dbc.password`, `spring.flyway.password` or `spring.flyway.placeholders.cpRuntimePassword`. It also enables the WORM development fallback: an unset `sessionlayer.recording.worm.endpoint`, `access-key` or `secret-key` takes the development SeaweedFS's value (`http://localhost:8333` and its published credential) at the lowest precedence, so anything set still wins. Without the flag, the Control Plane refuses to start with the dev KEK, with a published database password, with no WORM endpoint, or with a WORM access or secret key that is the published development secret or starts with `REPLACE-ME`, compared the same way (fail closed). |
| `sessionlayer.ca.provision-timeout` | duration | `PT10S` | FROZEN | Wall-clock bound on provisioning one incoming CA key during a rotation, whatever the backend. A key service that is slow rather than down makes the rotate call fail with a named refusal once this elapses, rather than hang. Independent of each backend's own HTTP timeouts, which cannot bound a response that trickles. Took over this role from `sessionlayer.ca.azure.timeout`; see [Upgrades](../operations/upgrades.md#renamed-configuration-properties). |
| `sessionlayer.ca.sign-timeout` | duration | `PT8S` | FROZEN | Wall-clock budget of one signature by a key service (`azure_keyvault`, `aws_kms` or `vault`). A signature still running at the budget fails as a retryable outage, which a Gateway retries on another replica. Must be positive and shorter than `sessionlayer.mtls.rpc-timeout`, and each enabled key service's timeout and retries must fit inside it, or the Control Plane refuses to start. A session or host CA rotation's drain also waits this much longer, for a signature in flight at the promote. |
| `sessionlayer.coldstart.enabled` | boolean | `true` | INTERNAL | Provisions operator settings and the three SSH CAs at startup, exactly once, idempotently. |
| `sessionlayer.coldstart.timeout-seconds` | long | `60` | INTERNAL | Bound on cold-start provisioning; a stuck provisioner crashes the boot rather than hanging it. |

> **Warning:** `sessionlayer.ca.local.allow-dev-kek=true` is for development and tests only. With
> the dev KEK anyone holding the database can unwrap your CA keys. Production sets a real
> `sessionlayer.ca.local.kek-base64`. See [Production hardening](../security/hardening.md).

## Azure Key Vault CA backend (`sessionlayer.ca.azure.*`)

Adopts a `user`, `session`, or `host` CA onto Azure Key Vault; unset, every CA stays on `local`. See
[Certificate authorities](../admin-guides/certificate-authorities.md#adopt-key-vault-for-a-ca) for
the adoption procedure and the minimum Azure role.

| Key | Type | Default | Class | Effect |
|---|---|---|---|---|
| `sessionlayer.ca.azure.enabled` | boolean | `false` | FROZEN | Whether the Azure Key Vault CA backend is configured on this Control Plane. Off, `azure_keyvault` is refused with a `422` naming this property. |
| `sessionlayer.ca.azure.vault-uri` | string (URL) | none | FROZEN | The one vault this Control Plane signs in. Required when `enabled=true`; must be an absolute `https://` URL, or startup fails naming the property. A `keyReference` naming any other vault is refused - this is an allow-list anchor, not just a connection string. |
| `sessionlayer.ca.azure.credential` | enum | `DEFAULT` | FROZEN | Which `azure-identity` credential builds the vault's token: `DEFAULT` (the standard Azure credential chain), `MANAGED_IDENTITY`, or `WORKLOAD_IDENTITY`. |
| `sessionlayer.ca.azure.client-id` | string | none | FROZEN | Pins the managed/workload identity's client id, for a host with more than one attached. |
| `sessionlayer.ca.azure.timeout` | duration | `PT10S` | FROZEN | The HTTP client's connection and response timeout on every call to the vault. The provisioning step of a rotation is bounded separately by `sessionlayer.ca.provision-timeout`. |

## AWS KMS CA backend (`sessionlayer.ca.aws.*`)

Adopts a `user`, `session`, or `host` CA onto AWS KMS; unset, every CA stays on `local`. See
[Certificate authorities](../admin-guides/certificate-authorities.md#adopt-aws-kms-for-a-ca) for
the adoption procedure and the minimum IAM policy.

| Key | Type | Default | Class | Effect |
|---|---|---|---|---|
| `sessionlayer.ca.aws.enabled` | boolean | `false` | FROZEN | Whether the AWS KMS CA backend is configured on this Control Plane. Off, `aws_kms` is refused with a `422` naming this property. |
| `sessionlayer.ca.aws.region` | string | none | FROZEN | The region this Control Plane signs in. Required when `enabled=true`; matched against `[a-z0-9-]+`, or startup fails naming the property. |
| `sessionlayer.ca.aws.account-id` | string | none | FROZEN | The AWS account the signing key lives in. Required when `enabled=true`; exactly 12 digits. |
| `sessionlayer.ca.aws.partition` | enum | `aws` | FROZEN | `aws`, `aws-us-gov`, or `aws-cn`. |
| `sessionlayer.ca.aws.endpoint-override` | string (URL) | none | INTERNAL | Sends every KMS call to this endpoint instead of the region's. Requires `allow-endpoint-override=true` whatever the scheme. Must be an absolute URL with a host, and `https` unless `allow-insecure-endpoint=true` is set as well; no other scheme is ever accepted. |
| `sessionlayer.ca.aws.allow-endpoint-override` | boolean | `false` | INTERNAL | Required for any `endpoint-override` at all. Development and tests only. |
| `sessionlayer.ca.aws.allow-insecure-endpoint` | boolean | `false` | INTERNAL | Required in addition to `allow-endpoint-override` for a plaintext (`http`) endpoint. Development and tests only. |
| `sessionlayer.ca.aws.timeout` | duration | `PT10S` | FROZEN | Applied to the KMS client four ways: connection timeout, socket timeout, API-call timeout, and per-attempt timeout. The provisioning step of a rotation is bounded separately by `sessionlayer.ca.provision-timeout`. |

`region`, `account-id` and `partition` are an allow-list anchor, not connection details: a
`keyReference` naming any other account, region or partition is refused, so a `config.ca_config`
row written by a compromised database cannot redirect signing to an account an attacker controls.
There is no credential property. Credentials come from the standard AWS provider chain, so no
secret, token or key material belongs in this configuration.

> **Warning:** an endpoint override is a trust decision, not a routing one, which is why setting
> one at all takes an explicit opt-in and the scheme is the smaller question. Whoever answers that
> endpoint supplies the public key the CA is pinned to at adoption, so the signature verification
> that pinning buys you cannot bound a redirect it was bootstrapped through. They also receive the
> credentials SigV4 signs each request with, which under IRSA or an instance profile is a live
> session token. An `https://` host you do not control is the dangerous case, not merely a
> plaintext one. Leave both flags off and `endpoint-override` unset in production, and let the
> region resolve the endpoint.

A Control Plane that starts with an override in effect logs a WARN naming the endpoint, so one
that outlives the test deployment it was added for is visible in the log rather than only in the
configuration.

## Vault and OpenBao CA backend (`sessionlayer.ca.vault.*`)

Signs through a HashiCorp Vault or OpenBao SSH secrets engine. Unset, a `vault` CA is refused, never
signed locally. The Control Plane only verifies an operator-owned mount and role, and calls
`POST /v1/<mount>/sign/<role>` with the public key: it never calls `/issue`, and never creates or
changes anything in Vault. A `vault` CA's `keyReference` is `<mount>/roles/<role>`.

| Key | Type | Default | Class | Effect |
|---|---|---|---|---|
| `sessionlayer.ca.vault.enabled` | boolean | `false` | FROZEN | Whether the Vault backend is configured on this Control Plane. |
| `sessionlayer.ca.vault.address` | string (URL) | none | FROZEN | The one server this Control Plane signs with, as `scheme://host[:port]` with no path: the Control Plane adds `/v1/`. Required when `enabled=true`, `https` unless `allow-insecure-endpoint` is set, and refused with userinfo in it. A `keyReference` names only a mount and role inside this server. |
| `sessionlayer.ca.vault.namespace` | string | none | FROZEN | Vault Enterprise, HCP or OpenBao namespace, sent as `X-Vault-Namespace`. A mount is known by its full path: `ssh` in namespace `ns1` is `ns1/ssh`. |
| `sessionlayer.ca.vault.tls.ca-file` | path | the JVM trust store | FROZEN | PEM bundle of the CAs that may issue the Vault server's TLS certificate. Refused with an `http` address. |
| `sessionlayer.ca.vault.allow-insecure-endpoint` | boolean | `false` | INTERNAL | Allows an `http` address. Development and tests only: the token and every certificate request cross the network in the clear. |
| `sessionlayer.ca.vault.timeout` | duration | `PT10S` | FROZEN | Bounds the connection and each whole call. Must be positive. |
| `sessionlayer.ca.vault.auth.method` | `token` \| `approle` | `token` | FROZEN | How the Control Plane authenticates to Vault. |
| `sessionlayer.ca.vault.auth.token` | string (secret) | none | FROZEN | `method=token`: the token. Exactly one of `token` and `token-file`. |
| `sessionlayer.ca.vault.auth.token-file` | path | none | FROZEN | `method=token`: a file holding the token, re-read on every call, so a Vault Agent sink or a rotated mounted secret is picked up without a restart. |
| `sessionlayer.ca.vault.auth.approle.mount` | string | `approle` | FROZEN | `method=approle`: the AppRole auth mount path. |
| `sessionlayer.ca.vault.auth.approle.role-id` | string | none | FROZEN | `method=approle`: the role id. Required. |
| `sessionlayer.ca.vault.auth.approle.secret-id` | string (secret) | none | FROZEN | `method=approle`: the secret id. Exactly one of `secret-id` and `secret-id-file`; it must allow repeated use. |
| `sessionlayer.ca.vault.auth.approle.secret-id-file` | path | none | FROZEN | `method=approle`: a file holding the secret id. |
| `sessionlayer.ca.vault.user-cert.key-id-pattern` | regex | none | FROZEN | For a user-facing CA on Vault: an anchored (`^...$`) pattern over the certificate's key id with exactly one capture group, the identity. Required before a user-facing CA can be adopted onto Vault. |
| `sessionlayer.ca.vault.user-cert.identity-prefix` | string | empty | FROZEN | Prepended to the captured identity. At most 64 characters, no whitespace or control characters. |

With `method=approle`, the Control Plane logs in for a token, caches it for three quarters of its
lease, and logs in again on expiry or refusal. Prefer the file forms of the credentials: a value in
a property ends up wherever the environment does. A credential file must not be readable by other
users (mode `0600` or `0400`; a Kubernetes secret volume needs `defaultMode: 0400`); a group-readable
file logs a warning once. No credential is ever logged or put in an error message.

The minimum Vault policy is `read` on `<mount>/config/ca` and `<mount>/roles/<role>`, `update` on
`<mount>/sign/<role>`, and on OpenBao, when the role pins an `issuer_ref`, `read` on
`<mount>/issuer/*`.

The key id Vault writes into a user certificate names the signing token, not a person: for example
`oidc-alice@corp.example`, `userpass-bob`, and `approle` for every holder of an AppRole. The
`key-id-pattern` is the boundary that decides which key ids become which SessionLayer identity. A key
id that does not match, captures nothing, or is generic (`approle`, `token`, `root`, or Vault's
default `vault-...`) resolves to no one. The role's `key_id_format` must include
`{{token_display_name}}` and neither `{{role_name}}` nor `{{public_key_hash}}`.

> **Warning:** Vault's display name is `<auth mount path>-<name>`, so a pattern that anchors only the
> mount prefix, `^oidc-(.+)$`, also admits any auth mount whose path starts with it: an AppRole at
> `auth/oidc-alice` signs as `oidc-alice`. Anchor the identity's own shape too, for example
> `^oidc-([^@\s]+@corp\.example)$`, and grant `sign` on the user-facing role only to the intended
> auth method's policy. A machine needs a role of its own whose `key_id_format` names it, such as
> `machine-build01-{{token_display_name}}`, and a pattern that admits it.

## External user CA (`sessionlayer.ca.external.*`)

The user CA can be an outside CA the Control Plane only trusts, such as step-ca or a Vault or
OpenBao SSH engine it holds no credentials for: rotate the user CA onto `backend: external` with
the CA's ECDSA public key line as `keyReference`. Nothing is configured to reach it, because
nothing is read from it. See [Trust an external user CA](../admin-guides/certificate-authorities.md).

| Key | Type | Default | Class | Effect |
|---|---|---|---|---|
| `sessionlayer.ca.external.user-cert.key-id-pattern` | regex | none | FROZEN | An anchored (`^...$`) pattern over the key id of a certificate the external CA issued, with exactly one capture group, the identity. Required before the user CA can move onto `external`. |
| `sessionlayer.ca.external.user-cert.identity-prefix` | string | empty | FROZEN | Prepended to the captured identity. At most 64 characters, no whitespace or control characters. |

The rules are the Vault ones above: a key id that does not match, captures nothing, or is generic
(`approle`, `token`, `root`, or Vault's default `vault-...`) resolves to no one, and so does a
capture naming a service account (`sa:`) or an address that could pass for another. The Control
Plane cannot see how the external CA chooses key ids, so anchor the identity's own shape, and issue
user certificates from that CA only where the key id comes from an authenticated identity.

## Next

- [Gateway configuration](config-gateway.md)
- [Agent configuration](config-agent.md)
- [Install the Control Plane](../installation/control-plane.md)
- [Production hardening](../security/hardening.md)
