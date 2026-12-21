# Home Agent

Run **Google Antigravity (`agy`)** and **Pi Coding Agent (`pi` + `PI WEB`)** directly inside Home Assistant OS to author automations, inspect live entities and Lovelace dashboards, debug integrations, and manage your smart home remotely from any browser or phone.

## Highlights

- **Dual AI Harness in One App:** Switch freely between **Google Antigravity (`agy`)** and **Pi Coding Agent (`pi`)** against the same `/homeassistant` workspace and Home Assistant MCP tools.
- **Remote Multi-Session UIs (No SSH Required):**
  - **PI WEB over Home Assistant Ingress:** Open **Home Agent** from the HA sidebar (locally or remotely via Nabu Casa, Tailscale, Cloudflare Tunnel, or your reverse proxy) for a full desktop & mobile web workspace with persistent parallel sessions, file browser, diff viewer, and integrated terminal.
  - **Antigravity Remote Control:** Outbound-only encrypted tunnel to `antigravity.google.com` and **Antigravity Mobile** (iOS/Android) — zero open ports required. Automatically activates once you sign in with `agy login --no-browser`.
  - **Guaranteed Web Terminal (`ttyd` + `tmux`):** Always reachable under `/terminal/` for sign-in, `agy agentview`, `pi`, `ha`, `ha-ws`, and troubleshooting.
- **First-Class Gemini Support:**
  - In **Antigravity (`agy`)**: native **Gemini 4 Neon, Carbon, Hydrogen, and Orchestrator** (plus partner models) on your Google Account.
  - In **Pi (`pi`)**: **Gemini** via `gemini_api_key` (Google AI Studio) or `/login google-ai-ultra`, plus Anthropic Claude, OpenAI, OpenRouter, and local Ollama/vLLM models.
- **Secret-Safe Persistent Storage:** Auth tokens and daemon state live in `/data/state/` (automatically backed up by Home Assistant App backups, completely separate from `/homeassistant` so credentials cannot accidentally enter a Git-backed HA config repo). `$SUPERVISOR_TOKEN` is injected at runtime by `ha-mcp-launch` and never written to disk.

## Quick Start

1. Add `https://github.com/cmmichael/ha-agent-apps` under **Settings → Apps → Install app → ⋮ → Repositories**.
2. Install **Home Agent**, optionally add a `gemini_api_key` or adjust options in **Configuration**, and click **Start**.
3. Open **Home Agent** from the sidebar:
   - **To use Pi + PI WEB:** Open the **PI WEB** tab, add `/homeassistant` as a project (or use the pre-configured workspace), and start chatting. Sign in to providers in Terminal with `pi` → `/login` (e.g. `/login google-ai-ultra`) or configure `gemini_api_key` in App Configuration.
   - **To use Antigravity (`agy`) + Remote Control:** Open the **Terminal** tab and run:
     ```bash
     agy login --no-browser
     ```
     Complete the sign-in URL in your browser and paste the code back. Within ~15 seconds, Home Agent automatically starts `agy --remote-control server run` — your Home Assistant host then appears in `antigravity.google.com` and Antigravity Mobile.

## Included Home Assistant Tools

- **`hass-mcp`** — Automatically registered as `homeassistant` MCP server in both `agy` and `pi`.
- **`ha-ws`** — Zero-dependency WebSocket CLI for entity/device/area registries, Lovelace dashboards, and Energy preferences (`ha-ws '{"type":"config/entity_registry/list"}'`).
- **`ha`** — Official Home Assistant Supervisor CLI (`ha core check`, `ha core logs`, `ha apps`).
- **`ha-git-guard`** — Optional Git pre-commit safety checker that blocks accidental commits of `secrets.yaml`, `.storage/` tokens, and private keys, and validates staged YAML/JSON syntax (`ha-git-guard install /homeassistant`).
