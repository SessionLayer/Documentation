# Certificate authorities

SessionLayer runs on short-lived certificates instead of long-lived keys, and
this guide explains the authorities that make that work: the three SSH CAs
(user, session, host), the internal X.509 CA behind the component mesh, the
supported key backends, and how to rotate a CA without fleet downtime.

## Prerequisites

- [ ] the `ca:manage` platform permission, plus `ca:rotate` to rotate and
      `node:enroll` to export a public key
- [ ] an admin bearer token in `$TOKEN`; see [Authentication](authentication.md)

## The three SSH CAs, and why there are three

| CA | Signs | Who trusts it |
|---|---|---|
| User CA | optional short-lived certificates users present to the Gateway (for example, Vault-issued, or from an external CA such as step-ca) | the Gateway's outer-leg verifier only |
| Session CA | the ephemeral per-session certificate the Gateway presents to the node | node `sshd`, via one `TrustedUserCAKeys` line (the only thing nodes trust) |
| Host CA | node host certificates, and the host certificate the Gateway presents on the ProxyJump path | the Gateway's node verifier; users' `known_hosts` (`@cert-authority`) |

The separation between the user CA and the session CA is the security crux
of the platform. Node `sshd` trusts only the session CA, so a stolen user
credential, a leaked pinned key, or a compromised user CA is useless
directly against any node. Only the Gateway can mint a certificate a node
accepts, and it does so per connection, only after authorization passes,
with a key it generated locally moments earlier. Three invariants keep this
true end to end:

1. The Gateway is the only minter of session-CA certificates, per
   connection, post-authorization. No credential a user or Agent holds is
   ever a session-CA certificate.
2. Pinned keys are an authentication shortcut only: they live in the
   Gateway's outer-leg verifier, never in any node's trust, and every
   reconnect re-runs authorization.
3. Break-glass is an authorization override consumed at the Gateway: still a
   per-connection session certificate, still recorded, never a standing
   trust entry on any node. The trust set handed to nodes contains
   session-kind keys only.

A fourth authority, the internal X.509 CA, anchors the mTLS mesh between
components (Control Plane ↔ Gateway ↔ Agent identities, the signed decision
contexts). It is internal machinery, not part of the SSH trust model above.

## The ephemeral session certificate

What the node actually sees, per connection:

| Field | What it carries |
|---|---|
| Principal | The RBAC-resolved Linux login (`deploy`), never the human identity. `sshd` re-enforces it natively. |
| Key ID | `session_id + identity`, so the node's own `sshd` log records *which human* logged in even to a shared account: the node-local second audit trail. |
| Lifetime | About 5 minutes, backdated a couple of minutes for clock skew, scoped to the handshake. Expiry never affects a live session: session lifetime is governed by the authorization's grant expiry and [locks](locks.md), not the certificate clock. |
| Extensions | Only what the matched rule granted; default-deny otherwise. The certificate deliberately omits a `source-address` pin: the node would validate it against the *Gateway's* egress IP, not the user's, so source-IP enforcement lives on the user-facing leg and in the authorization decision instead. |
| Key custody | The Gateway generates the keypair and sends only the public key; the Control Plane returns a certificate only. The inner private key never leaves the Gateway. The same rule shapes the CA backends: the Vault seam exposes only a sign operation, never Vault's `/ssh/issue`, which would have Vault mint (and know) a private key. |

This is why "no long-lived keys" holds everywhere: certificate expiry is the
revocation baseline, a lock is the immediate override, and rotating a CA is
reserved for actual CA-key compromise, never a routine access-removal tool.

## Backends

Four backends sign: `local`, and three key services, `aws_kms`,
`azure_keyvault` and `vault` (a HashiCorp Vault or OpenBao SSH secrets engine).
A key service signs only on a Control Plane configured for it: naming one that
is not configured is refused at the write with a `422`. A fifth, `external`,
never signs: it is the user CA's public key when that CA runs elsewhere (see
[Trust an external user CA](#trust-an-external-user-ca)).

| Backend | Key lives in | Signer in a shipped build |
|---|---|---|
| `local` | the Control Plane's database, envelope-encrypted under a KEK | yes |
| `aws_kms` | AWS KMS | yes, once `sessionlayer.ca.aws.*` names the account and region |
| `azure_keyvault` | Azure Key Vault | yes, once `sessionlayer.ca.azure.vault-uri` names the vault |
| `vault` | a HashiCorp Vault or OpenBao SSH secrets engine | yes, once `sessionlayer.ca.vault.*` names the server and how to authenticate |
| `external` | an outside CA, such as step-ca; the Control Plane holds only its public key | never: user CA only, trusted for user-certificate login |

The refusal is deliberate. A CA on an unconfigured key service would take the
write and then fail every signature, and for the session CA that means no new
session anywhere. The same predicate answers both the write path and the signer
lookup, so the set the API accepts and the set that can sign cannot drift
apart. A stored row naming a key service that is no longer configured stays
readable, so the Control Plane still starts, but that CA cannot sign until the
service is configured again.

Neither key service ever falls back to `local`. An unreachable vault or KMS
endpoint, a `keyReference` that is malformed for its backend, or missing pinned
public-key material each fail the signer lookup closed instead of quietly
signing from the database; only a CA row actually naming `local` ever reaches
the local key material.

Three algorithms are supported, all ECDSA: `ecdsa-p256` (the default and the
portable choice every backend can produce), `ecdsa-p384`, and `ecdsa-p521`. The
three key services produce `ecdsa-p256` only.
Anything else is rejected at validation with a `422`, before anything is
stored, as is an algorithm the chosen backend cannot produce.

> **Warning:** this makes the KEK load-bearing rather than optional for
> whichever CAs remain on `local` - which is at minimum the internal mTLS CA,
> since it cannot move (see below), and by default all three SSH CAs too. Each
> such private key is in the Control Plane's database, envelope-encrypted
> under the key-encryption key you supply in `sessionlayer.ca.local.kek-base64`.
> Whoever holds the database and that key holds every CA you have not adopted
> onto a key service. Supply a real KEK from your secrets manager, keep it out of
> the database's backup path, and treat it as the platform's most sensitive
> secret. The Control Plane fails closed at startup on the well-known dev KEK
> without an explicit override. See [Production hardening](../security/hardening.md).

Moving a SSH CA onto a key service is a configuration change plus a rotation:
see [Adopt Key Vault for a CA](#adopt-key-vault-for-a-ca) and
[Adopt AWS KMS for a CA](#adopt-aws-kms-for-a-ca) below. For `vault`, configure
`sessionlayer.ca.vault.*` ([Control Plane configuration](../reference/config-control-plane.md)),
create a CA role (`key_type=ca`) on an SSH secrets engine mount, and rotate onto
it with `{"backend": "vault", "keyReference": "<mount>/roles/<role>"}`, then
distribute, promote and drain as for any rotation. The Control Plane never
creates or changes anything in Vault. It reads the role and refuses one whose
certificates would fall outside this kind's profile, or whose CA key is not
ECDSA P-256, then pins that CA key. From then on it sends only the subject's
public key to `<mount>/sign/<role>`, never `/issue`, and checks every field and
the signature of each certificate it gets back against the pinned key. Its
Vault policy needs `read` on `<mount>/config/ca` and `<mount>/roles/<role>`
(and `<mount>/issuer/*` on OpenBao when the role pins an issuer), and `update`
on `<mount>/sign/<role>`. A user-facing CA on Vault also needs
`sessionlayer.ca.vault.user-cert.key-id-pattern`.

Read the CA configurations over the API (`ca:manage`):

```bash
curl -s https://cp.example.com/v1/cas \
  -H "Authorization: Bearer $TOKEN" | jq '.items[] | {id, name, caKind, backend, rotationState}'
```

`POST /v1/cas` exists but cannot give you a working CA. A booted Control Plane
already holds an `active` CA of each of the three kinds from cold start, and
only one may be `active` per kind, so the create is a `409`. Even without that
collision it would not help: creating a configuration writes no key material,
so the CA it describes has nothing to sign with. Certificate authorities come
from cold start, and their keys are replaced by rotation.

`keyReference` is always a backend handle. The API rejects anything that looks
like private key material, and no read ever returns private material.

## Cold start

A fresh Control Plane with an empty database provisions all three CAs
itself: idempotently, restart-safely, and race-safely across replicas.
There is no manual key ceremony for a first install; pointing the CA
configs at production backends is the ceremony.

## Export a CA public key

Nodes and clients have to be told what to trust, which means getting a CA's
public key out of the platform. One call per kind (`session`, `host`, `user`),
gated `node:enroll`:

```bash
curl -s https://cp.example.com/v1/cas/session/public-key \
  -H "Authorization: Bearer $TOKEN"
```

The top-level fields describe the active key: `opensshPublicKey`, ready to
paste into a node's `TrustedUserCAKeys` file or a client's `@cert-authority`
line, alongside `publicKeySpkiDer`, `algorithm`, `rotationState` and
`fingerprint` (`SHA256:...`, as `ssh-keygen -l` prints it). `trusted` lists
every key the kind trusts, `incoming`, `active` and `outgoing`, active first.
Outside a rotation that is the active key alone; during one, the trust file
needs every line:

```bash
curl -s https://cp.example.com/v1/cas/session/public-key \
  -H "Authorization: Bearer $TOKEN" | jq -r '.trusted[].opensshPublicKey'
```

This is public verification material: nothing that signs is exposed, and no
read of any CA ever returns private material.

> **Note:** the export projects the CA's stored public key, present for every
> backend that signs. Adopting a key service persists the public half it fetched
> at rotation time, the same column a `local` CA's key populates.

The internal mTLS CA is not served here. It is an X.509 trust anchor rather
than an SSH CA, and it has its own export at `/v1/cas/mtls/trust-anchor` (see
[Install the Gateway](../installation/gateway.md)).

Where each key goes: the session CA into every node's `TrustedUserCAKeys`
([Nodes](nodes.md)), the host CA into users' `known_hosts` as an
`@cert-authority` line ([SSH access](../user-guide/ssh-access.md)).

## Adopt Key Vault for a CA

Moving a `user`, `session`, or `host` CA onto Azure Key Vault is a configuration
change on the Control Plane plus a rotation onto a key that already exists in
the vault: rotate, distribute, promote, then drain the old CA. The internal mTLS CA cannot be adopted this way: it is absent from
`/v1/cas`, and its key stays on `local` for the deployment's lifetime.

Configure the vault this Control Plane signs in:

```properties
sessionlayer.ca.azure.enabled=true
sessionlayer.ca.azure.vault-uri=https://sessionlayer-cp.vault.azure.net
```

`vault-uri` is an allow-list anchor, not just a connection string: a
`keyReference` naming any other vault is refused, so a compromised
`config.ca_config` row cannot redirect signing to a vault an attacker
controls. See
[Control Plane configuration](../reference/config-control-plane.md#azure-key-vault-ca-backend-sessionlayercaazure)
for the credential options.

> **Note:** grant the Control Plane's identity the minimum role over the one
> key it signs with: the built-in **Key Vault Crypto User** role, or a custom
> role scoped to that key granting only `Microsoft.KeyVault/vaults/keys/read`
> and `Microsoft.KeyVault/vaults/keys/sign/action`. For a production Control
> Plane, use a **user-assigned managed identity via Workload Identity
> Federation**: no secret exists to leak or to rotate.

Create (or choose) an EC P-256 key in the vault - `azure_keyvault` only ever
signs P-256, whatever the CA's current algorithm is - and begin a rotation onto
its fully versioned identifier (`ca:rotate`). The rotate stores the key as the
kind's incoming CA, which signs only once you promote it
([Rotation](#rotation-rotate-distribute-promote-drain)):

```bash
# CA_ID from GET /v1/cas.
curl -s -X POST https://cp.example.com/v1/cas/$CA_ID/rotate \
  -H "Authorization: Bearer $TOKEN" \
  -H "Content-Type: application/json" \
  -H "Idempotency-Key: adopt-session-ca-keyvault-2026q3" \
  -d '{
        "backend": "azure_keyvault",
        "keyReference": "https://sessionlayer-cp.vault.azure.net/keys/session-ca/0123456789abcdef0123456789abcdef",
        "algorithm": "ecdsa-p256"
      }'
```

Send `algorithm` explicitly whenever the CA you are adopting is not already
`ecdsa-p256` - an omitted `algorithm` inherits the active CA's current one,
and `ecdsa-p384`/`ecdsa-p521` are refused for this backend before anything is
written.

A CA's private key cannot be migrated: a key in Key Vault is *in* Key Vault, so
adoption is necessarily a rotation onto a new key, with the same distribute,
promote and drain steps any rotation needs (below). The Control
Plane fetches the key's public half from the vault once, at this call,
confirms it is an EC P-256 key with the `sign` operation permitted, and
persists it. That read is bounded twice: `sessionlayer.ca.azure.timeout`
(default `PT10S`) is the HTTP client's own connect and response timeout, and
`sessionlayer.ca.provision-timeout` (default `PT10S`) is an independent
wall-clock bound on the whole provisioning step. A vault that is merely slow
rather than unreachable makes the rotate call fail with a named refusal once
the bound elapses, instead of hanging. Once the incoming CA is promoted, every
certificate is signed by calling the vault and verified against that pinned
public key before it is returned; a signature that does not verify, or that the vault returns in the
wrong shape, fails closed rather than reaching a node.

What this path has been exercised against, so you can size the risk of being
first: a session CA rotated onto Key Vault over the REST API with no database
credential, then brokered a real SSH session through the Gateway to a node
with the certificate signed inside the vault; and, at that same boundary, a
vault signing under a key other than the one pinned at adoption, which is
refused with the session failing closed rather than proceeding on an
unverified certificate. Both ran against a Key Vault-compatible REST double
driven by the genuine Azure SDK, not against Azure itself. An opt-in test
against a real vault exists and is skipped without credentials, so validate
this against your own vault before you depend on it.

> **Warning:** the key version is mandatory and must be a real Key Vault
> version - 32 lowercase hex characters - not merely present: a blank value
> and a merely-plausible one like `v1` are both refused (`422`) before
> anything is written. What makes the pin matter operationally: the signing
> client is built from the exact identifier you name here, so a signature can
> never silently float onto whatever the vault currently calls "latest". The
> CA's public key is already distributed to every node's
> trusted set at that same version; if the vault's own key rotation floated
> the signing key underneath a running CA, the Control Plane would start
> emitting certificates no node trusts, with no error visible on the Control
> Plane side. To move onto a genuinely new vault key later, rotate again
> naming the new version explicitly - an empty-bodied rotate against a Key
> Vault CA re-adopts the exact version it already points to, which changes
> nothing.

## Adopt AWS KMS for a CA

Moving a `user`, `session`, or `host` CA onto AWS KMS is a configuration change
on the Control Plane plus a rotation onto a key that already exists in KMS:
rotate, distribute, promote, then drain the old CA. The
internal mTLS CA cannot be adopted this way: it is absent from `/v1/cas`, and
its key stays on `local` for the deployment's lifetime.

Throughout this section, replace `eu-west-1` with your region, `111122223333`
with your AWS account id, and `cp.example.com` with your Control Plane. The
worked example adopts the `session` CA; substitute `user` or `host` to adopt a
different kind.

Create an asymmetric signing key on P-256. That is the only key spec this
backend accepts, whatever the CA's current algorithm:

```bash
aws kms create-key \
  --key-spec ECC_NIST_P256 \
  --key-usage SIGN_VERIFY \
  --description 'SessionLayer session CA' \
  --query KeyMetadata.Arn --output text
```

```text
arn:aws:kms:eu-west-1:111122223333:key/1a2b3c4d-5e6f-4a8b-9c0d-1e2f3a4b5c6d
```

That ARN is the `keyReference` you adopt. It has to be a key ARN, never an
alias ARN and never a bare key id:

- `kms:UpdateAlias` repoints an alias at a different key with nothing changing
  on the SessionLayer side, which would swap the CA's signing key while every
  node still trusts the old public half. A reference beginning `alias/`, or an
  ARN whose resource is `alias/...`, is refused with a `422`.
- A bare key id names no partition, region or account, so it cannot be checked
  against the ones this Control Plane is configured for, and it would resolve
  against whatever the process happens to be pointed at.

AWS KMS asymmetric keys never rotate their material: automatic and on-demand
key rotation are symmetric-only. The key ARN is therefore itself the pinned
version. There is nothing here corresponding to a Key Vault key version, and
nothing that can float the signing key underneath a running CA.

Grant the Control Plane's role exactly two actions on that one key:

```json
{
  "Version": "2012-10-17",
  "Statement": [
    {
      "Sid": "SessionLayerCaSigning",
      "Effect": "Allow",
      "Action": [
        "kms:Sign",
        "kms:GetPublicKey"
      ],
      "Resource": "arn:aws:kms:eu-west-1:111122223333:key/1a2b3c4d-5e6f-4a8b-9c0d-1e2f3a4b5c6d"
    }
  ]
}
```

`kms:GetPublicKey` is called once, at adoption; every later read of the CA's
public key comes from the persisted column. `kms:Sign` is one call per
certificate. Credentials come from the standard AWS provider chain (IRSA, an
instance profile, environment, a shared profile), so there is no credential
property in SessionLayer's configuration and no secret in it to leak.

`kms:DescribeKey` is deliberately not required. Everything it would report
about the key, its spec, its usage and the signing algorithms it permits, is
already in the `GetPublicKey` response and is checked there. A key that is
disabled, scheduled for deletion, or no longer covered by a `kms:Sign` grant
fails closed the moment it is used. Widening the required IAM surface to learn
earlier what already fails safe is the wrong trade.

Name the account and region this Control Plane signs in:

```properties
sessionlayer.ca.aws.enabled=true
sessionlayer.ca.aws.region=eu-west-1
sessionlayer.ca.aws.account-id=111122223333
```

`region` and `account-id`, with `partition` (default `aws`), are an allow-list
anchor rather than connection details: a `keyReference` naming any other
account, region or partition is refused, so a `config.ca_config` row written by
a compromised database cannot redirect signing to an account an attacker
controls. The Control Plane fails to start if any of the three is missing or
malformed while `enabled=true`. See
[Control Plane configuration](../reference/config-control-plane.md) for the
full property set.

Begin a rotation onto the key (`ca:rotate`). The rotate stores it as the kind's
incoming CA, which signs only after the promote below. This is a platform-RBAC
call like every other step here; no database credential is involved at any
point:

```bash
# CA_ID from GET /v1/cas.
curl -s -X POST https://cp.example.com/v1/cas/$CA_ID/rotate \
  -H "Authorization: Bearer $TOKEN" \
  -H "Content-Type: application/json" \
  -H "Idempotency-Key: adopt-session-ca-kms-2026q3" \
  -d '{
        "backend": "aws_kms",
        "keyReference": "arn:aws:kms:eu-west-1:111122223333:key/1a2b3c4d-5e6f-4a8b-9c0d-1e2f3a4b5c6d",
        "algorithm": "ecdsa-p256"
      }'
```

Send `algorithm` explicitly whenever the CA you are adopting is not already
`ecdsa-p256`. An omitted `algorithm` inherits the active CA's current one, and
`ecdsa-p384`/`ecdsa-p521` are refused for this backend before anything is
written.

Confirm the kind's incoming CA is on the key you named:

```bash
curl -s https://cp.example.com/v1/cas \
  -H "Authorization: Bearer $TOKEN" \
  | jq '.items[] | select(.caKind == "session" and .rotationState == "incoming")
        | {id, backend, keyReference}'
```

```json
{
  "id": "3f2c9d1e-7b4a-4c8e-9f10-2a3b4c5d6e7f",
  "backend": "aws_kms",
  "keyReference": "arn:aws:kms:eu-west-1:111122223333:key/1a2b3c4d-5e6f-4a8b-9c0d-1e2f3a4b5c6d"
}
```

The Control Plane fetched the key's public half from KMS once, at that call,
confirmed it is an `ECC_NIST_P256` `SIGN_VERIFY` key offering `ECDSA_SHA_256`,
and persisted it. That step is bounded by `sessionlayer.ca.aws.timeout`
(default `PT10S`) on the KMS client and by `sessionlayer.ca.provision-timeout`
(default `PT10S`) across the whole provisioning step, so KMS being slow rather
than unreachable still ends in a refusal rather than a hang. Once the incoming
CA is promoted, every certificate is signed by calling KMS and verified locally
against that pinned public key before it leaves the Control Plane: a signature KMS attributes to a
different key, returns under a different algorithm, or returns in the wrong
encoding fails closed at the point of signing, rather than becoming a
certificate no node accepts.

Now distribute trust, then promote. Adoption is a rotation onto a new key: the
rotate stored it as `incoming`, which nothing signs with yet, and added it to
the kind's trusted set. Export every trusted key:

```bash
curl -s https://cp.example.com/v1/cas/session/public-key \
  -H "Authorization: Bearer $TOKEN" | jq -r '.trusted[].opensshPublicKey'
```

```text
ecdsa-sha2-nistp256 AAAAE2VjZHNhLXNoYTItbmlzdHAyNTYAAAAIbmlzdHAyNTYAAABBBExampleOnlyActiveKey= session-ca
ecdsa-sha2-nistp256 AAAAE2VjZHNhLXNoYTItbmlzdHAyNTYAAAAIbmlzdHAyNTYAAABBBExampleOnlyIncomingKey= session-5c1f0e2a-9d47-4b83-a6e2-3f8d71c04b96
```

Each line ends in its CA's name: `session-ca` for the key the Control Plane
created at cold start, `session-` and a random UUID for one a rotation created.
Write both lines into every node's `TrustedUserCAKeys` file. Once every node
has the incoming key, promote the incoming CA: from then on the Control Plane
signs with the KMS key. Drain the old CA once its certificates have expired.
[Rotation](#rotation-rotate-distribute-promote-drain) below has the steps and
what the platform cannot check for you.

A failed adoption never touches the active CA. The incoming key is provisioned
in full before the transaction that stores it as incoming, so every case below leaves the
CA exactly as it was and can be retried once the cause is fixed:

| What is wrong | What you get back |
|---|---|
| `keyReference` is an alias, a bare key id, or names another account, region or partition | `422` naming the rule it broke |
| `sessionlayer.ca.aws.enabled` is not set on this Control Plane | `422` naming that property |
| `algorithm` is `ecdsa-p384` or `ecdsa-p521` | `422`: `aws_kms` produces `ecdsa-p256` only |
| The key is not `ECC_NIST_P256`/`SIGN_VERIFY`, or does not offer `ECDSA_SHA_256` | the rotation fails; the log names the key and what it actually is |
| The role lacks `kms:GetPublicKey`, or the key is disabled or pending deletion | the rotation fails on the KMS refusal |
| KMS does not answer within `sessionlayer.ca.provision-timeout` | the rotation is refused rather than left waiting on KMS |

The first three are validation, refused before a single KMS call, and the
reason comes back in the response body. The last three happen at the KMS call
itself; the response is a server error and the reason is in the Control Plane's
log, so read it there before retrying. Anywhere the Control Plane names the key
back to you, the account id is masked (`arn:aws:kms:eu-west-1:***:key/...`), so
match on the key id rather than the whole string.

## Trust an external user CA

When users already get SSH certificates from a CA you run elsewhere, make that CA
the user CA. Typical examples are step-ca, or a HashiCorp Vault or OpenBao SSH
engine this Control Plane holds no credentials for. The `external` backend holds
only the CA's public key. The Control Plane trusts certificates signed by it for
user-certificate login and never signs through it: nothing is read from the
external CA, and nothing is sent to it.

The rules:

- Only the user CA can be external. The session and host CAs sign, so `external` for either
  is a `422`, and it can never be the default backend.
- The key must be ECDSA: `ecdsa-sha2-nistp256`, `-nistp384` or
  `-nistp521`. An Ed25519 or RSA CA key is a `422` in 1.0 (see
  [Known limitations](../known-limitations.md)).
  step-ca's SSH CA keys are ECDSA P-256 by default. A Vault or OpenBao SSH
  engine defaults to RSA, so give it an EC key: `key_type=ec key_bits=256`.
- Key ids are mapped, never taken verbatim. Set
  `sessionlayer.ca.external.user-cert.key-id-pattern` (and optionally
  `identity-prefix`) before you rotate: until it is set, moving the user CA
  onto `external` is a `409`. The pattern works like the Vault one
  ([Control Plane configuration](../reference/config-control-plane.md)).
  A certificate naming a service account (`sa:`), or an address that could pass
  for another, resolves to no one.
- A key that is or was the session or host CA's key is
  refused with a `409`, and once adopted the key can never become another kind's.

> **Warning:** the Control Plane cannot see how the external CA chooses key ids,
> so the key-id pattern is the boundary that decides which certificate names
> whom. Every issuer on that CA key is trusted to name identities: a step-ca
> provisioner that lets the requester choose the key id (a JWK provisioner, for
> example) lets anyone who can use it log in as anyone the pattern admits. Issue
> SSH user certificates from that CA only through a provisioner or role that
> derives the key id from an authenticated identity, and anchor the pattern on
> that identity's shape.

### step-ca

step-ca's OIDC provisioner writes the user's email address as the certificate's
key id. Map it to the same identity a Control Plane OIDC sign-in gives (the
backslashes are doubled because this is a `.properties` file; write them once in
YAML or an environment variable):

```properties
sessionlayer.ca.external.user-cert.key-id-pattern=^([^@\\s]+@corp\\.example)$
```

Take the SSH user CA's public key from the step-ca host, and rotate the user CA
onto it. The comment at the end of the line is not kept.

```bash
KEY=$(cat "$(step path)/certs/ssh_user_ca_key.pub")
# USER_CA_ID: the active user CA, from GET /v1/cas.
curl -s -X POST "https://cp.example.com/v1/cas/$USER_CA_ID/rotate" \
  -H "Authorization: Bearer $TOKEN" \
  -H "Idempotency-Key: user-ca-step-ca-2026q4" \
  -H "Content-Type: application/json" \
  -d "$(jq -n --arg key "$KEY" '{backend: "external", keyReference: $key}')"
```

`algorithm` may be left out: it is the key's own curve. Then promote the incoming
CA, and drain the old one once nobody presents certificates it signed, as for
any [rotation](#rotation-rotate-distribute-promote-drain). Users log in to step-ca
as usual (`step ssh login alice@corp.example`) and connect through the Gateway
with the certificate their agent now holds.

### An external Vault or OpenBao SSH engine

Use `external` for a Vault the Control Plane does not sign through; when it can
reach Vault, prefer the `vault` backend, which also checks the role before it
trusts the key. With `external`, those checks are yours to keep: give the
engine an EC key, and configure the users' role the way a `vault` user CA
requires.

```bash
vault secrets enable -path=ssh-users ssh
vault write ssh-users/config/ca generate_signing_key=true key_type=ec key_bits=256
vault write ssh-users/roles/users key_type=ca allow_user_certificates=true \
  allow_user_key_ids=false key_id_format="{{token_display_name}}" \
  allowed_users="*" ttl=8h
# The CA's public key line (the endpoint needs no token):
KEY=$(curl -s "$VAULT_ADDR/v1/ssh-users/public_key")
```

`allow_user_key_ids=false` stops a requester from choosing its key id, and
`{{token_display_name}}` is the only per-person value Vault puts in one. On
OpenBao, pin the role's `issuer_ref` to the issuer's id. Vault writes the key id
as `<auth mount path>-<name>`, so anchor the identity's shape, not just the
mount:

```properties
sessionlayer.ca.external.user-cert.key-id-pattern=^oidc-([^@\\s]+@corp\\.example)$
```

Then rotate the user CA onto `{"backend": "external", "keyReference": "<the key line>"}`
as above, promote, and drain.

## Rotation: rotate, distribute, promote, drain

Trust is a *set*. A rotation adds the new key to it before anything signs with
that key, and takes the old key out only once every certificate the old key
signed has expired. A fleet that has the new key before the promote refuses no
session at any step. Each step is its own call, gated `ca:rotate` and audited
(`ca.rotate`, `ca.promote`, `ca.drain`).

**1. Rotate.** `POST /v1/cas/{caId}/rotate` provisions a new key, or adopts
one, and stores it as the kind's `incoming` CA. Nothing signs with an incoming
key, but it is already in the trusted set, and the public-key export lists it.
A kind has at most one incoming CA: a second rotate is a `409` until the first
is promoted or abandoned. The `caId` selects the *kind* to rotate, not a row to
replace.

```bash
# CA_ID from GET /v1/cas.
curl -s -X POST https://cp.example.com/v1/cas/$CA_ID/rotate \
  -H "Authorization: Bearer $TOKEN" \
  -H "Content-Type: application/json" \
  -H "Idempotency-Key: rotate-session-ca-2026q3" \
  -d '{}'
```

> **Warning:** an empty body (`{}`) regenerates the *same* backend, key
> reference, and algorithm the active CA already has. A `local` CA comes back a
> fresh `local` key at the same curve; an `azure_keyvault` CA re-adopts the
> exact key version it already points to, and an `aws_kms` CA the exact key ARN,
> both changing nothing operationally. `backend`, `keyReference`, and
> `algorithm` are real, validated overrides for the incoming key: naming a
> key service this Control Plane is not configured for, a Key Vault reference
> that is unversioned or names a different vault, a KMS reference that is an
> alias or names a different account, or a Vault reference that is not
> `<mount>/roles/<role>`, is a `422` before anything is written. An omitted
> `backend` inherits the active CA's, so a CA whose key service is no longer
> configured does not self-heal on an empty body: name the backend explicitly,
> `{"backend": "local"}` or one of the adoptions above, to bring the kind back
> onto a key that signs.

**2. Distribute.** Export every trusted key and write all of them into the
trust files: every node's `TrustedUserCAKeys` for the session CA, every
ProxyJump client's `@cert-authority` line for the host CA, and whatever
verifies certificates from the user CA. Keep the active key's line.

```bash
curl -s https://cp.example.com/v1/cas/session/public-key \
  -H "Authorization: Bearer $TOKEN" | jq -r '.trusted[].opensshPublicKey'
```

**3. Promote.** `POST /v1/cas/{caId}/promote` on the incoming CA makes it the
kind's `active` CA and moves the previous active CA to `outgoing`. From then on
every certificate of the kind is signed by the new key. The outgoing key stays
trusted, and listed by the export, until it is drained.

```bash
# INCOMING_CA_ID: the rotate's response, or GET /v1/cas.
curl -s -X POST https://cp.example.com/v1/cas/$INCOMING_CA_ID/promote \
  -H "Authorization: Bearer $TOKEN" \
  -H "Idempotency-Key: promote-session-ca-2026q3"
```

> **Warning:** the Control Plane cannot see your trust files. Promote only once
> every node's `TrustedUserCAKeys` holds the incoming session CA key, or every
> ProxyJump client's `@cert-authority` lines hold the incoming host CA key: a
> certificate signed by a key a node or client does not trust is refused there.
> Keep the old key's line until the drain, which for the host CA comes at least
> `sessionlayer.mtls.host-cert-ttl` after the promote. The Agent does not
> manage `TrustedUserCAKeys`, so how long to wait before promoting is your own
> distribution time. The incoming CA's `trustedSince` says when its key entered
> the trusted set, the Dashboard's trusted-set panel shows how long ago that
> was, and the promote's audit record states it as `incomingTrustedForSeconds`.
> This gap is a documented accepted risk: the platform trusts you to finish
> distribution.

A promote is a `409` when the incoming CA has no key material, which only a
delete run as the database owner can cause. The database refuses to promote a
CA without its key, so the kind's current CA keeps signing, and a retry is
refused the same way. The `detail` names the way out: abandon the incoming CA
(`DELETE /v1/cas/{caId}`) and rotate again.

**4. Drain.** `POST /v1/cas/{caId}/drain` on the outgoing CA moves it to
`expired`. Its key leaves the trusted set and the export, and certificates it
signed stop being accepted. Remove its line from your trust files afterwards.
A drain waits until every certificate the outgoing key signed has expired,
counted from the promote:

| Kind | A drain is allowed after the promote by |
|---|---|
| `session` | 5 minutes, the inner-leg certificate lifetime, plus `sessionlayer.ca.sign-timeout` (8 seconds by default) |
| `host` | `sessionlayer.mtls.host-cert-ttl` (1 hour by default), because Gateways present host certificates the old key signed until they expire, plus `sessionlayer.ca.sign-timeout` |
| `user` | no wait: its certificates are issued outside the Control Plane, which cannot know their lifetimes |

The sign-timeout is there because a signature already in flight at the promote
can finish that much later, under the old key. An earlier drain is a `409`
whose `drainableAt` member says when the drain becomes allowed (the same time
is in `detail`). `{"force": true}` drains at once: that is the path for a key
believed compromised, and sessions whose certificates the drained key signed
are refused from then on.

```bash
# OUTGOING_CA_ID from GET /v1/cas.
curl -s -X POST https://cp.example.com/v1/cas/$OUTGOING_CA_ID/drain \
  -H "Authorization: Bearer $TOKEN" \
  -H "Content-Type: application/json" \
  -H "Idempotency-Key: drain-session-ca-2026q3" \
  -d '{}'
```

To abandon a rotation before the promote, delete the incoming CA
(`DELETE /v1/cas/{caId}`). That delete needs `ca:rotate`, the permission that
began the rotation, rather than `ca:manage`. The key leaves the trusted set and
the export: remove its line from any trust file you already added it to.

While a CA is `incoming`, `active` or `outgoing`, its key is in the trusted
set, and the CA is fixed: an edit (`PUT /v1/cas/{caId}`) is a `409`, because
the key changes only by rotation. A delete is a `409` too, apart from the
abandon above: the active CA because a kind always keeps a signer, and the
outgoing CA because its key still verifies the certificates it signed, so it
leaves the trusted set only by a drain. Only an `expired` CA can be edited or
deleted.

For an emergency rotation after a suspected CA compromise, pair it with a
[lock](locks.md). Lock the affected identities first (immediate,
un-overridable), then rotate, distribute, promote, and drain with
`{"force": true}`, which takes the compromised key out of the trusted set at
once. The lock is what protects you while trust distribution catches up, which
is the slow part.

## Signing availability is an SLO

The session CA gates every *new* session. Existing sessions continue if a
signer goes down, but nothing new starts, fail-closed. With the `local`
backend the signer's availability is the database's availability, so treat
them as one thing: the Control Plane exposes a health indicator and meters for
signing, and the shipped alerts page on signer fail-closed spikes. See
[Monitoring](../operations/monitoring.md).

## Next

- [Production hardening](../security/hardening.md): the KEK that protects
  whatever stays on `local`, and adopting a key service for the rest.
- [Nodes](nodes.md): the `TrustedUserCAKeys` line and host anchors this
  page's trust model relies on.
- [Locks](locks.md): the immediate revocation tool, so rotation never has
  to be one.
- [Trust model](../security/trust-model.md): the two-CA separation in the
  wider threat model.
