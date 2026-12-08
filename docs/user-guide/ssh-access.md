# SSH access

You connect to nodes through SessionLayer with the stock OpenSSH client you
already have: `ssh`, `sftp`, `scp`, `~/.ssh/config`, and connection
multiplexing all work. This page shows the two supported ways to address a
node, what the authentication prompts look like, and what to expect when
access is refused.

## Prerequisites

- [ ] An identity that can authenticate to a Gateway, and at least one node
      you are granted access to. If you are evaluating, that is what the
      [quickstart](../getting-started/quickstart.md) leaves you with.
- [ ] Your operator's Gateway address, its SSH port, and its host key or
      fingerprint.
- [ ] `curl` and `jq` for the OTP section, which is an admin's job.

> **Note:** the runnable blocks on this page target the
> [quickstart](../getting-started/quickstart.md) stack, so they are prefixed
> with `docker compose exec -T client`. Against a real deployment, drop that
> prefix and run the `ssh`/`sftp`/`curl` yourself: substitute your Gateway's
> address for `gateway`, its SSH port for `2222`, and your Control Plane URL
> for `http://127.0.0.1:8080`. The commands are otherwise identical, because
> the client is stock OpenSSH either way.

## How addressing works

The Gateway is a single SSH front door for the whole fleet, and stock `ssh`
gives a server exactly one place to carry extra information: the username.
So SessionLayer needs two things from your connection (the Linux login and
the target node) and carries both in the username:

| Mode | You type | How the node travels |
| --- | --- | --- |
| Username encoding | `ssh deploy%web-01@gw.example.com` | inside the username |
| Wildcard DNS | `ssh deploy%web-01.nodes.example.com@…` | inside the username; the Gateway strips the DNS suffix |

A third mode, Gateway-terminated ProxyJump, is
[experimental](#proxyjump-experimental) in 1.0 and off by default.

In every mode the node *name* is resolved to a node by the Control Plane,
server-side. An unknown or unauthorized name gets the same generic denial.
The Gateway never discloses whether a node exists.

## Username encoding

The baseline: `login%node` as the username, aimed at the Gateway. The
separator is `%` (operator-configurable), with exactly one separator and
both halves non-empty:

```bash
docker compose exec -T client ssh -p 2222 -o StrictHostKeyChecking=accept-new \
  deploy%web-01@gateway 'hostname'
```

(`accept-new` trusts the front door's key on first contact, acceptable for
this throwaway stack. The
[verified way](#verify-the-gateways-host-key) is below.)

Typing the encoding every time gets old, so give each node a
`~/.ssh/config` block. After this, plain `ssh web-01` works:

```bash
docker compose exec -T client sh -c 'cat >> /root/.ssh/config <<EOF
Host web-01
  HostName gateway
  Port 2222
  User deploy%%web-01
  StrictHostKeyChecking accept-new
EOF'
docker compose exec -T client ssh web-01 'hostname'
```

```text
web-01
```

> **Note:** on your own machine, `~/.ssh` must be `0700` and `~/.ssh/config`
> `0600` or `ssh` refuses to read it (`Bad owner or permissions on
> /root/.ssh/config`) and every connection fails. The client container ships
> both at those modes already, which is why the block above only appends. A
> shell redirection that *creates* the file gives it whatever your `umask`
> allows, so run `chmod 700 ~/.ssh && chmod 600 ~/.ssh/config` after writing
> one for the first time.
>
> Inside `~/.ssh/config`, `%` is OpenSSH's expansion character, so
> the `User` value writes the separator as `%%` (a literal `deploy%web-01`).
> There is no way to derive that from the hostname instead: `User` does not
> expand `%h`/`%r` (you'll hit `vdollar_percent_expand: unknown key` if you
> try), and a `user@` on the command line overrides the config's `User`
> regardless. So each node needs its own spelled-out block like the one
> above, or a wrapper script for teams that would rather not (see Wildcard
> DNS below).

## Verify the Gateway's host key

The Gateway's front door is an SSH server, and verifying it is your
client's job. The platform verifies everything on its side of the Gateway
(nodes, Agents, enrollment) but cannot verify itself to you. In production
your operator publishes the Gateway's host key (or its `SHA256:`
fingerprint), and managed clients pre-provision it in `known_hosts` with
strict checking. This is the same discipline as any SSH server you care
about, and it is what replaces the `accept-new` shortcut used above.

The quickstart Gateway persists its host key (`ssh.host_key_path`), so you
can do the production-grade version right here: fetch the public half from
the Gateway's data volume, install it, and connect with full verification.
No first-use prompt, no leap of faith:

```bash
GW_HOSTKEY=$(docker compose run --rm -T --entrypoint sh seed -c 'ssh-keygen -y -f /gw-data/ssh_host_key' 2>/dev/null)
docker compose exec -T client sh -c "echo '[gateway]:2222 $GW_HOSTKEY' > /root/.ssh/known_hosts_gw"
docker compose exec -T client ssh -p 2222 -o UserKnownHostsFile=/root/.ssh/known_hosts_gw \
  -o StrictHostKeyChecking=yes deploy%web-01@gateway 'echo verified, no TOFU'
```

> **Note:** the front door presents a plain host key. An unverified first
> contact with it is exposed to a man-in-the-middle like any SSH server's
> would be. That is why production clients get the key from the operator,
> not from the network.

## Wildcard DNS

Operators can point a wildcard DNS zone (say `*.nodes.example.com`) at the
Gateway, so every node hostname resolves to the front door with no
per-node DNS. The node still travels in the username, but the Gateway
strips the configured suffix, so fully-qualified names work naturally:

```bash
docker compose exec -T client ssh -p 2222 -o StrictHostKeyChecking=accept-new \
  deploy%web-01.nodes.example.com@gateway 'hostname'
```

`web-01.nodes.example.com` became `web-01` before authorization. Matching
is case-insensitive, the longest configured suffix wins, and a name that
matches no suffix passes through unchanged, so both spellings work side by
side. Many teams ship a one-line wrapper so users type
`sl-ssh deploy@web-01.nodes.example.com`:

```sh
sl-ssh() { local u=${1%@*} h=${1#*@}; shift; ssh "${u}%${h}@gw.example.com" "$@"; }
```

## ProxyJump (experimental)

Gateway-terminated ProxyJump (`ssh -J gw.example.com deploy@web-01`) is
EXPERIMENTAL in 1.0: off by default (`ssh.proxy_jump.enabled`), outside the
compatibility promise, and not enabled on the quickstart stack. Use username
encoding or wildcard DNS. An operator who turns it on accepts these gaps,
and the Gateway logs them as a warning at every start:

1. `ssh -L` is unavailable: every `direct-tcpip` request is taken as a jump hop.
2. Jump hops skip per-channel admission.
3. An identity whose only access is break-glass cannot use ProxyJump, and
   connects without `-J` instead.
4. Hops are outside the connection caps, and each gets a fresh
   authentication-attempt budget.
5. Deny and lock enforcement on hops has no test through a real Control
   Plane.

Where an operator has turned it on, the Gateway terminates the jump's inner
hop and presents a host certificate for the node, signed by the platform's
host CA. It does so only after the Control Plane has allowed you to reach
that node at all, and the certificate names the node's registered name, so a
jump to a node you may not reach, or to a name that is no node, is refused
before any certificate is shown. If you dial nodes under a wildcard-DNS name
such as `web-01.ssh.corp.example`, your operator must list that suffix on the
Control Plane, or your client refuses the certificate. Your client verifies it only through an `@cert-authority` line in
`known_hosts` carrying that CA's public key, which your operator exports with
`GET /v1/cas/host/public-key`
([Certificate authorities](../admin-guides/certificate-authorities.md)).
Scope the pattern to your node namespace rather than `*`, and keep
`StrictHostKeyChecking yes` on the target:

```text
@cert-authority *.nodes.example.com ecdsa-sha2-nistp256 AAAAE2VjZHNhLXNoYTItbmlzdHAyNTYAAAA...
```

> **Warning:** a client without that line, or with host-key checking
> relaxed on the target hop, trusts the Gateway on first use. That is client
> misconfiguration the server cannot prevent. Agent forwarding is always
> refused on this path, and only one hop is allowed.

## How authentication looks

The Gateway advertises `publickey` and `keyboard-interactive` and tries, in
order: a user certificate, a pinned public key, a pre-issued one-time
passcode (OTP), then the OIDC device flow. An expired credential quietly
falls through to the next method: you re-authenticate, you don't get
locked out.

- Certificate or pinned key: nothing to see. `ssh` authenticates silently,
  like any key-based login. This is what the quickstart commands above use.
- One-time passcode: an admin issues you a short-lived, single-use code
  (60–300 seconds), delivered out of band. Issue one now (in production an
  admin runs this and hands you the code):

  ```bash
  TOKEN=$(curl -s -u quickstart-admin:quickstart-admin-dev-secret \
    --data-urlencode grant_type=client_credentials \
    http://127.0.0.1:8080/v1/oauth2/token | jq -r .access_token)
  curl -s -X POST http://127.0.0.1:8080/v1/otp -H "Authorization: Bearer $TOKEN" \
    -H 'Content-Type: application/json' \
    -d '{"identity":"alice@example.com","allowedPrincipals":["deploy"],"ttlSeconds":300}' | jq '{otp, expiresAt}'
  ```

  Connecting with no usable key, you're prompted (input hidden). This is
  what the exchange looks like:

  ```text
  $ ssh deploy%web-01@gw.example.com
  SessionLayer
  Enter a one-time passcode, or press Enter to log in via your browser.
  (deploy%web-01@gw.example.com) One-time passcode:
  deploy@web-01:~$
  ```

  To try it on this stack, turn off public-key authentication for one
  connection (your pinned key would otherwise win silently) and run it
  from an interactive terminal. There is no `-T` here, because you type
  the passcode at the prompt; a non-interactive runner should skip this
  block:

  ```bash
  docker compose exec client ssh -p 2222 -o PubkeyAuthentication=no \
    -o StrictHostKeyChecking=accept-new deploy%web-01@gateway
  ```

  After an OTP (or device-flow) success the Gateway pins the public key
  your client offered, for a bounded TTL: reconnects within it
  authenticate silently, from the same source network. The pin is an
  authentication shortcut only: every new connection still runs full
  authorization.
- OIDC device flow (fallback): with nothing else to offer, the prompt
  says `To authenticate, open <url> in a browser and enter code: <code>`.
  Open the URL in any browser (any device; your laptop needs no browser),
  enter the code and choose **Continue**, and sign in to your identity
  provider. The page then asks you to approve the SSH login from your SSH
  client's address with that code. Choose **Approve** only if you started
  this login and the code matches the one in your terminal; otherwise choose
  **Deny**. A link that already carries the code only fills it in, and
  nothing is approved until you choose **Approve**. The connection then
  completes by itself. The Gateway sends quiet keep-alives while you do, so
  your client won't time out. If you take too long:
  `authentication timed out, please reconnect`. Retry.

## Multiplexed connections (ControlMaster)

`ControlMaster` reuses one authenticated connection for many commands,
useful with tools that open lots of sessions. SessionLayer treats the
multiplexed connection as one authentication but authorizes every new
channel: each one re-checks capabilities, grant expiry, and locks locally
on the Gateway.

```bash
docker compose exec -T client ssh -o ControlMaster=auto \
  -o ControlPath=/tmp/cm-%C -o ControlPersist=60 web-01 'true'
docker compose exec -T client ssh -o ControlPath=/tmp/cm-%C web-01 'echo multiplexed'
```

The second command rides the first connection: no new authentication. If
your grant expires or a lock lands mid-connection, new channels are
refused and matching live channels are torn down, even though the
connection authenticated hours ago.

## What "denied" looks like

Refusals before authorization are deliberately generic: they never reveal
whether an identity, node, or rule exists. After authorization,
operational errors may be specific (you're already entitled to know the
target exists).

| You see | It means | Do |
| --- | --- | --- |
| connection dropped before any SSH banner | your source IP is outside the operator's allow-list | connect from an approved network |
| standard SSH authentication failure | no method succeeded | check your key/OTP; ask your admin |
| `access denied by policy` | authenticated, but no rule allows this login on this node (or a lock is in force) | request access ([JIT](requesting-access.md)) or ask your admin |
| `authentication timed out, please reconnect` | the device-flow window lapsed | reconnect and finish the browser step promptly |
| `the target node is offline or unavailable` | you're authorized, but the node can't be reached or failed host verification | tell your operator |
| `session cannot start: recording unavailable` | strict recording is on and the recorder can't start | tell your operator |
| `service temporarily unavailable` | the Control Plane is unreachable, so new sessions fail closed | retry; tell your operator |

A lock and an RBAC deny look identical from `ssh`, by design. The specific
reason is in the audit trail for your admin, not on your terminal.

## Next

- [File transfer](file-transfer.md): SFTP and SCP through the platform.
- [Requesting access](requesting-access.md): JIT access when you need more
  than you have.
- [Core concepts](../getting-started/concepts.md): why sessions work this
  way.
- [Nodes](../admin-guides/nodes.md): the admin's view of addressing and
  enrollment.
