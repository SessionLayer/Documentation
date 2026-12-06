# High availability

SessionLayer runs in two modes: single-instance (the default: one Control
Plane process and one Gateway process, coordinating in process; the external
dependencies are Postgres and an S3-compatible object-lock store, because
recording is mandatory) and HA (multiple Control Planes and Gateways, opt-in). This guide explains what HA adds, how routing and
failover actually behave, how to drain a Gateway gracefully, and what
surviving an instance loss does and does not mean.

If you run single-instance, you can skip the coordination-bus and relay
sections entirely; they only exist in HA mode.

## Prerequisites (HA mode)

- [ ] Postgres in an HA configuration of its own, with synchronous
      replication for the authorization and audit tables (a
      [hardening precondition](../security/hardening.md)).
- [ ] A NATS server on a trusted internal network for signaling (below).
- [ ] An L4 load balancer for the Gateways speaking PROXY protocol v2, and
      an L7 balancer for the Control Planes.
- [ ] Agents configured with two or more Gateway endpoints in distinct
      failure domains, and with `--min-control-channels 2`
      ([Nodes](nodes.md)). Nothing enforces the second channel: at the
      default of `1` an Agent warns only when every channel is lost.

## What lives where

Three mechanisms, deliberately non-overlapping:

- Postgres: all durable, authoritative state, including *presence* (which
  Gateway currently owns each agent node's control channel, at what address,
  with a monotonically increasing nonce). Both modes use the same rows;
  only signaling differs.
- The coordination bus (NATS): transient signaling only. Its entire
  vocabulary is "deliver this dial-back request to the Gateway that owns
  node X, and carry the ingress Gateway's relay address." The owner is the
  party that dials.
- Direct Gateway↔Gateway connections: the session bytes. Established per
  session by the owner, to the ingress address carried in the signal. No standing mesh, no
  service discovery. An owning Gateway carries at most 8 relayed sessions to
  one node at a time, a fixed limit; past it the relay is refused and the
  session denied.

> **Note:** session bytes never traverse the coordination bus. The bus
> carries routing signals only; the
> bytes flow client → ingress Gateway → owner Gateway → node, directly. The
> ingress Gateway stays the session's recorder, and the client is never
> redirected.

## Ownership, presence, and failover

Several Gateways may hold a live control channel to the same agent node, but
exactly one *owns* it: the one holding the presence row, refreshed by
heartbeat. The others are warm standbys: the log line `presence: standby
(another gateway owns this node)` is normal operation, not an error. When an
owner goes stale (roughly 30 seconds of missed heartbeats), a standby claims
ownership with the next nonce; stale-nonce signals from the deposed owner are
dropped. Ownership, relay routing and the TLS name a peer verifies are keyed
by the Gateway's enrolled *name*, so identity survives a restart or a
reschedule onto a new address.

Routing fails closed: an unknown owner, an unreachable peer, or a stale
nonce denies the session (with a bounded timeout so a hung peer can never
hang your SSH handshake), and the next tick self-heals. Deny-wins is
preserved under every partition. A Gateway that cannot confirm the lock feed
refuses what it cannot verify.

## What fleet survival means

Losing one instance:

- *does not* drop sessions running on surviving instances: a session whose
  bytes never touched the lost instance keeps flowing;
- *does* terminate, fail-closed, any session whose bytes physically
  transited the killed instance: there is no live SSH session migration and
  no cross-instance session-state replication, in SessionLayer or anywhere
  else two live SSH crypto states would have to move;
- hands the killed instance's node ownership to standbys within the
  staleness window, and keeps new sessions establishing throughout.

The recovery story for the terminated sessions is deliberate: reconnecting
is cheap (a [pinned key](authentication.md) reconnects silently), lands on a
healthy instance, and re-runs full authorization. Plan for "reconnect in
seconds", not "sessions survive anything".

## Draining a Gateway

On `SIGTERM` the Gateway drains in order: its readiness endpoint flips to
503 while it *keeps accepting* for a short grace period (default 5 s) so
your load balancer deregisters it before it stops listening; then accept
loops stop, presence is released (standbys claim immediately), and agent
control channels close so Agents fail over. Live sessions, its own and the
relays it serves, get a bounded deadline (default 30 s) to finish; anything
still live is torn down through the recorder-finalize path, so no recording
is orphaned.

Point the LB health check at the Gateway's `/readyz`, and size probe
interval × unhealthy threshold to fit inside the pre-drain grace. Details
and the config keys are in the [Gateway runbook](../operations/gateway-runbook.md).

## The NATS bus in production

The bundled NATS client is minimal and deliberately dependency-free. It
connects in plaintext with no authentication, targeting a trusted internal
network. It reads the broker's `INFO` greeting, and if that advertises
`tls_required` or `auth_required` it logs one error and stops reconnecting
rather than downgrading.

That shapes where the TLS boundary can sit. The Gateway has to reach
something that speaks plaintext NATS, so the sidecar belongs beside each
Gateway, not in front of the broker:

- Run a TLS-terminating, authenticating NATS proxy or leaf node in the
  Gateway's own pod or on its host, listening on loopback.
- Point `ha.coordination.url` at that loopback address.
- The sidecar holds the client credential and speaks TLS to the broker, with
  subject authorization so only a node's owner may subscribe to its dial-back
  subject.

The remaining plaintext hop is loopback inside the Gateway's own trust
boundary, and Landlock plus the NetworkPolicy already confine what else can
reach it. A sidecar placed at the broker instead leaves the Gateway needing
to speak TLS itself, which is the case that fails closed.

> **Warning:** turning on TLS or authentication at the broker before the
> sidecars are in place takes HA signaling down fleet-wide. Every Gateway
> logs one loud error, stops reconnecting, and remote-owned sessions fail
> closed until the pairing is fixed. Move the Gateways onto sidecars first,
> then tighten the broker. Defense-in-depth behind the bus: owners drop
> stale-nonce and replayed signals, relay tokens are single-use and bound to
> `{node, session, gateway, principal, expiry}`, and relays per node are
> capped.

## Control Plane HA notes

Control Planes are stateless-except-Postgres; run several behind your L7
balancer.

> **Note:** the machine-token signing key and the OIDC state key are both
> derived from the CA key-encryption key, so every instance that shares the
> KEK accepts the others' machine tokens, and an OIDC login begun on one
> instance completes on another. Give every instance the same
> `sessionlayer.ca.local.kek-base64`. A configured
> `sessionlayer.oidc.state-hmac-key` replaces the derived state key and must
> then be the same on every instance too.

The heavier dependency is Postgres itself: authorization and audit writes are
the platform's source of truth, so its replication mode bounds your data-loss
window. Synchronous replication for those tables is the production
precondition; the CA signer is the other availability peer
([Certificate authorities](certificate-authorities.md)).

## Scaling signals worth watching

A Gateway that owns many nodes heartbeats them in bounded parallel batches;
on a very large fleet or a slow Control Plane the refresh can exceed the
staleness window and ownership flaps (nodes intermittently "unreachable",
fail-closed). The fixes, in preference order: reduce Control Plane heartbeat
latency, add Gateways to shrink per-Gateway ownership, or raise the heartbeat
interval and staleness TTL in lockstep on both Gateway and Control Plane.
See the [Gateway runbook](../operations/gateway-runbook.md) for the
diagnosis.

## Next

- [Gateway runbook](../operations/gateway-runbook.md): drain, presence, and
  relay log lines with actions.
- [Nodes](nodes.md): configuring Agents with failure-domain-diverse
  channels.
- [Monitoring](../operations/monitoring.md): what to alert on in an HA
  fleet.
- [Production hardening](../security/hardening.md): the Postgres and NATS
  preconditions.
