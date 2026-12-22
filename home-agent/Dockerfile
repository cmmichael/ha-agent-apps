ARG BUILD_FROM=ghcr.io/home-assistant/amd64-base-debian:trixie
FROM ${BUILD_FROM}

SHELL ["/bin/bash", "-o", "pipefail", "-c"]

ARG BUILD_ARCH=amd64
ARG BUILD_VERSION=dev

# Pinned tool versions and official SHA-256 checksums
ARG NODE_VERSION=22.24.0
ARG NODE_SHA256_AMD64=d97f6cf3dcda8aac8401ffc168b0e6b6debb387a10816752e40e4bc88de33fa2
ARG NODE_SHA256_AARCH64=2c80687029b236cb3db838be270e061391b6cee0bf32ac9aa303a3f15c405152

ARG TTYD_VERSION=1.7.7
ARG TTYD_SHA256_AMD64=8a217c968aba172e0dbf3f34447218dc015bc4d5e59bf51db2f2cd12b7be4f55
ARG TTYD_SHA256_AARCH64=b38acadd89d1d396a0f5649aa52c539edbad07f4bc7348b27b4f4b7219dd4165

ARG HA_CLI_VERSION=6.2.0
ARG HA_CLI_SHA256_AMD64=ab21ef90a4f3b1f3425a81f10555b87cb94aa6ddc00651924af02f82dd0898a6
ARG HA_CLI_SHA256_AARCH64=3ab09aeb4d11b359759ce298133de509eeba7e8a02193256652c3e1d6934480f

ARG HASS_MCP_VERSION=0.6.0
ARG PI_CODING_AGENT_VERSION=1.11.0
ARG PI_WEB_VERSION=1.202612.5

LABEL maintainer="cmmichael" \
      org.opencontainers.image.title="Home Agent for Home Assistant" \
      org.opencontainers.image.description="Google Antigravity (agy) and Pi Coding Agent (pi + PI WEB) with remote multi-session UIs" \
      org.opencontainers.image.source="https://github.com/cmmichael/ha-agent-apps" \
      org.opencontainers.image.licenses="MIT"

ENV DEBIAN_FRONTEND=noninteractive \
    LANG=C.UTF-8 \
    LC_ALL=C.UTF-8 \
    TERM=xterm-256color

# Base OS toolchain, nginx reverse proxy, tmux, gh CLI, Python 3.13, ripgrep, git, and native build tools for node-pty
RUN apt-get update && apt-get install -y --no-install-recommends \
        bash \
        build-essential \
        ca-certificates \
        curl \
        fd-find \
        gh \
        git \
        jq \
        nano \
        nginx \
        openssh-client \
        poppler-utils \
        procps \
        python3 \
        python3-dev \
        python3-pip \
        python3-venv \
        python3-yaml \
        ripgrep \
        sqlite3 \
        tmux \
        vim \
        xz-utils \
    && rm -rf /var/lib/apt/lists/* \
    && ln -sf /usr/bin/fdfind /usr/local/bin/fd \
    && rm -f /etc/nginx/sites-enabled/default

# Install Node.js 22 LTS with SHA-256 verification
RUN set -eu; \
    case "${BUILD_ARCH}" in \
        amd64) NODE_ARCH="x64"; NODE_SHA="${NODE_SHA256_AMD64}" ;; \
        aarch64) NODE_ARCH="arm64"; NODE_SHA="${NODE_SHA256_AARCH64}" ;; \
        *) echo "Unsupported BUILD_ARCH: ${BUILD_ARCH}" >&2; exit 1 ;; \
    esac; \
    curl -fsSL --retry 5 --retry-delay 2 \
        "https://nodejs.org/dist/v${NODE_VERSION}/node-v${NODE_VERSION}-linux-${NODE_ARCH}.tar.xz" \
        -o /tmp/node.tar.xz; \
    echo "${NODE_SHA}  /tmp/node.tar.xz" | sha256sum -c -; \
    tar -xJf /tmp/node.tar.xz -C /usr/local --strip-components=1; \
    rm -f /tmp/node.tar.xz; \
    node --version && npm --version

# Install ttyd static binary with SHA-256 verification
RUN set -eu; \
    case "${BUILD_ARCH}" in \
        amd64) TTYD_ARCH="x86_64"; TTYD_SHA="${TTYD_SHA256_AMD64}" ;; \
        aarch64) TTYD_ARCH="aarch64"; TTYD_SHA="${TTYD_SHA256_AARCH64}" ;; \
        *) echo "Unsupported BUILD_ARCH: ${BUILD_ARCH}" >&2; exit 1 ;; \
    esac; \
    curl -fsSL --retry 5 --retry-delay 2 \
        "https://github.com/tsl0922/ttyd/releases/download/${TTYD_VERSION}/ttyd.${TTYD_ARCH}" \
        -o /usr/local/bin/ttyd; \
    echo "${TTYD_SHA}  /usr/local/bin/ttyd" | sha256sum -c -; \
    chmod 0755 /usr/local/bin/ttyd

# Install Home Assistant Supervisor CLI (`ha`) with SHA-256 verification
RUN set -eu; \
    case "${BUILD_ARCH}" in \
        amd64) HA_SHA="${HA_CLI_SHA256_AMD64}" ;; \
        aarch64) HA_SHA="${HA_CLI_SHA256_AARCH64}" ;; \
        *) echo "Unsupported BUILD_ARCH: ${BUILD_ARCH}" >&2; exit 1 ;; \
    esac; \
    curl -fsSL --retry 5 --retry-delay 2 \
        "https://github.com/home-assistant/cli/releases/download/${HA_CLI_VERSION}/ha_${BUILD_ARCH}" \
        -o /usr/local/bin/ha; \
    echo "${HA_SHA}  /usr/local/bin/ha" | sha256sum -c -; \
    chmod 0755 /usr/local/bin/ha

# Isolated Python venv for Home Assistant MCP server
RUN python3 -m venv /opt/ha-mcp-venv \
    && /opt/ha-mcp-venv/bin/pip install --no-cache-dir \
        "hass-mcp==${HASS_MCP_VERSION}" \
        "pyyaml>=6,<7"

# Install pinned Pi Coding Agent (no lifecycle scripts) and pinned PI WEB (node-pty native build)
RUN npm install -g --no-fund --no-audit --ignore-scripts \
        "@earendil-works/pi-coding-agent@${PI_CODING_AGENT_VERSION}" \
    && npm install -g --no-fund --no-audit \
        "@jmfederico/pi-web@${PI_WEB_VERSION}" \
    && npm cache clean --force \
    && rm -rf /root/.npm /tmp/* \
    && pi --version

# Install Google Antigravity CLI (`agy`) via official installer (verifies release SHA-256 manifest)
RUN set -eu; \
    curl -fsSL --retry 5 --retry-delay 2 https://antigravity.google/cli/install.sh -o /tmp/agy-install.sh; \
    bash /tmp/agy-install.sh -d /usr/local/bin; \
    rm -f /tmp/agy-install.sh; \
    chmod 0755 /usr/local/bin/agy; \
    agy --version

# Copy clean-room Home Agent runtime, switcher UI, and tooling
COPY rootfs/ /

RUN chmod 0755 \
        /usr/local/bin/home-agent-init \
        /usr/local/bin/home-agent-shell \
        /usr/local/bin/ha-mcp-launch \
        /usr/local/bin/ha-ws \
        /usr/local/bin/ha-git-guard \
        /usr/local/share/home-agent/git-hooks/pre-commit \
    && python3 -m compileall -q /usr/local/lib/home-agent \
    && mkdir -p /homeassistant /data /run/home-agent /root/.config \
    && printf '%s\n' "${BUILD_VERSION}" > /etc/home-agent-version

ENV PATH="/usr/local/bin:/data/state/npm-global/bin:${PATH}" \
    npm_config_cache="/data/npm-cache"

WORKDIR /homeassistant

EXPOSE 8099

HEALTHCHECK --interval=30s --timeout=10s --start-period=180s --retries=3 \
    CMD curl -sf http://127.0.0.1:8099/healthz || exit 1

ENTRYPOINT []
CMD ["/usr/local/bin/home-agent-init"]
