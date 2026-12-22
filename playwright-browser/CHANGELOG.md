# Changelog

## 0.1.0

- Initial release of the clean-room **Playwright Browser** companion App.
- Pinned `mcr.microsoft.com/playwright:v1.66.1-noble` by SHA-256 digest for `amd64` and `aarch64`.
- Enabled ANGLE/SwiftShader software WebGL rendering by default (`enable_webgl: true`).
- Exposed CDP on port `9222` strictly on the internal Home Assistant App network (no host port mapping) with a Host-rewriting bridge for Docker DNS container names.
