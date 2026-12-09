# SessionLayer quickstart assets

The runnable single-host evaluation stack for the
[Quickstart guide](../../docs/getting-started/quickstart.md). The guide is the manual for these
files and the test that keeps them honest. Start there.

| File | What it is |
| --- | --- |
| `compose.yaml` | The whole stack: Postgres, SeaweedFS (WORM), Control Plane, Gateway, one node, a stock-OpenSSH client, the one-shot seed |
| `cp.Dockerfile` | Control Plane image: downloads the signed release jar and its Sigstore bundle, verifies both with `cosign` against the expected release-workflow identity, then runs it on a digest-pinned JRE |
| `gateway.Dockerfile` | Gateway image, built the same verify-then-run way from the signed release binary |
| `seed/` | The one-shot provisioning of everything that has no API surface (CA anchors, Gateway enrollment token, admin service account, demo customer recording key) |
| `node/` | The node image: Debian 13 + stock OpenSSH, trusting only the session CA |
| `client/` | A stock OpenSSH client container, so the guide never touches your host SSH setup |
| `tools/` | `decrypt_slrec.py`, the offline decryptor for sealed (`SLREC2`) recordings, which also checks a recording against its Control Plane record; `tests/` runs the SLREC2 test vectors through it, including the shared ones vendored from Contracts into `tests/vectors/` (`contracts.lock`, `scripts/vendor-contracts.sh`) |
| `pg-init/` | Postgres first-boot init (pgcrypto) |
| `seaweedfs/` | `s3.json`, the SeaweedFS S3 identity file holding the dev-only access key the Control Plane uses |

[`scripts/run-quickstart.sh`](../../scripts/run-quickstart.sh) runs every command block of the guide,
as written and in order, against this stack, and checks each block's output against the guide. CI
runs it nightly and on every pull request that touches the guide or these files
(`.github/workflows/quickstart.yml`).

Every third-party image (Postgres, SeaweedFS, and the Debian, Alpine, Corretto and Python bases) is
pulled from the project's mirror, `ghcr.io/sessionlayer/mirror`: a copy of the upstream image at the
same digest, whose tag names the upstream image and tag.

The two component images fetch their artifacts from GitHub Releases at build time, so building this
stack needs egress to `github.com`. A verification failure fails the build; there is no fallback to
an unverified artifact. That is the same verify-then-run path described in
[Supply chain](../../docs/security/supply-chain.md), exercised for real.

Everything binds to `127.0.0.1`, every credential is a labeled dev-only placeholder, and
`docker compose down -v` removes all of it.
