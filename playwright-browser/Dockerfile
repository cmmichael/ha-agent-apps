ARG BUILD_FROM=mcr.microsoft.com/playwright:v1.66.1-noble@sha256:6e4815b5ff11cda4a541946976a4d75be8ad3aa034198628327e1e251067d79e
FROM ${BUILD_FROM}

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
