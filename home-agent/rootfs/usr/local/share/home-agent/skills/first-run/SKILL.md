---
name: first-run
description: First-run onboarding and environment diagnostic for Home Agent. Use on initial session startup (when /data/state/first-run-completed.json does not exist yet) or whenever the user asks to run first-run setup, check remote access, or run a self + Home Assistant diagnostic.
---

# Home Agent First-Run Onboarding & Diagnostics

Use this procedure whenever you start a fresh Home Agent installation (marker `/data/state/first-run-completed.json` is absent) or when the user asks to run first-run setup or diagnostics.

## Step 1: Collect a Live Read-Only Snapshot

Run the built-in diagnostic helper first (it never exposes secrets or tokens):

```bash
ha-first-run diag --json
```

Read the JSON sections: `self`, `remote_setup`, `home_assistant`, and `suggestions`.

## Step 2: Report the Self-Diagnostic (Home Agent)

Give the user a concise status summary of Home Agent itself:

- **Harnesses & Auth:** `agy` version & Google sign-in state; `pi` version, `PI WEB` service state (`sessiond`/`server`), and whether a model provider (`gemini_api_key` or Pi `/login`) is configured.
- **Safety & Boundaries:** AppArmor enforcement status (`apparmor`), active `ha-public-hygiene` pre-tool hooks for both `agy` and `pi`, `agy_default_mode` (default interactive confirmation vs `accept-edits`), and host resources (CPU cores, free RAM, free disk on `/data` and `/homeassistant`).
- **Tooling:** `hass-mcp` enabled, `ha-ws`, `ha`, `gh` auth state, `/homeassistant` Git + `ha-git-guard` status, and companion `playwright-browser` / `ha-browser` availability.

If any service is stopped or failed, highlight it clearly with the exact fix before moving on.

## Step 3: Guide Remote Setup

Check `remote_setup` in the diagnostic output and ask the user which remote access workflow(s) they want configured:

1. **PI WEB via Home Assistant Ingress (`/pi/`):**
   - Already inherits existing Home Assistant remote access (Nabu Casa, Tailscale, Cloudflare Tunnel, or reverse proxy) with zero extra ports.
   - If `provider_auth_ready` is `false`, guide the user to either set `gemini_api_key` in **Home Agent → Configuration** (and restart) or open the **Terminal** tab and run `pi` → `/login` (e.g., `/login google-ai-ultra` or another provider).
   - If they expose Home Assistant on a custom domain and want extra host-header restriction, mention `pi_web_allowed_hosts`.

2. **Antigravity Remote Control (`antigravity.google.com` + Antigravity Mobile iOS/Android):**
   - Outbound-only tunnel (zero inbound ports), intentionally **off by default** for safety.
   - If the user wants it:
     1. In Home Assistant, open **Settings → Apps → Home Agent → Configuration**.
     2. Set `enable_agy_remote_control: true` (optionally set `agy_remote_name` and review `agy_default_mode` — keep `default` unless they explicitly want auto-accepted edits).
     3. Save and restart **Home Agent**.
     4. Open **Home Agent → Terminal** and run `agy login --no-browser`, then complete the Google Account sign-in link. Home Agent detects sign-in and starts `agy --remote-control server run` automatically within ~15 seconds.

3. **Optional Companion Tools:**
   - **Headless Browser (`playwright-browser`):** If `browser.state` is `not_installed`, offer to have them install the **Playwright Browser** App from **HA Agent Apps** (leaving `boot: manual` — Home Agent starts it on demand for `ha-browser` visual dashboard/card verification).
   - **GitHub CLI (`gh`):** If they plan to back up `/homeassistant` to GitHub or open PRs, mention `gh auth login` (persisted in `/data/state/gh`) and adding any personal/house terms to `/data/state/public-hygiene-denylist.txt`.

## Step 4: Report the Home Assistant Diagnostic (`hass`)

Summarize `home_assistant` cleanly without dumping raw PII or noisy entity lists:

- **Core, OS & Supervisor:** HA Core version (and whether an update is available or `safe_mode` is active), OS/Supervisor versions, and whether Supervisor reports `healthy: true` / `supported: true`.
- **Actionable Health Signals:**
  - Active Supervisor Resolution issues (`resolution.issues`, `unhealthy`, `unsupported`).
  - Active `persistent_notification.*` alerts (if > 0, offer to inspect them via `hass-mcp`).
  - Core log error/warning totals and the top components producing `ERROR` entries.
  - Entity inventory summary (total count, top domains, `unavailable` / `unknown` counts, off automations) and installed Apps with pending updates.
  - Configuration layout (`configuration.yaml`, `secrets.yaml`, `custom_components/` count, and Git / `ha-git-guard` status).

## Step 5: Make Tailored Initial Suggestions & Personalize

Present 3–5 concrete, prioritized next steps grounded directly in `suggestions` and the diagnostics above (for example: resolving Supervisor issues, triaging top failing integrations or unavailable entities, enabling Git + `ha-git-guard` in `/homeassistant`, installing `playwright-browser`, or creating a first automation/dashboard review).

Also offer to record 2–3 house-specific preferences (naming conventions, quiet hours, do-not-touch devices) in `/homeassistant/.home-agent/AGENTS.user.md` so every future `agy` and `pi` session respects them.

## Step 6: Mark First-Run Complete

Once the user has reviewed the diagnostic and remote setup guidance (or asked to skip), record completion so future sessions start without repeating onboarding:

```bash
ha-first-run complete --notes "Initial diagnostics and remote setup reviewed"
```

Let the user know they can re-run `/skill:first-run` (or `ha-first-run diag`) anytime, or run `ha-first-run reset` to re-trigger automatic onboarding.

## Guardrails

- **Read-only by default:** Never modify Home Assistant configs, restart Core, or enable Remote Control without the user's explicit confirmation.
- **Protect secrets & PII:** Never print `$SUPERVISOR_TOKEN`, `$GEMINI_API_KEY`, or contents of `secrets.yaml`. Keep any future external PRs/issues free of personal entities, URLs, and house details.
