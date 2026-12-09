# Audit events

Everything security-relevant lands in one correlated, append-only audit stream: SSH-session events
and web/admin events side by side, hash-chained for tamper evidence, searchable through the
[API](api.md) and the Dashboard. This page catalogs the event record, the search dimensions, and
every event kind the Control Plane emits. The catalog follows `contracts/audit/actions.md` in the
Contracts repository, the closed list of `action` values.

## The event record

| Field | What it holds |
|---|---|
| `id` | The event's UUID (time-ordered). |
| `occurredAt` | When the action happened (RFC 3339). |
| `actor` | The acting identity: a user, a service account, a Gateway id, or `system`. |
| `subject` | What the action targeted (an identity, a resource id, a permission). |
| `action` | The event kind, from the catalog below (for example `lock.create`). |
| `outcome` | The per-action result. A closed set of four: `success`, `denied`, `failure`, `error`. A denial is `denied`, never `deny`. |
| `correlationId` | The join key reconstructing one full path: approve → connect → run → replay. For a session it is the JIT request id, the break-glass activation id, or the session id. |
| `sessionId` / `nodeId` | The session and node the event belongs to, where applicable. |
| `nodeLabels` | Snapshot of the node's labels at event time (so label searches match history, not current state). |
| `sourceIp` | The client source IP, where applicable. |
| `accessModel` | `standing`, `jit`, or `breakglass`, where applicable. |
| `capabilities` | The session's granted capability set, where applicable. |
| `detail` | A small, secret-free key/value map of action-specific context; config changes carry before/after state. |

Two more columns exist for integrity, not searching: each row carries the previous row's hash and
its own record hash, forming a chain that `GET /v1/audit-chain/verification` verifies
([Audit](../admin-guides/audit.md#verify-the-chain)). The stream is append-only: a database trigger
rejects updates and deletes, and searching never mutates it.

## Searching and alerting

You can filter on every dimension an operator plausibly pivots on: `actor`, `subject`, `action`,
`outcome`, `sessionId`, `nodeId`, node label (`key=value`, repeatable, ANDed), `sourceIp`,
`capability`, `accessModel`, a time range, and `correlationId`. See the
[API reference](api.md) for the exact query parameters and [Audit](../admin-guides/audit.md) for
worked searches. Search results are filtered to the caller's RBAC scope.

For alerting, forward the stream to your SIEM through the pluggable forwarder seam (below) and key
alerts on `action` + `outcome`. Two events are designed as high-priority signals:

> **Warning:** alert on `breakglass.authenticated` (someone used the emergency path; the alert
> fires on use, not after review) and `agent.identity.clone_detected` (two processes presented the
> same Agent identity; the platform auto-locks it and does not auto-clear).

`gateway.renew.generation_mismatch` and `agent.renew.generation_mismatch` are the same
clone-detection signal at renewal time, and an unreviewed break-glass activation remains visible via
`reviewStatus=pending` on the activations API.

A denied `gateway.renew` or `agent.renew` carries its reason in the event detail rather than in the
action name. `fingerprint_mismatch` is the one to alert on: the presented certificate is neither the
current nor the previous generation, which is what a restored-from-backup Control Plane looks like
to a running component ([Disaster recovery](../operations/disaster-recovery.md)).

## Event catalog

### Enrollment and component identity

| Action | Emitted when |
|---|---|
| `gateway.enroll` | A Gateway enrolled with an enrollment token and received its mTLS identity. |
| `gateway.renew` | A Gateway renewed its identity certificate. A denial carries its reason in the detail; `fingerprint_mismatch` is the one to alert on. |
| `gateway.renew.generation_mismatch` | A Gateway renewal presented a stale generation counter (clone signal). |
| `gateway.server_cert.issue` | The Gateway's agent-facing TLS server certificate was issued. |
| `gateway.host_cert.sign` | The Gateway's outer SSH host certificate was signed (ProxyJump mode), against a hop decision: `detail.hop_decision_id` names it and `detail.principals` lists the names certified. A refusal carries `detail.reason`, for example `hop_unknown_or_used` or `hop_expired`. |
| `gateway.remove` | An operator removed an enrolled Gateway that owned no node presence and had no open sessions, freeing its name. |
| `gateway.remove_forced` | An operator removed a Gateway that still owned node presence or open sessions. Kept apart from `gateway.remove`, so "who took a live Gateway down" is one search. |
| `gateway_enrollment_token.issue` | A Gateway enrollment token was issued. |
| `gateway_enrollment_token.revoke` | An unconsumed Gateway enrollment token was revoked. |
| `agent.enroll` | An Agent joined and received its mTLS identity. |
| `agent.renew` | An Agent renewed its identity certificate. A denial carries its reason in the detail. |
| `agent.renew.generation_mismatch` | An Agent renewal presented a stale generation counter (clone signal). |
| `agent.identity.clone_detected` | Clone detection fired and the identity was locked. Not cleared automatically. |
| `agent.revoke` | An Agent credential was revoked (node removal). |
| `join_token.issue` | An Agent join token was issued. |
| `join_token.revoke` | An unconsumed join token was revoked. |
| `bootstrap.provision` | The config-named first admin was provisioned at startup. |
| `bootstrap.claim` | Someone presented the printed-once bootstrap credential; the outcome says whether the claim succeeded. |

### Authentication

| Action | Emitted when |
|---|---|
| `oidc.login` | A browser OIDC login completed (Dashboard or device-flow approval). |
| `device.begin` | An SSH device flow started. |
| `device.approve` | A user approved a device flow at the verification page. |
| `otp.issue` | An admin issued a single-use OTP. |
| `otp.verify` | An OTP was presented at SSH authentication. |
| `pin.create` | An admin pinned a key fingerprint to an identity. |
| `pin.resolve` | A pinned key authenticated an SSH connection. |
| `pin.revoke` | A pin was revoked. |
| `usercert.resolve` | A user SSH certificate was presented and resolved. |
| `groups.snapshot.capture` | The CP recorded the IdP groups a validated token asserted for an identity: a sign-in on the device-flow verification page, or an IdP REST bearer such as the Dashboard's. `success` when the stored snapshot changed. `detail`: `source` (`device_flow`, `web_login`, `rest_bearer`), `groups`, `group_count`, `asserted_at`, `change` (`created`, `changed`, `refreshed`, `subject_changed`), and `stale_on_capture` for a token already older than the TTL. `failure` (`reason`: `groups_claim_malformed`, `capture_error`) or `denied` (`reason`: `subject_mismatch`, with `detail.subject: "missing"` for a token that has no `sub`) when a sign-in could not be captured; `detail.snapshot_invalidated` says whether an existing snapshot was invalidated, making membership unknown. |
| `machine.token.issue` | A machine consumer asked the token endpoint for a bearer token. A refusal is `denied` with actor `unauthenticated`; the `client_id` the caller presented is in the detail as `claimed_client_id`. |
| `machine.credential.issue` | A service-account credential was issued. The detail records the credential type, its expiry (`not_after`), and whether it was issued non-expiring (`non_expiring`). |
| `machine.credential.revoke` | A service-account credential was revoked. |

### Authorization and sessions

| Action | Emitted when |
|---|---|
| `authz.decision` | A connect-time data-plane decision was made (`success` on allow, `denied` on deny). Allow events carry the full snapshot: node, labels, capabilities, access model, source IP, correlation id. A deny carries `detail.reason`; when it is `LOCKED`, `detail.lock_id` is the id of the lock that denied it, its `id` in `GET /v1/locks`, on the standing, JIT and break-glass paths alike. `detail.group_membership` is the identity's IdP group membership at decision time (`fresh`, `stale`, `missing`, `machine`); `detail.group_membership_unknown_deny: "true"` marks a deny that only unknown membership caused; `detail.group_membership_unknown_limit: "true"` marks an allow whose session limits applied only because membership was unknown; `detail.group_membership_unknown_ignored: "true"` marks a break-glass decision made while membership was unknown. A ProxyJump hop decision carries `detail.purpose: proxy_jump_hop` and, when allowed, `detail.hop_decision_id`; it opens no session. |
| `platform.authz` | A platform-RBAC permission check ran (`success`/`denied`; the permission is the subject). |
| `session.sign` | A session certificate was signed for an allowed connection. |
| `session.end` | A session ended (with its end reason in the detail). |
| `session.terminate` | An operator terminated a session. |
| `session_lease.release` | An operator released a session-concurrency lease, freeing the slot it held. |

### JIT access

| Action | Emitted when |
|---|---|
| `jit.requested` | A request was submitted (`denied` outcome when no policy matches). |
| `jit.pending` | The request entered the approval chain. |
| `jit.approve` | One approval level was recorded (`denied` outcome on a refused approval attempt, for example self-approval). |
| `jit.approved` | All levels approved. The grant clock started. |
| `jit.denied` | The request was denied (terminal). |
| `jit.expired` | The request expired unapproved. |
| `jit.activated` | The grant was first used to connect. |
| `jit.revoked` | An active grant was revoked (a teardown lock is also pushed). |

### Break-glass

| Action | Emitted when |
|---|---|
| `breakglass.credential.register` | A FIDO2 break-glass key was registered. |
| `breakglass.credential.revoke` | A break-glass credential was revoked. |
| `breakglass.offline_code.issue` | A batch of offline codes was issued. |
| `breakglass.resolve` | A break-glass credential was presented at SSH authentication. A refusal is `denied` with its `reason` in the detail. For a registered key whose signature lacked a flag, the row names the credential's identity as subject and carries `credential_id`, `sk_flags` and `source_ip`: `user_verification_missing` (no PIN or biometric, with or without a touch) and `user_presence_missing` (no touch) are what a stolen authenticator looks like, and each raises the `breakglass_unverified` security alert. `flags_not_reported` means the Gateway did not report the security key's flags (`sk_flags: "absent"`), which only a Gateway that predates 1.0, or a non-conforming one, does: break-glass fails closed, no alert is raised, and that Gateway needs upgrading. See [Break-glass access](../admin-guides/break-glass.md#when-a-break-glass-key-is-refused). |
| `breakglass.authenticated` | Break-glass authentication succeeded: the high-priority alert event. |
| `breakglass.activation` | The activation record was created on connect (strict recording forced). `detail.group_membership` and, when membership was unknown, `detail.group_membership_unknown_ignored: "true"` tell the review that group locks were matched on last-known groups only. |
| `breakglass.review` | The mandatory post-hoc review was recorded. |

### Locks and nodes

| Action | Emitted when |
|---|---|
| `lock.create` | A lock was created and pushed to every Gateway. |
| `lock.release` | A lock was released. |
| `node.register` | An agentless node was registered. |
| `node.activate` | A pending node was activated. |
| `node.quarantine` | A node was quarantined (a lock, deny wins). |
| `node.quarantine.release` | A quarantine was lifted. |
| `node.remove` | A node was deregistered (agent credential revoked). |
| `node.host_anchors.replace` | An operator replaced the host keys or host CA the Gateway trusts for a node. An alert candidate: it changes which host identity is accepted. |

### Recordings

| Action | Emitted when |
|---|---|
| `recording.begin` | A Gateway registered a session recording. |
| `recording.upload` | An upload credential was issued at session end. |
| `recording.finalize` | The recording was finalized (hash-chain head sealed). When the session produced more file-transfer or tunnel entries than one finalize may carry (4096 per list, and 1 MiB of SFTP or 512 KiB of tunnel entries), the detail carries `sftp_audit_omitted` or `tunnel_audit_omitted`: the session's `sftp.*` or tunnel events then cover only its first operations, and the count says how many are missing. The recording itself still has a marker for every operation. |
| `recording.replay` | An admin was issued a replay signed URL. Access to recordings is itself audited. |
| `recording.export` | An admin was issued an export signed URL. |
| `recording.legal_hold` | A legal hold was placed or released, on the recording and in the object store. |
| `recording.delete` | A governance delete erased the encrypted object. |
| `recording.prune` | Retention pruned an expired recording. |
| `recording.reap` | A recording no Gateway will finalize was marked `failed`: its session ended without a finalize, or its Gateway stopped holding the session. Outcome `failure`, actor `system:recording-reaper`; the detail's `reason` is `session_ended_without_finalize` or `session_lost`. |

### In-session channel activity (lands at finalize)

The Gateway reports per-channel audit facts with the recording finalization,
so these events land when the session ends, not live: `occurredAt` is the
batch's arrival, not the moment the channel opened. All of them are metadata
only; content is never captured.

One `sftp.<operation>` event per decoded file-transfer operation, with path, direction, size and
a content SHA-256 in the detail, never the content itself. The set of operations is closed:

| Action | Emitted when |
|---|---|
| `sftp.open` | A file was opened and closed with no data transferred. |
| `sftp.opendir` | A directory was opened. |
| `sftp.read` | File content was downloaded. |
| `sftp.write` | File content was uploaded. |
| `sftp.close` | A handle was closed. |
| `sftp.rename` | A path was renamed. |
| `sftp.remove` | A file was removed. |
| `sftp.mkdir` | A directory was created. |
| `sftp.rmdir` | A directory was removed. |
| `sftp.setstat` | Attributes were set by path. |
| `sftp.fsetstat` | Attributes were set by handle. |
| `sftp.realpath` | A path was resolved. |
| `sftp.stat` | A path was examined. |
| `sftp.lstat` | A path was examined without following a symlink. |
| `sftp.readdir` | A directory was listed. |
| `sftp.symlink` | A symlink was created. |
| `sftp.put` | A file was uploaded over legacy `scp`. |
| `sftp.get` | A file was downloaded over legacy `scp`. |
| `sftp.unknown` | The Gateway reported an operation outside this list. |

> **Note:** when the Gateway loses track of the SFTP stream on a channel, it reports one
> `audit_incomplete` marker, and the operations after it on that channel are not in the audit
> stream. The recording still has the bytes. The Control Plane stores that marker as
> `sftp.unknown` with an empty path, so treat an `sftp.unknown` as a possible gap in the file
> audit for that session.

One `.closed` event per admitted tunnel:

| Action | Emitted when |
|---|---|
| `port_forward.closed` | A port-forward tunnel closed: `capability` (`port_forward_local` or `port_forward_remote`), `direction`, `target` (`host:port`), `bytes_in`, `bytes_out`, and `duration_seconds` in the detail; never the forwarded bytes. |
| `x11_forward.closed` | An X11 tunnel closed: same detail shape, minus `target` (X11 has no client-supplied one). |
| `tunnel.unknown` | The Gateway reported a tunnel with an unrecognised capability. |

Each tunnel gets exactly one `.closed` event, deliberately not an
`.opened`/`.closed` pair: the batch arrives at finalize, and a synthesized
`.opened` stamped with its arrival time would dress a batch fact up as a
live signal that does not exist. Live channel facts are in the Gateway's
structured log as they happen, and the sealed session recording carries
tamper-evident open/close markers for each tunnel.

### Configuration changes

Every config write is audited with before/after state in the detail. The pattern is
`<resource>.create`, `<resource>.update`, `<resource>.delete`, and every prefix is
underscored regardless of how its URL path is spelled: `rule`, `role`, `role_binding`,
`ca` (plus `ca.rotate`, `ca.promote` and `ca.drain`), `service_account`, `node_policy`, `capability_def`, `jit_policy`,
`session_limit_policy`. A break-glass policy has no update operation, so it has
`breakglass_policy.create` and `breakglass_policy.delete` only. A `ca.delete` of
an `incoming` CA abandons its rotation. The detail of `ca.promote` carries
`incomingTrustedForSeconds`, how long the promoted key had been in the trusted
set, and that of `ca.drain` carries `forced` and `drainableAt`.

The operator settings are a singleton, so they have an update and nothing else:
`operator_settings.update`. It covers the retention windows, the WORM mode, the OTP lifetime,
and the session-limit defaults alike. The customer recording key is a separate sub-resource
with its own two events:

| Action | Emitted when |
|---|---|
| `operator_settings.recording_key.provision` | The customer recording key was set for the first time. |
| `operator_settings.recording_key.rotate` | The customer recording key was replaced. Recordings sealed under the old key stay readable only with the old private key. |

> **Note:** `action` is matched exactly and is not validated, so a prefix that is
> spelled with a hyphen (`session-limit-policy.update`) returns an empty page rather
> than an error. That reads exactly like a change nobody made. Copy the names above.

### Audit access

Reading the audit stream is itself an event.

| Action | Emitted when |
|---|---|
| `audit.search` | Someone searched the audit stream; the query dimensions are in the detail. |
| `audit.get` | Someone read one audit event. |
| `audit.verify` | Someone verified the audit hash chain (`GET /v1/audit-chain/verification`), one event per call. `success` when every row walked verified, `failure` when the walk found a break. The detail carries the range: `from_seq` (`oldest` when the walk started at the oldest retained row), `checkpoint` (`true` when a `recordHash` was given), `max_rows`; and the result: `anchor`, `rows_verified`, `complete`, and `head_seq` and `head_record_hash` when a row verified. A failure adds `reason`, and `failed_audit_event_id` and `failed_seq` when the walk stopped at a row. |

### Audit retention

| Action | Emitted when |
|---|---|
| `audit.prune` | Retention dropped audit partitions older than its cutoff. The database owner's prune function, `runtime.audit_prune_before`, writes this event into the chain itself, with actor `db:<role>` for the database role that ran it; a database trigger refuses an `audit.prune` row from any role but the table owner. The detail carries `cutoff`, `retention_days`, `dropped` (the partition names, comma-separated) and the boundary the oldest remaining row must match: `boundary_seq`, `boundary_prev_hash` and `boundary_record_hash`. All three are empty when no older row remains, and this event is then the oldest. A chain verification that starts at the oldest retained row checks it against the newest `audit.prune` event. Written by the database, it never passes through the forwarder below. |

### Reserved

`audit.checkpoint` is reserved for a signed checkpoint of the audit chain written to external
storage. The Control Plane does not write it.

## Where events go

Two pluggable seams control audit storage and shipping (see
[Audit](../admin-guides/audit.md) for operations):

- The store is the primary of record: append and read only. The default backend is Postgres
  with the hash chain; the seam exists so a deployment can swap in another tamper-evident store.
- The forwarder ships each committed event off-box (SIEM, S3, syslog, webhook). Forwarding is
  best-effort by design: a forward failure is logged loudly but never rolls back the audited action.
  The reference implementation emits a structured log line; production deployments plug in a real
  connector.

## Next

- [Audit](../admin-guides/audit.md)
- [API reference](api.md)
- [Session recording](../admin-guides/session-recording.md)
- [Metrics](metrics.md)
