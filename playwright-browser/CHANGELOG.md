# Changelog

## 0.1.2

- Hardened CDP bridge security: removed `--remote-allow-origins=*` from Chromium and rejected HTTP/WebSocket requests carrying a browser `Origin` header with `403 Forbidden`, preventing cross-origin CDP hijacking from pages under test.
- Dropped Chromium process privileges from `root` to the image's non-root `pwuser` account.
- Added configurable `idle_timeout_minutes` (default `15`, `0` to disable) so Chromium shuts down cleanly when idle (ignoring local Docker healthchecks) to reclaim RAM on small hosts; `ha-browser` restarts it on demand.
- Enabled `init: true`, added `SIGCHLD` orphan reaping, pruned stale `/tmp/playwright-chrome-*` directories on boot, capped HTTP request bodies at 1 MiB, handled empty `204`/`304`/`HEAD` responses, and properly cancelled sibling WebSocket relay tasks on EOF.

## 0.1.1

- Hardcoded the immutable multi-arch OCI manifest-index digest for `mcr.microsoft.com/playwright:v1.66.1-noble` directly in `Dockerfile` and removed `build.yaml` so Home Assistant Supervisor's `RE_DOCKER_IMAGE_BUILD` validation cannot fall back to Alpine.
- Added transparent 256×256 App icon & logo (`icon.png` / `logo.png`).

## 0.1.0

- Initial release of the clean-room **Playwright Browser** companion App.
- Pinned `mcr.microsoft.com/playwright:v1.66.1-noble` by SHA-256 digest for `amd64` and `aarch64`.
- Enabled ANGLE/SwiftShader software WebGL rendering by default (`enable_webgl: true`).
- Exposed CDP on port `9222` strictly on the internal Home Assistant App network (no host port mapping) with a Host-rewriting bridge for Docker DNS container names.
