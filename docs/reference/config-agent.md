# Agent configuration

The Agent is configured entirely on the command line: flags and a few environment variables, no
config file. This page lists every flag per subcommand with its default, derived from the Agent's
CLI definitions. This page restates them by hand; nothing compares the two.

The binary is `sessionlayer-agent` with three subcommands: `run` (join the platform and maintain the
identity), `verify` (check a release binary's signature and provenance), and `update` (verify a
candidate and atomically install it). Invoked with no subcommand it prints a ready banner and exits;
the banner is INTERNAL and can change in any release.

## Compatibility classes

The Class column says what 1.0 promises for each flag:

| Class | Promise |
|---|---|
| FROZEN | The name, type and default stay compatible until 2.0. A flag is removed only after a deprecation cycle. |
| EXPERIMENTAL | Ships, but can change or go in any minor release. |
| INTERNAL | Not part of the public surface: it can change or go in any release. |
| DEPRECATED | Still accepted, so existing command lines keep working, and removed in 2.0. |

`run` and `verify` and their flags, and the exit codes below, are FROZEN. `update` and its flags are
EXPERIMENTAL.

> **Note:** `sessionlayer-agent run` refuses to start as root, and the check runs before any
> credential work: a root Agent could read the node's host key and impersonate the node. Run it
> as a dedicated unprivileged user.

## Global flags

| Flag | Type | Default | Class | Effect |
|---|---|---|---|---|
| `--version-json` | switch | off | FROZEN | Print the version descriptor as JSON, in the shape of the Control Plane's `GET /v1/version` body, and exit. |
| `--log` | string | unset | FROZEN | Tracing filter (for example `debug`, `sessionlayer_agent=trace`). Overrides `RUST_LOG`. |

## `run`

Joins the platform, maintains the renewable mTLS identity, and (with Gateway endpoints configured)
holds the outbound control channels that make the node reachable.

### Identity and join

| Flag | Type | Default | Class | Effect |
|---|---|---|---|---|
| `--node-name` | string | required | FROZEN | The stable node identity this Agent joins as. |
| `--join-method` | `token` \| `oidc` \| `mtls` | `token` | FROZEN | How the Agent bootstraps. See [Install the Agent](../installation/agent.md). |
| `--join-token` | string (secret) | none | DEPRECATED | Deprecated, removed in 2.0. Token/OIDC join: the credential inline, where the process table and shell history show it. Logs a warning at startup. Use `--join-token-file`. |
| `--join-token-file` | path | none | FROZEN | Token/OIDC join: a file holding the credential. |
| `--operator-cert-file` | path | none | FROZEN | mTLS join: the operator certificate (PEM). Required with `--join-method mtls`. |
| `--operator-key-file` | path | none | FROZEN | mTLS join: the operator ECDSA P-256 key (PKCS#8 PEM). |
| `--cp-endpoint` | URL | `https://127.0.0.1:9443` | FROZEN | The Control Plane mTLS gRPC endpoint. |
| `--cp-server-name` | string | `controlplane` | FROZEN | The server name the Control Plane certificate must carry (SNI + SAN). |
| `--bootstrap-ca-file` | path | required | FROZEN | Operator-pinned Control Plane bootstrap trust anchor (PEM), never trust-on-first-use. |
| `--data-dir` | path | `/var/lib/sessionlayer-agent` | FROZEN | Credential directory with a single-writer lock. |
| `--connect-timeout-secs` | int (s) | `10` | FROZEN | Connect timeout to the Control Plane. |
| `--rpc-timeout-secs` | int (s) | `30` | FROZEN | Per-RPC timeout. |

### Gateway connectivity

Omit `--gateway-endpoint` to run identity-only (enroll and renew, no data path).

| Flag | Type | Default | Class | Effect |
|---|---|---|---|---|
| `--gateway-endpoint` | `wss://` URL, repeatable | none | FROZEN | Gateway to dial out to. Must name the same endpoint as that Gateway's `ssh.agent.advertise_url`. An HA Agent holds two or more control channels to failure-domain-diverse Gateways. Requires `--gateway-server-name`. |
| `--gateway-failure-domain` | string, positional-zip | endpoint host | FROZEN | Failure-domain label (rack/AZ) for the corresponding endpoint: one per endpoint, exactly one for all, or none. Two channels must span at least two domains. |
| `--gateway-server-name` | string, positional-zip | required with `--gateway-endpoint` | FROZEN | The name the Gateway enrolled under, which its serverAuth certificate carries: one per endpoint, or exactly one for all. There is no default, and the endpoint's host is not used: the certificate carries the enrolled name, not the hostname. |
| `--min-control-channels` | int | `1` | FROZEN | Warn when live control channels drop below this. Single-instance keeps `1`; HA operators set 2+. |
| `--splice-addr` | `host:port` | `127.0.0.1:22` | FROZEN | The node-local address a dial-back is spliced to. Must be loopback. The Agent refuses to start otherwise. |
| `--max-concurrent-splices` | int | `32` | FROZEN | Cap on simultaneous spliced sessions across all control channels. |
| `--drain-deadline-secs` | int (s) | `30` | FROZEN | How long live sessions may drain after the Agent stops taking new work. |

### Mode and hardening

| Flag | Type | Default | Class | Effect |
|---|---|---|---|---|
| `--once` | switch | off | FROZEN | Enroll or renew once and exit: no renew loop, no control channel. Used by CI and provisioning checks. |
| `--require-full-landlock` | switch | off | FROZEN | Abort startup unless Landlock (filesystem + network egress) is fully enforced. Default accepts a documented degrade on kernels lacking it (network ABI needs Linux ≥ 6.7). |
| `--verify-self` | switch | off | FROZEN | Verify this binary's Sigstore signature, SLSA provenance, and release identity at startup, and refuse to run on failure (exit `1`). Requires the three `--self-*` paths. |
| `--self-blob-bundle` | path | none | FROZEN | The cosign blob-signature bundle for this binary. |
| `--self-provenance` | path | none | FROZEN | The SLSA provenance bundle for this binary. |
| `--self-trusted-root` | path | none | FROZEN | The pinned Sigstore `trusted_root.json`. |

## `verify`

Verifies a binary offline against the pinned Sigstore trust root: signature, SLSA provenance, and
release identity. Exit `0` if it would be trusted to run or install; exit `2` on any failure. On
success it prints one line, `VERIFIED sha256:<digest> identity=<identity>`. See
[Supply chain](../security/supply-chain.md).

| Flag | Type | Default | Class | Effect |
|---|---|---|---|---|
| `--binary` | path | required | FROZEN | The candidate binary to verify. |
| `--blob-bundle` | path | required | FROZEN | The cosign blob-signature Sigstore bundle. |
| `--provenance` | path | required | FROZEN | The SLSA provenance attestation bundle. |
| `--trusted-root` | path | required | FROZEN | The pinned Sigstore trusted root (operator-supplied). |
| `--expect-source-repo` | string | `https://github.com/SessionLayer/Agent` | FROZEN | Override the trusted source repository. |
| `--expect-workflow-ref-prefix` | string | the pinned `…/Agent/.github/workflows/release.yml@refs/tags/v` prefix | FROZEN | Override the trusted workflow-ref SAN prefix. |
| `--expect-oidc-issuer` | string | `https://token.actions.githubusercontent.com` | FROZEN | Override the trusted OIDC issuer. |
| `--no-require-ct` | switch | off | FROZEN | Accept a signing certificate without certificate-transparency proof, for a private Sigstore that runs no CT log. Accepted only together with an `--expect-*` flag. Logs a warning and appends `ct=not-required` to the `VERIFIED` line. |

> **Note:** overriding an `--expect-*` value targets a custom Sigstore identity and keeps the
> certificate-transparency requirement. Only `--no-require-ct` relaxes it, and only for an
> `--expect-*` identity: the pinned production identity always requires CT.

## `update`

Verifies a downloaded candidate exactly like `verify` and, only if it passes, atomically installs
it. An unverified binary is never written into place; by default a candidate older than or equal to
the running version is refused (anti-rollback).

| Flag | Type | Default | Class | Effect |
|---|---|---|---|---|
| `--candidate` | path | required | EXPERIMENTAL | The downloaded candidate binary. |
| `--blob-bundle` | path | required | EXPERIMENTAL | The cosign blob-signature bundle for the candidate. |
| `--provenance` | path | required | EXPERIMENTAL | The SLSA provenance bundle for the candidate. |
| `--trusted-root` | path | required | EXPERIMENTAL | The pinned Sigstore trusted root. |
| `--install-to` | path | required | EXPERIMENTAL | Where the verified binary is atomically installed. |
| `--current-version` | string | the running Agent's version | EXPERIMENTAL | Anti-rollback floor; a candidate must be newer than or equal to it. |
| `--allow-downgrade` | switch | off | EXPERIMENTAL | Permit installing an older or equal signed release (disables anti-rollback). |

## Exit codes

The process exit status is the Agent's primary health signal. Wire your orchestrator to alert on
the non-zero codes rather than blindly restarting. `sessionlayer-agent --help` prints the same list.

| Exit code | Meaning | What to do |
|---|---|---|
| `0` | `run` stopped cleanly or `--once` completed; `verify` printed `VERIFIED`; `update` installed. | Nothing. |
| `1` | Any other failure: bad configuration, an unreadable file, a transient Control Plane error, or `run --verify-self` refusing this binary. | Fix the cause; retrying is then safe. |
| `2` | `verify`/`update` refused the binary: it could not be proven a signed SessionLayer release. A usage error (an unknown, missing or malformed flag) also exits `2`. Either way nothing was verified or installed. | Do not run or install the binary; check the bundles, the trust root and the flags. |
| `3` | `run`: generation mismatch. The Control Plane has locked this identity as a possible clone, either because the Agent saw the generation fork or because the Control Plane refused the renewal as a generation mismatch. | Treat as a security event. Do not restart into it. See the [Agent runbook](../operations/agent-runbook.md). |
| `4` | `run`: the Control Plane refused this identity and it needs repair (for example locked, an unknown or rotated certificate, or a stale generation). | Re-provision: clear the data dir and re-join with a fresh join token. Do not restart into it. |

An orchestrator restart policy that treats `3` and `4` like a crash produces a visible crash loop by
design: the Agent will not silently re-join over a security stop. The exit codes are FROZEN.

## Signals

| Signal | Effect |
|---|---|
| `SIGTERM`, `SIGINT` | Stop taking new work, drain live sessions for up to `--drain-deadline-secs`, and exit. |
| `SIGHUP` | Renew the mTLS identity now instead of at its next scheduled renewal. It reloads nothing else. |

## Environment

| Variable | Class | Effect |
|---|---|---|
| `RUST_LOG` | not promised | Tracing filter (default `info`); `--log` wins over it. |
| `OTEL_EXPORTER_OTLP_ENDPOINT` | not promised | Enables the OTLP trace exporter (unset ⇒ off). See [Metrics](metrics.md). |
| `OTEL_SERVICE_NAME` | not promised | Overrides the reported service name (default `sessionlayer-agent`). |

The tracing and OpenTelemetry libraries read these variables. The Agent honours them, but their names
and syntax belong to those libraries; the FROZEN way to set the log filter is `--log`.

## Next

- [Install the Agent](../installation/agent.md)
- [Agent runbook](../operations/agent-runbook.md)
- [Supply chain](../security/supply-chain.md)
- [Gateway configuration](config-gateway.md)
