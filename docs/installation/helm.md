# Deploy with Helm

Each component ships its own chart, inside its own repository, under
`deploy/helm/`. There is no umbrella chart: the four components version and
roll independently, and one release object spanning all of them would couple
every upgrade to every other.

| Component | Published chart | Source |
|---|---|---|
| Control Plane | `oci://ghcr.io/sessionlayer/charts/sessionlayer-controlplane` | `deploy/helm/sessionlayer-controlplane` in [SessionLayer/ControlPlane](https://github.com/SessionLayer/ControlPlane) |
| Gateway | `oci://ghcr.io/sessionlayer/charts/sessionlayer-gateway` | `deploy/helm/sessionlayer-gateway` in [SessionLayer/Gateway](https://github.com/SessionLayer/Gateway) |
| Agent | `oci://ghcr.io/sessionlayer/charts/sessionlayer-agent` | `deploy/helm/sessionlayer-agent` in [SessionLayer/Agent](https://github.com/SessionLayer/Agent) |
| Dashboard | `oci://ghcr.io/sessionlayer/charts/sessionlayer-dashboard` | `deploy/helm/sessionlayer-dashboard` in [SessionLayer/Dashboard](https://github.com/SessionLayer/Dashboard) |

Every release pushes its chart to `oci://ghcr.io/sessionlayer/charts/<chart>`
and signs it with the release workflow's identity. The commands on this page
use `TAG`, the release you install, and the chart version is that tag without
the `v`, `${TAG#v}`. Verify the chart's signature before you install it
([Supply chain](../security/supply-chain.md) shows how), then install that
version. For example, with `values.yaml` your own values file for the
Gateway chart, holding the values [Install the Gateway](gateway.md) sets:

```bash
TAG=v1.0.1
helm install gateway oci://ghcr.io/sessionlayer/charts/sessionlayer-gateway \
  --version "${TAG#v}" -f values.yaml
```

The commands on this page install from a checkout of the repository at the
release tag (`deploy/helm/<chart>`), which holds the same chart. To install the
published one instead, replace the path with the OCI reference and add
`--version`.

## How far these charts are verified

Every push runs `helm lint`, `helm template`, the chart's `values.schema.json`
and `kubeconform -strict` against the Kubernetes schemas.

The Gateway repository's `kind-install` workflow also installs all four charts
together into a one-node `kind` cluster (kind v0.33.0, Kubernetes v1.37.0), the
way an operator does, with every chart's NetworkPolicy on. It runs nightly, on
Gateway pull requests that change its chart, its image build or the install harness,
and on dispatch. Each run:

- brings every pod to Ready: the Control Plane migrates its schema and
  generates its certificate authorities, the Gateway enrolls against it over
  mTLS, the Agent DaemonSet joins and registers a control channel on the
  Gateway, and the Dashboard serves its bundle, `/config.js` and a CSP naming
  the configured endpoints;
- checks that the cluster's CNI enforces NetworkPolicy: from a pod that no
  policy names, the Control Plane's REST port answers and its gRPC port does
  not;
- carries SSH sessions end to end, from the runner's `ssh` through the Gateway
  and the Agent to the node's `sshd`, and reads each recording back from the
  object store over HTTPS, sealed;
- deletes the Gateway and Agent pods, then rolls the Gateway Deployment, and
  checks that each replacement loads its identity from its volume and carries
  the next session.

The nightly and pull-request runs build each image from its repository's
`main` and install the charts from there. Dispatched with a release tag, a run
builds nothing. It pulls the four published images and the four published
charts from `ghcr.io` without any registry credential, checks that each chart's
version is the tag without its `v` and its `appVersion` the image tag, and
installs exactly those. `tests/kind/README.md` in the Gateway repository lists
every step.

Read that for exactly what it says, and no further:

- **A release is installed only by a run dispatched for it.** The nightly run
  installs what is on each repository's `main`, not a published release.
- **Only `linux/amd64` runs.** A nightly run builds amd64 images, and a release
  run pulls, by digest, the amd64 image each published index names. Either way
  the runner loads the images into the kind node, so the node itself pulls
  nothing from a registry. No arm64 image is installed.
- **OIDC sign-in is not exercised.** The Control Plane runs with OIDC off. The
  first admin is claimed from the bootstrap credential the pod log prints, and
  the rest of the run uses a client-credentials token.
- **One node, one of everything.** Topology spread, multi-zone scheduling and
  eviction behaviour under a real PodDisruptionBudget are not exercised.

Before the workflow existed, a first install of all four charts, run once by
hand, found three defects that only an install could find:
the Control Plane signed API tokens with a per-process key, so at the chart's
default two replicas a client saw roughly half its calls answered `401`; the
Agent chart kept its mTLS identity on an `emptyDir`, so any pod restart was
unrecoverable without deleting the node by hand; and the Control Plane's
NetworkPolicy could not match the Agent DaemonSet, which must run with
`hostNetwork`.

The plain manifests under each repository's `deploy/kubernetes/` are EXAMPLE manifests for a
deployment that does not use Helm. They are not a promised interface, their contents can change in
any release, and they are validated statically only: no install run applies them. The chart
values are FROZEN.

## Nothing installs with a working credential

No chart defaults a credential to a working value. A missing one fails at
render time with a message naming the value and the keys it expects, so the
failure lands in your terminal, not in a `CrashLoopBackOff` an hour later:

```console
$ helm template cp deploy/helm/sessionlayer-controlplane
Error: execution error at (sessionlayer-controlplane/templates/deployment.yaml:25:28): sessionlayer-controlplane: set recording.worm.endpoint to your WORM object store's URL. The application has no default and refuses to start without one.
```

Set that, and the next one names itself the same way:

```console
$ helm template cp deploy/helm/sessionlayer-controlplane \
    --set recording.worm.endpoint=https://worm.example.com \
    --set oidc.issuer=https://idp.example.com \
    --set oidc.clientId=sessionlayer-controlplane \
    --set oidc.redirectUri=https://cp.example.com/v1/auth/callback
Error: execution error at (sessionlayer-controlplane/templates/deployment.yaml:56:25): sessionlayer-controlplane: set secrets.existingSecret to the name of a Secret carrying SPRING_FLYWAY_PASSWORD, SPRING_FLYWAY_PLACEHOLDERS_CPRUNTIMEPASSWORD, SPRING_R2DBC_PASSWORD, SESSIONLAYER_CA_LOCAL_KEK_BASE64, SESSIONLAYER_OIDC_CLIENT_SECRET, SESSIONLAYER_RECORDING_WORM_ACCESS_KEY and SESSIONLAYER_RECORDING_WORM_SECRET_KEY. This chart never creates one.
```

The pattern is deliberate on a platform whose components refuse to start on a
development credential anyway. The Control Plane will not boot without a real
CA key-encryption key; a chart that supplied one so the install "worked" would
have papered over the control, and every pod would carry certificate authority
private keys wrapped under a public constant.

In the Control Plane and Agent charts every credential is a reference: you name
a Secret you created, and the chart never sees the value. The Dashboard chart
takes no credential at all, since the bundle holds none. Two consequences worth
planning for:

- Rotating one is a Secret update plus a pod restart, not a `helm upgrade`.
- Helm stores the values a release was installed with, inside the cluster.
  Where the credential is a reference, `helm get values` returns a name rather
  than secret material.

### The Gateway's exception

The Gateway reads one JSON file, and that file carries its enrollment token.
There is no per-field environment override, since `SL_GATEWAY_CONFIG` names the
file's path rather than its contents, so the token has to live inside
`gateway.json`. The chart offers the only two shapes that can be right:

- `config.existingSecret` names a Secret whose `gateway.json` key holds the
  complete file. This is the production path: the chart renders no
  configuration of its own, and the token never reaches a values file.
- Left unset, the chart renders `gateway.json` into a Secret it creates, from
  `bootstrap.enrollmentToken` and the values around it. A token passed that way
  does reach Helm's release storage, and stays in the release history.

The token is single-use and short-TTL, so what release storage retains after
enrollment is a spent credential rather than a standing one. That bounds the
exposure. It does not remove it, which is why the first path is the one to
deploy with.

The manifest the chart translates, `deploy/kubernetes/gateway.yaml`, carries the
same file in a Secret you edit in place, so its token reaches no release
storage at all and lands instead in whatever file you edited.

## Pin the image by digest

Every chart takes `image.repository`, `image.tag` and `image.digest`. An empty
tag resolves to the chart's `appVersion`, which is the component release the
chart was published for. A digest wins over a tag whenever both are set:

```bash
TAG=v1.0.0
DIGEST=$(docker buildx imagetools inspect "ghcr.io/sessionlayer/controlplane:$TAG" \
  --format '{{json .Manifest}}' | jq -r .digest)

helm upgrade --install cp deploy/helm/sessionlayer-controlplane \
  --namespace sessionlayer --create-namespace \
  --set image.digest="$DIGEST" \
  --set secrets.existingSecret=sessionlayer-controlplane-secrets \
  --set recording.worm.endpoint=https://worm.example.com \
  --set oidc.issuer=https://idp.example.com \
  --set oidc.clientId=sessionlayer-controlplane \
  --set oidc.redirectUri=https://cp.example.com/v1/auth/callback
```

Verify the digest before you pin it. [Supply chain](../security/supply-chain.md)
covers `cosign verify`, `gh attestation verify` and reading the image's SBOM,
and explains why a registry tag is not the thing to deploy.

## Install order

The order is the platform's trust order, not a Helm constraint:

1. Control Plane. It provisions the certificate authorities and the internal
   mTLS CA on first boot, and nothing else can enroll until it is ready.
2. Gateway. Enrolling needs a running Control Plane, the mTLS trust anchor,
   and a single-use enrollment token you mint over the API.
3. Agent. Its chart refuses to render without at least one Gateway endpoint
   and the name that Gateway enrolled under, so the Gateway comes first.
4. Dashboard, at any point after the Control Plane. Nothing depends on it and
   it depends on nothing but the API.

Each component's installation page covers its own chart's values and the
out-of-band steps around it:
[Control Plane](control-plane.md), [Gateway](gateway.md), [Agent](agent.md),
[Dashboard](dashboard.md).

## Network policy is on by default

All four charts render a NetworkPolicy, enabled, permitting only the peers the
component genuinely talks to. The CIDR lists for peers outside the cluster
start empty: an empty list denies that traffic, which is visible immediately,
where a placeholder range would permit egress to hosts that are not your object
store, your identity provider or your fleet. Fill in the ranges your deployment
needs and no more.

The Dashboard is the exception on its ingress side. Its rule restricts the
port to 8080 and names no source at all, which permits every source a
NetworkPolicy can express. An ingress controller lives in a namespace the chart
cannot guess, so narrowing it with `networkPolicy.ingressFromPodSelector` and
`networkPolicy.ingressFromNamespaceSelector` is left to you.

All of this assumes a CNI that enforces NetworkPolicy. On one that does not,
the objects are accepted by the API server and enforce nothing, which looks
identical to a working policy from `kubectl`.

## Where the charts and the binaries differ

These defaults are accepted for 1.0, and changing any of them later would change behaviour, so they
are FROZEN. Where a chart sets a different value than the binary, the chart's is the production
posture.

| Setting | Binary default | Chart default | Why |
|---|---|---|---|
| Gateway `ssh.source_ip_allowlist` | empty: every source address | required: an empty list refuses to render | The front door names the networks that may reach it. |
| Gateway `ha.drain.readyz_addr` | empty: off | on, port `8081` | The load balancer needs `GET /readyz` to stop routing to a draining Gateway. |
| Gateway `hardening.landlock.enabled` | `false` | `true` (not `required`) | On by default where the deployment can grant it. |
| Gateway `hardening.seccomp.mode` | `off` | `enforce` | The same. |
| Gateway `ssh.recorder.strict` | `true` | `true` | No recording, no session. |
| Gateway `ssh.reeval.mid_session_expiry` | `run_to_ttl` | `run_to_ttl` | Standing sessions run to their grant expiry; JIT and break-glass end on time. |
| Control Plane `sessionlayer.oidc.device.enforce-source-match` | `false` | `false` | A source mismatch is flagged and audited, not denied: users often approve from another network. |
| Control Plane `sessionlayer.node.enrollment-approval-required` | `false` | `false` | A registered node is usable at once; turn it on to require an operator's approval. |
| Agent `--min-control-channels` | `1` | `minControlChannels: 1` | Single-instance; HA deployments set `2`. |
| Agent chart `hostNetwork` | not applicable | `false` | A deliberate opt-in: the Agent's splice address is the node's loopback only with host networking. |

The Gateway's systemd unit sandboxes the process with systemd's own directives (`ProtectSystem=strict`,
`NoNewPrivileges` and others). Landlock and seccomp come from `gateway.json` there, as in the binary:
set `hardening.landlock.enabled` and `hardening.seccomp.mode` in the file.

## Verify a render before you apply it

```bash
helm lint deploy/helm/sessionlayer-controlplane \
  -f deploy/helm/sessionlayer-controlplane/ci/production-values.yaml
```

```console
==> Linting deploy/helm/sessionlayer-controlplane
[INFO] Chart.yaml: icon is recommended

1 chart(s) linted, 0 chart(s) failed
```

Optional: schema-check the rendered manifests against the Kubernetes API as
well. This needs [kubeconform](https://github.com/yannh/kubeconform), an
optional tool ([Requirements](requirements.md#tools)) that fetches the
Kubernetes schemas when it runs:

```bash
helm template cp deploy/helm/sessionlayer-controlplane \
  -f deploy/helm/sessionlayer-controlplane/ci/production-values.yaml \
  | kubeconform -strict -summary
```

```console
Summary: 6 resources found parsing stdin - Valid: 6, Invalid: 0, Errors: 0, Skipped: 0
```

> **Warning:** `helm lint` exits 0 when a required value is missing. It reports
> each one as `[INFO]` and still prints `0 chart(s) failed`:
>
> ```console
> $ helm lint deploy/helm/sessionlayer-controlplane
> engine.go:214: [INFO] Missing required value: sessionlayer-controlplane: set secrets.existingSecret to the name of a Secret carrying SPRING_FLYWAY_PASSWORD, ...
> engine.go:214: [INFO] Missing required value: sessionlayer-controlplane: set recording.worm.endpoint to your WORM object store's URL. ...
> ==> Linting deploy/helm/sessionlayer-controlplane
> [INFO] Chart.yaml: icon is recommended
>
> 1 chart(s) linted, 0 chart(s) failed
> $ echo $?
> 0
> ```
>
> A clean lint tells you the chart's structure and schema are sound and tells
> you nothing about whether it would refuse an unsafe install. `helm template`
> is the command that fails on a missing credential, which is why both are run
> above and why neither substitutes for the other. Without kubeconform, run
> `helm template` on its own, as in
> [Nothing installs with a working credential](#nothing-installs-with-a-working-credential).

Each chart's `ci/` directory holds the values file it is linted and
schema-checked against, with every optional path switched on. Start from it
when you want to see what a fully-configured render looks like.

Those two commands are the ones CI runs. Every repository's `ci.yml` carries a
`chart` job, on every push and every pull request, alongside the build gate and
the image job. It lints each chart, renders every values file in `ci/`, and
schema-checks the output with `kubeconform -strict`. helm, kubeconform and the
Kubernetes API version are all pinned, the last of those because the schemas are
fetched per run and an unpinned version moves what a green check means. The job
reads kubeconform's JSON summary rather than its exit code, which is `0` over an
empty file and reports a schema it could not find as skipped rather than as
failed.

The half of that job with teeth asserts the charts refuse what they must refuse.
Everything above would still pass if every `required` in a chart were deleted,
so the job also renders with each secret reference removed and demands a failure
naming it. That is the property this page describes, checked rather than
asserted.

## See also

- [Supply chain](../security/supply-chain.md): verifying an image before you pin its digest
- [Production hardening](../security/hardening.md): the go-live checklist the charts do not enforce for you
- [Deployment topology](../operations/deployment-topology.md): what talks to what, and on which port
