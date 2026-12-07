# Upgrades

SessionLayer's components release independently, and the protocols between
them are explicitly versioned and negotiated, so an upgrade is a rolling,
per-component operation, never a lockstep fleet event. This guide gives you
the compatibility rules, a recommended rollout order, and the rollback story.
Which versions belong together, how long a release is supported, and how a
frozen surface is retired are in [Compatibility and support](compatibility.md).

> **Note:** there is no upgrade from 0.0.x. 1.0.0 is a fresh install: nothing
> from a 0.0.x deployment is migrated, and no 1.0 component reads SLREC1
> recordings. See
> [Upgrading from 0.0.x](compatibility.md#upgrading-from-00x).

## The compatibility contract

| Contract | Current version | Negotiated? |
|---|---|---|
| Control Plane gRPC (Gateway; Agent enroll and renew) | 1.1 (window 1.1–1.1) | yes, at connect |
| Agent to Gateway wire protocol | 1.0 (window 1.0–1.0) | yes, at connect |
| REST API | URI-versioned `/v1` | no, clients select the path |

The platform commits to an N-1 window: a component at minor version N still
speaks to peers one minor back. The window never reaches below the GA
baselines, gRPC 1.1 and wire 1.0, so it starts at 1.1 for gRPC: today every
component speaks exactly gRPC 1.1 and wire 1.0, and the window first admits an
older peer when a protocol moves to its next minor. gRPC 1.0 was the pre-mTLS
surface and is retired. Version resolution picks the highest common
version deterministically; peers with no common version fail closed with a
typed rejection, never a silent downgrade, never a guess. Minor versions are
strictly additive. A removal or rename is deprecated first, keeps working,
and happens only at the next major release
([Deprecation and removal](compatibility.md#deprecation-and-removal)).

Practically, upgrading the Control Plane does not force a same-day Gateway
or Agent upgrade, and vice versa, but do not let components drift more than
one minor apart, because outside the window they will correctly refuse each
other.

Check what is running before you start:

```bash
curl -s https://cp.example.com/v1/version        # CP version and supported protocol range
sessionlayer-gateway --version-json               # Gateway version, gRPC and wire-protocol ranges
sessionlayer-agent --version-json                 # Agent version, gRPC and wire-protocol ranges
```

Both `--version-json` outputs have the shape of the `GET /v1/version` body.

## Recommended rollout order

1. Control Plane first. Contract changes are additive and originate here,
   and the database migrations are designed expand/contract (below). With
   multiple instances, roll them one at a time behind the load balancer: the
   first upgraded instance runs the migrations at startup, and the
   not-yet-upgraded instances keep running against the expanded schema.
2. Gateways, one at a time, with a drain. Send SIGTERM and let the
   [drain sequence](gateway-runbook.md) finish (readiness flips, presence
   releases, live sessions get the deadline); standby Gateways pick up node
   ownership while each instance cycles. Sessions running on the draining
   Gateway end at the deadline, so schedule accordingly; users reconnect
   cheaply through their pinned keys.
3. Agents last, through the verifier. Roll `sessionlayer-agent update`,
   which verifies signature and provenance and installs atomically (see
   [Supply chain](../security/supply-chain.md)), then restart. An agent
   node's sessions drain up to the Agent's drain deadline on restart; with
   HA, its other control channels keep the node reachable throughout.

This order keeps every hop inside the N-1 window at every moment, and means
each layer's server side is never older than its clients' maximum.

Container deployments upgrade by moving `image.digest` and rolling the
workload, which is the same order. The Gateway chart's update strategy is
`Recreate`, because the identity store's exclusive lock on the data directory
keeps a surge pod from starting beside the old one, so each Gateway is out of
rotation from its old pod's drain until the new pod is ready; keep a second
Gateway serving while one rolls. The Agent chart keeps each identity in a
`hostPath` on the node, so a DaemonSet image change keeps the identity rather
than re-joining. The verifier does not run on that path:
`sessionlayer-agent update` checks a candidate binary, and a DaemonSet image
change replaces the whole container without one. Verifying the image digest
before you pin it is the equivalent control, and it has to be a deliberate
step, because nothing in a `helm upgrade` performs it for you.

## Upgrading to 1.0

1.0 needs a fresh database. A database written by a pre-1.0 build stores
identities in spellings 1.0 no longer looks up (1.0 folds email identities to
one spelling, see
[How identities are named](../admin-guides/authentication.md#how-identities-are-named)).
Rather than miss them, which would let a pin revocation revoke nothing, the
Control Plane refuses to start on such a database and names the tables
involved.

## Database migrations: expand and contract

Migrations run automatically at Control Plane startup (Flyway) and follow
the expand/contract discipline for rolling upgrades: a release's migrations
only add columns, tables, and indexes, so the previous app version keeps
working against the new schema. Removals ("contract") ship in a later
release, after the fleet has settled. Consequences for you:

- A rolling CP upgrade needs no downtime window for schema changes.
- Rolling back the CP binary after its migrations ran is safe within the
  expand phase: the old version runs against the expanded schema.
- Take your normal Postgres backup before upgrading anyway; migrations are
  forward-only.

## Renamed configuration properties

These renames happened before 1.0.0, and nothing falls back to the old names.
A 1.0 deployment is a new install, but if you write its configuration from a
pre-1.0 one, the Control Plane reads the new name, finds nothing, and takes its
default, so a value you raised on purpose reverts without an error anywhere.
Check this list when you carry configuration across. From 1.0.0 on, a renamed
key keeps its old name as an alias until the next major release.

The rotation provisioning bound is no longer Azure's timeout. It is
`sessionlayer.ca.provision-timeout` (default `PT10S`), and it bounds
provisioning one incoming CA key during a rotation, on every backend.
`sessionlayer.ca.azure.timeout` still exists and still sets the Key Vault HTTP
client's connect and response timeout, but it no longer has anything to do with
rotation.

If you raised `sessionlayer.ca.azure.timeout` because your vault is slow, that
raise used to cover both. After the upgrade only the HTTP half keeps it and
rotation drops to `PT10S`, so a rotation that took longer than ten seconds
starts failing with a provisioning timeout on a deployment whose own
configuration did not change. Carry the value across:

```properties
sessionlayer.ca.azure.timeout=PT30S
sessionlayer.ca.provision-timeout=PT30S
```

## Rollback

- Control Plane and Gateway: deploy the previous release. The N-1 window
  covers the mixed state in both directions, and Gateway drains make the
  swap graceful.
- Gateway configuration: an older Gateway refuses a `gateway.json` with a key
  it does not know, so remove any key added by the newer release first, or
  restore the file you ran the older release with.
- Agent: the updater's anti-rollback refuses a validly-signed older release
  by default, an attack defense, not an obstacle. For a deliberate rollback,
  pass `--allow-downgrade` explicitly and record it in your change log, or
  pin `--current-version` to the floor you intend.

> **Warning:** never work around a version-negotiation refusal by disabling
> or downgrading verification anywhere in the chain. A `VERSION_REJECT` or
> no-common-version error during an upgrade means two components drifted
> outside the N-1 window; the fix is upgrading the lagging component. The
> refusal is the platform declining to guess at an untested combination.

## Next

- [Gateway runbook](gateway-runbook.md): the drain sequence in detail.
- [Supply chain](../security/supply-chain.md): verified Agent updates.
- [High availability](../admin-guides/high-availability.md): what keeps
  serving while you roll.
- [Troubleshooting](troubleshooting.md): if the rollout leaves a symptom
  behind.
