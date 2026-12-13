# Compatibility and support

Which versions of the SessionLayer components, contracts and charts belong together, which platform
versions they are tested against, how long a release is supported, and how anything frozen in 1.0
changes or goes.

## Versions in the 1.0.0 release

Every component, and its chart, is versioned `1.0.0`, except the Gateway, at its `1.0.1` patch
release ([Known limitations](../known-limitations.md#fixed-in-101) lists what it fixes). The
protocols between components carry their own versions, and the Contracts bundle that defines them
is tagged `v2.0.0`. A bundle tag is not a
component version: the last bundle released before 1.0 was `v0.3.1`, and there is no `v1.x` bundle.

| Component | Version | Chart | gRPC protocol | Agent↔Gateway wire | Recording format | REST API |
|---|---|---|---|---|---|---|
| Control Plane | `1.0.0` | `sessionlayer-controlplane` `1.0.0` | `1.1` | not applicable | stores each SLREC2 recording's digest and key id | serves `/v1` (OpenAPI `1.0.0`) |
| Gateway | `1.0.1` | `sessionlayer-gateway` `1.0.1` | `1.1` | `1.0` | writes SLREC2 | client of the gRPC plane only |
| Agent | `1.0.0` | `sessionlayer-agent` `1.0.0` | `1.1` | `1.0` | not applicable | not applicable |
| Dashboard | `1.0.0` | `sessionlayer-dashboard` `1.0.0` | not applicable | not applicable | reads and verifies SLREC2 | client of `/v1` |
| Contracts bundle | `v2.0.0` | not applicable | `1.1` | `1.0` | SLREC2 | OpenAPI `1.0.0` |

A chart's version always equals its component's version. `GET /v1/version` on the Control Plane and
`--version-json` on the Gateway and Agent report what each one runs, including the protocol ranges
it accepts.

The Control Plane, Gateway and Agent each accept gRPC protocol `1.1` and nothing else (`[1.1, 1.1]`),
and the Gateway and Agent accept wire protocol `1.0` and nothing else (`[1.0, 1.0]`). gRPC protocol
`1.0` is retired. The one-minor-back window first admits an older peer when a protocol moves to its
next minor ([Upgrades](upgrades.md#the-compatibility-contract)). The Gateway↔Gateway relay protocol
is EXPERIMENTAL and outside this table: run every Gateway of a fleet on the same release.

## Tested platform versions

| Platform | Version | Where it is tested |
|---|---|---|
| Kubernetes | `1.37` | All four charts are installed together, from the published release, on a one-node kind cluster (kind `v0.33.0`, Kubernetes `v1.37.0`) by the Gateway's nightly `kind-install` workflow, and on a two-node cluster of the same version in the pre-GA soak. |
| Kubernetes | `1.31` | All four charts render and pass `kubeconform -strict` against the Kubernetes `1.31.0` schemas on every change. The charts declare `kubeVersion: >=1.21.0-0`, the floor for a `policy/v1` PodDisruptionBudget; no version below `1.31` is tested. |
| Helm | `3.19.0` | Every chart is linted, rendered, packaged and pushed with it, and the kind install uses it. The charts are `apiVersion: v2`. Installing from the OCI registry needs Helm `3.8` or later. |
| Java | `25` | The Control Plane is built for Java 25. CI, the release build and the image's runtime are Amazon Corretto 25. |
| PostgreSQL | `17` | The Control Plane's integration tests, the quickstart, the kind install and the soak. No other version is tested. |
| S3-compatible object store with Object Lock | SeaweedFS `4.56` | The recording integration tests. Other S3 stores with Object Lock speak the same API but are not tested. |
| HashiCorp Vault, SSH secrets engine | `2.2.2` | The `vault` CA backend's integration tests. |
| OpenBao, SSH secrets engine | `2.7.3` | The same tests. |
| NATS | `2.10` | The Gateway's HA integration tests. |
| AWS KMS, Azure Key Vault | API emulators | Not tested against the live services; see [Known limitations](../known-limitations.md). |
| OpenSSH on nodes | Debian 13 | The `sshd` the end-to-end tests log in to is Debian 13's. |

## Operating systems and architectures

| Artifact | Platforms |
|---|---|
| Container images, all four | `linux/amd64` and `linux/arm64` |
| Gateway and Agent release binaries | `linux/amd64` only (`<bin>-<version>-linux-amd64`). They link against glibc, and CI holds the symbol versions they need to glibc 2.36 (Debian 12), the glibc of their runtime image. |
| Control Plane jar | any platform with a Java 25 runtime |
| Dashboard bundle | static files, served by any web server |

The arm64 images carry binaries built from the same source and toolchain as the amd64 ones, and the
release runs each arm64 image once, under emulation, to check that it executes. No test suite runs
on arm64: the
end-to-end tests, the kind install, the soak and the security review ran on amd64. Validate the
hardened profile on your own arm64 hosts before production
([Production hardening](../security/hardening.md)).

## Upgrading from 0.0.x

There is no upgrade from 0.0.x: 1.0.0 is a fresh install. A 0.0.x database, its enrolments and its
identities are not migrated, a 0.0.x Gateway or Agent cannot talk to a 1.0 Control Plane (gRPC
protocol 1.0 is retired), and no 1.0 component or tool reads SLREC1, the recording format 0.0.x
wrote. Install 1.0 as a new deployment, enroll its Gateways and nodes, and keep a 0.0.x copy of the
decrypt tool for as long as you retain recordings made before 1.0.

## Support and end of life

SessionLayer supports the two most recent minor releases of a major line. Fixes ship as patch
releases of the latest minor; a security fix also ships for the previous minor. A minor release
reaches end of life when the second minor after it is released: 1.0 is supported until 1.2 ships.

This matches the protocol window: a component speaks to peers one minor release back, so a
supported fleet can always upgrade one component at a time.

## Deprecation and removal

Every surface frozen in 1.0, the protocols, the REST API, the configuration keys and the command
lines, changes only by addition in a minor release. Removing or renaming something takes three
steps:

1. The replacement ships in a minor release.
2. The old element is marked deprecated in that release's notes, in the contract (OpenAPI
   `deprecated: true`, protobuf `[deprecated = true]`), and with a warning at startup for a
   configuration key or flag. It keeps working.
3. It is removed only in the next major release.

A renamed configuration key or flag keeps its old name as an alias, accepted with a warning, until
the next major release. 1.0 already carries deprecated surfaces that 2.0 removes: the Agent's
`--join-token` flag, and the Gateway's `cp_endpoint`, `ha.mode` and
`ha.presence.staleness_ttl_secs` keys, accepted and without effect. Each configuration reference
marks every key with its class: [Control Plane](../reference/config-control-plane.md),
[Gateway](../reference/config-gateway.md), [Agent](../reference/config-agent.md).

EXPERIMENTAL and INTERNAL surfaces are outside this rule: they can change or go in any release.
[Known limitations](../known-limitations.md) lists the experimental features.

## Rolling a Gateway back

The Gateway refuses a configuration file with a key it does not know. A key added in a newer release
therefore stops an older Gateway from starting. Before you roll a Gateway back, remove from its
`gateway.json` every key the older release does not have, or restore the file you ran it with.

## See also

- [Upgrades](upgrades.md)
- [Known limitations](../known-limitations.md)
- [Requirements](../installation/requirements.md)
- [Supply chain](../security/supply-chain.md)
