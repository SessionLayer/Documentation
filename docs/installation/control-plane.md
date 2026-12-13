# Install the Control Plane

SessionLayer's Control Plane is the platform's single source of truth: a
Java process that owns Postgres for identity, RBAC, locks, and audit, and
exposes it to Gateways and Agents over mTLS gRPC and to admins over REST.
Working through this page takes a bare checkout to migrations applied, all
three SSH certificate authorities and the internal mTLS CA provisioned, and
a first admin ready to log in.

Prerequisites:

- [ ] PostgreSQL 17 reachable, with a database and an owner role for SessionLayer
- [ ] Java 25 to run the jar directly, or Docker/Kubernetes to run the
      container image instead
- [ ] a [ControlPlane](https://github.com/SessionLayer/ControlPlane) checkout
      at the tag you are deploying, for the chart, the manifests and the
      systemd unit, none of which are distributed separately

## Pick a deployment model

| | Container (Kubernetes) | Bare-metal / VM (systemd) |
|---|---|---|
| Assets | `deploy/helm/sessionlayer-controlplane/`, or the EXAMPLE `deploy/kubernetes/control-plane.yaml` | `deploy/systemd/sessionlayer-control-plane.service` |
| Identity | non-root (uid 65532), read-only rootfs | `DynamicUser=yes`: no privileged port to bind, no local state to keep a stable UID for |
| Config | a ConfigMap + a Secret, both plain `SPRING_*`/`SESSIONLAYER_*` env vars | one `EnvironmentFile` |
| Egress control | the EXAMPLE `deploy/kubernetes/networkpolicy.yaml` | host firewall |

Unlike the Gateway, the Control Plane binds no privileged port and keeps no
local persistent state (every secret lives in Postgres or the mounted config
above), so there is no privilege-drop-after-bind step and no data volume to
provision either way.

## Get it

The commands on this page use `TAG`, the release you install. Set it once, in
the shell you run them from:

```bash
TAG=v1.0.0
docker pull "ghcr.io/sessionlayer/controlplane:$TAG"
```

There is no `:latest`. The image is a `linux/amd64` + `linux/arm64` index carrying Amazon
Corretto's Java 25 runtime on a distroless base, so there is no shell, no package
manager and no JDK tooling in it. `USER` is a numeric 65532, which is what lets Kubernetes
`runAsNonRoot` enforce it without an `/etc/passwd` lookup, and `/tmp` is the
only path the process writes.

> **Note:** the image runs the release jar itself. The release workflow builds
> the jar once, attaches it to the GitHub Release, copies it into both
> platforms' images, and checks the jar in each image against the digest it
> built. The image's own signature, provenance and SBOM cover the image
> ([Supply chain](../security/supply-chain.md)).

Verify it before you run it. The signature and the provenance sit in the
registry beside the image, so this needs nothing downloaded first:

```bash
DIGEST=$(docker buildx imagetools inspect "ghcr.io/sessionlayer/controlplane:$TAG" \
  --format '{{json .Manifest}}' | jq -r .digest)

cosign verify "ghcr.io/sessionlayer/controlplane@$DIGEST" \
  --certificate-identity "https://github.com/SessionLayer/ControlPlane/.github/workflows/release.yml@refs/tags/$TAG" \
  --certificate-oidc-issuer "https://token.actions.githubusercontent.com"
```

Then the provenance, which needs the GitHub CLI, logged in. Pin it to the
release workflow and the tag, the same identity `cosign verify` checks above.
Without `--signer-workflow` and `--source-ref` the command accepts an
attestation from any workflow in the repository:

```bash
gh attestation verify "oci://ghcr.io/sessionlayer/controlplane@$DIGEST" \
  --repo SessionLayer/ControlPlane \
  --signer-workflow SessionLayer/ControlPlane/.github/workflows/release.yml \
  --source-ref "refs/tags/$TAG"
```

Deploy `$DIGEST`, not the tag. A registry tag can be re-pushed to different
bytes and every manifest naming it looks unchanged.
[Supply chain](../security/supply-chain.md) covers reading the image's SBOM and
the rest of the release evidence.

To run the jar directly, under systemd or by hand, start from a checkout at the
tag, which also carries the systemd unit:

```bash
git clone --depth 1 --branch "$TAG" https://github.com/SessionLayer/ControlPlane.git
cd ControlPlane
```

Then take the release jar from the GitHub Release and verify its signature
before it runs. The commands below expect it at `dist/controlplane.jar`:

```bash
JAR="controlplane-${TAG#v}.jar"
curl -fsSLO "https://github.com/SessionLayer/ControlPlane/releases/download/$TAG/$JAR"
curl -fsSLO "https://github.com/SessionLayer/ControlPlane/releases/download/$TAG/$JAR.sigstore.json"

cosign verify-blob "$JAR" \
  --bundle "$JAR.sigstore.json" \
  --certificate-identity "https://github.com/SessionLayer/ControlPlane/.github/workflows/release.yml@refs/tags/$TAG" \
  --certificate-oidc-issuer "https://token.actions.githubusercontent.com"

mkdir -p dist && mv "$JAR" dist/controlplane.jar
```

```text
Verified OK
```

[Supply chain](../security/supply-chain.md#verify-any-release-artifact) adds the
provenance check and the signed `SHA256SUMS`.

Or build the jar yourself, the way the release does: `scripts/release-build.sh`
compiles it inside a digest-pinned JDK image, so it needs only Docker and git,
and writes the same `dist/controlplane.jar`. `deploy/Dockerfile` compiles
nothing. It copies that jar into the image, so run the build script first:

```bash
scripts/release-build.sh dist amd64
ls dist/controlplane.jar

# and, to build the container image around that jar:
docker build -f deploy/Dockerfile -t sessionlayer-controlplane .
```

> **Note:** building from a clone means you run whatever the checkout
> contains. For anything beyond evaluation, build from a reviewed, pinned
> commit or tag, not a moving branch. [Supply chain](../security/supply-chain.md)
> covers verifying released artifacts.

## Configure the database: two roles, on purpose

The Control Plane connects to Postgres twice, as two different roles:

- Flyway migrations run once at startup as the owner role
  (`spring.flyway.*`). It creates schemas, tables, triggers, and the
  restricted runtime role.
- Runtime traffic uses the restricted `cp_runtime` role (`spring.r2dbc.*`).
  It cannot alter tables, cannot disable the audit append-only trigger, and
  cannot update or delete audit rows. A compromised application credential is
  contained by the database itself.

Set the runtime password before first boot, in both places, to the same
value. Generate one with `openssl rand -hex 24` (a hex string is alphanumeric,
which the runtime password must be):

```properties
spring.flyway.url=jdbc:postgresql://db.example.com:5432/sessionlayer
spring.flyway.user=sessionlayer
spring.flyway.password=<owner-password>
# Substituted into ALTER ROLE on the FIRST migration only. Set it now, not later.
spring.flyway.placeholders.cpRuntimePassword=<runtime-password>

spring.r2dbc.url=r2dbc:postgresql://db.example.com:5432/sessionlayer
spring.r2dbc.username=cp_runtime
spring.r2dbc.password=<runtime-password>
```

The Control Plane refuses to start while any of the three database passwords
is one this project publishes: the shipped `cp_runtime` and `sessionlayer`
defaults, or a deploy example's `REPLACE-ME-…` placeholder. The comparison
ignores case and surrounding blanks, and runs before the first migration, so
the runtime role never gets a published password. Only
`sessionlayer.ca.local.allow-dev-kek=true`, which marks a development
deployment, lifts the check.

> **Warning:** the runtime password placeholder is applied only on the first
> migration and must be alphanumeric (it is substituted into an
> `ALTER ROLE … PASSWORD` literal). To rotate later, run
> `ALTER ROLE cp_runtime PASSWORD '…'` in Postgres and update
> `spring.r2dbc.password` in lockstep. Changing the placeholder afterwards
> rotates nothing.

`spring.flyway.placeholders.cpRuntimePassword` is a `Map` key. Spring's general
relaxed-binding documentation warns that Map keys sourced from environment
variables get lower-cased, which would suggest
`SPRING_FLYWAY_PLACEHOLDERS_CPRUNTIMEPASSWORD` can only ever address
`cpruntimepassword`. Verified against this exact env var name on Spring Boot
4.1.0, it binds correctly: setting it as a plain environment variable,
alongside `SPRING_R2DBC_PASSWORD`, is safe.

## Set the CA key-encryption key

On first boot the Control Plane generates its three SSH CAs and the internal
mTLS CA. With the default local CA backend the private keys are
envelope-encrypted at rest under a key-encryption key you provide:

```properties
# 32 bytes, base64. Generate with: openssl rand -base64 32
sessionlayer.ca.local.kek-base64=<your-kek>
```

> **Warning:** if you set no KEK the Control Plane refuses to start, rather
> than silently encrypting CA keys under a public dev constant. The escape
> hatch, `sessionlayer.ca.local.allow-dev-kek=true`, is for development only.
> Every CA starts on `local` at cold start, so set a real KEK regardless of
> what you do afterward. The internal mTLS CA cannot move off `local` at all,
> so this KEK always protects it; the three SSH CAs (`user`/`session`/`host`)
> can later be adopted onto Azure Key Vault or AWS KMS, at which point their
> keys leave the database entirely. Take the KEK from your secrets manager and
> keep it out of the database's backup path. See
> [Certificate authorities](../admin-guides/certificate-authorities.md).

## Run it

### Plain jar (evaluation)

Write the `properties` blocks on this page, with your values, to
`/etc/sessionlayer/controlplane.properties`, then start the jar you built:

```bash
java -jar dist/controlplane.jar \
  --spring.config.additional-location=file:/etc/sessionlayer/controlplane.properties
```

### Docker

```bash
docker run -d --name sessionlayer-controlplane \
  -e SPRING_R2DBC_URL=r2dbc:postgresql://db.example.com:5432/sessionlayer \
  -e SPRING_R2DBC_USERNAME=cp_runtime \
  -e SPRING_R2DBC_PASSWORD=<runtime-password> \
  -e SPRING_FLYWAY_URL=jdbc:postgresql://db.example.com:5432/sessionlayer \
  -e SPRING_FLYWAY_USER=sessionlayer \
  -e SPRING_FLYWAY_PASSWORD=<owner-password> \
  -e SPRING_FLYWAY_PLACEHOLDERS_CPRUNTIMEPASSWORD=<runtime-password> \
  -e SESSIONLAYER_CA_LOCAL_KEK_BASE64=<your-kek> \
  --read-only --tmpfs /tmp:rw,exec,nosuid,size=256m \
  -p 8080:8080 -p 9443:9443 \
  "ghcr.io/sessionlayer/controlplane@$DIGEST"
```

> **Note:** `--tmpfs /tmp` alone defaults to `noexec`, which blocks Netty's
> native epoll transport from unpacking its library there; the process still
> starts (it falls back to NIO with a log warning), but pass `exec` to keep
> the native transport available.

The image bakes in no `JAVA_TOOL_OPTIONS`, because heap and GC belong to
whatever knows the memory limit. Wherever you set one, set the heap with it:
`-e JAVA_TOOL_OPTIONS=-XX:MaxRAMPercentage=75.0` alongside a `--memory` cap.
The JVM's own default of 25% undersizes the heap for a WebFlux, gRPC and R2DBC
workload; the chart's `java.toolOptions` does this for you.

### Kubernetes, with Helm

`deploy/helm/sessionlayer-controlplane` renders a Deployment, a Service, a
ConfigMap, a ServiceAccount, a PodDisruptionBudget and a NetworkPolicy. It
creates no Secret, so make yours first, from the key list in
`deploy/kubernetes/secret.example.yaml`:

```bash
kubectl create namespace sessionlayer
kubectl -n sessionlayer apply -f my-controlplane-secrets.yaml

helm install cp deploy/helm/sessionlayer-controlplane \
  --namespace sessionlayer \
  --set secrets.existingSecret=sessionlayer-controlplane-secrets \
  --set image.digest="$DIGEST" \
  --set recording.worm.endpoint=https://worm.example.com \
  --set oidc.issuer=https://idp.example.com \
  --set oidc.clientId=sessionlayer-controlplane \
  --set oidc.redirectUri=https://cp.example.com/v1/auth/callback
```

Replace the `worm` and `idp` hosts with your object store and identity
provider. For an OTP, pins or machine-identity-only deployment, drop the three
`oidc.*` values and set `oidc.enabled=false` instead.

The values that decide whether the install is a safe one:

| Value | Default | Why it decides |
|---|---|---|
| `secrets.existingSecret` | `""` | Names the Secret carrying the two database passwords, the CA key-encryption key, the OIDC client secret, and the object-store credentials. The OIDC state HMAC key is optional: unset, it is derived from the key-encryption key. Rendering fails without it, naming every key. |
| `recording.worm.endpoint` | `""` | Required. Rendering fails without it, and the application has no default either: outside development it refuses to start without one. |
| `image.digest` | `""` | Wins over `image.tag`. Pin the digest you verified above. |
| `networkPolicy.enabled` | `true` | Default-deny in both directions. `wormCidrs` and `oidcCidrs` start empty, so egress to your object store and IdP is denied until you name the ranges. |
| `podDisruptionBudget.minAvailable` | `1` | Rendering fails when this is not below `replicaCount`, because such a budget refuses every voluntary eviction and hangs a node drain. |
| `serviceAccount.automountServiceAccountToken` | `false` | The Control Plane never calls the Kubernetes API, so a projected token is credential surface with no purpose. |

No value turns on the development key-encryption key. Doing that takes a
deliberate `extraEnv` entry, which is the point: a chart that defaulted one so
the install "worked" would have wrapped every certificate authority private key
under a public constant.

The chart runs no migration Job and no init container. Flyway runs inside
Spring's context refresh, and `/actuator/health/readiness` does not report
ready until it and both bootstrap runners have finished, so the readiness probe
is what gates traffic on the migration. `probes.startup.failureThreshold` of 60
allows five minutes for it, which also covers a second replica waiting out
Flyway's database-level lock during a rolling update. Lowering it is how a slow
first migration becomes a restart loop. After startup, readiness also requires
the database to answer and the gRPC listener to be serving, so a replica that
loses either leaves the Service while liveness stays up.

The chart's own `README.md` documents every value.
[Deploy with Helm](helm.md) covers what all four charts have in common, and
the static-validation-only status they ship with.

### Kubernetes, plain manifests

> **Note:** the manifests under `deploy/kubernetes/` are EXAMPLE manifests, not a promised
> interface: their contents can change in any release. The [Helm charts](helm.md) are the
> supported Kubernetes install, and their values are FROZEN.

```bash
kubectl create namespace sessionlayer
kubectl apply -n sessionlayer -f deploy/kubernetes/networkpolicy.yaml
# fill in deploy/kubernetes/secret.example.yaml with real values first:
kubectl apply -n sessionlayer -f deploy/kubernetes/secret.example.yaml
kubectl apply -n sessionlayer -f deploy/kubernetes/control-plane.yaml
```

`deploy/kubernetes/control-plane.yaml` ships a Deployment (2 replicas), a
Service named `controlplane`, a ServiceAccount, a ConfigMap, and a
PodDisruptionBudget. Its readiness probe polls `/actuator/health/readiness`,
which does not report ready until Flyway and both startup jobs (CA
provisioning, first-admin bootstrap) have finished, so a load balancer never
routes to a pod mid-migration. Running two replicas through a rolling update can run Flyway
from two pods at once; this is safe by construction, since Flyway takes a
Postgres-level lock before migrating, so the second pod's Flyway blocks, then
finds nothing left to apply.

Readiness also covers the database connection and the gRPC listener, as in the
chart.

Its `image:` line names the release tag. Replace it with the digest you
verified before applying, for the same reason the chart takes one.

### systemd (bare metal)

```bash
sudo mkdir -p /opt/sessionlayer /etc/sessionlayer
sudo cp dist/controlplane.jar /opt/sessionlayer/controlplane.jar
sudo cp deploy/systemd/control-plane.env.example /etc/sessionlayer/control-plane.env
sudo chmod 600 /etc/sessionlayer/control-plane.env
# edit the file with real values, then:
sudo cp deploy/systemd/sessionlayer-control-plane.service /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now sessionlayer-control-plane
```

The unit reads its configuration from `control-plane.env` alone, not from a
properties file. Every `properties` block on this page goes into that file as
an environment variable: upper-case the key and turn each `.` and `-` into
`_`, so `sessionlayer.rest-security.basic-auth.username=installer` becomes
`SESSIONLAYER_REST_SECURITY_BASIC_AUTH_USERNAME=installer`. A value goes in as
it is, a BCrypt hash's `$` signs included: systemd does not expand variables
in an `EnvironmentFile`. Without an IdP, set `SESSIONLAYER_OIDC_ENABLED=false`
and delete the file's other `SESSIONLAYER_OIDC_*` lines.

The unit runs under `DynamicUser=yes`: systemd allocates an unprivileged UID
for the process's lifetime with no `useradd` step, since the Control Plane
needs no privileged port and keeps no local state to own across restarts.

First boot, in order: Flyway migrates the empty database, the CA provisioning
job idempotently creates the three SSH CAs plus the internal mTLS CA, and the
first-admin bootstrap arms itself. Startup is unattended; the only external
dependency is Postgres.

## Claim the first admin

An unconfigured system has empty RBAC and would deny everyone, so a one-time
bootstrap provisions the initial platform admin. Pick one of two paths:

- Config-named OIDC subject: set
  `sessionlayer.bootstrap.admin-subject=<oidc-subject>` (and
  `sessionlayer.bootstrap.admin-subject-kind=user|group`) before first boot;
  that identity is the first platform admin.
- Printed-once credential: with no subject configured, the Control Plane
  prints a bootstrap credential to its log exactly once; claiming it
  provisions the admin.

Either way the bootstrap self-disables once a platform admin exists, and its
use is audited.

The claim grants the platform-admin role to a **subject**. It does not hand you
a credential. So the subject you name has to be one you can already
authenticate as, and which one that is depends on whether you run an IdP.

### With an IdP

Your OIDC subject is the subject. Configure OIDC, claim with that subject, sign
in, and the bearer token you receive carries the admin role. Nothing else is
needed, and the rest of this section does not apply.

### Without an IdP

A subject nobody can authenticate as is a locked-out system, so arm one
narrow scheme before first boot, use it once to mint a durable machine
credential, then switch it off. Set these alongside the rest of your
configuration:

The escape hatch is a bootstrap tool, not a credential. Its whole job is to
let you claim one credential and create another.

```properties
sessionlayer.rest-security.basic-auth.enabled=true
sessionlayer.rest-security.basic-auth.username=installer
# BCrypt hash of the password, never the password itself.
sessionlayer.rest-security.basic-auth.password-hash=$2b$10$examplehashonlynotarealhash
sessionlayer.rest-security.basic-auth.allowed-cidrs=203.0.113.7/32
```

Generate the hash with any BCrypt tool, for example
`htpasswd -bnBC 10 "" '<password>' | tr -d ':\n'` from `apache2-utils`. It is
a bare BCrypt hash: Spring's `{bcrypt}` prefix is not used, and OpenSSL cannot
produce this format. If no BCrypt tool is available, the Control Plane's own
encoder ships inside its jar.

> **Warning:** HTTP Basic is not a first-class scheme. It is reachable only
> from the listed CIDRs, it must sit behind HTTPS, and the Control Plane warns
> at every startup while it is on. Scope the CIDR to the one workstation doing
> the install, and turn it off at the end of this section.

**Reach the Control Plane directly for the steps below, or list your ingress
in `sessionlayer.web.trusted-proxies` first.** The escape hatch matches
`allowed-cidrs` against the client address. Through a proxy that is not in
`trusted-proxies`, that address is the proxy's own, so the request is refused
unless the proxy's address is in the list, which would open the hatch to
everyone behind it. Port-forward to the pod, or use the service address inside
the cluster, and put that address in `allowed-cidrs`, not the load balancer's.

This matters more than it looks: the refusal is a plain `401`, identical to a
wrong password, on the one step where you hold no other credential. An
operator who has not read this has nothing to go on.

The same trap has a local form. If you reach the API as `localhost`, list
`::1/128` alongside `127.0.0.1/32`: the gate compares the peer address, and a
`localhost` that resolves over IPv6 is judged against a rule you did not think
you were writing. Addressing `127.0.0.1` explicitly avoids the question.

Boot, then read the printed credential from the log. Under systemd, that is
the journal:

```bash
sudo journalctl -u sessionlayer-control-plane | grep -o 'FIRST-ADMIN BOOTSTRAP CREDENTIAL (shown once): [A-Za-z0-9_-]*'
```

> **Warning:** the credential is printed to the Control Plane's console on
> first boot, so any log shipper attached to that output captures it, and it
> stays in your log store after you claim it. Either claim it before pointing
> a shipper at a fresh Control Plane, or treat the first-boot logs as secret
> material and purge them once the bootstrap has self-disabled. The
> config-named OIDC subject path avoids this entirely, since nothing is
> printed.

Claim it with the subject set to **the Basic username**, because that is the
identity your requests will carry. The claim itself is unauthenticated: the
printed credential is the only thing proving you may make it.

```bash
curl -s https://cp.example.com/v1/bootstrap/claim \
  -H "Content-Type: application/json" \
  -d '{ "credential": "<the printed credential>", "subject": "installer" }'
```

```json
{"status":"provisioned"}
```

> **Warning:** the subject must be exactly the identity you will authenticate
> as, as the log line says: your OIDC subject with an IdP, the Basic username
> without one. Without an IdP, sending an OIDC-shaped subject provisions an
> admin nobody can authenticate as, and the bootstrap self-disables behind you.

Now create a service account and issue it a credential, authenticating with
Basic. `-u installer` carries no password, so `curl` prompts for it on the
terminal; inside a command substitution the prompt still appears, but a
non-interactive paste of the whole block hangs waiting for it. Type the
password when asked, or use `-u installer:$PASSWORD` if you accept it landing
in your shell history:

```bash
SA_ID=$(curl -s -u installer https://cp.example.com/v1/service-accounts \
  -H "Content-Type: application/json" \
  -d '{ "name": "platform-admin-bot", "authMethod": "client_secret" }' | jq -r .id)

curl -s -u installer https://cp.example.com/v1/service-accounts/$SA_ID/credentials \
  -H "Content-Type: application/json" \
  -d '{ "credentialType": "client_secret" }'
```

The secret comes back exactly once, and it stops working after 90 days unless
you set `ttlSeconds` (at most 365 days). For a long-lived integration prefer
`private_key_jwt`, which keeps no shared secret at rest;
[Authentication](../admin-guides/authentication.md) shows it. This one step
is a shell prompt on install day, where signing a JWT to obtain your first
token is circular, so `client_secret` is the practical choice here even though
it is the weaker one in steady state.

Bind the account to the `platform-admin` role the bootstrap created:

```bash
ROLE_ID=$(curl -s -u installer "https://cp.example.com/v1/roles?limit=200" \
  | jq -r '.items[] | select(.name=="platform-admin") | .id')

curl -s -u installer https://cp.example.com/v1/role-bindings \
  -H "Content-Type: application/json" \
  -d '{ "roleId": "'"$ROLE_ID"'", "subjectKind": "user", "subject": "sa:platform-admin-bot" }'
```

The `subject` is `sa:` followed by the account's name, not its id. A service
account's principal is always `sa:<name>`, and no person's identity can start
with `sa:`, so an account can never be named into someone else's bindings,
whatever it is called.

Exchange the credential for a bearer token. The token endpoint takes a form
body, and the account authenticates with HTTP Basic, its name as the user and
the secret as the password. Replace `<secret>` with the secret returned above:

```bash
TOKEN=$(curl -s -u 'platform-admin-bot:<secret>' \
  --data-urlencode grant_type=client_credentials \
  https://cp.example.com/v1/oauth2/token | jq -r .access_token)
```

That `$TOKEN` is what every other guide expects. It lasts five minutes
(`sessionlayer.machine.token-ttl`), so when a later call answers `401`, run
this exchange again.

Finally, remove the four `basic-auth` properties and restart. Confirm it is
gone: the startup warning should no longer appear, a Basic request should be
refused, and the bearer token should still work.

## Distribute the session CA trust line

Nodes trust the platform's session CA and nothing else, so every node needs its
public key before it can accept a session. Export it once here and hand it to
your config management:

```bash
curl -s https://cp.example.com/v1/cas/session/public-key \
  -H "Authorization: Bearer $TOKEN" \
  | jq -r '.trusted[].opensshPublicKey' > sessionlayer_session_ca.pub
```

This is public verification material and safe to distribute widely. The same
endpoint serves the `host` CA, which clients need for the ProxyJump
`@cert-authority` line. [Nodes](../admin-guides/nodes.md) covers installing it
into `TrustedUserCAKeys`, and
[Certificate authorities](../admin-guides/certificate-authorities.md) covers
redistributing it during a rotation, before the incoming key is promoted.

## The two network surfaces

| Listener | Default | Who connects |
|---|---|---|
| REST API + OIDC pages | `:8080` (`server.port`) | admins, users, the Dashboard, machine clients |
| mTLS gRPC plane | `:9443` (`sessionlayer.mtls.server.port`) | Gateways and Agents only |

The Gateway's `cp_mtls_endpoint` and the Agent's `--cp-endpoint` default to
the same `9443`, and the image `EXPOSE`s it, so nothing needs to move it. If
you change the port, change every Gateway and Agent endpoint with it. See
[Ports](../reference/ports.md) for the complete matrix.

Run the REST surface behind your TLS-terminating L7 load balancer, on HTTPS
only, and list the balancer's addresses in
`sessionlayer.web.trusted-proxies`:

```properties
# The proxies in front of :8080 whose X-Forwarded-For is believed (CIDRs).
sessionlayer.web.trusted-proxies=10.0.12.0/28
```

Replace `10.0.12.0/28` with the range your proxies connect from. From a peer
in that list, the Control Plane takes the client address from
`X-Forwarded-For`, read right to left past the trusted hops, and the request's
scheme, host and port from `X-Forwarded-Proto`, `X-Forwarded-Host` and
`X-Forwarded-Port`, which keeps OIDC redirect URIs and issuer URLs correct
behind TLS termination. From any other peer it drops every forwarding header
unread, so a client cannot choose its own address by sending one. The client
address keys the authentication rate limits, the Basic escape hatch, the
device-flow source correlation and the audit `sourceIp`.

> **Warning:** with the list empty, the default, every client behind the
> balancer is keyed by the balancer's address and shares one set of
> rate-limit buckets, so one caller can spend the allowance on
> `/v1/auth/verify`, `/v1/oauth2/token` and `/v1/auth/backchannel-logout` for
> everyone. Any peer inside the list can name any client address, so list only
> the proxies themselves, never a whole pod network.

The Control Plane logs which proxies it trusts at startup. A list entry that
is not a CIDR, or is shorter than `/8` (IPv4) or `/32` (IPv6), fails startup.

The gRPC plane needs no external load-balancer TLS: the Control Plane mints
its own server certificate from the internal mTLS CA at runtime. Set
`sessionlayer.mtls.server.hostnames` to the DNS names Gateways and Agents will
dial, so they land in the certificate's SANs.

## Recording store

Point the Control Plane at your WORM bucket (it issues presigned PUTs;
recording bytes never pass through it):

```properties
sessionlayer.recording.worm.endpoint=https://s3.example.com
sessionlayer.recording.worm.bucket=sessionlayer-recordings
sessionlayer.recording.worm.region=us-east-1
# Blank access-key = the AWS default credential chain / IAM role.
sessionlayer.recording.worm.access-key=
sessionlayer.recording.worm.secret-key=
```

The endpoint and the credential have no default. Outside development the
Control Plane refuses to start without an endpoint, or with the development
store's published secret or a `REPLACE-ME` placeholder as a credential
([configuration reference](../reference/config-control-plane.md#worm-object-store-sessionlayerrecordingworm)).

For a store behind a private CA, name a PEM bundle of the CA certificates that
may issue its TLS certificate:

```properties
sessionlayer.recording.worm.tls.ca-file=/etc/sessionlayer/worm-ca/ca.pem
```

The Control Plane's S3 client then trusts those certificates alone, and
nothing else in the process trusts them: the identity provider has its own
bundle ([Identity provider behind a private CA](#identity-provider-behind-a-private-ca)),
and the cloud key services keep the JVM's default trust. The endpoint must be
`https`: the Control Plane refuses to start with the bundle set and an `http`
endpoint, or with a bundle that holds no certificate.

With the Helm chart, put the bundle in a ConfigMap and name it in
`recording.worm.tls.caBundle.existingConfigMap`, with
`recording.worm.tls.caBundle.key` naming the ConfigMap key that holds it
(default `ca.pem`). The chart mounts it read-only at
`/etc/sessionlayer/worm-ca/ca.pem` and sets
`sessionlayer.recording.worm.tls.ca-file` to that path. Left empty, the
default, the store gets the JVM's default trust.

The customer recording public key, retention, and compliance-vs-governance
mode are operator settings rather than properties, managed over the API at
`/v1/operator-settings`. Configure them in
[Session recording](../admin-guides/session-recording.md).

## Identity provider behind a private CA

When your IdP's TLS certificate is issued by a private CA, give the Control
Plane a PEM bundle of the CA certificates that may issue it:

```properties
sessionlayer.oidc.tls.ca-file=/etc/sessionlayer/oidc-ca/ca.pem
```

OIDC discovery, the JWKS and the token endpoint then go through one client
that trusts those certificates alone, with host name verification still on.
If the discovery document names its JWKS or token endpoint on another host,
the bundle must also hold the CA that issued that host's certificate. The
issuer must be `https`: the Control Plane refuses to start with the bundle set
and an `http` issuer, or with a bundle it cannot read or that holds no
certificate.

Nothing else in the process trusts the bundle. Do not replace the JVM's trust
store through `JAVA_TOOL_OPTIONS` or `java.toolOptions` instead: every other
outbound client would inherit it.

With the Helm chart, put the bundle in a ConfigMap and name it in the chart
values:

| Value | Default | Effect |
|---|---|---|
| `oidc.tls.caBundle.existingConfigMap` | `""` | The ConfigMap holding the bundle. With `oidc.enabled`, the chart mounts it read-only at `/etc/sessionlayer/oidc-ca/ca.pem` and sets `sessionlayer.oidc.tls.ca-file` to that path. Empty, the IdP gets the JVM's default trust. |
| `oidc.tls.caBundle.key` | `ca.pem` | The ConfigMap key that holds the bundle. |

```bash
kubectl -n sessionlayer create configmap idp-ca --from-file=ca.pem=idp-ca.pem

helm upgrade cp deploy/helm/sessionlayer-controlplane \
  --namespace sessionlayer \
  --reuse-values \
  --set oidc.tls.caBundle.existingConfigMap=idp-ca
```

Replace `idp-ca.pem` with the file holding your IdP's CA certificates.

To check the trust, load the sign-in page. Its `Content-Security-Policy`
names the origin of your IdP's authorization endpoint in `form-action` only
once the Control Plane has read the discovery document over TLS:

```bash
curl -s -o /dev/null -D - https://cp.example.com/v1/auth/verify \
  | grep -i '^content-security-policy'
```

```text
Content-Security-Policy: default-src 'none'; style-src 'sha256-9AOOk2SWesi3l5iu6IS3yyFEMFgNKwcueoTfAbxe/58='; form-action 'self' https://idp.example.com; frame-ancestors 'none'; base-uri 'none'
```

`form-action 'self';` with no IdP origin means the Control Plane could not
read the discovery document: check the bundle against the IdP's certificate
chain, and that `networkPolicy.oidcCidrs` admits the IdP. A first sign-in then
exercises the token endpoint and the JWKS over the same trust.

## Before production

Work through the [production hardening checklist](../security/hardening.md).
It covers the CA key-encryption key, Postgres HA with synchronous replication
for the authz/audit tables, HTTPS origins, and the session-limit defaults
(10 concurrent sessions, 8 hours and 15 minutes idle as shipped; tighten the
concurrent cap for a fleet used only by people).

## Verify

All three of these are public, so they work before any admin exists. They
reach the Control Plane on `localhost`, as the jar, Docker and systemd installs
run it; on Kubernetes, first run
`kubectl -n sessionlayer port-forward svc/controlplane 8080 9443` in another
terminal:

```bash
curl -s http://localhost:8080/v1/healthz
curl -s http://localhost:8080/v1/version
curl -s http://localhost:8080/actuator/health/readiness
```

`/v1/healthz` is liveness only: it answers `{"status":"pass"}` whenever the
process serves requests, and checks neither the database nor the gRPC
listener. Readiness, the one to gate traffic on, is
`/actuator/health/readiness`.

```text
{"status":"pass"}
{"component":"SessionLayer Control Plane","version":"1.0.0","protocols":{"controlPlaneGatewayGrpc":{"min":"1.1","max":"1.1"},"agentGatewayWire":{"min":"1.0","max":"1.0"}}}
{"status":"UP"}
```

`readiness` reporting `UP` is the load-bearing one: it does not report ready
until Flyway and both startup runners (CA provisioning, first-admin bootstrap)
have finished, so a `DOWN` here during a first boot usually means migrations
are still running rather than that something failed. Give it the full startup
budget before investigating.

Readiness is the group `readinessState,r2dbc,grpcMtls`: the startup state, a
live database connection, and the gRPC listener, which is out of service before
it binds and from the moment shutdown starts draining it. Liveness is
`livenessState` only, so a database outage takes every replica out of rotation
without restarting any of them. The WORM store's `worm` indicator counts toward
`/actuator/health`, for alerting, but not toward readiness: the store is shared,
so an outage would take every replica out at once. If your object store is local
to each replica, add `worm` to `management.endpoint.health.group.readiness.include`.

Confirm the gRPC plane is listening too:

```bash
nc -zv localhost 9443
```

```text
Connection to localhost (127.0.0.1) 9443 port [tcp/*] succeeded!
```

A refused connection here with a healthy REST surface means the gRPC listener
is not on `9443`: check `sessionlayer.mtls.server.port` and
`sessionlayer.mtls.server.enabled`.

## Next

- [Install the Gateway](gateway.md)
- [Enroll nodes](../admin-guides/nodes.md)
- [Production hardening](../security/hardening.md)
- [Control Plane configuration reference](../reference/config-control-plane.md)
