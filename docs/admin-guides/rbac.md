# RBAC

SessionLayer runs two separate authorization systems. [Data-plane
RBAC](../getting-started/concepts.md) decides who may SSH where, as which
Linux login, with which capabilities; platform RBAC decides who may
administer SessionLayer itself. They share no rules, no roles, and no code.
An admin who can edit rules does not thereby get SSH anywhere, and vice
versa.

## Prerequisites

- [ ] An admin credential with `rbac:write` (data-plane rules) or
      `rbac:write` + `user:manage` (platform roles and bindings). The
      examples use a bearer token in `$TOKEN`. See
      [Authentication](authentication.md).
- [ ] Nodes enrolled with meaningful labels ([Nodes](nodes.md)).

## Data-plane rules

A rule combines three selectors and an effect:

```text
identity selector × node-label selector × source-IP condition
    → allow | deny  (+ Linux logins, TTL, capabilities)
```

Create one:

```bash
curl -s https://cp.example.com/v1/rules \
  -H "Authorization: Bearer $TOKEN" \
  -H "Content-Type: application/json" \
  -H "Idempotency-Key: rule-devs-staging-1" \
  -d '{
    "name": "devs-to-staging",
    "identitySelector": { "groups": ["developers"] },
    "nodeLabelSelector": { "env": { "op": "eq", "value": "staging" } },
    "principals": ["deploy"],
    "ttlSeconds": 28800,
    "capabilities": ["shell", "exec", "sftp"],
    "effect": "allow"
  }'
```

Anyone in the IdP group `developers` may now SSH to any node labeled
`env=staging`, as the Linux user `deploy`, with shell, exec, and SFTP. Invalid
config is rejected with a `422` before anything is stored: empty principals, a
non-positive TTL, an unknown capability, or a malformed selector. `ttlSeconds`
is required on an `allow` and has no default, so omitting it is a `422` naming
the field: an unbounded grant is never inferred from silence.

> **Note:** a rule's `ttlSeconds` is a request, not the final answer. It is one
> of three terms in the grant expiry, alongside the cluster grant ceiling
> `sessionlayer.authz.max-grant-ttl` (default `PT1H`) and the session's
> deadline, and the smallest wins. The 28800 above therefore yields a one-hour
> grant on a stock install, not eight hours. The grant is the
> re-authorization horizon; the session's length is bounded by its deadline.
> Both are explained in
> [Session limits](session-limits.md#what-bounds-a-sessions-duration).

### The identity selector

```json
{ "identities": ["alice@example.com"], "groups": ["developers"], "all": true }
```

A rule matches an identity if it is listed in `identities`, if any of the
identity's IdP groups appears in `groups`, or if `all` is `true`. An email
matches in any letter case, and a service account is listed as `sa:<name>`
(see [How identities are named](authentication.md#how-identities-are-named)). An absent
or empty identity selector selects no one. A grant must name a subject
population, so a half-written rule can never widen access. What "the
identity's IdP groups" means on an SSH connect is the subject of the next
section.

### Where an identity's groups come from

The Control Plane keeps its own record of each identity's IdP groups, the
group snapshot, and matches every `groups` selector against it. The Gateway
never supplies groups: whatever an SSH connect presents (a certificate, a
pin, an OTP, a device-flow login), the groups come from the snapshot.

The snapshot is captured from a validated ID token at every OIDC sign-in the
CP sees: the sign-in on the device-flow verification page at
`/v1/auth/verify` (captured when the IdP returns, before the user approves or
denies the login), and the Dashboard's sign-in, which reaches the CP as a
REST bearer. Each capture records the groups, when the
IdP asserted them (the token's `iat`), the IdP subject (`sub`) and where it
was captured. An older token never replaces a newer assertion.

#### Enable groups at the IdP

> **Warning:** configure your IdP to put the groups claim
> (`sessionlayer.oidc.groups-claim`, default `groups`) in every ID token it
> issues to SessionLayer's client, not only when an optional scope asks for
> it. If your IdP only emits the claim for a scope, add that scope to
> `sessionlayer.oidc.scopes` and to the Dashboard's `OIDC_SCOPE`. A token
> with no groups claim changes nothing in the snapshot, because the requester
> chooses a token's scopes and "no claim" cannot be allowed to mean "no
> groups". A user whose tokens never carry the claim, such as an Entra ID
> user past the group overage limit, keeps unknown membership.

The claim is read the same way everywhere, platform RBAC included:

| Claim value | Read as |
|---|---|
| Array of strings | Those groups. An empty array is "member of no group". |
| A single string | One group with exactly that name. It is never split on spaces or commas. |
| Anything else (an object, numbers, an array holding non-strings) | Malformed: the snapshot is invalidated, so membership is unknown. |

A group name containing a control character is dropped from the capture.

A sign-in that cannot be captured never leaves the old snapshot vouching for
the identity. A malformed claim, a storage failure, or a token from a
different IdP subject while the stored snapshot is still fresh (a token with
no `sub` counts as a different subject) invalidates the snapshot: membership becomes unknown until a later sign-in by the same
subject replaces it. Each case is a `groups.snapshot.capture` event with
outcome `failure` or `denied` and a `reason`. A different subject is accepted
once the stored snapshot has gone stale, which is how an email address
reassigned to a new person takes over.

A snapshot is fresh for `sessionlayer.groups.snapshot-ttl` (default 12 hours)
after the IdP asserted it, then stale. How each kind of rule reads it:

| | Fresh | Stale, or no snapshot ("unknown") |
|---|---|---|
| `allow` with a `groups` selector | matches the snapshot's groups | never matches |
| `deny` with a `groups` selector | matches the snapshot's groups | matches, under the default stale policy |
| [Lock](locks.md) targeting `groups` | matches the snapshot's groups | matches, under the default stale policy |
| [Session-limit policy](session-limits.md) with a `groups` selector | applies to the snapshot's groups | applies, under the default stale policy |

Allow may fail open, deny must fail closed: when the CP does not know an
identity's groups, a group allow does not grant and a group deny, lock or
limit does restrict. Selectors that name no group are unaffected.
`sessionlayer.groups.stale-policy: last-known` changes the right-hand column
for denies, locks and limits to "matches the last asserted groups only".

> **Warning:** under `last-known`, an identity that has never signed in
> through OIDC has no groups at all, so a group deny, lock or limit does not
> apply to it. Use it only if every user signs in through the IdP.

`GET /v1/group-snapshots` (`rbac:read`) shows what the CP holds for each
identity: the groups, when the IdP asserted them, and whether they are still
fresh. `GET /v1/group-snapshots?state=stale` lists the identities whose
membership is unknown, who must sign in again before a group allow matches
them ([API](../reference/api.md#group-snapshots)).

Plan the rollout of group restrictions:

> **Warning:** right after you start using group-targeted denies, locks or
> limits, no identity has a snapshot. Under the default stale policy they
> then apply to everyone until each user signs in, and a group lock tears
> down the live sessions of every user who has not. The CP logs a warning at
> startup while group-targeted restrictions exist but no snapshot, or fewer
> than half of them, is fresh. Have users sign in, or roll the restrictions
> out after they have.

Three consequences to plan for:

- A group change at the IdP reaches SSH at the user's next sign-in, or when
  the snapshot goes stale. To deny someone at once, lock their identity
  instead of waiting for the IdP: see [Locks](locks.md).
- Users who reach SSH only with certificates or pins must sign in to the
  Dashboard, or complete a device-flow login, at least once per TTL.
  Otherwise their group allows stop matching, and every group deny, lock and
  limit applies to them.
- A registered service account has no IdP groups. An identity equal to a
  service account's name, with no snapshot, has known-empty membership: group
  selectors never match it, and unknown-membership rules do not apply.

Break-glass is the one exception. It must work while the IdP is down, so on
a break-glass connect a group lock matches only the last asserted groups;
unknown membership never blocks it. The decision and the activation record
say when membership was unknown, for the mandatory review. See
[Break-glass](break-glass.md).

Each `authz.decision` event records the membership it was made with in
`detail.group_membership` (`fresh`, `stale`, `missing` or `machine`; an
invalidated snapshot reads `stale`). A deny that only unknown membership
caused carries `detail.group_membership_unknown_deny: "true"`, and an allow
whose session limits were tightened only by unknown membership carries
`detail.group_membership_unknown_limit: "true"`. See
[Audit events](../reference/audit-events.md) and, for the matching counters,
[Metrics](../reference/metrics.md).

### The node-label selector

Each key names a node label; its condition is one of four operators, or an
array of them:

```json
{
  "env":  { "op": "eq",   "value": "prod" },
  "role": [ { "op": "eq", "value": "web" }, { "op": "eq", "value": "api" } ],
  "name": { "op": "glob", "value": "web-*" },
  "tier": { "op": "in",   "values": ["1", "2"] },
  "dc":   { "op": "regex", "value": "eu-(west|central)-[0-9]" }
}
```

- AND across keys, OR within a key: the example matches nodes where
  `env=prod` AND (`role=web` OR `role=api`) AND the other keys each match.
- `regex` is anchored RE2. It must match the *entire* label value, and RE2
  cannot backtrack, so a hostile pattern cannot melt the decision path.
- An absent node-label selector matches all nodes; a key the node doesn't
  carry fails that key.

### The source-IP condition

```json
{ "permit_cidrs": ["203.0.113.0/24"], "deny_cidrs": ["203.0.113.66/32"] }
```

Source IP is a deny-only reducer: it can suppress a grant that would
otherwise match, never create one, and it is never treated as evidence of
identity. This mirrors the platform-wide stance. The Gateway's global CIDR
gate and per-credential source bindings are also pure reducers.

It narrows the one `allow` rule that carries it, and nothing else. Two
consequences to plan around:

- On a `deny` rule the condition is not evaluated at all. A deny applies on
  identity and node labels whatever the source. So "deny only from outside the
  office" cannot be written as a deny rule, and cannot be made to work as one:
  gating denies on source once meant an unknown or out-of-range source could
  drop a deny entirely, which turned source IP into positive evidence that
  removed a block. A deny that ignores source is what closes that hole. Such a
  rule denies everywhere, by design.
- A [JIT](jit-access.md) grant does not inherit it. An approved grant is
  evaluated as its own allow carrying no source condition, so a narrowing
  placed on a standing allow to the same node does not bind the JIT path.

A location control that must bind every path therefore belongs at the
Gateway's `ssh.source_ip_allowlist`, evaluated at TCP accept before any SSH
banner and so before rules, JIT, and break-glass alike
([Gateway configuration](../reference/config-gateway.md)). Use `permit_cidrs`
to narrow one standing grant; use the Gateway gate to bound the fleet.

## How a decision is made

At connect time the Control Plane evaluates the *set* of rules. The decision
is a pure function of that set, so rule order never matters and every
replica answers identically:

1. A matching [lock](locks.md) denies. Full stop: no allow, JIT grant, or
   break-glass beats a lock.
2. Otherwise, *any* matching `deny` rule denies (deny-overrides).
3. Otherwise, a matching `allow` rule allows, and the requested Linux login
   must be within the rule's `principals`.
4. Otherwise: *default deny*. No rule, no access.

The user always sees one generic "access denied by policy", whatever the
reason. The specific matched rule or lock is recorded in the
[decision log](audit.md), the `authz.decision` events of the audit stream,
for admins and auditors. The allow decision is signed and handed to the
Gateway, which re-checks capability, expiry, and the lock set locally on
every channel open, so a `ControlMaster` connection multiplexing channels
for hours cannot outlive a policy change.

A worked example of deny-overrides:

```bash
curl -s https://cp.example.com/v1/rules \
  -H "Authorization: Bearer $TOKEN" \
  -H "Content-Type: application/json" \
  -H "Idempotency-Key: rule-deny-contractors-prod-1" \
  -d '{
    "name": "contractors-never-prod",
    "identitySelector": { "groups": ["contractors"] },
    "nodeLabelSelector": { "env": { "op": "eq", "value": "prod" } },
    "principals": ["deploy"],
    "effect": "deny"
  }'
```

Note the absent `ttlSeconds`. A deny grants nothing, so it has no lifetime to
bound and the evaluator reads a TTL only from allows; a deny is in force until
you change the rule. The field is required, with no default, only on an
`allow`, where omitting it is a `422` naming the field.

"Ignored" is not "discarded". A `ttlSeconds` you send on a deny is stored and
comes back on every read, so a rule that carries one is not malformed and does
not need correcting. A value that is present is validated whatever the effect,
so `"ttlSeconds": 0` on a deny is a `422` rather than a stored zero.

A contractor who is also in `developers` and covered by ten allow rules is
still denied on every `env=prod` node: one matching deny beats all allows,
in any order. Use explicit deny rules for durable policy ("contractors never
touch prod"); use a [lock](locks.md) for "deny now, mid-incident". A lock
tears down live sessions too, and sits above even explicit denies.

## Capabilities

Capabilities gate what a session may do, enforced at the Gateway per channel
open:

| Capability | Granted by default? | Notes |
|---|---|---|
| `shell` | yes (when a rule omits `capabilities`) | interactive shell |
| `exec` | yes (when omitted) | single commands |
| `sftp` | no | SFTP subsystem |
| `scp` | no | modern `scp`, which runs over the SFTP subsystem: an alias that admits SFTP. Legacy `scp -O` runs over exec and needs `exec`. |
| `port_forward_local` | no | local port-forward (`ssh -L`); see below |
| `port_forward_remote` | no | remote port-forward (`ssh -R`); see below |
| `agent_forward` | no | never admitted, by design; see below |
| `x11` | no | X11 forwarding (`ssh -X`/`-Y`); see below |

A rule that omits `capabilities` grants `shell` and `exec` only.
Capabilities come from allow rules only. There is no per-capability deny: a
deny rule that matches refuses the whole connection, whatever capabilities it
lists. For `shell`,
`exec`, `sftp`, and `scp`, a withheld capability produces a clear
channel-level refusal, not a generic denial: by then the user is already
authorized, so there is nothing to hide. A refused forward or X11 request
fails plainer, a channel-open or request failure with no reason detail, so
check the rule's capability list before debugging the network
([Troubleshooting](../operations/troubleshooting.md)).

### Granting port forwarding and X11

Add the capabilities to a rule (or a JIT policy) exactly like `sftp`; the
Dashboard's rule and JIT-policy editors list the same eight capabilities as
checkboxes:

```bash
curl -s https://cp.example.com/v1/rules \
  -H "Authorization: Bearer $TOKEN" \
  -H "Content-Type: application/json" \
  -H "Idempotency-Key: rule-devs-staging-tunnels-1" \
  -d '{
    "name": "devs-staging-tunnels",
    "identitySelector": { "groups": ["developers"] },
    "nodeLabelSelector": { "env": { "op": "eq", "value": "staging" } },
    "principals": ["deploy"],
    "ttlSeconds": 28800,
    "capabilities": ["shell", "exec", "port_forward_local", "port_forward_remote", "x11"],
    "effect": "allow"
  }'
```

The grant is the only switch: there is no Gateway config key, environment
variable, or flag that enables or disables forwarding. A Gateway refuses an
ungranted forward no matter how it is deployed. What each capability admits:

- `port_forward_local` (`ssh -L`): the node dials the target, so a forward
  reaches only what the node itself can reach, the same network boundary
  your node-label rules already assume. A granted `-L` can still fail if the
  node cannot reach the target; the node, not the Gateway, makes the
  connection.
- `port_forward_remote` (`ssh -R`): the listener binds on the node, matching
  `-R` through a plain bastion. `-R 0:…` lets the node pick a port, which is
  reported back to your client; cancelling the forward unbinds the listener.
- `x11` (`ssh -X`/`-Y`): the X11 request (protocol, cookie, screen) is
  relayed to the node unchanged; untrusted-mode cookie handling is the node
  `sshd`'s job, exactly as on a plain OpenSSH server.

Two independent controls enforce every grant: the Gateway's per-channel
admission gate, and the inner-leg session certificate, which carries
`permit-port-forwarding` / `permit-X11-forwarding` only when the matching
capability was granted, so the node's own `sshd` refuses an ungranted
forward on its own, even if the Gateway's gate were somehow bypassed
([Trust model](../security/trust-model.md)). The node's `sshd` must also
permit forwarding: `AllowTcpForwarding yes` is OpenSSH's default, but X11
needs `X11Forwarding yes` and `xauth` installed on the node.

Everything else applies unchanged: a [lock](locks.md) tears down a live
forward like any other channel, tunnels count against the per-connection
channel cap, and each tunnel is audited as metadata only, one
`port_forward.closed` / `x11_forward.closed` event with capability,
direction, target, byte counts, and duration, never the forwarded bytes
([Audit events](../reference/audit-events.md)).

> **Note:** in experimental ProxyJump mode (`ssh.proxy_jump.enabled`, off by
> default) every `direct-tcpip` channel *is* the jump hop, so local
> forwarding (`-L`) is structurally unavailable there regardless of any grant. This is an architectural
> property of that mode, not a policy refusal. Remote forwarding and X11 are
> unaffected.

Agent forwarding is a different case entirely:

> **Warning:** the Gateway refuses SSH agent forwarding on every path,
> including ProxyJump, regardless of any `agent_forward` grant. This refusal
> is deliberate and permanent, and the inner-leg certificate never carries
> `permit-agent-forwarding` either. Forwarding your agent to a Tier-0
> intercepting proxy would hand it signing access to your private keys; the
> platform declines to be trusted that far.

## Platform RBAC

Platform RBAC is a separate system of roles (sets of granular permissions)
and role bindings (role → user or IdP group, optionally scoped). It is
default-deny, and every admin action is audited.

```bash
curl -s https://cp.example.com/v1/roles \
  -H "Authorization: Bearer $TOKEN" \
  -H "Content-Type: application/json" \
  -H "Idempotency-Key: role-auditor-1" \
  -d '{
    "name": "auditor",
    "permissions": ["audit:read", "recording:replay"],
    "description": "Read the audit stream and replay recordings"
  }'
```

Bind it to an IdP group, scoped so these auditors only see production:

```bash
# ROLE_ID is the id returned when you created the role (or GET /v1/roles).
curl -s https://cp.example.com/v1/role-bindings \
  -H "Authorization: Bearer $TOKEN" \
  -H "Content-Type: application/json" \
  -H "Idempotency-Key: binding-auditors-prod-1" \
  -d '{
    "roleId": "'$ROLE_ID'",
    "subjectKind": "group",
    "subject": "security-team",
    "scope": { "node_labels": { "env": "prod" } }
  }'
```

The permission vocabulary is closed, and anything outside it is a `422`. The
twenty-one names are listed in the
[API reference](../reference/api.md#closed-vocabularies).

Two of them are not implied by any other and are easy to miss when you
assemble an admin role by hand: `recording:key-manage`, without which nobody
can provision the customer recording key and every session is refused
([Session recording](session-recording.md)), and `gateway:remove`, without
which a retired Gateway identity cannot be deleted.

Scoping (by node label, user, or time window) applies to the permissions
that read sensitive history, `recording:replay`, `recording:export`, and
`audit:read`, so you can let a regional team replay only its own nodes'
sessions. Recording access is itself an audited action: who replayed what,
when, appears in the same audit stream as the session it replays.

> **Note:** platform RBAC is additive-only. There are no deny bindings. To
> strip an admin's access, remove or narrow their bindings; to stop an
> identity right now, use a [lock](locks.md), which also covers the platform
> surface via session teardown and issuance blocking.

## Updating and deleting

Updates require the resource's current `version` (optimistic concurrency): a
stale version gets a `409` instead of silently overwriting a colleague's
change. Reads (`GET /v1/rules`, `GET /v1/roles`, …) are cursor-paginated;
deletes are idempotent `204`s.

```bash
# RULE_ID is the id returned at create time (or from GET /v1/rules).
# Fetch the current version first.
RULE=$(curl -s https://cp.example.com/v1/rules/$RULE_ID -H "Authorization: Bearer $TOKEN")
VERSION=$(echo "$RULE" | jq .version)

curl -s -X PUT https://cp.example.com/v1/rules/$RULE_ID \
  -H "Authorization: Bearer $TOKEN" \
  -H "Content-Type: application/json" \
  -d '{
    "identitySelector": { "groups": ["developers", "sre"] },
    "nodeLabelSelector": { "env": { "op": "eq", "value": "staging" } },
    "principals": ["deploy"],
    "ttlSeconds": 28800,
    "capabilities": ["shell", "exec", "sftp"],
    "effect": "allow",
    "version": '$VERSION'
  }'
```

## Next

- [Locks](locks.md): the top-tier deny that beats every rule.
- [JIT access](jit-access.md): time-boxed grants on top of standing rules.
- [Audit](audit.md): where every decision and every rule edit lands.
- [API reference](../reference/api.md): full request/response shapes.
