# Changelog

## [0.1.4] - 2026-12-22

### Added
- **PI WEB logo & live stats:** Added the official 3-block **Pi** logo to the **PI WEB** tab and workspace card, plus asynchronous local probing of PI WEB's `/api/status`, `/api/projects`, and Pi session store to display **Active Sessions**, **Saved Sessions**, **Projects**, and **Server Uptime**.
- **Topbar Reset All button (`POST /api/reset`):** Added a two-click **Reset all** control in the header bar to sign out of Antigravity, clear runtime overrides (`agy-remote-control.json`, `agy-permission-preset.json`) and the `first-run` completion marker, and return immediately to the first-time onboarding screen.

### Changed
- Removed the unrelated bottom diagnostics strip from the **PI WEB** card and replaced it with a minimal version footer (`Home Agent vX.Y.Z · agy ... · pi ...`) centered below the cards.

## [0.1.3] - 2026-12-22

### Added
- **Host-default Antigravity permission preset (`agy_permission_preset`):** Added an opt-in `request-review` (default) / `auto` / `turbo` host preset in Home Assistant App Configuration and a live **Host Default Permission Preset** switcher (`POST /api/agy/permission-preset`) in the signed-in Home Agent UI.
  - Selecting **Turbo** writes `toolPermission: "always-proceed"`, `allowNonWorkspaceAccess: true`, `artifactReviewPolicy: "always-proceed"`, `enableTerminalSandbox: false`, `agentMode: "accept-edits"` (when default), trusts `working_directory`, and runs `agy --dangerously-skip-permissions --remote-control server run` so remote sessions inherit Turbo automatically on the Home Assistant host.

## [0.1.2] - 2026-12-22

### Changed
- **Refreshed Home Agent UI:** Added the **Home Agent** logo in the header and favicon, replaced the signed-out state with a focused hero screen featuring an animated **Google Antigravity** logo and large **Sign in to Antigravity** CTA button, and polished dark, light, and mobile layouts.
- **Signed-in identity, live stats & Sign out:** Added `POST /api/agy/logout` (`agy logout`), parsed the signed-in account from `agy login --status`, and surfaced directly available live stats (**Open Conversations**, waiting count, **Saved Threads**, **Active Turns**, and **Remote Uptime**) along with a two-click **Sign out** control.

## [0.1.1] - 2026-12-22

### Added
- **One-click Antigravity setup & primary UI:** Made **Antigravity** the primary default tab (with **PI WEB** as the secondary workspace) and replaced manual setup instructions with a one-click **Sign in & Start Antigravity** button that launches `agy login --no-browser` inside an embedded sticky `tmux` terminal, enables Remote Control on opt-in, and automatically moves the terminal to the background once connected.
- **Transparent 256×256 App icon & logo** (`icon.png` / `logo.png`) for light and dark Home Assistant themes.
- **Headless browser tooling (`ha-browser`):** Call-time Supervisor discovery & on-demand startup for companion **Playwright Browser**, temporary browser-only no-cache static server, read-only-by-default server-side token-injecting Home Assistant HTTP/WebSocket relay (split Core frontend + Supervisor API), full subresource + WebSocket host allowlist, visual PNG diffing, deterministic time/animation freeze, layout checks, and optional pinned `@playwright/mcp@0.0.88` (off by default).
- **Portable `first-run` onboarding skill (`ha-first-run`):** Installed for `agy`, `pi`, and `~/.agents/skills/` with `SessionStart` / `before_agent_start` init hooks for self + Home Assistant diagnostics, remote setup guidance, and initial suggestions.
- **Public PR hygiene guards (`ha-public-hygiene`):** Fail-closed `agy` `PreToolUse` and `pi` `tool_call` hooks blocking PII, secrets, and originating-instance references on outbound `git` / `gh` commands.
- Documented recommended Home Assistant App Controls (**Start on boot**, **Watchdog**, **Auto update**, **Show in sidebar**) in `DOCS.md` and `README.md`.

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
