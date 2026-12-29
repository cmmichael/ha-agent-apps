# Changelog

## [0.1.12] - 2026-12-29

### Added
- **In-app Logs & Diagnostics modal (`GET /api/logs`, `POST /api/services/restart`):** Inspect live redacted logs for Supervisor, Antigravity Remote, Antigravity Hub, PI WEB Sessiond/Server, Terminal (`ttyd`), and Nginx directly from the Home Agent topbar, copy logs, and restart individual services without restarting the App.
- **Companion Tools card & Browser Start (`POST /api/browser/start`):** Surfaces live **Playwright Browser** and **Home Assistant MCP** status on the Antigravity card with a one-click **Start / Test** button.
- **Skip Audit button (`POST /api/agy/skip-welcome`):** Lets you skip an in-progress one-time Welcome Audit and bring Antigravity Remote Control online immediately.
- **PI WEB auth setup banner:** Guides you directly to Web UI **Settings** (Gemini API key) or **Terminal** (`pi` → `/login`) whenever no Pi provider credentials are configured yet.
- **Automatic live `AGENTS.user.md` sync & `ha-first-run sync-instructions`:** Edits to `/homeassistant/.home-agent/AGENTS.user.md` now propagate automatically into live `agy` and `pi` instruction files within seconds.
- **CLI upgrades:** Added `ha-git-guard status` and `ha-git-guard uninstall`, `ha-ws --result-only` and `--events N`, `ha-public-hygiene --include-live-ha`, and multi-arch GHCR release workflow (`.github/workflows/publish-images.yml`).

### Security
- **Headless browser relay & CDP hardening (`browser_relay.py`, `browser_cdp.py`):** Blocked Supervisor API path traversal (`/api/hassio*`, `/api/supervisor*`, encoded dot-segments/slashes/NUL), enforced WebSocket frame reassembly & fail-closed non-JSON/binary handling in read-only mode, checked `Origin` vs `Host` against CSRF/CSWSH, rewrote redirect `Location` headers, enforced overlap-safe SSE token scrubbing, and blocked loopback CDP ports (`9222`/`9223`) even when `browser_allow_external` is enabled.
- **Public PR hygiene parser overhaul (`ha-public-hygiene`):** Replaced backtracking shell regexes with quote-aware shell segment parsing and cumulative `cd` tracking so compound commands cannot bypass `/homeassistant` scoping; expanded coverage to `gh pr merge/close`, `gh issue close`, `gh gist edit`, `gh repo create`, `-fbody=`, `-F key=@file`, `< file`, per-commit outgoing diffs, AWS/GitLab/Slack tokens, and rounded+truncated GPS prefixes.
- **Git guard & state permissions:** Hardened `ha-git-guard` to handle submodules, symlinks, BOM/multi-doc YAML, expanded `.storage/` & secret patterns, and existing executable `.git/hooks/pre-commit` hooks; locked `/data/state` and sensitive subdirectories to `0700`; validated `working_directory` and `extra_npm_packages`; disabled `agy` runtime self-updates (`AGY_CLI_DISABLE_AUTO_UPDATE=1`) under read-only `/usr/local/bin`.

### Fixed
- **Supervisor, provisioning & shutdown reliability:** Added `tini` as PID 1, parallel clean shutdown (`agy server stop` + unconditional `tmux` cleanup), `sessiond.sock` readiness polling before starting `pi-web-server`, single-flight background probes for `agy` and browser status, automatic 120s cooldown retry for failed services, atomic file writes across all generated configs/instructions, `/homeassistant/** rwlk` in AppArmor for `git gc`/`repack`, non-blocking boot when `extra_npm_packages` is configured, and `409 Conflict` / strict JSON validation on supervisor API mutations.
- **Web UI fixes:** Fixed default device hostname placeholder (`data.default_hostname`), `failed` status dot precedence, mutually exclusive Antigravity buttons, global dismissible error banner, `/switcher/` base path handling, Settings load guard & Firefox Gemini key masking, tab keyboard navigation & modal focus restoration, and mobile layout polish.
- **Headless browser UX (`ha-browser`):** Added Shadow-DOM-aware `--wait-selector` and layout checks, `Proxy`-based clock freeze, `Target.setAutoAttach` worker/popup allowlist enforcement, fast C-backed Pillow visual diffing, Promise `--wait-js`, font+2×rAF settle, and `SIGTERM` tab cleanup.

## [0.1.11] - 2026-12-23

### Added
- **Inline Antigravity Device Name editor in Web UI:** Made the device name badge (which defaults to the Home Assistant host name such as `homeassistant`) directly editable on the **Google Antigravity** card and clarified the **Device name** setting in the **Settings** modal. Saving updates `userSettings.cliRemoteControlHostname` in `~/.gemini/config/config.json`, safely re-writes it after stopping the running Remote Control process, and restarts Remote Control live so the new name appears immediately under **All devices** in Antigravity Web & Mobile (clearing it reverts to the host default).

## [0.1.10] - 2026-12-22

### Fixed
- **Full Reset Antigravity conversation cleanup (`reset_onboarding`):** Stopped any active local shared server (`agy server stop`) before cleanup and enumerated all saved conversation IDs from `agy conversations list --limit 0` to pass explicitly to `agy conversations clean -y <id...>` (with warning logs on non-zero exit). Previously, bare `agy conversations clean -y` failed silently without a filter, leaving old conversations on disk so first-sign-in welcome audit seeding skipped with `existing_conversations`.

## [0.1.9] - 2026-12-22

### Changed
- **Turbo as default host permission preset:** Changed `DEFAULT_AGY_PERMISSION_PRESET` from `request-review` to `turbo` so fresh installs and **Reset all** default to **⚡ Turbo** (`always-proceed` + `--dangerously-skip-permissions` on the Home Assistant host) while remaining switchable live to **Auto** or **Request Review** in the Web UI. (The one-time first-sign-in Welcome Audit continues to enforce its own strict read-only overlay.)

## [0.1.8] - 2026-12-22

### Changed
- **100% Web-UI-only Settings (empty HA Configuration tab):** Moved all remaining Home Agent configuration options (`default_ui`, `working_directory`, `terminal_theme`, `terminal_font_size`, `terminal_persistence`, `agy_remote_name`, `agy_default_mode`, `agy_default_model`, `enable_agy_hub`, `enable_pi_web`, `pi_web_allowed_hosts`, `gemini_api_key`, `enable_ha_mcp`, `browser_*`, `enable_playwright_mcp`, `extra_npm_packages`, `debug_logging`) into a live-applying **Settings** modal inside the Home Agent Web UI (`GET/POST /api/settings`, persisted atomically in `/data/state/settings.json` with `0600` permissions). Existing `/data/options.json` values from earlier versions migrate automatically on first boot.
- **Empty `config.yaml` options/schema:** Cleared `options: {}` and `schema: {}` in Home Assistant's App Configuration tab, eliminating Supervisor `Got {}` schema errors on upgrade and preventing browser password managers from autofilling saved credentials into `agy_default_model` + `gemini_api_key`.
- **Autofill-proof API key input:** The Web UI **Settings** modal uses masked text inputs with zero `<input type="password">` fields so browser password managers never hijack or overwrite settings.

## [0.1.7] - 2026-12-22

### Changed
- **Sign-in audit checkbox (Web-UI-only):** Replaced the verbose welcome-audit notice box and `auto_seed_welcome` HA Configuration option with a compact, default-on **"Run one-time audit and health check upon sign-in"** checkbox directly beneath **Sign in to Antigravity**, persisted via `/data/state/agy-welcome-pref.json` when signing in (and reset to default-on by **Reset all**).

### Fixed
- **Antigravity hero logo 1px stray line:** Padded the Antigravity SVG `viewBox` (`-2 -2 20 19`) and removed the CSS `drop-shadow` filter on the animated clipped SVG so Chromium's GPU compositor no longer bleeds a 1px horizontal seam at the top/bottom edge during floating animation.

## [0.1.6] - 2026-12-22

### Changed
- **Web-UI-only runtime controls (single source of truth):** Removed duplicate `enable_agy_remote_control` and `agy_permission_preset` options from Home Assistant's App **Configuration** tab (`config.yaml` / `translations/en.yaml`). Both controls are now managed exclusively from the **Home Agent** Web UI (persisted in `/data/state/agy-remote-control.json` and `/data/state/agy-permission-preset.json`, defaulting to Remote Control disabled and `request-review` on fresh installs or after **Reset all**) so the Configuration tab and Web UI can never drift out of sync.

## [0.1.5] - 2026-12-22

### Added
- **One-time read-only Welcome & Home Assistant Audit conversation seeding (`auto_seed_welcome: true`):** On fresh Antigravity sign-in with zero saved conversations, Home Agent runs `ha-first-run seed-agy` sequentially before starting `agy --remote-control server run` so an initial Home Assistant diagnostic audit is ready immediately in Antigravity Web/Mobile. Enforces zero tool calls on the seeded turn (`--mode plan --disable-slash-commands --settings` with `toolPermission: "strict"` and explicit `permissions.deny` rules regardless of host preset), validates multi-line JSON envelopes and `SUCCESS` status, caps persistent failed attempts so Remote Control is never stalled across restarts, and discloses the first-sign-in snapshot next to **Sign in to Antigravity**.
- **Safe full state reset (`POST /api/reset` & `ha-first-run reset --all`):** Added `full_purge: true` mode (explicitly sent by the topbar **Reset all** confirmation modal and `ha-first-run reset --all`; bare `POST /api/reset` defaults safely to `full_purge: false`). Pauses supervisor ticks and cancels/joins any in-flight welcome seed, stops PI WEB daemons before clearing `PI_WEB_DATA_DIR` and restarts them cleanly afterward, purges saved conversations, auth, `gh`/Git state, and re-provisions defaults while strictly preserving `/homeassistant` files, any edited `AGENTS.user.md`, and `/data/state/public-hygiene-denylist.txt`.
- **Persistent global Git config & richer onboarding diagnostics:** Persisted `~/.config/git` (`GIT_CONFIG_GLOBAL=/data/state/git/config`) under `/data/state/git`, set `sharedServer: "attach"` in Antigravity `settings.json`, added aggregate `/backups` summary (counts/dates only) to contextualize `no_current_backup`, detected tracked sensitive files in `/homeassistant` before recommending `ha-git-guard`, and resolved live/persisted Remote Control and permission preset state in `ha-first-run diag`.

### Changed
- Made first-run onboarding hooks (`ha-first-run --agy-session-start`, `pi-extensions/first-run.ts`, `skills/first-run/SKILL.md`, and `AGENTS.template.md`) answer the user's actual request first, skip setup steps for active harnesses, demote unconfigured Pi/PI WEB to low priority when Antigravity is already live, and document inline JSON `ha-ws` syntax.
- `ha-first-run reset --all` now uses a 90s timeout and exits non-zero on server or network failure instead of silently falling back to a marker-only reset.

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
