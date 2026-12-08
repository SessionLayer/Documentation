# Break-glass access

Break-glass is the always-available emergency path: when your identity
provider is down at 3am and production is on fire, a registered hardware
key or a pre-issued offline code still gets an operator in, loudly. This
guide shows you how to provision both credential types, what a break-glass
session forces, and how to run the review that every use requires.

Break-glass is deliberately *not* "JIT with zero approvers". It is a
distinct path with its own credentials, and every use:

- fires a high-priority alert the moment the credential authenticates, even
  if no session follows;
- forces strict recording: if the recording cannot start or fails
  mid-session, the session dies;
- creates a durable activation that requires post-hoc review;
- is time-boxed (default 1 hour) and cannot override a [lock](locks.md):
  deny still wins.

## Prerequisites

- [ ] The `breakglass:manage` platform permission for provisioning; a bearer
      token in `$TOKEN` ([Authentication](authentication.md)).
- [ ] One or more FIDO2 hardware keys (the primary path).
- [ ] A configured alert target
      ([break-glass policy](#the-break-glass-policy)).

## Provision FIDO2 keys (primary)

Generate an `ecdsa-sk` or `ed25519-sk` key on the operator's hardware token,
with user verification required:

```bash
ssh-keygen -t ecdsa-sk -O verify-required \
  -f ~/.ssh/breakglass_sk -C "breakglass alice@example.com"
```

`ssh-keygen -t ed25519-sk -O verify-required ...` works the same way, if the
token supports it.

The Gateway accepts a break-glass login only when the key's signature asserts
both **user presence** (a touch) and **user verification** (the token's PIN or
biometric). So a stolen token alone is not enough, and neither is malware on
the operator's machine using a token left plugged in. Two consequences:

- Generate the key with `-O verify-required`, and never with
  `-O no-touch-required`. A key generated without user verification is
  registered without complaint, because a public key does not say how it was
  generated, but it is refused at every break-glass login. Set the token's PIN
  before generating the key.
- A key whose signature lacks user verification is refused as break-glass
  and goes on to the ordinary pin path like any other key. The Gateway logs
  `outcome=policy_denied reason=breakglass_user_verification_missing` (see the
  [Gateway runbook](../operations/gateway-runbook.md)). It still tells the
  Control Plane, with the signature's flags. The attempt records no
  activation and mints no token, but for a registered key it writes a denied
  `breakglass.resolve` row and raises a security alert that pages
  ([When a break-glass key is refused](#when-a-break-glass-key-is-refused)).

Run a [drill](#run-drills) after registering a key: it is the only way to prove
the key was generated with user verification.

Register the public half: the second field of the `.pub` file is the key
blob the API wants:

```bash
curl -s https://cp.example.com/v1/breakglass/credentials \
  -H "Authorization: Bearer $TOKEN" \
  -H "Content-Type: application/json" \
  -d '{
    "publicKey": "'$(awk '{print $2}' ~/.ssh/breakglass_sk.pub)'",
    "identity": "alice@example.com",
    "allowedPrincipals": ["root", "deploy"]
  }'
```

Scope a credential to specific nodes with `nodeIds` if the operator's
emergency remit is bounded; omit it for a fleet credential. Registration
stores public material only. An attacker who dumps the credential table
holds nothing that can authenticate.

> **Warning:** never register the same key as both an everyday pinned key and
> a break-glass credential. A routine login with it would fire the
> high-priority alert and force strict recording every time.

## Issue offline codes (fallback)

Offline codes cover the operator whose hardware key is lost or unreadable:

```bash
curl -s https://cp.example.com/v1/breakglass/offline-codes \
  -H "Authorization: Bearer $TOKEN" \
  -H "Content-Type: application/json" \
  -d '{
    "identity": "alice@example.com",
    "allowedPrincipals": ["root"],
    "count": 10,
    "ttlSeconds": 7776000
  }'
```

The raw codes are returned exactly once (defaults: 10 per batch, 90-day
lifetime); print them and store them in a physical safe, per operator. Each
code is single-use with atomic consumption, stored only as a hash, at least
128 bits of entropy, optionally source-CIDR-bound, and rate-limited per
source.

> **Warning:** codes are entered echo-off at the SSH keyboard-interactive
> prompt. Never place a code in an environment variable, a script, or a
> password manager's autotype in production. A pre-staged code is a
> standing credential, which is exactly what break-glass exists to avoid.

## Using it

The operator connects like any other session: `ssh` to the Gateway,
offering the `sk` key (or entering a code at the prompt). `ssh` prompts for
the token's PIN, and the token waits for a touch: both are needed. Resolution
happens against the Control Plane over its own mTLS plane, independent of
the OIDC IdP: a dead or compromised IdP does not take break-glass down with
it.

What happens next, in order: the alert fires and a pending activation is
recorded (at authentication, before any session); authorization runs, and a
matching lock still denies, with the activation and alert standing as
evidence of the attempt; the session starts strictly recorded, time-boxed to
the policy TTL with grace-then-kill expiry.

A lock that targets a group matches a break-glass connect only on the groups
the IdP last asserted for the identity. Unknown membership (a stale group
snapshot, or none) never blocks break-glass, because break-glass must not
depend on the IdP. When that happens, the `authz.decision` and
`breakglass.activation` events carry
`detail.group_membership_unknown_ignored: "true"`, so the review sees that the
group lock could not be checked. For the same reason, a group lock pushed
later does not tear down a break-glass session whose holder's membership is
unknown. A last-known member is still denied, and their break-glass session
torn down. Locks on identities, nodes, principals and labels apply as usual.

> **Warning:** "recording could not start" kills a break-glass session by
> design. The message is `session cannot start: recording unavailable`. If
> that fires during a real incident, the recording backend (customer key
> configured, WORM store reachable) is your first repair target. See the
> [Gateway runbook](../operations/gateway-runbook.md). Likewise, a Gateway
> whose lock feed is unhealthy refuses break-glass channels: it cannot
> confirm the absence of a lock, and deny fails closed.

Break-glass is exempt from the concurrency cap and from per-identity
[session limits](session-limits.md): an emergency is never queued behind a
cap. It still gets the cluster default max session duration and idle timeout,
so an emergency session stays bounded.

## When a break-glass key is refused

The Gateway sends the Control Plane the FIDO flags (`sk_flags`) of every
break-glass key signature it verifies, including one it refused itself. The
Control Plane mints a break-glass token only when they assert both user
presence (`0x01`) and user verification (`0x04`). For a registered key that
falls short it writes exactly one `breakglass.resolve` audit row with outcome
`denied`: actor `system`, the credential's identity as subject, and `reason`,
`credential_id`, `sk_flags` and `source_ip` in the detail. It checks this
before it checks whether the credential is still usable, so a revoked key used
this way gives the same signal. An unknown key is refused as `no_credential`,
whatever its flags, and raises no alert.

| `reason` | Means | Security alert |
| --- | --- | --- |
| `user_verification_missing` | The signature did not assert user verification (no PIN or biometric), with or without user presence. | `breakglass_unverified` |
| `user_presence_missing` | The signature asserted user verification but not user presence: no touch. | `breakglass_unverified` |
| `flags_not_reported` | The Gateway did not report the security key's flags, and the detail says `sk_flags: "absent"`: a Gateway that predates 1.0, or a non-conforming one. Every 1.0 Gateway sends them. This says nothing about the authenticator. Break-glass fails closed. | none |

`breakglass_unverified` is a kind of the `sessionlayer.security.alerts`
counter, and the shipped `SecurityAlertRaised` rule pages on it
([Metrics](../reference/metrics.md)). A registered key used without its PIN or
its touch is what a stolen authenticator looks like. The Control Plane logs
`SECURITY: the break-glass key of <identity> was presented without its PIN or touch`
at ERROR. Treat the authenticator as stolen until its holder confirms
otherwise: revoke the credential the row names
(`DELETE /v1/breakglass/credentials/{credentialId}`, with its `credential_id`),
and register a new key. A key that was generated without user verification
gives the same signal on every use; see [Run drills](#run-drills).

`flags_not_reported` comes only from a Gateway that predates 1.0 or does not conform, so it is
audited but never paged.
The Control Plane logs a warning instead:
`break-glass key <credential_id> refused: the Gateway did not report sk_flags; upgrade it`.
Upgrade that Gateway. Until it reports the flags, the Control Plane refuses
every break-glass key login through it. Offline codes do not depend on the
flags.

## The break-glass policy

A break-glass policy (`POST /v1/breakglass-policies`) is only a name that
activations reference. It has no settings, because break-glass behaviour is
fixed: strict recording, a mandatory review of every activation, and both the
FIDO2 key and the offline-code paths always available. Every use raises a
`breakglass.authenticated` audit event and logs an ERROR line starting
`SECURITY: break-glass credential authenticated`. Route that audit action to
your paging pipeline through your [SIEM forwarder](audit.md) so a 3am
activation actually wakes someone.

## Review every activation

Every activation stays `pending` until a human reviews it:

```bash
curl -s https://cp.example.com/v1/breakglass/activations \
  -H "Authorization: Bearer $TOKEN"

# ACTIVATION_ID is the id of the pending activation from the list above.
curl -s https://cp.example.com/v1/breakglass/activations/$ACTIVATION_ID/review \
  -H "Authorization: Bearer $TOKEN" \
  -H "Content-Type: application/json" \
  -d '{ "note": "Legitimate use during IR-1234; recording replayed and consistent." }'
```

Treat an activation unreviewed after 72 hours as a standing signal in your
alerting. A review should confirm the *who/why*, and replay the (forced)
[recording](session-recording.md) of what was done.

## Run drills

An emergency path you have never exercised is a path that fails during the
emergency. Quarterly, per operator: use the registered key against a
designated drill node, then confirm the whole chain: the alert reached the
pager, the activation appeared and was reviewed, the strict recording
exists and replays. Rotate any operator's offline-code batch that the drill
consumed.

A key that the drill cannot use, with the Gateway logging
`reason=breakglass_user_verification_missing`, was generated without user
verification. The Control Plane also records a denied `breakglass.resolve`
with reason `user_verification_missing` and pages `breakglass_unverified`, so
tell whoever is on call that it is a drill. Revoke the key, re-generate it with
`-O verify-required`, and register the new key.

## Limits of break-glass

Break-glass depends on the Control Plane and a Gateway being reachable. It
is an *authorization override*, not an infrastructure bypass. If the
platform itself is down, the recovery path is the one SessionLayer
deliberately never takes away: your own native SSH keys or console/serial
access to the node (the platform never modifies the node's `sshd` beyond
one trust line). And a lock beats break-glass everywhere, always: there is
no credential in the system that outranks a deny.

## Next

- [Locks](locks.md): the one thing break-glass cannot beat.
- [Session recording](session-recording.md): the strict recording it forces.
- [Trust model](../security/trust-model.md): BG-1 and the other accepted
  risks, in plain language.
- [Gateway runbook](../operations/gateway-runbook.md): break-glass log
  reasons and their fixes.
