# Data model

The Control Plane keeps everything in one Postgres database, split across two schemas: `config` for
operator-authored desired state and `runtime` for live operational state. That is 12 config tables
and 29 runtime tables, plus the monthly range partitions of `runtime.audit_event`. The Flyway
migrations in the ControlPlane repo, under `src/main/resources/db/migration/`, are the
authoritative shape: the frozen baseline `V1__baseline.sql`, and
`V2__ca_key_material_keep_active.sql`, which adds the CA key guards. This page explains them.

## Schemas and the config/runtime split

| Class | Postgres schema | Holds | `origin` column? |
|---|---|---|---|
| CONFIG | `config` | Operator-authored desired state (UI + API over Postgres, the single source of truth) | Yes, except `policy_epoch` |
| RUNTIME | `runtime` | Live operational state (locks, sessions, grants, issuance records, presence) | No |

The split is enforced by Postgres role grants: the runtime connects as the non-owner,
least-privilege `cp_runtime` role ([The cp_runtime role](#the-cp_runtime-role)), so "runtime writes
only under the restricted role" is structural, not conventional. Flyway's own
`flyway_schema_history` stays in `public`; no application table lives there.

Every config row carries
`origin text NOT NULL DEFAULT 'default' CHECK (origin IN ('api','ui','default'))`. Config is UI +
API only; there is no third writer. The one config table without the column is `config.policy_epoch`,
a singleton counter the application bumps rather than an object an operator authors. `lock`
(`runtime.access_lock`) is RUNTIME and carries no `origin`: it is API-only by design, never a config
edit.

## Conventions

### Primary keys

Every table's primary key is a `uuid` generated application-side as UUIDv7
(`io.sessionlayer.controlplane.data.Uuids#v7`), with five exceptions:

| Table | Primary key | Why |
|---|---|---|
| `runtime.presence` | `node_id uuid` | 1:1 with `node`. |
| `runtime.auth_rate_limit` | `bucket text` | The bucket name is the counter's identity, so one atomic upsert per event needs no prior lookup. |
| `runtime.consumed_assertion` | `jti_hash text` | The hash is the single-use guard: `INSERT ... ON CONFLICT DO NOTHING` is the whole mechanism. |
| `runtime.ca_key_claim` | `claim text` | The claim is the key or container it names, so the primary key makes a claim atomic across concurrent rotations. |
| `runtime.audit_event` | `(id, occurred_at)` | Postgres requires the partition key in every unique constraint. `id` alone is still globally unique. |

UUIDv7's time-ordered prefix gives index locality on the high-write tables (`audit_event`,
`ssh_session`, `presence`, `jit_request`). Nothing uses `gen_random_uuid()`/`pgcrypto`, so the schema
requires no Postgres extension.

Because the id is client-assigned (non-null before insert), entities also carry an
`@Version Long version` column: Spring Data R2DBC determines "new" by `version == null`, so a
client-set-UUID insert is not mistaken for an update. The same column doubles as optimistic
concurrency for the generation-counter renewal race on `agent_identity`/`gateway_identity` and for
the single-use consume on every token table. Three tables have no `version`, because nothing updates
them under contention: `runtime.agent_renewal_receipt`, `runtime.auth_rate_limit` (upsert only) and
`runtime.consumed_assertion` (insert only).

### Timestamps

All time columns are `timestamptz`; the Java type is `java.time.Instant` (r2dbc-postgresql 1.1.1's
native `InstantCodec` needs no converter). `created_at`/`updated_at` are bookkeeping, managed by
Spring Data R2DBC auditing (`@EnableR2dbcAuditing` + `@CreatedDate`/`@LastModifiedDate`,
`Instant.now()` UTC). Domain timestamps that carry meaning are set explicitly by the writer, never by
auditing: `audit_event.occurred_at`, `ssh_session.started_at`/`ended_at`, `*.expires_at`,
`presence.last_seen`, `jit_request.requested_at`. Columns keep a `DEFAULT now()` for a raw `psql`
insert that could otherwise miss a bookkeeping value, but the application always supplies it.

### Reserved SQL names

| Entity | Physical table | Note |
|---|---|---|
| `session` | `runtime.ssh_session` | `session` is a reserved word. |
| `lock` | `runtime.access_lock` | `lock` is reserved/fragile; also the clearest place to encode "API-only". |

All other names are kept verbatim (`node`, `presence`, `pin`, `otp`, `dp_rule`, ...).

### R2DBC mapping

| Postgres type | Java type | Converter |
|---|---|---|
| `jsonb` | `JsonNode` | Two custom converters to/from r2dbc-postgresql's `Json` wrapper; a bare `String` bound to a `jsonb` column fails. |
| `text[]` | `List<String>` | Native (`ArrayCodec`/`StringArrayCodec`); `List` not `String[]` keeps `equals` value-based. |
| `timestamptz` | `Instant` | Native `InstantCodec`. Always UTC. |
| `uuid` | `java.util.UUID` | Native `UuidCodec`. |
| IP/CIDR (`text` + `CHECK (runtime.is_ip_or_cidr(col))`) | `String` | r2dbc-postgresql 1.1.1 has no `cidr` codec and its `inet` codec drops the prefix, so IP/network columns are `text` with a format-validating CHECK, cast to `inet`/`cidr` at query time. `is_ip_or_cidr` parses leniently with `::inet` (host bits allowed) and turns bad input into a clean CHECK-constraint violation rather than a raw cast error. Used by `pin.source_cidr`, `otp.source_cidr`, `audit_event.source_ip` and every other address column. |

Entities map with `@Table(schema = "config"|"runtime", name = "...")`; R2DBC emits schema-qualified
SQL, so no `search_path` dependency.

## Enums

Closed value sets are `text` columns with an inline `CHECK (col IN (...))`, never a native Postgres
`ENUM` (a native enum cannot drop a value and cannot add one transactionally).

The table below is authoritative for what the database will store. That is a different question from
what the API will accept. A CHECK is widened and never narrowed, because a narrowing change would
fail at startup on exactly the deployment that already holds the old value, so the application-level
gate is free to be stricter. In three places it is, and all three are noted under the table. Where
the two differ, the API's set is the one a call must satisfy; [API reference](api.md) states it.

| Domain | Column(s) | Allowed values | Default |
|---|---|---|---|
| origin | config `*.origin` | `api`, `ui`, `default` | `default` |
| connector kind | `node_policy.connector_kind`, `node.connector_kind` | `agent`, `agentless` | none |
| rule effect | `dp_rule.effect` | `allow`, `deny` | none |
| lock mode | `access_lock.mode` | `strict`, `best_effort` | none |
| access model | `ssh_session.access_model`, `audit_event.access_model` | `standing`, `jit`, `breakglass` | none |
| JIT state | `jit_request.state` | `REQUESTED`, `PENDING_APPROVAL`, `APPROVED`, `DENIED`, `EXPIRED`, `ACTIVE`, `REVOKED` | `REQUESTED` |
| identity status | `agent_identity.status`, `gateway_identity.status` | `active`, `locked`, `revoked` | `active` |
| credential status | `service_account_credential.status` | `active`, `revoked` | `active` |
| Agent join method | `agent_identity.join_method`, `join_token.join_method` | `token`, `oidc`, `mtls` | none |
| Gateway join method | `gateway_identity.join_method` | `token` | none |
| SA auth method | `service_account.auth_method`, `service_account_credential.credential_type` | `private_key_jwt`, `client_secret` | `private_key_jwt` |
| CA kind | `ca_config.ca_kind` | `user`, `session`, `host`, `mtls` | none |
| CA backend | `ca_config.backend`, `operator_settings.default_ca_backend` | `local`, `aws_kms`, `azure_keyvault`, `vault` | `local` on `operator_settings`, none on `ca_config` |
| CA algorithm | `ca_config.algorithm` | `ecdsa-p256`, `ecdsa-p384`, `ecdsa-p521` | `ecdsa-p256` |
| CA rotation state | `ca_config.rotation_state` | `incoming`, `active`, `outgoing`, `expired` | `active` |
| CA key location | `ca_key_material.key_location` | `local_kek`, `external` | `local_kek` |
| capability | element of every capability set, and `capability_def.name` | `shell`, `exec`, `sftp`, `scp`, `port_forward_local`, `port_forward_remote`, `agent_forward`, `x11` | `shell`,`exec` on `dp_rule` and `session_signing_token`; empty elsewhere |
| audit outcome | `audit_event.outcome` | `success`, `failure`, `denied`, `error` | none |
| node status | `node.status` | `pending`, `active`, `quarantined`, `removed` | `pending` |
| node health | `node.health` (deprecated, see below) | `unknown`, `healthy`, `unhealthy`, `unreachable` | `unknown` |
| host-anchor source | `node_host_key.source` | `host_ca`, `pinned_key` | `pinned_key` |
| WORM mode | `recording_ref.worm_mode`, `operator_settings.default_worm_mode` | `compliance`, `governance` | none on `recording_ref` (nullable), `governance` on `operator_settings` |
| recording status | `recording_ref.status` | `recording`, `finalized`, `truncated`, `failed` | `recording` |
| recording format | `recording_ref.format` | `asciicast-v2` | `asciicast-v2` |
| recording container | `recording_ref.container_format` | `slrec2` | `slrec2` |
| recording delete mode | `recording_ref.delete_mode` | `retention`, `governance` | none (nullable) |
| recording seal algorithm | `operator_settings.recording_key_seal_algorithm` | `ecies_p256` | `ecies_p256` |
| break-glass review | `breakglass_activation.review_status` | `pending`, `reviewed` | `pending` |
| device-flow status | `device_flow.status` | `pending`, `authorized`, `denied`, `expired` | `pending` |
| login status | `oidc_login.status` | `pending`, `completed`, `failed`, `expired` | `pending` |
| login purpose | `oidc_login.purpose` | `web_login`, `device` | `web_login` |
| role-binding subject | `role_binding.subject_kind` | `user`, `group` | none |

`ssh_session.end_reason` is deliberately not constrained, because a CHECK there would fail the
session-end write rather than lose a row of documentation. The Control Plane writes `closed`
(orderly, including a cleanly sealed recording), `expired` (grant expiry), `idle_timeout`, `locked`
(a lock tore the session down), `error`, `truncated` (the recording did not seal cleanly) and
`gateway_removed`.

`ca_config.backend` stores all four values, and all four sign. A key service (`aws_kms`,
`azure_keyvault`, `vault`) signs only on a Control Plane configured for it: the write path refuses
an unconfigured one with a `422` and the signer path fails closed on it, both asking one shared
predicate rather than two lists that could drift.

`ca_config.algorithm` and `operator_settings.recording_key_seal_algorithm` admit only what the
platform can use: the three ECDSA curves, of which every backend other than `local` produces only
`ecdsa-p256`, and `ecies_p256`.

`platform_role.permissions` carries a CHECK admitting exactly the platform-permission vocabulary, 21
names listed once in the [API reference](api.md#closed-vocabularies). One separation in that
vocabulary is worth knowing here: `recording:key-manage` is distinct from `settings:write` because
its holder can point future recordings at a key whose private half they control. Unlike the sets above, this one
is not merely mirrored by the application: the CHECK and `PlatformPermissions.ALL` must be identical,
because the seeded `platform-admin` role carries every member and a divergence makes the first-admin
bootstrap violate the constraint at boot. The Control Plane's `MigrationIntegrityIT` asserts that
lockstep.

## Structured selectors and sets

`jsonb` columns: `dp_rule.identity_selector`, `dp_rule.node_label_selector`,
`dp_rule.source_ip_condition`, `jit_policy.target_selector`, `jit_policy.approval_chain`,
`jit_request.target_selector`/`approval_chain`/`approvals`, `access_lock.target_selector`,
`join_token.scope`, `role_binding.scope`, `breakglass_credential.node_selector`,
`breakglass_offline_code.node_selector`, `device_flow.approver_context`, `audit_event.node_labels`,
`audit_event.detail`, and the label maps `node_policy.desired_labels`/`node.resolved_labels`. Each
non-null selector carries `CHECK (jsonb_typeof(col) = 'object')`, or `'array'` for the chains. The
Java type is `com.fasterxml.jackson.databind.JsonNode` via a converter to r2dbc-postgresql's `Json`
wrapper.

The shapes the evaluator enforces:

- `dp_rule.identity_selector`: `{"identities": [..], "groups": [..], "all": <bool>}`. An absent or
  empty selector selects no one.
- `dp_rule.node_label_selector`: `{"<label-key>": <condition>, ...}` where a condition is
  `{"op": "eq"|"glob"|"in"|"regex", "value": "..", "values": [..]}` or an array of conditions. AND
  across keys, OR within a key. `regex` is anchored RE2/J (linear-time, no ReDoS); `null`/`{}`
  matches all nodes; a key the node lacks fails that key.
- `dp_rule.source_ip_condition`: `{"permit_cidrs": [..], "deny_cidrs": [..]}`. A deny-only reducer:
  it applies only if the source is inside `permit_cidrs` (when present) and outside every
  `deny_cidrs`. An unknown source with any restriction present fails closed (suppressed, never
  granted).
- `access_lock.target_selector`: the canonical plural shape (`identities` / `groups` / `node_ids` /
  `principals` / `node_labels` as `"key=value"` / `all`), OR-matched against the singular
  back-compat form (`identity` / `group` / `node_id` / `principal` / `node_label{key,value}`). Any
  facet matching is a match. An empty or uninterpretable target matches, which is a global lockdown,
  because deny wins; ingest validation requires an explicit `all:true` for a fleet-wide lock.
- `role_binding.scope`: `{"node_labels": {..}, "users": [..], "time": {"not_before": "<ISO>",
  "not_after": "<ISO>"}}`. Each present facet must be satisfied (AND); absent is unrestricted;
  `null`/`{}` is an unrestricted binding.
- `jit_request.approvals`: an array of `{approver, level, decision, reason, at}`.

An approval chain is a jsonb array capped at length 3
(`CHECK (jsonb_typeof(approval_chain) = 'array' AND jsonb_array_length(approval_chain) <= 3)`), on
both `jit_policy` and `jit_request`; `jit_request.approvals` is capped at 16 the same way. Length 0
is allowed; a lock still fails closed at chain 0.

Capability sets are `text[]` with a subset CHECK:
`CHECK (capabilities <@ ARRAY['shell','exec','sftp','scp','port_forward_local','port_forward_remote','agent_forward','x11']::text[])`.
A GIN index backs the audit "search by capability" query. `principals`, `allowed_principals` and
`platform_role.permissions` are also `text[]`, the last with its own subset CHECK against the
permission vocabulary.

## Config tables

Operator-authored desired state. Every row carries `origin`, except `policy_epoch`.

| Table | Purpose |
|---|---|
| `config.node_policy` | Desired labels, connector kind, declared host-pin / host-CA trust refs. `name` UNIQUE. |
| `config.dp_rule` | Data-plane grant: identity / node-label / source-IP selectors, principals, `ttl_seconds`, capability set, `allow` \| `deny`. |
| `config.platform_role` | Platform RBAC role: a named set of granular permissions. |
| `config.role_binding` | Binds a subject (user or group) to a `platform_role`, optionally scoped. FK to `platform_role` `ON DELETE CASCADE`; UNIQUE `(role_id, subject_kind, subject)`. |
| `config.ca_config` | Per-CA (user / session / host / mtls) backend + key reference (never private material) + algorithm. A kind may have several rows during a rotation overlap; one is `active`. |
| `config.capability_def` | The requestable-capability catalog; `name` is CHECK-constrained to the capability set. |
| `config.jit_policy` | What is JIT-requestable, its capability ceiling, `max_ttl_seconds`, and the 0-3-level approval chain. |
| `config.breakglass_policy` | A named record each break-glass activation references. It holds no settings: break-glass behaviour (strict recording, mandatory review, both authentication paths) is fixed. |
| `config.service_account` | Machine-consumer definition. Issued credentials are runtime. |
| `config.session_limit_policy` | Per-identity overrides of `max_concurrent_sessions` / `max_session_seconds` / `idle_timeout_seconds`. Cluster defaults live in `operator_settings`. |
| `config.policy_epoch` | Singleton (`singleton boolean UNIQUE CHECK (singleton = true)`) monotonic epoch, reserved: nothing bumps it in 1.0, so it stays `0`. A decision snapshots it into `ssh_session` and `audit_event`. |
| `config.operator_settings` | Singleton cluster settings: KEK reference, `default_ca_backend`, `audit_retention_days` (default 365), `default_worm_mode` (default `governance`), `otp_ttl_seconds` (default 120, CHECK 60-300), the session-limit defaults, the recording fields below, and the self-disabling `bootstrap_admin_subject` / `bootstrap_credential_hash` / `bootstrap_completed` / `bootstrap_completed_at`, which are runtime-managed rather than operator-editable. Its retention and WORM fields only tighten, and `cp_runtime` cannot delete the row ([Invariants](#invariants-triggers-and-constraints)). |

Recording is provisioned through `operator_settings`, and the Control Plane holds only the public
half of the customer key:

- `recording_customer_public_key bytea`: DER SubjectPublicKeyInfo. Nullable; NULL makes
  `BeginRecording` fail closed, because recording is mandatory.
- `recording_key_seal_algorithm text NOT NULL DEFAULT 'ecies_p256'`, the only value its CHECK
  admits. Generate a P-256 keypair; any other key is a `422`.
- `recording_key_ref text`: persisted into `recording_ref.encryption_key_ref`; defaults to
  `customer-recording-key` when unset.
- `recording_retention_days int NOT NULL DEFAULT 365`, floored at 1 by its CHECK.
- `recording_strict_default boolean NOT NULL DEFAULT true`: unused. No code path reads it, recording
  is unconditionally strict and fail-closed, and the operator-settings API does not expose it.

## Runtime tables

Live operational state. No table here carries `origin`.

### Inventory and presence

| Table | Purpose |
|---|---|
| `runtime.node` | Live registration: `name` UNIQUE, snapshot `node_policy_name`, `resolved_labels`, `connector_kind`, `address`, `status` and its `status_reason`/`status_changed_by`/`status_changed_at`. Its `health` and `owning_gateway` columns are deprecated and inert; the API derives both per request. |
| `runtime.node_host_key` | Enrollment-anchored host identity, so inner-leg host verification is never TOFU: a host-CA certificate reference (`source='host_ca'`) or a pinned key with its fingerprint (`source='pinned_key'`). Public material only. The Gateway's inner leg reads it to verify the node it dials. |
| `runtime.presence` | `node_id, owning_gateway, gateway_addr, nonce, nonce_id, last_seen`. Queried before routing. |

Presence is written only through the CP `Presence` gRPC service: the owning Gateway claims and
refreshes ownership via `Presence.Heartbeat` and relinquishes via `Presence.Release`. The owner is
always the authenticated mTLS peer `gateway_id`, never a request field. Single-instance and HA modes
write the same rows, differing only in the signaling transport.

### Identities and enrollment

| Table | Purpose |
|---|---|
| `runtime.agent_identity` | Agent mTLS identity reference, `generation`, `join_method`, `status`, `fingerprint`/`prev_fingerprint`, validity window. One `active` row per node (`uq_agent_identity_active_per_node`). |
| `runtime.gateway_identity` | The Gateway as a first-class lockable principal: `name` UNIQUE, renewable mTLS identity reference, `generation`, `status`, `fingerprint`/`prev_fingerprint`. |
| `runtime.agent_renewal_receipt` | Replay receipt for a completed `RenewAgentIdentity`, UNIQUE `(agent_id, prior_generation, csr_public_key_hash)`, bounded by `expires_at`. |
| `runtime.join_token` | Agent join credential: token hash (never raw, UNIQUE), `scope`, `join_method`, single-use, expiry, `consumed_at`. |
| `runtime.gateway_enrollment_token` | The Gateway equivalent, scoped to one `gateway_name`, single-use, 10-minute default TTL. Hash only. |
| `runtime.service_account_credential` | Issued machine credential: `credential_type`, `secret_hash`/`fingerprint`, `status`, revocation fields, snapshot reference to `config.service_account`. |

`prev_fingerprint` holds the previous generation's SHA-256 certificate fingerprint, so the renew and
sign RPCs can pin the presented client certificate to `{current, previous}` across the renew-ahead
overlap. It is NULL for a freshly-enrolled generation-0 identity.

A generation mismatch is treated as a clone: `agent_identity.status` flips to `locked` and a strict,
no-TTL `access_lock` covering the node is inserted. The renewal receipt keeps a benign retry out of
that path. A lost renew response makes the Agent retry with a generation the Control Plane has
already superseded, which is otherwise indistinguishable from a clone racing the old generation and
costs a permanent outage plus a false alert. The key includes the CSR public key hash, which a real
clone cannot reproduce, so a self-retry replays the already-issued certificate and CA certificate
(public material) while clone detection stays intact for a different key.

### CA key material

`runtime.ca_key_material` is 1:1 with a `ca_config` row (UNIQUE `ca_config_id`), and
`config.ca_config.key_reference` points here as `local:<id>`. `public_key` is always present; the
private half depends on `key_location`. `local_kek` stores it as ciphertext in `wrapped_key` with
`iv` and `kek_reference`, the KEK itself being env-sourced and never in the database. `external`
stores nothing, because the key lives in a key service such as Azure Key Vault; that CA's public key
is resolved from the key service at adoption and persisted, which is what keeps `CaPublicKeyService`,
`CaRotationService.trustedCaKeys` and `LocalCaFactory.publicAuthorizedKey` working unchanged either
way. `ca_certificate` holds the DER X.509 CA certificate for the `mtls` kind and is NULL for SSH
CAs. The key material of a kind's `active` CA cannot be deleted, and a CA is promoted to `active`
only with its key material, so neither a delete nor a promotion leaves a kind's active CA without
its row here ([Invariants](#invariants-triggers-and-constraints)).

`runtime.ca_key_claim` records which CA kind first adopted each CA key (`key:<sha256 of the SPKI>`)
and each key container (`container:<backend>:<id>`, such as a Vault mount), with `ca_kind`,
`ca_config_id` and `claimed_at`. It is write-once and is not deleted with the CA, so a key or mount
retired from one kind can never be adopted for another.

### Sessions, leases and recordings

| Table | Purpose |
|---|---|
| `runtime.ssh_session` | The `session` entity: identity, node, principal, gateway, access model, `started_at`/`ended_at`/`end_reason`, and the decision snapshot. |
| `runtime.session_lease` | Durable per-identity concurrency lease; unreleased leases count live sessions. The enforcement semaphore lives in the application layer. |
| `runtime.recording_ref` | 1:1 with `ssh_session` (UNIQUE `session_id`): `object_key`, `encryption_key_ref`, `hash_chain_head`, `content_digest`, `object_version_id`, `worm_mode`, `retention_until`, `legal_hold`, `legal_hold_reason`, `status`, `format`, and the prune/delete provenance fields (`pruned_at`, `delete_mode`, `deleted_by`). |

`BeginRecording` inserts `object_key`, `encryption_key_ref`, `worm_mode` and `retention_until` with
`status='recording'`. `FinalizeRecording` fills `hash_chain_head`, `content_digest`,
`object_version_id`, `size_bytes` and the terminal `status`
(`finalized` \| `truncated` \| `failed`), a NULL-to-value transition the write-once trigger permits
once.

`object_version_id` exists because Object Lock on a versioned bucket protects one object version, not
the key: a later `PUT` to the same key becomes the version an unversioned `GET` returns, so a
compromised Control Plane (which holds the customer public key and could seal a forgery) or Gateway
could shadow a finalized recording at the same key. Pinning replay and export to the version id the
Gateway actually `PUT` makes the finalized bytes the only ones ever served. A database superuser
rewriting the column is the residual the deferred external Merkle anchor is meant to address.

The upload credential is issued at upload time by a separate `RequestUpload` RPC, not at
`BeginRecording`: a short-lived (default 120 s) single-object presigned PUT to a WORM bucket with
object lock enabled, where the lock mode and retain-until are baked into the signature as
`required_headers` the Gateway must replay verbatim.

The provenance row is never deleted. A retention prune or a governance delete erases the encrypted
object and marks the row (`pruned_at`, `delete_mode`, `deleted_by`), so the trail that a recording
existed and was expired or erased, and by whom, survives. `recording_prunable(cutoff)` returns only
governance-mode, past-retention, non-legal-held, not-already-pruned recordings. Replay and export
return short-lived signed GET URLs to the still-encrypted object; the Control Plane holds only the
customer public key and cannot decrypt.

### Access decisions

| Table | Purpose |
|---|---|
| `runtime.access_lock` | The `lock` entity: `target_selector`, `mode`, `ttl_seconds`/`expires_at`, `reason`, `created_by`. API-only runtime. |
| `runtime.jit_request` | State machine, requester, approval-chain progress, `approvals`, reason, `decided_by`/`decision_reason`, and two clocks (`approval_deadline`, `grant_expires_at`) plus the `policy_max_ttl_seconds` snapshot that stops a mid-flight policy edit from widening a grant. |
| `runtime.breakglass_activation` | Principal, identity, reason, `source_ip`, `target_node_id` snapshot, `credential_ref`, alert reference, review status. |
| `runtime.breakglass_credential` | A registered FIDO2 security-key public key (`sk-ecdsa` or `sk-ssh-ed25519`), keyed by SHA-256 `key_fingerprint` (UNIQUE): the OpenSSH wire pubkey, `sk_application`, `identity`, `allowed_principals`, optional `node_selector` scope, optional `expires_at`, `revoked_at`. No private key at rest. |
| `runtime.breakglass_offline_code` | A pre-issued single-use code: `code_hash` only (UNIQUE), at least 128 bits of entropy, `identity`, `allowed_principals`, optional `node_selector`/`source_cidr`, `expires_at`, atomic single-use via `used`, `revoked_at` for batch invalidation. |

An allow writes the decision snapshot onto `ssh_session` (`access_model`, resolved `principal`,
`capabilities`, `matched_rule_id` and `matched_rule_name`, `policy_epoch`, `grant_expiry`), keyed by
the Gateway-allocated `session_id`. That insert, the allow audit event and the token mints are one
transaction; a deny or a lock mints no token. Every data-plane and platform decision is recorded to
`audit_event`.

JIT and break-glass reach the wire through the same path. A JIT grant is a time-boxed synthetic
allow, so deny-overrides and the lock still apply; break-glass raises an activation and an alert
before the decision, and the allow is then evaluated subject to the lock. `DecisionContext.access_model`
is signed and emitted only when non-standing. A JIT revoke or a break-glass abort is expressed as a
lock, so there is no separate revocation entity. The
decision-context signer is a fresh ECDSA P-256 keypair minted in memory once per boot and certified
as a `CONTEXT_SIGNER` leaf from the internal mTLS CA, so no table holds it.

### Authentication state

| Table | Purpose |
|---|---|
| `runtime.pin` | AuthN-shortcut pin: pubkey `fingerprint`, `identity`, `source_cidr`, `principals`, expiry, `revoked_at`. UNIQUE `(fingerprint, identity)`. |
| `runtime.otp` | Single-use OTP: `otp_hash` only (UNIQUE, never the raw OTP), `identity`, `allowed_principals`, `source_cidr`, expiry, `used`. |
| `runtime.oidc_login` | Auth-code + PKCE relying-party state, one row per browser login, single-use (`consumed_at`). Stores only the SHA-256 of the opaque `state` (`state_hash` UNIQUE); the PKCE `code_verifier` and OIDC `nonce` are never stored, only derived server-side and recomputed at the callback. `purpose='device'` links the `device_flow` a login approves. |
| `runtime.device_flow` | RFC 8628 state: `device_code_hash`/`user_code_hash`, `connection_binding` as the 1:1 anti-phishing binding, and `approver_source_ip`/`approver_context`/`source_context_match` correlating the approving browser's source context with the SSH source IP. |
| `runtime.consumed_assertion` | Single-use guard for a `private_key_jwt` client-assertion `jti` (hash only, and the primary key), carrying the assertion's own `not_after`. `INSERT ... ON CONFLICT (jti_hash) DO NOTHING`; a periodic prune drops rows past `not_after`. |
| `runtime.auth_rate_limit` | Durable fixed-window counters keyed by an opaque `bucket`, for example `otp:verify:<ip>` or `token:<clientId>`. One atomic upsert per event (`ON CONFLICT (bucket) DO UPDATE`). |

A device-flow source mismatch is flagged and audited, and denies only when
`sessionlayer.oidc.device.enforce-source-match` is on (default off).

### Single-use authority tokens

| Table | Bound to | Authorizes |
|---|---|---|
| `runtime.session_signing_token` | `{gateway_id, session_id, node_id, principal, capabilities, exp}`, default 120 s TTL | Exactly one `SignSessionCertificate`. `capabilities` is CHECK-constrained to the SSH capability set and `source_address` is IP/CIDR-validated. |
| `runtime.recording_token` | `{gateway_id, session_id, node_id, principal, exp}` | Exactly one `Recording.BeginRecording`. |
| `runtime.breakglass_token` | `{gateway_id, identity, node_id, source_address, exp}` plus the carried `allowed_principals` | Exactly one `Authorize`, after a successful break-glass resolve. |

These three store a hash only, are consumed by an UPDATE under the `@Version` optimistic lock, and
have DELETE revoked from `cp_runtime`: a consumed row is marked, never erased.

`runtime.pin_token` is the single-use authority for an automatic pin (FR-AUTH-10). A successful
`ResolveOtp`, or a `PollDeviceFlow` that reports `APPROVED`, mints one bound to
`{gateway_id, identity, source_address, expires_at}`, and it lives 60 seconds. It too stores only
`token_hash` (UNIQUE), but it works the other way round: the first `Authorize` that presents it
consumes it with a DELETE, so a replay finds nothing, and it has no UPDATE.
`runtime.breakglass_offline_code` and `runtime.gateway_enrollment_token` are the same shape and carry
the same revocation. `runtime.breakglass_credential` keeps DELETE, because an administrator may
remove a registration outright rather than only soft-revoking it with `revoked_at`.

### Idempotency and audit

| Table | Purpose |
|---|---|
| `runtime.idempotency_key` | The recorded response for one `Idempotency-Key`, UNIQUE `(principal, method, path, idempotency_key)`, with the `request_fingerprint` that detects a reused key on a different body. Bounded by `expires_at` and swept periodically. |
| `runtime.audit_event` | Actor, subject, action, outcome, UTC `occurred_at`, correlation id, and `detail` including config before/after. Append-only, zero FKs, range-partitioned. |

### Node lifecycle in the schema

Node state changes are `status` transitions plus a lock, never a row delete:

- `AuthorizeRequest.node_name` resolves to `runtime.node.id` via `NodeRepository.findByName`,
  server-side and authoritative; a client-supplied `node_id` is ignored when a name is present.
- Enroll (agentless) inserts `runtime.node` with `connector_kind='agentless'` and `status='active'`,
  or `'pending'` when approval is on, plus a `runtime.node_host_key` row with `source='host_ca'` or
  `source='pinned_key'`. Never TOFU.
- Quarantine flips `node.status='quarantined'` and inserts a node-targeting `access_lock` (strict,
  `{"node_ids":[...]}`). Release deletes the lock and flips the status back.
- Remove flips `node.status='removed'`, a soft delete that preserves history through the
  `ON DELETE SET NULL` FKs, and for an agent node revokes the credential by flipping
  `agent_identity.status` off `active` and adding a covering lock.

### Derived, not stored: node health and owner

`runtime.node.health` and `runtime.node.owning_gateway` are columns that nothing reads and nothing
writes. A new row takes the column default and the value never changes afterwards. Read either
directly and you get that default, not an answer. Both values are computed per request from the
tables that carry the state:

| Value | Derived from |
|---|---|
| `health` | `runtime.node_host_key` first: no anchor is `unhealthy`, because the Gateway never TOFUs and aborts every session to such a node. Otherwise `runtime.presence`, for an agent node: `healthy` on a fresh claim, `unreachable` once it goes stale, `unknown` when no Gateway has ever claimed it. An agentless node is always `unknown`. |
| `owningGateway` | `runtime.presence.owning_gateway`, and only while that claim is fresh by the HA staleness window, which is the rule connect-time routing already applies, so the two cannot disagree. |

The columns are retained rather than dropped because the schema expands before it contracts and the
previous release's binary still selects them ([Upgrades](../operations/upgrades.md)). Both catalog
comments say so, so `\d+ runtime.node` in `psql` does not assert a liveness story the code does not
implement. [Nodes](../admin-guides/nodes.md) has the operator-facing meaning of each health value.

## Snapshot instead of foreign key

Within one class, FKs are real: `recording_ref.session_id -> ssh_session` (1:1),
`presence.node_id -> node`, `agent_identity.node_id -> node`, `node_host_key.node_id -> node`,
`agent_renewal_receipt.agent_id -> agent_identity`, `oidc_login.device_flow_id -> device_flow`,
`role_binding.role_id -> platform_role`.

Across runtime-to-config there is never a hard FK: the runtime row stores a snapshot of what was
decided instead. `ssh_session` and `jit_request` copy the decision inputs and outputs onto the row:
`matched_rule_id uuid`, a plain uuid with no FK, plus the resolved `principal`, `capabilities`,
`access_model`, `policy_epoch` and `grant_expiry`. Every snapshot reference also stores the
human-readable name alongside the id, so a garbage-collected config row still leaves legible history:
`ssh_session.matched_rule_name`, `jit_request.jit_policy_name`,
`breakglass_activation.breakglass_policy_name`, `node.node_policy_name`,
`service_account_credential.service_account_name`, and the `node_name`/`gateway_name` snapshots.

`audit_event` has zero FKs. All its references (`correlation_id`, `session_id`, `subject`, `node_id`,
`node_labels`) are plain values or snapshots, so no garbage collection anywhere can orphan, block or
alter an audit row. `node_labels` is a jsonb label snapshot, so search-by-label still works after a
node is relabeled or removed.

Runtime-to-runtime FKs that could otherwise block history retention use `ON DELETE SET NULL`:
`ssh_session.node_id`, `ssh_session.gateway_id`, `ssh_session.jit_request_id`,
`ssh_session.breakglass_activation_id`, `session_lease.session_id`, `join_token.node_id` and
`jit_request.target_node_id`. The one exception is `recording_ref.session_id`, which is
`ON DELETE RESTRICT`: a session prune must never cascade-erase a recording's object key,
encryption-key reference or hash-chain head, so a retention pruner has to be recording-aware.

## Audit partitioning and retention

`runtime.audit_event` is `PARTITION BY RANGE (occurred_at)` with composite primary key
`(id, occurred_at)`, because Postgres requires the partition key in every unique constraint;
`uq_audit_seq` is correspondingly `UNIQUE (seq, occurred_at)`. Monthly partitions are named
`audit_event_YYYYMM`. A `DEFAULT` partition, `runtime.audit_event_default`, guarantees an insert
never fails for a missing range; it is a partition rather than a table in its own right, retention
never drops it, and create-ahead is what keeps it empty.

Three `SECURITY DEFINER` functions manage the set. The restricted role can call the two that create
partitions without DDL rights; only the owner can call the prune:

| Function | Does |
|---|---|
| `audit_ensure_partition(date)` | Creates one monthly partition if it is absent (idempotent) and locks it to INSERT/SELECT for `cp_runtime`. |
| `audit_ensure_partitions(date, int)` | Creates ahead from a month, capped at 60 months so a caller cannot spam-create partitions into a catalog-bloat DoS. |
| `audit_prune_before(timestamptz)` | DETACHes and DROPs whole partitions entirely older than the cutoff, never a per-row DELETE. Refuses a cutoff inside `operator_settings.audit_retention_days`, and refuses while the `DEFAULT` partition holds a row older than the cutoff. When it drops any partition, it appends a chained `audit.prune` row under the chain lock, naming the oldest row left (`boundary_seq`, `boundary_prev_hash`, `boundary_record_hash`). Returns the dropped names. Not executable by `cp_runtime`. |

Install creates ahead rather than shipping a frozen list, because partition bounds are relative to
the install date: 19 monthly partitions starting six months before the install month, which covers
back-dated events and gives the scheduled job headroom. The retention window is
`operator_settings.audit_retention_days`, default 365.

The R2DBC entity keeps a single logical `@Id id`, globally unique by UUIDv7; the composite key is
purely a partitioning concern.

`audit_event.seq bigint GENERATED ALWAYS AS IDENTITY` is a database-assigned monotonic ordinal,
because UUIDv7 is time-ordered but not a gapless total order: `seq` gives a single well-defined
predecessor and makes gaps and forks detectable. It is database-only, not mapped by the ORM.

The row chain is `record_hash = SHA-256(prev_hash || canonical(event))`, where `prev_hash` is the
previous row's `record_hash` in `seq` order, with a fixed `GENESIS` value for the first row. Both
columns are `NOT NULL` and CHECKed as 64 lowercase hex digits, so no row sits outside the chain. Each
write serializes on a transaction-scoped advisory lock (`pg_advisory_xact_lock`) inside the audit
transaction, and the partial index `idx_audit_chain_head` on `(seq DESC) WHERE record_hash IS NOT
NULL` keeps the chain-head read O(1). `recording_ref.hash_chain_head` is the equivalent head for a
recording's own chain.

## The cp_runtime role

`cp_runtime` is a non-owner, non-superuser role
(`NOSUPERUSER NOCREATEDB NOCREATEROLE NOBYPASSRLS`), created with its password from the Flyway
placeholder `${cpRuntimePassword}`. R2DBC connects as `cp_runtime`; Flyway migrates as the owner.

| Grant | Scope |
|---|---|
| `USAGE` | schemas `config` and `runtime` |
| `SELECT, INSERT, UPDATE, DELETE` | every `config` table but `operator_settings`, and every `runtime` table not listed below |
| `SELECT, INSERT, UPDATE` | `config.operator_settings`; `session_signing_token`, `recording_token`, `breakglass_token`, `breakglass_offline_code`, `gateway_enrollment_token` |
| `SELECT, INSERT, DELETE` | `runtime.pin_token` |
| `SELECT, INSERT` | `runtime.audit_event` (parent and every partition), `runtime.ca_key_material` and `runtime.ca_key_claim` |
| `SELECT, USAGE` | sequence `runtime.audit_event_seq_seq` |
| `EXECUTE` | `audit_ensure_partition`, `audit_ensure_partitions`, `is_ip_or_cidr`, `recording_prunable` |
| `SELECT` | `public.flyway_schema_history`, when it exists |

There is no CREATE, no ownership, no ALTER, no DROP and no DISABLE TRIGGER. Five withholdings are
load-bearing:

- No DELETE on the single-use token tables. A row is consumed by UPDATE only, so a consumed token
  cannot be made to look unused. `runtime.pin_token` works the other way round, with no UPDATE: an
  auto-pin token is consumed by a DELETE on the first Authorize that presents it, so a replay finds
  nothing.
- No UPDATE or DELETE on `runtime.ca_key_material`. Key material is written once and never rewritten
  by the application.
- No UPDATE or DELETE on `runtime.ca_key_claim`. A claim records which CA kind first adopted a key or
  a key container, and outlives the CA, so a key retired from one kind can never be adopted for
  another.
- No EXECUTE on `audit_prune_before`. Dropping audit partitions stays an owner-level action outside
  the application's reach.
- No DELETE on `config.operator_settings`. The application never deletes the singleton, and without
  this a delete followed by an insert would get round the retention ratchet below.

`ALTER DEFAULT PRIVILEGES IN SCHEMA config|runtime` auto-grants CRUD on future owner-created tables,
so a new mutable table needs no explicit `GRANT`. Function execution is closed the other way, with
`ALTER DEFAULT PRIVILEGES REVOKE EXECUTE ON FUNCTIONS FROM PUBLIC` set schema-less and ahead of every
`CREATE FUNCTION`: the schema-scoped form is merged on top of the built-in default, which for
functions always includes `PUBLIC EXECUTE`, and so silently does nothing.

## Invariants: triggers and constraints

| Trigger | Fires | Enforces |
|---|---|---|
| `audit_event_no_update_delete` (`runtime.audit_event_immutable()`) | `runtime.audit_event`, BEFORE DELETE OR UPDATE, per row | Raises: the table is append-only. |
| `audit_event_no_truncate` (same function) | `runtime.audit_event`, BEFORE TRUNCATE, per statement | Raises: the table is append-only. |
| `audit_event_prune_guard` (`runtime.audit_event_prune_guard()`) | `runtime.audit_event`, BEFORE INSERT, per row | Refuses an `audit.prune` row unless `current_user` is the table owner, which `audit_prune_before` runs as. The runtime role cannot forge a prune record to explain a cut. |
| `operator_settings_retention_ratchet` (`config.operator_settings_retention_ratchet()`) | `config.operator_settings`, BEFORE INSERT OR UPDATE, per row | Unless `current_user` is the table owner: refuses a lower `audit_retention_days` or `recording_retention_days`, and a `default_worm_mode` moved back from `compliance`; an inserted row may not start below 365 days of either retention. The settings only tighten. |
| `agent_identity_generation_monotonic`, `gateway_identity_generation_monotonic` (`runtime.enforce_generation_monotonic()`) | BEFORE UPDATE, per row | `generation` must not decrease. |
| `presence_nonce_monotonic` (`runtime.enforce_presence_nonce_monotonic()`) | `runtime.presence`, BEFORE UPDATE, per row | The ownership fencing nonce must not decrease. |
| `policy_epoch_monotonic` (`config.enforce_policy_epoch_monotonic()`) | `config.policy_epoch`, BEFORE UPDATE, per row | The epoch must not decrease. |
| `recording_ref_write_once` (`runtime.enforce_recording_ref_write_once()`) | BEFORE UPDATE, per row | `session_id`, `object_key` and `encryption_key_ref` never change; `hash_chain_head`, `content_digest` and `object_version_id` are immutable once non-NULL. `worm_mode` and `size_bytes` stay mutable. |
| `ca_key_material_write_once` (`runtime.enforce_ca_key_material_write_once()`) | BEFORE UPDATE, per row | `ca_config_id`, `wrapped_key`, `iv`, `public_key`, `ca_certificate` and `key_location` never change. |
| `ca_key_claim_no_update_delete` (`runtime.ca_key_claim_immutable()`) | `runtime.ca_key_claim`, BEFORE DELETE OR UPDATE, per row | Raises: the table is write-once. |
| `ca_key_claim_no_truncate` (same function) | `runtime.ca_key_claim`, BEFORE TRUNCATE, per statement | Raises: the table is write-once. |
| `ca_config_keep_active` (`config.ca_config_keep_active()`) | `config.ca_config`, BEFORE DELETE, per row | Refuses deleting the `active` CA row of a kind, so a kind always keeps a signer, whatever the caller checked first. |
| `ca_config_no_truncate` (`config.ca_config_no_truncate()`) | `config.ca_config`, BEFORE TRUNCATE, per statement | Raises: TRUNCATE fires no row trigger, so it would skip `ca_config_keep_active`. |
| `ca_config_active_has_key` (`config.ca_config_active_has_key()`) | `config.ca_config`, BEFORE UPDATE, per row | Refuses moving a row to `active` (a promotion) while the CA has no `runtime.ca_key_material` row, with `foreign_key_violation` (`23503`). A row inserted as `active`, at a first start or as a kind's first CA, is not a promotion and is not checked. |
| `ca_key_material_keep_active` (`runtime.ca_key_material_keep_active()`) | `runtime.ca_key_material`, BEFORE DELETE, per row | Refuses deleting the key material of a CA whose `config.ca_config` row is `active`, with `restrict_violation` (`23001`). It reads that row by id `FOR SHARE`, so a delete racing an uncommitted promotion of the same CA waits for it and is then refused. The key of an `incoming`, `outgoing` or `expired` CA, or of a deleted one, stays deletable. |
| `ca_key_material_no_truncate` (same function) | `runtime.ca_key_material`, BEFORE TRUNCATE, per statement | Raises: TRUNCATE fires no row trigger, so it would skip the delete check. |

The append-only trigger stops the honest, ORM and normal-DML paths. It does not stop a role that owns
the table or is a superuser, which is what the `cp_runtime` grants close: INSERT and SELECT only,
with no DISABLE TRIGGER.

`cp_runtime` holds neither DELETE on `runtime.ca_key_material` nor TRUNCATE on any table, so the
delete and TRUNCATE guards from `V2__ca_key_material_keep_active.sql` bind the owner role. They stop
an owner-role session's ordinary DML from leaving a kind's active CA without its key: in that state
the kind's signing fails closed, and for the `mtls` kind the Control Plane does not start again.
`ca_config_active_has_key` binds both roles, and the API answers its refusal as a `409` on the
promote.

An owner can still disable a trigger, so these guards stop mistakes, not the owner. To remove a
kind's active CA by hand, retire it first in the same transaction, as
[Disaster recovery](../operations/disaster-recovery.md) does for the internal mTLS CA.

The prune guard and the retention ratchet compare `current_user` with the table's owner, so they bind
`cp_runtime` and leave the owner free. Weakening retention or the WORM mode stays a database-owner
operation, as pruning audit partitions already is.

The generation counter has two guards, the `@Version` optimistic lock in the application and the
trigger in the database. The trigger's guard is per row, so a fresh active identity for a
re-provisioned node legally restarts a new lineage at 0. `presence.nonce`, the anti-stale-ownership
fencing token, gets the identical treatment, so a stale or duplicated Gateway cannot re-claim a node
with a lower nonce.

Cross-column CHECKs carry the shapes a single column cannot express:

| Constraint | Table | Shape |
|---|---|---|
| `dp_rule_allow_requires_ttl` | `config.dp_rule` | An `allow` must carry `ttl_seconds`, which bounds the grant; a `deny` grants nothing and so has none. There is no default, because an unbounded grant is never inferred from an omitted value. |
| `node_agentless_requires_address` | `runtime.node` | An `agentless` node must have an `address`. An `agent` node dials out and needs none. |
| `node_host_key_pinned_requires_key_and_fingerprint` | `runtime.node_host_key` | A `pinned_key` anchor must carry both the OpenSSH line and its fingerprint. |
| `node_host_key_host_ca_requires_material` | `runtime.node_host_key` | A `host_ca` anchor must carry a certificate reference or a public key. |
| `ca_key_material_key_location_shape_check` | `runtime.ca_key_material` | `local_kek` requires `wrapped_key`, `iv` and `kek_reference` together, a 12-byte IV, a non-empty ciphertext and no PEM header inside it; `external` requires all three NULL. One table-level CHECK, so the three columns cannot be set into an inconsistent combination. |
| `agent_identity_validity_ordered`, `gateway_identity_validity_ordered`, `sac_validity_ordered` | identity and credential tables | `not_after > issued_at` whenever both are set. |
| `recording_ref_content_digest_check` | `runtime.recording_ref` | `content_digest` matches `^sha256:[0-9a-f]{64}$`. |

## Secrets at rest

No raw secret is ever stored:

| Secret | What is stored |
|---|---|
| join token, Gateway enrollment token, OTP, break-glass offline code, session-signing / recording / break-glass token | a hash (`token_hash`, `otp_hash`, `code_hash`) |
| device and user codes | `device_flow.device_code_hash` / `user_code_hash` |
| OIDC auth-code `state` | `oidc_login.state_hash`; the PKCE verifier and OIDC nonce are never stored |
| machine `client_secret`, `private_key_jwt` public key | `service_account_credential.secret_hash` (SHA-256, or base64 DER for the public key) |
| an mTLS credential | the certificate SHA-256 fingerprint |
| the printed-once bootstrap credential | `operator_settings.bootstrap_credential_hash` |
| a node's host key | `pin.fingerprint`, `node_host_key.public_key`/`fingerprint`: public material |
| CA private keys | `ca_key_material.wrapped_key` ciphertext, or nothing at all for an external key service |
| every key reference | `ca_config.key_reference`, `recording_ref.encryption_key_ref`, `agent_identity.mtls_identity_ref`, `gateway_identity.mtls_identity_ref`, `node_policy.host_pin_ref`/`host_ca_ref`: references, never key material |

Two enforcement layers back this. A structural test asserts via `information_schema` that no
`token`/`otp`/`secret`/`private_key` column exists on those tables, and a content guard
`CHECK (col NOT LIKE '%PRIVATE KEY%' ...)` on the reference columns rejects a PEM private key
mistakenly written into a reference column. An issued service-account `client_secret` is a runtime
credential, a hash in `service_account_credential`, never stored in the config definition.

## Indexes

| Index | Serves |
|---|---|
| `idx_presence_owning_gateway` | Presence routing: which nodes a Gateway owns. |
| `idx_session_live` (`ssh_session (node_id) WHERE ended_at IS NULL`) | Live sessions on a node. |
| `ix_ssh_session_active_identity` (`ssh_session (identity) WHERE ended_at IS NULL`) | The config API's `activeOnly` session listing by identity, which `idx_session_live` cannot serve because it is keyed on `node_id`. |
| `idx_session_lease_live` (`session_lease (identity) WHERE released_at IS NULL`) | Counting an identity's live leases against its concurrency limit. |
| `idx_jit_request_usable` (`(requester, target_node_id, principal, grant_expires_at) WHERE state IN ('APPROVED','ACTIVE')`) | `JitRequestRepository.findUsableGrant`. Authorize looks up a usable JIT grant on every connect, not only when standing access fails, so it needs a point lookup rather than a per-requester scan. |
| `idx_audit_actor`, `idx_audit_subject`, `idx_audit_session`, `idx_audit_correlation`, `idx_audit_node`, `idx_audit_source_ip`, `idx_audit_occurred_at`, `idx_audit_access_model` | The audit search dimensions. |
| `idx_audit_capabilities`, `idx_audit_node_labels` (GIN) | Audit search by capability and by node label. |
| `idx_audit_chain_head`, `uq_audit_seq` | The O(1) chain-head read, and the ordinal's uniqueness under partitioning. |
| `uq_agent_identity_active_per_node` | One `active` credential per node. |
| `uq_ca_config_active_per_kind` | One `active` CA per kind. |
| `uq_ca_config_incoming_per_kind` | At most one `incoming` CA per kind, closing the race where two concurrent `beginRotation` calls strand a never-expiring key in the trusted set. |
| `uq_sac_active_secret_hash` | One active service-account credential per secret hash. |
| `uq_node_host_key_host_ca_cert` | One `host_ca` anchor per node per certificate. |
| `idx_join_token_expires`, `idx_otp_expires`, `idx_oidc_login_expires`, `idx_device_flow_expires`, `idx_lock_expires_at`, `idx_consumed_assertion_not_after`, `idempotency_key_expires_idx`, `agent_renewal_receipt_expires_idx` | The periodic expiry sweeps, partial on the unconsumed rows where that is expressible. |
| `idx_recording_retention` (`recording_ref (retention_until) WHERE legal_hold = false`) | The retention pruner. |
| One per FK column (`idx_agent_identity_node`, `idx_session_node`, `idx_session_gateway`, and the rest) | A parent delete or a join, without a sequential scan. |
| One per common filter column (`idx_node_status`, `idx_pin_identity`, `idx_jit_request_requester`\|`state`\|`target`, `idx_session_identity`\|`access_model`\|`started_at`, the `identity` indexes on the break-glass credential stores, and a `gateway_id` index on each token table) | Listing and filtering by that column. |

## Schema changes

The schema ships as one generated Flyway baseline. It was produced by migrating a Postgres 17 cluster,
dumping it, and diffing the result back against that cluster until schema, privileges, comments and
data were identical. Regenerate it the same way rather than editing it by hand.

A change to the live schema is a new forward-only file, one concern per file; an applied file is never
edited, only superseded. A CHECK is widened and never narrowed, because a narrowing change would fail
at startup on exactly the deployment that already holds the old value. Columns expand before they
contract, so a deprecated column stays until the previous release's binary no longer selects it
([Upgrades](../operations/upgrades.md)). An index on a populated table needs
`CREATE INDEX CONCURRENTLY`, with Flyway's transactional execution disabled for that file. No
`CREATE EXTENSION` is used anywhere: UUIDs are application-side, and `<@`, `jsonb`, GIN and `IDENTITY`
are built in.

## Next

- [API](api.md)
- [Control Plane configuration](config-control-plane.md)
- [Audit events](audit-events.md)
- [Certificate authorities](../admin-guides/certificate-authorities.md)
