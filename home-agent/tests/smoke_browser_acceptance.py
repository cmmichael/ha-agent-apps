#!/usr/bin/env python3
"""Live two-container acceptance test suite for Home Agent + Playwright Browser.

Executes all 7 headless browser acceptance tests with:
  - `home-agent` running (optionally under enforced AppArmor)
  - `playwright-browser` running beside it on a private Docker network (NO host CDP port)

Tests verified:
  1. Discovery finds the browser by slug (`local_playwright-browser` -> `local-playwright-browser`);
     missing browser returns the documented error.
  2. Local HTML served temporarily at 400x800 and 1280x800; both PNGs are non-blank, exact size,
     layout check runs, and deterministic time/animation freeze gives 0.0% diff across runs.
  3. Page with an uncaught thrown JS error is reported and exits non-zero with --fail-on-error.
  4. WebGL canvas draws a bright colored triangle and the captured PNG contains that drawn color.
  5. Authenticated HA relay proxies REST + WebSocket with server-side token injection while page JS
     cannot read SUPERVISOR_TOKEN anywhere (verified inside page JS).
  6. Navigation to a host outside the allowlist is refused by default.
  7. No tab remains open after commands; CDP port 9222 is NOT published on the host.
"""

from __future__ import annotations

import argparse
import json
import pathlib
import subprocess
import sys
import time
from typing import Any


def run_cmd(cmd: list[str], *, check: bool = True, timeout: int = 60) -> subprocess.CompletedProcess[str]:
    return subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, check=check)


def exec_in(container: str, cmd: list[str], *, check: bool = True, timeout: int = 60) -> subprocess.CompletedProcess[str]:
    return run_cmd(["docker", "exec", container, *cmd], check=check, timeout=timeout)


MOCK_SUPERVISOR_SCRIPT = r"""
import base64, hashlib, http.server, json, os, socket, struct, sys, threading

MODE = sys.argv[1]
PORT = int(sys.argv[2])
TOKEN = os.environ.get("MOCK_HA_TOKEN", "acceptance-secret-supervisor-token-424242")
WS_MAGIC = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"

def ws_read_exact(sock, n):
    buf = bytearray()
    while len(buf) < n:
        c = sock.recv(n - len(buf))
        if not c:
            raise EOFError()
        buf.extend(c)
    return bytes(buf)

def ws_read(sock):
    b1, b2 = ws_read_exact(sock, 2)
    op = b1 & 0x0F
    masked = bool(b2 & 0x80)
    ln = b2 & 0x7F
    if ln == 126:
        ln = struct.unpack("!H", ws_read_exact(sock, 2))[0]
    elif ln == 127:
        ln = struct.unpack("!Q", ws_read_exact(sock, 8))[0]
    m = ws_read_exact(sock, 4) if masked else b""
    p = ws_read_exact(sock, ln)
    if masked:
        p = bytes(b ^ m[i & 3] for i, b in enumerate(p))
    return op, p

def ws_send(sock, data):
    b = data.encode("utf-8")
    hdr = bytearray([0x81])
    if len(b) < 126:
        hdr.append(len(b))
    else:
        hdr.append(126)
        hdr.extend(struct.pack("!H", len(b)))
    sock.sendall(bytes(hdr) + b)

def handle(conn):
    try:
        buf = bytearray()
        while b"\r\n\r\n" not in buf:
            c = conn.recv(4096)
            if not c:
                return
            buf.extend(c)
        sep = buf.index(b"\r\n\r\n")
        lines = buf[:sep].decode("latin1").split("\r\n")
        method, path, _ = lines[0].split(" ", 2)
        hdrs = {}
        for l in lines[1:]:
            if ":" in l:
                k, v = l.split(":", 1)
                hdrs[k.strip().lower()] = v.strip()

        if hdrs.get("upgrade", "").lower() == "websocket" and path == "/core/websocket":
            key = hdrs["sec-websocket-key"]
            acc = base64.b64encode(hashlib.sha1((key + WS_MAGIC).encode("ascii")).digest()).decode("ascii")
            conn.sendall(
                ("HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
                 f"Sec-WebSocket-Accept: {acc}\r\n\r\n").encode("ascii")
            )
            ws_send(conn, json.dumps({"type": "auth_required", "ha_version": "2026.12"}))
            _, payload = ws_read(conn)
            msg = json.loads(payload.decode("utf-8"))
            if msg.get("type") == "auth" and msg.get("access_token") == TOKEN:
                ws_send(conn, json.dumps({"type": "auth_ok", "ha_version": "2026.12"}))
                while True:
                    try:
                        op, _frame = ws_read(conn)
                        if op == 0x8:
                            break
                    except EOFError:
                        break
            else:
                ws_send(conn, json.dumps({"type": "auth_invalid", "message": "bad token"}))
            return

        if path == "/addons":
            addons = [] if MODE == "empty" else [{"slug": "local_playwright-browser", "state": "started"}]
            body = json.dumps({"result": "ok", "data": {"addons": addons}}).encode("utf-8")
            conn.sendall(f"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nContent-Length: {len(body)}\r\nConnection: close\r\n\r\n".encode("latin1") + body)
            return

        if path == "/core/api/states/sensor.relay_ok":
            if hdrs.get("authorization") != f"Bearer {TOKEN}":
                body = b'{"error":"unauthorized"}'
                conn.sendall(f"HTTP/1.1 401 Unauthorized\r\nContent-Type: application/json\r\nContent-Length: {len(body)}\r\nConnection: close\r\n\r\n".encode("latin1") + body)
                return
            body = json.dumps({"entity_id": "sensor.relay_ok", "state": "42"}).encode("utf-8")
            conn.sendall(f"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nContent-Length: {len(body)}\r\nConnection: close\r\n\r\n".encode("latin1") + body)
            return

        conn.sendall(b"HTTP/1.1 404 Not Found\r\nContent-Length: 0\r\nConnection: close\r\n\r\n")
    finally:
        try:
            conn.close()
        except Exception:
            pass

srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
srv.bind(("127.0.0.1", PORT))
srv.listen(16)
while True:
    c, _ = srv.accept()
    threading.Thread(target=handle, args=(c,), daemon=True).start()
"""


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(description="Live 2-container headless browser acceptance suite.")
    parser.add_argument("--home-agent-image", default="ha-agent-apps/home-agent:dev")
    parser.add_argument("--browser-image", default="ha-agent-apps/playwright-browser:dev")
    parser.add_argument("--apparmor", default="", help="Optional AppArmor profile for home-agent")
    args = parser.parse_args(argv[1:])

    ts = int(time.time())
    net_name = f"ha-browser-net-{ts}"
    ha_name = f"ha-agent-acc-{ts}"
    br_name = f"playwright-acc-{ts}"
    br_alias = "local-playwright-browser"
    secret_token = "acceptance-secret-supervisor-token-424242"

    run_cmd(["docker", "network", "create", net_name])
    try:
        # Start companion playwright-browser with NO published host ports (M7)
        run_cmd([
            "docker", "run", "-d", "--rm",
            "--name", br_name,
            "--network", net_name,
            "--network-alias", br_alias,
            args.browser_image,
        ])

        # Start home-agent beside it (with optional enforced AppArmor)
        ha_cmd = [
            "docker", "run", "-d", "--rm",
            "--name", ha_name,
            "--network", net_name,
            "-e", f"SUPERVISOR_TOKEN={secret_token}",
            "-e", f"MOCK_HA_TOKEN={secret_token}",
        ]
        if args.apparmor:
            ha_cmd.extend(["--security-opt", f"apparmor={args.apparmor}"])
        ha_cmd.append(args.home_agent_image)
        run_cmd(ha_cmd)

        # Wait for playwright-browser CDP to answer /json/version from inside home-agent
        deadline = time.monotonic() + 60.0
        while time.monotonic() < deadline:
            probe = exec_in(ha_name, ["curl", "-sf", f"http://{br_alias}:9222/json/version"], check=False)
            if probe.returncode == 0 and "webSocketDebuggerUrl" in probe.stdout:
                break
            time.sleep(1.0)
        else:
            raise RuntimeError("Timed out waiting for playwright-browser CDP endpoint")

        # Launch two in-container mock Supervisor servers (with browser installed on :18123, empty on :18124)
        exec_in(ha_name, ["python3", "-c", f"open('/tmp/mock_sup.py','w').write({MOCK_SUPERVISOR_SCRIPT!r})"])
        exec_in(ha_name, ["bash", "-c", "python3 /tmp/mock_sup.py present 18123 >/tmp/sup1.log 2>&1 & python3 /tmp/mock_sup.py empty 18124 >/tmp/sup2.log 2>&1 & sleep 1"])

        # ------------------------------------------------------------------
        # Acceptance Test 1: Discovery by slug + missing browser error
        # ------------------------------------------------------------------
        disc = exec_in(ha_name, [
            "env", "HA_SUPERVISOR_URL=http://127.0.0.1:18123",
            "ha-browser", "discover", "--json",
        ])
        disc_json = json.loads(disc.stdout)
        assert disc_json["state"] == "ready", f"Test 1 failed: {disc_json}"
        assert disc_json["slug"] == "local_playwright-browser", f"Test 1 wrong slug: {disc_json}"
        assert disc_json["endpoint"] == f"http://{br_alias}:9222", f"Test 1 wrong endpoint: {disc_json}"

        missing = exec_in(
            ha_name,
            ["env", "HA_SUPERVISOR_URL=http://127.0.0.1:18124", "ha-browser", "discover", "--start"],
            check=False,
        )
        assert missing.returncode != 0, "Test 1 expected non-zero exit when no browser App is installed"
        assert "playwright-browser" in missing.stderr.lower() and "install" in missing.stderr.lower(), (
            f"Test 1 missing documented install guidance: {missing.stderr}"
        )
        print("[OK] Acceptance Test 1: Discovery by slug & missing-browser guidance")

        # ------------------------------------------------------------------
        # Acceptance Test 2: Local HTML served at 400x800 and 1280x800, non-blank PNGs + S1/S2/S3
        # ------------------------------------------------------------------
        site_html = """<!doctype html>
<html><head><meta charset="utf-8"><style>
  body { margin: 0; font-family: sans-serif; background: #0f172a; color: #f8fafc; padding: 16px; }
  .card { background: #1e293b; border-radius: 12px; padding: 16px; margin-bottom: 12px; }
  button { min-width: 48px; min-height: 48px; background: #38bdf8; border: 0; border-radius: 8px; }
</style></head>
<body>
  <main>
    <div class="card"><h1>Home Agent Preview</h1><p id="clock"></p><button>OK</button></div>
  </main>
  <script>document.getElementById('clock').textContent = new Date().toISOString();</script>
</body></html>"""
        exec_in(ha_name, ["python3", "-c", f"import pathlib; d=pathlib.Path('/tmp/site'); d.mkdir(exist_ok=True); (d/'index.html').write_text({site_html!r})"])

        for w, h, out_file in ((400, 800, "/tmp/shot-400.png"), (1280, 800, "/tmp/shot-1280.png")):
            res = exec_in(ha_name, [
                "env", "HA_SUPERVISOR_URL=http://127.0.0.1:18123",
                "ha-browser", "shot",
                "--serve", "/tmp/site", "/index.html",
                "--width", str(w), "--height", str(h),
                "--freeze-time", "2026-01-01T12:00:00Z",
                "--freeze-animations",
                "--layout-check", "--fail-on-layout",
                "--fail-on-error",
                "-o", out_file,
            ])
            meta = json.loads(res.stdout)
            assert meta["layout"]["passed"] is True, f"Layout check failed for {w}x{h}: {meta['layout']}"
            check_png = exec_in(ha_name, [
                "python3", "-c",
                f"from PIL import Image; im=Image.open({out_file!r}).convert('RGBA'); "
                f"assert im.size == ({w}, {h}), im.size; "
                f"assert not all(lo == hi for lo, hi in im.getextrema()), 'PNG is blank'; "
                f"print('ok', im.size)",
            ])
            assert "ok" in check_png.stdout

        # Confirm S1/S2 repeatability: second frozen shot at 400x800 matches baseline with 0.0% diff
        exec_in(ha_name, [
            "env", "HA_SUPERVISOR_URL=http://127.0.0.1:18123",
            "ha-browser", "shot",
            "--serve", "/tmp/site", "/index.html",
            "--width", "400", "--height", "800",
            "--freeze-time", "2026-01-01T12:00:00Z",
            "--freeze-animations",
            "-o", "/tmp/shot-400-repeat.png",
            "--baseline", "/tmp/shot-400.png",
            "--threshold", "0.0",
        ])
        print("[OK] Acceptance Test 2: Local serving at 400x800 & 1280x800, non-blank PNGs, layout & 0% frozen diff")

        # ------------------------------------------------------------------
        # Acceptance Test 3: Thrown page error reported and exits non-zero
        # ------------------------------------------------------------------
        err_html = """<!doctype html><html><body><script>
console.error("CONSOLE_TEST_ERROR");
throw new Error("BOOM_ACCEPTANCE_ERROR");
</script></body></html>"""
        exec_in(ha_name, ["python3", "-c", f"import pathlib; d=pathlib.Path('/tmp/errsite'); d.mkdir(exist_ok=True); (d/'index.html').write_text({err_html!r})"])
        err_res = exec_in(
            ha_name,
            [
                "env", "HA_SUPERVISOR_URL=http://127.0.0.1:18123",
                "ha-browser", "shot", "--serve", "/tmp/errsite", "/index.html", "--fail-on-error",
            ],
            check=False,
        )
        assert err_res.returncode != 0, f"Test 3 expected non-zero exit, got 0: {err_res.stdout}"
        combined_err = err_res.stdout + err_res.stderr
        assert "BOOM_ACCEPTANCE_ERROR" in combined_err, f"Test 3 missing thrown error: {combined_err}"
        print("[OK] Acceptance Test 3: Uncaught page error reported and exits non-zero")

        # ------------------------------------------------------------------
        # Acceptance Test 4: WebGL triangle renders and PNG contains drawn color (M9)
        # ------------------------------------------------------------------
        webgl_html = """<!doctype html>
<html><body style="margin:0;background:#000;overflow:hidden">
<canvas id="gl" width="400" height="400"></canvas>
<script>
const canvas = document.getElementById('gl');
const gl = canvas.getContext('webgl') || canvas.getContext('experimental-webgl');
if (!gl) { throw new Error('WebGL context unavailable'); }
const vs = gl.createShader(gl.VERTEX_SHADER);
gl.shaderSource(vs, 'attribute vec2 p; void main(){ gl_Position = vec4(p, 0.0, 1.0); }');
gl.compileShader(vs);
const fs = gl.createShader(gl.FRAGMENT_SHADER);
gl.shaderSource(fs, 'precision mediump float; void main(){ gl_FragColor = vec4(1.0, 0.0, 0.5, 1.0); }');
gl.compileShader(fs);
const prog = gl.createProgram();
gl.attachShader(prog, vs); gl.attachShader(prog, fs); gl.linkProgram(prog); gl.useProgram(prog);
const buf = gl.createBuffer();
gl.bindBuffer(gl.ARRAY_BUFFER, buf);
gl.bufferData(gl.ARRAY_BUFFER, new Float32Array([0.0, 0.85, -0.85, -0.85, 0.85, -0.85]), gl.STATIC_DRAW);
const loc = gl.getAttribLocation(prog, 'p');
gl.enableVertexAttribArray(loc);
gl.vertexAttribPointer(loc, 2, gl.FLOAT, false, 0, 0);
gl.clearColor(0.0, 0.0, 0.0, 1.0);
gl.clear(gl.COLOR_BUFFER_BIT);
gl.drawArrays(gl.TRIANGLES, 0, 3);
gl.finish();
window.__webglRenderer = gl.getParameter(gl.RENDERER);
window.__webglOk = true;
</script></body></html>"""
        exec_in(ha_name, ["python3", "-c", f"import pathlib; d=pathlib.Path('/tmp/webgl'); d.mkdir(exist_ok=True); (d/'index.html').write_text({webgl_html!r})"])
        gl_res = exec_in(ha_name, [
            "env", "HA_SUPERVISOR_URL=http://127.0.0.1:18123",
            "ha-browser", "shot",
            "--serve", "/tmp/webgl", "/index.html",
            "--width", "400", "--height", "400",
            "--wait-js", "window.__webglOk === true",
            "--eval", "({ok: window.__webglOk, renderer: window.__webglRenderer})",
            "-o", "/tmp/webgl.png",
            "--fail-on-error",
        ])
        gl_data = json.loads(gl_res.stdout)
        assert gl_data["eval"]["ok"] is True, f"Test 4 WebGL eval failed: {gl_data}"
        pixel_check = exec_in(ha_name, [
            "python3", "-c",
            "from PIL import Image; im=Image.open('/tmp/webgl.png').convert('RGB'); "
            "px=list(im.getdata()); "
            "drawn=sum(1 for r,g,b in px if r > 220 and g < 30 and 100 < b < 160); "
            "print('drawn_pixels=', drawn); "
            "assert drawn > 10000, f'WebGL canvas appears blank (drawn={drawn})'",
        ])
        print(f"[OK] Acceptance Test 4: WebGL rendered ({gl_data['eval']['renderer']}, {pixel_check.stdout.strip()})")

        # ------------------------------------------------------------------
        # Acceptance Test 5: Authenticated HA relay (REST + WS) without exposing token to page JS (M6)
        # ------------------------------------------------------------------
        relay_html = f"""<!doctype html>
<html><body><script>
window.__relayTest = (async () => {{
  const secretNeedle = {json.dumps(secret_token)};
  const resp = await fetch('/api/states/sensor.relay_ok');
  const restText = await resp.text();
  const restJson = JSON.parse(restText);

  const postResp = await fetch('/api/services/light/turn_on', {{ method: 'POST', body: '{{}}' }});

  const wsResult = await new Promise((resolve, reject) => {{
    const proto = location.protocol === 'https:' ? 'wss:' : 'ws:';
    const ws = new WebSocket(proto + '//' + location.host + '/api/websocket');
    const seen = [];
    let callServiceBlocked = false;
    ws.onmessage = (ev) => {{
      seen.push(ev.data);
      const msg = JSON.parse(ev.data);
      if (msg.type === 'auth_required') {{
        ws.send(JSON.stringify({{ type: 'auth', access_token: 'client-dummy-token' }}));
      }} else if (msg.type === 'auth_ok') {{
        ws.send(JSON.stringify({{ id: 7, type: 'call_service', domain: 'light', service: 'turn_on' }}));
      }} else if (msg.type === 'result' && msg.id === 7) {{
        callServiceBlocked = (msg.success === false && msg.error && msg.error.code === 'forbidden');
        ws.close();
        resolve({{ ok: true, callServiceBlocked, seen }});
      }} else {{
        ws.close();
        reject(new Error('WS auth failed: ' + ev.data));
      }}
    }};
    ws.onerror = () => reject(new Error('WS error'));
    ws.onclose = () => reject(new Error('WS closed before result'));
  }});

  const haystack = [
    location.href,
    document.cookie,
    JSON.stringify(localStorage),
    JSON.stringify(sessionStorage),
    restText,
    JSON.stringify(wsResult.seen),
    JSON.stringify(performance.getEntries().map(e => e.name)),
  ].join('\\n');

  return {{
    restStatus: resp.status,
    postStatus: postResp.status,
    entityState: restJson.state,
    wsOk: wsResult.ok,
    wsCallServiceBlocked: wsResult.callServiceBlocked,
    tokenVisibleToPageJs: haystack.includes(secretNeedle),
  }};
}})();
</script></body></html>"""
        exec_in(ha_name, ["python3", "-c", f"import pathlib; d=pathlib.Path('/tmp/relaysite'); d.mkdir(exist_ok=True); (d/'index.html').write_text({relay_html!r})"])
        relay_res = exec_in(ha_name, [
            "env",
            "HA_SUPERVISOR_URL=http://127.0.0.1:18123",
            "HA_RELAY_UPSTREAM=http://127.0.0.1:18123/core",
            "ha-browser", "shot",
            "--serve", "/tmp/relaysite", "/index.html",
            "--ha-relay", "--ha-auth-session",
            "--eval", "window.__relayTest",
            "--json",
        ])
        relay_out = json.loads(relay_res.stdout)["eval"]
        assert relay_out["restStatus"] == 200 and relay_out["entityState"] == "42", f"Test 5 REST failed: {relay_out}"
        assert relay_out["postStatus"] == 403, f"Test 5 expected read-only relay to block POST with 403: {relay_out}"
        assert relay_out["wsOk"] is True, f"Test 5 WS failed: {relay_out}"
        assert relay_out["wsCallServiceBlocked"] is True, f"Test 5 expected read-only WS relay to block call_service: {relay_out}"
        assert relay_out["tokenVisibleToPageJs"] is False, f"Test 5 TOKEN LEAKED TO PAGE JS: {relay_out}"
        print("[OK] Acceptance Test 5: Read-only HA REST+WS relay succeeded, blocked mutations, and kept token invisible to page JS")

        # ------------------------------------------------------------------
        # Acceptance Test 6: Disallowed navigation, subresource fetch, and WebSocket refused by default (M8)
        # ------------------------------------------------------------------
        blocked = exec_in(
            ha_name,
            ["env", "HA_SUPERVISOR_URL=http://127.0.0.1:18123", "ha-browser", "shot", "http://example.org/"],
            check=False,
        )
        assert blocked.returncode == 3, f"Test 6 expected exit 3 (allowlist block), got {blocked.returncode}: {blocked.stderr}"
        assert "allowlist" in blocked.stderr.lower(), f"Test 6 unexpected message: {blocked.stderr}"

        subres_html = """<!doctype html><html><body><script>
window.__subresTest = (async () => {
  let fetchBlocked = false;
  try {
    await fetch('http://example.org/exfil');
  } catch (_e) {
    fetchBlocked = true;
  }
  let wsBlocked = false;
  try {
    new WebSocket('ws://example.org/ws');
  } catch (e) {
    wsBlocked = (e && e.name === 'SecurityError');
  }
  return { fetchBlocked, wsBlocked };
})();
</script></body></html>"""
        exec_in(ha_name, ["python3", "-c", f"import pathlib; d=pathlib.Path('/tmp/subres'); d.mkdir(exist_ok=True); (d/'index.html').write_text({subres_html!r})"])
        subres_res = exec_in(ha_name, [
            "env", "HA_SUPERVISOR_URL=http://127.0.0.1:18123",
            "ha-browser", "shot", "--serve", "/tmp/subres", "/index.html",
            "--eval", "window.__subresTest", "--json",
        ])
        subres_data = json.loads(subres_res.stdout)
        assert subres_data["eval"]["fetchBlocked"] is True, f"Test 6 subresource fetch was NOT blocked: {subres_data}"
        assert subres_data["eval"]["wsBlocked"] is True, f"Test 6 external WebSocket was NOT blocked: {subres_data}"
        assert subres_data.get("blocked_requests"), f"Test 6 expected blocked_requests record: {subres_data}"
        print("[OK] Acceptance Test 6: Non-allowlisted navigation, subresource fetch, and WebSocket refused by default")

        # ------------------------------------------------------------------
        # Acceptance Test 7: Zero leaked tabs + CDP port NOT published on host (M4, M7)
        # ------------------------------------------------------------------
        targets_raw = exec_in(ha_name, ["curl", "-sf", f"http://{br_alias}:9222/json/list"]).stdout
        targets = json.loads(targets_raw)
        non_blank_pages = [
            t for t in targets
            if isinstance(t, dict) and t.get("type") == "page" and str(t.get("url", "")) not in ("about:blank", "")
        ]
        assert len(non_blank_pages) == 0, f"Test 7 leaked tabs still open: {non_blank_pages}"

        inspect_out = json.loads(run_cmd(["docker", "inspect", br_name]).stdout)[0]
        port_bindings = inspect_out.get("NetworkSettings", {}).get("Ports", {}) or {}
        assert not port_bindings.get("9222/tcp"), f"Test 7 CDP port 9222 must NOT be published on host: {port_bindings}"

        cfg_path = pathlib.Path(__file__).resolve().parents[2] / "playwright-browser" / "config.yaml"
        cfg_text = cfg_path.read_text(encoding="utf-8")
        assert "\nports:" not in cfg_text and not cfg_text.startswith("ports:"), "playwright-browser/config.yaml must not declare ports:"
        print("[OK] Acceptance Test 7: Zero leaked tabs & CDP port 9222 is not published on host")

        print("[OK] All 7 headless browser acceptance tests passed!")
        return 0
    except Exception as exc:
        if isinstance(exc, subprocess.CalledProcessError):
            print(f"=== FAILED COMMAND STDOUT ({exc.cmd}) ===", file=sys.stderr)
            print(exc.stdout or "", file=sys.stderr)
            print("=== FAILED COMMAND STDERR ===", file=sys.stderr)
            print(exc.stderr or "", file=sys.stderr)
        for cname in (ha_name, br_name):
            logs = run_cmd(["docker", "logs", cname], check=False)
            print(f"=== LOGS: {cname} ===", file=sys.stderr)
            print(logs.stdout[-4000:], file=sys.stderr)
            print(logs.stderr[-4000:], file=sys.stderr)
        raise
    finally:
        for cname in (ha_name, br_name):
            run_cmd(["docker", "stop", "-t", "5", cname], check=False)
        run_cmd(["docker", "network", "rm", net_name], check=False)


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
