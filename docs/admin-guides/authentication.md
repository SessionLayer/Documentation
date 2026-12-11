# Authentication

People and machines prove who they are two ways: to the Gateway when they
SSH, and to the Control Plane's REST API when they administer. This guide
covers the SSH method ladder, how pinning makes reconnects silent, how to
issue OTPs, and how to set up machine and first-admin access.

## Prerequisites

- [ ] A configured OIDC identity provider (see
      [Install the Control Plane](../installation/control-plane.md)).
- [ ] For the admin API calls: a bearer token in `$TOKEN`, from your own
      OIDC login or a service account (see
      [Machine identities](#machine-identities)).

## The SSH method ladder

The Gateway advertises standard `publickey` and `keyboard-interactive`
authentication, and evaluates what the client offers in a fixed order:

1. User certificate: a short-lived certificate from the
   [user CA](certificate-authorities.md) (for example, Vault-issued).
2. Pinned key: a public key pinned to your identity by a previous login.
3. Pre-issued OTP: a one-time passcode, entered over keyboard-interactive.
4. OIDC device flow: browser sign-in at your IdP, as the fallback.

An expired or invalid credential degrades gracefully to the next method. It
never hard-fails the connection. The order is deliberate: certificate and
key methods are phishing-resistant and non-interactive, so they are primary;
the interactive device flow exists for first logins and browserless
recovery, not for every day.

Whatever method authenticates you, authorization is always re-run. No
method is a shortcut past [RBAC](rbac.md), and a [lock](locks.md) denies
regardless of credential validity.

## First login: the OIDC device flow

A user with no credential runs `ssh`. The Gateway presents a
keyboard-interactive prompt carrying a verification URL and a short user
code; the user opens the URL in any browser (on any device, nothing calls
back to the SSH client's machine). The browser step has three parts, and
only the last one decides anything:

1. The page at `/v1/auth/verify` asks for the code. A link that carries it
   (`?user_code=`) only fills the form in: it starts no sign-in and approves
   nothing.
2. Submitting the code starts the sign-in at the IdP, bound to that browser
   by a cookie.
3. Back from the IdP, the page asks "Approve SSH login from {ip} with code
   {code}?". It shows the signed-in identity, the SSH client's address and
   the browser's address, and warns when the two are on different networks.
   The user chooses **Approve** or **Deny**. Deny refuses the SSH login.

While the browser step is in flight, the Gateway keeps the SSH connection
alive with heartbeat prompts so stock clients don't time out.

Three properties matter for your threat model:

- The verification page is served by the Control Plane as a full
  authorization-code + PKCE OIDC relying party, with `state`, `nonce`, and
  PKCE, restoring the replay protections a raw device grant lacks.
- The decision is a same-origin form post that needs a single-use token from
  the confirmation page and the binding cookie of the browser that signed
  in, within five minutes of the sign-in. A cross-site page, or a callback
  replayed in another browser, cannot approve.
- The approving browser's source context is recorded and correlated against
  the SSH source IP in the audit trail. The `device.approve` event records
  the decision, `approve` or `deny`.

The verification page must be opened at the origin of
`sessionlayer.oidc.redirect-uri`, which is the URL the Gateway prints; a code
submitted from another host name is refused with a message naming the right
URL.

> **Warning:** device-flow phishing (an attacker initiates a flow and lures a
> victim into approving it) is an inherent residual of the OAuth device grant.
> This is why device flow is fallback-only. The confirmation page narrows it
> but cannot close it: a victim who reads past the warning and chooses
> **Approve** on an attacker's code still approves it. Strict *enforcement* of
> the approver-IP ↔ SSH-IP match (`sessionlayer.oidc.device.enforce-source-match`)
> is available but off by default (an exact match over-denies NAT and mobile
> approvers); enable it where your population allows, train users to choose
> **Deny** for any code they did not start themselves, and prefer
> certificate/key methods as the daily path.

ID tokens are validated strictly (signature against the IdP's JWKS with an
algorithm allow-list, `iss`, `aud`, `nonce`, expiry), and group claims map to
logins *server-side*: a user never picks an arbitrary Linux principal. Each
sign-in also refreshes the CP's group snapshot for the identity, which every
later SSH connect is authorized against, whatever credential it uses. See
[RBAC](rbac.md#where-an-identitys-groups-come-from).

## How identities are named

With the default `sessionlayer.oidc.identity-claim=email`, a person's
principal is the email address the IdP marks verified, lower-cased and
Unicode-composed (NFC). `Alice@Corp.Example` and `alice@corp.example` are one
principal, so a role binding, rule, lock or pin written in either spelling
applies to both. Only case and composition are folded:

- `alice+ops@corp.example`, `a.lice@corp.example` and a Unicode domain's
  `xn--` form are different principals. If your IdP delivers one mailbox under
  several of these, key identities by an immutable claim instead
  (`identity-claim=sub`, or `oid` on Entra ID).
- An address with a character that could pass for a different one is refused
  at sign-in, never folded: U+212A KELVIN SIGN, which lower-cases to `k`,
  full-width letters, ligatures and other compatibility characters, spaces and
  invisible characters (the PRECIS IdentifierClass rules of RFC 8264). So is a
  domain ending in a dot.
- Any other identity claim (`sub`, `oid`, `preferred_username`) is compared
  exactly, case included.

A service account's principal is `sa:<name>` (see
[Machine identities](#machine-identities)), and no IdP claim may start with
`sa:`.

The same rules hold on every way into SSH. A user certificate's key id, or the
identity your Vault key-id pattern captures, a pin, an OTP and a break-glass
credential are all refused if they name an address that could pass for another.
A certificate a user signs for themselves through Vault names a person, never a
`sa:` principal; give a machine SSH access through a pin, or a certificate from
a CA you run, issued for `sa:<name>`.

## Pinning: why the second login is silent

After a successful device-flow or OTP login, the Control Plane pins the public
key the client proved it holds in that connection: `{fingerprint, identity,
source CIDR, allowed logins, expiry}`. Such a pin has `origin: auto`. Its source
is the login's address (a /32, or a /64 for IPv6), its allowed logins are those
the login's authorization allowed, and it expires at the earlier of that
authorization's grant expiry and `sessionlayer.pins.auto-pin-max-ttl` (1 hour by
default). Reconnecting within the TTL from a matching source
authenticates silently as method 2: no browser, no prompt. A later login with
the same key reissues the pin while it is unrevoked. A revoked pin is never
reinstated: a later login creates a new pin with a new `id`. This is what makes `ssh` feel
normal day-to-day, and it also works with hardware-backed keys: an
`sk-ecdsa` FIDO2 key can be the pinned key, so possession of the hardware
token is what reconnects.

Pins are an authentication shortcut only:

- TTL is capped at the authorization TTL: a pin can never outlive the access
  that justified it.
- The source-CIDR binding is a deny-only reducer. The same key used from
  another address is not silent: that connection falls back to the
  interactive ladder, OTP or device flow, rather than hard-failing.
- Every reconnect re-runs full authorization; pins live only in the Gateway's
  outer-leg verifier and are never trusted by any node.
- A key that has ever been pinned to a different identity, whether that pin is
  live, revoked or expired, is never pinned automatically. The login still
  succeeds, but the key stays unpinned, and the refusal is audited as a denied
  `pin.create` with `reason=fingerprint_was_pinned_to_other_identity` (or
  `fingerprint_pinned_to_other_identity` while the other pin is live). Only
  an admin can pin such a key, through `POST /v1/pins`.

> **Warning:** do not forward your SSH agent (`ssh -A`, or `ForwardAgent yes`)
> into a host you do not trust. While your agent is forwarded, that host can
> sign with your keys: it can prove your key on a connection of its own, and use
> it wherever the key is accepted, as you. The cross-identity rule above stops
> it from pinning your key to someone else's identity, and your pin is silent
> only from the address it is bound to, but neither stops a host that holds
> your agent from acting as you. Forward your agent only to
> hosts you would trust with the key itself.

Admins can list, create and revoke pins. A pin created through
`POST /v1/pins` has `origin: admin`, and creating one for a key the identity
already holds an unrevoked pin for reissues that pin, an auto pin included, as
an admin pin. The only automatic revocation is OIDC back-channel logout, where
the IdP supports it. A [lock](locks.md) denies the identity but leaves its pins,
which work again once the lock is released, so offboarding is a lock followed by
a revoke (below).

Back-channel logout is EXPERIMENTAL in 1.0. The IdP posts a `logout_token`
to `/v1/auth/backchannel-logout`, and the Control Plane revokes every pin of
the identity the token names. The token is validated like an ID token
(signature, issuer, audience, expiry), must carry the back-channel logout
event and a `jti`, and must not carry a `nonce`. Each `jti` is accepted once:
a replayed token is answered `400` and revokes nothing, so a captured logout
token cannot later revoke pins issued after it. The identity is named by the
same rule as a sign-in, never by `sub`. Most IdPs put only `sub` and `sid` in
a logout token, so under the default `identity-claim=email` a logout usually
names no one and is answered `400`, which the IdP records as a failed logout.
With OIDC off (`sessionlayer.oidc.enabled=false`), the route is not served: it
answers `404`, as the sign-in pages do.

List every live pin, or narrow to one identity with the optional `identity`
parameter. Both calls need `user:manage`:

```bash
curl -s https://cp.example.com/v1/pins \
  -H "Authorization: Bearer $TOKEN" | jq '.pins[] | {id, identity, origin, fingerprint, principals, expiresAt}'

# or one person's:
curl -s -G https://cp.example.com/v1/pins \
  -H "Authorization: Bearer $TOKEN" \
  --data-urlencode "identity=alice@example.com" | jq '.pins[] | {id, fingerprint, principals, expiresAt}'
```

```json
{
  "id": "01a00706-7066-7c44-bedc-60d5b9a0b3f7",
  "identity": "alice@example.com",
  "origin": "auto",
  "fingerprint": "SHA256:vksMx43C7+OSA/Dl6FUMVuJm46mwAEMoKQgwJb5HR2U",
  "principals": ["deploy", "dba"],
  "expiresAt": "2026-08-15T21:04:17.637795Z"
}
```

```bash
# PIN_ID is the id of the pin to revoke, from the list above.
curl -s -X DELETE https://cp.example.com/v1/pins/$PIN_ID \
  -H "Authorization: Bearer $TOKEN"
```

To offboard a person, revoke every live pin of their identity in one call. The
identity matches in any letter case, as sign-in names it, and a repeat revokes
nothing and still answers `200`. The pins are revoked together or not at all,
and each gets its own `pin.revoke` audit entry with its id and fingerprint. It
needs `user:manage`. Sessions already open on a revoked pin keep running, so
[lock](locks.md) the identity first and revoke its pins second; the lock also
keeps a login in flight from pinning a new key in between:

```bash
curl -s -X DELETE -G https://cp.example.com/v1/pins \
  -H "Authorization: Bearer $TOKEN" \
  --data-urlencode "identity=alice@example.com"
```

```json
{"identity":"alice@example.com","revokedCount":2}
```

The unfiltered form is the one offboarding and incident review need, because
the question there is "who still holds a pin", which you cannot ask if you
have to name the person first. A pin authenticates on its own and outlives the
session it was created for, so a pin nobody has accounted for is standing
access: revoking an identity means revoking its pins, not only ending its
sessions.

> **Note:** enumeration is not withheld as a control here, and treating it as
> one would protect nothing. `user:manage` is the permission that *mints*
> pins as well as lists them, so a principal who could not enumerate them
> could still create them. `pin.create` in the [audit stream](audit.md) is a
> change record rather than an inventory, and it is bounded by audit
> retention. A credential type you cannot inventory is one you cannot audit.

## Pre-issued OTPs

An OTP is a one-time passcode an admin issues for a specific identity,
useful for onboarding someone whose IdP account isn't live yet, or as a
controlled recovery path:

```bash
curl -s https://cp.example.com/v1/otp \
  -H "Authorization: Bearer $TOKEN" \
  -H "Content-Type: application/json" \
  -d '{
    "identity": "alice@example.com",
    "allowedPrincipals": ["deploy"],
    "sourceCidr": "203.0.113.0/24",
    "ttlSeconds": 300
  }'
```

The raw code is returned exactly once; deliver it out of band. Properties,
all enforced server-side: single use (atomic mark-used, replay rejected),
short TTL (60-300 seconds; default 120), at least 128 bits of entropy,
stored hashed, rate-limited, and the authenticated identity always comes
from the issuance record, never from anything the client types. The user
enters it at the keyboard-interactive prompt with echo off.

## Machine identities

Machines authenticate with OAuth client-credentials: no browser, no device
flow. Create a service account, issue it a credential, then exchange it for
short-lived bearer tokens:

```bash
curl -s https://cp.example.com/v1/service-accounts \
  -H "Authorization: Bearer $TOKEN" \
  -H "Content-Type: application/json" \
  -H "Idempotency-Key: sa-deploy-bot-1" \
  -d '{ "name": "deploy-bot" }'

# SA_ID is the id from the response above. Prefer private_key_jwt;
# publicKeyPem is the client's PUBLIC key, the private half never leaves it.
curl -s https://cp.example.com/v1/service-accounts/$SA_ID/credentials \
  -H "Authorization: Bearer $TOKEN" \
  -H "Content-Type: application/json" \
  -d '{ "credentialType": "private_key_jwt", "publicKeyPem": "-----BEGIN PUBLIC KEY-----\nMFkwEwYHKoZIzj0CAQYIKoZIzj0DAQcDQgAEexampleOnlyNotARealKey=\n-----END PUBLIC KEY-----" }'

curl -s https://cp.example.com/v1/oauth2/token \
  --data-urlencode "grant_type=client_credentials" \
  --data-urlencode "client_id=deploy-bot" \
  --data-urlencode "client_assertion_type=urn:ietf:params:oauth:client-assertion-type:jwt-bearer" \
  --data-urlencode "client_assertion=$SIGNED_JWT"
```

`$SIGNED_JWT` is a JWT your client signs with its private key (RFC 7523);
most OAuth libraries produce it directly. Its `iss` and `sub` are the service
account name, its `aud` is the Control Plane's issuer identifier and nothing
else, it carries a unique `jti` (each is accepted once), and its `exp` is at
most five minutes away (`sessionlayer.machine.max-assertion-age`). Sign it with
an asymmetric algorithm that matches the key (`ES256`, `PS256`, `RS256` and
their larger variants), and set the header `typ` to
`client-authentication+jwt`.

`private_key_jwt` needs `sessionlayer.machine.issuer` set to this Control
Plane's own `https` URL, with no path, for example `https://cp.example.com`.
That value is the assertion's `aud`, and the Control Plane then publishes it in
RFC 8414 metadata at `/.well-known/oauth-authorization-server`, where OAuth
libraries discover the token endpoint. With the default issuer
(`sessionlayer://cp`) the metadata is a `404`, every assertion is refused as
`invalid_client`, and the Control Plane warns at startup.

A `client_secret` credential authenticates with HTTP Basic
(`client_secret_basic`), the account name as the user. `$CLIENT_SECRET` is the
`clientSecret` field of the response when you issue the credential with
`{ "credentialType": "client_secret" }`; it is returned that once:

```bash
curl -s -u "deploy-bot:$CLIENT_SECRET" \
  --data-urlencode grant_type=client_credentials \
  https://cp.example.com/v1/oauth2/token
```

```json
{"access_token":"eyJhbGciOiJIUzI1NiJ9.example","token_type":"Bearer","expires_in":300}
```

The token endpoint follows RFC 6749: the body is
`application/x-www-form-urlencoded`, and a JSON body is refused. Sending
`client_id` and `client_secret` as form fields (`client_secret_post`) also
works. Use one client-authentication method per request; mixing them is
refused. A refusal is the RFC 6749 §5.2 error object, such as
`{"error":"invalid_client"}`: `401` for a failed client authentication, `400`
otherwise. A rate-limited source gets a `429` problem document instead. The
response never says which check failed; the `machine.token.issue` audit event
records it.

Two credential types exist: `private_key_jwt` (preferred, no shared secret at
rest) and `client_secret` (accepted but discouraged; the raw secret is shown
once). Every credential expires. A `client_secret` lives 90 days by default and
at most 365; a `private_key_jwt` credential lives 365 days by default, and has
no expiry only when issued with `"nonExpiring": true`. Rotate by overlap: issue
the new credential, deploy it, then revoke the old one.
`GET /v1/service-accounts/{serviceAccountId}/credentials` marks a credential
with under 14 days left as `expiringSoon`.

Service accounts are first-class platform-RBAC principals named `sa:<name>`:
bind them platform roles under that principal, never the bare account name. No
person's identity can start with `sa:`, so an account named like a person never
holds that person's grants. Revocation is immediate: a revoked credential gets
no new token, and a token already issued expires within the token lifetime.

A machine token does not open SSH sessions: 1.0 has no token-to-SSH exchange.
For machine SSH, give the machine a short-lived user certificate from a user CA
you run and the Gateway trusts, or an admin-provisioned
[pin](#pinning-why-the-second-login-is-silent) whose TTL is at most `sessionlayer.authz.max-grant-ttl`,
issued for `sa:<name>`, and target `sa:<name>` in data-plane rules. A
certificate a user signs for themselves through Vault names a person, never a
`sa:` principal.

## REST API authentication schemes

The Control Plane API accepts exactly two first-class schemes, both bearer
tokens:

| Scheme | Use |
|---|---|
| OIDC bearer JWT | humans (the Dashboard's tokens) |
| OAuth client-credentials bearer | service accounts |

> **Warning:** HTTP Basic is not a first-class scheme and is off by
> default. It can be explicitly enabled only for a source-CIDR allow-list,
> as a narrow bootstrap escape hatch, and the server warns at every startup
> while it is on. Treat it as a discouraged last resort, never a supported
> mode.

## First-admin bootstrap

A fresh install has empty RBAC, and default-deny would lock everyone out.
The one-time bootstrap resolves this in one of two ways:

- Config-named subject: set `sessionlayer.bootstrap.admin-subject` to an
  OIDC subject (and `sessionlayer.bootstrap.admin-subject-kind` to `user` or
  `group`); that subject is provisioned as the initial platform admin at
  startup.
- Printed-once credential: with no subject configured, the Control Plane
  generates a bootstrap credential, prints it exactly once to its log, and
  provisions whoever first presents it.

Either way, the bootstrap path self-disables as soon as a platform admin
exists, and its use is audited. If you use the printed-once path, claim it
promptly and treat the log line as a secret.

## Next

- [RBAC](rbac.md): what an authenticated identity may actually do.
- [Break-glass access](break-glass.md): the IdP-independent emergency path.
- [SSH access](../user-guide/ssh-access.md): the user's view of these
  methods.
- [Production hardening](../security/hardening.md): the auth-related
  preconditions before go-live.
