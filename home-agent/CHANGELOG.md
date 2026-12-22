# Changelog

## [0.1.0] - 2026-12-21

### Added
- Initial clean-room release of **Home Agent** (`home-agent`), a dual-harness Home Assistant App bundling **Google Antigravity CLI (`agy`)** and **Pi Coding Agent (`pi` + `PI WEB`)**.
- **Remote multi-session UIs**:
  - **PI WEB** (`pi-web-sessiond` + `pi-web-server`) proxied through Home Assistant Ingress at `/pi/`.
  - Opt-in **Antigravity Remote Control** (`agy --remote-control server run`, disabled by default) for remote access via `antigravity.google.com` and Antigravity Mobile (iOS/Android).
  - Optional **Antigravity Local Web Hub** (`agy --hub`, disabled by default) launched via an Ingress-restricted redirect endpoint without exposing the hub token in `/api/status`.
  - Fallback **Web Terminal** (`ttyd` + `tmux`) at `/terminal/` monitored directly by `/healthz`.
  - Unified **Workspace Switcher** landing shell with live service status badges.
- **Security & reliability hardening**:
  - Restricted nginx port `8099` strictly to Home Assistant Supervisor (`172.30.32.2`) and loopback (`127.0.0.1` / `::1`).
  - Defaulted `enable_agy_remote_control: false` and `agy_default_mode: default` (`agentMode: ""` per Antigravity's official settings schema).
  - Pinned `agy` (`1.6.1-5833254750781440`, SHA-512 verified, no remote install script), `pi-coding-agent`, `pi-web`, and `hass-mcp` versions, and added SHA-256 verification for Node.js, `ttyd`, and `ha` CLI across `amd64` and `aarch64`.
  - Tightened `apparmor.txt` (read-only `/usr/local`), enforced it live in CI with kernel denial checks, and added an `aarch64` Docker Buildx verification job.
  - Added graceful `tmux` pane shutdown signaling and fixed the welcome banner inside `tmux` sessions.
  - Hardened `ha-git-guard` to refuse overwriting an existing `core.hooksPath` without `--force` and expanded token/secret scanning.
- **Home Assistant native tooling**:
  - Runtime-authenticated `hass-mcp` wired into both `agy` and `pi` via `ha-mcp-launch` (never persisting `$SUPERVISOR_TOKEN` to disk).
  - Zero-dependency Python stdlib Home Assistant WebSocket CLI (`ha-ws`), `ha` CLI, and `gh` CLI.
