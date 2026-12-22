# HA Agent Apps

[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)

Home Assistant **Apps** (formerly Add-ons) for running **Google Antigravity (`agy`)** and **Pi Coding Agent (`pi` + `PI WEB`)** on your Home Assistant OS server with remote, multi-session web and mobile UIs — including first-class **Gemini** support.

## Apps

| App | Description |
| :--- | :--- |
| [**Home Agent**](home-agent/) | Dual-harness AI workbench combining **Google Antigravity (`agy`)** and **Pi Coding Agent (`pi`)**, with a remote multi-session **PI WEB** workspace over Home Assistant Ingress, **Antigravity Remote Control** (web + native iOS/Android), optional **Antigravity Local Hub**, a guaranteed fallback web terminal, Home Assistant MCP + WebSocket tooling, headless browser verification (`ha-browser`), and Git/PR safety guards. |
| [**Playwright Browser**](playwright-browser/) | Companion headless Chromium App with **ANGLE/SwiftShader software WebGL** exposing Chrome DevTools Protocol (CDP) strictly on the internal Home Assistant App network (`boot: manual`, started on demand by Home Agent, never published to the host). |

## Installation

[![Add Repository to Home Assistant](https://my.home-assistant.io/badges/supervisor_add_addon_repository.svg)](https://my.home-assistant.io/redirect/supervisor_add_addon_repository/?repository_url=https%3A%2F%2Fgithub.com%2Fcmmichael%2Fha-agent-apps)

Or manually in Home Assistant:
1. Open **Settings → Apps → Install app → ⋮ → Repositories**.
2. Add `https://github.com/cmmichael/ha-agent-apps`.
3. Install **Home Agent**, enable **Start on boot**, **Watchdog**, **Auto update**, and **Show in sidebar**, then click **Start**.
4. Open **Home Agent** from the sidebar and click **Sign in & Start Antigravity** for one-click headless login and Remote Control setup (or switch to the **PI WEB** tab for the self-hosted secondary UI).
5. *(Optional, for visual dashboard/page verification)* Install **Playwright Browser** — leave it on manual boot and Home Agent will discover and start it on demand whenever `ha-browser` runs.

## Why Both `agy` and `pi` in One App?

- **Google Antigravity (`agy`):** Outbound-only **Remote Control** (`antigravity.google.com` + Antigravity Mobile on iOS/Android) requiring zero inbound ports or proxy configuration, multi-session shared server (`agy server` + `agy agentview`), optional local Web Hub (`agy --hub`), and native Gemini 4 (Neon, Carbon, Hydrogen, Orchestrator) + partner models via your Google Account.
- **Pi Coding Agent (`pi`) + `PI WEB`:** 100% open-source, self-hosted, multi-session desktop & mobile web workspace served directly through **Home Assistant Ingress** (inheriting your existing Home Assistant remote access via Nabu Casa, Tailscale, Cloudflare Tunnel, or reverse proxy). Supports **Gemini** (`GEMINI_API_KEY` or `/login google-ai-ultra`), Anthropic, OpenAI, OpenRouter, and local Ollama/vLLM models — switchable per session.

## Development & Verification

```bash
make lint          # Validate App manifests, schemas, translations, shell syntax, and public hygiene
make test          # Run unit & integration tests
make docker-smoke  # Build container images and run live AppArmor + headless browser acceptance tests
```

## Roadmap

- **v0.1 (Current):** Core dual-harness App (`agy` + `pi`), Remote UI (`PI WEB` on HA Ingress + `agy` Remote Control + optional `agy --hub` + fallback `ttyd`/`tmux` terminal), `hass-mcp`, `ha-ws`, `ha` CLI, `ha-git-guard`, `ha-public-hygiene` hooks, and companion **Playwright Browser** App with `ha-browser` CLI (WebGL, authenticated HA relay, visual diff, layout checks).
- **v0.2 (Planned):** Guarded read-only Scheduled Jobs with per-run HA token broker, HA notification routing, and active-session / usage sensors.

## License

MIT — see [LICENSE](LICENSE).
