# Playwright Browser Documentation

**Playwright Browser** is an optional companion App for **Home Agent** that runs headless Chromium with software WebGL (`ANGLE` + `SwiftShader`) over the Chrome DevTools Protocol (CDP) on the internal Home Assistant App network (`port 9222`).

## Setup

1. Install **Playwright Browser** from the **HA Agent Apps** repository.
2. Leave **Start on boot** disabled (`boot: manual`). **Home Agent** automatically discovers this App through Home Assistant Supervisor and starts it on demand whenever `ha-browser` runs (or when you click **Start / Test** in the **Companion Tools** card of the Home Agent Web UI).

## Configuration

| Option | Default | Description |
| :--- | :--- | :--- |
| `enable_webgl` | `true` | Enables software WebGL (`ANGLE` + `SwiftShader`) so 3D and WebGL dashboards render instead of appearing blank. |
| `idle_timeout_minutes` | `15` | Automatically stops the App after this many minutes with no CDP activity (`0` disables auto-shutdown) so RAM is freed on small hosts when idle. |
| `extra_chromium_args` | `[]` | Optional extra Chromium flags (must start with `--`). |

## Security Notes

- **Never publish port `9222` to the host.** CDP grants unauthenticated control over a browser that can reach your LAN and Home Assistant. This App exposes port `9222` only on the internal Home Assistant container network.
- The internal CDP bridge rejects HTTP and WebSocket requests carrying a browser `Origin` header (`403 Forbidden`) to protect against cross-origin/DNS-rebinding abuse.
- Chromium runs as the non-root `pwuser` user inside the container.

## Out of Scope

- Screenshots show what headless Chromium rendered, not what a physical wall tablet or TV is displaying.
- Intended for verifying dashboards, custom pages under `/local/`, and static sites built or edited by Home Agent — not general web research.
