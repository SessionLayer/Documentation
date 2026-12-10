# syntax=ghcr.io/sessionlayer/mirror:docker-dockerfile-1-572cebbc2b15@sha256:572cebbc2b15e6f84c077742952674889cb63cd5e9b80abdffcbe587b6f19183
# CP_TAG is the git release tag without the v (what the release workflow signed
# as). CP_JAR_VERSION is the jar's own filename version, from pom.xml's <version>.
# They are equal today, but they remain separate build args because nothing
# forces them to agree: the release workflow names the SBOM from the tag and
# the jar from the pom, so an unbumped pom would silently ship a filename
# that disagrees with the tag. compose.yaml sets both. Neither has a default
# here, so a build that names no release fails instead of fetching a stale one.
FROM ghcr.io/sessionlayer/mirror:alpine-3.21-48b0309ca019@sha256:48b0309ca019d89d40f670aa1bc06e426dc0931948452e8491e3d65087abc07d AS fetch
ARG CP_TAG
ARG CP_JAR_VERSION
ARG CP_REPO=SessionLayer/ControlPlane
ARG COSIGN_VERSION=v3.1.2
ARG COSIGN_SHA256=f7622ed3cf22e55e1ae6377c080979ff77a22da9981c11df222a2e444991e7cf
RUN apk add --no-cache curl
RUN curl -fsSL "https://github.com/sigstore/cosign/releases/download/${COSIGN_VERSION}/cosign-linux-amd64" -o /usr/local/bin/cosign \
 && echo "${COSIGN_SHA256}  /usr/local/bin/cosign" | sha256sum -c - \
 && chmod +x /usr/local/bin/cosign
WORKDIR /dl
RUN : "${CP_TAG:?set CP_TAG, as compose.yaml does}" "${CP_JAR_VERSION:?set CP_JAR_VERSION, as compose.yaml does}" \
 && curl -fsSLO "https://github.com/${CP_REPO}/releases/download/v${CP_TAG}/controlplane-${CP_JAR_VERSION}.jar" \
 && curl -fsSLO "https://github.com/${CP_REPO}/releases/download/v${CP_TAG}/controlplane-${CP_JAR_VERSION}.jar.sigstore.json" \
 && cosign verify-blob "controlplane-${CP_JAR_VERSION}.jar" \
      --bundle "controlplane-${CP_JAR_VERSION}.jar.sigstore.json" \
      --certificate-identity "https://github.com/${CP_REPO}/.github/workflows/release.yml@refs/tags/v${CP_TAG}" \
      --certificate-oidc-issuer "https://token.actions.githubusercontent.com"

FROM ghcr.io/sessionlayer/mirror:amazoncorretto-25-headless-770e291fe5d1@sha256:770e291fe5d1bc20254c49489a6762095fa93937c11fa5e7408c3a3e4e04931e
ARG CP_JAR_VERSION
COPY --from=fetch /dl/controlplane-${CP_JAR_VERSION}.jar /app/controlplane.jar
EXPOSE 8080 9443
ENTRYPOINT ["java", "-jar", "/app/controlplane.jar"]
