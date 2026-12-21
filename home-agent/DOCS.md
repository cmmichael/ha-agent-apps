# Home Agent Documentation

See [README.md](README.md) for quickstart and feature overview.

## First-Time Sign-In

### Antigravity (`agy`)
Open the **Terminal** tab in Home Agent and run:
```bash
agy login --no-browser
```
Follow the URL printed in the terminal, sign in with your Google Account, and paste the authorization code. Once authenticated, Home Agent automatically launches the background Antigravity Remote Control server (`agy --remote-control server run`).

### Pi Coding Agent (`pi` + `PI WEB`)
- **API Key (simplest for Gemini):** Set `gemini_api_key` in the Home Agent **Configuration** tab and restart.
- **OAuth / Subscription (e.g. Google AI Ultra, Anthropic, OpenAI):** Open the **Terminal** tab, run `pi`, and type `/login` to connect your provider.

## Customizing Agent Instructions

Home Agent writes `/homeassistant/.home-agent/AGENTS.md` on every start with live Home Assistant operational guidelines, and creates `/homeassistant/.home-agent/AGENTS.user.md` once (never overwritten). Add your house-specific conventions, naming schemes, and guardrails to `AGENTS.user.md`.

## Security Notes

- Home Agent has read/write access to `/homeassistant` and Supervisor Manager API access so your agents can check configs, reload domains, and inspect logs.
- Keep your Home Assistant remote access authenticated (Nabu Casa, Tailscale, Cloudflare Access, etc.). Do not expose internal ports directly to the public internet.
- Persistent credentials live under `/data/state/` rather than `/homeassistant/`, keeping them out of Git repositories in `/homeassistant/`.
