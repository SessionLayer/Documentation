# Quickstart

In about 20 minutes of hands-on time you will stand up a complete SessionLayer
deployment on your machine, make your first SSH connection through it from a
stock OpenSSH client, watch the session get recorded and audited, and decrypt
the recording locally with a key the platform itself does not hold.

Everything runs in Docker containers, including the SSH client, so nothing
here touches your own SSH configuration. The stack is a real one: the actual
Control Plane and Gateway installed from their signed release artifacts,
Postgres, a write-once (WORM) object store (SeaweedFS), one node running plain
OpenSSH, and the platform's real REST API for every step.

## Prerequisites

- [ ] Docker Engine and the `docker compose` plugin. Check with
      `docker compose version`. Tested on Docker 29 with Compose v5.3 and
      v5.4; the stack uses `--wait` and `service_completed_successfully`,
      so a v2 plugin older than 2.17 will not run it. On x86_64 or aarch64
      Linux; macOS with Docker Desktop is expected to work but is untested.
- [ ] `curl` and `jq`.
- [ ] About 10 GB of free disk during the first build and 4 GB of free RAM;
      internet access (the build pulls from GitHub and public registries).
- [ ] One shell session for all steps. Later commands reuse variables set by
      earlier ones.

> **Note:** the first `docker compose up` installs the Control Plane and the
> Gateway from their real, signed GitHub Releases (the release `compose.yaml`
> names), the same install path a production node uses. Each image's build
> downloads the release artifact plus its keyless cosign Sigstore bundle and
> verifies the signature against the exact release-workflow identity before
> the artifact ever runs;
> a verification failure fails the build (see [Supply
> chain](../security/supply-chain.md), and `cp.Dockerfile`/
> `gateway.Dockerfile` in this directory for the verify step itself). The
> first run takes a few minutes of unattended time to pull and verify the
> images, far faster than a from-source build, and the 20 minutes of your
> attention starts after it. Subsequent starts reuse the images and take
> seconds. To track a newer release, pass `--build-arg CP_TAG=`/`GW_TAG=`
> (see `compose.yaml`).

## 1. Start the stack

```bash
git clone https://github.com/SessionLayer/Documentation.git
cd Documentation/examples/quickstart
docker compose up -d --wait
```

> **Tip:** if the first `up -d --wait` fails with a transient Docker error,
> run it again. Every service, including the seed, is safe to re-run.

Compose builds and starts seven containers: `postgres`, `seaweedfs`,
`controlplane`, `gateway`, one node (`web-01`), a `client` (your stand-in
workstation), and a one-shot `seed`. The seed writes five things straight to
the database so this walkthrough can start at the interesting part: the CA
trust anchors (the Gateway's mTLS anchor, the session CA line the node
trusts, the host CA public key), a single-use Gateway enrollment token, the
`quickstart-admin` service account and its credential, and a demo
[customer recording key](concepts.md). The Control Plane gets only that key's
public half; the private half stays on a dedicated local volume that only the
decrypt tool mounts.

> **Note:** a real install does all of that over the API, and needs no
> database credential for any of it: the trust anchors and CA keys come from
> `/v1/cas`, the enrollment token from `/v1/gateway-enrollment-tokens`, and
> the recording key from `/v1/operator-settings/recording-customer-key`. The
> shortcut here is that the seed skips the one genuinely first step, which is
> claiming the bootstrap credential and minting a machine credential from it.
> [Install the Control Plane](../installation/control-plane.md) walks that
> path in order.

Everything else you are about to do uses the product's REST API.

> **Warning:** this stack deliberately relaxes three things for a throwaway
> evaluation: the Control Plane's local CA runs with a dev-only KEK
> (`SESSIONLAYER_CA_LOCAL_ALLOW_DEV_KEK=true` in `compose.yaml`), the
> credentials are fixed dev placeholders, and the Gateway's recorder uploads
> to the in-network plain-HTTP SeaweedFS with `require_https: false` in its
> rendered config. Everything binds to `127.0.0.1`. All three are wrong for
> production: CA keys live in the database under a real key-encryption key, or
> in Azure Key Vault or AWS KMS for the three SSH CAs (see
> [Certificate authorities](../admin-guides/certificate-authorities.md)),
> credentials are real, and the recorder keeps its HTTPS default. See
> [Production hardening](../security/hardening.md).

Wait for the Gateway to finish enrolling with the Control Plane and open its
SSH front door:

```bash
until docker compose logs gateway | grep -q "outer SSH leg listening"; do sleep 2; done
docker compose logs gateway | grep "outer SSH leg listening"
```

## 2. Claim the first admin

A fresh Control Plane has no users and default-deny everything, so who
creates the first admin? On first boot it prints a one-time bootstrap
credential to its log. Whoever surrenders it becomes the first platform
admin, and the bootstrap self-disables. Fish it out and claim it:

```bash
until docker compose logs controlplane | grep -q "FIRST-ADMIN BOOTSTRAP CREDENTIAL"; do sleep 2; done
BOOT_CRED=$(docker compose logs controlplane | sed -n 's/.*FIRST-ADMIN BOOTSTRAP CREDENTIAL (shown once): \([A-Za-z0-9_-]*\).*/\1/p' | head -1)
curl -s http://127.0.0.1:8080/v1/bootstrap/claim -H 'Content-Type: application/json' \
  -d "{\"credential\":\"$BOOT_CRED\",\"subject\":\"sa:quickstart-admin\"}"
```

You should see `{"status":"provisioned"}`. The subject is the identity you
will call the API as: the seeded `quickstart-admin` service account, whose
principal is `sa:quickstart-admin` (see
[How identities are named](../admin-guides/authentication.md#how-identities-are-named)).
It is now platform admin, the claim is audited, and this endpoint is dead from
here on.

> **Warning:** the credential is printed once and only its hash is stored. In
> a real install, claim it immediately and treat the log line as a secret.

Mint an API token for the admin (the platform's OAuth client-credentials flow;
tokens live five minutes, so re-run this line whenever a later call answers
401; the longer steps below re-mint it for you). The request is a form post,
and the service account authenticates with HTTP Basic, as OAuth 2.0 specifies:

```bash
TOKEN=$(curl -s -u quickstart-admin:quickstart-admin-dev-secret \
  --data-urlencode grant_type=client_credentials \
  http://127.0.0.1:8080/v1/oauth2/token | jq -r .access_token)
```

## 3. Enroll the node

`web-01` is a plain Debian container running stock `sshd`. SessionLayer
installs nothing on it. Enrolling an agentless node means telling the Control
Plane its dial address and its host identity. The platform's own connections
never trust a host on first use: the Gateway accepts only the host identity
you enroll, so you fetch the node's host key from the node yourself and pin
it here:

```bash
HOSTKEY=$(docker compose exec -T web-01 cat /etc/ssh/ssh_host_ed25519_key.pub | awk '{print $1" "$2}')
NODE_ID=$(curl -s -X POST http://127.0.0.1:8080/v1/nodes \
  -H "Authorization: Bearer $TOKEN" -H 'Content-Type: application/json' \
  -d "{\"name\":\"web-01\",\"address\":\"web-01:22\",\"labels\":{\"env\":\"quickstart\"},\"pinnedHostKey\":\"$HOSTKEY\"}" | jq -r .id)
echo "node registered: $NODE_ID"
```

If the key you pin here ever differs from what the node presents, the Gateway
aborts the session. That is the no-TOFU guarantee doing its job.

## 4. Grant access

Access is default-deny: right now, nobody can reach `web-01`. Write the first
data-plane rule: `alice@example.com` may be `deploy` on quickstart-labeled
nodes, including file transfer:

```bash
curl -s -X POST http://127.0.0.1:8080/v1/rules \
  -H "Authorization: Bearer $TOKEN" -H 'Content-Type: application/json' \
  -d '{"name":"quickstart-allow","identitySelector":{"identities":["alice@example.com"]},
       "nodeLabelSelector":{"env":{"op":"eq","value":"quickstart"}},
       "principals":["deploy"],"ttlSeconds":3600,
       "capabilities":["shell","exec","sftp","scp"],"effect":"allow"}' | jq '{name, effect, principals}'
```

Capabilities are opt-in per rule (the default is shell and exec only) and
deny-overrides: no combination of rules can widen what another rule denied.

## 5. Give Alice a key

Generate an SSH key in the client container and pin it to Alice's identity.
A pin is an authentication shortcut with a TTL, the same thing the platform
creates automatically after an OTP or device-flow login:

```bash
docker compose exec -T client sh -c 'ssh-keygen -t ed25519 -N "" -f /root/.ssh/id_ed25519 -q'
FP=$(docker compose exec -T client ssh-keygen -lf /root/.ssh/id_ed25519.pub | awk '{print $2}')
curl -s -X POST http://127.0.0.1:8080/v1/pins \
  -H "Authorization: Bearer $TOKEN" -H 'Content-Type: application/json' \
  -d "{\"fingerprint\":\"$FP\",\"identity\":\"alice@example.com\",\"principals\":[\"deploy\",\"dba\"],\"ttlSeconds\":3600}" | jq '{identity, expiresAt}'
```

The pin's `principals` are the Linux logins this credential may ask for;
being able to ask is not being allowed. Note also what you did not do: put a
key on the node. The node trusts only the platform's session CA; Alice's key
authenticates her to the Gateway, and a fresh five-minute certificate is
minted per connection, only after the rule above says yes.

## 6. Your first session

```bash
docker compose exec -T client ssh -p 2222 -o StrictHostKeyChecking=accept-new \
  deploy%web-01@gateway 'echo hello from $(hostname); id -un'
```

```text
Warning: Permanently added '[gateway]:2222' (ED25519) to the list of known hosts.
hello from web-01
deploy
```

The warning is `accept-new` recording the front door's key on first contact,
and appears once. `deploy` is the Linux login the rule resolved to, printed by
the node itself.

That's a stock `ssh` client addressing node `web-01` as login `deploy` through
the Gateway (the `login%node` username encoding; the
[SSH access guide](../user-guide/ssh-access.md) shows the other supported
addressing mode, wildcard DNS). Behind the one command:
a source-IP gate, pin authentication, a signed authorization decision, a
fresh [inner certificate](concepts.md) (the Gateway's own short-lived
certificate toward the node), host-key verification against your pin, and a
recorder on the bridged session. Run the same command without the trailing
`'echo …'` for an interactive shell: everything you type is part of the
recorded session.

> **Note:** `accept-new` here trusts the Gateway's host key on first contact,
> fine for this throwaway loopback stack. Production clients pre-provision
> the Gateway's host key and connect strictly; the
> [SSH access guide](../user-guide/ssh-access.md) shows exactly that against
> this stack.

Deny is equally real. `dba` is a valid login on the node, but no rule grants
it, so:

```bash
docker compose exec -T client ssh -p 2222 -o StrictHostKeyChecking=accept-new \
  dba%web-01@gateway 'true' || echo "denied, as it should be"
```

The client sees only a generic denial. Whether the cause is a missing rule, a
lock, or a nonexistent node is deliberately not disclosed at the SSH surface.

## 7. See the audit trail

Every step you took (the bootstrap claim, the node enrollment, the rule, the
pin, both connection attempts) is already in one correlated audit stream.
Pull the session's own trail:

```bash
TOKEN=$(curl -s -u quickstart-admin:quickstart-admin-dev-secret \
  --data-urlencode grant_type=client_credentials \
  http://127.0.0.1:8080/v1/oauth2/token | jq -r .access_token)
SESSION=$(curl -s "http://127.0.0.1:8080/v1/sessions" -H "Authorization: Bearer $TOKEN" \
  | jq -r '.items | sort_by(.startedAt) | last | .id')
curl -s "http://127.0.0.1:8080/v1/audit-events?correlationId=$SESSION" \
  -H "Authorization: Bearer $TOKEN" | jq '.items[] | {action, actor, outcome}'
```

You get the authorization decision plus the recording lifecycle, correlated by
session id. Entries acted by the platform itself carry its component identity
as the actor: the bare UUID on `authz.decision` and `session.end` is the
Gateway's own enrolled identity. The same API searches by identity, node
label, source IP, capability, and
[access model](concepts.md). See [Audit](../admin-guides/audit.md).

## 8. Fetch and decrypt the recording

The session was recorded as it flowed through the Gateway, sealed, and written
to the WORM store. Wait for it to finalize, then ask the API for a replay URL:

```bash
TOKEN=$(curl -s -u quickstart-admin:quickstart-admin-dev-secret \
  --data-urlencode grant_type=client_credentials \
  http://127.0.0.1:8080/v1/oauth2/token | jq -r .access_token)
until curl -s "http://127.0.0.1:8080/v1/recordings?sessionId=$SESSION" \
  -H "Authorization: Bearer $TOKEN" \
  | jq -e '.items[0].status == "finalized"' >/dev/null; do sleep 2; done
REC=$(curl -s "http://127.0.0.1:8080/v1/recordings?sessionId=$SESSION" \
  -H "Authorization: Bearer $TOKEN" | jq -r '.items[0].id')
URL=$(curl -s -X POST "http://127.0.0.1:8080/v1/recordings/$REC/replay" \
  -H "Authorization: Bearer $TOKEN" | jq -r .url)
```

The URL is short-lived, signed for exactly one object, and points straight at
the object store: recording bytes never pass through the Control Plane. It
names the store's in-network address (`seaweedfs:8333`), so route that name to the
published local port while keeping the URL intact (the signature covers it):

```bash
curl -sf --connect-to seaweedfs:8333:127.0.0.1:8333 "$URL" -o recording.slrec
head -c 6 recording.slrec; echo
```

`SLREC2` is a sealed object, not a terminal transcript. This is the
crown-jewel property: the recording is encrypted to the customer recording
key, and the platform stores only the public half. Nobody with Control Plane
access, object-store access, or a platform admin role can read it.

Decrypting proves that an object is well formed, not that your Gateway wrote
it: anyone holding the public half can seal an object that decrypts cleanly.
What authenticates the recording is the Control Plane's record of it, which
holds the object's size and SHA-256 digest, written once when the Gateway
finalized it. Save the record next to the object:

```bash
curl -s "http://127.0.0.1:8080/v1/recordings/$REC" \
  -H "Authorization: Bearer $TOKEN" -o recording.record.json
```

Decrypt the object yourself with the private half. The seed left the demo key
on a dedicated volume that only the decrypt tool mounts; the decryptor is a
small offline tool shipped with this example. Build it first:
`docker compose run` prints build progress on stdout, which would land in
`session.cast` and corrupt it.

```bash
docker compose build decrypt
docker compose run --rm -T decrypt --record recording.record.json recording.slrec > session.cast
head -2 session.cast
```

The tool checks the object's size and digest against the record before it
decrypts anything, then checks every frame, and prints its verdicts on
standard error:

```text
object:       recording.slrec, 560 bytes, kid e8d2…, frame_pt_max 16384
record:       recording.record.json, operator-supplied, checked under slrec2-anchor/1
structure:    COMPLETE: 1 data frame, 308 payload bytes, 4 records, chain head sha256:…
authenticity: ANCHORED: the object matches the record's sizeBytes and contentDigest
result:       COMPLETE and AUTHENTICATED against the operator-supplied Control Plane record
{"height":24,"sessionlayer":{"recording_id":"…","session_id":"…"},"timestamp":1796600105,"version":2,"width":80}
[0.074405772,"i","echo hello from $(hostname); id -un"]
```

Exit status `0` means exactly that result: a complete recording, authenticated
against the record. Every other outcome exits non-zero, and the tool writes
the recording only when it is complete or truncated and agrees with the
record. [Session recording](../admin-guides/session-recording.md) lists the
exit statuses.

`session.cast` is a standard
[asciicast v2](https://docs.asciinema.org/manual/asciicast/v2/) file: a
header line, then timestamped output and keystroke events. Play it with any
asciinema-compatible player. For a quick look, render only the terminal
output, with its control sequences removed:

```bash
docker compose run --rm -T decrypt --record recording.record.json --text recording.slrec
```

There is your session, `hello from web-01`, recovered from a
platform-unreadable object with a key only you hold. In production you
generate this key pair yourself, give the platform the public half, and guard
the private half; the Dashboard's player does the same decryption in your
browser, and the key never leaves it.

## 9. Tear down

```bash
docker compose down -v
rm -f recording.slrec recording.record.json session.cast
```

`down -v` removes the database, the recordings, and the demo keys; the built
images stay for a fast next start.

## Next

- [Core concepts](concepts.md): the architecture you exercised, in ten
  minutes.
- [SSH access](../user-guide/ssh-access.md): addressing modes,
  `~/.ssh/config` and multiplexing, all against this stack.
- [Requesting access](../user-guide/requesting-access.md): walk a JIT
  request from denied to approved on this stack.
- [Production hardening](../security/hardening.md): everything this
  evaluation deliberately relaxed.
