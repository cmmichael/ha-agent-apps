"""Unit and integration tests for headless browser discovery, relay, CDP policy, and PNG diff."""

from __future__ import annotations

import base64
import hashlib
import http.server
import json
import os
import pathlib
import socket
import struct
import sys
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from typing import Any
from unittest import mock

ROOTFS = pathlib.Path(__file__).resolve().parents[1] / "rootfs"
sys.path.insert(0, str(ROOTFS / "usr/local/lib/home-agent"))

from browser_cdp import (  # noqa: E402
    CDPWebSocketClient,
    NavigationBlockedError,
    UrlPolicy,
    cleanup_stale_tabs,
    rewrite_ws_url,
)
from browser_discovery import (  # noqa: E402
    BrowserDiscoveryError,
    find_supervisor_browser_addon,
    parse_host_port,
    resolve_browser_endpoint,
)
from browser_relay import (  # noqa: E402
    OPAQUE_RELAY_TOKEN,
    WS_MAGIC,
    BrowserRelayServer,
    _ws_read_frame,
    _ws_write_frame,
    is_ws_command_allowed,
)
from browser_visual import (  # noqa: E402
    compare_pngs,
    inspect_png,
    parse_freeze_timestamp_ms,
)
from config import AppOptions  # noqa: E402

try:
    from PIL import Image  # type: ignore
    HAS_PIL = True
except ImportError:
    HAS_PIL = False


class _MockSupervisorAndCDP:
    """In-process mock Home Assistant Supervisor + Chromium CDP HTTP server."""

    def __init__(self, *, addons: list[dict[str, Any]], cdp_initially_ready: bool = True) -> None:
        self.addons = addons
        self.cdp_ready = cdp_initially_ready
        self.started_slugs: list[str] = []
        self.closed_targets: list[str] = []
        self._sup_srv: http.server.ThreadingHTTPServer | None = None
        self._cdp_srv: http.server.ThreadingHTTPServer | None = None
        self.sup_port = 0
        self.cdp_port = 0

    def __enter__(self) -> _MockSupervisorAndCDP:
        outer = self

        class SupHandler(http.server.BaseHTTPRequestHandler):
            def do_GET(self) -> None:  # noqa: N802
                if self.path == "/addons":
                    body = json.dumps({"result": "ok", "data": {"addons": outer.addons}}).encode("utf-8")
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                    return
                self.send_response(404)
                self.end_headers()

            def do_POST(self) -> None:  # noqa: N802
                if self.path.startswith("/addons/") and self.path.endswith("/start"):
                    slug = self.path[len("/addons/") : -len("/start")]
                    outer.started_slugs.append(slug)
                    outer.cdp_ready = True
                    body = json.dumps({"result": "ok"}).encode("utf-8")
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                    return
                self.send_response(404)
                self.end_headers()

            def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
                return

        class CdpHandler(http.server.BaseHTTPRequestHandler):
            def do_GET(self) -> None:  # noqa: N802
                if self.path == "/json/version":
                    if not outer.cdp_ready:
                        self.send_response(503)
                        self.end_headers()
                        return
                    body = json.dumps({"Browser": "Chrome/133.0.0.0", "webSocketDebuggerUrl": "ws://127.0.0.1/devtools/browser/1"}).encode("utf-8")
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                    return
                if self.path.startswith("/json/close/"):
                    outer.closed_targets.append(self.path[len("/json/close/") :])
                    body = b"Target is closing"
                    self.send_response(200)
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                    return
                self.send_response(404)
                self.end_headers()

            def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
                return

        self._sup_srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), SupHandler)
        self.sup_port = int(self._sup_srv.server_address[1])
        threading.Thread(target=self._sup_srv.serve_forever, daemon=True).start()

        self._cdp_srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), CdpHandler)
        self.cdp_port = int(self._cdp_srv.server_address[1])
        threading.Thread(target=self._cdp_srv.serve_forever, daemon=True).start()
        return self

    def __exit__(self, *_args: Any) -> None:
        if self._sup_srv:
            self._sup_srv.shutdown()
            self._sup_srv.server_close()
        if self._cdp_srv:
            self._cdp_srv.shutdown()
            self._cdp_srv.server_close()


class _MockHACore:
    """In-process mock Home Assistant Core HTTP + WebSocket server requiring a Bearer token."""

    def __init__(self, expected_token: str) -> None:
        self.expected_token = expected_token
        self.seen_auth_headers: list[str] = []
        self._sock: socket.socket | None = None
        self._stop = threading.Event()
        self.port = 0

    def __enter__(self) -> _MockHACore:
        self._sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self._sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self._sock.bind(("127.0.0.1", 0))
        self.port = int(self._sock.getsockname()[1])
        self._sock.listen(16)
        self._sock.settimeout(0.2)
        threading.Thread(target=self._serve, daemon=True).start()
        return self

    def _serve(self) -> None:
        assert self._sock is not None
        while not self._stop.is_set():
            try:
                conn, _ = self._sock.accept()
            except TimeoutError:
                continue
            except OSError:
                break
            threading.Thread(target=self._handle, args=(conn,), daemon=True).start()

    def _handle(self, conn: socket.socket) -> None:
        try:
            buf = bytearray()
            while b"\r\n\r\n" not in buf:
                chunk = conn.recv(4096)
                if not chunk:
                    return
                buf.extend(chunk)
            sep = buf.index(b"\r\n\r\n")
            lines = buf[:sep].decode("latin1").split("\r\n")
            method, path, _ = lines[0].split(" ", 2)
            headers: dict[str, str] = {}
            for line in lines[1:]:
                if ":" in line:
                    k, v = line.split(":", 1)
                    headers[k.strip().lower()] = v.strip()

            if headers.get("upgrade", "").lower() == "websocket" and path == "/core/websocket":
                key = headers["sec-websocket-key"]
                accept = base64.b64encode(hashlib.sha1((key + WS_MAGIC).encode("ascii")).digest()).decode("ascii")
                conn.sendall(
                    (
                        "HTTP/1.1 101 Switching Protocols\r\n"
                        "Upgrade: websocket\r\n"
                        "Connection: Upgrade\r\n"
                        f"Sec-WebSocket-Accept: {accept}\r\n\r\n"
                    ).encode("ascii")
                )
                _ws_write_frame(conn, 0x1, json.dumps({"type": "auth_required", "ha_version": "2026.12"}).encode("utf-8"))
                _, _, payload = _ws_read_frame(conn)
                auth_msg = json.loads(payload.decode("utf-8"))
                if auth_msg.get("type") == "auth" and auth_msg.get("access_token") == self.expected_token:
                    _ws_write_frame(conn, 0x1, json.dumps({"type": "auth_ok", "ha_version": "2026.12"}).encode("utf-8"))
                else:
                    _ws_write_frame(conn, 0x1, json.dumps({"type": "auth_invalid", "message": "bad token"}).encode("utf-8"))
                return

            auth = headers.get("authorization", "")
            self.seen_auth_headers.append(auth)
            if auth != f"Bearer {self.expected_token}":
                body = b'{"error":"unauthorized"}'
                conn.sendall(
                    f"HTTP/1.1 401 Unauthorized\r\nContent-Type: application/json\r\nContent-Length: {len(body)}\r\nConnection: close\r\n\r\n".encode("latin1")
                    + body
                )
                return

            if method == "GET" and path == "/core/api/states/sensor.test":
                # Deliberately try to echo token in a debug field to prove relay scrubs it too
                body = json.dumps({
                    "entity_id": "sensor.test",
                    "state": "ready",
                    "echo_probe": self.expected_token,
                }).encode("utf-8")
                conn.sendall(
                    f"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nContent-Length: {len(body)}\r\nConnection: close\r\n\r\n".encode("latin1")
                    + body
                )
                return

            conn.sendall(b"HTTP/1.1 404 Not Found\r\nContent-Length: 0\r\nConnection: close\r\n\r\n")
        finally:
            try:
                conn.close()
            except Exception:
                pass

    def __exit__(self, *_args: Any) -> None:
        self._stop.set()
        if self._sock:
            self._sock.close()


class TestBrowserSupport(unittest.TestCase):
    def test_parse_host_port_and_ws_rewrite(self) -> None:
        self.assertEqual(parse_host_port("local-playwright-browser"), ("local-playwright-browser", 9222))
        self.assertEqual(parse_host_port("http://browser.local:9333"), ("browser.local", 9333))
        self.assertEqual(
            rewrite_ws_url("ws://127.0.0.1:9223/devtools/page/abc", "local-playwright-browser", 9222),
            ("local-playwright-browser", 9222, "/devtools/page/abc"),
        )

    def test_supervisor_discovery_and_on_demand_start(self) -> None:
        addons = [{"slug": "local_playwright-browser", "state": "stopped"}]
        with _MockSupervisorAndCDP(addons=addons, cdp_initially_ready=False) as mocks:
            sup_url = f"http://127.0.0.1:{mocks.sup_port}"
            slug, host, state = find_supervisor_browser_addon(sup_url, "tok")
            self.assertEqual(slug, "local_playwright-browser")
            self.assertEqual(host, "local-playwright-browser")
            self.assertEqual(state, "stopped")

            # Patch probe_cdp_version to hit our local mock CDP port while testing full start flow
            import browser_discovery

            orig_probe = browser_discovery.probe_cdp_version

            def _redirect_probe(_h: str, _p: int = 9222, *, timeout: float = 3.0):
                return orig_probe("127.0.0.1", mocks.cdp_port, timeout=timeout)

            with mock.patch.object(browser_discovery, "probe_cdp_version", side_effect=_redirect_probe):
                ep = resolve_browser_endpoint(
                    start_on_demand=True,
                    wait_seconds=10.0,
                    supervisor_url=sup_url,
                    supervisor_token="tok",
                    options=AppOptions(),
                )
            self.assertEqual(ep.state, "ready")
            self.assertEqual(ep.host, "local-playwright-browser")
            self.assertEqual(mocks.started_slugs, ["local_playwright-browser"])

    def test_missing_browser_raises_documented_error(self) -> None:
        with _MockSupervisorAndCDP(addons=[], cdp_initially_ready=False) as mocks:
            with self.assertRaises(BrowserDiscoveryError) as ctx:
                resolve_browser_endpoint(
                    start_on_demand=True,
                    supervisor_url=f"http://127.0.0.1:{mocks.sup_port}",
                    supervisor_token="tok",
                    options=AppOptions(),
                )
            self.assertIn("playwright-browser", str(ctx.exception).lower())
            self.assertIn("browser_cdp_host", str(ctx.exception))

    def test_url_allowlist_blocks_external_by_default(self) -> None:
        policy = UrlPolicy.create(extra_hosts=("docs.example.com",), relay_host="192.0.2.55", allow_external=False)
        policy.assert_allowed("http://192.0.2.55:41234/index.html")
        policy.assert_allowed("http://homeassistant.local:8123/lovelace/0")
        policy.assert_allowed("https://docs.example.com/guide")
        policy.assert_allowed("about:blank")

        with self.assertRaises(NavigationBlockedError):
            policy.assert_allowed("https://unlisted.example.org/page")
        with self.assertRaises(NavigationBlockedError):
            policy.assert_allowed("file:///etc/passwd")

        permissive = UrlPolicy.create(allow_external=True)
        permissive.assert_allowed("https://unlisted.example.org/page")

    def test_static_server_nocache_and_traversal_block(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp) / "site"
            root.mkdir()
            (root / "index.html").write_text("<h1>Hello</h1>", encoding="utf-8")
            (pathlib.Path(tmp) / "outside.txt").write_text("secret", encoding="utf-8")

            with BrowserRelayServer(allowed_client_ips={"127.0.0.1"}, serve_dir=root, bind_host="127.0.0.1") as srv:
                with urllib.request.urlopen(f"http://127.0.0.1:{srv.port}/") as resp:
                    self.assertEqual(resp.status, 200)
                    self.assertIn("no-store", resp.headers.get("Cache-Control", ""))
                    self.assertIn(b"<h1>Hello</h1>", resp.read())

                with self.assertRaises(urllib.error.HTTPError) as ctx:
                    urllib.request.urlopen(f"http://127.0.0.1:{srv.port}/../outside.txt")
                self.assertIn(ctx.exception.code, (400, 403, 404))

    def test_authenticated_ha_relay_injects_token_server_side_and_never_leaks(self) -> None:
        secret_tok = "supervisor-relay-unit-test-secret-998877"
        with _MockHACore(secret_tok) as ha_core:
            with BrowserRelayServer(
                allowed_client_ips={"127.0.0.1"},
                ha_relay=True,
                ha_upstream=f"http://127.0.0.1:{ha_core.port}/core",
                ha_token=secret_tok,
                bind_host="127.0.0.1",
            ) as relay:
                # 1. HTTP relay succeeds with NO client token and scrubs any accidental token reflection
                with urllib.request.urlopen(f"http://127.0.0.1:{relay.port}/api/states/sensor.test") as resp:
                    raw = resp.read().decode("utf-8")
                    self.assertEqual(resp.status, 200)
                    self.assertNotIn(secret_tok, raw)
                    payload = json.loads(raw)
                    self.assertEqual(payload["state"], "ready")
                self.assertEqual(ha_core.seen_auth_headers[-1], f"Bearer {secret_tok}")

                # 2. /auth/token returns opaque dummy token, NEVER real Supervisor token
                req = urllib.request.Request(f"http://127.0.0.1:{relay.port}/auth/token", data=b"grant_type=refresh_token", method="POST")
                with urllib.request.urlopen(req) as resp:
                    tok_data = json.loads(resp.read().decode("utf-8"))
                    self.assertEqual(tok_data["access_token"], OPAQUE_RELAY_TOKEN)
                    self.assertNotEqual(tok_data["access_token"], secret_tok)

                # 3. URL containing the real token is rejected with 400
                with self.assertRaises(urllib.error.HTTPError) as ctx:
                    urllib.request.urlopen(f"http://127.0.0.1:{relay.port}/api/states?token={secret_tok}")
                self.assertEqual(ctx.exception.code, 400)

                # 4. WebSocket relay authenticates upstream using server-side token while client sends dummy token
                ws = socket.create_connection(("127.0.0.1", relay.port), timeout=5.0)
                try:
                    ws_key = base64.b64encode(os.urandom(16)).decode("ascii")
                    ws.sendall(
                        (
                            "GET /api/websocket HTTP/1.1\r\n"
                            f"Host: 127.0.0.1:{relay.port}\r\n"
                            "Upgrade: websocket\r\n"
                            "Connection: Upgrade\r\n"
                            f"Sec-WebSocket-Key: {ws_key}\r\n"
                            "Sec-WebSocket-Version: 13\r\n\r\n"
                        ).encode("ascii")
                    )
                    head = bytearray()
                    while b"\r\n\r\n" not in head:
                        head.extend(ws.recv(4096))
                    self.assertIn(b"101 Switching Protocols", head)

                    # Read auth_required frame (may be buffered after \r\n\r\n)
                    extra = bytes(head[head.index(b"\r\n\r\n") + 4 :])
                    if extra:
                        # Parse single unmasked frame directly from extra
                        plen = extra[1] & 0x7F
                        greeting = json.loads(extra[2 : 2 + plen].decode("utf-8"))
                    else:
                        _, _, p = _ws_read_frame(ws)
                        greeting = json.loads(p.decode("utf-8"))
                    self.assertEqual(greeting["type"], "auth_required")

                    # Client sends dummy token; relay must swap in secret_tok server-side
                    _ws_write_frame(
                        ws,
                        0x1,
                        json.dumps({"type": "auth", "access_token": OPAQUE_RELAY_TOKEN}).encode("utf-8"),
                        mask=True,
                    )
                    _, _, reply_bytes = _ws_read_frame(ws)
                    reply = json.loads(reply_bytes.decode("utf-8"))
                    self.assertEqual(reply["type"], "auth_ok")
                    self.assertNotIn(secret_tok, reply_bytes.decode("utf-8"))
                finally:
                    ws.close()

    def test_freeze_timestamp_and_stale_tab_cleanup(self) -> None:
        self.assertEqual(parse_freeze_timestamp_ms("2026-01-01T00:00:00Z"), 1767225600000)
        self.assertEqual(parse_freeze_timestamp_ms("1767225600"), 1767225600000)

        with tempfile.TemporaryDirectory() as tmp:
            with _MockSupervisorAndCDP(addons=[], cdp_initially_ready=True) as mocks:
                reg_file = pathlib.Path(tmp) / "browser-tabs.json"
                reg_file.write_text(
                    json.dumps({
                        "dead-target-1": {
                            "pid": 99999999,
                            "host": "127.0.0.1",
                            "port": mocks.cdp_port,
                            "created_at": 0,
                        }
                    }),
                    encoding="utf-8",
                )
                with mock.patch.dict(os.environ, {"HA_BROWSER_STATE_DIR": tmp}):
                    closed = cleanup_stale_tabs("127.0.0.1", mocks.cdp_port)
                self.assertEqual(closed, ["dead-target-1"])
                self.assertEqual(mocks.closed_targets, ["dead-target-1"])

    @unittest.skipUnless(HAS_PIL, "Pillow not installed in this Python environment")
    def test_visual_png_diff_and_baseline_update(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = pathlib.Path(tmp) / "baseline.png"
            actual = pathlib.Path(tmp) / "actual.png"
            diff_out = pathlib.Path(tmp) / "diff.png"

            img1 = Image.new("RGBA", (20, 20), (10, 20, 30, 255))
            img1.save(base)
            img1.save(actual)

            same = compare_pngs(actual, base, diff_out_path=diff_out, threshold_percent=0.1)
            self.assertTrue(same["passed"])
            self.assertEqual(same["diff_percent"], 0.0)
            self.assertTrue(inspect_png(actual)["is_blank"])

            # Draw a 10x10 colored square (25% of pixels)
            img2 = img1.copy()
            for x in range(10):
                for y in range(10):
                    img2.putpixel((x, y), (255, 0, 128, 255))
            img2.save(actual)
            self.assertFalse(inspect_png(actual)["is_blank"])

            changed = compare_pngs(actual, base, diff_out_path=diff_out, threshold_percent=1.0)
            self.assertFalse(changed["passed"])
            self.assertAlmostEqual(changed["diff_percent"], 25.0, places=2)
            self.assertTrue(diff_out.is_file())

            updated = compare_pngs(actual, base, update_baseline=True)
            self.assertTrue(updated["baseline_updated"])
            recheck = compare_pngs(actual, base, threshold_percent=0.1)
            self.assertTrue(recheck["passed"])
            self.assertEqual(recheck["diff_percent"], 0.0)

    def test_cdp_client_preserves_partial_frame_across_timeout(self) -> None:
        left, right = socket.socketpair()
        try:
            client = CDPWebSocketClient.__new__(CDPWebSocketClient)
            client._sock = left
            client._buf = bytearray()
            client._fragments = []
            client._next_id = 0
            client._event_handlers = []

            payload = json.dumps({"method": "Page.loadEventFired", "params": {"timestamp": 1.25}}).encode("utf-8")
            frame = bytes([0x81, len(payload)]) + payload

            # Send only the 2-byte header + 1 byte of payload, then hit socket TimeoutError
            import time as _time
            right.sendall(frame[:3])
            with self.assertRaises(TimeoutError):
                client._recv_message(deadline=_time.monotonic() + 0.08)
            self.assertEqual(bytes(client._buf), frame[:3])

            # Now send the remaining bytes and verify exact JSON decoding
            right.sendall(frame[3:])
            decoded = client._recv_message(deadline=_time.monotonic() + 2.0)
            self.assertEqual(decoded["method"], "Page.loadEventFired")
            self.assertEqual(decoded["params"]["timestamp"], 1.25)
        finally:
            left.close()
            right.close()

    def test_relay_read_only_blocks_http_and_ws_mutations_by_default(self) -> None:
        self.assertTrue(is_ws_command_allowed("get_states", read_only=True))
        self.assertTrue(is_ws_command_allowed("lovelace/config", read_only=True))
        self.assertTrue(is_ws_command_allowed("config/entity_registry/list", read_only=True))
        self.assertFalse(is_ws_command_allowed("call_service", read_only=True))
        self.assertFalse(is_ws_command_allowed("config/entity_registry/update", read_only=True))
        self.assertTrue(is_ws_command_allowed("call_service", read_only=False))
        # supervisor/* and hassio/* are always denied even in write mode
        self.assertFalse(is_ws_command_allowed("supervisor/api", read_only=False))
        self.assertFalse(is_ws_command_allowed("hassio/api", read_only=False))

        secret_tok = "readonly-relay-unit-secret-112233"
        with _MockHACore(secret_tok) as ha_core:
            with BrowserRelayServer(
                allowed_client_ips={"127.0.0.1"},
                ha_relay=True,
                ha_read_only=True,
                ha_upstream=f"http://127.0.0.1:{ha_core.port}/core",
                ha_token=secret_tok,
                bind_host="127.0.0.1",
            ) as relay:
                req = urllib.request.Request(
                    f"http://127.0.0.1:{relay.port}/api/services/light/turn_on",
                    data=b"{}",
                    method="POST",
                )
                with self.assertRaises(urllib.error.HTTPError) as ctx:
                    urllib.request.urlopen(req)
                self.assertEqual(ctx.exception.code, 403)

    def test_relay_splits_api_and_core_frontend_upstreams_and_streams_sse(self) -> None:
        secret_tok = "split-upstream-unit-secret-445566"
        frontend_saw_auth: list[str | None] = []

        class FrontendHandler(http.server.BaseHTTPRequestHandler):
            def do_GET(self) -> None:  # noqa: N802
                frontend_saw_auth.append(self.headers.get("Authorization"))
                if self.path == "/lovelace/0":
                    body = b"<html><body>Lovelace Shell</body></html>"
                    self.send_response(200)
                    self.send_header("Content-Type", "text/html")
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                    return
                if self.path == "/events":
                    self.send_response(200)
                    self.send_header("Content-Type", "text/event-stream")
                    self.end_headers()
                    self.wfile.write(b"data: chunk1\n\n")
                    self.wfile.flush()
                    self.wfile.write(b"data: chunk2\n\n")
                    self.wfile.flush()
                    return
                self.send_response(404)
                self.end_headers()

            def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
                return

        fe_srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), FrontendHandler)
        fe_port = int(fe_srv.server_address[1])
        threading.Thread(target=fe_srv.serve_forever, daemon=True).start()
        try:
            with _MockHACore(secret_tok) as ha_core:
                with BrowserRelayServer(
                    allowed_client_ips={"127.0.0.1"},
                    ha_relay=True,
                    ha_upstream=f"http://127.0.0.1:{ha_core.port}/core",
                    ha_frontend_upstream=f"http://127.0.0.1:{fe_port}",
                    ha_token=secret_tok,
                    bind_host="127.0.0.1",
                ) as relay:
                    # /lovelace/0 goes to frontend server WITHOUT Authorization token
                    with urllib.request.urlopen(f"http://127.0.0.1:{relay.port}/lovelace/0") as resp:
                        self.assertEqual(resp.status, 200)
                        self.assertIn(b"Lovelace Shell", resp.read())
                    self.assertIsNone(frontend_saw_auth[-1])

                    # /api/states/sensor.test goes to Supervisor Core WITH Authorization token
                    with urllib.request.urlopen(f"http://127.0.0.1:{relay.port}/api/states/sensor.test") as resp:
                        self.assertEqual(resp.status, 200)
                        self.assertEqual(json.loads(resp.read().decode("utf-8"))["state"], "ready")

                    # Streaming SSE response relays incrementally without hanging
                    with urllib.request.urlopen(f"http://127.0.0.1:{relay.port}/events", timeout=5.0) as resp:
                        sse_body = resp.read().decode("utf-8")
                        self.assertIn("data: chunk1", sse_body)
                        self.assertIn("data: chunk2", sse_body)
        finally:
            fe_srv.shutdown()
            fe_srv.server_close()

    def test_url_policy_mcp_origins_and_ws_schemes(self) -> None:
        policy = UrlPolicy.create(extra_hosts=("docs.example.com",), allow_external=False)
        policy.assert_allowed("ws://homeassistant.local:8123/api/websocket")
        with self.assertRaises(NavigationBlockedError):
            policy.assert_allowed("wss://unlisted.example.org/ws")
        origins = policy.to_playwright_allowed_origins()
        self.assertIn("http://homeassistant.local:*", origins)
        self.assertIn("https://docs.example.com:*", origins)

        # Loopback CDP ports (9222/9223) must remain blocked even when allow_external=True
        permissive = UrlPolicy.create(allow_external=True, cdp_host="playwright-browser", cdp_port=9222)
        for blocked_url in (
            "http://127.0.0.1:9222/json/version",
            "http://localhost:9223/json/list",
            "ws://playwright-browser:9222/devtools/browser/abc",
        ):
            with self.assertRaises(NavigationBlockedError, msg=f"Should block CDP target {blocked_url}"):
                permissive.assert_allowed(blocked_url)

    def test_relay_blocks_supervisor_traversal_and_cross_origin(self) -> None:
        secret_tok = "traversal-relay-unit-secret-778899"
        with _MockHACore(secret_tok) as ha_core:
            with BrowserRelayServer(
                allowed_client_ips={"127.0.0.1"},
                ha_relay=True,
                ha_read_only=False,
                ha_upstream=f"http://127.0.0.1:{ha_core.port}/core",
                ha_token=secret_tok,
                bind_host="127.0.0.1",
            ) as relay:
                for bad_path in (
                    "/api/hassio/info",
                    "/api/supervisor/info",
                    "/api/%2e%2e/hassio/info",
                    "//api/hassio/info",
                ):
                    with self.assertRaises(urllib.error.HTTPError, msg=f"Should block {bad_path}") as ctx:
                        urllib.request.urlopen(f"http://127.0.0.1:{relay.port}{bad_path}")
                    self.assertIn(ctx.exception.code, (400, 403))

                # Cross-origin Origin header must be rejected with 403
                csrf_req = urllib.request.Request(
                    f"http://127.0.0.1:{relay.port}/api/states/sensor.test",
                    headers={"Origin": "https://evil.example.org"},
                )
                with self.assertRaises(urllib.error.HTTPError) as ctx:
                    urllib.request.urlopen(csrf_req)
                self.assertEqual(ctx.exception.code, 403)

    def test_playwright_browser_init_hardening(self) -> None:
        import importlib.machinery
        import importlib.util

        init_path = pathlib.Path(__file__).resolve().parents[2] / "playwright-browser/rootfs/usr/local/bin/playwright-browser-init"
        loader = importlib.machinery.SourceFileLoader("pw_browser_init_mod", str(init_path))
        spec = importlib.util.spec_from_loader("pw_browser_init_mod", loader)
        assert spec is not None
        mod = importlib.util.module_from_spec(spec)
        loader.exec_module(mod)

        args_full = mod.build_chromium_args("/usr/bin/chrome", "/tmp/profile", {"enable_webgl": True, "extra_chromium_args": []})
        self.assertNotIn("--remote-allow-origins=*", args_full)
        self.assertIn("--headless=new", args_full)
        self.assertIn("--disable-gpu-sandbox", args_full)

        args_shell = mod.build_chromium_args(
            "/opt/chrome-headless-shell/headless_shell", "/tmp/profile", {"enable_webgl": True, "extra_chromium_args": []}
        )
        self.assertNotIn("--headless=new", args_shell)
        self.assertNotIn("--remote-allow-origins=*", args_shell)


if __name__ == "__main__":
    unittest.main()
