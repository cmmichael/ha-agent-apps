"""Call-time discovery and on-demand startup for an external Chromium CDP browser."""

from __future__ import annotations

import dataclasses
import json
import os
import socket
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Any

from config import AppOptions, load_options

DEFAULT_CDP_PORT = 9222
DEFAULT_SUPERVISOR_URL = "http://supervisor"
DEFAULT_START_WAIT_SECONDS = 120.0


class BrowserDiscoveryError(RuntimeError):
    """Raised when no external Playwright Browser CDP endpoint can be reached."""


@dataclasses.dataclass(frozen=True)
class BrowserEndpoint:
    host: str
    port: int = DEFAULT_CDP_PORT
    slug: str | None = None
    source: str = "supervisor"
    state: str = "ready"
    browser_version: str = ""

    @property
    def endpoint_url(self) -> str:
        if not self.host:
            return ""
        host_fmt = f"[{self.host}]" if ":" in self.host and not self.host.startswith("[") else self.host
        return f"http://{host_fmt}:{self.port}"

    def to_status_dict(self, *, playwright_mcp_enabled: bool = False) -> dict[str, Any]:
        return {
            "state": self.state,
            "slug": self.slug,
            "endpoint": self.endpoint_url,
            "version": self.browser_version,
            "source": self.source,
            "playwright_mcp_enabled": playwright_mcp_enabled,
        }


def parse_host_port(raw: str, default_port: int = DEFAULT_CDP_PORT) -> tuple[str, int]:
    """Parse 'host', 'host:port', IPv6 literal, or 'http(s)://host:port' into (host, port)."""
    import ipaddress

    cleaned = raw.strip()
    if not cleaned:
        raise ValueError("Empty browser CDP host")
    if "://" not in cleaned:
        try:
            ipaddress.ip_address(cleaned)
            return cleaned, default_port
        except ValueError:
            pass
        cleaned = f"http://{cleaned}"
    parsed = urllib.parse.urlparse(cleaned)
    host = parsed.hostname or ""
    if not host:
        raise ValueError(f"Invalid browser CDP host: {raw!r}")
    port = parsed.port or default_port
    return host, port


def resolve_host_ips(host: str) -> set[str]:
    """Resolve all IP addresses for a hostname (used for relay client allowlisting)."""
    ips: set[str] = set()
    try:
        for info in socket.getaddrinfo(host, None, proto=socket.IPPROTO_TCP):
            sockaddr = info[4]
            if sockaddr:
                ips.add(str(sockaddr[0]))
    except OSError:
        pass
    return ips


def _cdp_http_json(host: str, port: int, path: str, *, method: str = "GET", timeout: float = 4.0) -> Any:
    """Query a CDP HTTP endpoint, falling back to an IP Host header if Chromium rejects DNS Host."""
    host_fmt = f"[{host}]" if ":" in host and not host.startswith("[") else host
    url = f"http://{host_fmt}:{port}{path}"
    req = urllib.request.Request(url, method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            if resp.status == 200:
                raw = resp.read().decode("utf-8", errors="replace")
                return json.loads(raw) if raw.strip().startswith(("{", "[")) else raw
    except urllib.error.HTTPError as exc:
        if exc.code not in (400, 403, 500):
            raise
        # Compatibility fallback for raw Chromium instances rejecting non-IP Host headers
        req_fb = urllib.request.Request(url, method=method, headers={"Host": f"127.0.0.1:{port}"})
        with urllib.request.urlopen(req_fb, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8", errors="replace")
            return json.loads(raw) if raw.strip().startswith(("{", "[")) else raw
    return None


def probe_cdp_version(host: str, port: int = DEFAULT_CDP_PORT, *, timeout: float = 3.0) -> dict[str, Any] | None:
    """Return parsed /json/version dict if CDP is answering, else None."""
    try:
        data = _cdp_http_json(host, port, "/json/version", timeout=timeout)
        if isinstance(data, dict) and ("Browser" in data or "webSocketDebuggerUrl" in data):
            return data
    except Exception:
        pass
    return None


def _supervisor_request(
    supervisor_url: str,
    token: str,
    path: str,
    *,
    method: str = "GET",
    timeout: float = 10.0,
) -> dict[str, Any]:
    url = f"{supervisor_url.rstrip('/')}{path}"
    headers = {"Accept": "application/json"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    data = b"" if method.upper() in ("POST", "PUT", "PATCH") else None
    req = urllib.request.Request(url, data=data, method=method, headers=headers)
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


def find_supervisor_browser_addon(
    supervisor_url: str,
    token: str,
    *,
    timeout: float = 8.0,
) -> tuple[str | None, str | None, str | None]:
    """Query Supervisor /addons and return (slug, hostname, state) for any playwright-browser App."""
    payload = _supervisor_request(supervisor_url, token, "/addons", timeout=timeout)
    data = payload.get("data", payload) if isinstance(payload, dict) else {}
    addons = data.get("addons", []) if isinstance(data, dict) else []
    if not isinstance(addons, list):
        return None, None, None

    matches: list[dict[str, Any]] = []
    for addon in addons:
        if not isinstance(addon, dict):
            continue
        slug = str(addon.get("slug") or "")
        if "playwright-browser" in slug.lower():
            matches.append(addon)

    if not matches:
        return None, None, None

    # Prefer a currently started browser add-on if multiple are installed
    matches.sort(key=lambda a: (str(a.get("state", "")).lower() != "started", str(a.get("slug", ""))))
    chosen = matches[0]
    slug = str(chosen["slug"])
    hostname = slug.replace("_", "-")
    state = str(chosen.get("state") or "unknown").lower()
    return slug, hostname, state


def start_supervisor_addon(supervisor_url: str, token: str, slug: str, *, timeout: float = 30.0) -> None:
    """Ask Home Assistant Supervisor to start the discovered browser add-on."""
    _supervisor_request(supervisor_url, token, f"/addons/{urllib.parse.quote(slug, safe='')}/start", method="POST", timeout=timeout)


def resolve_browser_endpoint(
    *,
    override_host: str = "",
    start_on_demand: bool = False,
    wait_seconds: float = DEFAULT_START_WAIT_SECONDS,
    supervisor_url: str | None = None,
    supervisor_token: str | None = None,
    options: AppOptions | None = None,
) -> BrowserEndpoint:
    """Resolve the external Chromium CDP endpoint at call time (never cached from boot)."""
    opts = options if options is not None else load_options()
    # Explicit CLI arg or per-invocation HA_BROWSER_CDP_HOST wins, then live Web UI settings.json
    raw_override = (
        override_host.strip()
        or os.environ.get("HA_BROWSER_CDP_HOST", "").strip()
        or opts.browser_cdp_host.strip()
    )

    if raw_override:
        host, port = parse_host_port(raw_override)
        info = probe_cdp_version(host, port)
        if info is not None:
            return BrowserEndpoint(
                host=host,
                port=port,
                slug=None,
                source="override",
                state="ready",
                browser_version=str(info.get("Browser") or ""),
            )
        if start_on_demand:
            raise BrowserDiscoveryError(
                f"Configured browser CDP endpoint http://{host}:{port} did not answer /json/version. "
                "Start the external Playwright Browser container or update `browser_cdp_host` in Home Agent Settings."
            )
        return BrowserEndpoint(host=host, port=port, slug=None, source="override", state="unreachable")

    sup_url = (supervisor_url or os.environ.get("HA_SUPERVISOR_URL") or DEFAULT_SUPERVISOR_URL).strip()
    token = (
        supervisor_token
        if supervisor_token is not None
        else (os.environ.get("SUPERVISOR_TOKEN") or os.environ.get("HA_TOKEN") or "")
    ).strip()

    try:
        slug, hostname, addon_state = find_supervisor_browser_addon(sup_url, token)
    except Exception as exc:
        if start_on_demand:
            raise BrowserDiscoveryError(
                f"Could not query Home Assistant Supervisor ({sup_url}/addons) to discover Playwright Browser: {exc}. "
                "Install the 'Playwright Browser' App or set `browser_cdp_host` in Home Agent Settings."
            ) from exc
        return BrowserEndpoint(host="", port=DEFAULT_CDP_PORT, slug=None, source="supervisor", state="unreachable")

    if not slug or not hostname:
        if start_on_demand:
            raise BrowserDiscoveryError(
                "No Playwright Browser App was found in Home Assistant Supervisor (expected an installed App whose "
                "slug contains 'playwright-browser'). Install the 'Playwright Browser' App from HA Agent Apps "
                "(Settings -> Apps -> Install app) or set `browser_cdp_host` in Home Agent Settings."
            )
        return BrowserEndpoint(host="", port=DEFAULT_CDP_PORT, slug=None, source="supervisor", state="not_installed")

    info = probe_cdp_version(hostname, DEFAULT_CDP_PORT)
    if info is not None:
        return BrowserEndpoint(
            host=hostname,
            port=DEFAULT_CDP_PORT,
            slug=slug,
            source="supervisor",
            state="ready",
            browser_version=str(info.get("Browser") or ""),
        )

    if not start_on_demand:
        reported_state = "stopped" if addon_state != "started" else "unreachable"
        return BrowserEndpoint(host=hostname, port=DEFAULT_CDP_PORT, slug=slug, source="supervisor", state=reported_state)

    # M3: Browser add-on boots manually; start it on demand via Supervisor (skip POST if already booting)
    if addon_state != "started":
        try:
            start_supervisor_addon(sup_url, token, slug)
        except urllib.error.HTTPError as exc:
            # HTTP 400 commonly means another concurrent call already started the add-on; proceed to readiness poll
            if exc.code != 400:
                raise BrowserDiscoveryError(
                    f"Found Playwright Browser App '{slug}' (host '{hostname}'), but failed to start it via Supervisor: {exc}. "
                    f"Start '{slug}' manually in Home Assistant Settings -> Apps and inspect its logs."
                ) from exc
        except Exception as exc:
            raise BrowserDiscoveryError(
                f"Found Playwright Browser App '{slug}' (host '{hostname}'), but failed to start it via Supervisor: {exc}. "
                f"Start '{slug}' manually in Home Assistant Settings -> Apps and inspect its logs."
            ) from exc

    deadline = time.monotonic() + max(1.0, float(wait_seconds))
    while time.monotonic() < deadline:
        info = probe_cdp_version(hostname, DEFAULT_CDP_PORT, timeout=3.0)
        if info is not None:
            return BrowserEndpoint(
                host=hostname,
                port=DEFAULT_CDP_PORT,
                slug=slug,
                source="supervisor",
                state="ready",
                browser_version=str(info.get("Browser") or ""),
            )
        time.sleep(1.0)

    raise BrowserDiscoveryError(
        f"Started Playwright Browser App '{slug}' via Supervisor, but http://{hostname}:{DEFAULT_CDP_PORT}/json/version "
        f"did not respond within {int(wait_seconds)}s. Check the '{slug}' App logs in Home Assistant Settings -> Apps."
    )


def probe_browser_status(options: AppOptions | None = None) -> dict[str, Any]:
    """Read-only browser discovery snapshot for Home Agent's /api/status endpoint."""
    opts = options if options is not None else load_options()
    try:
        ep = resolve_browser_endpoint(start_on_demand=False, options=opts)
        return ep.to_status_dict(playwright_mcp_enabled=opts.enable_playwright_mcp)
    except Exception:
        return BrowserEndpoint(host="", port=DEFAULT_CDP_PORT, state="unreachable").to_status_dict(
            playwright_mcp_enabled=opts.enable_playwright_mcp
        )
