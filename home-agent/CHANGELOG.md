# Changelog

## [0.1.0] - 2026-12-21

### Added
- Initial clean-room release of **Home Agent** (`home-agent`), a dual-harness Home Assistant App bundling **Google Antigravity CLI (`agy`)** and **Pi Coding Agent (`pi`)**.
- **Remote multi-session UIs**:
  - **PI WEB** (`pi-web-sessiond` + `pi-web-server`) proxied seamlessly through Home Assistant Ingress at `/pi/`.
  - **Antigravity Remote Control** (`agy --remote-control server run`) that automatically activates as soon as `agy login --no-browser` completes (no App restart required) for remote access via `antigravity.google.com` and Antigravity Mobile (iOS/Android).
  - Optional **Antigravity Local Web Hub** (`agy --hub`).
  - Guaranteed fallback **Web Terminal** (`ttyd` + `tmux`) at `/terminal/`.
  - Unified **Workspace Switcher** landing shell with live service status badges and one-click setup guidance.
- **Home Assistant native tooling**:
  - Runtime-authenticated `hass-mcp` wired into both `agy` and `pi` via `ha-mcp-launch` (never persisting `$SUPERVISOR_TOKEN` to disk).
  - Zero-dependency Python stdlib Home Assistant WebSocket CLI (`ha-ws`).
  - Official Home Assistant CLI (`ha`).
  - AppArmor-safe Git config safety guard (`ha-git-guard`) and regenerated live-HA operational guidelines (`AGENTS.md` + persistent `AGENTS.user.md`).
