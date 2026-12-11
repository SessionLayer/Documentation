# Install the Dashboard

No server-side process runs behind the Dashboard: it is a static bundle,
built once and served by whatever serves static files in your
infrastructure, that holds no secrets and keeps its bearer token in memory
only. Building it here gets admins logging in with OIDC (auth-code + PKCE),
driving the Control Plane's REST API, and replaying recordings decrypted in
the browser, where the recording key never leaves it.

It talks to exactly three origins: the Control Plane API, your OIDC
identity provider, and the object store that serves signed recording URLs.

Prerequisites:

- [ ] a running [Control Plane](control-plane.md) on HTTPS
- [ ] an OIDC client registered for the Dashboard at your IdP
- [ ] Docker or Kubernetes to run the published image, or, to serve the
      bundle from your own static host, Node 22 to build it (see `.nvmrc` in
      the repo) and something that can set response headers

## Build

The published image needs no build: it reads its endpoints when it starts
([Run the published image](#run-the-published-image)). Build the bundle
yourself only to serve it from a static host or your own reverse proxy, where
the endpoints are baked in at build time. `TAG` is the release you build:

```bash
TAG=v1.0.0-rc.2
git clone --depth 1 --branch "$TAG" https://github.com/SessionLayer/Dashboard.git
cd Dashboard
npm ci
VITE_CP_BASE_URL=https://cp.example.com \
VITE_OIDC_ISSUER=https://idp.example.com \
VITE_OIDC_CLIENT_ID=sessionlayer-dashboard \
npm run build
ls dist/
```

`VITE_OIDC_AUTHORIZE_ENDPOINT`, `VITE_OIDC_TOKEN_ENDPOINT`,
`VITE_OIDC_REDIRECT_URI`, and `VITE_OIDC_SCOPE` override the conventional
defaults derived from the issuer when your IdP needs them.

> **Note:** the build fails if any credential-bearing endpoint
> (`VITE_CP_BASE_URL`, the `VITE_OIDC_*` endpoints) is a non-localhost `http://`
> URL. HTTPS in production is enforced at build time, not discovered in an
> incident. Localhost values stay allowed so local development works.

## Serve it: the headers are part of the deployment

A client-only bundle cannot set its own security headers, so whatever fronts
`dist/` must. The repo ships three equivalent references under `deploy/`: the
header set is the contract, any server that emits it is fine.

| Asset | Use it when |
|---|---|
| `deploy/nginx.conf` + `deploy/security-headers.conf` | you run your own TLS-terminating reverse proxy; replace the three `__CP_ORIGIN__` / `__OIDC_ORIGIN__` / `__OBJECT_STORE_ORIGIN__` placeholders in `security-headers.conf` yourself |
| `deploy/Dockerfile` | you want a container: the published image is this file's build. It serves the release bundle via nginx and, at container start, fills those same placeholders from the endpoints it reads (`SL_*` variables), onto a tmpfs rather than back into `/etc/nginx`, so a read-only root filesystem holds |
| `deploy/_headers` | a static host (Netlify / Cloudflare Pages): the header set uses `REPLACE-*` tokens that your deploy pipeline must substitute before publishing, since these hosts cannot template from an environment at request time |

The set includes a strict CSP (`script-src 'self'`, no inline anything), HSTS
with preload, `frame-ancestors 'none'`, `nosniff`, `Referrer-Policy:
no-referrer`, `Cross-Origin-Opener-Policy: same-origin`, and a locked-down
`Permissions-Policy`. `Cross-Origin-Embedder-Policy` is deliberately not set:
`require-corp` would block the cross-origin fetch that recording replay
depends on. If the UI, the Control Plane, and the object store all sit behind
the same reverse proxy, `connect-src` collapses to `'self'` alone.

`style-src` stays `'self'` with no `'unsafe-inline'`. The built `index.html`
carries no inline `<style>` blocks or `style="…"` attributes; the app's only
inline styling is React's `style={{}}` prop, which writes to the CSSOM
directly and sits outside what CSP's `style-src` governs. `e2e/csp.spec.ts`
loads the authenticated app under this exact policy and asserts zero
violations.

> **Warning:** `connect-src` must list all three origins: the Control Plane,
> the OIDC token endpoint, and the object store. Omit one and the matching flow
> breaks: data loads, login, or recording replay respectively. The container
> derives the list from the endpoints it is given, so name the object store
> there too. Recording replay fetches the still-encrypted object directly from
> the signed URL, never through the API, which is exactly why the object-store
> origin appears here and why no bearer token ever reaches the object store.

## Run the published image

The commands from here on use `TAG`, the release you install. Set it in the
shell you run them from:

```bash
TAG=v1.0.0-rc.2
docker pull "ghcr.io/sessionlayer/dashboard:$TAG"
```

There is no `:latest`. The image is a `linux/amd64` + `linux/arm64` index serving the
release bundle behind unprivileged nginx, on port 8080 as a numeric uid 101,
with `/tmp` its only writable path.

The image bakes in no endpoint. At start it reads them from the environment,
writes them where the bundle reads them, and derives the CSP `connect-src`
from the same values, so one published image serves any deployment:

| Variable | Required | Notes |
|---|---|---|
| `SL_CP_BASE_URL` | yes | the Control Plane REST API |
| `SL_OIDC_ISSUER` | | the authorize and token endpoints are derived from it |
| `SL_OIDC_CLIENT_ID` | | defaults to `sessionlayer-dashboard` |
| `SL_OIDC_AUTHORIZE_ENDPOINT`, `SL_OIDC_TOKEN_ENDPOINT` | | for an issuer that does not use the conventional paths |
| `SL_OIDC_REDIRECT_URI` | | defaults to the console's own origin + `/auth/callback` |
| `SL_OIDC_SCOPE` | | defaults to `openid profile email` |
| `SL_OBJECT_STORE_ORIGIN` | | the object store's origin, space-separated if there are several |

Every endpoint must be `https://` unless its host is loopback. A value that
breaks that rule, or a missing `SL_CP_BASE_URL`, stops the container with the
reason, rather than serve a console that reaches nothing. `SL_CSP_CONNECT_SRC`
and the build-time `VITE_*` names are refused the same way: `connect-src` is
derived, and a `VITE_*` value has no effect on a built bundle.

Verify it before you run it:

```bash
DIGEST=$(docker buildx imagetools inspect "ghcr.io/sessionlayer/dashboard:$TAG" \
  --format '{{json .Manifest}}' | jq -r .digest)

cosign verify "ghcr.io/sessionlayer/dashboard@$DIGEST" \
  --certificate-identity "https://github.com/SessionLayer/Dashboard/.github/workflows/release.yml@refs/tags/$TAG" \
  --certificate-oidc-issuer "https://token.actions.githubusercontent.com"
```

Then the provenance, which needs the GitHub CLI, logged in. Pin it to the
release workflow and the tag, the same identity `cosign verify` checks above.
Without `--signer-workflow` and `--source-ref` the command accepts an
attestation from any workflow in the repository:

```bash
gh attestation verify "oci://ghcr.io/sessionlayer/dashboard@$DIGEST" \
  --repo SessionLayer/Dashboard \
  --signer-workflow SessionLayer/Dashboard/.github/workflows/release.yml \
  --source-ref "refs/tags/$TAG"
```

```bash
docker run -d -p 8443:8080 \
  --read-only --tmpfs /tmp \
  -e SL_CP_BASE_URL=https://cp.example.com \
  -e SL_OIDC_ISSUER=https://idp.example.com \
  -e SL_OBJECT_STORE_ORIGIN=https://s3.example.com \
  "ghcr.io/sessionlayer/dashboard@$DIGEST"
```

Deploy `$DIGEST`, not the tag. [Supply chain](../security/supply-chain.md)
covers reading the image's SBOM and the rest of the release evidence.

To build the image yourself, build the bundle the way the release does first:
`scripts/release-build.sh` builds it inside a digest-pinned Node image, which
needs only Docker and git, and writes `dist/dashboard-dist.tgz`.
`deploy/Dockerfile` builds no bundle; it unpacks that tarball. It takes no
endpoint either, so the result is configured exactly like the published image:

```bash
git clone --depth 1 --branch "$TAG" https://github.com/SessionLayer/Dashboard.git
cd Dashboard
scripts/release-build.sh dist amd64
docker build -f deploy/Dockerfile -t sessionlayer-dashboard .
```

## Deploy on Kubernetes

`deploy/helm/sessionlayer-dashboard` renders a Deployment, a Service, a
ServiceAccount, a PodDisruptionBudget and a NetworkPolicy. It references no
Secret beyond `imagePullSecrets`, because the bundle holds no credential:

```bash
helm install dashboard deploy/helm/sessionlayer-dashboard \
  --namespace sessionlayer \
  --set image.digest="$DIGEST" \
  --set endpoints.cpBaseUrl=https://cp.example.com \
  --set endpoints.oidcIssuer=https://idp.example.com \
  --set 'endpoints.objectStoreOrigins={https://s3.example.com}'
```

`endpoints.*` become the container's `SL_*` variables above:
`endpoints.cpBaseUrl` is `SL_CP_BASE_URL`, `endpoints.oidcIssuer` is
`SL_OIDC_ISSUER`, `endpoints.objectStoreOrigins` is the list
`SL_OBJECT_STORE_ORIGIN` joins, and so on. `endpoints.cpBaseUrl` has no
default, and the chart refuses to render without it. There is no value that
sets `connect-src` by hand, so the policy and the endpoints cannot disagree.
`helm upgrade` with new `endpoints.*` repoints a running Dashboard without a
rebuild.

The chart's NetworkPolicy allows egress to cluster DNS and nothing else, since
the browser fetches the API, the identity provider and the object store
directly. Ingress on the container port is open to the whole cluster by
default, which is what an ingress controller in an arbitrary namespace needs.
Narrow it with `networkPolicy.ingressFromPodSelector` and
`networkPolicy.ingressFromNamespaceSelector` once you know your controller's
labels.

TLS is terminated in front of the pod. The image sends HSTS on every response
and the OIDC flow refuses a cleartext endpoint, so a plain-HTTP ingress in
front of it is a broken deployment, not a relaxed one.
[Deploy with Helm](helm.md) covers what all four charts have in common, and the
static-validation-only status they ship with.

## Log in

Browse to the Dashboard origin and sign in through your IdP. The Dashboard is
an OIDC public client using auth-code + PKCE; tokens live in memory (a page
reload logs you out, deliberately). What you can see and do is governed by
[platform RBAC](../admin-guides/rbac.md): a fresh identity with no role
bindings sees denials, which is default-deny working.

## Verify

```bash
curl -sI https://dashboard.example.com/ | grep -i -e content-security-policy -e strict-transport-security
# expect:
# content-security-policy: default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data:; font-src 'self'; connect-src 'self' https://cp.example.com https://idp.example.com https://s3.example.com; frame-src 'none'; frame-ancestors 'none'; form-action 'self'; base-uri 'self'; object-src 'none'; worker-src 'none'; upgrade-insecure-requests
# strict-transport-security: max-age=63072000; includeSubDomains; preload
```

A missing or empty `connect-src` means the serving layer in front of `dist/`
is not applying `security-headers.conf` (or its equivalent); check the
include before troubleshooting further.

## Next

- [RBAC](../admin-guides/rbac.md)
- [Session recording](../admin-guides/session-recording.md)
- [Authentication](../admin-guides/authentication.md)
- [Production hardening](../security/hardening.md)
