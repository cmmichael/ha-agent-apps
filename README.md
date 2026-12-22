<p align="center">
  <img src="home-agent/logo.png" alt="Home Agent" width="96" height="96" />
</p>

<h1 align="center">HA Agent Apps</h1>

<p align="center">
  <strong>Control, configure, back up, and troubleshoot Home Assistant from anywhere.</strong><br />
  Run <strong>Google Antigravity</strong> and <strong>Pi</strong> directly on your Home Assistant server from your phone or browser — with zero open ports.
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
  <a href="https://github.com/cmmichael/ha-agent-apps/actions/workflows/test.yml"><img src="https://github.com/cmmichael/ha-agent-apps/actions/workflows/test.yml/badge.svg" alt="Tests" /></a>
  <a href="https://github.com/cmmichael/ha-agent-apps/actions/workflows/docker-smoke.yml"><img src="https://github.com/cmmichael/ha-agent-apps/actions/workflows/docker-smoke.yml/badge.svg" alt="Docker Smoke Test" /></a>
</p>

---

## Why Home Agent instead of MCP-only apps?

Standalone MCP connectors only reach Home Assistant through an external API. That works for turning on a lamp — until an automation breaks, you need to edit YAML, or you want a verified backup before touching your setup.

Because **Home Agent** runs right inside your Home Assistant server, your agent can do the entire job end-to-end:

| What you want to do | Standalone MCP Apps | Home Agent (On Your Server) |
| :--- | :--- | :--- |
| **Control devices & check states** | Basic entity control via exposed API | Full device control, areas, scenes & live registries via Antigravity or Pi |
| **Edit YAML, automations & dashboards** | No file access — copy-paste YAML by hand | Edits `/homeassistant` directly, validates syntax, and reloads safely |
| **Run & verify backups** | No Supervisor access | Creates and verifies full Home Assistant backups on demand |
| **Diagnose real failures** | No access to logs, add-on crashes or traces | Reads Core/Supervisor logs, automation traces & repairs to find root causes |
| **See the dashboards it builds** | Cannot render or inspect the page | Optional companion browser photographs phone, tablet & TV layouts |
| **Remote access anywhere** | Often needs an open port or running laptop | Always-on Antigravity Web & Mobile (zero open ports) + PI WEB over HA Ingress |
| **Approval controls** | All-or-nothing access token | Switch **Request Review**, **Auto**, or **Turbo** in one click + Git & privacy guards |

### What you can ask it to do in plain English

- **Control your home:** *"Turn off the downstairs lights, arm night mode, and tell me if any doors are still unlocked."*
- **Change your configuration:** *"Add a bedtime automation that dims the hallway to 15% after 10pm, validate the YAML, and reload automations."*
- **Run backups & maintenance:** *"Take a full Home Assistant backup right now, verify it finished, and check which updates are pending."*
- **Diagnose issues:** *"Why did my living room motion lights stop triggering last night?"*

---

## Included Apps

| App | What it does |
| :--- | :--- |
| [**Home Agent**](home-agent/) | Dual-harness AI workbench combining **Google Antigravity** (one-click remote control from `antigravity.google.com` & Antigravity Mobile, zero open ports) and **Pi Coding Agent + PI WEB** (self-hosted multi-session web UI inside Home Assistant Ingress), configured 100% inside the Home Agent Web UI. |
| [**Playwright Browser**](playwright-browser/) | Optional companion headless Chromium App with WebGL support so Home Agent can screenshot and verify dashboards across phone, tablet, and TV sizes (`boot: manual`, started on demand, never exposed to your host network). |

---

## Quick Start (2 Minutes)

1. Click **Add Repository to Home Assistant** above (or go to **Settings → Apps → Install app → ⋮ → Repositories** and add `https://github.com/cmmichael/ha-agent-apps`).
2. Install **Home Agent**, turn on **Start on boot**, **Watchdog**, **Auto update**, and **Show in sidebar**, then click **Start**.
3. Open **Home Agent** from your Home Assistant sidebar:
   - **Antigravity (Primary — one click):** Click **Sign in to Antigravity** (optionally keep **Run one-time audit and health check upon sign-in** checked). Once signed in, use **Antigravity Web** or **Antigravity Mobile** from anywhere with zero open ports.
   - **PI WEB (Self-Hosted Alternative):** Switch to the **PI WEB** tab to use Gemini, Anthropic, OpenAI, OpenRouter, or local Ollama models directly inside Home Assistant Ingress.
   - **Settings:** Click **Settings** in the Home Agent topbar anytime — there is nothing to configure in Home Assistant's YAML Configuration tab.
4. *(Optional)* Install **Playwright Browser** if you want your agent to visually inspect dashboards and custom web pages. Leave it on manual boot — Home Agent starts it automatically when needed.

---

## Built-In Safety Defaults

- **Opt-in remote control & live permission presets:** Antigravity Remote Control starts **off** until you click Sign in. Host permissions default to **⚡ Turbo** for hands-free remote work and can be switched to **Auto** or **Request Review** live from the Web UI.
- **Zero open ports:** Antigravity connects outbound-only, and Home Agent's Ingress port blocks every container except Home Assistant Supervisor.
- **Credentials stay out of `/homeassistant`:** Auth, sessions, and Web UI settings live isolated under `/data/state/` (`0600`), and built-in Git & public-PR hygiene hooks prevent secrets or personal entities from leaking.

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
