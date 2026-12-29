# Playwright Browser

Companion Home Assistant App providing headless Chromium with **software WebGL (`ANGLE` + `SwiftShader`)** over the Chrome DevTools Protocol (CDP) on port `9222` on the internal Home Assistant App network.

## Highlights

- **On-demand startup (`boot: manual`) & idle auto-shutdown:** Starts automatically when **Home Agent** runs `ha-browser`, and automatically shuts down after `idle_timeout_minutes` (default `15`, set `0` to disable) of inactivity so it consumes zero RAM when not needed.
- **Software WebGL rendering enabled by default:** Launches Chromium as non-root `pwuser` with `--headless=new --disable-gpu-sandbox --use-gl=angle --use-angle=swiftshader --enable-webgl --enable-unsafe-swiftshader --ignore-gpu-blocklist` so WebGL and 3D canvases render instead of appearing blank.
- **Pinned immutable base images:** Built from `mcr.microsoft.com/playwright:v1.66.1-noble` pinned by SHA-256 digest for both `amd64` and `aarch64`.
- **Internal network only & DNS-rebinding defense (security):** CDP provides unauthenticated control of a browser that can reach your LAN and Home Assistant. **Never publish port `9222` to the host** — this App intentionally declares no `ports:` mapping so only sibling Home Assistant Apps on the internal Docker network can connect, and its CDP bridge rejects requests carrying a browser `Origin` header (`403 Forbidden`).

## Using a Different Browser App

Home Agent discovers any installed Home Assistant App whose slug contains `playwright-browser` (or you can override **Browser CDP host** in **Home Agent Web UI → Settings**). If you use a different Chromium/Playwright container and WebGL canvases render blank, pass these Chromium flags:

```text
--headless=new --disable-gpu-sandbox --use-gl=angle --use-angle=swiftshader --enable-webgl --enable-unsafe-swiftshader --ignore-gpu-blocklist
```

## Out of Scope

- **Not a view of physical screens:** Screenshots prove what headless Chromium rendered, not what a wall tablet or TV is displaying. Check device state separately.
- **Not a general web-research browser:** Intended for verifying dashboards, custom pages under `/local/`, and static sites built or edited by Home Agent.
