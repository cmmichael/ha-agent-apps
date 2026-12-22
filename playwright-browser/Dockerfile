# Hardcoded multi-arch OCI index digest (resolves to pinned amd64 & arm64 Playwright Ubuntu Noble images).
# Intentionally does not use FROM ${BUILD_FROM} / build.yaml because Home Assistant Supervisor's
# RE_DOCKER_IMAGE_BUILD rejects single-segment registry paths like mcr.microsoft.com/playwright.
FROM mcr.microsoft.com/playwright:v1.66.1-noble@sha256:6e51ecafc37cbc4a35e851b5610767561f89e7f0de7d2e91032b74a24f854199

SHELL ["/bin/bash", "-o", "pipefail", "-c"]

ARG BUILD_VERSION=dev

LABEL maintainer="cmmichael" \
      org.opencontainers.image.title="Playwright Browser for Home Assistant" \
      org.opencontainers.image.description="Headless Chromium with SwiftShader software WebGL exposing CDP strictly on the internal Home Assistant App network" \
      org.opencontainers.image.source="https://github.com/cmmichael/ha-agent-apps" \
      org.opencontainers.image.licenses="MIT"

ENV DEBIAN_FRONTEND=noninteractive \
    LANG=C.UTF-8 \
    LC_ALL=C.UTF-8

# Install python3 (for the lightweight CDP Host-rewriting bridge and Supervisor options parser) and curl (healthcheck)
RUN apt-get update && apt-get install -y --no-install-recommends \
        ca-certificates \
        curl \
        python3 \
    && rm -rf /var/lib/apt/lists/*

COPY rootfs/ /

RUN chmod 0755 /usr/local/bin/playwright-browser-init \
    && printf '%s\n' "${BUILD_VERSION}" > /etc/playwright-browser-version

# Internal App-network CDP port only; never map this port to the host.
EXPOSE 9222

HEALTHCHECK --interval=30s --timeout=10s --start-period=30s --retries=3 \
    CMD curl -sf http://127.0.0.1:9222/json/version || exit 1

ENTRYPOINT []
CMD ["/usr/local/bin/playwright-browser-init"]
