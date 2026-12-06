# Session limits

Session limits bound how much SSH any one identity can hold open: how many
concurrent sessions, how long a session may run, and how long it may sit
idle. This guide shows you how to set cluster-wide defaults and per-identity
policies, and exactly how each knob is enforced.

Out of the box every identity gets 10 concurrent sessions, 8 hours per
session, and 15 minutes idle. For fleets used only by people, 3 concurrent
sessions is the hardened recommendation; automation that fans out needs the
higher default or a policy of its own.

## Prerequisites

- [ ] `settings:write` to manage policies (reads need `rbac:read`); a bearer
      token in `$TOKEN` ([Authentication](authentication.md)).
- [ ] Access to the Control Plane's deployment configuration for the cluster
      defaults.

## Change the cluster defaults

A fresh install stores these defaults in the operator settings. Change them
with `PUT /v1/operator-settings` ([API reference](../reference/api.md)), or pin
them in the Control Plane's configuration (`application.properties` or
environment):

```properties
# Concurrent sessions per identity (hard cap, fleet-wide).
sessionlayer.session-limits.default-max-concurrent=10
# Max session duration in seconds (8 hours), from session start.
sessionlayer.session-limits.default-max-session-seconds=28800
# Idle timeout in seconds (15 minutes).
sessionlayer.session-limits.default-idle-timeout-seconds=900
```

A pinned value is reconciled into the stored operator settings at startup, is
authoritative on every boot, and the API refuses to change it. A pinned value
must be at least 1; to remove a limit, leave it unpinned and clear it through
the API. Any identity without a more specific policy gets these.

## Per-identity policies

A policy targets an identity population and overrides one or more knobs.
Where several policies match the same identity, the most restrictive value
wins, per knob; an absent knob defers to the cluster default:

```bash
curl -s https://cp.example.com/v1/session-limit-policies \
  -H "Authorization: Bearer $TOKEN" \
  -H "Content-Type: application/json" \
  -H "Idempotency-Key: slp-contractors-1" \
  -d '{
    "name": "contractors-tight",
    "identitySelector": { "groups": ["contractors"] },
    "maxConcurrentSessions": 1,
    "maxSessionSeconds": 3600,
    "idleTimeoutSeconds": 600
  }'
```

The selector uses the same shape as [rule identity selectors](rbac.md)
(`identities` / `groups` / `all`). A `groups` selector matches the CP's group
snapshot, and under the default stale policy it also applies to identities
whose membership is unknown
([details](rbac.md#where-an-identitys-groups-come-from)). The selector must
name a non-empty population; a
policy with no knobs set, or a value below 1, is rejected with a `422`. There
is no way to store a policy that limits nothing. Every stored value is
enforced; nothing on this API is decorative.

Updates require the current `version` (`409` on staleness); list is
cursor-paginated; delete is idempotent, and enforcement falls back to the
remaining policies or cluster defaults on the next decision.

## How each knob is enforced

Concurrent sessions is a hard cap applied inside the authorization
transaction, counted fleet-wide against live session
[leases](../reference/glossary.md), correct across multiple Gateways and
Control Plane replicas. Under a simultaneous burst of connection attempts,
exactly the cap succeeds; attempt N+1 receives the same generic "access
denied by policy" as any other denial. Nothing leaks that a limit, rather
than a rule, said no; the [decision log](audit.md) has the truth. Accounting
is exact: a lease is released promptly on every teardown path, including
degraded sessions that never recorded, and a session that crashes without a
goodbye self-heals its slot at grant expiry.

Max session duration resolves the same way per knob: the most restrictive
value across the matching per-identity policies, falling back to the cluster
default only when no matching policy sets it. A per-identity policy can
therefore be looser than the cluster default for its population; the default
is a fallback, not a fleet-wide ceiling. The result is a hard deadline counted
from the moment the Control Plane first allowed the session. It is signed into
the decision context, every later re-authorization of the session carries the
same deadline, and the Gateway ends the session there whatever its
mid-session expiry mode. A re-authorization at or after the deadline is denied
like any other denial, and the decision log records the reason. See
[What bounds a session's duration](#what-bounds-a-sessions-duration).

Idle timeout resolves the same way (matching policies first, the cluster
default only as the fallback), is signed into the decision context, and is
applied by the Gateway as the session's inactivity bound, tighten-only
against the Gateway's own static idle ceiling
(`ssh.inner.max_session_idle_secs`, default 900): the signed value can shorten
that static bound, never extend it. A static bound of 0 sets no Gateway-side
ceiling, and the signed value applies as it is. Real activity (client
keystrokes reaching a live channel) resets the clock; an idle session is torn
down with end reason `idle_timeout`.

Break-glass is exempt from the concurrency cap and from per-identity
policies. An emergency session is never refused because an on-call operator
already has three windows open; [break-glass](break-glass.md) is gated by its
own alarms, review, and lock supremacy instead. It still gets the cluster
default max session duration and the cluster default idle timeout, like every
other session, so an emergency session stays bounded.

## What bounds a session's duration

Two things end a session by time, and they are different:

| Bound | What it is | What happens there |
|---|---|---|
| **Session deadline** | session start plus the resolved max session duration (default 8 hours) | The Gateway ends the session, in every mid-session expiry mode and with no grace. |
| **Grant expiry** | the smallest of the rule TTL, the cluster grant ceiling and the session deadline | New channels need a fresh authorization; what happens to a running session depends on the access model's [expiry mode](../reference/config-gateway.md). |

The session deadline is counted from the moment the Control Plane first
allowed the session, and re-authorizing the same session never moves it. It is
the only bound that ends a long-running standing session: standing access runs
in `run_to_ttl` mode by default, where a live session outlives its grant, and
on a stock install that grant is only an hour.

The grant expiry is the smallest of these terms:

| Term | Where it comes from | Absent when |
|---|---|---|
| Rule TTL | the smallest positive `ttlSeconds` among the rules that contributed to the allow, standing and JIT alike | no contributing rule sets a positive TTL |
| Cluster grant ceiling | `sessionlayer.authz.max-grant-ttl`, default `PT1H` | never; it always applies |
| Session deadline | the deadline above | no max session duration applies |

The grant expires at `now` plus the smallest term that is present. When the
rule TTL is absent the cluster grant ceiling supplies the base as well as the
cap, so a rule with no TTL yields exactly `sessionlayer.authz.max-grant-ttl`.
The ceiling is therefore the re-authorization horizon of a standing session,
not its length: raising it widens how long a decision stays good for new
channels, and does not lengthen anything.

Break-glass takes a different first term. Its rule TTL is
`sessionlayer.breakglass.grant-ttl` (default `PT1H`), its expiry mode is
`grace_then_kill`, and the cluster grant ceiling still applies, so a
break-glass session normally ends at its grant expiry plus the grace window,
well before the cluster default deadline.

JIT feeds the first term indirectly. A grant's own expiry is fixed at approval
as the smaller of the JIT policy's `maxTtlSeconds` and
`sessionlayer.jit.max-grant-ttl` (default `PT8H`); at connect the grant
contributes whatever time is left on it. JIT sessions run in
`grace_then_kill` mode by default, so a JIT session ends with its approved
window, or at its deadline if that comes first.

Idle timeout is not one of these bounds. It ends a session for inactivity
rather than bounding its length, and a session can end for any of the three
reasons, whichever comes first.

## Watching it work

The relevant meters (see [Metrics](../reference/metrics.md)):

- `sessionlayer.session.limit{outcome=denied}`: concurrency-cap denials.
- `sessionlayer.session.lease.live`: fleet-wide live-lease gauge. Every
  Control Plane instance reports the same fleet-wide number, so dashboards
  must aggregate `max` (or `last`), never `sum`; it reads 0 for the first
  refresh interval after boot.
- `sessionlayer.session.lease.reaped`: leases released by the backstop
  reaper. Nonzero values in steady state deserve a look.
- `sessionlayer.session.lifecycle{rpc,outcome}`: session end/extend RPC
  outcomes.

> **Note:** one documented accepted risk (AR-GW-LEASE-PARTITION): if a
> Gateway loses the Control Plane for longer than ~22.5 minutes (at shipped
> timing defaults) while its sessions run on, the fleet count can
> transiently under-count those slots until the sessions really end. No
> over-admission happens during the partition itself; with the Control Plane
> unreachable, new sessions fail closed anyway, and each occurrence is
> visible in the reaper and lifecycle meters. See the
> [trust model](../security/trust-model.md) for the full risk inventory.

## Next

- [Locks](locks.md): immediate teardown, as opposed to limits' steady-state
  bounds.
- [Session recording](session-recording.md): what happens during those
  bounded sessions.
- [Metrics](../reference/metrics.md): the meters above, in full.
- [Production hardening](../security/hardening.md): the go-live checklist,
  including "set a cluster default cap".
