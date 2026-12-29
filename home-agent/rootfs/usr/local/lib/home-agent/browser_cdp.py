"""Zero-dependency Chrome DevTools Protocol (CDP) client, URL policy, and tab manager."""

from __future__ import annotations

import base64
import dataclasses
import fcntl
import ipaddress
import json
import os
import pathlib
import socket
import struct
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Any, Callable

DEFAULT_STATE_DIR = pathlib.Path("/run/home-agent")
DEFAULT_ALLOWED_HOSTS = frozenset({
    "127.0.0.1",
    "localhost",
    "::1",
    "supervisor",
    "homeassistant",
    "homeassistant.local",
})
LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})
DEFAULT_BLOCKED_CDP_PORTS = frozenset({9222, 9223})
MAX_CDP_HANDSHAKE_BYTES = 65536
MAX_CDP_FRAME_BYTES = 64 * 1024 * 1024


class CDPError(RuntimeError):
    """Raised on CDP connection, protocol, or target errors."""


class NavigationBlockedError(RuntimeError):
    """Raised when a navigation targets a host outside the configured allowlist (M8)."""


def _xor_mask(data: bytes, mask: bytes) -> bytes:
    """Fast chunked XOR masking for RFC 6455 WebSocket payloads."""
    if not data:
        return b""
    n = len(data)
    full_mask = (mask * ((n // 4) + 1))[:n]
    return (int.from_bytes(data, "big") ^ int.from_bytes(full_mask, "big")).to_bytes(n, "big")


def _extract_host_token(raw: str) -> str:
    """Normalize a host, IPv6 literal, host:port, or URL into a bare lowercase hostname."""
    cleaned = raw.strip().lower()
    if not cleaned:
        return ""
    if "://" in cleaned:
        parsed = urllib.parse.urlparse(cleaned)
        return (parsed.hostname or "").lower()
    if cleaned.startswith("*."):
        # Preserve wildcard prefix while stripping optional :port
        rest = cleaned[2:]
        if ":" in rest:
            rest = rest.split(":", 1)[0]
        return f"*.{rest}" if rest else ""
    # Bare IPv6 address (e.g. "::1" or "fd00::1") without brackets
    try:
        ipaddress.ip_address(cleaned)
        return cleaned
    except ValueError:
        pass
    parsed = urllib.parse.urlparse(f"http://{cleaned}")
    return (parsed.hostname or "").lower()


def _effective_port(parsed: urllib.parse.ParseResult) -> int:
    if parsed.port is not None:
        return int(parsed.port)
    return 443 if parsed.scheme in ("https", "wss") else 80


@dataclasses.dataclass
class UrlPolicy:
    """Host allowlist policy for headless browser navigation (M8)."""

    allowed_hosts: set[str]
    allow_external: bool = False
    blocked_cdp_endpoints: set[tuple[str, int]] = dataclasses.field(default_factory=set)

    @classmethod
    def create(
        cls,
        *,
        extra_hosts: list[str] | tuple[str, ...] = (),
        relay_host: str = "",
        allow_external: bool = False,
        cdp_host: str = "",
        cdp_port: int = 9222,
    ) -> UrlPolicy:
        hosts = set(DEFAULT_ALLOWED_HOSTS)
        if relay_host:
            norm = _extract_host_token(relay_host)
            if norm:
                hosts.add(norm)
        for raw in extra_hosts:
            norm = _extract_host_token(raw)
            if norm:
                hosts.add(norm)

        blocked_cdp: set[tuple[str, int]] = set()
        for lb in LOOPBACK_HOSTS:
            for p in DEFAULT_BLOCKED_CDP_PORTS:
                blocked_cdp.add((lb, p))
        if cdp_host:
            norm_cdp = _extract_host_token(cdp_host)
            if norm_cdp:
                blocked_cdp.add((norm_cdp, int(cdp_port)))
                for p in DEFAULT_BLOCKED_CDP_PORTS:
                    blocked_cdp.add((norm_cdp, p))

        return cls(
            allowed_hosts=hosts,
            allow_external=allow_external,
            blocked_cdp_endpoints=blocked_cdp,
        )

    def check_url(self, url: str) -> tuple[bool, str]:
        cleaned = url.strip()
        if not cleaned:
            return False, "Empty URL"
        lower = cleaned.lower()
        if lower == "about:blank" or lower.startswith(("data:", "blob:")):
            return True, ""

        parsed = urllib.parse.urlparse(cleaned)
        if parsed.scheme not in ("http", "https", "ws", "wss"):
            return False, f"Disallowed URL scheme '{parsed.scheme or 'none'}' in '{url}'"

        host = (parsed.hostname or "").lower()
        if not host:
            return False, f"URL is missing a hostname: '{url}'"

        # Always block Chromium's own unauthenticated CDP ports even when allow_external=True
        port = _effective_port(parsed)
        if (host, port) in self.blocked_cdp_endpoints or (host in LOOPBACK_HOSTS and port in DEFAULT_BLOCKED_CDP_PORTS):
            return False, f"Blocked request to internal browser CDP endpoint '{host}:{port}'"

        if self.allow_external:
            return True, ""

        for allowed in self.allowed_hosts:
            if allowed.startswith("*."):
                suffix = allowed[1:]
                if host.endswith(suffix) and len(host) > len(suffix):
                    return True, ""
            elif host == allowed:
                return True, ""

        return (
            False,
            f"Navigation or request to host '{host}' is blocked by default allowlist (M8). "
            "Add it to `browser_allowed_hosts` in Home Agent Settings, pass `--allow-host`, "
            "or explicitly opt in with `browser_allow_external: true` / `--allow-external`.",
        )

    def assert_allowed(self, url: str) -> None:
        ok, reason = self.check_url(url)
        if not ok:
            raise NavigationBlockedError(reason)

    def to_playwright_allowed_origins(self) -> str:
        """Format semicolon-separated origins list for `@playwright/mcp --allowed-origins`."""
        origins: list[str] = []
        for host in sorted(self.allowed_hosts):
            h = f"[{host}]" if ":" in host and not host.startswith("[") else host
            origins.append(f"http://{h}:*")
            origins.append(f"https://{h}:*")
        return ";".join(origins)

    def build_ws_guard_script(self) -> str:
        """Return JS injected on new documents to enforce the host/CDP policy on WebSocket/EventSource."""
        allowed_list = sorted(self.allowed_hosts)
        blocked_cdp = sorted([f"{h}:{p}" for h, p in self.blocked_cdp_endpoints])
        return f"""
(() => {{
  const ALLOWED = {json.dumps(allowed_list)};
  const ALLOW_EXTERNAL = {json.dumps(bool(self.allow_external))};
  const BLOCKED_CDP = new Set({json.dumps(blocked_cdp)});
  const isAllowedUrl = (raw) => {{
    try {{
      const u = new URL(String(raw), window.location.href);
      const host = (u.hostname || "").toLowerCase().replace(/^\\[|\\]$/g, "");
      const port = u.port ? Number(u.port) : (u.protocol === "https:" || u.protocol === "wss:" ? 443 : 80);
      if (BLOCKED_CDP.has(host + ":" + port)) {{
        return false;
      }}
      if (ALLOW_EXTERNAL) {{
        return true;
      }}
      for (const a of ALLOWED) {{
        if (a.startsWith("*.")) {{
          const suffix = a.slice(1);
          if (host.endsWith(suffix) && host.length > suffix.length) return true;
        }} else if (host === a) {{
          return true;
        }}
      }}
      return false;
    }} catch (_e) {{
      return false;
    }}
  }};
  const OrigWS = window.WebSocket;
  if (OrigWS) {{
    class GuardedWebSocket extends OrigWS {{
      constructor(url, protocols) {{
        if (!isAllowedUrl(url)) {{
          throw new DOMException("WebSocket blocked by ha-browser host allowlist: " + url, "SecurityError");
        }}
        if (protocols !== undefined) {{
          super(url, protocols);
        }} else {{
          super(url);
        }}
      }}
    }}
    window.WebSocket = GuardedWebSocket;
  }}
  const OrigES = window.EventSource;
  if (OrigES) {{
    class GuardedEventSource extends OrigES {{
      constructor(url, init) {{
        if (!isAllowedUrl(url)) {{
          throw new DOMException("EventSource blocked by ha-browser host allowlist: " + url, "SecurityError");
        }}
        super(url, init);
      }}
    }}
    window.EventSource = GuardedEventSource;
  }}
}})();
"""


def _cdp_http(host: str, port: int, path: str, *, method: str = "GET", timeout: float = 10.0) -> Any:
    host_fmt = f"[{host}]" if ":" in host and not host.startswith("[") else host
    url = f"http://{host_fmt}:{port}{path}"

    def _call(extra_headers: dict[str, str] | None = None) -> Any:
        data = b"" if method.upper() == "PUT" else None
        req = urllib.request.Request(url, data=data, method=method, headers=extra_headers or {})
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8", errors="replace")
            if raw.strip().startswith(("{", "[")):
                return json.loads(raw)
            return raw

    try:
        return _call()
    except urllib.error.HTTPError as exc:
        if exc.code in (400, 403, 500):
            return _call({"Host": f"127.0.0.1:{port}"})
        raise


def list_targets(host: str, port: int, *, timeout: float = 8.0) -> list[dict[str, Any]]:
    data = _cdp_http(host, port, "/json/list", timeout=timeout)
    return data if isinstance(data, list) else []


def close_target_http(host: str, port: int, target_id: str, *, timeout: float = 5.0) -> bool:
    """Close a CDP target via HTTP. Returns True if closed or already gone, False on transient error."""
    try:
        _cdp_http(host, port, f"/json/close/{urllib.parse.quote(target_id, safe='')}", timeout=timeout)
        return True
    except urllib.error.HTTPError as exc:
        # 404 or 500 ("No such target") means target is already gone
        if exc.code in (404, 500):
            return True
        return False
    except Exception:
        return False


def _state_dir() -> pathlib.Path:
    raw = os.environ.get("HA_BROWSER_STATE_DIR", "").strip()
    base = pathlib.Path(raw) if raw else DEFAULT_STATE_DIR
    try:
        base.mkdir(parents=True, exist_ok=True)
        return base
    except OSError:
        fallback = pathlib.Path("/tmp/home-agent-browser")
        fallback.mkdir(parents=True, exist_ok=True)
        return fallback


def _proc_stat_info(pid: int) -> tuple[str, int] | None:
    """Return (state_char, starttime_ticks) from /proc/<pid>/stat if readable."""
    try:
        raw = pathlib.Path(f"/proc/{pid}/stat").read_text(encoding="utf-8", errors="replace")
        rparen = raw.rfind(")")
        if rparen < 0:
            return None
        fields = raw[rparen + 2 :].split()
        if len(fields) < 20:
            return None
        return fields[0], int(fields[19])
    except (OSError, ValueError):
        return None


def _current_pid_starttime() -> int | None:
    info = _proc_stat_info(os.getpid())
    return info[1] if info is not None else None


def _pid_alive(pid: int, expected_starttime: int | None = None) -> bool:
    if pid <= 0:
        return False
    stat = _proc_stat_info(pid)
    if stat is not None:
        state_char, starttime = stat
        if state_char in ("Z", "X", "x"):
            return False
        if expected_starttime is not None and starttime != expected_starttime:
            return False
        return True
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True


def _with_tab_registry(fn: Callable[[dict[str, Any]], Any]) -> Any:
    lock_path = _state_dir() / "browser-tabs.lock"
    reg_path = _state_dir() / "browser-tabs.json"
    with lock_path.open("a+", encoding="utf-8") as lock_handle:
        fcntl.flock(lock_handle.fileno(), fcntl.LOCK_EX)
        try:
            try:
                data = json.loads(reg_path.read_text(encoding="utf-8"))
                if not isinstance(data, dict):
                    data = {}
            except (OSError, json.JSONDecodeError):
                data = {}
            result = fn(data)
            tmp = reg_path.with_suffix(".tmp")
            tmp.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
            os.replace(tmp, reg_path)
            return result
        finally:
            fcntl.flock(lock_handle.fileno(), fcntl.LOCK_UN)


def _prune_stale_entries(reg: dict[str, Any], host: str, port: int, live_ids: set[str] | None = None) -> list[str]:
    closed: list[str] = []
    to_remove: list[str] = []
    for target_id, entry in list(reg.items()):
        if not isinstance(entry, dict):
            to_remove.append(target_id)
            continue
        if live_ids is not None and target_id not in live_ids:
            to_remove.append(target_id)
            continue
        pid = int(entry.get("pid", 0) or 0)
        raw_st = entry.get("pid_starttime")
        expected_st = int(raw_st) if isinstance(raw_st, int) else None
        if not _pid_alive(pid, expected_starttime=expected_st):
            ehost = str(entry.get("host") or host)
            eport = int(entry.get("port") or port)
            if close_target_http(ehost, eport, target_id):
                closed.append(target_id)
                to_remove.append(target_id)
    for tid in to_remove:
        reg.pop(tid, None)
    return closed


def cleanup_stale_tabs(host: str, port: int) -> list[str]:
    """Close any browser tabs still registered to dead ha-browser PIDs (S5)."""
    return _with_tab_registry(lambda reg: _prune_stale_entries(reg, host, port))


def open_managed_tab(host: str, port: int, *, max_tabs: int = 4) -> dict[str, Any]:
    """Enforce tab cap (S5), clean crashed tabs, and open a fresh about:blank tab."""

    def _check_and_open(reg: dict[str, Any]) -> dict[str, Any]:
        targets = list_targets(host, port)
        live_ids = {str(t.get("id")) for t in targets if isinstance(t, dict) and t.get("id")}
        closed = _prune_stale_entries(reg, host, port, live_ids=live_ids)
        if closed:
            targets = list_targets(host, port)

        open_pages = [t for t in targets if isinstance(t, dict) and t.get("type") == "page"]
        # Exclude at most ONE unmanaged idle about:blank startup tab kept alive by Chromium
        skipped_startup_blank = False
        active_pages: list[dict[str, Any]] = []
        for t in open_pages:
            tid = str(t.get("id") or "")
            if not skipped_startup_blank and tid not in reg and str(t.get("url", "")) in ("about:blank", ""):
                skipped_startup_blank = True
                continue
            active_pages.append(t)

        if len(active_pages) >= max_tabs:
            raise CDPError(
                f"Headless browser concurrent tab limit reached ({len(active_pages)}/{max_tabs}). "
                "Wait for in-flight runs to finish, run `ha-browser cleanup`, or increase `browser_max_tabs`."
            )

        target: Any = None
        try:
            target = _cdp_http(host, port, "/json/new?about:blank", method="PUT")
        except urllib.error.HTTPError as exc:
            if exc.code == 405:
                target = _cdp_http(host, port, "/json/new?about:blank", method="GET")
            else:
                raise
        if not isinstance(target, dict) or not target.get("id"):
            raise CDPError(f"Unexpected /json/new response: {target!r}")

        entry: dict[str, Any] = {
            "pid": os.getpid(),
            "host": host,
            "port": port,
            "created_at": time.time(),
        }
        st = _current_pid_starttime()
        if st is not None:
            entry["pid_starttime"] = st
        reg[str(target["id"])] = entry
        return target

    return _with_tab_registry(_check_and_open)


def unregister_tab(target_id: str) -> None:
    def _remove(reg: dict[str, Any]) -> None:
        reg.pop(target_id, None)

    try:
        _with_tab_registry(_remove)
    except Exception:
        pass


def rewrite_ws_url(ws_url: str, host: str, port: int) -> tuple[str, int, str]:
    """Parse target webSocketDebuggerUrl and ensure it routes to the discovered host:port."""
    parsed = urllib.parse.urlparse(ws_url)
    path = parsed.path or "/"
    if parsed.query:
        path = f"{path}?{parsed.query}"
    ws_host = parsed.hostname or host
    ws_port = parsed.port or port
    if ws_host in LOOPBACK_HOSTS and host not in LOOPBACK_HOSTS:
        ws_host = host
        ws_port = port
    return ws_host, ws_port, path


class CDPWebSocketClient:
    """Minimal RFC 6455 client for Chrome DevTools Protocol commands and events."""

    def __init__(self, host: str, port: int, path: str, *, connect_timeout: float = 15.0) -> None:
        self.host = host
        self.port = port
        self._sock = socket.create_connection((host, port), timeout=connect_timeout)
        self._buf = bytearray()
        self._fragments: list[bytes] = []
        self._next_id = 0
        self._event_handlers: list[Callable[[str, dict[str, Any]], None]] = []
        try:
            self._handshake(host, port, path)
        except Exception:
            self.close()
            raise

    def _handshake(self, host: str, port: int, path: str) -> None:
        key = base64.b64encode(os.urandom(16)).decode("ascii")
        host_fmt = f"[{host}]" if ":" in host and not host.startswith("[") else host
        host_hdr = f"{host_fmt}:{port}"
        req = (
            f"GET {path} HTTP/1.1\r\n"
            f"Host: {host_hdr}\r\n"
            "Upgrade: websocket\r\n"
            "Connection: Upgrade\r\n"
            f"Sec-WebSocket-Key: {key}\r\n"
            "Sec-WebSocket-Version: 13\r\n\r\n"
        ).encode("ascii")
        self._sock.sendall(req)

        while b"\r\n\r\n" not in self._buf:
            chunk = self._sock.recv(4096)
            if not chunk:
                raise CDPError("CDP WebSocket handshake closed prematurely")
            self._buf.extend(chunk)
            if len(self._buf) > MAX_CDP_HANDSHAKE_BYTES:
                raise CDPError("CDP WebSocket handshake header too large")

        sep = self._buf.index(b"\r\n\r\n")
        head = bytes(self._buf[:sep]).decode("latin1", errors="replace")
        del self._buf[: sep + 4]
        status = head.splitlines()[0] if head else ""
        if " 101 " not in f"{status} ":
            raise CDPError(f"CDP WebSocket upgrade failed: {status}")

    def on_event(self, handler: Callable[[str, dict[str, Any]], None]) -> None:
        self._event_handlers.append(handler)

    def _fill_buf(self, deadline: float) -> None:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise TimeoutError("Timed out waiting for CDP response")
        self._sock.settimeout(max(0.05, remaining))
        chunk = self._sock.recv(65536)
        if not chunk:
            raise CDPError("CDP WebSocket closed by browser")
        self._buf.extend(chunk)

    def _try_pop_frame(self) -> tuple[bool, int, bytes] | None:
        """Non-destructively inspect self._buf; consume only when a complete frame is buffered."""
        buf = self._buf
        if len(buf) < 2:
            return None
        b1, b2 = buf[0], buf[1]
        fin = bool(b1 & 0x80)
        opcode = b1 & 0x0F
        masked = bool(b2 & 0x80)
        length = b2 & 0x7F
        offset = 2

        if length == 126:
            if len(buf) < offset + 2:
                return None
            length = struct.unpack("!H", buf[offset : offset + 2])[0]
            offset += 2
        elif length == 127:
            if len(buf) < offset + 8:
                return None
            length = struct.unpack("!Q", buf[offset : offset + 8])[0]
            offset += 8

        if length > MAX_CDP_FRAME_BYTES:
            raise CDPError(f"CDP frame exceeds maximum size ({length} bytes)")

        mask_key = b""
        if masked:
            if len(buf) < offset + 4:
                return None
            mask_key = bytes(buf[offset : offset + 4])
            offset += 4

        frame_end = offset + length
        if len(buf) < frame_end:
            return None

        payload = bytes(buf[offset:frame_end])
        del buf[:frame_end]
        if masked:
            payload = _xor_mask(payload, mask_key)
        return fin, opcode, payload

    def _send_frame(self, payload: bytes, opcode: int = 0x1) -> None:
        mask = os.urandom(4)
        length = len(payload)
        header = bytearray([0x80 | opcode])
        if length < 126:
            header.append(0x80 | length)
        elif length < 65536:
            header.append(0x80 | 126)
            header.extend(struct.pack("!H", length))
        else:
            header.append(0x80 | 127)
            header.extend(struct.pack("!Q", length))
        header.extend(mask)
        masked = _xor_mask(payload, mask)
        self._sock.sendall(bytes(header) + masked)

    def _recv_message(self, deadline: float) -> dict[str, Any]:
        while True:
            frame = self._try_pop_frame()
            if frame is None:
                self._fill_buf(deadline)
                continue
            fin, opcode, payload = frame

            if opcode == 0x8:
                raise CDPError("CDP target closed WebSocket connection")
            if opcode == 0x9:
                self._send_frame(payload, opcode=0xA)
                continue
            if opcode == 0xA:
                continue
            if opcode in (0x0, 0x1, 0x2):
                self._fragments.append(payload)
                if fin:
                    try:
                        raw = b"".join(self._fragments).decode("utf-8")
                        return json.loads(raw)
                    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
                        raise CDPError(f"Malformed CDP JSON frame: {exc}") from exc
                    finally:
                        self._fragments.clear()
                continue
            raise CDPError(f"Unsupported CDP WebSocket opcode: {opcode}")

    def send(
        self,
        method: str,
        params: dict[str, Any] | None = None,
        *,
        timeout: float = 30.0,
        session_id: str | None = None,
    ) -> dict[str, Any]:
        self._next_id += 1
        cmd_id = self._next_id
        msg: dict[str, Any] = {"id": cmd_id, "method": method}
        if params:
            msg["params"] = params
        if session_id:
            msg["sessionId"] = session_id
        self._sock.settimeout(max(1.0, timeout))
        self._send_frame(json.dumps(msg, separators=(",", ":")).encode("utf-8"))

        deadline = time.monotonic() + timeout
        while True:
            reply = self._recv_message(deadline)
            if "method" in reply and "id" not in reply:
                ev_method = str(reply["method"])
                ev_params = reply.get("params") if isinstance(reply.get("params"), dict) else {}
                if "sessionId" in reply and "sessionId" not in ev_params:
                    ev_params = dict(ev_params)
                    ev_params["_sessionId"] = reply["sessionId"]
                for handler in list(self._event_handlers):
                    handler(ev_method, ev_params)
                continue
            if reply.get("id") == cmd_id:
                if "error" in reply:
                    err = reply["error"]
                    raise CDPError(f"CDP {method} error: {err}")
                res = reply.get("result")
                return res if isinstance(res, dict) else {}

    def pump_events(self, duration_s: float) -> None:
        """Process incoming CDP events for up to `duration_s` seconds."""
        deadline = time.monotonic() + max(0.0, duration_s)
        while time.monotonic() < deadline:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            try:
                reply = self._recv_message(time.monotonic() + min(remaining, 0.25))
            except TimeoutError:
                continue
            if "method" in reply and "id" not in reply:
                ev_method = str(reply["method"])
                ev_params = reply.get("params") if isinstance(reply.get("params"), dict) else {}
                if "sessionId" in reply and "sessionId" not in ev_params:
                    ev_params = dict(ev_params)
                    ev_params["_sessionId"] = reply["sessionId"]
                for handler in list(self._event_handlers):
                    handler(ev_method, ev_params)

    def send_async(
        self,
        method: str,
        params: dict[str, Any] | None = None,
        *,
        session_id: str | None = None,
    ) -> int:
        """Fire-and-forget CDP command (used inside event callbacks like Fetch.requestPaused)."""
        self._next_id += 1
        cmd_id = self._next_id
        msg: dict[str, Any] = {"id": cmd_id, "method": method}
        if params:
            msg["params"] = params
        if session_id:
            msg["sessionId"] = session_id
        self._send_frame(json.dumps(msg, separators=(",", ":")).encode("utf-8"))
        return cmd_id

    def close(self) -> None:
        try:
            self._sock.close()
        except OSError:
            pass
