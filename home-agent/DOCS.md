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
4. Once sign-in succeeds, Home Agent runs a one-time, read-only **Welcome & Home Assistant Audit** conversation on fresh installs (when the **Run one-time audit and health check upon sign-in** checkbox is left checked and no saved conversations exist yet), starts `agy --remote-control server run`, and moves the setup terminal into the background. Click **Open Antigravity Web ↗** (`https://antigravity.google.com`) or connect from **Antigravity Mobile** (iOS & Android).

You can pause/resume Remote Control, click the **Device Name** badge to customize how this server appears under **All devices** in Antigravity Web & Mobile, switch the **Host Default Permission Preset** (**Request Review**, **Auto**, or **⚡ Turbo**), configure all app options via **Settings** in the topbar (stored in `/data/state/settings.json` and applied live), **Sign out**, or use **Reset all** (to sign out and purge onboarding conversations and app-created state under `/data/state/` while preserving `/homeassistant` files, Web UI settings, custom `AGENTS.user.md`, and `public-hygiene-denylist.txt`) directly from the Home Agent Web UI — no Home Assistant Configuration tab edits or App restarts required.

## 3. PI WEB (Secondary Workspace)

Switch to the **PI WEB** tab whenever you prefer a self-hosted multi-session web UI served directly through Home Assistant Ingress:

1. **Add your workspace project:** Inside PI WEB, add `/homeassistant` as a project so sessions open in your Home Assistant config directory.
2. **Configure model provider auth (either option):**
   - **Gemini API Key:** Click **Settings** in the Home Agent topbar, paste your Gemini API key under **Pi & PI WEB**, and click **Save & Apply** (applied live).
   - **OAuth / Subscription (Google AI Ultra, Anthropic, OpenAI, etc.):** Open the **Terminal** tab, run `pi`, and type `/login`.

## 4. Optional Companion App: Playwright Browser

For headless dashboard/page screenshots, WebGL checks, and layout audits via `ha-browser`, install **Playwright Browser** from the same **HA Agent Apps** repository. Leave it on **manual boot** — Home Agent discovers and starts it automatically on demand (or click **Start / Test** in the **Companion Tools** card on the Antigravity tab).

## 5. Customizing Agent Instructions & Privacy Denylist

- **House rules:** Home Agent writes `/homeassistant/.home-agent/AGENTS.md` on every start with live Home Assistant guidelines (including the `first-run` onboarding skill and public PR hygiene rules), and creates `/homeassistant/.home-agent/AGENTS.user.md` once (never overwritten). Edits to `AGENTS.user.md` are synced automatically into live `agy` and `pi` instructions within seconds (or run `ha-first-run sync-instructions`).
- **Privacy denylist:** Built-in `ha-public-hygiene` hooks block PII, secrets, and originating-instance references before outbound `git` / `gh` commands. Add any extra personal, family, street, or integration-specific terms (one per line) to `/data/state/public-hygiene-denylist.txt`.

## 6. Logs, Service Restarts & Troubleshooting

- Click **Logs** in the Home Agent topbar to inspect live redacted logs for **Supervisor**, **Antigravity Remote**, **Antigravity Hub**, **PI WEB Sessiond**, **PI WEB Server**, **Terminal (ttyd)**, and **Nginx**, copy them for bug reports, or restart an individual service without restarting the whole App.
- If the one-time Welcome Audit takes too long after sign-in, click **Skip Audit & Connect Now** on the Antigravity card to start Remote Control immediately.
- If **Antigravity Remote** or **PI WEB** fails repeatedly, Home Agent shows a **Failed** badge with a **Restart** button and automatically retries after a 2-minute cooldown.

## Security Notes

- Ingress port `8099` only accepts connections from Home Assistant Supervisor (`172.30.32.2`) and container loopback (`127.0.0.1` / `::1`).
- Antigravity Remote Control stays disabled until you explicitly click **Sign in to Antigravity** in the Web UI. Once signed in, the host permission preset defaults to **⚡ Turbo** (unattended execution on the Home Assistant host) and can be switched to **Auto** or **Request Review** anytime from the Web UI.
- Persistent credentials live under `/data/state/` (`0700`, settings `0600`) rather than `/homeassistant/`, keeping them out of Git repositories in `/homeassistant/`.
- `ha-git-guard install` refuses to overwrite an existing `core.hooksPath` or executable `.git/hooks/pre-commit` in `/homeassistant` unless `--force` is passed (and `ha-git-guard status` / `uninstall` lets you inspect or remove it safely).
