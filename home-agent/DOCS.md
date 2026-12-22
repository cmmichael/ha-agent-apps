# Home Agent Documentation

See [README.md](README.md) for architecture overview and verification status.

## First-Time Sign-In

### Antigravity (`agy`)
1. Open the **Terminal** tab in Home Agent and run:
   ```bash
   agy login --no-browser
   ```
2. Complete sign-in in your browser and paste the authorization code back into the terminal.
3. To enable remote access via `antigravity.google.com` and Antigravity Mobile, set `enable_agy_remote_control: true` in the **Configuration** tab and restart Home Agent.

### Pi Coding Agent (`pi` + `PI WEB`)
- **API Key (Gemini):** Set `gemini_api_key` in the Home Agent **Configuration** tab and restart.
- **OAuth / Subscription (e.g. Google AI Ultra, Anthropic, OpenAI):** Open the **Terminal** tab, run `pi`, and type `/login` to connect your provider.

## Customizing Agent Instructions

Home Agent writes `/homeassistant/.home-agent/AGENTS.md` on every start with live Home Assistant guidelines, and creates `/homeassistant/.home-agent/AGENTS.user.md` once (never overwritten). Add house-specific conventions and guardrails to `AGENTS.user.md`.

## Security Notes

- Ingress port `8099` only accepts connections from Home Assistant Supervisor (`172.30.32.2`) and container loopback (`127.0.0.1` / `::1`).
- Home Agent has read/write access to `/homeassistant` and Supervisor Manager API access so your agents can validate configs, reload domains, and inspect logs.
- Persistent credentials live under `/data/state/` rather than `/homeassistant/`, keeping them out of Git repositories in `/homeassistant/`.
- `ha-git-guard install` will refuse to overwrite an existing `core.hooksPath` in `/homeassistant` unless `--force` is passed (important if you already use another App's Git hook).
