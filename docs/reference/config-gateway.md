# Gateway configuration

The Gateway reads one JSON configuration file. Point it at the file with `--config /path/to/gateway.json`
or the `SL_GATEWAY_CONFIG` environment variable; with neither set, built-in defaults apply (SSH
server disabled, a scaffold posture). This page lists every knob with its default, derived from
`gateway-core/src/config.rs`. This page restates it by hand; nothing compares the two.

Two properties hold everywhere:

- Misconfiguration fails closed. A misspelled or unknown key is a parse error, not a silently
  ignored setting. A named-but-unreadable file aborts startup, never a silent fallback to defaults.
- Empty means off. Listeners (`ssh.listen_addr`, `ssh.agent.listen_addr`, `ha.drain.readyz_addr`)
  are disabled when their address is empty.

## Compatibility classes

The Class column says what 1.0 promises for each key:

| Class | Promise |
|---|---|
| FROZEN | The name, type and default stay compatible until 2.0. A key is removed only after a deprecation cycle. |
| EXPERIMENTAL | Ships, but can change or go in any minor release. |
| INTERNAL | A test or job switch, or a development escape hatch. Not part of the public surface: it can change or go in any release. |
| DEPRECATED | Still accepted, so existing configuration keeps working, and removed in 2.0. |

A minimal production-shaped file:

```json
{
  "cp_mtls_endpoint": "https://cp.example.com:9443",
  "data_dir": "/var/lib/sessionlayer-gateway",
  "bootstrap": {
    "enrollment_token": "st-FAKE-ENROLLMENT-TOKEN",
    "ca_cert_path": "/etc/sessionlayer/cp-bootstrap-ca.pem",
    "gateway_name": "gw-1",
    "server_name": "controlplane"
  },
  "ssh": {
    "listen_addr": "0.0.0.0:22",
    "host_key_path": "/var/lib/sessionlayer-gateway/host_key"
  }
}
```

The line above shows a fake enrollment token; issue a real one from the Control Plane when you
[install the Gateway](../installation/gateway.md).

## Top level

| Key | Type | Default | Class | Effect |
|---|---|---|---|---|
| `io_backend` | `epoll` \| `uring` | `epoll` | FROZEN (`uring`: EXPERIMENTAL) | Async-I/O reactor for the byte-copy hot path. Shipped builds run the epoll reactor whatever this says: `uring` resolves to epoll and changes no I/O. |
| `cp_endpoint` | string (URL) | `http://127.0.0.1:9090` | DEPRECATED | No effect: nothing reads it. Accepted so existing files still parse, and removed in 2.0. The Control Plane endpoint is `cp_mtls_endpoint`. |
| `cp_mtls_endpoint` | string (URL) | `https://127.0.0.1:9443` | FROZEN | The Control Plane mTLS gRPC endpoint (TLS 1.3). All authenticated RPCs go here. |
| `data_dir` | path | `/var/lib/sessionlayer-gateway` | FROZEN | Holds the persisted mTLS credential (leaf + key + CA chain + generation) and the single-writer lock. |

The remaining configuration lives in the `bootstrap`, `identity`, `ssh`, `ha`, and `hardening`
blocks below.

## Enrollment (`bootstrap`)

Omit the block entirely to leave the Gateway un-enrolled; set it to drive enroll-on-start. The
enrollment token is a secret: supply it out-of-band and never commit it. It is held in a
scrub-on-drop buffer and redacted from any debug output.

| Key | Type | Default | Class | Effect |
|---|---|---|---|---|
| `bootstrap.enrollment_token` | string (secret) | none | FROZEN | The single-use, short-TTL enrollment token (issued by the Control Plane). |
| `bootstrap.ca_cert_path` | path | none | FROZEN | PEM trust anchor the Gateway pins to verify the Control Plane's server certificate pre-enrollment. A wrong-CA server is refused. |
| `bootstrap.gateway_name` | string | none | FROZEN | The stable Gateway name the token was provisioned for; bound into the CSR and issued certificate. A mismatch fails closed. |
| `bootstrap.server_name` | string | host of `cp_mtls_endpoint` | FROZEN | Server name (SNI/SAN) to verify the Control Plane certificate against. |

## Identity lifecycle (`identity`)

The renew-ahead loop for the Gateway's mTLS identity: renewal fires when a fraction of the
certificate TTL has elapsed, jittered to de-synchronize a fleet.

| Key | Type | Default | Class | Effect |
|---|---|---|---|---|
| `identity.renew_ahead_fraction` | float 0–1 | `0.667` | FROZEN | Fraction of the certificate TTL that must elapse before renewal fires (renew with ~1/3 remaining). |
| `identity.renew_jitter_fraction` | float | `0.1` | FROZEN | ±jitter, as a fraction of the TTL, applied to the trigger. |
| `identity.startup_renew_below_fraction` | float | `0.5` | FROZEN | On startup, renew immediately if the remaining TTL fraction is at or below this. |
| `identity.connect_timeout_secs` | int (s) | `5` | FROZEN | Bound on establishing the gRPC transport to the Control Plane (fail-closed). |
| `identity.rpc_timeout_secs` | int (s) | `10` | FROZEN | Per-RPC deadline; a hung Control Plane never hangs the Gateway. |

## SSH front door (`ssh`)

| Key | Type | Default | Class | Effect |
|---|---|---|---|---|
| `ssh.listen_addr` | string | empty (disabled) | FROZEN | TCP listen address (`host:port`) for the outer SSH server. Behind a load balancer, bind `0.0.0.0:22` and set `ssh.proxy.lb_cidrs`. |
| `ssh.host_key_path` | path | empty | FROZEN | Persisted OpenSSH host key. A missing file is created with a new Ed25519 key; an existing one is loaded as it is, and about 1 in 256 ECDSA P-256 keys is refused at startup ([Known limitations](../known-limitations.md#some-operator-supplied-ecdsa-p-256-host-keys-are-refused)). Empty generates an ephemeral Ed25519 key at startup, fine for tests; fix it in production to avoid client host-key churn. |
| `ssh.handshake_timeout_secs` | int (s) | `10` | FROZEN | Time from accept to the end of key exchange: the PROXY v2 header, the SSH version exchange and key exchange. A peer that has not finished, or that trickles bytes, is disconnected. Must be below `ssh.login_grace_secs`. |
| `ssh.login_grace_secs` | int (s) | `120` | FROZEN | Time from accept to successful authentication, for every method until an OIDC device flow starts. |
| `ssh.device_flow_login_grace_secs` | int (s) | `300` | FROZEN | Time from accept to successful authentication once an OIDC device flow has started. At least `ssh.login_grace_secs`; must exceed `ssh.device_flow.poll_timeout_secs`. |
| `ssh.max_connections` | int | `512` | FROZEN | Cap on concurrent outer-leg connections, authenticated or not; over the cap is dropped at accept. |
| `ssh.max_startups.begin` | int | `64` | FROZEN | Unauthenticated connections at which random early drop starts (OpenSSH `MaxStartups` semantics). Between 1 and `ssh.max_startups.full`. |
| `ssh.max_startups.rate` | int (%) | `30` | FROZEN | Drop probability at `begin`, rising linearly to 100 at `full`. At most 100. |
| `ssh.max_startups.full` | int | `256` | FROZEN | Unauthenticated connections at which every new one is dropped. Must be below `ssh.max_connections`, so connections without a credential never take every slot. |
| `ssh.per_source_max_startups` | int | `10` | FROZEN | Cap on unauthenticated connections from one source netblock (the real client address, after any PROXY header); the excess is dropped before the banner. Between 1 and `ssh.max_startups.full`, so it cannot be turned off. An automation host or office NAT that opens many handshakes at once may need it raised. |
| `ssh.per_source_netblock_size.ipv4` | int (prefix) | `32` | FROZEN | IPv4 prefix length that groups sources for `per_source_max_startups`. At most 32. |
| `ssh.per_source_netblock_size.ipv6` | int (prefix) | `64` | FROZEN | IPv6 prefix length that groups sources; `/64` because one subscriber usually holds a whole `/64`. At most 128. |
| `ssh.max_auth_attempts` | int | `6` | FROZEN | Per-connection cap on credential-resolution attempts (each is one Control Plane RPC). After the cap the connection is hard-rejected. |
| `ssh.source_ip_allowlist` | list of CIDR | empty (allow all) | FROZEN | Global source-IP gate, evaluated at TCP accept against the real client IP, before any SSH banner. Non-empty drops any source outside it. |
| `ssh.target_separator` | char | `%` | FROZEN | The username-encoding separator (`login%node`). |
| `ssh.node_dns_suffixes` | list | empty (off) | FROZEN | Wildcard-DNS domains: a matching suffix is stripped from the username's node half (`deploy%web-01.nodes.example.com` → `web-01`). Longest match wins; case-insensitive. |
| `ssh.cp_connect_timeout_secs` | int (s) | `5` | FROZEN | Bound on establishing the Control Plane mTLS transport for an auth/authorize RPC. |
| `ssh.cp_rpc_timeout_secs` | int (s) | `10` | FROZEN | Per-RPC deadline on every auth/authorize call; a hung Control Plane never hangs the SSH handshake. |

### PROXY protocol (`ssh.proxy`)

| Key | Type | Default | Class | Effect |
|---|---|---|---|---|
| `ssh.proxy.lb_cidrs` | list of CIDR | empty (off) | FROZEN | Trusted load-balancer CIDRs. Empty: PROXY protocol off, the TCP peer IP is the source. Non-empty: PROXY v2 is required from LB peers (missing/malformed rejected) and a non-LB peer is rejected outright: both directions fail closed. |

### ProxyJump host certificates (`ssh.proxy_jump`, experimental)

EXPERIMENTAL in 1.0 and outside the compatibility promise. While enabled, and
logged as a warning at every start:

1. `ssh -L` is unavailable: every `direct-tcpip` request is taken as a jump hop.
2. Jump hops skip per-channel admission.
3. An identity whose only access is break-glass cannot use ProxyJump, and
   connects without `-J` instead. The Control Plane signs the Gateway's host
   certificate for a hop only against a hop decision (may this identity reach
   this node at all?), and a break-glass token belongs to the session's own
   authorization, not to the hop.
4. Hops are outside the connection caps, and each gets a fresh
   authentication-attempt budget.

How the Gateway handles a hop: when a client asks for a `direct-tcpip`
channel, the Gateway first asks the Control Plane for a hop decision. The
request names the identity the client authenticated as and the node it
dialed, with any `ssh.node_dns_suffixes` stripped, and no login. The client
has not sent one yet, because it checks the host certificate before it
does. Only on an allowed decision, whose signed context it verifies, does
the Gateway accept the channel and ask for a host certificate. The
certificate is signed against that decision for the node's registered name,
and the Gateway never names a principal itself. A refused hop, such as a
node the identity has no login on, a matching deny rule or a lock, gets the
generic denial and no certificate. The Gateway caches a node's certificate
until shortly before it expires, but still asks for a hop decision on every
jump. The inner hop is then authorized like any other connection, with the
login the client sends. A client that dials nodes under a wildcard-DNS
suffix needs that suffix in the Control Plane's
`sessionlayer.proxy-jump.host-cert-dns-suffixes`
([Control Plane configuration](config-control-plane.md)); otherwise the
certificate does not name the host it dialed, and the client refuses it.

Clients verify the Gateway on this path only through an `@cert-authority`
line for the host CA; see [SSH access](../user-guide/ssh-access.md).

| Key | Type | Default | Class | Effect |
|---|---|---|---|---|
| `ssh.proxy_jump.enabled` | boolean | `false` | FROZEN (behaviour EXPERIMENTAL) | Experimental. Terminate `ssh -J gw.example.com deploy@web-01` at the Gateway, presenting a host-CA-signed certificate for the node (no TOFU with one `@cert-authority` line). Off, a `direct-tcpip` request is a local port forward, gated on `port_forward_local`. |

### Device flow (`ssh.device_flow`)

| Key | Type | Default | Class | Effect |
|---|---|---|---|---|
| `ssh.device_flow.heartbeat_interval_secs` | int (s) | `10` | FROZEN | Keepalive cadence toward the SSH client while polling (below stock-client idle timeouts). |
| `ssh.device_flow.poll_timeout_secs` | int (s) | `180` | FROZEN | Overall device-flow deadline; on expiry the user gets "authentication timed out, please reconnect". Must be below `ssh.device_flow_login_grace_secs`. |

### Node-facing leg (`ssh.inner`)

| Key | Type | Default | Class | Effect |
|---|---|---|---|---|
| `ssh.inner.connect_timeout_secs` | int (s) | `5` | FROZEN | Bound on the agentless TCP dial to the node; unreachable fails closed as "node offline". |
| `ssh.inner.handshake_timeout_secs` | int (s) | `10` | FROZEN | Per-step bound on the inner SSH handshake, user auth, and channel open; a stalling node aborts rather than parking on the idle timer. |
| `ssh.inner.window_bytes` | int (bytes) | `2097152` | FROZEN | Inner-channel initial flow-control window. |
| `ssh.inner.max_packet_bytes` | int (bytes) | `32768` | FROZEN | Inner-channel maximum packet size. |
| `ssh.inner.max_session_idle_secs` | int (s) | `900` | FROZEN | Idle bound on a live bridged session (both legs). A tighter per-identity idle timeout from the Control Plane wins over this (tighten-only). `0` sets no Gateway-side bound and leaves the Control Plane's value in force; any other value must be ≥ `ssh.login_grace_secs`. |
| `ssh.inner.max_channels_per_connection` | int | `16` | FROZEN | Cap on the session channels one connection may have open at once (a local resource bound, distinct from session-limit policy). A closed channel frees its place, so ControlMaster and editor remotes can open any number in sequence. |

### Recorder (`ssh.recorder`)

Recording is mandatory by default: in strict mode a recording failure refuses or tears down the
session rather than running it unrecorded.

> **Warning:** `ssh.recorder.strict: false` lets sessions proceed in a documented degraded mode when
> recording setup or upload fails. It logs loudly, but sessions can then run unrecorded. Keep strict
> mode in production; break-glass sessions force strict regardless.

| Key | Type | Default | Class | Effect |
|---|---|---|---|---|
| `ssh.recorder.strict` | boolean | `true` | FROZEN | A recording setup/continuation failure refuses the session (fail closed). |
| `ssh.recorder.spool_dir` | path | unset | FROZEN | Directory for the ciphertext spool. Plaintext is never written to disk, only sealed frames. The daemon defaults it into a `data_dir` subpath so the spool sits inside the Landlock write set. |
| `ssh.recorder.spool_memory_threshold_bytes` | int (bytes) | `65536` | FROZEN | A recording moves from memory to its spool file once it holds this much ciphertext, or at its first timer flush, whichever comes first. |
| `ssh.recorder.flush_interval_ms` | int (ms) | `1000` | FROZEN | While a session produces output, buffered output is sealed into a frame at least this often, so a Gateway crash loses at most one interval of a recording. `0` seals only full frames. |
| `ssh.recorder.max_object_bytes` | int (bytes) | `4294967296` | FROZEN | The budget of one recording's object, within 231 bytes and 2^38. A recording that reaches it is truncated: it stops capturing and ends with a `TRUNCATED` final frame. |
| `ssh.recorder.frame_plaintext_bytes` | int (bytes) | `16384` | FROZEN | The largest plaintext one sealed frame carries, within 4096 and 1048576. |
| `ssh.recorder.spool_capacity_bytes` | int (bytes) | `17179869184` | FROZEN | The bytes all spooled recordings together may occupy (16 GiB). At least twice `spool_guaranteed_bytes`. |
| `ssh.recorder.spool_identity_cap_bytes` | int (bytes) | `4294967296` | FROZEN | The bytes the live recordings of one identity may occupy (4 GiB). At least `spool_guaranteed_bytes`, at most half of `spool_capacity_bytes`. |
| `ssh.recorder.spool_guaranteed_bytes` | int (bytes) | `1048576` | FROZEN | The share every recording reserves when its session is admitted (1 MiB). At least 231 bytes. |
| `ssh.recorder.spool_quarantine_bytes` | int (bytes) | unset | FROZEN | Bound on the spool files a crashed process left, which a restarted Gateway keeps in `<spool_dir>/quarantine/` and never clears itself. While they hold more, no recorded session is admitted. Unset, it is `spool_capacity_bytes`, and it may not be set lower. See [Session recording](../admin-guides/session-recording.md#when-a-recording-is-lost). |
| `ssh.recorder.upload_timeout_secs` | int (s) | `30` | FROZEN | Bound on the end-of-session PUT to the presigned WORM URL. |
| `ssh.recorder.upload_max_attempts` | int | `4` | FROZEN | Max attempts (including the first) for the upload; transient store faults retry with backoff. |
| `ssh.recorder.require_https` | boolean | `true` | FROZEN | Require an https WORM store URL. Set `false` only for a plain-http development object store. |
| `ssh.recorder.upload_ca_pem_path` | path | unset | FROZEN | PEM CA certificate(s) the https WORM store's certificate chains to. There are no implicit web-PKI roots, so the Gateway refuses to start with `require_https` on and this unset, and a file it cannot read or that holds no certificate also fails the start. The Helm chart sets it from `ssh.recorder.uploadCa`. |
| `ssh.recorder.finalize_max_attempts` | int | `5` | FROZEN | Max attempts (including the first) for the FinalizeRecording call that commits the hash-chain head/digest after the object is already uploaded; retries with backoff on a transient Control Plane failure. A commit that never lands leaves the recording `recording` until the Control Plane's stuck-recording reaper marks it `failed` (`sessionlayer.recording.reaper.*`), so this is retried harder than the upload. |

### Re-evaluation and locks (`ssh.reeval`)

Per-channel policy recheck, lock-feed health, and what happens to a live session when its grant
expires.

| Key | Type | Default | Class | Effect |
|---|---|---|---|---|
| `ssh.reeval.max_decision_ttl_secs` | int (s) | `60` | FROZEN | Hard ceiling on the Control-Plane-supplied decision TTL; the effective TTL is the smaller, and `0` whenever the lock feed is unhealthy. |
| `ssh.reeval.grant_expiry_skew_secs` | int (s) | `30` | FROZEN | Clock-skew margin on grant expiry (a grant expires early). |
| `ssh.reeval.lock_expiry_skew_secs` | int (s) | `30` | FROZEN | Clock-skew margin on lock expiry (a deny expires late). Deny fails closed in both directions. |
| `ssh.reeval.lock_feed_unhealthy_after_secs` | int (s) | `30` | FROZEN | The lock feed is unhealthy after this long with no event or heartbeat; unhealthy forces per-channel re-validation. |
| `ssh.reeval.lock_feed_connect_timeout_secs` | int (s) | `5` | FROZEN | Bound on establishing the lock-feed mTLS stream. |
| `ssh.reeval.mid_session_expiry` | mode | `run_to_ttl` | FROZEN | What happens to a live standing session at grant expiry (modes below). JIT and break-glass sessions have their own keys. A lock always overrides with immediate teardown. |
| `ssh.reeval.mid_session_grace_secs` | int (s) | `30` | FROZEN | Grace window for `grace_then_kill` between grant expiry and teardown, for every access model. |

New privileged channels are refused once the grant expires in every mode. The three expiry modes:

| Mode | Behavior |
|---|---|
| `run_to_ttl` | In-flight channels run to their natural close. Least disruptive; the default for standing access, where the session is still bounded by locks. |
| `grace_then_kill` | Wait the grace window, then tear the session down. |
| `hard_kill` | Tear the session down immediately at expiry. |

The Gateway picks the key by the access model in the Control Plane's signed decision context.
None of the modes extends a session past its signed session deadline (the max session duration,
counted from session start): the Gateway ends every session there, whatever its mode.

### JIT (`ssh.jit`)

| Key | Type | Default | Class | Effect |
|---|---|---|---|---|
| `ssh.jit.mid_session_expiry` | mode | `grace_then_kill` | FROZEN | Expiry behavior for JIT sessions. A JIT grant expires at the end of its approved window, so the default ends the session there, after `ssh.reeval.mid_session_grace_secs`. `run_to_ttl` lets a JIT session outlive its window. |

### Break-glass (`ssh.break_glass`)

| Key | Type | Default | Class | Effect |
|---|---|---|---|---|
| `ssh.break_glass.enabled` | boolean | `true` | FROZEN | Whether this Gateway offers the break-glass authentication paths. Disabled, a break-glass credential does not resolve. |
| `ssh.break_glass.mid_session_expiry` | mode | `grace_then_kill` | FROZEN | Expiry behavior for break-glass sessions, selected separately from `ssh.reeval.mid_session_expiry` (emergency sessions are time-boxed). |

Strict recording is always forced for break-glass sessions regardless of these knobs.

### Agent transport (`ssh.agent`)

The TLS 1.3 WebSocket listener Agents dial out to (client certificate required). The
gateway-to-gateway peer relay shares this listener.

| Key | Type | Default | Class | Effect |
|---|---|---|---|---|
| `ssh.agent.listen_addr` | string | empty (disabled) | FROZEN | Listen address for the Agent transport. Off, an outbound-agent node is offline. Dev port is `9444`. |
| `ssh.agent.advertise_url` | string (URL) | derived from listen address | FROZEN | The `wss://` URL the Gateway tells an Agent to dial back to. It must name the same endpoint as the Agent's `--gateway-endpoint` for this Gateway (host compared case-insensitively, port 443 when omitted), or the Agent refuses every dial-back. One URL is one Gateway: several Gateways behind one load-balanced name are not supported, because a dial-back token is valid only at the Gateway that issued it. |
| `ssh.agent.heartbeat_interval_secs` | int (s) | `20` | FROZEN | Ping cadence on the control channel; two missed intervals deregister the Agent. |
| `ssh.agent.max_frame_bytes` | int (bytes) | `65536` | FROZEN | Max frame payload either peer may send. Must exceed `ssh.inner.max_packet_bytes` so a full SSH packet fits one frame. |
| `ssh.agent.dial_back_token_ttl_secs` | int (s) | `30` | FROZEN | TTL of a minted dial-back token. Must exceed the dial-back timeout. |
| `ssh.agent.dial_back_timeout_secs` | int (s) | `10` | FROZEN | How long to wait for a signaled Agent to open its stream before failing closed to "node offline". |
| `ssh.agent.handshake_timeout_secs` | int (s) | `10` | FROZEN | Bound on the whole TLS + WebSocket + preface handshake. |
| `ssh.agent.max_agents` | int | `1024` | FROZEN | Cap on live agent control channels. |
| `ssh.agent.max_connections` | int | `4096` | FROZEN | Cap on concurrently handshaking sockets, enforced before any TLS work: an unauthenticated peer cannot exhaust the Gateway. |

## High availability (`ha`)

Default is single-instance with an in-process signal bus and zero extra dependencies. Single and HA
modes run the same code paths; only the signal transport differs. See
[High availability](../admin-guides/high-availability.md).

| Key | Type | Default | Class | Effect |
|---|---|---|---|---|
| `ha.mode` | `single_instance` \| `ha` | `single_instance` | DEPRECATED | No effect: the Gateway logs the value at startup and nothing else reads it. Accepted so existing files still parse, and removed in 2.0. |
| `ha.peer_relay_advertise_addr` | string | empty (derived) | FROZEN | The `host:port` a peer owner dials back for the direct byte relay. Empty derives it from the agent transport advertise URL: the relay shares that TLS listener. |

### Coordination bus (`ha.coordination`)

Carries only the dial-back signal. Session bytes never traverse it.

| Key | Type | Default | Class | Effect |
|---|---|---|---|---|
| `ha.coordination.backend` | `in_process` \| `nats` | `in_process` | FROZEN | The signal transport. In-process is the single-instance default with zero dependencies. |
| `ha.coordination.url` | string (URL) | none | FROZEN | NATS server URL (for example `nats://nats.internal:4222`). Required with the `nats` backend. |
| `ha.coordination.subject_prefix` | string | `sl` | FROZEN | NATS subject prefix. |

### Presence (`ha.presence`)

| Key | Type | Default | Class | Effect |
|---|---|---|---|---|
| `ha.presence.heartbeat_interval_secs` | int (s) | `10` | FROZEN | How often this Gateway heartbeats ownership of every node it holds a live agent channel for. |
| `ha.presence.staleness_ttl_secs` | int (s) | `30` | DEPRECATED | No effect: nothing reads it. Accepted so existing files still parse, and removed in 2.0. The staleness decision is the Control Plane's (`sessionlayer.ha.presence-staleness`). |

### Routing (`ha.routing`)

| Key | Type | Default | Class | Effect |
|---|---|---|---|---|
| `ha.routing.relay_timeout_secs` | int (s) | `25` | FROZEN | How long the ingress Gateway waits for the owner to establish the direct relay before failing closed to "node offline". Sits above the owner's worst-case establish budget (~20 s) and well below the SSH login grace. |
| `ha.routing.cache_ttl_secs` | int (s) | `30` | FROZEN | Owner cache TTL. The per-session authoritative owner comes from the authorization response; the cache feeds staleness and observability. |

### Drain (`ha.drain`)

| Key | Type | Default | Class | Effect |
|---|---|---|---|---|
| `ha.drain.pre_drain_grace_secs` | int (s) | `5` | FROZEN | After SIGTERM, report unready but keep accepting for this long, so the load balancer deregisters this Gateway before it stops listening. `0` stops accepting at once. |
| `ha.drain.deadline_secs` | int (s) | `30` | FROZEN | How long drain waits for live sessions to finish before finalizing recordings and exiting. |
| `ha.drain.readyz_addr` | string | empty (disabled) | FROZEN | `host:port` for the readiness surface (`GET /readyz`): `200 ready` while serving; `503 draining` once draining; `503 control plane unavailable` while the lock feed from the Control Plane is not live. The surface ignores the request line, so any path gets the same answer: `/readyz` is a convention, not a route. |

## Runtime self-hardening (`hardening`)

In-process restrictions the `sessionlayer-gateway` binary imposes on itself after binding its listeners. Every
sandbox step is off by default and independently toggled; see
[Production hardening](../security/hardening.md) for the recommended production profile. A step that
is requested but cannot be applied for a reason under your control aborts startup; only a
kernel-capability gap (no Landlock LSM, no seccomp at all) degrades with a loud warning.

| Key | Type | Default | Class | Effect |
|---|---|---|---|---|
| `hardening.run_as_user` | string | empty (off) | FROZEN | User to drop to after binding: bind `:22` as root, run unprivileged. A name or bare numeric uid. Requested-but-not-root fails closed. Needs 1.0.1 or later: a 1.0.0 Gateway with it set refuses every session ([Known limitations](../known-limitations.md#gateway-100-the-privilege-drop-broke-recording-on-bare-metal)). |
| `hardening.run_as_group` | string | empty | FROZEN | Group to drop to; empty uses the resolved user's primary group. |
| `hardening.disable_coredumps` | boolean | `true` | FROZEN | Disables coredumps (`PR_SET_DUMPABLE=0`, `RLIMIT_CORE=0`) so a crash cannot spill SSH plaintext or keys to a core file. On by default. |

### Landlock (`hardening.landlock`)

Filesystem confinement (kernel ≥ 5.13): the process can reach only the configured paths, regardless
of file permissions.

| Key | Type | Default | Class | Effect |
|---|---|---|---|---|
| `hardening.landlock.enabled` | boolean | `false` | FROZEN | Master switch. |
| `hardening.landlock.required` | boolean | `false` | FROZEN | Fail closed if Landlock cannot be fully enforced. Off degrades with a loud warning (backed by the container read-only rootfs); regulated deployments set it. |
| `hardening.landlock.read_only_paths` | list of path | empty | FROZEN | Absolute paths the Gateway may read (config, trust bundles, host key, `/etc/resolv.conf`, `/etc/ssl`). Missing paths are skipped with a warning. |
| `hardening.landlock.read_write_paths` | list of path | empty | FROZEN | Absolute paths the Gateway may read and write (the data dir, any recording spool). Keep tight. |

### seccomp (`hardening.seccomp`)

The syscall allow-list itself is fixed in code; only the posture is configurable.

| Key | Type | Default | Class | Effect |
|---|---|---|---|---|
| `hardening.seccomp.mode` | `off` \| `log` \| `enforce` | `off` | FROZEN | `log` installs the filter but only logs unlisted syscalls (roll-out mode, no protection). `enforce` blocks unlisted syscalls with `EPERM`, and kills the process on a hard-deny set (`execve`, `ptrace`, module load, …) that signals compromise. |

> **Tip:** roll out seccomp with `hardening.seccomp.mode: "log"`, run representative sessions,
> check `dmesg`/auditd for unexpected syscalls, then flip to `enforce`.

## Command line

The binary is `sessionlayer-gateway`. With no subcommand it runs the daemon. Two print-and-exit
subcommands are useful when diagnosing a node, and neither reads or needs a valid config file:

| Command | Class | Effect |
|---|---|---|
| `sessionlayer-gateway --config <PATH>` | FROZEN | Run the daemon against that config. Global: it also applies to the subcommands below. |
| `sessionlayer-gateway health` | FROZEN | Print a static JSON self-report and exit. |
| `sessionlayer-gateway io-backend [--request epoll\|uring]` | EXPERIMENTAL | Print which async-I/O reactor a request would actually resolve to, and exit. |
| `sessionlayer-gateway --version` | FROZEN | Print the version and the supported gRPC and wire protocol ranges. |
| `sessionlayer-gateway --version-json` | FROZEN | Print the version descriptor as JSON, in the shape of the Control Plane's `GET /v1/version` body, and exit. |

`health` reports the component identity, build version, negotiable gRPC protocol range and a
status. It is a static self-report: it does not contact a running Gateway, so it is not a liveness
or readiness check. Use `GET /readyz` on `ha.drain.readyz_addr` for that.

```console
$ sessionlayer-gateway health
{
  "component": "SessionLayer Gateway",
  "semver": "1.0.1",
  "protocol_range": "1.1-1.1",
  "status": "ok"
}
```

`--version-json` names both protocol ranges, so one parser reads the version of every component:

```console
$ sessionlayer-gateway --version-json
{
  "component": "SessionLayer Gateway",
  "version": "1.0.1",
  "protocols": {
    "controlPlaneGatewayGrpc": {
      "min": "1.1",
      "max": "1.1"
    },
    "agentGatewayWire": {
      "min": "1.0",
      "max": "1.0"
    }
  }
}
```

`io-backend` answers the question the `io_backend` config key raises. In shipped builds a `uring`
request resolves to epoll:

```console
$ sessionlayer-gateway io-backend --request uring
requested Uring -> resolved Epoll
```

## Exit codes

| Exit code | Class | Meaning |
|---|---|---|
| `0` | FROZEN | The daemon drained and stopped after `SIGTERM` or `SIGINT`, or a print-and-exit command (`health`, `io-backend`, `--version`, `--version-json`, `--help`) finished. |
| `1` | FROZEN | The daemon could not start, or stopped on an error, for example an unreadable or invalid config file, a failed enrollment or renewal, or a failed protocol negotiation with the Control Plane. The error is printed to standard error. |
| `2` | FROZEN | A usage error: an unknown, missing or malformed flag or subcommand. Nothing ran. |
| `101` | not promised | An unrecovered panic on the main thread, the Rust runtime's own code. |

## Environment

| Variable | Class | Effect |
|---|---|---|
| `SL_GATEWAY_CONFIG` | FROZEN | Path to the JSON config file (the `--config` flag wins over it). |
| `RUST_LOG` | not promised | Tracing filter (default `info`). Logs never contain session plaintext or secrets. |
| `OTEL_EXPORTER_OTLP_ENDPOINT` | not promised | Enables the OTLP trace exporter (unset ⇒ off). See [Metrics](metrics.md). |
| `OTEL_SERVICE_NAME` | not promised | Overrides the reported service name (default `sessionlayer-gateway`). |

`RUST_LOG` and the `OTEL_*` variables are read by the tracing and OpenTelemetry libraries. The
Gateway honours them, but their names and syntax belong to those libraries, not to SessionLayer.

## Next

- [Install the Gateway](../installation/gateway.md)
- [Control Plane configuration](config-control-plane.md)
- [Agent configuration](config-agent.md)
- [Ports](ports.md)
