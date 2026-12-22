# Home Agent

Run **Google Antigravity (`agy`)** and **Pi Coding Agent (`pi` + `PI WEB`)** inside Home Assistant OS to author automations, inspect live entities and dashboards, debug integrations, and work remotely from any browser or phone.

## Highlights

- **Dual AI Harness in One App:** Both **Google Antigravity CLI (`agy`)** and **Pi Coding Agent (`pi`)** share the same `/homeassistant` workspace, live-HA instructions, and `homeassistant` MCP server (`hass-mcp`).
- **Remote Multi-Session UIs:**
  - **PI WEB over Home Assistant Ingress (`/pi/`):** Self-hosted multi-session desktop & mobile web UI (`@jmfederico/pi-web`), inheriting your existing Home Assistant remote access (Nabu Casa, Tailscale, Cloudflare Tunnel, etc.). Supports Gemini via `gemini_api_key` or `/login google-ai-ultra`, plus Anthropic, OpenAI, OpenRouter, and local Ollama/vLLM models.
  - **Antigravity Remote Control (opt-in):** Enable `enable_agy_remote_control: true` in **Configuration** and sign in via `agy login --no-browser` in the Terminal tab to start `agy --remote-control server run` (outbound-only tunnel to `antigravity.google.com` and Antigravity Mobile, zero inbound ports).
  - **Fallback Web Terminal (`ttyd` + `tmux` at `/terminal/`):** Always running and monitored by `/healthz`.
- **Hardened Defaults & Secret Hygiene:**
  - Ingress port `8099` is restricted in nginx strictly to Home Assistant Supervisor (`172.30.32.2`) and loopback (`127.0.0.1` / `::1`) — other Apps on the container network receive `403 Forbidden`.
  - Antigravity Remote Control is **off by default**, and `agy_default_mode` defaults to **`default`** (interactive confirmation before edits/commands).
  - Credentials and daemon state live in `/data/state/` (separate from `/homeassistant/`). `$SUPERVISOR_TOKEN` is injected at runtime by `ha-mcp-launch` and never written to disk.
  - Binary downloads (`node`, `ttyd`, `ha`, and `agy`) are pinned to immutable versions with SHA-256 / SHA-512 verification (no remote install scripts), and `pi-coding-agent`, `pi-web`, and `hass-mcp` are pinned to exact versions.
  - **Public PR Hygiene Hooks (active by default):** Both `agy` (`~/.gemini/config/hooks.json`) and `pi` (`~/.pi/agent/extensions/public-hygiene.ts`) intercept outbound `git commit` / `git push` (outside private `/homeassistant`) and `gh pr` / `gh issue` commands via `ha-public-hygiene` to block PII, secrets, personal Home Assistant entities/URLs, and originating-instance references.

## Quick Start

1. In Home Assistant, go to **Settings → Apps → Install app → ⋮ → Repositories** and add `https://github.com/cmmichael/ha-agent-apps`.
2. Install **Home Agent**, review **Configuration**, and click **Start**.
3. Open **Home Agent** from the sidebar:
   - **Pi + PI WEB:** Open **PI WEB**, add `/homeassistant`, and start a session. Configure `gemini_api_key` in App Configuration or run `pi` → `/login` in **Terminal**.
   - **Antigravity (`agy`) + Remote Control:** Set `enable_agy_remote_control: true` in **Configuration**, restart the App, open **Terminal**, and run `agy login --no-browser`. Once signed in, Home Agent starts `agy --remote-control server run` automatically within ~15 seconds.

## Included Tools

- **`hass-mcp`** — Registered as `homeassistant` in both `agy` (`~/.gemini/config/mcp_config.json`) and `pi` (`~/.pi/agent/mcp.json`).
- **`ha-ws`** — Zero-dependency WebSocket CLI for Home Assistant Core APIs (entity/device/area registries, Lovelace dashboards, Energy prefs).
- **`ha`** — Official Home Assistant Supervisor CLI.
- **`gh`** — GitHub CLI (auth persisted in `/data/state/gh`).
- **`ha-git-guard`** — Optional Git pre-commit secret & YAML/JSON syntax guard (`ha-git-guard install /homeassistant`; refuses to overwrite an existing `core.hooksPath` unless `--force` is passed).
- **`ha-public-hygiene`** — PII, secret, and installation/origin-reference scanner wired automatically into both `agy` (`PreToolUse`) and `pi` (`tool_call`) hooks (optional extra denylist terms in `/data/state/public-hygiene-denylist.txt`).

## Current Verification Status (v0.1.0)

- **Verified in CI (`amd64` + enforced AppArmor):** Home Assistant App linter (`action-addon-linter`), `hadolint`, manifest/translation parity, public-hygiene repo & PR scan, 27 unit/integration tests, and a live Docker container smoke test running with `apparmor=home-agent` enforced (zero unexpected kernel denials), verifying `/usr/local/bin` write denial, `403` non-Ingress IP firewall, `/healthz`, PI WEB relative asset loading under `/pi/`, `agy` CLI subcommands & MCP registration, `pi mcp list`, `gh`, `ha`, and live `ha-public-hygiene` hook enforcement.
- **Verified in CI (`aarch64`):** Full `linux/arm64` Docker Buildx build verifying all `aarch64` SHA-256/SHA-512 checksums, `node-pty` native compilation, `pi --version`, and `agy --version`.
- **Not yet verified in CI:** Live authenticated `agy login --no-browser` → `agy --remote-control server run` end-to-end handoff and live Home Assistant OS Supervisor Ingress iframe session (requires a real HA OS instance and Google account). Note that `agy` is pinned read-only in `/usr/local/bin` under AppArmor; update the App to upgrade `agy`.
