# Supply chain

Every SessionLayer release ships with the evidence you need to prove that
what you run is what the public CI built from the public source: SLSA
provenance, a keyless Sigstore signature, an SBOM, and a reproducible-build
gate. This guide shows you how to verify a release, and, for the Agent, how
nodes verify themselves before every run and update.

A release has three artifact classes. The GitHub Release holds the jar, the
binaries and the static bundle. GHCR holds one container image and one Helm
chart per component. The release assets and the images carry all of that
evidence; a chart carries a keyless signature:

| Component | Image | Chart |
|---|---|---|
| Control Plane | `ghcr.io/sessionlayer/controlplane` | `oci://ghcr.io/sessionlayer/charts/sessionlayer-controlplane` |
| Gateway | `ghcr.io/sessionlayer/gateway` | `oci://ghcr.io/sessionlayer/charts/sessionlayer-gateway` |
| Agent | `ghcr.io/sessionlayer/agent` | `oci://ghcr.io/sessionlayer/charts/sessionlayer-agent` |
| Dashboard | `ghcr.io/sessionlayer/dashboard` | `oci://ghcr.io/sessionlayer/charts/sessionlayer-dashboard` |

Each image is a multi-arch index covering `linux/amd64` and `linux/arm64`,
tagged with the release tag (`v1.0.0`) and nothing else. No `:latest`, `:1` or
`:1.0` is published: a floating tag is a reference whose bytes change under
you, which is the one thing every other control on this page exists to
prevent. A chart's version is the release version without the `v` (`1.0.0`),
and its `appVersion` is the image tag it installs by default.

What the evidence is:

| Evidence | What it proves | Format | Where |
|---|---|---|---|
| SLSA provenance (Build L2) | which repository, workflow, and tag built the artifact | Sigstore attestation bundle | release asset; registry attestation |
| Keyless cosign signature | the artifact is signed by that CI identity, no signing key exists at rest, anywhere | Sigstore bundle | release asset; registry signature (images and charts) |
| Signed `SHA256SUMS` | the checksum of every release asset, signed and covered by the provenance like the assets themselves | text file plus Sigstore bundle | release asset |
| CycloneDX SBOM | the full dependency inventory of the built application (itself signed and attested) | CycloneDX JSON | release asset |
| SPDX SBOM | what a scanner finds in the built image, one document per platform | in-toto attestation | image index |
| Reproducible double-build | the release pipeline builds twice in clean trees and fails on any digest drift | release-gate check | binaries and jar |

The two SBOM formats answer different questions and neither replaces the
other. The CycloneDX document inventories the dependencies the application
was compiled or bundled from; the SPDX document inventories the packages
present in the image you pull, base layers included.

Signing is keyless: the CI's ephemeral GitHub OIDC identity gets a
short-lived certificate from Fulcio, and the signing event is logged to
Rekor. There is no long-lived signing key to steal, so the thing you verify
is an identity: `SessionLayer/<repo>`'s release workflow, on a version tag,
via GitHub's issuer.

> **Note:** provenance is SLSA Build L2 (attestation minted in the build
> job), not L3, and no hermeticity is claimed. Transparency is proven by
> Rekor's signed timestamp, not a Merkle
> inclusion proof; a bundle missing the timestamp fails closed. Both are
> documented accepted limits, see the [trust model](trust-model.md).

## Release assets

A binary is named `<bin>-<version>-<os>-<arch>`. The jar and the Dashboard
bundle run on any platform, so they carry no `<os>-<arch>`:

| Repository | Artifact | SBOM |
|---|---|---|
| `SessionLayer/ControlPlane` | `controlplane-<version>.jar` | `controlplane-<version>-sbom.cdx.json` |
| `SessionLayer/Gateway` | `sessionlayer-gateway-<version>-linux-amd64` | `sessionlayer-gateway-<version>-linux-amd64.cdx.json` |
| `SessionLayer/Agent` | `sessionlayer-agent-<version>-linux-amd64` | `sessionlayer-agent-<version>-linux-amd64.cdx.json` |
| `SessionLayer/Dashboard` | `dashboard-<version>-dist.tgz` | `dashboard-<version>-sbom.cdx.json` |

Every release also carries:

- `SHA256SUMS`, the checksums of the artifact and its SBOM;
- a `<file>.sigstore.json` cosign bundle beside each of those three files;
- one provenance bundle covering all three, named after the artifact's base
  name: `controlplane-<version>.provenance.sigstore.json`,
  `sessionlayer-gateway-<version>.provenance.sigstore.json`,
  `sessionlayer-agent-<version>.provenance.sigstore.json` or
  `dashboard-<version>.provenance.sigstore.json`.

## Cutting a release

Each repo's `.github/workflows/release.yml` releases the version a `v*` tag
names, and the tag push is the trigger. A manual run (`workflow_dispatch`) is
a dry run of the version in the manifest: every build, gate and preflight
check runs, and nothing is signed, attested, created or pushed. Run it before
you tag.

The pipeline stops at the first failing job:

| Job | What it does |
|---|---|
| `preflight` | The tag is `vX.Y.Z`, or `vX.Y.Z` with `-alpha.N`, `-beta.N` or `-rc.N`, and above every other `v*` tag. The manifest version (`pom.xml`, `Cargo.toml` or `package.json`) equals it, the chart's `version` equals it, and the chart's `appVersion` is the tag. No image or chart exists for it yet. |
| `release` | Builds the artifact twice and fails on any digest drift, checks that the artifact embeds the tag's version, writes the SBOM and `SHA256SUMS`, signs each, attests provenance over all three, verifies them the way an operator does, and uploads them to a draft release. |
| `image` | Pushes the multi-arch image as exactly the tag, signs it, and attests its provenance. |
| `verify` | Checks the image's signatures (the index and every platform manifest), its provenance pinned to this workflow and tag, a non-empty SBOM per platform, exactly `amd64` and `arm64`, the version label and the version the binary or jar reports, exact-version tags only in the repository, and an anonymous pull. |
| `chart` | Pushes the Helm chart to `oci://ghcr.io/sessionlayer/charts` and signs it. |
| `verify-chart` | Checks the chart's signature, that its version resolves to the pushed digest, and an anonymous `helm pull`. |
| `publish` | Turns the draft into the release. A prerelease tag (`-alpha.N`, `-beta.N`, `-rc.N`) is published as a prerelease and never as latest. |

Before tagging:

1. Bump the manifest version, the chart's `version` and its `appVersion` in
   one PR, merged on green `ci.yml`. `ci.yml` runs the same version check on
   every change, so a bump that misses a file fails at review, and the
   `preflight` job refuses it again at release time. The check is not
   cosmetic for the Agent: its anti-rollback floor is the *running* binary's
   embedded version, unless `--current-version` overrides it, so a binary
   whose embedded version lagged its tag would accept a wider range of
   downgrades than the tag implies.
2. For `ControlPlane`, keep the pinned Corretto build (`CORRETTO_VERSION` and
   `CORRETTO_SHA256` in `release.yml`) in lockstep with any deliberate bump, and
   in lockstep with `deploy/Dockerfile`: a floating minor version drifts the
   jar's `Build-Jdk-Spec` manifest entry across patch releases and breaks the
   reproducibility gate. The JDK is fetched by URL and verified against that
   checksum rather than resolved by an action, because `setup-java` cannot
   express a Corretto build exactly - it parses the version as SemVer and
   Corretto's is five parts.
3. `git tag -a vX.Y.Z -m "..." && git push origin vX.Y.Z`, then watch the
   `release` workflow run to completion. Until `publish` runs, the release is
   a draft that only accounts with push access can see.
4. If the run fails, fix the root cause on `main` (normal PR, green `ci.yml`)
   and cut the next version. One version is one set of bytes: a job that
   creates something (a release, an image tag, a chart version) refuses to run
   when it already exists, so a failed release is never repaired in place.
   The verify jobs create nothing, so re-running a failed run's failed jobs is
   how it continues once the cause was outside the pipeline, such as a new
   GHCR package that the owner had not yet made public. Do not try to delete
   or re-push the tag: every repo carries a `protect-release-tags` ruleset
   (`refs/tags/v*`, blocking `update` and `deletion`, no bypass actors,
   including admins) that makes GitHub itself refuse it. A failed tag, and the
   draft it may leave, are the pipeline's own record that a defect was caught
   before anyone could have trusted it.

Every repository also has GitHub's immutable releases enabled. Once a release
is published, its assets cannot be added, changed or deleted, and its tag
cannot be moved. A draft can still change, which is why the pipeline uploads
to a draft and publishes only after everything has been verified.

> **Note:** tag protection makes a published `vX.Y.Z` tag immutable, once
> it exists, it cannot be moved to point at different bytes or deleted and
> recreated. It does not bind the signed identity to a commit's content.
> Fulcio's GitHub Actions certificate names the ref that ran the workflow
> (`.../release.yml@refs/tags/vX.Y.Z`), not a commit SHA, so a brand-new
> tag name pushed at an attacker-chosen commit still produces a
> policy-satisfying signature under that same identity pattern. The
> ruleset stops a tag from being moved, not a new tag from being created.
> Tag immutability is what makes a published, already-verified release
> durable; it is not a substitute for verifying which commit a release you
> have not vetted yet actually came from (`git show vX.Y.Z`, or the SLSA
> provenance's build materials).

## Verify any release artifact

The commands on this page use `v1.0.0` as the release tag; substitute the one
you are installing. Download the artifact, its `.sigstore.json` bundle, and
`SHA256SUMS` with its bundle from the GitHub Release. Then verify with the
GitHub CLI, against the repository's attestations, pinned to the release
workflow and the tag. The bare `gh attestation verify <file> --repo
SessionLayer/Agent` form only confirms that some workflow in that repository
attested the file; a real install uses the strict form:

```bash
TAG=v1.0.0
ASSET=sessionlayer-agent-${TAG#v}-linux-amd64

gh attestation verify "$ASSET" --repo SessionLayer/Agent \
  --signer-workflow SessionLayer/Agent/.github/workflows/release.yml \
  --source-ref "refs/tags/$TAG"
```

Or with cosign, pinning the exact workflow identity the release pipeline
signs as:

```bash
cosign verify-blob "$ASSET" \
  --bundle "$ASSET.sigstore.json" \
  --certificate-identity "https://github.com/SessionLayer/Agent/.github/workflows/release.yml@refs/tags/$TAG" \
  --certificate-oidc-issuer "https://token.actions.githubusercontent.com"
```

```text
Verified OK
```

Both commands reject what they should: a byte-flipped copy of the binary
fails cosign's signature check, and re-running either command with a
different repo or tag in the identity or `--source-ref` fails the identity
match rather than silently passing.

The same pattern applies to the Gateway, Control Plane, and Dashboard
artifacts and their SBOMs: change the repository and the file name from
[Release assets](#release-assets).

`SHA256SUMS` is signed and attested like the artifacts, so one verified
signature on it, followed by a checksum check, covers every file it lists:

```bash
cosign verify-blob SHA256SUMS \
  --bundle SHA256SUMS.sigstore.json \
  --certificate-identity "https://github.com/SessionLayer/Agent/.github/workflows/release.yml@refs/tags/$TAG" \
  --certificate-oidc-issuer "https://token.actions.githubusercontent.com"
sha256sum -c SHA256SUMS
```

```text
Verified OK
sessionlayer-agent-1.0.0-linux-amd64: OK
sessionlayer-agent-1.0.0-linux-amd64.cdx.json: OK
```

Verify the signature before trusting the checksums. An unverified
`SHA256SUMS` is exactly as forgeable as the files next to it, and
`sha256sum -c` against it proves only that the two agree.

## Verify a container image

An image's signature and attestations live in the registry beside it, so
there is nothing to download first: resolve the tag to a digest, then check
everything against that digest.

```bash
TAG=v1.0.0
DIGEST=$(docker buildx imagetools inspect "ghcr.io/sessionlayer/gateway:$TAG" \
  --format '{{json .Manifest}}' | jq -r .digest)

cosign verify "ghcr.io/sessionlayer/gateway@$DIGEST" \
  --certificate-identity "https://github.com/SessionLayer/Gateway/.github/workflows/release.yml@refs/tags/$TAG" \
  --certificate-oidc-issuer "https://token.actions.githubusercontent.com"
```

The identity is the binary one with the repository swapped:
`SessionLayer/ControlPlane`, `SessionLayer/Gateway`, `SessionLayer/Agent`,
`SessionLayer/Dashboard`. Signing is recursive, so the per-platform manifest
your node resolves the index to verifies under that same identity, not only
the index you asked about.

Then the provenance pushed alongside it, which names the workflow, tag and
commit that produced this exact digest:

```bash
gh attestation verify "oci://ghcr.io/sessionlayer/gateway@$DIGEST" \
  --repo SessionLayer/Gateway \
  --signer-workflow SessionLayer/Gateway/.github/workflows/release.yml \
  --source-ref "refs/tags/$TAG"
```

> **Note:** if `docker buildx imagetools inspect` cannot read the index, log
> in to `ghcr.io` first with a token carrying `read:packages`. A registry
> permission error and a missing image look alike from the client side.

### Read the SBOM

The build attaches one SPDX document per platform to the index as an in-toto
attestation. Read it out of the registry without pulling the image:

```bash
docker buildx imagetools inspect "ghcr.io/sessionlayer/gateway@$DIGEST" \
  --format '{{json .SBOM}}' \
  | jq -r '.. | objects | select(has("packages")) | .packages[]
           | "\(.name) \(.versionInfo // "")"' | sort -u
```

It covers what a scanner finds in the image that ships, base layers included.
For the application's own dependency tree, use the CycloneDX SBOM attached to
the GitHub Release.

### Confirm the architectures

```bash
docker buildx imagetools inspect "ghcr.io/sessionlayer/gateway@$DIGEST" \
  --format '{{json .Manifest}}' \
  | jq -r '.manifests[].platform | "\(.os)/\(.architecture)"' | sort -u
```

Expect `linux/amd64` and `linux/arm64`, alongside `unknown/unknown` entries.
Those last ones are not architectures. An attestation manifest carries that
platform by convention, and they hold the SBOM and provenance read above.

### Pin the digest, not the tag

A published git tag cannot be moved: every repository carries a ruleset that
blocks `update` and `deletion` on `refs/tags/v*`, with no bypass. A registry
tag has no such protection. Re-pushing `vX.Y.Z` points it at different bytes
and leaves nothing behind to notice. Deploy the digest you verified, and a
substituted image fails to pull instead of starting:

```yaml
image: ghcr.io/sessionlayer/gateway@sha256:<the digest cosign verified>
```

The Helm charts take that digest directly as `image.digest`, which wins over
`image.tag` whenever both are set ([Deploy with Helm](../installation/helm.md)).

> **Warning:** the release pushes the image before it verifies it. A run that
> fails its own verification step therefore leaves an image in the registry
> that the pipeline refused to certify, under a tag that exists, while the
> GitHub Release stays a draft and no chart is pushed. That the tag resolves
> is not evidence of anything; the `cosign verify` above is.

The verification the release runs on itself asserts values rather than exit
codes: at least one signature on the index and on every platform manifest,
`gh attestation verify` passing for this workflow and tag, the index
containing exactly `amd64` and `arm64`, an SBOM attestation with a non-zero
component count for every platform, and the tag's version in each platform's
label and in what its binary or jar reports. Each is the check that would
catch an empty index, an unsigned image, an SBOM with nothing in it, or an
image built from the wrong version.

## Verify a Helm chart

A chart is an OCI artifact signed by the same release workflow as the image,
so it verifies the same way: resolve its version (the tag without the `v`) to
a digest, then verify that digest. `helm` prints the digest of every OCI chart
it reads:

```bash
TAG=v1.0.0
CHART=oci://ghcr.io/sessionlayer/charts/sessionlayer-gateway

CHART_DIGEST=$(helm show chart "$CHART" --version "${TAG#v}" 2>&1 \
  | sed -n 's/^Digest: *//p')

cosign verify "ghcr.io/sessionlayer/charts/sessionlayer-gateway@$CHART_DIGEST" \
  --certificate-identity "https://github.com/SessionLayer/Gateway/.github/workflows/release.yml@refs/tags/$TAG" \
  --certificate-oidc-issuer "https://token.actions.githubusercontent.com"
```

The chart's own default image is the release tag, and `image.digest` is how
you pin the image digest you verified above. The chart and the image are
separate signatures: verify both.

## The Agent: verify-before-run and verify-before-update

The Agent runs on every node, so it gets the strongest treatment: a
built-in offline verifier that checks a candidate binary against a pinned
Sigstore trust root, with no network access, failing closed on any miss.
What it enforces, in order: the signing certificate chains to the pinned
Fulcio roots and carries a Certificate Transparency proof (a trust root that
pins no CT-log keys is refused outright, so the check cannot be switched off
by omission); a pinned-key Rekor signed timestamp proves the signing
was logged (and is the only clock the verifier trusts); the identity
matches the `SessionLayer/Agent` release workflow policy exactly; and both
the signature and the provenance bind the candidate's exact digest.

### 1. Pin the trust root (once, per fleet)

```bash
cosign trusted-root create --with-default-services > trusted_root.json
sha256sum trusted_root.json    # pin this digest in your config management
```

> **Warning:** this command needs cosign **v3.0.4 or newer**, which is where
> `--with-default-services` was added. Everything earlier rejects it outright
> with `Error: unknown flag: --with-default-services` - being on the 3.x line
> is not enough, since the flag only exists from 3.0.4 on.
> On a version that has the flag, it is still required: without it, `cosign
> trusted-root create` silently emits an empty stub
> (`{"mediaType":"..."}`, 74 bytes), no error, only a trust root with no
> Fulcio/Rekor/CTFE/TSA material, which `sessionlayer-agent verify` would
> then refuse everything against. With the flag, the command produces a
> genuine ~5.7 KB root with populated
> `certificateAuthorities`/`tlogs`/`ctlogs`/`timestampAuthorities`.

The digest pin is the primary control: the tool deliberately never fetches
or refreshes trust material itself. Refresh and re-pin quarterly and
whenever Sigstore announces a key rotation. If verification starts failing
fleet-wide right after a Sigstore rotation, that is the stale-root symptom:
refresh, re-pin, redeploy, never disable verification. (A single node
failing means its local file is corrupt or missing.)

### 2. Verify a downloaded binary

The verifier takes the binary, its cosign bundle and the release's provenance
bundle, all three from the GitHub Release:

```bash
sessionlayer-agent verify \
  --binary        ./sessionlayer-agent-1.0.0-linux-amd64 \
  --blob-bundle   ./sessionlayer-agent-1.0.0-linux-amd64.sigstore.json \
  --provenance    ./sessionlayer-agent-1.0.0.provenance.sigstore.json \
  --trusted-root  ./trusted_root.json
```

```text
VERIFIED sha256:<digest> identity=https://github.com/SessionLayer/Agent/.github/workflows/release.yml@refs/tags/v1.0.0
```

Exit 0 means trusted. Exit 2 means `REFUSED`: do not run it. A tampered
binary, a signature from the wrong repository or workflow, a forged chain, or
a timestamp not bound to this artifact all exit 2.

### 3. Update through the verifier

```bash
sudo sessionlayer-agent update \
  --candidate     ./sessionlayer-agent-1.0.1-linux-amd64 \
  --install-to    /usr/local/bin/sessionlayer-agent \
  --blob-bundle   ./sessionlayer-agent-1.0.1-linux-amd64.sigstore.json \
  --provenance    ./sessionlayer-agent-1.0.1.provenance.sigstore.json \
  --trusted-root  ./trusted_root.json
```

`update` verifies first and then atomically installs the exact bytes it
verified, never a re-read of the candidate path, so a concurrent swap of
the file cannot smuggle unverified content into place.

> **Warning:** anti-rollback is on by default: a validly signed but older
> release is refused (its version comes from the signed tag, so it cannot
> be forged). `--allow-downgrade` overrides it for a deliberate, audited
> rollback only. A routine pipeline that passes `--allow-downgrade`
> defensively, as a precaution, has reopened the downgrade attack.

### 4. Verify-before-run, at every start

Have the daemon prove its own binary before touching any credential:

```bash
sessionlayer-agent run --node-name web-02 \
  --join-method token --join-token-file /etc/sessionlayer/join-token \
  --cp-endpoint https://cp.example.com:9443 \
  --bootstrap-ca-file /etc/sessionlayer/cp-ca.pem \
  --verify-self \
  --self-blob-bundle   /etc/sessionlayer/agent.sigstore.json \
  --self-provenance    /etc/sessionlayer/agent.provenance.sigstore.json \
  --self-trusted-root  /etc/sessionlayer/trusted_root.json
```

The two `--self-*` bundles are the binary's own `.sigstore.json` and the
release's provenance bundle, copied to those paths at install. With
`--verify-self`, a binary that was tampered with after install never gets as
far as loading a credential: startup fails closed with exit 1 and the log line
`self-verification failed - refusing to run (verify-before-run)`. Exit 1 also
covers ordinary startup failures, so alert on that line rather than on the
exit code alone. Bake these flags into your unit file or DaemonSet (see the
[Agent runbook](../operations/agent-runbook.md) for the full exit-code
contract).

For a private Sigstore deployment, the pinned identity policy (issuer,
workflow SAN, source repository) is overridable on `verify` with the
`--expect-*` flags. A private Sigstore that runs no CT log also needs
`--no-require-ct`, which `verify` accepts only together with an `--expect-*`
flag: the pinned SessionLayer identity always requires CT. A relaxed check
prints `ct=not-required` at the end of its `VERIFIED` line, so it cannot pass
for the default one. Run `sessionlayer-agent verify --help` for the set.

## Reproducing a build independently

Each release's double-build gate proves the pipeline reproduces itself. An
independent rebuild also needs the build environment, and the C toolchain and
libc are part of it: the remap rules in `RUSTFLAGS` address paths, not the
startup objects and static archives the host's gcc and glibc put into the
binary.

**The Agent** is built inside a build image pinned by digest. The release
workflow runs `scripts/release-build.sh`, which builds in
`rust:<toolchain>-slim-trixie@sha256:…`. The image fixes the Rust toolchain
(it must equal `rust-toolchain.toml`) and the gcc and glibc it links with.
`protoc` comes from a fixed Debian snapshot. The build runs twice in fresh
containers, and the release fails unless both digests match; the release notes
name the image. The script and its digest are part of the tagged commit, and
the release's provenance attests that commit. To reproduce a release:

```bash
git clone --depth 1 --branch v1.0.0 https://github.com/SessionLayer/Agent.git
cd Agent
scripts/release-build.sh ./out          # needs Docker; prints the digest
sha256sum ./out/sessionlayer-agent      # equals the released binary's
```

First check that the clone's `git rev-parse HEAD` is the commit the release's
provenance attests (`gh attestation verify --format json` shows it as
`sourceRepositoryDigest`).

**The Gateway and the Control Plane jar** are still built on the release
workflow's runner. To reproduce them, match its preconditions:

- the toolchain the tag pins, and the committed lockfile with `--locked`;
- the release tag's commit timestamp as `SOURCE_DATE_EPOCH`;
- the same `protoc`;
- the runner's base image, which the release job's log names (`Runner Image`);
- for the Control Plane jar, the pinned Corretto JDK build.

> **Warning:** the runner image is a moving input for these two. GitHub moved
> `ubuntu-latest` from Ubuntu 24.04 to 26.04 between two SessionLayer
> rehearsals, and the C startup objects in the binaries changed with it (GCC
> 15.2, `amd64v3` packages) without a commit in any repository. A rebuild in a
> different base image differs in exactly those bytes. That is why the Agent
> moved into a pinned build image.

The gate covers artifacts, not images. Nothing rebuilds an image digest twice
and compares, so an image is signed and attested but not reproducible in this
sense. The JDK pin is also narrower than it reads: it fixes the JDK that
compiles the Control Plane jar, while the JVM the image ships is pinned
separately, by digest, in `deploy/Dockerfile`. They are deliberately the same
Corretto build, but that is two pins kept in step by hand, not one thing checked
by a gate.

## SBOMs

Every release attaches a CycloneDX SBOM per artifact (spec 1.5 for the two
Rust components, the tooling maximum, and 1.6 for the JVM and npm ones),
signed and provenance-attested like the artifact itself. Every image carries
an SPDX document per platform as a registry attestation, covering the shipped
filesystem rather than the source dependency tree. Feed both to your
vulnerability-management tooling; the platform's own dependency posture is
pinned toolchains, committed lockfiles, an exact-match license allow-list,
and a hard ban on the OpenSSL C stack in the Rust components.

## Test and build images

Every third-party image a build, a test or a compose file pulls is pinned by
the digest of its tag's multi-platform index, with the tag kept beside it for
the reader and for Dependabot (`debian:13-slim@sha256:...`). A moved,
re-pushed or deleted tag cannot change what CI tests or what the quickstart
runs. In every repository, `scripts/check-image-pins.sh` runs in the `gate`
job and fails on a new reference without a digest: Dockerfile `FROM` lines
and their image `ARG` defaults, `# syntax=` lines, `image:` and `container:`
in YAML, `uses: docker://` steps, and Testcontainers images in test code.
Images built in the same checkout are exempt, and so are SessionLayer's own
released images, which manifests name by release tag.

Dependabot moves the tag and digest of the base images in the Dockerfiles and
compose files it tracks. It does not update the BuildKit frontend that a
`# syntax=docker/dockerfile:1@sha256:...` line names. Refresh those by hand
when you refresh the base images: resolve the current digest, then put it in
every `# syntax=` line (`deploy/Dockerfile` in ControlPlane and Dashboard,
`examples/quickstart/cp.Dockerfile` and `gateway.Dockerfile` here):

```bash
docker buildx imagetools inspect docker/dockerfile:1 \
  --format '{{json .Manifest}}' | jq -r .digest
```

## Next

- [Production hardening](hardening.md): trust-root pinning as a go-live
  precondition.
- [Agent runbook](../operations/agent-runbook.md): exit codes and the
  fleet-wide-failure symptom.
- [Trust model](trust-model.md): the SET-only transparency and L2 limits,
  in context.
- [Upgrades](../operations/upgrades.md): rolling verified updates through a
  fleet.
