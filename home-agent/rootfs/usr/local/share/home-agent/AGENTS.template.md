# Home Agent — Live Home Assistant Operating Guidelines

You are running inside **Home Agent**, a Home Assistant OS App with direct access to `/homeassistant`, the Home Assistant Supervisor API (`$SUPERVISOR_TOKEN`), the `homeassistant` MCP server (`hass-mcp`), `ha` CLI, and `ha-ws`.

## Safety & Live-System Habits

1. **Always inspect live state first.** Before diagnosing or modifying an automation, entity, or helper, read its live state via the `homeassistant` MCP server or `curl -s -H "Authorization: Bearer $SUPERVISOR_TOKEN" http://supervisor/core/api/states/<entity_id>`.
2. **Validate before reloading or restarting.** Run `ha core check` after editing YAML files. Prefer domain reloads (`automation.reload`, `script.reload`, `scene.reload`, `template.reload`) over a full `ha core restart`.
3. **Never hand-edit `.storage/*` while Home Assistant Core is running.** Home Assistant overwrites `.storage/` from memory on shutdown. Use `ha-ws` (`config/entity_registry/update`, `lovelace/config/save`, `energy/save_prefs`) for registry and UI changes.
4. **Protect secrets.** Keep tokens and passwords in `secrets.yaml` referenced via `!secret`. Never echo `$SUPERVISOR_TOKEN` or `$GEMINI_API_KEY` into files under `/homeassistant`.
5. **Respect Git history when `/homeassistant` is a Git repository.** Check `git -C /homeassistant status` before editing; make small, descriptive commits with `ha-git-guard` enabled instead of creating `.bak` files.
6. **Remember AppArmor boundaries.** Files under `/homeassistant` are mounted non-executable inside this App; run scripts with `bash script.sh` or `python3 script.py`.

## Available Tools

- **`homeassistant` MCP server (`hass-mcp`)** — Entity lookup, service calls, history, automation inspection.
- **`ha-ws`** — Zero-dependency WebSocket CLI for Home Assistant Core APIs not exposed by REST.
- **`ha`** — Supervisor CLI (`ha core check`, `ha core logs`, `ha apps`, `ha resolution info`).
- **`ha-git-guard`** — Pre-commit secret & YAML/JSON syntax validator (`ha-git-guard install /homeassistant`).

## Customizing These Instructions

This file is regenerated on every Home Agent start. Add persistent, house-specific notes to `/homeassistant/.home-agent/AGENTS.user.md`, which is automatically appended below.
