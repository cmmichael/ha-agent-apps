# Home Agent Documentation

## 1. Recommended App Controls

On the **Home Agent** info page (**Settings → Apps → Home Agent**), enable these toggles under **Controls** before clicking **Start**:

- **Start on boot** — Automatically start Home Agent whenever Home Assistant boots.
- **Watchdog** — Automatically restart Home Agent if it crashes.
- **Auto update** — Automatically install new Home Agent releases when available.
- **Show in sidebar** — Pin **Home Agent** to your Home Assistant sidebar for one-click access.

## 2. One-Click Antigravity Setup (Primary)

1. Open **Home Agent** from the Home Assistant sidebar — the **Antigravity** tab opens first.
2. Click **Sign in to Antigravity**.
3. An embedded terminal opens automatically running `agy login --no-browser` inside a sticky `tmux` session. Open the sign-in link in your browser, approve your Google Account, and paste the code into the terminal.
4. Once sign-in succeeds, Home Agent seeds a one-time, read-only **Welcome & Home Assistant Audit** conversation on fresh installs (when no saved conversations exist yet and `auto_seed_welcome` is enabled), starts `agy --remote-control server run`, and moves the setup terminal into the background. Click **Open Antigravity Web ↗** (`https://antigravity.google.com`) or connect from **Antigravity Mobile** (iOS & Android).

You can pause/resume Remote Control, switch the **Host Default Permission Preset** (**Request Review**, **Auto**, or **⚡ Turbo**), **Sign out**, or use **Reset all** (to sign out and purge onboarding conversations and app-created state under `/data/state/` while preserving `/homeassistant` files, custom `AGENTS.user.md`, and `public-hygiene-denylist.txt`) directly from the Home Agent UI without editing YAML or restarting the App. You can also set `agy_permission_preset: turbo` in the Home Assistant **Configuration** tab to make **Turbo** the host default on boot (`always-proceed` for tools/artifacts, non-workspace access, and `--dangerously-skip-permissions` on the Remote Control server), or set `auto_seed_welcome: false` to disable automatic first-sign-in audit seeding.

## 3. PI WEB (Secondary Workspace)

Switch to the **PI WEB** tab whenever you prefer a self-hosted multi-session web UI served directly through Home Assistant Ingress:

- **Gemini API Key:** Set `gemini_api_key` in the **Configuration** tab and restart Home Agent.
- **OAuth / Subscription (Google AI Ultra, Anthropic, OpenAI, etc.):** Open the **Terminal** tab, run `pi`, and type `/login`.

## 4. Optional Companion App: Playwright Browser

For headless dashboard/page screenshots, WebGL checks, and layout audits via `ha-browser`, install **Playwright Browser** from the same **HA Agent Apps** repository. Leave it on **manual boot** — Home Agent discovers and starts it automatically on demand.

## 5. Customizing Agent Instructions

Home Agent writes `/homeassistant/.home-agent/AGENTS.md` on every start with live Home Assistant guidelines (including the `first-run` onboarding skill and public PR hygiene rules), and creates `/homeassistant/.home-agent/AGENTS.user.md` once (never overwritten). Add house-specific conventions and guardrails to `AGENTS.user.md`.

## Security Notes

- Ingress port `8099` only accepts connections from Home Assistant Supervisor (`172.30.32.2`) and container loopback (`127.0.0.1` / `::1`).
- Antigravity Remote Control stays disabled until you explicitly click **Sign in to Antigravity** (or set `enable_agy_remote_control: true`), `agy_default_mode` defaults to `default`, and `agy_permission_preset` defaults to `request-review` (interactive confirmation). **Turbo** is strictly opt-in.
- Persistent credentials live under `/data/state/` rather than `/homeassistant/`, keeping them out of Git repositories in `/homeassistant/`.
- `ha-git-guard install` refuses to overwrite an existing `core.hooksPath` in `/homeassistant` unless `--force` is passed.
