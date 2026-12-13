# Audit

SessionLayer keeps one correlated, append-only audit stream for everything:
SSH session events from the Gateway and web/admin events from the Control
Plane land in the same store, joined by a correlation id. This guide shows
you how to search it, how to reconstruct a full story
(approve → connect → run → replay), how to verify its hash chain, and how
retention, legal hold, and deletion work, including the WORM-correct delete
semantics.

## Prerequisites

- [ ] The `audit:read` platform permission (searches are additionally
      filtered to your binding's scope). Verifying the hash chain needs an
      `audit:read` binding with no scope. Retention and deletion actions need
      `recording:delete`.
- [ ] A bearer token in `$TOKEN` ([Authentication](authentication.md)).

## Search the stream

`GET /v1/audit-events` searches newest-first with cursor pagination. The
dimensions cover everything an investigation pivots on: identity, target,
node and node label, session, source IP, capability, access model, and time:

```bash
# Every authorization decision about alice on prod web nodes last week:
curl -s -G https://cp.example.com/v1/audit-events \
  -H "Authorization: Bearer $TOKEN" \
  --data-urlencode "subject=alice@example.com" \
  --data-urlencode "nodeLabel=env=prod" \
  --data-urlencode "nodeLabel=role=web" \
  --data-urlencode "from=2026-07-13T00:00:00Z" \
  --data-urlencode "to=2026-07-20T00:00:00Z"

# Every break-glass session in the last 24 hours:
curl -s -G https://cp.example.com/v1/audit-events \
  -H "Authorization: Bearer $TOKEN" \
  --data-urlencode "accessModel=breakglass" \
  --data-urlencode "from=2026-07-20T09:00:00Z"

# Who has been creating locks:
curl -s -G https://cp.example.com/v1/audit-events \
  -H "Authorization: Bearer $TOKEN" \
  --data-urlencode "action=lock.create"
```

### `actor` and `subject` are not the same person

`actor` is who made the call. `subject` is who it was about. A session splits
across both, because the Gateway acts on the user's behalf: `authz.decision`
and `session.end` carry the Gateway's enrolled identity as `actor` and the
human as `subject`, while `recording.begin`/`upload`/`finalize` and the
`sftp.*` operations carry the human as `actor` and no subject.

One session by `alice@example.com`, filtered each way:

| Filter | What comes back |
|---|---|
| `subject=alice@example.com` | `authz.decision`, `session.end`, `otp.issue`, `pin.create` |
| `actor=alice@example.com` | `pin.resolve`, `recording.begin`, `recording.upload`, `recording.finalize`, `sftp.read`, `sftp.write` |

The two sets do not overlap, so neither filter alone answers "everything alice
did". Use `subject` for "what was decided about this person", `actor` for "what
this person or component performed", and `correlationId` (below) when you want
one session whole.

`subject` is not always a person. On `platform.authz` events, which record every
admin permission check, the actor is the caller and the **subject is the
permission** that was checked, so `subject=metrics:read` returns every decision
about that permission rather than every decision about somebody named
`metrics:read`. That is what makes an admin surface searchable by the authority
being exercised. Both filters match exactly and neither is validated, so a
wrong guess returns an empty page rather than an error, which reads exactly like
an event that was never recorded.

The `authz.decision` events in this stream are what other pages call the
decision log: the operator-side truth behind every generic
`access denied by policy`, carrying the matched rule or lock and the full
allow snapshot. It is not a separate store or file: search it with
`--data-urlencode "action=authz.decision"` like any other filter.

A refusal because the presented credential is not scoped to the login asked
for lands here too, as an `authz.decision` with outcome `denied`, `reason`
`PRINCIPAL_NOT_ALLOWED` and `note` `credential_principal_scope` in its
`detail`. It is worth knowing that this one is in the stream at all: the
reduction is applied deny-only before grants, JIT and break-glass, and the
user sees the same generic denial as always, so the decision log is the only
place the specific cause appears.

A Gateway can also refuse this locally *after* the Control Plane allowed,
which is an anomaly rather than the ordinary path and leaves no denial here to
find. It shows as a succeeded `authz.decision` followed by a `session.end`
with `endReason` `error` and no `recording.begin` in between. The
[Gateway runbook](../operations/gateway-runbook.md) covers when that happens.

`nodeLabel` is repeatable and ANDed. Un-time-bounded searches default to the
last 90 days; a window wider than 366 days is rejected (`422`) rather than
scanned. Narrow your range instead. Results honor your RBAC scope: an
auditor bound with a `node_labels`/`users`/time scope sees only in-scope
events, and fetching a single event outside your scope returns the same
`404` as a nonexistent one, so scoped access leaks no existence information.

Reading the audit trail is itself audited: reviewers appear in the same
stream they review.

## Reconstruct one story

Every event carries a `correlationId`. Given any point in a story, a JIT
approval, a session, a replay, one query returns the whole chain:

```bash
# CORRELATION_ID comes from any event in the chain (e.g. the session's events).
curl -s -G https://cp.example.com/v1/audit-events \
  -H "Authorization: Bearer $TOKEN" \
  --data-urlencode "correlationId=$CORRELATION_ID"
```

The result reads like a narrative: who requested access and why, who
approved it, the connect-time authorization decision (with the matched rule),
what the session did (commands, file-transfer operations), how it ended, and
who replayed the recording afterwards. There is no second log to stitch in.
Web/admin actions and SSH events are the same stream by design. Config-change
events additionally carry before/after snapshots in their `detail` field.

## Tamper evidence

The stream is append-only (enforced by a database trigger) and hash-chained:
each event's `record_hash` covers the previous event's `record_hash` plus its
own canonical content, serialized under an advisory lock so concurrent writers
cannot fork the chain. Altering a row, removing one from the middle, or
reordering rows breaks the chain. Each event is also stamped no earlier than
the one before it, so `occurred_at` never decreases along the chain;
[Monitoring](../operations/monitoring.md#audit-clock-skew) covers the clock
requirement that sets. Recordings carry their own chain. See
[Session recording](session-recording.md). WORM storage plus these chains is
the baseline tamper evidence; the externally-anchored Merkle root is
deliberately deferred (see the [trust model](../security/trust-model.md)).

For depth beyond the platform's own controls: ship events off-box as they
commit ([Ship to your SIEM](#ship-to-your-siem)), keep checkpoints off the
platform ([below](#keep-checkpoints-off-the-platform)), and in the agent
connectivity model the node's own `sshd` log, which the platform cannot write
to, records every accepted session certificate's key id
(`session_id + identity`), giving you a tamper-independent cross-check by
session id.

### Verify the chain

`GET /v1/audit-chain/verification` has the Control Plane walk the chain in
`seq` order and recompute every row's `record_hash` from its content. A row
verifies when it recomputes to its own `record_hash`, its `prev_hash` is the
previous row's `record_hash`, and its `occurred_at` is no earlier than the
previous row's. No row is skipped: a row without a hash is a failure. This is
the content check you cannot make yourself, because the canonical encoding the
hash covers is the Control Plane's own and is not part of the published
contract.

It needs an `audit:read` binding with no scope. A scoped reader gets `403`,
because a walk reveals rows and sequence numbers a scoped reader may not see.

```bash
curl -s https://cp.example.com/v1/audit-chain/verification \
  -H "Authorization: Bearer $TOKEN"
```

Without parameters, the walk starts at the oldest retained row and checks
that start. Three optional query parameters change what it walks:

| Parameter | Effect |
|---|---|
| `fromSeq` | Start at the first row whose `seq` is at least this (minimum `1`). Without `recordHash`, that row's `prevHash` is taken as given. |
| `recordHash` | A checkpoint: the `recordHash` you recorded earlier for the row at `fromSeq`, as 64 lowercase hex digits. That row must have exactly this `seq` and recompute to this hash. Requires `fromSeq`. |
| `maxRows` | The most rows one call walks: `1` to `50000`, default `10000`. |

A `recordHash` without `fromSeq`, a malformed `recordHash`, or a `fromSeq` or
`maxRows` out of range is a `400`.

The response describes one page of the walk:

| Field | Meaning |
|---|---|
| `valid` | The start of the walk checked out and every row it reached verified. A broken chain is a `200` with `valid: false`, not an error. |
| `complete` | The walk reached the newest row as of this read. `false` when it stopped at `maxRows`, at a failure, or because the page had used 80% of the request deadline (`sessionlayer.web.request-timeout`); a page always verifies at least two rows, so the next one gets further. |
| `rowsVerified` | How many rows verified, counting from the first. |
| `anchor` | How the start of the walk was checked (next table). |
| `first` | The row the walk started at: `auditEventId`, `seq`, `occurredAt`, `prevHash` and `recordHash`. Absent when the walk reached no row. |
| `head` | The last row that verified, with the same fields. Absent when none verified. |
| `failure` | Present only when `valid` is `false`: the `reason`, and the `auditEventId` and `seq` of the row the walk stopped at. Rows after it were not checked. |

| `anchor` | The first row walked | When |
|---|---|---|
| `genesis` | is the first row ever written: its `prevHash` is 64 zeroes | no `fromSeq`, and nothing was ever pruned |
| `prune_boundary` | is the oldest row the newest `audit.prune` row left ([How a prune is recorded](#how-a-prune-is-recorded)) | no `fromSeq`, after a prune |
| `checkpoint` | has the `seq` you gave and recomputed to your `recordHash` | `fromSeq` and `recordHash` |
| `none` | had its `prevHash` taken as given | `fromSeq` alone |

When `complete` is `false` and `valid` is `true`, walk the next page from this
page's head. Consecutive pages share their boundary row, so a run of pages is
one walk:

```bash
# HEAD_SEQ and HEAD_HASH are head.seq and head.recordHash from the previous page.
curl -s -G https://cp.example.com/v1/audit-chain/verification \
  -H "Authorization: Bearer $TOKEN" \
  --data-urlencode "fromSeq=$HEAD_SEQ" \
  --data-urlencode "recordHash=$HEAD_HASH"
```

One verification runs at a time on each Control Plane replica. A call that
reaches a replica while one is running there is a `429`: retry it later. The
limit is per replica, not per cluster.

Every walk is audited as `audit.verify`, with outcome `success` when it
verified and `failure` when it found a break, and the range walked and its
result in the detail ([Audit events](../reference/audit-events.md#audit-access)).

When `valid` is `false`, `failure.reason` says what broke:

| `reason` | What it means |
|---|---|
| `record_hash_mismatch` | The row's content does not recompute to its `recordHash`: the row was altered. |
| `prev_hash_mismatch` | The row's `prevHash` is not the previous row's `recordHash`: a row between them was removed, or the order changed. |
| `occurred_at_decreasing` | The row's `occurredAt` is earlier than the previous row's. The Control Plane never writes that, so the row was appended or altered outside it. |
| `seq_not_increasing` | Two rows share a `seq`, or are out of order. |
| `unchained_row` | The row has no `prevHash` or no `recordHash`. |
| `checkpoint_mismatch` | The row at `fromSeq` does not recompute to the `recordHash` you gave. |
| `checkpoint_not_found` | No row has `seq` equal to `fromSeq`. |
| `prune_boundary_mismatch` | The oldest retained row is not the boundary the newest `audit.prune` row recorded or, with no prune, not the first row ever written: rows were removed from the start of the chain by something other than a prune. |

`GET /v1/audit-events` also returns `seq`, `prevHash` and `recordHash`, for a
linkage walk you run yourself, outside the Control Plane:
[Disaster recovery](../operations/disaster-recovery.md#the-audit-hash-chain)
carries it as SQL. That walk checks linkage and order, not content. The fields
go only to a caller whose `audit:read` binding is unscoped. Search results are
scope-filtered, and a walk over a filtered view reads clean even when the rows
it could not see contain the break, so a scoped reader is given no fields
rather than a verification that does not verify.

### How a prune is recorded

Retention drops whole monthly partitions, so after a prune the oldest retained
row's `prev_hash` names a row that no longer exists. The prune writes that cut
into the chain, so a verification can tell it from a cut made any other way.

Audit partitions are dropped by `runtime.audit_prune_before(cutoff)`, which
runs as the table owner and which the runtime database role cannot execute.
[Capacity planning](../operations/capacity-planning.md#retention-drop-versus-delete)
has the call. The function:

- refuses a cutoff inside the configured audit retention window
  (`auditRetentionDays`), so a prune cannot reach events your policy keeps;
- refuses while the default partition holds an event older than the cutoff,
  because that event would survive the drop of its month and cut the chain
  mid-run;
- drops every monthly partition that lies entirely before the cutoff;
- when it dropped at least one, appends one chained `audit.prune` event under
  the same lock as every other append. Its detail names the partitions it
  dropped and the oldest row it left: `boundary_seq`, `boundary_prev_hash` and
  `boundary_record_hash`. When no older row is left, the three are empty and
  the `audit.prune` event is itself the oldest row.

A walk from the oldest row checks it against the newest `audit.prune` event's
boundary (`anchor` `prune_boundary`) or, when nothing was ever pruned, checks
that it is the first row ever written (`genesis`). Rows removed from the start
of the chain any other way, a partition dropped by hand included, fail as
`prune_boundary_mismatch`.

Two database guards keep that record honest. A trigger refuses an
`audit.prune` row from every role but the table owner, so the runtime
credential cannot forge a prune to explain a cut. And the database refuses a
shorter audit retention window from every role but its owner, so the same
credential cannot lower the floor a prune respects
([Data model](../reference/data-model.md#invariants-triggers-and-constraints)).

### Keep checkpoints off the platform

The chain verifies against itself, which leaves three things it cannot show:

- A truncated tail. A chain whose newest rows were removed is still a valid
  chain.
- Rows written with the runtime database credential. The hash is not keyed, so
  whoever holds the Control Plane's runtime credential can append rows that
  chain correctly, and a walk cannot tell them from the Control Plane's own;
  only a backdated one fails (`occurred_at_decreasing`). That credential cannot
  alter, remove or reorder a row already written, but nothing in the chain
  says which rows the Control Plane wrote.
- A rewrite by the database owner, who can rewrite the chain from any point
  on so that it verifies again.

So the chain proves order and integrity only as far as something it cannot
rewrite: a checkpoint you keep where the platform cannot write. Record two
kinds:

- At a regular interval, the newest row's `seq` and `recordHash`: the `head`
  of a walk that came back `valid` and `complete`.
- After each prune, the boundary of the new `audit.prune` event
  (`boundary_seq`, `boundary_prev_hash` and `boundary_record_hash`), from
  `GET /v1/audit-events` with `action=audit.prune`. The database function
  writes that event itself, so it never passes through the forwarder and is
  not in your SIEM copy.

To check a checkpoint, start a walk at it with `fromSeq` and `recordHash`. If
the chain was rewritten from an earlier point, or cut back past the
checkpoint, the row at that `seq` is gone (`checkpoint_not_found`) or no longer
has the hash you recorded (`checkpoint_mismatch`).

Past your newest checkpoint, and for rows appended with the runtime
credential, your SIEM copy is the evidence. A row written straight into the
database never passes through the forwarder, so it is in the database and not
in your SIEM.

## Ship to your SIEM

Audit shipping is a pluggable interface (`AuditForwarder`): every committed
event is handed to the forwarder *after* commit, already carrying its chain
hashes so a downstream system can verify continuity independently.
Forwarding is best-effort with a bounded timeout and a loud warning on
failure. It can never roll back or slow the audited action itself.

The shipped default emits each event as a structured `audit.forward` JSON
log line. Point your log collector at it and you have off-box audit today.

> **Experimental:** the JSON of the `audit.forward` line is EXPERIMENTAL in 1.0
> ([Known limitations](../known-limitations.md#experimental-in-10)): its fields
> can change in a minor release. The line is the stored event serialized as
> JSON. Its `version` field is the stored row's internal update counter, used
> for optimistic locking; it is not a version of the format, and the format
> carries no version number in 1.0. Check continuity with `prevHash` and
> `recordHash`, never with `version`.
For a native connector (Splunk HEC, Kafka, syslog, …), a deployment provides
its own `AuditForwarder` bean, which replaces the default. The same pattern
applies to the storage seams: `AuditEventStore` (Postgres today) and
`RecordingStore` (S3-compatible today) are interfaces, each proven against a
second implementation, so a deployment can substitute backends without
touching call sites.

> **Warning:** off-box forwarding to an independent SIEM is a production
> precondition, not an optional nicety. The chain cannot show a truncated
> tail, or tell the Control Plane's events from rows appended with its runtime
> database credential ([Keep checkpoints off the platform](#keep-checkpoints-off-the-platform)).
> Your SIEM copy can, and it is what you have left if a privileged party ever
> attacks the primary store. See [Production hardening](../security/hardening.md).

## Retention and legal hold

Recordings: default retention 365 days. Set it, and the audit window
alongside it, on the operator settings resource (`settings:write`):

`PUT` replaces the whole resource: read it, apply your change, and send the
whole writable set back. The `jq` filter below is that set, complete. The
first four fields and `version` are required, so a body missing one is a
`400`; the three session-limit defaults are cleared by omission, and the
filter copies them from the `GET` so a deployment-pinned one is echoed back
unchanged rather than refused. Any field outside the set is a `400`. The
customer recording key is not in it: it is a separate sub-resource, and no
`PUT` here can change or clear it. Field-by-field rules:
[Operator settings](../reference/api.md#the-writable-field-set).

```bash
SETTINGS=$(curl -s https://cp.example.com/v1/operator-settings \
  -H "Authorization: Bearer $TOKEN")

curl -s -X PUT https://cp.example.com/v1/operator-settings \
  -H "Authorization: Bearer $TOKEN" \
  -H "Content-Type: application/json" \
  -d "$(printf %s "$SETTINGS" | jq '{auditRetentionDays, recordingRetentionDays,
          defaultWormMode, otpTtlSeconds, defaultMaxSessionSeconds,
          defaultIdleTimeoutSeconds, defaultMaxConcurrentSessions, version}
        | .auditRetentionDays = 400
        | .recordingRetentionDays = 400')"
```

Size these with your `platform.authz` volume included, not just your session
volume. Every admin permission check writes a row, and an authenticated
Prometheus scraper is the one that dominates: a 15-second scrape interval is
about 5,760 rows a day, per scraper ([Metrics](../reference/metrics.md)). They
filter out on `subject=metrics:read` when you are searching, but they still
occupy the window you are paying to keep.

Keep both at or above 12 months for PCI/SOC 2/ISO-style regimes. Either
value can be raised or left alone; lowering one is a `422` at every
permission level, because shortening the audit window drops partitions that
would otherwise have been kept. The database refuses a shorter window too,
from every role but its owner. The ceiling is 36525 days, so that a typo
cannot ratchet retention somewhere the API can never bring it back from.
Deliberately weakening retention is a database-owner operation, not an API
call; the statement is in
[Session recording](session-recording.md#weaken-the-setting-back-a-database-owner-operation),
which covers both retention columns and the WORM mode, since they share one
row and one version counter. An hourly job prunes
`governance`-mode recordings past retention, erasing the object and marking
the metadata row pruned (provenance is retained). Compliance-mode and
legal-held recordings are never pruned.

Place or release a legal hold. A held recording is exempt from pruning *and*
deletion, in either WORM mode:

```bash
# RECORDING_ID from GET /v1/recordings (filter by sessionId, identity, or nodeId).
curl -s -X PUT https://cp.example.com/v1/recordings/$RECORDING_ID/legal-hold \
  -H "Authorization: Bearer $TOKEN" \
  -H "Content-Type: application/json" \
  -d '{ "held": true, "reason": "litigation hold, case 2026-041" }'
```

The hold is enforced by the object store, not only by the Control Plane. It
places an S3 Object Lock legal hold (`ON`, or `OFF` on release) on the
recording's pinned object version, the one replay and export serve. An S3
legal hold is per version and independent of the retention mode, so a held
version refuses deletion even from a credential that holds
`s3:BypassGovernanceRetention`, the Control Plane's own included. A hold placed
before the recording is finalized holds every stored version of its key, and
finalize then holds the version it pins.

The Control Plane sets the store's hold first and its own flag second, on every
call. If the second step fails, repeat the same `PUT`: it converges.

> **Note:** the Control Plane's S3 credential needs `s3:PutObjectLegalHold` on
> the recordings bucket, in addition to the permissions it already uses, such
> as `s3:ListBucketVersions` and `s3:BypassGovernanceRetention` for governance
> delete. Without it a legal hold fails and the recording is not marked held.

Audit events land in monthly range partitions that the Control Plane
provisions ahead automatically. Reclaiming expired partitions is
deliberately not something the restricted runtime database role can do.
Dropping audit data is a DBA-level action outside the application's own
reach, which is exactly where you want that power during a compromise. Each
drop is recorded in the chain itself: see
[How a prune is recorded](#how-a-prune-is-recorded).

## Governance delete: the erasure escape hatch

For `governance`-mode recordings, a specifically privileged role
(`recording:delete`) can erase:

```bash
curl -s -X DELETE https://cp.example.com/v1/recordings/$RECORDING_ID \
  -H "Authorization: Bearer $TOKEN"
```

The delete is WORM-correct: on a versioned, object-locked bucket it
enumerates and removes every object version and delete marker, not the
naive keyed delete, which merely hides the object behind a marker while the
locked version quietly persists. The metadata row is retained, marked
pruned with who deleted it, and the deletion is audited. A compliance-mode
or legal-held recording refuses with `409`. For compliance mode, erasure is
only achievable by destroying the customer key you hold
([Session recording](session-recording.md)).

## Next

- [Session recording](session-recording.md): the crown-jewel half of the
  audit story.
- [RBAC](rbac.md): scoping auditors to exactly their remit.
- [Monitoring](../operations/monitoring.md): alerting on audit-worthy
  signals, not just storing them.
- [Trust model](../security/trust-model.md): what tamper evidence does and
  does not promise.
