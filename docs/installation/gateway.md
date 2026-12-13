# Install the Gateway

Every SSH session in SessionLayer passes through the Gateway, the Rust
process that terminates and re-originates it and the only one that ever
sees plaintext. That [Tier-0](../reference/glossary.md) role is why this
page ends with more than a running process: a renewable mTLS identity
issued by the Control Plane, listening for SSH, and ready to broker
sessions to nodes.

Treat its placement accordingly, with dedicated hosts or a dedicated
namespace, minimal operator access, and the hardened profile below switched
on. The [trust model](../security/trust-model.md) explains why this one
component carries the blast radius.

Prerequisites:

- [ ] a running [Control Plane](control-plane.md), reachable from the Gateway
      host on the mTLS gRPC port
- [ ] a [Gateway](https://github.com/SessionLayer/Gateway) checkout at the tag
      you are deploying, for the chart, the manifests and the systemd unit,
      none of which are distributed separately
- [ ] an admin bearer token holding `gateway:enroll`, for the one-time
      enrollment steps

## Pick a deployment model

| | Container (recommended) | Bare-metal / VM (systemd) |
|---|---|---|
| SSH port | high port (`:2222`), Service/LB maps `:22` to it | binds `:22` directly |
| Privilege | starts non-root (uid 65532) | starts root, drops after bind ([the hardened profile](#turn-on-the-hardened-profile)) |
| Assets | `deploy/helm/sessionlayer-gateway/`, or the EXAMPLE `deploy/kubernetes/gateway.yaml` | `deploy/systemd/sessionlayer-gateway.service` |
| Filesystem | read-only rootfs + Landlock | `ProtectSystem=strict` + Landlock |
| Egress control | the chart's `networkPolicy.*`, or the EXAMPLE `deploy/kubernetes/networkpolicy.yaml` | host firewall |

`deploy/kubernetes/gateway.yaml` ships a Secret holding `gateway.json`, a
ConfigMap holding the Control Plane's CA certificate, a Deployment with the
`Recreate` update strategy, a PersistentVolumeClaim for the data directory,
and a `LoadBalancer` Service mapping port `22` to the container's `2222`. Its readinessProbe polls the Gateway's own `GET /readyz`
surface (`ha.drain.readyz_addr`), so the Service stops routing to a pod that is
unready or draining before the pod stops listening.

## Get the image

The commands on this page use `TAG`, the Gateway release you install. Set it
once, in the shell you run them from:

```bash
TAG=v1.0.1
docker pull "ghcr.io/sessionlayer/gateway:$TAG"
```

There is no `:latest`. The image is a `linux/amd64` + `linux/arm64` index, runs as uid
65532 with no shell in the final layer, and writes only to
`/var/lib/sessionlayer-gateway`, so it needs nothing beyond a
`readOnlyRootFilesystem: true` pod and that one volume.

Verify it before you run it. The signature and the provenance sit in the
registry beside the image:

```bash
DIGEST=$(docker buildx imagetools inspect "ghcr.io/sessionlayer/gateway:$TAG" \
  --format '{{json .Manifest}}' | jq -r .digest)

cosign verify "ghcr.io/sessionlayer/gateway@$DIGEST" \
  --certificate-identity "https://github.com/SessionLayer/Gateway/.github/workflows/release.yml@refs/tags/$TAG" \
  --certificate-oidc-issuer "https://token.actions.githubusercontent.com"
```

Then the provenance, which needs the GitHub CLI, logged in. Pin it to the
release workflow and the tag, the same identity `cosign verify` checks above.
Without `--signer-workflow` and `--source-ref` the command accepts an
attestation from any workflow in the repository:

```bash
gh attestation verify "oci://ghcr.io/sessionlayer/gateway@$DIGEST" \
  --repo SessionLayer/Gateway \
  --signer-workflow SessionLayer/Gateway/.github/workflows/release.yml \
  --source-ref "refs/tags/$TAG"
```

Deploy `$DIGEST`, not the tag. A registry tag can be re-pushed to different
bytes and the manifest that names it looks unchanged.
[Supply chain](../security/supply-chain.md) covers reading the image's SBOM and
the rest of the release evidence.

## Get the binary (bare metal)

A bare-metal Gateway runs the release binary under the systemd unit from a
checkout at the tag. Take the binary from the GitHub Release and verify its
signature before it runs:

```bash
git clone --depth 1 --branch "$TAG" https://github.com/SessionLayer/Gateway.git
cd Gateway

BIN="sessionlayer-gateway-${TAG#v}-linux-amd64"
curl -fsSLO "https://github.com/SessionLayer/Gateway/releases/download/$TAG/$BIN"
curl -fsSLO "https://github.com/SessionLayer/Gateway/releases/download/$TAG/$BIN.sigstore.json"

cosign verify-blob "$BIN" \
  --bundle "$BIN.sigstore.json" \
  --certificate-identity "https://github.com/SessionLayer/Gateway/.github/workflows/release.yml@refs/tags/$TAG" \
  --certificate-oidc-issuer "https://token.actions.githubusercontent.com"

sudo install -m 0755 "$BIN" /usr/local/bin/sessionlayer-gateway
```

```text
Verified OK
```

[Supply chain](../security/supply-chain.md#verify-any-release-artifact) adds the
provenance check and the signed `SHA256SUMS`.

## Build from source

Building from source stays supported, and then your build is your provenance.
Build the binary the way the release does: `scripts/release-build.sh` compiles
it inside a digest-pinned Rust image, so it needs only Docker and git, and
writes `dist/linux-amd64/sessionlayer-gateway`. `deploy/Dockerfile` compiles
nothing. It copies that binary into the image, so run the build script first:

```bash
git clone --depth 1 --branch "$TAG" https://github.com/SessionLayer/Gateway.git
cd Gateway
scripts/release-build.sh dist amd64
docker build -f deploy/Dockerfile -t sessionlayer-gateway .
# bare-metal alternative: install the same binary
# sudo install dist/linux-amd64/sessionlayer-gateway /usr/local/bin/sessionlayer-gateway
```

> **Note:** building from a clone means you run whatever the checkout contains.
> For anything beyond evaluation, build from a reviewed, pinned commit or tag,
> not a moving branch.

## Write the config

The Gateway reads one JSON config file, from `--config <path>` or the
`SL_GATEWAY_CONFIG` environment variable. There is no built-in default path:
started with neither, the Gateway runs on compiled-in defaults, which listen
for nothing and point at `127.0.0.1`. Write the file to
`/etc/sessionlayer/gateway.json`, the path the container image, the systemd
unit and the Kubernetes manifest all pass. A minimal enrolling Gateway:

```json
{
  "cp_mtls_endpoint": "https://cp.example.com:9443",
  "data_dir": "/var/lib/sessionlayer-gateway",
  "bootstrap": {
    "enrollment_token": "",
    "ca_cert_path": "/etc/sessionlayer/cp-mtls-ca.pem",
    "gateway_name": "gw-1",
    "server_name": ""
  },
  "ssh": {
    "listen_addr": "0.0.0.0:2222",
    "host_key_path": "/var/lib/sessionlayer-gateway/host_key",
    "agent": {
      "listen_addr": "0.0.0.0:9444",
      "advertise_url": "wss://gw.example.com:9444"
    },
    "recorder": {
      "upload_ca_pem_path": "/etc/sessionlayer/worm-ca.pem"
    }
  }
}
```

Leave `bootstrap.enrollment_token` empty in the file and fill it in with the
real token, from your secrets manager or a templated config, right before
first start. It is a secret and the Gateway itself has no environment-variable
override for it. `server_name` empty means the host part of
`cp_mtls_endpoint` is used for server-certificate verification.

`ssh.recorder.upload_ca_pem_path` names the CA certificate your recording
object store's HTTPS certificate chains to. Recordings upload over HTTPS only
and the Gateway trusts no built-in root store, so it refuses to start without
this file.

`ssh.agent.listen_addr` is the agent transport, and it is off unless you set
it. That is the port Agents dial and the port peer Gateways use for the byte
relay in HA, so a Gateway without it can serve agentless nodes only. Leave it
out if every node in reach is agentless; the next guide,
[Enroll nodes](../admin-guides/nodes.md), needs it. Set `advertise_url` to the
`wss://` URL Agents should dial back to: a wildcard `listen_addr` without it
is a startup error, since the Gateway hands that URL to Agents and `0.0.0.0`
is not something they can dial.

Agents must be configured with that same URL. The Agent refuses a dial-back
to any endpoint other than the `--gateway-endpoint` its control channel came
in on, comparing the host case-insensitively and reading a missing port as
443, so an `advertise_url` that names the Gateway differently fails every
session to its agent nodes. Give each Gateway its own URL: several Gateways
behind one load-balanced name are not supported, because a dial-back token is
valid only at the Gateway that issued it.

Every remaining knob (PROXY protocol, source-IP allowlist, addressing,
recorder, HA, hardening) is in the
[Gateway configuration reference](../reference/config-gateway.md).

## Enroll it (one-time trust bootstrap)

A Gateway proves itself to the Control Plane once, with an operator-provisioned
single-use enrollment token (the Gateway's equivalent of an Agent's join
token). From then on it holds a CP-issued renewable mTLS identity with a
generation counter, and it is a first-class, lockable principal. Two API calls,
both needing the `gateway:enroll` platform permission and nothing else. `$TOKEN`
is your admin bearer token.

`gateway:enroll` is its own permission rather than a reuse of `node:enroll`: a
Gateway is the only component that sees session plaintext, so admitting one is
a heavier authority than enrolling a node. Grant it deliberately, and see
[RBAC](../admin-guides/rbac.md) for how to put it in a role.

### 1. Export the internal mTLS CA certificate

This is the trust anchor the Gateway pins to recognize the genuine Control
Plane before it has any identity. It is public material: the CA certificate
only, never key material.

```bash
curl -s https://cp.example.com/v1/cas/mtls/trust-anchor \
  -H "Authorization: Bearer $TOKEN" \
  | jq -r .pem > cp-mtls-ca.pem
```

The response also carries `fingerprintSha256`, the SHA-256 of the
certificate's DER. Check it against the copy you land on the Gateway host, so a
substituted anchor is caught before it is trusted. The two commands print the
same hex:

```bash
curl -s https://cp.example.com/v1/cas/mtls/trust-anchor \
  -H "Authorization: Bearer $TOKEN" | jq -r .fingerprintSha256
openssl x509 -in cp-mtls-ca.pem -outform der | sha256sum
```

Copy `cp-mtls-ca.pem` to the Gateway host at the `bootstrap.ca_cert_path` you
configured.

### 2. Mint a single-use enrollment token

The token is bound to the Gateway's name; only its SHA-256 lands in the
database:

```bash
ENROLLMENT_TOKEN=$(curl -s https://cp.example.com/v1/gateway-enrollment-tokens \
  -H "Authorization: Bearer $TOKEN" \
  -H "Content-Type: application/json" \
  -d '{ "gatewayName": "gw-1", "ttlSeconds": 7200 }' | jq -er .token)
```

The response's `token` is the raw token, returned exactly once; the command
keeps it in `ENROLLMENT_TOKEN`, which the Kubernetes install below passes to
the chart. For a container or systemd Gateway, deliver it out of band to the
Gateway host now. `GET /v1/gateway-enrollment-tokens` lists active tokens as
metadata only and never returns the value again, and
`DELETE /v1/gateway-enrollment-tokens/{id}` revokes an unused one.

### 3. Start it

Fill the real token into the config on the Gateway host, then start it:

```bash
# container: the image's default command is --config /etc/sessionlayer/gateway.json
docker run -d --name sessionlayer-gateway \
  --read-only \
  -v /etc/sessionlayer:/etc/sessionlayer:ro \
  -v sessionlayer-gateway-data:/var/lib/sessionlayer-gateway \
  -p 2222:2222 -p 9444:9444 \
  "ghcr.io/sessionlayer/gateway@$DIGEST"

# bare-metal / systemd, from the Gateway checkout
sudo install -d -m 0700 /var/lib/sessionlayer-gateway
sudo cp deploy/systemd/sessionlayer-gateway.service /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now sessionlayer-gateway
```

The unit makes the whole file system read-only except `data_dir`, which must
exist before the first start. Without it the unit fails in a loop with
`status=226/NAMESPACE` and `Failed to set up mount namespacing:
/var/lib/sessionlayer-gateway: No such file or directory`.

The Gateway generates a keypair locally, sends a CSR, receives its
generation-0 mTLS identity, and persists it under `data_dir`. The private key
never leaves the Gateway. The token self-destructs on use, so a replay finds
nothing.

> **Note:** if a Gateway is ever compromised, you do not chase its
> certificate. [Lock it](../admin-guides/locks.md) instead. A locked Gateway
> is refused renewal and new work immediately.

## Deploy on Kubernetes

`deploy/helm/sessionlayer-gateway` renders `gateway.json` into a Secret rather
than a ConfigMap, because that file carries the enrollment token. Land the
Control Plane's CA certificate and your object store's CA certificate as
ConfigMaps first, then install.
`$ENROLLMENT_TOKEN` is the token step 2 kept, `$DIGEST` the digest you
verified above, and `worm-ca.pem` your object store's CA certificate:

```bash
kubectl -n sessionlayer create configmap sessionlayer-bootstrap-ca \
  --from-file=ca.pem=cp-mtls-ca.pem
kubectl -n sessionlayer create configmap sessionlayer-worm-ca \
  --from-file=ca.pem=worm-ca.pem

helm install gw deploy/helm/sessionlayer-gateway \
  --namespace sessionlayer \
  --set trustAnchor.existingConfigMap=sessionlayer-bootstrap-ca \
  --set ssh.recorder.uploadCa.existingConfigMap=sessionlayer-worm-ca \
  --set bootstrap.gatewayName=gw-1 \
  --set bootstrap.enrollmentToken="$ENROLLMENT_TOKEN" \
  --set 'ssh.sourceIpAllowlist={10.0.0.0/8}' \
  --set image.digest="$DIGEST"
```

To keep the token out of a values file and out of Helm's release storage
entirely, put the whole `gateway.json` in a Secret you create yourself and set
`config.existingSecret` to its name. The chart then renders no configuration of
its own, and `ssh.listenPort`, `ssh.agent.listenPort` and `ha.drain.readyzPort`
become yours to keep in step with what the file says, since the chart cannot
read it. With `ssh.recorder.uploadCa` set, the chart projects the CA to
`/etc/sessionlayer/recorder-upload-ca.pem`, so point the file's
`ssh.recorder.upload_ca_pem_path` there.

The chart refuses to render rather than installing something unsafe:

| Condition | Why it refuses |
|---|---|
| `ssh.sourceIpAllowlist` empty | The Gateway's own default is allow-all with a warning. The check runs after `config.overrides` merges, so it cannot be stepped around by accident. |
| `bootstrap.enabled` with no token, name or trust anchor | A Gateway with neither an identity nor a complete bootstrap block can never obtain one, and never says why. |
| `bootstrap.enabled=false` with `persistence.enabled=false` | Without bootstrap the Gateway can only load an identity it already holds, and an `emptyDir` starts empty on every pod, so there is never one to load. |
| no `ssh.recorder.uploadCa.existingConfigMap` while `ssh.recorder.require_https` is on | The Gateway trusts no built-in root store for the recording upload, so it would refuse to start. Turning `require_https` off in `config.overrides`, for a plain-HTTP development store, lifts it. |
| `terminationGracePeriodSeconds` at or below the drain budget | The kubelet would SIGKILL mid-drain and live sessions would lose their finalized recordings. |
| `replicaCount` above 1 | One release deploys one Gateway. Every pod reads the same configuration, so they enroll with the same single-use token and all but the first crash-loop on `UNAUTHENTICATED`. With `persistence.enabled` they would instead share one data directory, and one identity used twice reads to the Control Plane as a clone, which auto-locks it. |
| `podDisruptionBudget.minAvailable` not below `replicaCount` | Such a budget refuses every voluntary eviction and hangs a node drain. |

Three values worth setting deliberately:

- `persistence.enabled` is `true`: the data directory is a 1 Gi
  `ReadWriteOnce` claim the chart creates, or the one you name in
  `persistence.existingClaim`. A claim the chart creates carries
  `helm.sh/resource-policy: keep`, because the enrolled identity outlives the
  release. Off, the data directory is an `emptyDir` and every restart
  re-enrolls, which needs a fresh single-use token each time.
- `ssh.agent.advertiseUrl` empty derives the in-cluster Service address, which
  is right only when your nodes are in this cluster. A fleet outside it needs
  the address of the load balancer they can actually reach, and the Agents'
  `--gateway-endpoint` must name that same address.
- `service.externalTrafficPolicy` is `Local`, because `ssh.sourceIpAllowlist`
  compares against the address that reaches the Gateway. Under Kubernetes'
  `Cluster` policy, kube-proxy forwards to another node and rewrites the source
  to a node address, and the allowlist then filters on that instead of on your
  clients. The other way out is `ssh.proxy.lbCidrs`, which turns on PROXY
  protocol v2: name your load balancer's ranges there, enable the header on it,
  and the Gateway reads the client address out of that header. Both directions
  fail closed, so a connection from those ranges without a header is dropped,
  and so is one from anywhere else.

The Deployment's update strategy is `Recreate`, whatever `persistence` is set
to. The identity store takes an exclusive lock on the data directory, so a
surge pod started beside the old one could never take it. An upgrade therefore
takes this Gateway out of rotation from the old pod's drain until the new pod
is ready. Serving through an upgrade takes more than one Gateway.

A second Gateway is a second release, with its own name, its own enrollment
token and its own values file. For a fleet serving agent-based nodes,
`ha.coordination` must move off `in_process`: it reaches no other process, so a
session landing on a Gateway that does not own the node's agent channel has no
way to signal the one that does. See
[High availability](../admin-guides/high-availability.md).

> **Note:** the manifests under `deploy/kubernetes/` are EXAMPLE manifests, not a promised
> interface: their contents can change in any release. The [Helm charts](helm.md) are the
> supported Kubernetes install, and their values are FROZEN.

The plain manifests remain the non-Helm reference. Apply
`deploy/kubernetes/networkpolicy.yaml` and `deploy/kubernetes/gateway.yaml`,
replacing the manifest's `image:` tag with the digest you verified.

> **Warning:** `gateway.yaml` carries `gateway.json` in a Secret, with
> `REPLACE_WITH_ENROLLMENT_TOKEN` where the token goes. Filling that in writes a
> live credential into a file on your disk, so edit a copy outside the
> repository and delete it once the Gateway has enrolled. The token is
> single-use, so what a stray copy holds afterwards is spent rather than
> standing.

[Deploy with Helm](helm.md) covers what all four charts have in common, and the
static-validation-only status they ship with.

## Turn on the hardened profile

The binary hardens itself at startup: a Landlock filesystem and egress
sandbox, a seccomp syscall allow-list, and on bare metal a privilege drop. The
container/systemd assets add the OS layer on top. Neither layer trusts the
other. `hardening` is a top-level key of the same `gateway.json`:

```json
{
  "hardening": {
    "landlock": {
      "enabled": true,
      "read_only_paths": ["/etc/sessionlayer", "/etc/ssl/certs", "/etc/resolv.conf",
                          "/etc/hosts", "/etc/nsswitch.conf", "/lib", "/lib64",
                          "/usr/lib", "/dev", "/proc"],
      "read_write_paths": ["/var/lib/sessionlayer-gateway"]
    },
    "seccomp": { "mode": "enforce" }
  }
}
```

The file is strict JSON: no comments, no trailing commas. Merge this key into
the object you wrote above rather than keeping it in a second file.

On bare metal, add the privilege drop to the same `hardening` object:
`"run_as_user": "sessionlayer"`. A Gateway started as root then takes its
listening sockets, hands `data_dir` to that user while it is still root's, and
becomes the user before it opens `data_dir` or calls the Control Plane. The
account has to exist. Create it, then restart:

```bash
sudo useradd --system --home /var/lib/sessionlayer-gateway --shell /usr/sbin/nologin sessionlayer
sudo systemctl restart sessionlayer-gateway
```

Once the Gateway is up, its log names the drop:

```bash
sudo journalctl -u sessionlayer-gateway -o cat | grep "privilege dropped"
```

```text
2026-12-13T23:35:19.315215Z  INFO privilege dropped after binding and handing over the data directory (irreversible) uid=996 gid=996 handed_over=6 data_dir=/var/lib/sessionlayer-gateway
```

`handed_over` counts the paths that changed owner: the whole of `data_dir` on
the first start with `run_as_user`, `0` on every start after it. `data_dir` has
to be root's and private (`0700`, as the start block creates it) or already the
user's; any other owner or mode stops the start. The files the config names,
`bootstrap.ca_cert_path` and `ssh.recorder.upload_ca_pem_path`, are read after
the drop, so the user has to be able to read them. `gateway.json` itself is
read as root, so it can stay `0600`.

> **Warning:** `run_as_user` needs Gateway 1.0.1 or later. A 1.0.0 Gateway
> with it set refuses every session with `session cannot start: recording
> unavailable` ([Known limitations](../known-limitations.md#gateway-100-the-privilege-drop-broke-recording-on-bare-metal)).

In a container leave `run_as_user` out: the image already runs as uid 65532,
and a Gateway that is not root refuses to start with it set.

`read_only_paths` has no default, and Landlock denies whatever no rule
allows. An empty list therefore confines the Gateway to `data_dir` alone,
which costs it its own config file, the mTLS trust anchor, the system CA
bundle and DNS resolution. Start from the list above and add what your host
needs.

> **Note:** if recording is on, keep `ssh.recorder.spool_dir` inside
> `data_dir` (the daemon defaults it there). A spool path outside the Landlock
> read-write set, such as `/tmp`, is denied and tears the session down
> mid-stream.

Roll seccomp out as `off` → `log` (run a full session, check audit logs) →
`enforce`. A hardening step that is requested but cannot be applied fails
startup: `run_as_user` set on a process that is not root, an unknown user, or
a Landlock/seccomp rule the kernel supports but rejects. The single exception
is a kernel that lacks Landlock or seccomp entirely, which degrades with a
loud warning instead of refusing to start; lean on the container's read-only
rootfs and dropped capabilities on such a host. (`seccomp: enforce` on a
kernel with no seccomp support at all is the one case that still surfaces as
a startup error, since even probing for it takes a syscall.)

`landlock.required` is how you refuse that degrade. With it set, the Gateway
aborts unless Landlock enforces in full, so a host with no Landlock, or an
older kernel that can only enforce part of the ruleset, never carries
sessions. It is the Gateway's counterpart to the Agent's
`--require-full-landlock`, and on the component that sees session plaintext it
is worth setting once you have confirmed the fleet's kernels support it.

> **Warning:** the default-deny egress NetworkPolicy in
> `deploy/kubernetes/networkpolicy.yaml` is a load-bearing production
> control, not an optional extra. It scopes egress to cluster DNS, the
> Control Plane's mTLS gRPC port, the node subnet, and the WORM object store,
> and ingress to the SSH, agent-transport, and readiness ports only. A
> Gateway that can reach anything can exfiltrate anything: apply it, or its
> firewall equivalent, before real traffic. See the
> [hardening checklist](../security/hardening.md).

## Give it an address users can reach

Decide how users name nodes: wildcard DNS (`ssh deploy@web-01.ssh.example.com`
with a `*.ssh.example.com` record pointing at the Gateway) or username encoding
(`ssh 'deploy%web-01'@gw.example.com`), and set the matching config
(`ssh.node_dns_suffixes`, `ssh.target_separator`). Gateway-terminated
ProxyJump (`ssh.proxy_jump`) is experimental in 1.0 and off by default; the
[configuration reference](../reference/config-gateway.md) lists its gaps.
Details and the exact client experience are in
[SSH access](../user-guide/ssh-access.md) and
[Nodes](../admin-guides/nodes.md).

If the Gateway sits behind an L4 load balancer, enable PROXY protocol v2 and
list the LB's addresses. Headers from anyone else are rejected, and a missing
header from the LB is rejected too: fail closed both ways.

## Verify

Enrollment is the step that can silently not have happened, so check it
first. The Gateway logs the moment it has an identity and is listening:

```bash
docker logs sessionlayer-gateway 2>&1 | grep "outer SSH leg listening"
# systemd:
sudo journalctl -u sessionlayer-gateway | grep "outer SSH leg listening"
```

```text
2026-08-15T20:03:35.772250Z  INFO outer SSH leg listening addr=0.0.0.0:2222
```

No such line means it never got that far: read the log from the top. A
`UNAUTHENTICATED` in a restart loop means the enrollment token was already
spent, and the fix is a fresh one rather than a retry.

Then confirm the Control Plane agrees, which is the half the Gateway's own
log cannot tell you (`gateway:enroll`):

```bash
curl -s -G https://cp.example.com/v1/gateways \
  -H "Authorization: Bearer $TOKEN" \
  --data-urlencode "name=gw-1" | jq '.items[] | {name, status, fingerprintSha256}'
```

```json
{
  "name": "gw-1",
  "status": "active",
  "fingerprintSha256": "eab996c8cceed7c1b7c43661efd1673e95563e2679d546040cce18ce298d5f85"
}
```

A row with your Gateway's name is an enrolled, lockable principal. An empty
`items` list means the Gateway is running on compiled-in defaults and has not
enrolled at all.

Only then is the SSH front door worth testing:

```bash
ssh -p 2222 'deploy%web-01'@gw.example.com
# expect: a generic authentication failure. No access rules exist yet, so
# every credential is refused (denials are deliberately uninformative).
```

That refusal is the platform working, not a misconfiguration: it proves the
listener is up and the policy path is default-deny. Continue with
[node enrollment](../admin-guides/nodes.md) and [RBAC](../admin-guides/rbac.md),
then connect for real.

## Next

- [Enroll nodes](../admin-guides/nodes.md)
- [RBAC](../admin-guides/rbac.md)
- [High availability](../admin-guides/high-availability.md)
- [Gateway configuration reference](../reference/config-gateway.md)
