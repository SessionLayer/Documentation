# Install the Agent

Nodes that cannot accept an inbound connection still need a way in: the
Agent is a minimal Rust process installed on the node that dials out to
your Gateways instead of waiting for one to dial in. By the end of this
page it holds a renewable mTLS identity and splices sessions into the
node's own `sshd` on demand.

You only need the Agent for outbound-only nodes (NAT, egress-only firewalls,
or when you want the node-local second audit trail). Nodes the Gateway can
reach directly are better served agentless: nothing to install at all. See
[Nodes](../admin-guides/nodes.md) for choosing per node.

Prerequisites:

- [ ] the node registered by an admin with `"connectorKind": "agent"` and its
      host-identity anchor ([Nodes](../admin-guides/nodes.md)), under the same
      name you pass to `--node-name`
- [ ] a join credential from an admin: a join token
      (`POST /v1/join-tokens`), an OIDC workload identity, or an
      operator-PKI certificate
- [ ] the Control Plane's mTLS CA certificate (the same
      `cp-mtls-ca.pem` trust anchor Gateways pin; ask your admin)
- [ ] a dedicated non-root user and a data directory on the node
- [ ] outbound reachability to the Control Plane gRPC port and your Gateways

## Verify the binary before it runs

Agent releases ship with a Sigstore signature and SLSA provenance, and the
Agent itself is the verifier: fully offline, against a pinned
`trusted_root.json` you supply
([Supply chain](../security/supply-chain.md#1-pin-the-trust-root-once-per-fleet)
shows where it comes from). The commands on this page use `TAG`, the release
you install. Download the binary and its two bundles from the GitHub Release:

```bash
TAG=v1.0.0
BIN="sessionlayer-agent-${TAG#v}-linux-amd64"
PROV="sessionlayer-agent-${TAG#v}.provenance.sigstore.json"
for f in "$BIN" "$BIN.sigstore.json" "$PROV"; do
  curl -fsSLO "https://github.com/SessionLayer/Agent/releases/download/$TAG/$f"
done
```

On a node with no Agent yet, the only copy of the verifier is the download
itself, and a binary cannot vouch for itself. Check its signature with cosign
first:

```bash
cosign verify-blob "$BIN" \
  --bundle "$BIN.sigstore.json" \
  --certificate-identity "https://github.com/SessionLayer/Agent/.github/workflows/release.yml@refs/tags/$TAG" \
  --certificate-oidc-issuer "https://token.actions.githubusercontent.com"
```

```text
Verified OK
```

Then the Agent's own verifier, which also binds the provenance to the binary
and checks both against your pinned trust root, here at
`/etc/sessionlayer/trusted_root.json`, before the binary ever runs as a
daemon:

```bash
chmod +x "$BIN"
./"$BIN" verify \
  --binary "./$BIN" \
  --blob-bundle "./$BIN.sigstore.json" \
  --provenance "./$PROV" \
  --trusted-root /etc/sessionlayer/trusted_root.json
```

```text
VERIFIED sha256:<digest> identity=https://github.com/SessionLayer/Agent/.github/workflows/release.yml@refs/tags/v1.0.0
```

Exit 0 means it would be trusted to run; exit 2 means refused: wrong
identity, tampered bytes, forged chain, or a downgrade. Updates go through the
same gate and are installed atomically only if they pass:

```bash
sudo sessionlayer-agent update \
  --candidate ./sessionlayer-agent-new \
  --blob-bundle ./new.sigstore.json --provenance ./new.provenance.sigstore.json \
  --trusted-root /etc/sessionlayer/trusted_root.json \
  --install-to /usr/local/bin/sessionlayer-agent
```

`sudo` is for the install path, which root owns. Under systemd with
`--verify-self`, put the new release's bundles at the `--self-*` paths before
you restart, or the new binary refuses to start
([Upgrades](../operations/upgrades.md#on-systemd)).

Anti-rollback is on by default (a candidate older than the running version is
refused). A running Agent can also re-check itself: `run --verify-self` with
the same three bundle flags refuses to start, with exit 1, if its own binary
no longer verifies.

> **Warning:** production `trusted_root.json` must pin the certificate
> transparency logs. The pinned SessionLayer release identity requires CT and
> fails closed without it. See [Supply chain](../security/supply-chain.md) for
> where the trusted root comes from and the full release-verification story.

You can also build from source instead
(`cargo build --release`, Rust 1.97 + `protoc`, from
[SessionLayer/Agent](https://github.com/SessionLayer/Agent)); then your build
is your provenance.

## Join the platform

```bash
sessionlayer-agent run \
  --node-name web-01 \
  --join-method token --join-token-file /run/join-token \
  --cp-endpoint https://cp.example.com:9443 \
  --cp-server-name cp.example.com \
  --bootstrap-ca-file /etc/sessionlayer/cp-mtls-ca.pem \
  --data-dir /var/lib/sessionlayer-agent
```

The Agent generates its keypair locally and sends only a CSR; the private key
never leaves the node (stored `0600`, zeroized in memory). It receives a
generation-0 mTLS identity and renews ahead of expiry for as long as it runs.

`--node-name` is the join key. It attaches the Agent to the node an admin
registered under that name, which is where the node's host-identity anchor
lives. A name registered for the agentless connector is refused, and a name
that does not exist yet creates an anchorless node that can carry no session.
Confirm the registration before the first run.

Three join methods, one outcome (the renewable identity is identical
regardless):

| Method | Flag | Bootstrap proof |
|---|---|---|
| Token | `--join-method token --join-token-file …` | a single-use, short-TTL join token an admin issued via `POST /v1/join-tokens` |
| OIDC | `--join-method oidc --join-token-file …` | a workload identity token (Kubernetes ServiceAccount, CI, cloud), no shared secret; the Control Plane must have `sessionlayer.agent-join.oidc.*` configured |
| mTLS | `--join-method mtls --operator-cert-file … --operator-key-file …` | a certificate from your own PKI, pre-trusted by the Control Plane (`sessionlayer.agent-join.mtls.*`) |

Pass the credential as a file. `--join-token` still takes it inline, but it
is deprecated and removed in 2.0: the process table and shell history show an
inline token, so the Agent logs a warning when you use it.

> **Note:** a token-join Agent that lets its identity fully lapse (or gets
> locked) cannot self-heal: the token was consumed. Re-provision by issuing a
> fresh token via the API; it is a pure API operation precisely so your
> automation can do it without a human.

## Point it at your Gateways

Add one `--gateway-endpoint` per Gateway, each with the name that Gateway
enrolled under:

```bash
sessionlayer-agent run \
  --node-name web-01 \
  --join-method token --join-token-file /run/join-token \
  --cp-endpoint https://cp.example.com:9443 \
  --cp-server-name cp.example.com \
  --bootstrap-ca-file /etc/sessionlayer/cp-mtls-ca.pem \
  --data-dir /var/lib/sessionlayer-agent \
  --gateway-endpoint wss://gw-a.example.com:9444 \
  --gateway-endpoint wss://gw-b.example.com:9444 \
  --gateway-server-name gw-a --gateway-server-name gw-b \
  --min-control-channels 2
```

- `--gateway-server-name` is required with `--gateway-endpoint`: one per
  endpoint in the same order, or one for all. It is the name the Gateway's
  certificate carries, which is its enrolled name, not its hostname, so the
  Agent does not derive it from the URL.
- Each `--gateway-endpoint` must name the same endpoint as that Gateway's
  `ssh.agent.advertise_url`. A Gateway asks for a dial-back at its advertise
  URL, and the Agent refuses a dial-back to any endpoint other than the one
  the request arrived on. The host compares case-insensitively and a missing
  port means 443; anything else that differs refuses every session to the
  node.
- One endpoint is one Gateway. Several Gateways behind one load-balanced name
  are not supported, because a dial-back token is valid only at the Gateway
  that issued it.

## Non-root is enforced, not suggested

The Agent refuses to start as root, before loading any credential. A root
agent could read the node's host keys and impersonate the node, collapsing
the platform's host-identity verification. The systemd unit below runs it
under a dynamic user. To run it any other way, create a dedicated user:

```bash
sudo useradd --system --home /var/lib/sessionlayer-agent --shell /usr/sbin/nologin sessionlayer-agent
sudo install -d -o sessionlayer-agent -g sessionlayer-agent -m 0700 /var/lib/sessionlayer-agent
```

The Agent also disables core dumps and ptrace-dumpability
(`RLIMIT_CORE=0`, `PR_SET_DUMPABLE=0`) before any credential work, so a crash
cannot spill the mTLS key or a join token into a core file. In-process
seccomp and Landlock then confine writes to the data directory and egress to
the Control Plane, the Gateways, the loopback splice, and an OTLP collector if
configured. On a kernel that lacks Landlock (or its network-egress ABI,
Linux ≥ 6.7), the Agent degrades with a loud, logged Accepted-Risk instead of
refusing to start; `--require-full-landlock` turns that degrade into a
startup failure for regimes that cannot accept it.

## Run it under systemd

`deploy/systemd/sessionlayer-agent.service` runs `sessionlayer-agent run`
with the flags in `SESSIONLAYER_AGENT_ARGS`, read from
`/etc/sessionlayer/agent.env`. `deploy/systemd/agent.env.example` is a
complete one to copy from, with `--verify-self` and its three bundle files.
Both files are in an Agent checkout at the tag. Install them, the binary you
verified above, and its two bundles at the paths the example's `--self-*`
flags name:

```bash
git clone --depth 1 --branch "$TAG" https://github.com/SessionLayer/Agent.git
sudo install -m 0755 "./$BIN" /usr/local/bin/sessionlayer-agent
sudo install -d -m 0755 /etc/sessionlayer
sudo install -m 0644 Agent/deploy/systemd/agent.env.example /etc/sessionlayer/agent.env
sudo cp Agent/deploy/systemd/sessionlayer-agent.service /etc/systemd/system/
sudo install -m 0644 "./$BIN.sigstore.json" /etc/sessionlayer/sessionlayer-agent.cosign.sigstore.json
sudo install -m 0644 "./$PROV" /etc/sessionlayer/sessionlayer-agent.provenance.sigstore.json
```

Edit `/etc/sessionlayer/agent.env` for this node: its values are the example
ones on this page. The third `--self-*` file is the trusted root you verified
with, at `/etc/sessionlayer/trusted_root.json`, and `--bootstrap-ca-file` names
the Control Plane's CA certificate at `/etc/sessionlayer/cp-mtls-ca.pem`. The
`--self-*` bundles belong to the binary: replace them whenever you replace it
([Upgrades](../operations/upgrades.md)).

The unit runs with `DynamicUser=yes`, so no fixed user exists to own the
join token file. Hand the token over as a systemd credential, which only this
service can read, at the path the example's `--join-token-file` names:

```bash
sudo install -m 0600 /dev/null /etc/sessionlayer/agent-join-token
# write the token into /etc/sessionlayer/agent-join-token
sudo systemctl edit sessionlayer-agent
```

```ini
[Service]
LoadCredential=join-token:/etc/sessionlayer/agent-join-token
```

```bash
sudo systemctl daemon-reload
sudo systemctl enable --now sessionlayer-agent
```

`StateDirectory=sessionlayer-agent` gives the identity a stable
`/var/lib/sessionlayer-agent` owned by the dynamic user on every start. A join
token is single-use and read only on the first start, so once the identity is
there the token file and the drop-in can go.

The unit sets `RestartPreventExitStatus=3 4`, so it stops and stays failed on
a terminal identity outcome instead of looping. `systemctl kill -s HUP
sessionlayer-agent` renews the identity at once; SIGHUP reloads nothing else.

## Run it in a container

The commands in this section use `TAG`, the release you install. Set it once,
in the shell you run them from:

```bash
TAG=v1.0.0
docker pull "ghcr.io/sessionlayer/agent:$TAG"
```

There is no `:latest`. The image is a `linux/amd64` + `linux/arm64` index with no shell in
the final layer and a numeric `USER 65532`, so `runAsNonRoot` can enforce it
without an `/etc/passwd` lookup. `/var/lib/sessionlayer-agent` is the only path
the process writes, which is what makes a read-only root filesystem hold.

Verify it before you run it, the same way and against the same identity as the
binary:

```bash
DIGEST=$(docker buildx imagetools inspect "ghcr.io/sessionlayer/agent:$TAG" \
  --format '{{json .Manifest}}' | jq -r .digest)

cosign verify "ghcr.io/sessionlayer/agent@$DIGEST" \
  --certificate-identity "https://github.com/SessionLayer/Agent/.github/workflows/release.yml@refs/tags/$TAG" \
  --certificate-oidc-issuer "https://token.actions.githubusercontent.com"
```

Then the provenance, which needs the GitHub CLI, logged in. Pin it to the
release workflow and the tag, the same identity `cosign verify` checks above.
Without `--signer-workflow` and `--source-ref` the command accepts an
attestation from any workflow in the repository:

```bash
gh attestation verify "oci://ghcr.io/sessionlayer/agent@$DIGEST" \
  --repo SessionLayer/Agent \
  --signer-workflow SessionLayer/Agent/.github/workflows/release.yml \
  --source-ref "refs/tags/$TAG"
```

The container takes the same `run` flags as the binary. The Agent splices only
to a loopback address, and a container's loopback is not the node's, so it
shares the node's network namespace (`--network host`) to reach the node's
`sshd`, as the Kubernetes DaemonSet below does. Mount the Control Plane's CA
certificate and the join token read-only, with the token readable by the
container's uid:

```bash
sudo install -d -m 0755 /etc/sessionlayer/agent
sudo install -m 0644 cp-mtls-ca.pem /etc/sessionlayer/agent/cp-mtls-ca.pem
sudo install -o 65532 -g 65532 -m 0400 /dev/null /etc/sessionlayer/agent/join-token
# write the token into /etc/sessionlayer/agent/join-token

docker run -d --name sessionlayer-agent \
  --read-only \
  --user 65532:65532 \
  --security-opt no-new-privileges \
  --network host \
  -v sl-agent-data:/var/lib/sessionlayer-agent \
  -v /etc/sessionlayer/agent:/etc/sessionlayer:ro \
  "ghcr.io/sessionlayer/agent@$DIGEST" run \
  --node-name web-01 \
  --join-method token --join-token-file /etc/sessionlayer/join-token \
  --cp-endpoint https://cp.example.com:9443 \
  --cp-server-name cp.example.com \
  --bootstrap-ca-file /etc/sessionlayer/cp-mtls-ca.pem \
  --data-dir /var/lib/sessionlayer-agent \
  --gateway-endpoint wss://gw-a.example.com:9444 \
  --gateway-server-name gw-a
```

The identity lives in the `sl-agent-data` volume, so a replacement container
keeps it. Docker's restart policies cannot exempt exit codes 3 and 4 (see
[Exit codes](#exit-codes-your-supervisor-should-know)), so the command sets
none.

Build your own from `deploy/Dockerfile` instead if you prefer, and then your
build is your provenance. `deploy/Dockerfile` compiles nothing: it copies the
binary `scripts/release-build.sh` builds inside a digest-pinned Rust image,
which needs only Docker and git and writes `dist/linux-amd64/sessionlayer-agent`.
Run the build script first:

```bash
git clone --depth 1 --branch "$TAG" https://github.com/SessionLayer/Agent.git
cd Agent
scripts/release-build.sh dist amd64
docker build -f deploy/Dockerfile -t sessionlayer-agent .
```

> **Warning:** the container assets do not pass `--verify-self`. The
> `linux/amd64` image carries the release binary itself, but a release
> publishes no `linux/arm64` binary, so no release bundle covers the binary in
> the arm64 image. The image's own signature and provenance are what cover
> what is in it: verify the digest, deploy the digest.

## Deploy on Kubernetes

`deploy/helm/sessionlayer-agent` renders a DaemonSet, a ServiceAccount and a
NetworkPolicy. The Agent takes flags rather than a config file, so the chart
builds an argument list. It creates no Secret:

```bash
kubectl -n sessionlayer create configmap sessionlayer-bootstrap-ca \
  --from-file=ca.pem=cp-mtls-ca.pem

helm install agent deploy/helm/sessionlayer-agent \
  --namespace sessionlayer \
  --set trustAnchor.existingConfigMap=sessionlayer-bootstrap-ca \
  --set image.digest="$DIGEST" \
  --set hostNetwork=true \
  --set 'gateways[0].endpoint=wss://gw-a.example.com:9444' \
  --set 'gateways[0].serverName=gw-a'
```

`join.method` defaults to `oidc`, where the kubelet projects a ServiceAccount
token for the audience the Control Plane validates
(`join.audience`, matching `sessionlayer.agent-join.oidc.audience`). The
`token` and `mtls` methods read a Secret you name in `join.existingSecret`.

The chart keeps each Agent's identity on its node, in a `hostPath` at
`persistence.hostPath` (default `/var/lib/sessionlayer-agent`). Create that
directory on every node before you install, owned by the container's uid:

```bash
sudo install -d -o 65532 -g 65532 -m 0700 /var/lib/sessionlayer-agent
```

`persistence.type` is `Directory`, so on a node without it the pod waits in
`ContainerCreating` with a `hostPath type check failed` event naming the path.
A node added later needs the same step, so for a node pool that scales put it
in the node's bootstrap (cloud-init, user data or machine config).
`DirectoryOrCreate` would have the kubelet create it root-owned `0755`, and
`fsGroup` does not apply to a `hostPath`, so the Agent could not write there.

`persistence.enabled=false` puts the identity in an `emptyDir`. The next pod
start then re-joins, the Control Plane refuses a node whose identity is still
active, and the pod exits 4 and stays down until you delete the node and issue
a fresh join credential. That happens on every node reboot, image bump or
rollout, so keep persistence on outside a throwaway cluster.

Set `hostNetwork=true` for the DaemonSet's stated job. The Agent refuses any
splice address that is not loopback, and a pod's loopback is not the node's, so
without it `--splice-addr` reaches nothing and every session to the node fails
to connect. The chart refuses to render until you set it, which is also what
keeps sharing the node's network namespace a decision you make rather than one
the chart makes for you.

The chart refuses to render rather than installing something that looks healthy
and works for nothing:

| Condition | Why it refuses |
|---|---|
| `gateways` empty | The Agent would join the Control Plane, hold an identity, and serve no session. |
| A `gateways` entry with no `serverName` | The binary refuses to start without one, and there is no default: the certificate carries the enrolled name, not the hostname. |
| `failureDomain` on some entries but not all | The binary aligns the flags by position and refuses a partial list. |
| `minControlChannels` above the number of entries | The Agent can never reach its own floor, so it never becomes healthy. |
| No `trustAnchor.existingConfigMap` | The Agent pins the Control Plane's CA and performs no trust-on-first-use. |
| `hostNetwork` off | The splice address is loopback-only and a pod's loopback is not the node's, so the node's `sshd` is unreachable. The chart renders one container, so nothing else is listening on the pod's loopback either. |
| `terminationGracePeriodSeconds` below `drainDeadlineSecs` | A SIGKILL landing in the credential-persist window leaves a generation the Control Plane reads as a clone and auto-locks, turning a routine node drain into a manual re-provision. |

`minControlChannels` stays at `1` by default. Raising it, with Gateways in
different failure domains, is what makes a single Gateway outage a non-event.

The plain manifests are the non-Helm EXAMPLE, not a promised interface: their contents can change in
any release.
`deploy/kubernetes/agent-daemonset.yaml` carries the same posture, and
`deploy/kubernetes/agent-networkpolicy.yaml` denies all inbound traffic and
scopes egress to the Control Plane, the configured Gateways, and DNS. Their
`image:` line names the release tag; replace it with the digest you verified.
[Deploy with Helm](helm.md) covers what all four charts have in common, and the
static-validation-only status they ship with.

## Exit codes your supervisor should know

| Exit | Meaning | What to do |
|---|---|---|
| 1 | any other failure, including `--verify-self` refusing the binary | fix the cause; a restart is then safe |
| 3 | possible clone: the identity's generation counter forked, or the Control Plane refused a renewal as a generation mismatch, and the identity is now locked | treat as a security event: investigate, then re-provision. The lock never auto-clears |
| 4 | repair needed: the Control Plane refused this identity (locked, unknown or rotated certificate, stale generation) | re-provision the join credential |

On systemd, set `RestartPreventExitStatus=3 4` so the unit does not blindly
restart into a lock it cannot clear. A Kubernetes DaemonSet cannot do this:
`restartPolicy` is fixed to `Always`, so kubelet keeps restarting the
container regardless of exit code. Ship
`observability/prometheus-agent-alert-rules.yaml` alongside the DaemonSet to
page on exit codes 3 and 4 via `kube_pod_container_status_last_terminated_exitcode`
(needs kube-state-metrics scraping the namespace); alerting is the only lever
you have there. The full reason catalog is in the
[Agent runbook](../operations/agent-runbook.md).

## Verify the join

The node appears in the inventory once its Agent holds control channels.
`$TOKEN` is an admin bearer token; see
[Authentication](../admin-guides/authentication.md):

```bash
curl -s -G https://cp.example.com/v1/nodes \
  -H "Authorization: Bearer $TOKEN" | jq '.nodes[] | {name, status, health, owningGateway}'
```

```json
{
  "name": "web-01",
  "status": "active",
  "health": "healthy",
  "owningGateway": "gw-1"
}
```

`health` is what tells you the join took: an agent node reads `healthy` only
while a Gateway holds its control channel on a fresh heartbeat, and
`owningGateway` names that Gateway. The other values are diagnoses rather
than degrees of the same thing:

| You see | It means |
|---|---|
| `unknown`, no `owningGateway` | No Gateway has ever claimed this node. The Agent has not reached one: check `--gateway-endpoint`, the network path, and the Agent's own log |
| `unreachable` | A Gateway held it and the heartbeat went stale. The Agent died, or the path to that Gateway did |
| `unhealthy` | The node has no host-identity anchor, so it is enrolled and unusable whatever the Agent does. This is the auto-created-node case: repair it with `PUT /v1/nodes/{nodeId}/host-anchors` ([Nodes](../admin-guides/nodes.md)) |

In HA deployments give the Agent at least two Gateways in different failure
domains: it holds a control channel to each and survives losing one.

## Next

- [Nodes](../admin-guides/nodes.md)
- [Supply chain](../security/supply-chain.md)
- [Agent configuration reference](../reference/config-agent.md)
- [Agent runbook](../operations/agent-runbook.md)
