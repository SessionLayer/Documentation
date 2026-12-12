# Requirements

What you need before installing SessionLayer. For a disposable single-host
evaluation that skips all of this, use the
[Quickstart](../getting-started/quickstart.md) instead.

## Platforms

| Component | Runs on | Built with |
|---|---|---|
| Control Plane | Linux x86_64 or aarch64, Java 25 runtime | the repo's Maven wrapper (JDK 25) |
| Gateway | Linux x86_64 (release binary, glibc 2.36 or later, or the image); aarch64 (the image only) | Rust 1.97.1 (pinned toolchain) + `protoc` |
| Agent | Linux x86_64 (release binary, glibc 2.36 or later, or the image); aarch64 (the image only) | Rust 1.97.1 (pinned toolchain) + `protoc` |
| Dashboard | any static file host (it is a browser bundle) | Node 22 |

The Gateway and Agent apply in-process seccomp and Landlock hardening at
startup. Landlock filesystem confinement needs Linux ≥ 5.13, and the Agent's
network egress rules need Linux ≥ 6.7 (the practical floor on arm64; see the
[hardening checklist](../security/hardening.md)). The Gateway applies no
Landlock network rules. On an older kernel the
missing layer degrades with a loud warning instead of refusing to start; the
container security context then carries that layer.

> **Note:** the release publishes Gateway and Agent binaries for x86_64 only;
> on aarch64, run the `linux/arm64` image. The code is CI-checked for aarch64,
> but no test suite runs on it: validate the hardened profile on your own arm
> hardware before production, as the sign-off E2Es ran on x86_64
> ([Compatibility and support](../operations/compatibility.md#operating-systems-and-architectures)).

## Container images and charts

| Component | Image | Chart |
|---|---|---|
| Control Plane | `ghcr.io/sessionlayer/controlplane` | `deploy/helm/sessionlayer-controlplane` |
| Gateway | `ghcr.io/sessionlayer/gateway` | `deploy/helm/sessionlayer-gateway` |
| Agent | `ghcr.io/sessionlayer/agent` | `deploy/helm/sessionlayer-agent` |
| Dashboard | `ghcr.io/sessionlayer/dashboard` | `deploy/helm/sessionlayer-dashboard` |

Each image is a `linux/amd64` + `linux/arm64` index carrying the release tag,
signed and attested in the registry, and pulls without a registry login.
Verifying one needs `cosign`, plus the GitHub CLI for the provenance and
`docker buildx` for the SBOM ([Supply chain](../security/supply-chain.md)).

Each chart lives in its component's repository and declares
`kubeVersion: >=1.21.0-0`, the floor for a `policy/v1` PodDisruptionBudget.
Every chart renders a NetworkPolicy unless you turn it off, permitting only the
peers its component talks to. That needs a CNI that enforces NetworkPolicy; on
one that does not, the object is accepted and enforces nothing
([Deploy with Helm](helm.md)).

## Tools

The installation pages run these on the machine you install from:

| Tool | Needed for |
|---|---|
| `git`, `curl`, `jq` | checking out a component at its release tag, the API calls, reading digests and responses |
| Docker, with `buildx` | pulling and inspecting the images; `scripts/release-build.sh`, if you build a component yourself |
| `cosign` | verifying image, chart and release-asset signatures |
| GitHub CLI (`gh`), logged in | `gh attestation verify`, the provenance check |
| `helm` 3 and `kubectl` | installing on Kubernetes |
| `kubeconform` (optional) | schema-checking a chart's render before you apply it ([Deploy with Helm](helm.md#verify-a-render-before-you-apply-it)) |

## Backing services

The full version matrix is in [Compatibility and support](../operations/compatibility.md).

| Service | Version | Used for |
|---|---|---|
| PostgreSQL | 17 | the single source of truth: config, runtime state, audit |
| S3-compatible object store with Object Lock | tested with SeaweedFS 4.56; AWS S3 and Ceph RGW speak the same API | WORM recording storage |
| OIDC identity provider | any spec-compliant IdP | user login (auth-code + PKCE, device flow) |
| Azure Key Vault (optional) | n/a | a production CA backend for the three SSH CAs; shipped and signer-complete |
| AWS KMS (optional) | n/a | a production CA backend for the three SSH CAs; shipped and signer-complete |
| HashiCorp Vault or OpenBao (optional) | tested with Vault 2.2.2 and OpenBao 2.7.3, SSH secrets engine | the `vault` CA backend, which signs through the engine's `/ssh/sign` |
| NATS (HA mode only) | 2.10 | coordination signaling, never session bytes |

Single-instance mode needs Postgres and an S3-compatible object-lock store,
because recording is mandatory; everything else on this list is either optional
or tied to a capability you enable. Versions are what the
platform is developed and continuously tested against.

> **Warning:** `local`, protected by a real key-encryption key, is a
> legitimate production CA backend for every CA kind. See
> [Production hardening](../security/hardening.md). Azure Key Vault, AWS KMS,
> and a HashiCorp Vault or OpenBao SSH secrets engine are the alternatives for
> the three SSH CAs (`user`/`session`/`host`). The internal mTLS CA cannot move
> off `local` regardless. See
> [Certificate authorities](../admin-guides/certificate-authorities.md)
> for the adoption procedures.

## Nodes

Nodes run their own stock OpenSSH `sshd`. There is nothing to install for
agentless access beyond one `TrustedUserCAKeys` line and a host-identity
anchor (host certificate or pinned key). The platform is tested against
OpenSSH 10 on Debian 13. For `scp` in SFTP mode you need OpenSSH 9.0+ on the
node; legacy `scp` mode works everywhere.

The optional [Agent](agent.md) (for outbound-only nodes) requires a dedicated
non-root user. It refuses to start as root.

## Clocks

All components assume NTP-synchronized clocks. Certificates are backdated a few
minutes to tolerate small skew, and the Gateway expires grants conservatively
(early, never late), but a node whose clock is minutes off will reject inner
certificates. Run `chrony` or `systemd-timesyncd` everywhere.

## Network matrix

The full per-listener table lives in the [ports reference](../reference/ports.md).
The shape of the traffic:

| From → to | Protocol | Purpose |
|---|---|---|
| users → Gateway | SSH (`:22`, or a high port behind an L4 LB) | the outer SSH leg |
| Gateway → Control Plane | gRPC over mTLS (`:9443` by convention) | authorization, certificate signing, locks |
| Gateway → nodes | SSH (`:22`) | the inner leg (agentless model) |
| Agents → Gateway | WebSocket over TLS (outbound only) | agent control channel + dial-back |
| Gateway ↔ Gateway | TLS (HA mode) | direct session relay; bytes never touch the bus |
| Gateway → object store | HTTPS | encrypted recording upload (presigned PUT) |
| admins/users → Control Plane | HTTPS (`:8080` behind your L7 LB) | REST API, Dashboard, OIDC pages |
| Control Plane → Postgres | 5432 | all state |

The Gateway needs no inbound reachability from nodes, and agent-model nodes
need no inbound reachability at all.

## Next

- [Install the Control Plane](control-plane.md)
- [Install the Gateway](gateway.md)
- [Quickstart](../getting-started/quickstart.md)
- [Ports reference](../reference/ports.md)
