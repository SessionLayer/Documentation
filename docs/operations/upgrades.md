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
   They check the schema only when they start. From 1.0.0 on, an old
   instance that restarts after the migration refuses to start and stays
   down until the rollout replaces it, so finish the rollout rather than
   restarting old instances.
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

## Run the upgrade

Back up the database and record its migrations first
([Before you upgrade](#before-you-upgrade)). The commands below use `TAG`,
the release you upgrade to.

### With Helm

Move each release to the new chart and the verified image digest, keeping its
values, in the order above. `cp` is the Control Plane release name
[Deploy with Helm](../installation/helm.md) uses; repeat with each Gateway,
Agent and Dashboard release, its chart and its image:

```bash
TAG=v1.0.0
DIGEST=$(docker buildx imagetools inspect "ghcr.io/sessionlayer/controlplane:$TAG" \
  --format '{{json .Manifest}}' | jq -r .digest)

helm upgrade cp oci://ghcr.io/sessionlayer/charts/sessionlayer-controlplane \
  --namespace sessionlayer --version "${TAG#v}" \
  --reuse-values --set image.digest="$DIGEST"
```

Verify the chart and the digest before each one
([Supply chain](../security/supply-chain.md#verify-a-helm-chart)). The
Gateway and Agent binaries run inside their pods, so check what is running
there:

```bash
kubectl -n sessionlayer exec deploy/<gateway-deployment> -- sessionlayer-gateway --version-json
kubectl -n sessionlayer exec ds/<agent-daemonset> -- sessionlayer-agent --version-json
```

Replace `<gateway-deployment>` and `<agent-daemonset>` with the names
`kubectl -n sessionlayer get deploy,ds` lists.

### On systemd

Fetch and verify each new artifact as its installation page does:
[the jar](../installation/control-plane.md#get-it),
[the Gateway binary](../installation/gateway.md#get-the-binary-bare-metal) and
[the Agent binary with its two bundles](../installation/agent.md#verify-the-binary-before-it-runs),
each from a checkout or directory of the new tag. Then, on each Control Plane
host in turn:

```bash
sudo cp dist/controlplane.jar /opt/sessionlayer/controlplane.jar
sudo systemctl restart sessionlayer-control-plane
```

On each Gateway host, one at a time. `systemctl stop` sends the `SIGTERM`, and
returns once the drain has finished and the process has exited:

```bash
sudo systemctl stop sessionlayer-gateway
sudo install -m 0755 "$BIN" /usr/local/bin/sessionlayer-gateway
sudo systemctl start sessionlayer-gateway
```

On each Agent node, through the verifier, then the new release's bundles at
the `--self-*` paths, then a restart:

```bash
sudo sessionlayer-agent update \
  --candidate "./$BIN" --install-to /usr/local/bin/sessionlayer-agent \
  --blob-bundle "./$BIN.sigstore.json" --provenance "./$PROV" \
  --trusted-root /etc/sessionlayer/trusted_root.json
sudo install -m 0644 "./$BIN.sigstore.json" /etc/sessionlayer/sessionlayer-agent.cosign.sigstore.json
sudo install -m 0644 "./$PROV" /etc/sessionlayer/sessionlayer-agent.provenance.sigstore.json
sudo systemctl restart sessionlayer-agent
```

> **Warning:** replace the `--self-*` bundles before the restart. Against the
> old release's bundles the new binary refuses to start (`self-verification
> failed - refusing to run (verify-before-run): artifact digest is not attested`,
> exit 1), and the unit restarts in a loop until they match.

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
- From 1.0.0 on, a Control Plane refuses to start on a database that
  carries a migration newer than any it ships. Rolling the CP binary back
  after its migrations ran therefore means restoring the database; see
  [Rollback](#rollback). The release candidates 1.0.0-rc.1 and rc.2 only
  log a warning and serve.
- Back up the database right before you upgrade the Control Plane.
  Migrations are forward-only: that backup is the only way back to the old
  schema.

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

Each component rolls back by deploying its previous release, and the N-1
window covers the mixed state in both directions. The database is the one
thing a rollback does not take back. When the newer release applied a
migration, a previous Control Plane from 1.0.0 on refuses to start on
that database, and rolling back means restoring the backup you took before
the upgrade, then starting the previous release.

### Before you upgrade

Back up the Control Plane database, and record which migrations it carries.
`$CP_DSN` is a connection string for the database as the owner role, as in
[Disaster recovery](disaster-recovery.md#prerequisites):

```bash
psql "$CP_DSN" -c "SELECT installed_rank, version, script, success
    FROM flyway_schema_history ORDER BY installed_rank"
```

```text
 installed_rank | version |               script                | success
----------------+---------+-------------------------------------+---------
              1 | 1       | V1__baseline.sql                    | t
              2 | 2       | V2__ca_key_material_keep_active.sql | t
(2 rows)
```

### Control Plane

Find out whether the newer release applied a migration: run the query from
[Before you upgrade](#before-you-upgrade) again and compare its rows with the
ones you recorded. With no new row, deploy the previous release as below; it
starts on the database as it is. With a new row,
[restore the pre-upgrade database](#restore-the-pre-upgrade-database), then
deploy the previous release.

Deploy the previous release. With Helm, roll back to the revision that ran
it; `helm history` lists each revision's chart. `cp` is the release name the
[Helm installation](../installation/helm.md) uses:

```bash
helm history cp --namespace sessionlayer
helm rollback cp <revision> --namespace sessionlayer
```

Replace `<revision>` with the revision whose chart is the previous release.

Started on a database that carries a migration newer than any it ships, a
Control Plane from 1.0.0 on exits with status 1 before it serves. It
logs one error, which names both versions and the way back:

```text
2026-12-11T20:11:26.271Z ERROR 4237 --- [controlplane] [           main] o.s.b.d.LoggingFailureAnalysisReporter   :

***************************
APPLICATION FAILED TO START
***************************

Description:

refusing to start: the database schema is at version 3, newer than version 2, the latest migration this Control Plane (1.0.0) ships. This Control Plane is older than the database: a newer release has migrated it. Run that release or a newer one, or restore the backup taken before the upgrade and start this release on it; see Rollback in the Upgrades guide (docs/operations/upgrades.md#rollback).

Action:

Start the release that migrated the database, or a newer one. Migrations only go forward, so this release cannot run on the schema that release left.

To roll back to this release, restore the database from the backup taken before the upgrade, then start this release on it. Everything written since that backup is lost with it. The steps are under Rollback in the Upgrades guide of the SessionLayer documentation (docs/operations/upgrades.md#rollback).

This Control Plane has not changed the database.
```

It leaves the database as it found it. In Kubernetes the pod goes into
`CrashLoopBackOff`, and `kubectl logs --previous` shows that error. Restore
the pre-upgrade database, and the same release starts.

The release candidates 1.0.0-rc.1 and rc.2 do not refuse. Their Flyway
validation accepts an applied migration newer than any they ship, so they log
a warning, become ready and serve on a schema they were not built for:

```text
2026-12-11T19:12:42.893Z  WARN 1 --- [controlplane] [           main] o.f.core.internal.command.DbMigrate      : Schema "public" has a version (2) that is newer than the latest available migration (1) !
```

Restore the database before you roll back to one of them as well.

### Restore the pre-upgrade database

Restore the backup when the newer release applied a migration, which the
previous Control Plane does not start on, or when the newer release wrote
data you need gone. Everything written after the backup is lost with it:
sessions, audit events (your SIEM keeps its copy) and recording metadata.
Recording objects stay in the WORM store.

1. Follow [Restore the Control Plane's database](disaster-recovery.md#restore-the-control-planes-database).
   At its step 4, start the previous release, never the newer one: the
   newer one would migrate the restored database again on its first start.
2. Check that the restored database carries only the previous release's
   migrations, with the query in [Before you upgrade](#before-you-upgrade).
3. Work through that page's reconciliation sections, as after any restore.

### Gateway

Deploy the previous release; Gateway drains make the swap graceful. An older
Gateway refuses a `gateway.json` with a key it does not know, so remove any
key added by the newer release first, or restore the file you ran the older
release with.

### Agent

The updater's anti-rollback refuses a validly-signed older release by
default, an attack defense, not an obstacle. For a deliberate rollback, pass
`--allow-downgrade` explicitly and record it in your change log, or pin
`--current-version` to the floor you intend. A DaemonSet rolls back like it
upgrades, by moving the image, and the verifier does not run on that path.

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
