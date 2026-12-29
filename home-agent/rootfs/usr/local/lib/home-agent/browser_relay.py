"""Temporary static server and token-injecting Home Assistant HTTP/WS relay.

Security & robustness invariants:
  - M5: Temporary server binds an ephemeral port only for the command lifetime,
    accepts connections ONLY from the discovered browser container IP (plus
    loopback for local tests), and defeats HTTP caching on every response.
  - M6: Relays /api/* and /api/websocket to Home Assistant Supervisor Core proxy
    while injecting SUPERVISOR_TOKEN strictly on the Home Agent -> HA leg.
    Non-API frontend assets (/, /lovelace/*, /frontend_latest/*, /static/*,
    /local/*, /auth/providers) are proxied to Home Assistant Core's HTTP
    frontend (`http(s)://homeassistant:<port>`) without exposing the token,
    because `http://supervisor/core` only proxies `/core/api/*` and `/core/websocket`.
  - Path traversal protection: HTTP targets are validated and canonicalized before
    prefix routing so `/api/../../addons` can never escape `/core/api/` into the
    privileged Supervisor Manager API.
  - Read-only by default: HTTP mutations (POST/PUT/PATCH/DELETE on /api/*) and
    mutating WebSocket commands (e.g. call_service, config/*/update) are blocked
    unless `--ha-relay-write` (`read_only=False`) is explicitly passed. Fragmented
    WebSocket frames are reassembled before policy inspection and token scrubbing.
  - Streaming responses (SSE, MJPEG camera streams, chunked streams) are
    forwarded incrementally with overlap-safe token scrubbing and identity
    encoding so upstream gzip cannot hide leaked tokens.
"""

from __future__ import annotations

import base64
import hashlib
import http.client
import json
import mimetypes
import os
import pathlib
import posixpath
import select
import socket
import socketserver
import ssl
import struct
import threading
import urllib.parse
import urllib.request
from typing import Any

WS_MAGIC = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"
OPAQUE_RELAY_TOKEN = "home-agent-relay-opaque"
MAX_HTTP_BODY_BYTES = 16 * 1024 * 1024
MAX_WS_MESSAGE_BYTES = 16 * 1024 * 1024
NO_CACHE_HEADERS = (
    ("Cache-Control", "no-store, no-cache, must-revalidate, max-age=0"),
    ("Pragma", "no-cache"),
    ("Expires", "0"),
)
HOP_BY_HOP_HEADERS = frozenset({
    "connection",
    "keep-alive",
    "proxy-authenticate",
    "proxy-authorization",
    "te",
    "trailers",
    "transfer-encoding",
    "upgrade",
})

# Commands never forwarded over relayed WS (mirrors Supervisor confused-deputy guard)
ALWAYS_DENIED_WS_PREFIXES = ("supervisor/", "hassio/")

# Read-only WebSocket command allowlist used when read_only=True
READ_ONLY_WS_EXACT = frozenset({
    "auth",
    "ping",
    "supported_features",
    "get_states",
    "get_config",
    "get_services",
    "get_panels",
    "subscribe_events",
    "subscribe_entities",
    "subscribe_trigger",
    "subscribe_bootstrap_integrations",
    "unsubscribe_events",
    "auth/current_user",
    "entity/source",
    "config_entries/get",
    "config_entries/subscribe",
    "lovelace/config",
    "lovelace/dashboards/list",
    "lovelace/resources",
    "energy/get_prefs",
    "energy/info",
    "render_template",
    "search/related",
    "system_log/list",
    "repairs/list_issues",
    "manifest/list",
    "manifest/get",
    "camera/stream",
    "camera/get_prefs",
    "camera_prefs/get",
    "person/list",
    "zone/list",
    "persistent_notification/subscribe",
    "weather/subscribe_forecast",
    "recorder/info",
    "recorder/statistics_during_period",
    "recorder/get_statistics_during_period",
    "recorder/get_statistics_metadata",
    "recorder/list_statistic_ids",
})
READ_ONLY_WS_PREFIXES = (
    "frontend/get_",
    "frontend/subscribe_",
    "history/",
    "logbook/",
)


def _xor_mask(data: bytes, mask: bytes) -> bytes:
    """Fast chunked XOR masking for RFC 6455 WebSocket payloads."""
    if not data:
        return b""
    n = len(data)
    full_mask = (mask * ((n // 4) + 1))[:n]
    return (int.from_bytes(data, "big") ^ int.from_bytes(full_mask, "big")).to_bytes(n, "big")


def _validate_and_canonicalize_target(raw_target: str) -> tuple[str, str] | None:
    """Validate and canonicalize an HTTP request target.

    Returns (canonical_path, canonical_target_with_query) or None if unsafe/malformed.
    Blocks absolute-URI targets, protocol-relative paths, backslashes, NUL bytes,
    and any raw or percent-encoded dot-segment traversal (`..`).
    """
    if not raw_target or not raw_target.startswith("/") or raw_target.startswith("//"):
        return None
    if "\x00" in raw_target or "\\" in raw_target:
        return None

    parts = urllib.parse.urlsplit(raw_target)
    if parts.scheme or parts.netloc:
        return None

    raw_path = parts.path
    # Reject raw or percent-encoded traversal / slash smuggling
    decoded_once = urllib.parse.unquote(raw_path)
    decoded_twice = urllib.parse.unquote(decoded_once)
    for candidate in (raw_path, decoded_once, decoded_twice):
        if "\x00" in candidate or "\\" in candidate:
            return None
        if any(seg == ".." for seg in candidate.split("/")):
            return None
    lower_raw = raw_path.lower()
    if "%2f" in lower_raw or "%5c" in lower_raw:
        return None

    canonical_path = posixpath.normpath(raw_path)
    if not canonical_path.startswith("/"):
        return None
    if raw_path.endswith("/") and canonical_path != "/":
        canonical_path += "/"

    canonical_target = f"{canonical_path}?{parts.query}" if parts.query else canonical_path
    return canonical_path, canonical_target


def _is_forbidden_supervisor_api_path(canonical_path: str) -> bool:
    """Block Supervisor/Hassio pass-through endpoints even under /api/*."""
    lower = canonical_path.lower()
    return (
        lower == "/api/hassio"
        or lower.startswith("/api/hassio/")
        or lower == "/api/hassio_ingress"
        or lower.startswith("/api/hassio_ingress/")
        or lower == "/api/supervisor"
        or lower.startswith("/api/supervisor/")
    )


def is_ws_command_allowed(msg_type: str, *, read_only: bool) -> bool:
    """Return True if a Home Assistant WebSocket command type is allowed by relay policy."""
    t = msg_type.strip().lower()
    if not t:
        return False
    if any(t.startswith(prefix) for prefix in ALWAYS_DENIED_WS_PREFIXES):
        return False
    if not read_only:
        return True
    if t in READ_ONLY_WS_EXACT:
        return True
    if any(t.startswith(prefix) for prefix in READ_ONLY_WS_PREFIXES):
        return True
    if t.startswith("config/") and (t.endswith("/list") or t.endswith("/get") or t.endswith("/list_for_display")):
        return True
    return False


def discover_ha_frontend_upstream(supervisor_url: str = "", token: str = "") -> str:
    """Resolve Home Assistant Core's direct HTTP(S) frontend URL for non-API assets."""
    explicit = os.environ.get("HA_FRONTEND_UPSTREAM", "").strip()
    if explicit:
        return explicit.rstrip("/")

    sup = (supervisor_url or os.environ.get("HA_SUPERVISOR_URL") or "http://supervisor").rstrip("/")
    tok = (token or os.environ.get("SUPERVISOR_TOKEN") or os.environ.get("HA_TOKEN") or "").strip()
    if tok:
        try:
            req = urllib.request.Request(
                f"{sup}/core/info",
                headers={"Authorization": f"Bearer {tok}", "Accept": "application/json"},
            )
            with urllib.request.urlopen(req, timeout=3.0) as resp:
                data = json.loads(resp.read().decode("utf-8")).get("data", {})
                if isinstance(data, dict):
                    port = int(data.get("port") or 8123)
                    scheme = "https" if data.get("ssl") else "http"
                    return f"{scheme}://homeassistant:{port}"
        except Exception:
            pass
    return "http://homeassistant:8123"


def resolve_callback_host(browser_host: str, browser_port: int) -> str:
    """Return the IP/hostname of this container reachable from the browser container (IPv4 or IPv6)."""
    explicit = os.environ.get("HA_BROWSER_CALLBACK_HOST", "").strip()
    if explicit:
        return explicit
    try:
        infos = socket.getaddrinfo(browser_host, browser_port, type=socket.SOCK_DGRAM)
    except OSError:
        infos = []
    # Prefer IPv4 when available for widest Docker compatibility, fall back to IPv6
    infos.sort(key=lambda info: 0 if info[0] == socket.AF_INET else 1)
    for family, _socktype, _proto, _canon, sockaddr in infos:
        sock: socket.socket | None = None
        try:
            sock = socket.socket(family, socket.SOCK_DGRAM)
            sock.connect(sockaddr)
            ip = sock.getsockname()[0]
            if ip:
                return str(ip)
        except OSError:
            continue
        finally:
            if sock is not None:
                sock.close()
    return "127.0.0.1"


class _BufferedSocket:
    """Wraps a socket (plain or SSL) with an initial byte prefix so WS frame reads stay aligned."""

    def __init__(self, sock: socket.socket, prefix: bytes = b"") -> None:
        self._sock = sock
        self._buf = bytearray(prefix)

    def has_buffered(self) -> bool:
        if self._buf:
            return True
        pending = getattr(self._sock, "pending", None)
        if callable(pending):
            try:
                return int(pending()) > 0
            except Exception:
                return False
        return False

    def recv(self, count: int) -> bytes:
        if self._buf:
            take = min(count, len(self._buf))
            out = bytes(self._buf[:take])
            del self._buf[:take]
            return out
        return self._sock.recv(count)

    def sendall(self, data: bytes) -> None:
        self._sock.sendall(data)

    def settimeout(self, timeout: float | None) -> None:
        self._sock.settimeout(timeout)

    def fileno(self) -> int:
        return self._sock.fileno()

    def close(self) -> None:
        self._sock.close()


def _ws_read_exact(sock: Any, count: int) -> bytes:
    buf = bytearray()
    while len(buf) < count:
        chunk = sock.recv(count - len(buf))
        if not chunk:
            raise EOFError("WebSocket closed")
        buf.extend(chunk)
    return bytes(buf)


def _ws_read_frame(sock: Any, *, max_bytes: int = MAX_WS_MESSAGE_BYTES) -> tuple[bool, int, bytes]:
    b1, b2 = _ws_read_exact(sock, 2)
    fin = bool(b1 & 0x80)
    opcode = b1 & 0x0F
    masked = bool(b2 & 0x80)
    length = b2 & 0x7F
    if length == 126:
        length = struct.unpack("!H", _ws_read_exact(sock, 2))[0]
    elif length == 127:
        length = struct.unpack("!Q", _ws_read_exact(sock, 8))[0]
    if length > max_bytes:
        raise ValueError(f"WebSocket frame too large ({length} > {max_bytes})")
    mask = _ws_read_exact(sock, 4) if masked else b""
    payload = _ws_read_exact(sock, length)
    if masked:
        payload = _xor_mask(payload, mask)
    return fin, opcode, payload


def _ws_write_frame(sock: Any, opcode: int, payload: bytes, *, fin: bool = True, mask: bool = False) -> None:
    b1 = (0x80 if fin else 0x00) | (opcode & 0x0F)
    length = len(payload)
    header = bytearray([b1])
    mask_bit = 0x80 if mask else 0x00
    if length < 126:
        header.append(mask_bit | length)
    elif length < 65536:
        header.append(mask_bit | 126)
        header.extend(struct.pack("!H", length))
    else:
        header.append(mask_bit | 127)
        header.extend(struct.pack("!Q", length))
    if mask:
        m = os.urandom(4)
        header.extend(m)
        payload = _xor_mask(payload, m)
    sock.sendall(bytes(header) + payload)


def _scrub_token_bytes(data: bytes, token: str) -> bytes:
    if not token:
        return data
    tb = token.encode("utf-8")
    return data.replace(tb, b"[REDACTED]") if tb in data else data


def _process_client_ws_frame(payload: bytes, token: str, *, read_only: bool) -> tuple[bytes | None, bytes | None]:
    """Process a reassembled client->upstream JSON WS message (fail-closed on non-JSON).

    Returns (forward_payload, immediate_error_reply_to_client).
    """
    try:
        msg = json.loads(payload.decode("utf-8"))
    except Exception:
        err_reply = {
            "id": None,
            "type": "result",
            "success": False,
            "error": {
                "code": "invalid_format",
                "message": "Non-JSON WebSocket payload rejected by ha-browser relay.",
            },
        }
        return None, json.dumps(err_reply, separators=(",", ":")).encode("utf-8")

    if not isinstance(msg, dict):
        err_reply = {
            "id": None,
            "type": "result",
            "success": False,
            "error": {
                "code": "invalid_format",
                "message": "WebSocket payload must be a JSON object.",
            },
        }
        return None, json.dumps(err_reply, separators=(",", ":")).encode("utf-8")

    msg_type = str(msg.get("type") or "")
    if msg_type == "auth":
        msg["access_token"] = token
        return json.dumps(msg, separators=(",", ":")).encode("utf-8"), None

    if not is_ws_command_allowed(msg_type, read_only=read_only):
        err_reply = {
            "id": msg.get("id"),
            "type": "result",
            "success": False,
            "error": {
                "code": "forbidden",
                "message": f"WebSocket command '{msg_type}' is blocked by read-only ha-browser relay; pass --ha-relay-write to permit mutations.",
            },
        }
        return None, json.dumps(err_reply, separators=(",", ":")).encode("utf-8")

    return payload, None


def _parse_upstream(url: str) -> tuple[str, int, str, bool]:
    parsed = urllib.parse.urlparse(url)
    use_ssl = parsed.scheme == "https"
    host = parsed.hostname or "supervisor"
    port = parsed.port or (443 if use_ssl else 80)
    base_path = parsed.path.rstrip("/")
    return host, port, base_path, use_ssl


def _format_host_header(host: str, port: int, *, use_ssl: bool) -> str:
    host_fmt = f"[{host}]" if ":" in host and not host.startswith("[") else host
    default_port = 443 if use_ssl else 80
    return f"{host_fmt}:{port}" if port != default_port else host_fmt


def _rewrite_location_header(location: str, upstream_urls: tuple[str, ...]) -> str:
    """Rewrite upstream absolute Location redirects targeting HA back to relay-relative paths."""
    loc = location.strip()
    if not loc or loc.startswith("/"):
        return loc
    parsed_loc = urllib.parse.urlsplit(loc)
    if parsed_loc.scheme not in ("http", "https") or not parsed_loc.hostname:
        return loc
    loc_host = parsed_loc.hostname.lower()
    loc_port = parsed_loc.port or (443 if parsed_loc.scheme == "https" else 80)
    for up in upstream_urls:
        if not up:
            continue
        uh, up_port, _ubase, _ussl = _parse_upstream(up)
        if loc_host == uh.lower() and loc_port == up_port:
            rel_path = parsed_loc.path or "/"
            if parsed_loc.query:
                rel_path = f"{rel_path}?{parsed_loc.query}"
            if parsed_loc.fragment:
                rel_path = f"{rel_path}#{parsed_loc.fragment}"
            return rel_path
    return loc


def _is_streaming_response(resp: http.client.HTTPResponse) -> bool:
    ctype = (resp.getheader("Content-Type") or "").lower()
    if ctype.startswith(("text/event-stream", "multipart/x-mixed-replace")):
        return True
    clen = resp.getheader("Content-Length")
    te = (resp.getheader("Transfer-Encoding") or "").lower()
    if clen is None and "chunked" in te:
        return True
    return False


class _RelayTCPServer(socketserver.ThreadingMixIn, socketserver.TCPServer):
    allow_reuse_address = True
    daemon_threads = True
    request_queue_size = 64


class BrowserRelayServer:
    """Ephemeral static + authenticated Home Assistant HTTP/WebSocket relay."""

    def __init__(
        self,
        *,
        allowed_client_ips: set[str],
        serve_dir: pathlib.Path | None = None,
        ha_relay: bool = False,
        ha_read_only: bool = True,
        ha_upstream: str = "",
        ha_frontend_upstream: str = "",
        ha_ws_path: str = "",
        ha_token: str = "",
        bind_host: str = "0.0.0.0",
        bind_port: int = 0,
    ) -> None:
        self.allowed_client_ips = {ip.replace("::ffff:", "") for ip in allowed_client_ips} | {"127.0.0.1", "::1"}
        self.serve_dir = serve_dir.resolve() if serve_dir is not None else None
        self.ha_relay = ha_relay
        self.ha_read_only = ha_read_only
        self.ha_upstream = (ha_upstream or os.environ.get("HA_RELAY_UPSTREAM") or "http://supervisor/core").rstrip("/")
        self.ha_frontend_upstream = (
            ha_frontend_upstream.rstrip("/")
            if ha_frontend_upstream
            else (discover_ha_frontend_upstream() if ha_relay and serve_dir is None else "")
        )
        self.ha_ws_path = ha_ws_path or os.environ.get("HA_RELAY_WS_PATH", "")
        self.ha_token = ha_token if ha_token else (os.environ.get("HA_TOKEN") or os.environ.get("SUPERVISOR_TOKEN") or "")

        self._server: _RelayTCPServer | None = None
        self._thread: threading.Thread | None = None
        self.bind_host = bind_host
        self.bind_port = bind_port
        self.port: int = 0

    def start(self) -> int:
        relay = self

        class Handler(socketserver.StreamRequestHandler):
            timeout = 20.0

            def handle(self) -> None:
                self._leftover_bytes = b""
                client_ip = str(self.client_address[0]).replace("::ffff:", "")
                if client_ip not in relay.allowed_client_ips:
                    self._send_simple(403, "Forbidden", b"Forbidden: client IP not permitted\n")
                    return

                raw_req = self._read_http_head()
                if not raw_req:
                    return
                lines = raw_req.decode("latin1").split("\r\n")
                parts = lines[0].split(" ", 2)
                if len(parts) < 3:
                    self._send_simple(400, "Bad Request", b"Malformed HTTP request\n")
                    return
                method, target, _version = parts
                headers: dict[str, str] = {}
                for line in lines[1:]:
                    if ":" in line:
                        k, v = line.split(":", 1)
                        headers[k.strip().lower()] = v.strip()

                # Reject any attempt to pass the real token in the request URL
                if relay.ha_token and relay.ha_token in target:
                    self._send_simple(400, "Bad Request", b"Token must never be placed in URL\n")
                    return

                # Cross-tab CSRF / CSWSH guard: if browser sent Origin, it must match this relay's Host
                origin_hdr = headers.get("origin", "").strip()
                req_host = headers.get("host", "").strip()
                if origin_hdr and origin_hdr.lower() != "null" and req_host:
                    parsed_origin = urllib.parse.urlsplit(origin_hdr)
                    origin_netloc = (parsed_origin.netloc or "").lower()
                    if origin_netloc != req_host.lower():
                        self._send_simple(403, "Forbidden", b"Forbidden: cross-origin request to ha-browser relay\n")
                        return

                # Validate and canonicalize request path BEFORE any prefix routing
                canon = _validate_and_canonicalize_target(target)
                if canon is None:
                    self._send_simple(400, "Bad Request", b"Invalid or disallowed request target\n")
                    return
                path_only, canonical_target = canon

                # Read request body safely (supporting Content-Length and chunked encoding with size cap)
                try:
                    body = self._read_request_body(headers)
                except ValueError as exc:
                    self._send_simple(400, "Bad Request", f"{exc}\n".encode("utf-8"))
                    return

                # 1. WebSocket relay for /api/websocket (M6)
                if (
                    relay.ha_relay
                    and headers.get("upgrade", "").lower() == "websocket"
                    and path_only in ("/api/websocket", "/core/websocket")
                ):
                    self._handle_ws_relay(headers)
                    return

                # 2. Synthetic opaque token endpoint so HA frontend never sees SUPERVISOR_TOKEN
                if relay.ha_relay and path_only == "/auth/token" and method.upper() == "POST":
                    payload = json.dumps({
                        "access_token": OPAQUE_RELAY_TOKEN,
                        "token_type": "Bearer",
                        "expires_in": 1800,
                    }).encode("utf-8")
                    self._send_response(200, "OK", [("Content-Type", "application/json")], payload)
                    return

                # 3. Authenticated Supervisor Core API relay for /api/* (read-only by default)
                if relay.ha_relay and (path_only.startswith("/api/") or path_only == "/api"):
                    if _is_forbidden_supervisor_api_path(path_only):
                        self._send_simple(
                            403,
                            "Forbidden",
                            b"Forbidden: Supervisor/Hassio pass-through endpoints are never exposed via ha-browser relay.\n",
                        )
                        return
                    if relay.ha_read_only and method.upper() not in ("GET", "HEAD", "OPTIONS"):
                        self._send_simple(
                            403,
                            "Forbidden",
                            b"Forbidden: ha-browser relay is read-only by default; pass --ha-relay-write to allow API mutations.\n",
                        )
                        return
                    self._handle_http_relay(
                        method,
                        canonical_target,
                        headers,
                        body,
                        upstream_url=relay.ha_upstream,
                        inject_token=True,
                    )
                    return

                # 4. Temporary static file server when --serve <dir> is active (M5)
                if relay.serve_dir is not None:
                    self._handle_static(method, path_only)
                    return

                # 5. Direct Home Assistant Core frontend relay (/, /lovelace/*, /frontend_latest/*, /static/*, /local/*, /auth/providers)
                #    Does NOT inject SUPERVISOR_TOKEN because frontend assets are public and Supervisor /core only proxies /core/api/*
                if relay.ha_relay and relay.ha_frontend_upstream:
                    if relay.ha_read_only and method.upper() not in ("GET", "HEAD", "OPTIONS"):
                        self._send_simple(403, "Forbidden", b"Forbidden: read-only relay\n")
                        return
                    self._handle_http_relay(
                        method,
                        canonical_target,
                        headers,
                        body,
                        upstream_url=relay.ha_frontend_upstream,
                        inject_token=False,
                    )
                    return

                self._send_simple(404, "Not Found", b"Not Found\n")

            def _read_http_head(self) -> bytes:
                buf = bytearray()
                while b"\r\n\r\n" not in buf:
                    chunk = self.rfile.read1(4096) if hasattr(self.rfile, "read1") else self.connection.recv(4096)
                    if not chunk:
                        return b""
                    buf.extend(chunk)
                    if len(buf) > 65536:
                        return b""
                sep = buf.index(b"\r\n\r\n")
                leftover = bytes(buf[sep + 4 :])
                self._leftover_bytes = leftover
                if leftover:
                    orig_rfile = self.rfile

                    class _PrefixedReader:
                        def __init__(self, prefix: bytes, inner: Any) -> None:
                            self._prefix = bytearray(prefix)
                            self._inner = inner

                        def drain_prefix(self) -> bytes:
                            out = bytes(self._prefix)
                            self._prefix.clear()
                            return out

                        def read(self, n: int = -1) -> bytes:
                            if n < 0:
                                out = bytes(self._prefix) + self._inner.read()
                                self._prefix.clear()
                                return out
                            out = bytearray()
                            if self._prefix:
                                take = min(n, len(self._prefix))
                                out.extend(self._prefix[:take])
                                del self._prefix[:take]
                            if len(out) < n:
                                out.extend(self._inner.read(n - len(out)))
                            return bytes(out)

                        def readline(self, limit: int = -1) -> bytes:
                            if self._prefix:
                                nl = self._prefix.find(b"\n")
                                if nl != -1:
                                    end = nl + 1 if limit < 0 else min(nl + 1, limit)
                                    out = bytes(self._prefix[:end])
                                    del self._prefix[:end]
                                    return out
                                if limit >= 0 and len(self._prefix) >= limit:
                                    out = bytes(self._prefix[:limit])
                                    del self._prefix[:limit]
                                    return out
                                head = bytes(self._prefix)
                                self._prefix.clear()
                                rem = -1 if limit < 0 else max(0, limit - len(head))
                                return head + self._inner.readline(rem)
                            return self._inner.readline(limit)

                        def close(self) -> None:
                            self._inner.close()

                    self.rfile = _PrefixedReader(leftover, orig_rfile)
                return bytes(buf[:sep])

            def _read_request_body(self, headers: dict[str, str]) -> bytes:
                te = headers.get("transfer-encoding", "").lower()
                if "chunked" in te:
                    chunks = bytearray()
                    while True:
                        size_line = self.rfile.readline(1024)
                        if not size_line:
                            raise ValueError("Truncated chunked request body")
                        try:
                            size = int(size_line.split(b";", 1)[0].strip(), 16)
                        except ValueError as exc:
                            raise ValueError("Malformed chunked size") from exc
                        if size < 0 or len(chunks) + size > MAX_HTTP_BODY_BYTES:
                            raise ValueError("Request body exceeds maximum allowed size")
                        if size == 0:
                            # Consume trailing CRLF
                            self.rfile.readline(1024)
                            break
                        part = self.rfile.read(size)
                        if len(part) != size:
                            raise ValueError("Truncated chunked payload")
                        chunks.extend(part)
                        self.rfile.read(2)
                    return bytes(chunks)

                raw_cl = headers.get("content-length", "").strip()
                if not raw_cl:
                    return b""
                try:
                    content_len = int(raw_cl)
                except ValueError as exc:
                    raise ValueError(f"Invalid Content-Length: {raw_cl!r}") from exc
                if content_len < 0 or content_len > MAX_HTTP_BODY_BYTES:
                    raise ValueError(f"Content-Length out of bounds: {content_len}")
                return self.rfile.read(content_len) if content_len > 0 else b""

            def _send_response(
                self,
                status: int,
                reason: str,
                headers: list[tuple[str, str]],
                body: bytes,
            ) -> None:
                out_headers = [
                    (k, v)
                    for k, v in headers
                    if k.lower() not in ("content-length", "connection", "cache-control", "pragma", "expires")
                ]
                out_headers.extend(NO_CACHE_HEADERS)
                out_headers.append(("Content-Length", str(len(body))))
                out_headers.append(("Connection", "close"))
                head = f"HTTP/1.1 {status} {reason}\r\n" + "".join(f"{k}: {v}\r\n" for k, v in out_headers) + "\r\n"
                self.wfile.write(head.encode("latin1") + body)
                self.wfile.flush()

            def _send_simple(self, status: int, reason: str, body: bytes) -> None:
                self._send_response(status, reason, [("Content-Type", "text/plain; charset=utf-8")], body)

            def _handle_static(self, method: str, path_only: str) -> None:
                if method.upper() not in ("GET", "HEAD"):
                    self._send_simple(405, "Method Not Allowed", b"Method Not Allowed\n")
                    return
                assert relay.serve_dir is not None
                rel = urllib.parse.unquote(path_only).lstrip("/")
                if not rel or rel.endswith("/"):
                    rel = f"{rel}index.html"
                candidate = (relay.serve_dir / rel).resolve()
                if candidate.is_dir():
                    candidate = (candidate / "index.html").resolve()
                # Check containment AFTER resolving directory index.html symlinks
                try:
                    candidate.relative_to(relay.serve_dir)
                except ValueError:
                    self._send_simple(403, "Forbidden", b"Path traversal blocked\n")
                    return
                if not candidate.is_file():
                    if path_only == "/favicon.ico":
                        self._send_response(204, "No Content", [], b"")
                        return
                    self._send_simple(404, "Not Found", b"Not Found\n")
                    return
                data = candidate.read_bytes()
                ctype, _ = mimetypes.guess_type(str(candidate))
                if not ctype:
                    ctype = "application/octet-stream"
                if ctype.startswith("text/") or ctype in ("application/javascript", "application/json"):
                    ctype = f"{ctype}; charset=utf-8"
                body = b"" if method.upper() == "HEAD" else data
                self._send_response(200, "OK", [("Content-Type", ctype)], body)

            def _handle_http_relay(
                self,
                method: str,
                target: str,
                req_headers: dict[str, str],
                body: bytes,
                *,
                upstream_url: str,
                inject_token: bool,
            ) -> None:
                host, port, base_path, use_ssl = _parse_upstream(upstream_url)
                upstream_target = f"{base_path}{target}" if target.startswith("/") else f"{base_path}/{target}"

                fwd_headers: dict[str, str] = {}
                for k, v in req_headers.items():
                    if k in HOP_BY_HOP_HEADERS or k in (
                        "host",
                        "authorization",
                        "cookie",
                        "content-length",
                        "accept-encoding",
                        "origin",
                        "referer",
                    ):
                        continue
                    fwd_headers[k] = v
                # Force identity encoding so gzip/br ciphertext can never bypass token scrubbing
                fwd_headers["Accept-Encoding"] = "identity"
                if inject_token and relay.ha_token:
                    fwd_headers["Authorization"] = f"Bearer {relay.ha_token}"

                conn: http.client.HTTPConnection
                if use_ssl:
                    conn = http.client.HTTPSConnection(
                        host,
                        port,
                        timeout=20.0,
                        context=ssl._create_unverified_context(),
                    )
                else:
                    conn = http.client.HTTPConnection(host, port, timeout=20.0)
                headers_sent = False
                try:
                    conn.request(method, upstream_target, body=body if body else None, headers=fwd_headers)
                    resp = conn.getresponse()

                    resp_headers: list[tuple[str, str]] = []
                    for hk, hv in resp.getheaders():
                        lhk = hk.lower()
                        if lhk in HOP_BY_HOP_HEADERS or lhk in (
                            "set-cookie",
                            "www-authenticate",
                            "content-length",
                            "cache-control",
                            "pragma",
                            "expires",
                        ):
                            continue
                        if relay.ha_token and relay.ha_token in hv:
                            continue
                        if lhk == "location":
                            hv = _rewrite_location_header(hv, (relay.ha_upstream, relay.ha_frontend_upstream))
                        resp_headers.append((hk, hv))

                    # Stream SSE / MJPEG / chunked responses incrementally without waiting to fill 8 KiB
                    if _is_streaming_response(resp):
                        out_headers = [*resp_headers, *NO_CACHE_HEADERS, ("Connection", "close")]
                        head = f"HTTP/1.1 {resp.status} {resp.reason}\r\n" + "".join(f"{k}: {v}\r\n" for k, v in out_headers) + "\r\n"
                        self.wfile.write(head.encode("latin1"))
                        self.wfile.flush()
                        headers_sent = True

                        token_bytes = relay.ha_token.encode("utf-8") if relay.ha_token else b""
                        overlap_keep = max(0, len(token_bytes) - 1)
                        pending = b""

                        while True:
                            # read1 avoids blocking to fill the full 8192-byte buffer on SSE frames
                            chunk = resp.read1(8192) if hasattr(resp, "read1") else resp.read(8192)
                            if not chunk:
                                break
                            if overlap_keep > 0:
                                combined = _scrub_token_bytes(pending + chunk, relay.ha_token)
                                if len(combined) > overlap_keep:
                                    emit = combined[:-overlap_keep]
                                    pending = combined[-overlap_keep:]
                                    self.wfile.write(emit)
                                    self.wfile.flush()
                                else:
                                    pending = combined
                            else:
                                self.wfile.write(chunk)
                                self.wfile.flush()
                        if pending:
                            self.wfile.write(_scrub_token_bytes(pending, relay.ha_token))
                            self.wfile.flush()
                        return

                    resp_body = _scrub_token_bytes(resp.read(), relay.ha_token)
                    self._send_response(resp.status, resp.reason, resp_headers, resp_body)
                except Exception as exc:
                    if not headers_sent:
                        self._send_simple(
                            502,
                            "Bad Gateway",
                            f"Home Assistant relay error ({upstream_url}): {exc}\n".encode("utf-8"),
                        )
                finally:
                    conn.close()

            def _handle_ws_relay(self, req_headers: dict[str, str]) -> None:
                ws_key = req_headers.get("sec-websocket-key", "")
                if not ws_key:
                    self._send_simple(400, "Bad Request", b"Missing Sec-WebSocket-Key\n")
                    return

                host, port, base_path, use_ssl = _parse_upstream(relay.ha_upstream)
                if relay.ha_ws_path:
                    up_path = relay.ha_ws_path
                elif base_path.endswith("/core"):
                    up_path = f"{base_path}/websocket"
                else:
                    up_path = f"{base_path}/api/websocket"

                try:
                    raw_up: socket.socket = socket.create_connection((host, port), timeout=15.0)
                    if use_ssl:
                        ctx = ssl._create_unverified_context()
                        raw_up = ctx.wrap_socket(raw_up, server_hostname=host)
                except OSError as exc:
                    self._send_simple(502, "Bad Gateway", f"Upstream WS connect failed: {exc}\n".encode("utf-8"))
                    return

                up_sock: _BufferedSocket | None = None
                upgraded_client = False
                try:
                    up_key = base64.b64encode(os.urandom(16)).decode("ascii")
                    host_hdr = _format_host_header(host, port, use_ssl=use_ssl)
                    up_req = (
                        f"GET {up_path} HTTP/1.1\r\n"
                        f"Host: {host_hdr}\r\n"
                        "Upgrade: websocket\r\n"
                        "Connection: Upgrade\r\n"
                        f"Sec-WebSocket-Key: {up_key}\r\n"
                        "Sec-WebSocket-Version: 13\r\n\r\n"
                    ).encode("ascii")
                    raw_up.sendall(up_req)

                    up_head = bytearray()
                    while b"\r\n\r\n" not in up_head:
                        chunk = raw_up.recv(4096)
                        if not chunk:
                            raise EOFError("Upstream WS closed during handshake")
                        up_head.extend(chunk)
                        if len(up_head) > 65536:
                            raise RuntimeError("Upstream WS handshake header too large")
                    sep = up_head.index(b"\r\n\r\n")
                    status_line = up_head[:sep].decode("latin1").splitlines()[0]
                    if " 101 " not in f"{status_line} ":
                        raise RuntimeError(f"Upstream WS rejected upgrade: {status_line}")

                    # Complete handshake with browser client
                    accept = base64.b64encode(hashlib.sha1((ws_key + WS_MAGIC).encode("ascii")).digest()).decode("ascii")
                    client_resp = (
                        "HTTP/1.1 101 Switching Protocols\r\n"
                        "Upgrade: websocket\r\n"
                        "Connection: Upgrade\r\n"
                        f"Sec-WebSocket-Accept: {accept}\r\n\r\n"
                    ).encode("ascii")
                    self.connection.sendall(client_resp)
                    upgraded_client = True

                    # Preserve any pipelined client WS bytes read alongside the HTTP Upgrade header
                    client_prefix = self.rfile.drain_prefix() if hasattr(self.rfile, "drain_prefix") else b""
                    client_sock = _BufferedSocket(self.connection, client_prefix)
                    up_sock = _BufferedSocket(raw_up, bytes(up_head[sep + 4 :]))
                    client_sock.settimeout(30.0)
                    up_sock.settimeout(30.0)

                    # Message reassembly buffers so fragmented frames can NEVER bypass policy or scrubbing
                    client_frag_op: int | None = None
                    client_frags: list[bytes] = []
                    client_frag_size = 0

                    up_frag_op: int | None = None
                    up_frags: list[bytes] = []
                    up_frag_size = 0

                    def _handle_client_frame() -> bool:
                        nonlocal client_frag_op, client_frag_size
                        fin, op, payload = _ws_read_frame(client_sock)
                        if op == 0x8:
                            _ws_write_frame(up_sock, 0x8, payload, fin=True, mask=True)
                            return False
                        if op in (0x9, 0xA):
                            _ws_write_frame(up_sock, op, payload, fin=True, mask=True)
                            return True
                        if op == 0x2:
                            # Reject binary client frames on HA JSON WS endpoint (fail-closed)
                            _ws_write_frame(client_sock, 0x8, struct.pack("!H", 1003), fin=True, mask=False)
                            return False
                        if op == 0x1:
                            if client_frag_op is not None:
                                _ws_write_frame(client_sock, 0x8, struct.pack("!H", 1002), fin=True, mask=False)
                                return False
                            if fin:
                                full_msg = payload
                            else:
                                client_frag_op = 0x1
                                client_frags.clear()
                                client_frags.append(payload)
                                client_frag_size = len(payload)
                                return True
                        elif op == 0x0:
                            if client_frag_op is None:
                                _ws_write_frame(client_sock, 0x8, struct.pack("!H", 1002), fin=True, mask=False)
                                return False
                            client_frag_size += len(payload)
                            if client_frag_size > MAX_WS_MESSAGE_BYTES:
                                _ws_write_frame(client_sock, 0x8, struct.pack("!H", 1009), fin=True, mask=False)
                                return False
                            client_frags.append(payload)
                            if not fin:
                                return True
                            full_msg = b"".join(client_frags)
                            client_frags.clear()
                            client_frag_op = None
                            client_frag_size = 0
                        else:
                            _ws_write_frame(client_sock, 0x8, struct.pack("!H", 1003), fin=True, mask=False)
                            return False

                        fwd, err_reply = _process_client_ws_frame(
                            full_msg,
                            relay.ha_token,
                            read_only=relay.ha_read_only,
                        )
                        if err_reply is not None:
                            _ws_write_frame(client_sock, 0x1, err_reply, fin=True, mask=False)
                            return True
                        assert fwd is not None
                        _ws_write_frame(up_sock, 0x1, fwd, fin=True, mask=True)
                        return True

                    def _handle_upstream_frame() -> bool:
                        nonlocal up_frag_op, up_frag_size
                        fin, op, payload = _ws_read_frame(up_sock)
                        if op == 0x8:
                            _ws_write_frame(client_sock, 0x8, payload, fin=True, mask=False)
                            return False
                        if op in (0x9, 0xA):
                            _ws_write_frame(client_sock, op, payload, fin=True, mask=False)
                            return True
                        if op in (0x1, 0x2):
                            if fin:
                                out_payload = _scrub_token_bytes(payload, relay.ha_token) if op == 0x1 else payload
                                _ws_write_frame(client_sock, op, out_payload, fin=True, mask=False)
                                return True
                            up_frag_op = op
                            up_frags.clear()
                            up_frags.append(payload)
                            up_frag_size = len(payload)
                            return True
                        if op == 0x0 and up_frag_op is not None:
                            up_frag_size += len(payload)
                            if up_frag_size > MAX_WS_MESSAGE_BYTES:
                                _ws_write_frame(client_sock, 0x8, struct.pack("!H", 1009), fin=True, mask=False)
                                return False
                            up_frags.append(payload)
                            if not fin:
                                return True
                            full_msg = b"".join(up_frags)
                            orig_op = up_frag_op
                            up_frags.clear()
                            up_frag_op = None
                            up_frag_size = 0
                            out_payload = _scrub_token_bytes(full_msg, relay.ha_token) if orig_op == 0x1 else full_msg
                            _ws_write_frame(client_sock, orig_op, out_payload, fin=True, mask=False)
                            return True
                        return True

                    while True:
                        if up_sock.has_buffered():
                            if not _handle_upstream_frame():
                                break
                            continue
                        if client_sock.has_buffered():
                            if not _handle_client_frame():
                                break
                            continue

                        readable, _, _ = select.select([client_sock, up_sock], [], [], 30.0)
                        if not readable:
                            continue
                        if client_sock in readable:
                            if not _handle_client_frame():
                                break
                        if up_sock in readable:
                            if not _handle_upstream_frame():
                                break
                except Exception as exc:
                    if not upgraded_client:
                        try:
                            self._send_simple(502, "Bad Gateway", f"Upstream WS relay error: {exc}\n".encode("utf-8"))
                        except Exception:
                            pass
                finally:
                    try:
                        if up_sock is not None:
                            up_sock.close()
                        else:
                            raw_up.close()
                    except Exception:
                        pass

        self._server = _RelayTCPServer((self.bind_host, self.bind_port), Handler)
        self.port = int(self._server.server_address[1])
        self._thread = threading.Thread(target=self._server.serve_forever, name="ha-browser-relay", daemon=True)
        self._thread.start()
        return self.port

    def close(self) -> None:
        if self._server is not None:
            self._server.shutdown()
            self._server.server_close()
            self._server = None
        if self._thread is not None:
            self._thread.join(timeout=3.0)
            self._thread = None

    def __enter__(self) -> BrowserRelayServer:
        self.start()
        return self

    def __exit__(self, _exc_type: Any, _exc: Any, _tb: Any) -> None:
        self.close()
