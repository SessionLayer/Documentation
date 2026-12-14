# Changelog

Notable changes to the SessionLayer documentation, by release. Versions follow
[Semantic Versioning](https://semver.org/); release tags are `vX.Y.Z`.

## 1.0.1 (2026-12-15)

Corrections to the 1.0.0 documentation, and the Gateway 1.0.1 patch release. The
Control Plane, Agent and Dashboard stay at `1.0.0`.

- The quickstart installs Gateway 1.0.1.
- Gateway 1.0.1: the Gateway installation pages (`installation/gateway.md`, the Gateway chart in
  `installation/helm.md`) and its reference samples move to `v1.0.1`; the other components stay at
  `1.0.0`. The bare-metal hardened profile takes `hardening.run_as_user` again, with the account it
  needs, and says it requires Gateway 1.0.1. Known limitations moves the two Gateway 1.0.0 defects
  1.0.1 fixes under "Fixed in 1.0.1", and Nodes says any host key can be the anchor from 1.0.1.
- The bare-metal installs download and verify the release jar or binary, and the upgrade guide
  gives its Helm and systemd commands (#80).
- Known limitations: Gateway dependencies that are unmaintained upstream,
  RUSTSEC-2026-0543 (`chrono`) and RUSTSEC-2026-0440 (`astral-tokio-tar`),
  both informational and accepted for 1.0.1.
- Audit: the `audit.forward` JSON is marked EXPERIMENTAL where it is described,
  and its `version` field is explained.

## 1.0.0 (2026-12-13)

The documentation of SessionLayer 1.0.0: the Control Plane, Gateway, Agent and
Dashboard `1.0.0` and the Contracts bundle `v2.0.0`. 1.0.0 is a fresh install,
with no upgrade from 0.0.x
([Known limitations](docs/known-limitations.md#no-upgrade-from-00x)).

- **New pages.** [Known limitations](docs/known-limitations.md): what 1.0 does
  not do and what ships EXPERIMENTAL, each with its impact and a workaround
  (#24, #42, #71). [Compatibility and support](docs/operations/compatibility.md):
  the versions that belong together, the platforms 1.0.0 is tested on, the
  support window and the deprecation policy (#25).
- **Every configuration key carries its compatibility class** (#22), and the
  Gateway's `io-backend` subcommand is labelled EXPERIMENTAL (#27).
- **The reference follows the 1.0 contracts:** the REST contract and release
  layout (#19), the OAuth token endpoint (#17), the 9443 gRPC default and the
  new Control Plane keys (#15), the Agent command-line freeze and the Gateway
  binary name (#16), the Vault backend keys, group snapshots and the new meters
  (#26), revoking every pin of an identity (#30), the database timeout keys
  (#53), the log reasons and catalogued actions (#50), and the observability
  probes, span metrics and HA counters (#55).
- **Behaviour now documented:** where SSH authorization gets an identity's IdP
  groups (#8), service-account principals and email folding (#14), the session
  deadline and session-limit defaults (#10), the Gateway's pre-auth bounds
  (#3), the per-connection channel cap (#5), the JIT expiry key (#6), the
  recording store's CA (#4), the 4 MiB gRPC message limit (#9), break-glass user
  verification and its refusals (#21, #49), and the release, audit and
  recording behaviour (#18). Passages the amended requirements contradicted are
  corrected (#23).
- **Certificate authorities.** Staged CA rotation: rotate, distribute, promote,
  drain (#39). The `vault` backend as the signer it is (#44). An external user
  CA, with step-ca and external Vault examples (#60).
- **Recording and audit.** The SLREC2 recorder spool and its crash quarantine
  (#41), and forensic recovery of a quarantined recording (#49). Audit-chain
  verification, prune anchoring and the WORM store's CA (#48), and a
  verification page that stops short of its deadline (#54).
- **Keys and ProxyJump.** A warning against agent forwarding, and the rule that
  a key once pinned to another identity is never pinned automatically (#46).
  The ProxyJump hop decision on both sides (#61, #62, #63), and the P-256 host
  key limit (#66).
- **Supply chain.** The pinned build images as the rebuild recipe (#40), and the
  pinned test and build images (#34, #47).
- **Quickstart and tools.** The quickstart's object store is SeaweedFS (#1),
  ProxyJump is no longer enabled there (#2), and it runs in CI as written,
  nightly and on every pull request (#32). It installs the 1.0 release (#69),
  holds Corretto 25 and PostgreSQL 17 (#56), names its approver
  `sa:quickstart-admin` and runs its Gateway as uid 65532 (#52), and pulls its
  images from the project's mirror (#65). The offline decrypt tool reads
  SLREC2 (#7), is checked against the Contracts vectors in CI (#11, #13), reads
  the object once and writes only what it checked (#45), and releases the
  verified prefix of an INCOMPLETE recording with `--forensic` (#43).

### Fixed in the release candidates

The documentation walk-through and the upgrade checks ran the guides against
the installed release candidates. These changes came out of them:

- **Install pages and disaster recovery.** What the rc.1 walk-through found:
  version references, a build path, the Dashboard's CSP, the chart render check,
  the quickstart's versions, and a disaster-recovery step that deleted the
  active CA's key (#68, #73, #74). The requirements and Helm pages name the
  1.97.1 toolchain and the kind install in CI (#70).
- **Release candidate 2.** The CA key guards, an identity provider behind a
  private CA, and back-channel logout with OIDC off (#72).
- **Upgrades and rollback.** Rolling back after a migration, and the Agent's
  downgrade floor (#75). A Control Plane refuses a database a newer release
  migrated, and the rollback restores the pre-upgrade backup (#76).
- **Known limitations.** Pre-authentication limits under a distributed source
  and the soak as it ran (#71), and the REST API ignoring unknown fields in a
  request body (#78): the two risks accepted from the security review. Each
  entry checked against the last release candidate: the pre-authentication
  timeouts, crashed-Gateway leases, agentless node health, the spool-full
  refusal under `strict: false`, the force-command audit record and the
  ProxyJump gaps are restated as 1.0.0 behaves (#33).
- **Compatibility.** The matrix filled from the last release candidate: the
  Kubernetes, Helm, Java and PostgreSQL versions tested, the protocol ranges,
  the Dashboard's SLREC2 reader, and the platforms each artifact ships for:
  images for amd64 and arm64, release binaries for amd64 only (#33).
- **The guides install 1.0.0.** Every `TAG` line, the sample version outputs,
  and the quickstart's `CP_TAG`, `CP_JAR_VERSION` and `GW_TAG` name the 1.0.0
  release (#33).
