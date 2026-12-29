---
name: first-run
description: First-run onboarding and environment diagnostic for Home Agent. Use on initial session startup (when /data/state/first-run-completed.json does not exist yet) or whenever the user asks to run first-run setup, check remote access, or run a self + Home Assistant diagnostic.
---

# Home Agent First-Run Onboarding & Diagnostics

Use this procedure whenever you start a fresh Home Agent installation (marker `/data/state/first-run-completed.json` is absent) or when the user asks to run first-run setup or diagnostics.

**Always answer the user's actual prompt first.** Do not hijack an unrelated question or urgent request with a wall of boilerplate — answer their question directly, then append a concise, signal-first onboarding summary and skip setup walkthroughs for harnesses that are already active.

## Step 1: Collect a Live Read-Only Snapshot

Run the built-in diagnostic helper first (it never exposes secrets or tokens):

```bash
ha-first-run diag --json
```

Read the JSON sections: `self`, `remote_setup`, `home_assistant`, and `suggestions`.

## Step 2: Report the Self-Diagnostic (Home Agent)

Give the user a concise status summary of Home Agent itself:

- **Harnesses & Auth:** `agy` version, Google sign-in state, live Remote Control state (`remote_control_enabled` / `remote_control_state`), and `permission_preset` (`request-review`, `auto`, or `turbo`); `pi` version, `PI WEB` service state (`sessiond`/`server`), and whether a model provider (`gemini_api_key` or Pi `/login`) is configured.
- **Safety & Boundaries:** AppArmor enforcement status (`apparmor`), active `ha-public-hygiene` pre-tool hooks for both `agy` and `pi`, `agy_default_mode` + `permission_preset`, and host resources (CPU cores, free RAM, free disk on `/data` and `/homeassistant`).
- **Tooling:** `hass-mcp` enabled, `ha-ws`, `ha`, `gh` auth state, `/homeassistant` Git + `ha-git-guard` status (`tracks_sensitive_files`), and companion `playwright-browser` / `ha-browser` availability.

If any service is stopped or failed, highlight it clearly with the exact fix before moving on.

## Step 3: Guide Remote Setup (Skip Workflows Already Active)

Check `remote_setup` in the diagnostic output and only walk through unconfigured workflows the user may want:

1. **Antigravity Remote Control (`antigravity.google.com` + Antigravity Mobile iOS/Android):**
   - Outbound-only tunnel (zero inbound ports), opt-in by default.
   - If `enabled` is `true` and `signed_in` is `true` (or `state` is `"running"`), simply confirm it is active in one line (noting the current `permission_preset`) — do not repeat opt-in steps.
   - Otherwise, explain the one-click flow: open **Home Agent** in the Home Assistant sidebar, click **Sign in to Antigravity**, and complete the Google sign-in link in the embedded terminal (Remote Control starts automatically and persists across restarts). Users can also pause/resume Remote Control and switch **Host Default Permission Preset** (`request-review`, `auto`, or `turbo`) directly from the same Web UI tab.

2. **PI WEB via Home Assistant Ingress (`/pi/`, optional secondary workspace):**
   - Already inherits existing Home Assistant remote access (Nabu Casa, Tailscale, Cloudflare Tunnel, or reverse proxy) with zero extra ports.
   - If `provider_auth_ready` is `false`: mention briefly (as optional if Antigravity is already active) that they can set **Gemini API key** in **Home Agent Web UI → Settings** (applied live, no restart required) or open **Terminal** and run `pi` → `/login`.
   - If they expose Home Assistant on a custom domain and want extra host-header restriction, mention **PI WEB allowed hosts** (`pi_web_allowed_hosts`) in **Home Agent Web UI → Settings**.

3. **Optional Companion Tools:**
   - **Headless Browser (`playwright-browser`):** If `browser.state` is `not_installed`, offer to have them install **Playwright Browser** from **HA Agent Apps** (leaving `boot: manual` — Home Agent starts it on demand for `ha-browser` visual dashboard/card verification, or they can start/test it anytime from the **Companion Tools** card in the Web UI).
   - **GitHub CLI (`gh`):** If they plan to sync `/homeassistant` with GitHub or open PRs, mention `gh auth login` (and `gh auth setup-git` for HTTPS pushes — both persist under `/data/state/`) and adding any personal/house terms to `/data/state/public-hygiene-denylist.txt`.

## Step 4: Report the Home Assistant Diagnostic (`hass`)

Summarize `home_assistant` cleanly without dumping raw PII or noisy entity lists:

- **Core, OS & Supervisor:** HA Core version (and whether an update is available or `safe_mode` is active), OS/Supervisor versions, and whether Supervisor reports `healthy: true` / `supported: true`.
- **Actionable Health Signals:**
  - Active Supervisor Resolution issues (`resolution.issues`, `unhealthy`, `unsupported`). When `no_current_backup` is reported, check `home_assistant.backups` (`full_count`, `partial_count`, `latest_full_date`, `latest_partial_date`) so partial-only backup schedules aren't misreported as having no backups.
  - Active `persistent_notification.*` alerts (if > 0, offer to inspect them via `hass-mcp`).
  - Core log error/warning totals and the top components producing `ERROR` entries.
  - Entity inventory summary (total count, top domains, `unavailable` / `unknown` counts, off automations) and installed Apps with pending updates. When triaging unavailable entities later, group them by integration platform via `ha-ws '{"type":"config/entity_registry/list"}'` rather than dumping raw lists.
  - Configuration layout (`configuration.yaml`, `secrets.yaml`, `custom_components/` count, and Git / `ha-git-guard` status).

## Step 5: Make Tailored Initial Suggestions & Personalize

Present 3–5 concrete, prioritized next steps grounded directly in `suggestions` and the diagnostics above (for example: resolving Supervisor issues, triaging top failing integrations or unavailable entities, installing `playwright-browser`, or reviewing key automations/dashboards).

- **Git guard caveat:** Before suggesting `ha-git-guard install /homeassistant`, check `workspace.git.tracks_sensitive_files`. If `true`, warn the user that `ha-git-guard` blocks commits touching tracked `secrets.yaml` / `.storage/*` files (common in private full-config backup repos) and sets a container-local `core.hooksPath` invisible to other Apps.
- **Personalize house rules:** Offer to record 2–3 house-specific preferences (naming conventions, quiet hours, do-not-touch devices) in `/homeassistant/.home-agent/AGENTS.user.md` — Home Agent automatically syncs edits into live `agy` and `pi` instructions within seconds (or run `ha-first-run sync-instructions` immediately).

## Step 6: Mark First-Run Complete

Once the user has reviewed the diagnostic and remote setup guidance (or asked to skip), record completion so future sessions start without repeating onboarding:

```bash
ha-first-run complete --notes "Initial diagnostics and remote setup reviewed"
```

Let the user know they can re-run `/skill:first-run` (or `ha-first-run diag`) anytime, run `ha-first-run reset` to clear only the onboarding completion marker (keeping sign-ins and conversations), or run `ha-first-run reset --all` / click **Reset all** in the Home Agent topbar to sign out and purge all saved conversations and app state under `/data/state/` while preserving `/homeassistant` and Web UI settings.

## Guardrails

- **Read-only by default:** Never modify Home Assistant configs, restart Core, install Git hooks, or enable Remote Control without the user's explicit confirmation.
- **Protect secrets & PII:** Never print `$SUPERVISOR_TOKEN`, `$GEMINI_API_KEY`, or contents of `secrets.yaml`. Keep any future external PRs/issues free of personal entities, URLs, and house details.
