"""Temporary static server and token-injecting Home Assistant HTTP/WS relay.

Security invariants:
  - M5: Temporary server binds an ephemeral port only for the command lifetime,
    accepts connections ONLY from the discovered browser container IP (plus
    loopback for local tests), and defeats HTTP caching on every response.
  - M6: Relays /api/*, /auth/*, and /api/websocket to Home Assistant Core while
    injecting SUPERVISOR_TOKEN strictly on the Home Agent -> Home Assistant leg.
    The real token is NEVER sent to the browser, placed in a URL, or stored in
    browser storage.
"""

from __future__ import annotations

import base64
import hashlib
import http.client
import json
import mimetypes
import os
import pathlib
import select
import socket
import socketserver
import struct
import threading
import urllib.parse
from typing import Any

WS_MAGIC = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"
OPAQUE_RELAY_TOKEN = "home-agent-relay-opaque"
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


def resolve_callback_host(browser_host: str, browser_port: int) -> str:
    """Return the IP/hostname of this container reachable from the browser container."""
    explicit = os.environ.get("HA_BROWSER_CALLBACK_HOST", "").strip()
    if explicit:
        return explicit
    try:
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            sock.connect((browser_host, browser_port))
            ip = sock.getsockname()[0]
            if ip:
                return str(ip)
        finally:
            sock.close()
    except OSError:
        pass
    return "127.0.0.1"


def _ws_read_exact(sock: socket.socket, count: int) -> bytes:
    buf = bytearray()
    while len(buf) < count:
        chunk = sock.recv(count - len(buf))
        if not chunk:
            raise EOFError("WebSocket closed")
        buf.extend(chunk)
    return bytes(buf)


def _ws_read_frame(sock: socket.socket) -> tuple[bool, int, bytes]:
    b1, b2 = _ws_read_exact(sock, 2)
    fin = bool(b1 & 0x80)
    opcode = b1 & 0x0F
    masked = bool(b2 & 0x80)
    length = b2 & 0x7F
    if length == 126:
        length = struct.unpack("!H", _ws_read_exact(sock, 2))[0]
    elif length == 127:
        length = struct.unpack("!Q", _ws_read_exact(sock, 8))[0]
    mask = _ws_read_exact(sock, 4) if masked else b""
    payload = _ws_read_exact(sock, length)
    if masked:
        payload = bytes(b ^ mask[i & 3] for i, b in enumerate(payload))
    return fin, opcode, payload


def _ws_write_frame(sock: socket.socket, opcode: int, payload: bytes, *, fin: bool = True, mask: bool = False) -> None:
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
        payload = bytes(b ^ m[i & 3] for i, b in enumerate(payload))
    sock.sendall(bytes(header) + payload)


def _scrub_token_bytes(data: bytes, token: str) -> bytes:
    if not token:
        return data
    tb = token.encode("utf-8")
    return data.replace(tb, b"[REDACTED]") if tb in data else data


def _rewrite_client_auth_frame(payload: bytes, token: str) -> bytes:
    """Replace any client access_token in HA WS auth frames with the server-side token."""
    try:
        msg = json.loads(payload.decode("utf-8"))
    except Exception:
        return payload
    if isinstance(msg, dict) and msg.get("type") == "auth":
        msg["access_token"] = token
        return json.dumps(msg, separators=(",", ":")).encode("utf-8")
    return payload


def _parse_upstream(ha_upstream: str) -> tuple[str, int, str, bool]:
    parsed = urllib.parse.urlparse(ha_upstream)
    use_ssl = parsed.scheme == "https"
    host = parsed.hostname or "supervisor"
    port = parsed.port or (443 if use_ssl else 80)
    base_path = parsed.path.rstrip("/")
    return host, port, base_path, use_ssl


class _RelayTCPServer(socketserver.ThreadingMixIn, socketserver.TCPServer):
    allow_reuse_address = True
    daemon_threads = True


class BrowserRelayServer:
    """Ephemeral static + authenticated Home Assistant HTTP/WebSocket relay."""

    def __init__(
        self,
        *,
        allowed_client_ips: set[str],
        serve_dir: pathlib.Path | None = None,
        ha_relay: bool = False,
        ha_upstream: str = "",
        ha_ws_path: str = "",
        ha_token: str = "",
        bind_host: str = "0.0.0.0",
        bind_port: int = 0,
    ) -> None:
        self.allowed_client_ips = {ip.replace("::ffff:", "") for ip in allowed_client_ips} | {"127.0.0.1", "::1"}
        self.serve_dir = serve_dir.resolve() if serve_dir is not None else None
        self.ha_relay = ha_relay
        self.ha_upstream = (ha_upstream or os.environ.get("HA_RELAY_UPSTREAM") or "http://supervisor/core").rstrip("/")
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
            def handle(self) -> None:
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

                content_len = int(headers.get("content-length", "0") or "0")
                body = self.rfile.read(content_len) if content_len > 0 else b""

                path_only = urllib.parse.urlsplit(target).path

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

                # 3. Authenticated HTTP relay for /api/*, /auth/* (or everything when serve_dir is None)
                if relay.ha_relay and (
                    path_only.startswith(("/api/", "/auth/"))
                    or path_only in ("/api", "/auth")
                    or relay.serve_dir is None
                ):
                    self._handle_http_relay(method, target, headers, body)
                    return

                # 4. Temporary static file server (M5)
                if relay.serve_dir is not None:
                    self._handle_static(method, path_only)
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
                # Push any leftover bytes back via a small wrapper if needed (Content-Length reads from connection)
                leftover = bytes(buf[sep + 4 :])
                if leftover:
                    # Wrap rfile so subsequent reads see leftover bytes first
                    orig_rfile = self.rfile

                    class _PrefixedReader:
                        def __init__(self, prefix: bytes, inner: Any) -> None:
                            self._prefix = bytearray(prefix)
                            self._inner = inner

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

                        def close(self) -> None:
                            self._inner.close()

                    self.rfile = _PrefixedReader(leftover, orig_rfile)
                return bytes(buf[:sep])

            def _send_response(
                self,
                status: int,
                reason: str,
                headers: list[tuple[str, str]],
                body: bytes,
            ) -> None:
                out_headers = [(k, v) for k, v in headers if k.lower() not in ("content-length", "connection", "cache-control", "pragma", "expires")]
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
                try:
                    candidate.relative_to(relay.serve_dir)
                except ValueError:
                    self._send_simple(403, "Forbidden", b"Path traversal blocked\n")
                    return
                if candidate.is_dir():
                    candidate = (candidate / "index.html").resolve()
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

            def _handle_http_relay(self, method: str, target: str, req_headers: dict[str, str], body: bytes) -> None:
                host, port, base_path, use_ssl = _parse_upstream(relay.ha_upstream)
                upstream_target = f"{base_path}{target}" if target.startswith("/") else f"{base_path}/{target}"

                fwd_headers: dict[str, str] = {}
                for k, v in req_headers.items():
                    if k in HOP_BY_HOP_HEADERS or k in ("host", "authorization", "cookie", "content-length"):
                        continue
                    fwd_headers[k] = v
                if relay.ha_token:
                    fwd_headers["Authorization"] = f"Bearer {relay.ha_token}"

                conn: http.client.HTTPConnection
                if use_ssl:
                    conn = http.client.HTTPSConnection(host, port, timeout=20.0)
                else:
                    conn = http.client.HTTPConnection(host, port, timeout=20.0)
                try:
                    conn.request(method, upstream_target, body=body if body else None, headers=fwd_headers)
                    resp = conn.getresponse()
                    resp_body = _scrub_token_bytes(resp.read(), relay.ha_token)
                    resp_headers: list[tuple[str, str]] = []
                    for hk, hv in resp.getheaders():
                        lhk = hk.lower()
                        if lhk in HOP_BY_HOP_HEADERS or lhk in ("set-cookie", "www-authenticate"):
                            continue
                        if relay.ha_token and relay.ha_token in hv:
                            continue
                        resp_headers.append((hk, hv))
                    self._send_response(resp.status, resp.reason, resp_headers, resp_body)
                except Exception as exc:
                    self._send_simple(502, "Bad Gateway", f"Home Assistant relay error: {exc}\n".encode("utf-8"))
                finally:
                    conn.close()

            def _handle_ws_relay(self, req_headers: dict[str, str]) -> None:
                ws_key = req_headers.get("sec-websocket-key", "")
                if not ws_key:
                    self._send_simple(400, "Bad Request", b"Missing Sec-WebSocket-Key\n")
                    return

                host, port, base_path, _use_ssl = _parse_upstream(relay.ha_upstream)
                if relay.ha_ws_path:
                    up_path = relay.ha_ws_path
                elif base_path.endswith("/core"):
                    up_path = f"{base_path}/websocket"
                else:
                    up_path = f"{base_path}/api/websocket"

                try:
                    up_sock = socket.create_connection((host, port), timeout=15.0)
                except OSError as exc:
                    self._send_simple(502, "Bad Gateway", f"Upstream WS connect failed: {exc}\n".encode("utf-8"))
                    return

                try:
                    up_key = base64.b64encode(os.urandom(16)).decode("ascii")
                    host_hdr = f"{host}:{port}" if port != 80 else host
                    up_req = (
                        f"GET {up_path} HTTP/1.1\r\n"
                        f"Host: {host_hdr}\r\n"
                        "Upgrade: websocket\r\n"
                        "Connection: Upgrade\r\n"
                        f"Sec-WebSocket-Key: {up_key}\r\n"
                        "Sec-WebSocket-Version: 13\r\n\r\n"
                    ).encode("ascii")
                    up_sock.sendall(up_req)

                    up_head = bytearray()
                    while b"\r\n\r\n" not in up_head:
                        chunk = up_sock.recv(4096)
                        if not chunk:
                            raise EOFError("Upstream WS closed during handshake")
                        up_head.extend(chunk)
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

                    # Handle any buffered initial upstream WS bytes (e.g. immediate auth_required frame)
                    initial_extra = bytes(up_head[sep + 4 :])
                    if initial_extra:
                        # Forward raw frame(s) via a small helper socket or parse directly
                        self.connection.sendall(_scrub_token_bytes(initial_extra, relay.ha_token))

                    # Bidirectional frame relay injecting SUPERVISOR_TOKEN on auth frames only
                    client_sock = self.connection
                    while True:
                        readable, _, _ = select.select([client_sock, up_sock], [], [], 30.0)
                        if not readable:
                            continue
                        if client_sock in readable:
                            fin, op, payload = _ws_read_frame(client_sock)
                            if op == 0x8:
                                _ws_write_frame(up_sock, 0x8, payload, fin=True, mask=True)
                                break
                            if op == 0x1 and fin:
                                payload = _rewrite_client_auth_frame(payload, relay.ha_token)
                            _ws_write_frame(up_sock, op, payload, fin=fin, mask=True)
                        if up_sock in readable:
                            fin, op, payload = _ws_read_frame(up_sock)
                            if op == 0x8:
                                _ws_write_frame(client_sock, 0x8, payload, fin=True, mask=False)
                                break
                            if op == 0x1:
                                payload = _scrub_token_bytes(payload, relay.ha_token)
                            _ws_write_frame(client_sock, op, payload, fin=fin, mask=False)
                except Exception:
                    pass
                finally:
                    try:
                        up_sock.close()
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
