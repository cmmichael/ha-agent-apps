# Home Agent

Run **Google Antigravity (`agy`)** and **Pi Coding Agent (`pi` + `PI WEB`)** inside Home Assistant OS to author automations, inspect live entities and dashboards, debug integrations, and work remotely from any browser or phone.

## Highlights

- **Dual AI Harness in One App:** Both **Google Antigravity CLI (`agy`)** and **Pi Coding Agent (`pi`)** share the same `/homeassistant` workspace, live-HA instructions, and `homeassistant` MCP server (`hass-mcp`).
- **Remote Multi-Session UIs:**
  - **Antigravity Remote Control (opt-in via Web UI):** Click **Sign in to Antigravity** in the Home Agent sidebar to run `agy login --no-browser` and start `agy --remote-control server run` (outbound-only tunnel to `antigravity.google.com` and Antigravity Mobile, zero inbound ports). Pause/resume, inline **Device Name** editing, permission presets (**Request Review** / **Auto** / **⚡ Turbo**), and sign-out are controlled live from the Web UI.
  - **PI WEB over Home Assistant Ingress (`/pi/`):** Self-hosted multi-session desktop & mobile web UI (`@jmfederico/pi-web`), inheriting your existing Home Assistant remote access (Nabu Casa, Tailscale, Cloudflare Tunnel, etc.). Supports Gemini via **Gemini API key** in Web UI **Settings** or `/login google-ai-ultra`, plus Anthropic, OpenAI, OpenRouter, and local Ollama/vLLM models.
  - **Fallback Web Terminal (`ttyd` + `tmux` at `/terminal/`):** Always running and monitored by `/healthz`, paired with an in-app **Logs & Diagnostics** viewer and per-service restart controls in the Web UI.
- **Hardened Defaults & Secret Hygiene:**
  - Ingress port `8099` is restricted in nginx strictly to Home Assistant Supervisor (`172.30.32.2`) and loopback (`127.0.0.1` / `::1`) — other Apps on the container network receive `403 Forbidden`.
  - Antigravity Remote Control is **off by default** until you sign in; the host permission preset defaults to **⚡ Turbo** (switchable live to **Auto** or **Request Review** in the Web UI).
  - Credentials and daemon state live in `/data/state/` (`0700`, settings `0600`, separate from `/homeassistant/`). `$SUPERVISOR_TOKEN` is injected at runtime by `ha-mcp-launch` and never written to disk.
  - Binary downloads (`node`, `ttyd`, `ha`, and `agy`) are pinned to immutable versions with SHA-256 / SHA-512 verification (no remote install scripts), and `pi-coding-agent`, `pi-web`, and `hass-mcp` are pinned to exact versions.
  - **Public PR Hygiene Hooks (active by default):** Both `agy` (`~/.gemini/config/hooks.json`) and `pi` (`~/.pi/agent/extensions/public-hygiene.ts`) intercept outbound `git commit` / `git push` (outside private `/homeassistant`) and `gh pr` / `gh issue` commands via `ha-public-hygiene` to block PII, secrets, personal Home Assistant entities/URLs, and originating-instance references.

## Quick Start

1. In Home Assistant, go to **Settings → Apps → Install app → ⋮ → Repositories** and add `https://github.com/cmmichael/ha-agent-apps`.
2. Install **Home Agent**, then on its **Info** page enable:
   - **Start on boot**
   - **Watchdog**
   - **Auto update**
   - **Show in sidebar**
3. Click **Start**, then open **Home Agent** from the sidebar:
   - **Antigravity (Primary — one click):** Click **Sign in to Antigravity**. An embedded sticky `tmux` terminal opens automatically running `agy login --no-browser`; once sign-in finishes, Home Agent optionally seeds a read-only **Welcome & Home Assistant Audit** conversation, starts `agy --remote-control server run`, and moves the terminal to the background automatically.
   - **PI WEB (Secondary):** Switch to the **PI WEB** tab, add `/homeassistant` as a project, and start a session (configure **Gemini API key** in the Web UI **Settings** panel or run `pi` → `/login` in **Terminal**).
   - **Settings & Diagnostics:** Click **Settings** in the topbar to change any option live (stored in `/data/state/settings.json`), or click **Logs** to inspect service logs and restart individual services without restarting the App.

## Included Tools

- **`hass-mcp`** — Registered as `homeassistant` in both `agy` (`~/.gemini/config/mcp_config.json`) and `pi` (`~/.pi/agent/mcp.json`).
- **`ha-first-run` + `first-run` skill** — Bundled portable Agent Skill (installed for `agy`, `pi`, and `~/.agents/skills/`) with `SessionStart` / `before_agent_start` init hooks that run read-only self + Home Assistant diagnostics, guide remote access setup, sync `AGENTS.user.md` live, and propose tailored initial next steps on first launch.
- **`ha-browser`** — Scriptable headless Chromium CDP CLI (no MCP required) that discovers and starts the external **Playwright Browser** App on demand via Supervisor, serves local directories temporarily to the browser only, relays `/api`, `/auth`, and `/api/websocket` with server-side auth (never exposing `$SUPERVISOR_TOKEN` to page JS), enforces a default host allowlist, and provides viewport presets, deterministic time/animation freezing, Shadow-DOM layout checks, and PNG visual diffing.
- **`ha-ws`** — Zero-dependency WebSocket CLI for Home Assistant Core APIs (entity/device/area registries, Lovelace dashboards, Energy prefs; supports `--result-only` and `--events N`).
- **`ha`** — Official Home Assistant Supervisor CLI.
- **`gh`** — GitHub CLI (auth persisted in `/data/state/gh`).
- **`ha-git-guard`** — Optional Git pre-commit secret & YAML/JSON syntax guard (`ha-git-guard install|status|uninstall /homeassistant`; refuses to overwrite an existing `core.hooksPath` or executable `.git/hooks/pre-commit` unless `--force` is passed).
- **`ha-public-hygiene`** — PII, secret, and installation/origin-reference scanner wired automatically into both `agy` (`PreToolUse`) and `pi` (`tool_call`) hooks (optional extra denylist terms in `/data/state/public-hygiene-denylist.txt`).
- **Optional `@playwright/mcp` (`enable_playwright_mcp: false` by default):** Pinned to `0.0.88` with zero bundled browsers; when enabled in Web UI **Settings**, registered for both `agy` and `pi` pointing at the call-time discovered CDP endpoint via `ha-playwright-mcp-launch` with `--allowed-origins` forwarded from your allowlist (note: Playwright MCP's `--allowed-origins` does not enforce redirects the way `ha-browser` does, so prefer `ha-browser`).

## Headless Browser Security & Scope

- **Reuse, don't bundle:** Home Agent does not bundle Chromium. Install the companion **Playwright Browser** App from this repository (or reuse an existing `playwright-browser` App unchanged; override **Browser CDP host** in Web UI **Settings** if needed).
- **Never publish CDP port `9222` to the host:** CDP grants unauthenticated control of a browser with access to your LAN and Home Assistant. Neither Home Agent nor Playwright Browser publishes port `9222` to the host.
- **Full allowlist by default:** `ha-browser` permits only Home Agent's temporary static/relay server, Home Assistant, and hosts listed in `browser_allowed_hosts` — blocking disallowed navigations, subresources (`script`, `fetch`, `xhr`, `img`), and `WebSocket`/`EventSource` connections, and blocking loopback CDP ports even when `browser_allow_external` is enabled.
- **Read-only Home Assistant relay by default:** `--ha-relay` relays `/api/*` and `/api/websocket` through Supervisor read-only (blocking Supervisor API traversal, HTTP mutations, and mutating WS commands like `call_service`) while keeping `$SUPERVISOR_TOKEN` strictly server-side. Pass `--ha-relay-write` only when testing intentional mutations. For `ha://` dashboards, frontend assets are proxied from Home Assistant Core (`http(s)://homeassistant:<port>`) while API/WS calls go through Supervisor.
- **WebGL rendering:** The companion **Playwright Browser** App enables software WebGL via `--headless=new --disable-gpu-sandbox --use-gl=angle --use-angle=swiftshader --enable-webgl --enable-unsafe-swiftshader --ignore-gpu-blocklist`. If you reuse another browser App without these flags, WebGL canvases may render blank.
- **Out of scope:** Headless browser screenshots cannot see a physical screen (check device state separately to verify what a wall tablet or TV is displaying), and `ha-browser` is not a general web-research tool.

## Verification Status

- **Verified in CI (`amd64` + enforced AppArmor + companion `playwright-browser`):** Home Assistant App linter (`action-addon-linter`) on both Apps, `hadolint` on both Dockerfiles, manifest/translation parity, public-hygiene repo & PR scan, full Python unit/integration test suite, live Home Agent container smoke test with `apparmor=home-agent` enforced (zero unexpected kernel denials), and 7 live two-container browser acceptance tests (slug discovery & missing-browser error, multi-viewport local static serving with non-blank PNGs, uncaught JS error reporting & non-zero exit, SwiftShader WebGL triangle rendering with color verification, authenticated HA relay proving `$SUPERVISOR_TOKEN` is unreadable by page JS, default host allowlist rejection, and post-command tab cleanup + non-published CDP port).
- **Verified in CI (`aarch64`):** Full `linux/arm64` Docker Buildx builds for both `home-agent` and `playwright-browser` verifying all `aarch64` SHA-256/SHA-512 checksums and digests.
- **Not automated in CI:** Live authenticated `agy login --no-browser` → `agy --remote-control server run` end-to-end handoff and live Home Assistant OS Supervisor Ingress iframe session (requires a real HA OS instance and Google account). Note that `agy` is pinned read-only in `/usr/local/bin` under AppArmor (`AGY_CLI_DISABLE_AUTO_UPDATE=1`); update the App to upgrade `agy`.
