# syntax=ghcr.io/sessionlayer/mirror:docker-dockerfile-1-572cebbc2b15@sha256:572cebbc2b15e6f84c077742952674889cb63cd5e9b80abdffcbe587b6f19183
FROM ghcr.io/sessionlayer/mirror:alpine-3.21-48b0309ca019@sha256:48b0309ca019d89d40f670aa1bc06e426dc0931948452e8491e3d65087abc07d AS fetch
# GW_TAG is the git release tag without the v. compose.yaml sets it; there is
# no default, so a build that names no release fails instead of fetching a
# stale one.
ARG GW_TAG
ARG GW_REPO=SessionLayer/Gateway
ARG COSIGN_VERSION=v3.1.2
ARG COSIGN_SHA256=f7622ed3cf22e55e1ae6377c080979ff77a22da9981c11df222a2e444991e7cf
RUN apk add --no-cache curl
RUN curl -fsSL "https://github.com/sigstore/cosign/releases/download/${COSIGN_VERSION}/cosign-linux-amd64" -o /usr/local/bin/cosign \
 && echo "${COSIGN_SHA256}  /usr/local/bin/cosign" | sha256sum -c - \
 && chmod +x /usr/local/bin/cosign
WORKDIR /dl
# Release assets are named <bin>-<version>-<os>-<arch>, each with a
# <asset>.sigstore.json bundle beside it.
RUN : "${GW_TAG:?set GW_TAG, as compose.yaml does}" \
 && ASSET="sessionlayer-gateway-${GW_TAG}-linux-amd64" \
 && curl -fsSLO "https://github.com/${GW_REPO}/releases/download/v${GW_TAG}/${ASSET}" \
 && curl -fsSLO "https://github.com/${GW_REPO}/releases/download/v${GW_TAG}/${ASSET}.sigstore.json" \
 && cosign verify-blob "${ASSET}" \
      --bundle "${ASSET}.sigstore.json" \
      --certificate-identity "https://github.com/${GW_REPO}/.github/workflows/release.yml@refs/tags/v${GW_TAG}" \
      --certificate-oidc-issuer "https://token.actions.githubusercontent.com" \
 && mv "${ASSET}" sessionlayer-gateway \
 && chmod +x sessionlayer-gateway

# debian-slim, not distroless, so an operator can exec a shell in here with
# coreutils. A throwaway evaluation container, not the product's own hardened
# deploy/Dockerfile, but it runs the Gateway as the same non-root uid 65532.
FROM ghcr.io/sessionlayer/mirror:debian-13-slim-8aa5a7bf5a19@sha256:8aa5a7bf5a1955bddbe7d74fcdd0b91ab30e74362a8b73af672b0481b35b44a0
RUN apt-get update \
 && apt-get install -y --no-install-recommends ca-certificates \
 && rm -rf /var/lib/apt/lists/* \
 && groupadd --gid 65532 nonroot \
 && useradd --uid 65532 --gid 65532 --no-create-home --shell /usr/sbin/nologin nonroot
COPY --from=fetch --chmod=0755 /dl/sessionlayer-gateway /usr/local/bin/sessionlayer-gateway
USER 65532:65532
ENTRYPOINT ["/usr/local/bin/sessionlayer-gateway"]
