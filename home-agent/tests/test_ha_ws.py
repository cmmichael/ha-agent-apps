"""Integration tests for the clean-room ha-ws WebSocket CLI."""

from __future__ import annotations

import base64
import hashlib
import json
import os
import pathlib
import socket
import struct
import subprocess
import sys
import threading
import unittest

HA_WS_BIN = pathlib.Path(__file__).resolve().parents[1] / "rootfs/usr/local/bin/ha-ws"
WS_GUID = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"


def _send_server_frame(conn: socket.socket, payload: bytes, opcode: int = 0x1) -> None:
    length = len(payload)
    header = bytearray([0x80 | opcode])
    if length < 126:
        header.append(length)
    elif length < 65536:
        header.append(126)
        header.extend(struct.pack("!H", length))
    else:
        header.append(127)
        header.extend(struct.pack("!Q", length))
    conn.sendall(bytes(header) + payload)


def _recv_client_json(conn: socket.socket) -> dict:
    def exact(n: int) -> bytes:
        buf = bytearray()
        while len(buf) < n:
            chunk = conn.recv(n - len(buf))
            if not chunk:
                raise EOFError
            buf.extend(chunk)
        return bytes(buf)

    while True:
        b1, b2 = exact(2)
        opcode = b1 & 0x0F
        length = b2 & 0x7F
        if length == 126:
            length = struct.unpack("!H", exact(2))[0]
        elif length == 127:
            length = struct.unpack("!Q", exact(8))[0]
        mask = exact(4) if (b2 & 0x80) else b""
        data = exact(length)
        if mask:
            data = bytes(b ^ mask[i & 3] for i, b in enumerate(data))
        if opcode == 0xA:  # Ignore Pong
            continue
        return json.loads(data.decode("utf-8"))


class MockHAWebSocketServer:
    def __init__(self, expected_token: str = "test-token") -> None:
        self.expected_token = expected_token
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self.sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self.sock.bind(("127.0.0.1", 0))
        self.sock.listen(4)
        self.port = self.sock.getsockname()[1]
        self._stop = False
        self._thread = threading.Thread(target=self._serve, daemon=True)
        self._thread.start()

    def _serve(self) -> None:
        while not self._stop:
            try:
                self.sock.settimeout(0.5)
                conn, _ = self.sock.accept()
            except TimeoutError:
                continue
            except OSError:
                break
            with conn:
                self._handle(conn)

    def _handle(self, conn: socket.socket) -> None:
        req = b""
        while b"\r\n\r\n" not in req:
            chunk = conn.recv(4096)
            if not chunk:
                return
            req += chunk
        headers = {}
        for line in req.decode("latin1").splitlines()[1:]:
            if ":" in line:
                k, v = line.split(":", 1)
                headers[k.strip().lower()] = v.strip()
        accept = base64.b64encode(
            hashlib.sha1((headers["sec-websocket-key"] + WS_GUID).encode("ascii")).digest()
        ).decode("ascii")
        conn.sendall(
            (
                "HTTP/1.1 101 Switching Protocols\r\n"
                "Upgrade: websocket\r\n"
                "Connection: Upgrade\r\n"
                f"Sec-WebSocket-Accept: {accept}\r\n\r\n"
            ).encode("ascii")
        )
        _send_server_frame(conn, json.dumps({"type": "auth_required"}).encode("utf-8"))
        auth = _recv_client_json(conn)
        if auth.get("access_token") != self.expected_token:
            _send_server_frame(conn, json.dumps({"type": "auth_invalid"}).encode("utf-8"))
            return
        _send_server_frame(conn, json.dumps({"type": "auth_ok"}).encode("utf-8"))

        while True:
            try:
                cmd = _recv_client_json(conn)
            except Exception:
                return
            # Emit a server ping before replying to verify pong handling
            _send_server_frame(conn, b"hi", opcode=0x9)
            if cmd.get("type") == "fail_me":
                reply = {"id": cmd["id"], "type": "result", "success": False, "error": {"code": "boom"}}
                _send_server_frame(conn, json.dumps(reply).encode("utf-8"))
            elif cmd.get("type") == "subscribe_events":
                reply = {"id": cmd["id"], "type": "result", "success": True, "result": None}
                _send_server_frame(conn, json.dumps(reply).encode("utf-8"))
                for seq in (1, 2):
                    ev = {"id": cmd["id"], "type": "event", "event": {"seq": seq}}
                    _send_server_frame(conn, json.dumps(ev).encode("utf-8"))
            else:
                reply = {"id": cmd["id"], "type": "result", "success": True, "result": {"echo": cmd.get("type")}}
                _send_server_frame(conn, json.dumps(reply).encode("utf-8"))

    def close(self) -> None:
        self._stop = True
        self.sock.close()


class TestHaWs(unittest.TestCase):
    def setUp(self) -> None:
        self.server = MockHAWebSocketServer()

    def tearDown(self) -> None:
        self.server.close()

    def _run(self, *args: str, token: str = "test-token", stdin_text: str | None = None) -> subprocess.CompletedProcess[str]:
        env = os.environ.copy()
        env["HA_WS_HOST"] = "127.0.0.1"
        env["HA_WS_PORT"] = str(self.server.port)
        env["SUPERVISOR_TOKEN"] = token
        return subprocess.run(
            [sys.executable, str(HA_WS_BIN), *args],
            env=env,
            input=stdin_text,
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
        )

    def test_single_command_success(self) -> None:
        res = self._run('{"type":"config/area_registry/list"}')
        self.assertEqual(res.returncode, 0, res.stderr)
        data = json.loads(res.stdout.strip())
        self.assertTrue(data["success"])
        self.assertEqual(data["result"]["echo"], "config/area_registry/list")

    def test_result_only_and_events_streaming(self) -> None:
        res_only = self._run("--result-only", '{"type":"config/area_registry/list"}')
        self.assertEqual(res_only.returncode, 0, res_only.stderr)
        self.assertEqual(json.loads(res_only.stdout.strip()), {"echo": "config/area_registry/list"})

        res_ev = self._run("--events", "2", '{"type":"subscribe_events"}')
        self.assertEqual(res_ev.returncode, 0, res_ev.stderr)
        lines = [json.loads(line) for line in res_ev.stdout.strip().splitlines()]
        self.assertEqual(len(lines), 3)
        self.assertEqual(lines[0]["type"], "result")
        self.assertEqual(lines[1]["event"]["seq"], 1)
        self.assertEqual(lines[2]["event"]["seq"], 2)

    def test_batch_keep_going(self) -> None:
        batch = json.dumps([{"type": "fail_me"}, {"type": "ping_ok"}])
        res = self._run("-", "--keep-going", stdin_text=batch)
        self.assertEqual(res.returncode, 1)
        lines = [json.loads(line) for line in res.stdout.strip().splitlines()]
        self.assertEqual(len(lines), 2)
        self.assertFalse(lines[0]["success"])
        self.assertTrue(lines[1]["success"])

    def test_auth_failure_exits_2(self) -> None:
        res = self._run('{"type":"config/area_registry/list"}', token="wrong")
        self.assertEqual(res.returncode, 2)


if __name__ == "__main__":
    unittest.main()
