# Locks

A [lock](../getting-started/concepts.md) is SessionLayer's incident-response
primitive: an un-overridable deny that takes effect fleet-wide in seconds.
This guide shows you how to lock an identity, group, node, or the whole
fleet, what a lock does to sessions already running, and how the platform
itself uses locks under the hood.

A lock sits above every allow mechanism. No standing rule, no approved [JIT
grant](jit-access.md), and no [break-glass](break-glass.md) credential beats
it. It is independent of certificate lifetimes and CA state, so locking
someone out never requires rotating a CA.

When a lock lands it does three things at once:

1. Blocks new issuance: no new session certificates for matching subjects.
2. Prevents session start: even a still-valid credential is refused at
   authorization.
3. Tears down matching live sessions: on every Gateway, mid-connection, with
   each torn-down session's recording finalized and uploaded. A lock never
   costs you the evidence.

## Prerequisites

- [ ] The `lock:write` platform permission (`lock:read` to list); a bearer
      token in `$TOKEN` ([Authentication](authentication.md)).

## Lock an identity

```bash
curl -s https://cp.example.com/v1/locks \
  -H "Authorization: Bearer $TOKEN" \
  -H "Content-Type: application/json" \
  -d '{
    "target": { "identities": ["alice@example.com"] },
    "reason": "credential suspected stolen, IR-1234",
    "mode": "strict"
  }'
```

Within the push-propagation window (sub-second to a few seconds per healthy
Gateway, and up to `sessionlayer.locks.resync-interval`, 10 s by default, for
a Gateway streaming from another Control Plane replica), Alice's live sessions
are torn down and any reconnect gets the standard generic "access denied by
policy". The reason is operator-facing only. The locked user is never told a
lock exists, because a lock denial must be indistinguishable from any other
denial.

Confirm it landed before you rely on it (`lock:read`):

```bash
curl -s https://cp.example.com/v1/locks -H "Authorization: Bearer $TOKEN" \
  | jq '.locks[] | {id, reason, mode, createdBy}'
```

```json
{
  "id": "01a0070a-751d-74a0-ba4d-77fff51c8ba0",
  "reason": "credential suspected stolen, IR-1234",
  "mode": "strict",
  "createdBy": "platform-admin-bot"
}
```

Note the envelope key is `locks`, not `items`. `POST /v1/locks` takes no
`Idempotency-Key` in the examples here, so re-running one of these blocks
creates a second lock rather than returning the first; that is harmless, since
locks are OR-matched, but tidy them up afterwards.

## Lock targets

A target is one or more facets, OR-matched: a session or issuance matching
any facet is denied.

```json
{
  "identities": ["alice@example.com"],
  "groups": ["contractors"],
  "nodeIds": ["0195b2f0-3c6a-7000-8000-000000000000"],
  "principals": ["root"],
  "nodeLabels": ["env=prod"],
  "all": false
}
```

A `groups` facet matches against the Control Plane's group snapshot, not
anything the Gateway reports. Under the default stale policy it also matches
every identity whose membership is unknown: a stale snapshot, or none. Before
the CP pushes a group lock to the Gateways, it lists in the lock's
`identities` each identity with a live session that the lock covers, so the
Gateways tear those sessions down by identity. Each Gateway's list holds
only identities with a live session on that Gateway, so no Gateway can add
names to the lists other Gateways receive. Each new capture re-sends the
group locks to the Gateways connected to that CP replica; Gateways on other
replicas, and sessions whose snapshot has just gone stale, get the new list
at the next lock-feed resync. If a group lock covers more than
`sessionlayer.groups.max-lock-expansion` live identities on one Gateway
(default 10000), that Gateway receives it as a lock on all its sessions,
because a partial list would leave some members' sessions running.
[RBAC](rbac.md#where-an-identitys-groups-come-from) explains the snapshot.

A group lock does not tear down a [break-glass](break-glass.md) session
because the holder's membership is unknown; only a last-known member's
break-glass session is torn down. The Gateway matches a lock per identity,
so an identity with both a break-glass session and an ordinary one keeps the
ordinary one too. The Gateway re-checks that ordinary session with the CP,
which refuses it, only when a new channel opens after its cached decision is
older than the decision TTL (`sessionlayer.authz.decision-ttl`, 45 seconds;
the Gateway caps it at 60). Channels already open are not cut: they run until
the grant expires, the session deadline or the idle timeout.

> **Warning:** a group change at the IdP reaches SSH only at the user's next
> sign-in or when their snapshot goes stale. To cut one person off now, lock
> the identity, not the group.

An empty target is rejected at ingest: a fleet-wide lock is never implicit.
To deny everything (the "stop the world" move), you must say so explicitly:

```bash
curl -s https://cp.example.com/v1/locks \
  -H "Authorization: Bearer $TOKEN" \
  -H "Content-Type: application/json" \
  -d '{
    "target": { "all": true },
    "reason": "active incident, freezing all SSH access",
    "mode": "strict",
    "ttlSeconds": 3600
  }'
```

`ttlSeconds` is optional; without it a lock stands until released. Two modes
exist: `strict` (the default) blocks new access and tears down live sessions;
`best_effort` blocks new access and new channels but lets established
sessions run. Use `best_effort` when you want to stop the bleeding without
cutting an operator off mid-write.

## Release a lock

```bash
curl -s https://cp.example.com/v1/locks -H "Authorization: Bearer $TOKEN"

# LOCK_ID is the id from the list above.
curl -s -X DELETE https://cp.example.com/v1/locks/$LOCK_ID \
  -H "Authorization: Bearer $TOKEN"
```

Release propagates to every Gateway like creation did. It only stops future
denial: a torn-down session stays torn down, and the user reconnects
(cheaply, via their [pinned key](authentication.md)) once policy allows them
again.

## Why you can trust a lock under failure

Locks ride an actively pushed deny-list: the Control Plane streams the lock
set to every Gateway, which holds it locally and resyncs in full on every
reconnect. The platform's safety spine is *allow may fail open; deny must
fail closed; deny wins*:

- A Gateway whose lock feed is unhealthy stops trusting its cached allows. It
  forces re-validation and refuses what it cannot confirm, including
  break-glass.
- A lock is honored even when the datastore is down and even in break-glass
  mode. There is no degraded state in which a lock stops working.
- Deny-list staleness can only err toward denying too much, never toward
  letting a locked subject through.

## Locks the platform creates for you

Several admin actions are locks in disguise: same push, same supremacy, same
audit trail.

| Action | The lock it creates |
|---|---|
| [Quarantine a node](nodes.md) | a node-scoped lock (`kill` or `drain` for existing sessions) |
| Terminate a session (`POST /v1/sessions/{id}/terminate`) | a short-TTL lock on the session's identity: tears down that identity's live sessions, then auto-expires so they can reconnect under unchanged policy |
| [Revoke a JIT grant](jit-access.md) | a short-TTL identity-scoped teardown lock |
| Clone detection | an automatic lock on an Agent or Gateway identity whose credential generation counter forked, meaning two live copies of one credential were detected |

> **Warning:** a clone-detection lock is never auto-cleared, deliberately. It
> means either a genuine credential clone (an incident) or a crash in a
> narrow persistence window (rare, fail-closed). Investigate before you
> release it, and re-provision the node rather than unlocking a possibly
> cloned credential. See the [Agent runbook](../operations/agent-runbook.md).

## Next

- [Nodes](nodes.md): quarantine, the node-shaped lock.
- [Break-glass access](break-glass.md): what a lock beats, and why that's the
  point.
- [Audit](audit.md): every lock create/release and every teardown, in one
  stream.
- [Gateway runbook](../operations/gateway-runbook.md): lock-feed health and
  its failure modes.
