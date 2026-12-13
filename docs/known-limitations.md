# Known limitations

These are the limits of SessionLayer 1.0.0: what it does not do, and what ships labelled
EXPERIMENTAL, outside the compatibility promise. Each entry says what it means for you and what to
do instead.

## Not in 1.0

### No upgrade from 0.0.x

1.0.0 is a fresh install. 0.0.x databases, node and Gateway enrolments, and identities are not
migrated, and no 1.0 component or tool reads SLREC1 recordings, the format 0.0.x wrote.

Impact: an upgrade from 0.0.x is a new deployment. Recordings made before 1.0 stay readable only
with 0.0.x tooling.

Workaround: install 1.0 alongside the old deployment, re-enroll nodes and Gateways, and keep a
0.0.x copy of the decrypt tool for as long as you retain pre-1.0 recordings. See
[Upgrades](operations/upgrades.md).

### No pre-1.0 protocol peers

gRPC protocol 1.0 is retired. The Control Plane, Gateway and Agent speak gRPC protocol 1.1 only,
and N-1 support starts with 1.1.

Impact: a 0.0.x Gateway or Agent cannot talk to a 1.0 Control Plane.

Workaround: run 1.0 components together.

### No externally anchored audit root

Audit events are hash-chained and recordings sit in object-locked storage, but the chain has no
anchor outside your database.

Impact: someone with write access to the audit database and its backups can rewrite history
consistently. Only a copy held elsewhere, such as your SIEM's, shows the change.

Workaround: forward audit events to a SIEM you control, and restrict database superuser access.
See [Audit](admin-guides/audit.md) and the [trust model](security/trust-model.md).

### No GitOps reconciler

There is no Git reconciler, no `origin=git`, and nothing reverts drift.

Impact: configuration changes through the REST API or the Dashboard only.

Workaround: drive the [REST API](reference/api.md) from your own pipeline.

### IdP group changes reach SSH access at the next login

Group membership for SSH access comes from the user's last OIDC login, web or device flow, and
counts as fresh for `sessionlayer.groups.snapshot-ttl` (12 hours by default). When membership is
unknown or stale, group allows do not match, and group denies, locks and limits still apply.

Impact: removing someone from an IdP group does not end their SSH access until their snapshot goes
stale or they sign in again.

Workaround: use a [lock](admin-guides/locks.md) for immediate denial.
`GET /v1/group-snapshots?state=stale` lists the identities whose membership is stale, who must sign
in again. See [RBAC](admin-guides/rbac.md).

### The REST API does not accept client certificates

mTLS is the scheme of the gRPC plane between the Control Plane, Gateways and Agents, not of the REST
API.

Impact: a REST client cannot authenticate with a certificate.

Workaround: machines use OAuth client credentials, preferably `private_key_jwt`. See
[Authentication](admin-guides/authentication.md#machine-identities).

### No machine-token-to-SSH exchange

A machine's OAuth token authenticates it to the REST API only.

Impact: a service account cannot open an SSH session with its token.

Workaround: give the machine a short-lived user certificate from a user CA the Gateway trusts, such
as a Vault-issued one, or an admin-provisioned pin, whose TTL is at most
`sessionlayer.authz.max-grant-ttl` (one hour by default). See
[Authentication](admin-guides/authentication.md#machine-identities).

### No node host-certificate issuance

The platform does not issue host certificates to nodes. A node's host identity is verified against
its pinned host key, or against a host certificate you register.

Impact: each node's host key is pinned at enrollment, and a node that changes its host key needs
its anchor updated.

Workaround: pin the host key when you enroll the node. See [Nodes](admin-guides/nodes.md).

### `policy_epoch` is reserved

The decision context carries `policy_epoch`, which is always `0` in 1.0.

Impact: a decision does not record which policy version it was made under.

Workaround: policy changes take effect through `decision_ttl` re-validation (45 seconds by default)
and locks, which apply at once.

### Agents do not report labels, and agentless node health is unknown

Node labels come from the Control Plane's node policy, never from the Agent. An agentless node's
health is always `unknown`, or `unhealthy` while it has no host anchor, and a session does not
change it.

Impact: you cannot target nodes by labels the node reports about itself, and the Control Plane
holds no liveness signal for agentless nodes.

Workaround: assign labels with node policies, and monitor agentless nodes with your own checks.
See [Nodes](admin-guides/nodes.md).

### A Gateway crash loses the recordings of sessions in flight

A recording is uploaded when its session ends. Until then it lives on the Gateway, in a spool file
of sealed frames from its first second on. After a crash, the restarted Gateway moves the spool
files it finds into `<spool_dir>/quarantine/` and uploads none of them.

Impact: a Gateway crash keeps what its open sessions did out of the WORM store. The sessions end with
the Gateway, so nothing runs unrecorded; the Control Plane marks the recordings `failed` and writes a
`recording.reap` audit event for each. A quarantined file holds the recording up to its last timer
flush, at most one second before the crash, sealed under the customer recording key. The offline
decrypt tool's `--forensic` mode releases only its verified prefix, up to the last complete record,
labelled INCOMPLETE and, unless the tool reports it `ANCHORED`, NOT AUTHENTICATED against the Control
Plane's record, with exit status `9`.

Workaround: stop Gateways with `SIGTERM`, which drains sessions and finalizes their recordings. The
Gateway's structured log and the node's `sshd` log still show what happened. See
[Session recording](admin-guides/session-recording.md#when-a-recording-is-lost).

### `strict: false` lets sessions run unrecorded

Recording is strict by default: no recording, no session. The Gateway setting
`ssh.recorder.strict: false` turns that off.

Impact: with `strict: false`, a session whose recording cannot start, or fails mid-session, runs
unrecorded, with only a warning in the Gateway's log. A session the recording spool has no room for
is still refused.

Workaround: keep the default. Break-glass sessions are recorded strictly whatever the setting says.

### Recordings carry no channel id

Concurrent channels of one session interleave in one recording stream, and an exec command is
recorded as an input event.

Impact: a replay of a session that ran several channels at once shows their output interleaved.

Workaround: none in 1.0. The file-transfer and port-forward audit events identify those channels
separately. See [Audit events](reference/audit-events.md).

### A crashed Gateway's sessions keep counting against session limits

A session's lease frees its slot when the Gateway ends the session. When a Gateway crashes, its
sessions' leases stay until they lapse: at the grant's expiry or, for a session that had run past
its grant, up to `sessionlayer.session-limits.lease-extension` (15 minutes by default) after the
Gateway last extended it. The Control Plane's session-lease reaper then ends those sessions as
`abandoned`, with a `session.end` audit event.

Impact: a user whose sessions ran through a crashed Gateway can hit their concurrent-session limit
until those leases lapse.

Workaround: release a stuck lease with `POST /v1/session-leases/{sessionLeaseId}/release`, which
needs `lock:write` and an audited `reason`. See [API](reference/api.md) and
[Session limits](admin-guides/session-limits.md).

### A lock denies, but does not delete pins

A lock refuses new sessions and tears down live ones. It does not revoke the identity's pinned keys.

Impact: once the lock is released, the identity's pins work again without a fresh login.

Workaround: to withdraw an identity's standing access, lock it first, then revoke its pins, all
of them in one call with `DELETE /v1/pins?identity=<identity>`. A pin revoke alone does not end
sessions already open on it. See [Authentication](admin-guides/authentication.md).

### The Dashboard has no RP-initiated logout

Signing out of the Dashboard ends its own session only.

Impact: the IdP session stays signed in.

Workaround: sign out at your IdP as well.

### No CA-rotation trigger for Agent identities

There is no surface for rotating the internal mTLS CA that issues Agent identities.

Impact: an Agent renews its identity on its own schedule only.

Workaround: send the Agent `SIGHUP` to renew its identity at once. See
[Agent configuration](reference/config-agent.md).

### No incident CA

Signing fails closed when a CA signer is unavailable, and there is no standby incident CA to take
over.

Impact: while a signer is down, no new session starts, break-glass included.

Workaround: keep the CA backend highly available, and keep the node's native SSH or console access
as your recovery path. See [Certificate authorities](admin-guides/certificate-authorities.md).

### The Agent does not manage `TrustedUserCAKeys`

Nodes trust the session CA through their `TrustedUserCAKeys` file, which you install with your own
configuration management. The Agent does not write it, and the Control Plane cannot see it.

Impact: in a session CA rotation, the earliest safe promote is when your distribution of the
incoming key has reached every node. A promote before that refuses sessions on the nodes that do not
trust the new key yet.

Workaround: write every key in `trusted` (`GET /v1/cas/session/public-key`) to every node, and
promote only once that has landed. The incoming CA's `trustedSince`, and the `ca.promote` audit
detail `incomingTrustedForSeconds`, say how long its key had been exported. See
[Certificate authorities](admin-guides/certificate-authorities.md).

### NATS is the only coordination backend

Other coordination backends exist only as an extension point. NATS must run behind a TLS and
authentication sidecar with subject authorization.

Impact: HA mode needs NATS plus a sidecar beside each Gateway.

Workaround: follow [The NATS bus in production](admin-guides/high-availability.md#the-nats-bus-in-production).

### Relay cap

An owning Gateway carries at most 8 relayed sessions to one node at a time. The limit is fixed.

Impact: the ninth concurrent session to one node that must be relayed through its owning Gateway is
refused.

Workaround: none in 1.0. Sessions that do not need a relay, because they enter at the owning
Gateway, are not counted. See [High availability](admin-guides/high-availability.md).

### One Gateway per Agent endpoint name

An Agent matches a dial-back to the Gateway it dialled by `host:port`, and dial-back tokens are
valid only at the issuing Gateway.

Impact: several Gateways behind one load-balanced name do not work for Agents.

Workaround: give each Gateway its own endpoint name, set its `ssh.agent.advertise_url` to exactly
the endpoint configured on the Agent, and list each Gateway on the Agent. See
[Install the Agent](installation/agent.md).

### JIT grants have no source-IP condition

A JIT grant cannot be limited to a source address. A source-IP deny rule still wins over it.

Impact: an approved JIT request admits the requester from any address.

Workaround: add deny rules with a source-IP condition for the nodes that need one. See
[JIT access](admin-guides/jit-access.md).

### OTP rate limiting is per source address

OTP verification is rate-limited per client address, an IPv6 client per `/64`.

Impact: users behind one NAT share a bucket and can exhaust it for each other.

Workaround: raise `sessionlayer.auth.otp-verify.max` for a large NAT. See
[Control Plane configuration](reference/config-control-plane.md).

### Pre-authentication limits can be filled from many source addresses

The Gateway limits SSH connections that have not authenticated yet, the way OpenSSH's
`MaxStartups` and `PerSourceMaxStartups` do. New ones are dropped at random from
`ssh.max_startups.begin` (64), all are dropped at `ssh.max_startups.full` (256), and one source
netblock (`ssh.per_source_netblock_size`: an IPv4 /32, an IPv6 /64) holds at most
`ssh.per_source_max_startups` (10). A connection that has not finished its key exchange within
`ssh.handshake_timeout_secs` (10), or authenticated within `ssh.login_grace_secs` (120;
`ssh.device_flow_login_grace_secs`, 300, once a device flow starts), is closed.

Impact: an attacker with enough source netblocks, about 26 IPv4 addresses or one IPv6 /56,
can keep the global limit full and refuse new logins while the attack lasts. Established
sessions are not affected, and nothing is accessed. This is a bounded denial of service, the
same trade-off OpenSSH makes.

Workaround: put the SSH port behind network-level rate limiting or a firewall that limits
connections per source, restrict it with `ssh.source_ip_allowlist` where clients come from
known networks, and tune the limits for your load. See
[Gateway configuration](reference/config-gateway.md).

### The REST API ignores unknown fields in a request body

The Control Plane's REST create and update endpoints drop JSON fields they don't
recognise instead of refusing them, although the API contract declares
`additionalProperties: false`.

Impact: a mistyped field name is lost without an error. For example, `source_cidr`
instead of `sourceCidr` on a key pin, an OTP or a break-glass credential creates it
without the source-address restriction you meant to set. The request still answers
`201`.

Workaround: after creating or changing a restricted credential or rule, read it back
(`GET`) and check that every restriction is present. Use the field names exactly as in
the [REST API reference](reference/api.md). A later release refuses unknown fields
with `400`.

### No automated credential rotation, and no break-glass FIDO2 attestation

Service-account credentials rotate by overlap only, and break-glass security keys are not checked
for attestation.

Impact: rotation is a manual issue, deploy and revoke, and a break-glass key's make is not
verified.

Workaround: track `expiringSoon` on `GET /v1/service-accounts/{serviceAccountId}/credentials` to
plan rotations, and register break-glass keys from devices you control.

### The end-to-end latency objective is unmeasured

The objective of at most one second at the 95th percentile, from SSH authentication to a shell, has
no load harness yet. The Control Plane's authorization and signing latencies are measured and
alerted on.

Impact: end-to-end session-establishment latency is not proven.

Workaround: watch `sessionlayer.session.establishment` and `sessionlayer.cert.sign`. See
[Metrics](reference/metrics.md).

### User certificates restricted to one command are refused

A user certificate that carries the `force-command` critical option is refused, whichever user CA
signed it. Nothing in the session path would enforce the command, and OpenSSH refuses a certificate
whose critical options it will not enforce. `source-address` is enforced and stays accepted.

Impact: a certificate your CA restricted to one command, such as a CI or backup key, cannot log in
through SessionLayer. The refusal is audited as `usercert.resolve`, outcome `denied`, reason
`force_command_not_supported`.

Workaround: issue such keys a certificate without `force-command`. Grant the login only the
capabilities it needs in a data-plane rule, for example `exec` without `shell` or port forwarding,
and confine the command on the node itself, with a restricted shell or command wrapper for that
Linux account: `exec` alone still runs any command the account may run.

### External user CAs are ECDSA only

An external user CA (`backend: external`) must have an ECDSA key: P-256, P-384 or P-521. An
Ed25519 or RSA CA key is refused with a `422`.

Impact: a step-ca, Vault or OpenBao user CA on an Ed25519 or RSA key cannot be trusted as it is.
Vault and OpenBao SSH engines generate RSA keys unless told otherwise.

Workaround: give the external CA an ECDSA key (for Vault or OpenBao, `key_type=ec key_bits=256`),
or keep using pins, OTP or device flow for those users. Ed25519 and RSA external CAs are planned for
1.x.

### Some operator-supplied ECDSA P-256 host keys are refused

The Gateway refuses an OpenSSH ECDSA P-256 host key whose private scalar is encoded in 31 bytes or
fewer, which is about 1 in 256 P-256 keys. The limit is in the upstream `ssh-key` library the
Gateway reads keys with. It fails safe: the Gateway stops at startup with a host key error that ends
in `length invalid`. Only a key you supply in `ssh.host_key_path` is affected. When that file is
missing, the Gateway generates an Ed25519 key, which is not.

Impact: a Gateway given such a host key does not start.

Workaround: use an Ed25519 host key, or generate a new P-256 key and check that the Gateway starts
with it. See [Gateway configuration](reference/config-gateway.md).

### Cloud KMS backends are validated against emulators

The AWS KMS and Azure Key Vault CA backends are tested against API emulators (local-kms and Lowkey
Vault), not live cloud accounts.

Impact: a provider behaviour the emulators do not reproduce is untested.

Workaround: validate a CA backend in your own account before relying on it, for example by signing
a session in a staging deployment.

### The pre-GA soak is reduced-scale

The pre-GA soak ran on a single 2-CPU, 7 GB host using kind, for 48 hours with the Control
Plane's time-driven lifecycles accelerated: identity certificates of 2 hours instead of 24, and
faster reapers and scheduled jobs. That gave more certificate renewals and drill rounds than 7
days at the defaults. It shows stability and the lock, quarantine, Control Plane kill and drain
drills under a small synthetic load.

Impact: it does not show production-scale capacity, behaviour across real failure domains, or
performance. Its session volume is that of 48 hours at the small load, and memory and storage
growth were judged by their trend, so a leak that appears only after several days at that rate
would not have shown.

Workaround: run your own load and failure tests at your scale before production. See
[Capacity planning](operations/capacity-planning.md).

### Two Gateway dependencies are unmaintained upstream

The Gateway's dependency audit (`cargo audit` and `cargo deny`) ignores two
RustSec notices of the informational kind, on purpose:

- RUSTSEC-2026-0543: `chrono` is unmaintained. The Gateway gets it through
  `russh-util` and `serde_with`, and no semver-compatible alternative exists.
- RUSTSEC-2026-0440: `astral-tokio-tar` is unmaintained. It is a test-only
  dependency of `testcontainers` and is not in the released binary or image.

Neither notice reports a vulnerability. Impact: none known today, but a
vulnerability found later in either crate would get no upstream fix. A later
release replaces or drops both.

## Fixed in 1.0.1

These applied to Gateway 1.0.0 and are fixed in the Gateway's 1.0.1 patch release. The other
components are unchanged at 1.0.0.

### Gateway 1.0.0: the privilege drop broke recording on bare metal

A 1.0.0 Gateway with `hardening.run_as_user` set refused every session with
`session cannot start: recording unavailable`, and logged
`recording setup failed ... Permission denied (os error 13)`. It created its data directory's
contents as root before the drop, and the systemd unit gives root no capability to reach files it
does not own, so whichever user owned `data_dir`, one side of the drop could not use it. Container
deployments were not affected.

Gateway 1.0.1 takes its sockets and hands `data_dir` to the user as root, then drops before it
opens `data_dir`. Upgrade the Gateway to 1.0.1 before you set `run_as_user`. See
[Install the Gateway](installation/gateway.md#turn-on-the-hardened-profile).

### Gateway 1.0.0: an ECDSA host-key anchor failed on a node that also had an Ed25519 key

A 1.0.0 Gateway asked every node for an Ed25519 host key first, whatever the node's anchor. A node
anchored by its ECDSA key that also had an Ed25519 key presented the Ed25519 one, and every session
to it aborted at host verification. Gateway 1.0.1 asks for the anchored key types first, so any of
a node's host keys can be its anchor. See [Nodes](admin-guides/nodes.md).

## Experimental in 1.0

These ship, labelled, outside the compatibility promise: they can change or go in any minor release.

| Feature | Notes |
|---|---|
| ProxyJump (`ssh.proxy_jump.enabled`, off by default) | Each hop is authorized against rules and locks before the Gateway asks for its host certificate. While enabled, `ssh -L` is unavailable, jump hops skip per-channel admission, hops are outside the connection caps and each gets a fresh authentication-attempt budget, and an identity whose only access is break-glass cannot use ProxyJump: it connects without `-J`. Clients must trust the host CA with an `@cert-authority` line. See [Gateway configuration](reference/config-gateway.md). |
| OIDC back-channel logout (`POST /v1/auth/backchannel-logout`) | Under the default email identity claim, most logout tokens name no one, and the request is refused. See [Authentication](admin-guides/authentication.md). |
| The Gateway↔Gateway relay wire protocol, and the Gateway counters `peer_relays_*`, `presence_*` and `node_unreachable` | See [Metrics](reference/metrics.md). |
| The audit forwarder's JSON format, and the Gateway log's `outcome=` vocabulary | See [Audit](admin-guides/audit.md). |
| The Agent `update` subcommand, `io_backend: uring`, and `sessionlayer-gateway io-backend` | `uring` changes no I/O in shipped builds. See [Agent configuration](reference/config-agent.md) and [Gateway configuration](reference/config-gateway.md). |

## See also

- [FAQ](faq.md)
- [Trust model](security/trust-model.md)
- [Upgrades](operations/upgrades.md)
- [Production hardening](security/hardening.md)
