"""Zero-dependency Chrome DevTools Protocol (CDP) client, URL policy, and tab manager."""

from __future__ import annotations

import base64
import dataclasses
import fcntl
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


class CDPError(RuntimeError):
    """Raised on CDP connection, protocol, or target errors."""


class NavigationBlockedError(RuntimeError):
    """Raised when a navigation targets a host outside the configured allowlist (M8)."""


@dataclasses.dataclass
class UrlPolicy:
    """Host allowlist policy for headless browser navigation (M8)."""

    allowed_hosts: set[str]
    allow_external: bool = False

    @classmethod
    def create(
        cls,
        *,
        extra_hosts: list[str] | tuple[str, ...] = (),
        relay_host: str = "",
        allow_external: bool = False,
    ) -> UrlPolicy:
        hosts = set(DEFAULT_ALLOWED_HOSTS)
        if relay_host:
            hosts.add(relay_host.strip().lower().strip("[]"))
        for raw in extra_hosts:
            cleaned = raw.strip().lower()
            if not cleaned:
                continue
            if "://" in cleaned:
                parsed = urllib.parse.urlparse(cleaned)
                if parsed.hostname:
                    hosts.add(parsed.hostname.lower())
            else:
                hosts.add(cleaned.split(":", 1)[0].strip("[]"))
        return cls(allowed_hosts=hosts, allow_external=allow_external)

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
            "Add it to `browser_allowed_hosts` in Home Agent Configuration, pass `--allow-host`, "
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
        """Return JS injected on new documents to enforce the host allowlist on WebSocket/EventSource."""
        allowed_list = sorted(self.allowed_hosts)
        return f"""
(() => {{
  const ALLOWED = {json.dumps(allowed_list)};
  const isAllowedUrl = (raw) => {{
    try {{
      const u = new URL(String(raw), window.location.href);
      const host = (u.hostname || "").toLowerCase();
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


def close_target_http(host: str, port: int, target_id: str, *, timeout: float = 5.0) -> None:
    try:
        _cdp_http(host, port, f"/json/close/{urllib.parse.quote(target_id, safe='')}", timeout=timeout)
    except Exception:
        pass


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


def _pid_alive(pid: int) -> bool:
    if pid <= 0:
        return False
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


def cleanup_stale_tabs(host: str, port: int) -> list[str]:
    """Close any browser tabs still registered to dead ha-browser PIDs (S5)."""
    closed: list[str] = []

    def _clean(reg: dict[str, Any]) -> None:
        to_remove: list[str] = []
        for target_id, entry in list(reg.items()):
            if not isinstance(entry, dict):
                to_remove.append(target_id)
                continue
            pid = int(entry.get("pid", 0) or 0)
            if not _pid_alive(pid):
                ehost = str(entry.get("host") or host)
                eport = int(entry.get("port") or port)
                close_target_http(ehost, eport, target_id)
                closed.append(target_id)
                to_remove.append(target_id)
        for tid in to_remove:
            reg.pop(tid, None)

    _with_tab_registry(_clean)
    return closed


def open_managed_tab(host: str, port: int, *, max_tabs: int = 4) -> dict[str, Any]:
    """Enforce tab cap (S5), clean crashed tabs, and open a fresh about:blank tab."""
    cleanup_stale_tabs(host, port)

    def _check_and_open(reg: dict[str, Any]) -> dict[str, Any]:
        targets = list_targets(host, port)
        open_pages = [t for t in targets if isinstance(t, dict) and t.get("type") == "page"]
        # Exclude Chromium's initial idle about:blank tab when counting active tabs
        active_pages = [
            t for t in open_pages
            if not (len(open_pages) == 1 and str(t.get("url", "")) in ("about:blank", ""))
        ]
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

        reg[str(target["id"])] = {
            "pid": os.getpid(),
            "host": host,
            "port": port,
            "created_at": time.time(),
        }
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
    if ws_host in ("127.0.0.1", "localhost", "::1") and host not in ("127.0.0.1", "localhost", "::1"):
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
        self._handshake(host, port, path)

    def _handshake(self, host: str, port: int, path: str) -> None:
        key = base64.b64encode(os.urandom(16)).decode("ascii")
        host_hdr = f"{host}:{port}"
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
            payload = bytes(b ^ mask_key[i & 3] for i, b in enumerate(payload))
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
        masked = bytes(b ^ mask[i & 3] for i, b in enumerate(payload))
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
                    raw = b"".join(self._fragments).decode("utf-8")
                    self._fragments.clear()
                    return json.loads(raw)

    def send(self, method: str, params: dict[str, Any] | None = None, *, timeout: float = 30.0) -> dict[str, Any]:
        self._next_id += 1
        cmd_id = self._next_id
        msg: dict[str, Any] = {"id": cmd_id, "method": method}
        if params:
            msg["params"] = params
        self._send_frame(json.dumps(msg, separators=(",", ":")).encode("utf-8"))

        deadline = time.monotonic() + timeout
        while True:
            reply = self._recv_message(deadline)
            if "method" in reply and "id" not in reply:
                ev_method = str(reply["method"])
                ev_params = reply.get("params") if isinstance(reply.get("params"), dict) else {}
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
                for handler in list(self._event_handlers):
                    handler(ev_method, ev_params)

    def send_async(self, method: str, params: dict[str, Any] | None = None) -> None:
        """Send a fire-and-forget CDP command (used inside event callbacks such as Fetch.requestPaused)."""
        self._next_id += 1
        msg: dict[str, Any] = {"id": self._next_id, "method": method}
        if params:
            msg["params"] = params
        self._send_frame(json.dumps(msg, separators=(",", ":")).encode("utf-8"))

    def close(self) -> None:
        try:
            self._send_frame(struct.pack("!H", 1000), opcode=0x8)
        except Exception:
            pass
        try:
            self._sock.close()
        except Exception:
            pass
