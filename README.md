<p align="center">
  <img src="home-agent/logo.png" alt="Home Agent" width="96" height="96" />
</p>

<h1 align="center">HA Agent Apps</h1>

<p align="center">
  <strong>Bring direct AI development into your Home Assistant.</strong><br />
  Instead of making limited edits through an MCP app, run <strong>Google Antigravity</strong> and <strong>Pi</strong> natively inside Home Assistant — control devices, create custom apps and dashboards, diagnose problems, run backups, and manage your setup directly from your phone or browser.
</p>

<p align="center">
  <a href="https://cmmichael.github.io/ha-agent-apps/"><strong>Explore the Website →</strong></a>
  &nbsp;·&nbsp;
  <a href="home-agent/DOCS.md">Documentation</a>
  &nbsp;·&nbsp;
  <a href="home-agent/CHANGELOG.md">Changelog</a>
</p>

<p align="center">
  <a href="https://my.home-assistant.io/redirect/supervisor_add_addon_repository/?repository_url=https%3A%2F%2Fgithub.com%2Fcmmichael%2Fha-agent-apps">
    <img src="https://my.home-assistant.io/badges/supervisor_add_addon_repository.svg" alt="Add Repository to Home Assistant" />
  </a>
</p>

<p align="center">
  <a href="LICENSE"><img src="https://img.shields.io/badge/License-MIT-0b74de.svg" alt="License: MIT" /></a>
  <a href="https://github.com/cmmichael/ha-agent-apps/actions/workflows/lint.yml"><img src="https://github.com/cmmichael/ha-agent-apps/actions/workflows/lint.yml/badge.svg" alt="Lint" /></a>
  <a href="https://github.com/cmmichael/ha-agent-apps/actions/workflows/tests.yml"><img src="https://github.com/cmmichael/ha-agent-apps/actions/workflows/tests.yml/badge.svg" alt="Tests" /></a>
  <a href="https://github.com/cmmichael/ha-agent-apps/actions/workflows/docker-smoke.yml"><img src="https://github.com/cmmichael/ha-agent-apps/actions/workflows/docker-smoke.yml/badge.svg" alt="Docker Smoke Test" /></a>
</p>

---

## How Home Agent compares to the Home Assistant MCP App

Home Assistant's built-in **MCP Server** integration exposes Assist-scoped device control, and extended HA MCP apps (like `ha-mcp`) add predefined API tools for automations, Lovelace, traces, and backups — but they still act as an external API endpoint for a separate client.

**Home Agent** includes Home Assistant MCP *and* runs a full coding agent (**Google Antigravity** and **Pi**) directly on your Home Assistant server:

| Capability | Home Assistant MCP App (Built-in & `ha-mcp`) | Home Agent (On-Server Agent + MCP) |
| :--- | :--- | :--- |
| **Control devices & entity states** | Built-in MCP controls Assist-exposed devices; extended HA MCP apps cover all entities & registries | Full device control, areas, scenes & registries via Antigravity or Pi with HA MCP pre-wired |
| **Direct file edits, YAML packages & custom integrations** | Built-in MCP has no file access; `ha-mcp` requires extra beta component tools and has no shell or Git | Direct read/write access to `/homeassistant`, split packages, `custom_components/`, Git, Python & Node |
| **Dashboards (Lovelace, custom HTML & WebGL)** | Extended HA MCP apps edit standard Lovelace cards, but cannot build or inspect custom HTML/JS/WebGL pages | Builds native Lovelace views *and* custom HTML/JS/WebGL dashboards under `/local/`, with visual screenshot checks |
| **Backups, updates & Supervisor CLI** | No Supervisor access in built-in MCP; predefined backup/app endpoints only in extended HA MCP apps | Direct `ha` Supervisor CLI, backup creation & verification, storage audits, and WebSocket scripting |
| **Deep troubleshooting & logs** | Built-in MCP has no logs/traces; extended HA MCP apps are limited to fixed API queries | Combines Core/Supervisor logs, automation traces, raw config inspection & live test scripts |
| **Remote access from phone or browser** | Requires exposing an HTTPS/OAuth or secret MCP endpoint, or keeping a desktop MCP client running | Outbound-only Antigravity Web & Mobile (zero open ports) + self-hosted PI WEB over HA Ingress |

### What you can ask it to do in plain English

- **Control your home:** *"Turn off the downstairs lights, arm night mode, and tell me if any doors are still unlocked."*
- **Build custom dashboards:** *"Create a native Lovelace energy view, or build a custom 3D WebGL floorplan dashboard under `/local/floorplan/` and verify it on tablet and TV sizes."*
- **Change your configuration:** *"Add a bedtime automation that dims the hallway to 15% after 10pm, validate the YAML, and reload automations."*
- **Run backups & maintenance:** *"Take a full Home Assistant backup right now, verify it finished, and check which updates are pending."*
- **Diagnose issues:** *"Why did my living room motion lights stop triggering last night?"*

---

## Included Apps

| App | What it does |
| :--- | :--- |
| [**Home Agent**](home-agent/) | Dual-harness AI workbench combining **Google Antigravity** (one-click remote control from `antigravity.google.com` & Antigravity Mobile with **Gemini, Claude, and ChatGPT** models, zero open ports) and **Pi Coding Agent + PI WEB** (self-hosted multi-session web UI inside Home Assistant Ingress), configured 100% inside the Home Agent Web UI. |
| [**Playwright Browser**](playwright-browser/) | Optional companion headless Chromium App with WebGL support so Home Agent can screenshot and verify dashboards across phone, tablet, and TV sizes (`boot: manual`, started on demand, never exposed to your host network). |

---

## Quick Start (2 Minutes)

1. Click **Add Repository to Home Assistant** above (or go to **Settings → Apps → Install app → ⋮ → Repositories** and add `https://github.com/cmmichael/ha-agent-apps`).
2. Install **Home Agent**, turn on **Start on boot**, **Watchdog**, **Auto update**, and **Show in sidebar**, then click **Start**.
3. Open **Home Agent** from your Home Assistant sidebar:
   - **Antigravity (Primary — one click):** Click **Sign in to Antigravity** (optionally keep **Run one-time audit and health check upon sign-in** checked). Once signed in, use **Gemini, Claude, and ChatGPT** models from **Antigravity Web** or **Antigravity Mobile** anywhere with zero open ports.
   - **PI WEB (Self-Hosted Alternative):** Switch to the **PI WEB** tab to use Gemini, Anthropic, OpenAI, OpenRouter, or local Ollama models directly inside Home Assistant Ingress.
   - **Settings:** Click **Settings** in the Home Agent topbar anytime — there is nothing to configure in Home Assistant's YAML Configuration tab.
4. *(Optional)* Install **Playwright Browser** if you want your agent to visually inspect dashboards and custom web pages. Leave it on manual boot — Home Agent starts it automatically when needed.

---

## Built-In Safety Defaults

- **Opt-in remote control & live permission presets:** Antigravity Remote Control starts **off** until you click Sign in. Host permissions default to **⚡ Turbo** for hands-free remote work and can be switched to **Auto** or **Request Review** live from the Web UI.
- **Zero open ports:** Antigravity connects outbound-only, and Home Agent's Ingress port blocks every container except Home Assistant Supervisor.
- **Credentials stay out of `/homeassistant`:** Auth, sessions, and Web UI settings live isolated under `/data/state/` (`0600`), and built-in Git & public-PR hygiene hooks prevent secrets or personal entities from leaking.

---

## Want This for Claude Code?

Home Agent was inspired by [**`con-ant/hass-addons`**](https://github.com/con-ant/hass-addons) — a big shoutout to that project for pioneering the idea of running an AI coding harness natively inside Home Assistant with remote control and headless browser verification.

If you'd prefer to run **Claude Code** inside Home Assistant (with Claude Remote Control), check out [**`con-ant/hass-addons`**](https://github.com/con-ant/hass-addons).

---

## For Contributors

```bash
make lint          # Validate App manifests, schemas, translations, shell syntax, and public hygiene
make test          # Run unit & integration tests
make docker-smoke  # Build container images and run live AppArmor + headless browser acceptance tests
```

- **Website source:** [docs/](docs/) (static HTML/CSS/JS published via GitHub Pages).
- **Roadmap:** Guarded read-only Scheduled Jobs, HA notification routing, and session/usage sensors are planned for `v0.2`.

## License

MIT — see [LICENSE](LICENSE).
