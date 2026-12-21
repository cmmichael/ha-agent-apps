#!/usr/bin/env python3
"""Live Docker smoke test for the Home Agent container image."""

from __future__ import annotations

import json
import subprocess
import sys
import time
import urllib.request


def http_get(url: str, timeout: float = 5.0) -> tuple[int, str]:
    with urllib.request.urlopen(url, timeout=timeout) as resp:
        return resp.status, resp.read().decode("utf-8", errors="replace")


def wait_for_200(url: str, deadline: float) -> str:
    last_err = ""
    while time.monotonic() < deadline:
        try:
            code, body = http_get(url)
            if code == 200:
                return body
            last_err = f"HTTP {code}"
        except Exception as exc:
            last_err = str(exc)
        time.sleep(1.0)
    raise RuntimeError(f"Timed out waiting for 200 OK from {url} (last error: {last_err})")


def main(argv: list[str]) -> int:
    image = argv[1] if len(argv) > 1 else "ha-agent-apps/home-agent:dev"
    name = f"home-agent-smoke-{int(time.time())}"
    port = 18099

    cmd = [
        "docker",
        "run",
        "-d",
        "--rm",
        "--name",
        name,
        "-p",
        f"127.0.0.1:{port}:8099",
        image,
    ]
    subprocess.run(cmd, check=True)
    try:
        deadline = time.monotonic() + 60.0

        health_body = wait_for_200(f"http://127.0.0.1:{port}/healthz", deadline)
        assert health_body.strip() == "ok", f"Bad /healthz: {health_body!r}"

        root_body = wait_for_200(f"http://127.0.0.1:{port}/", deadline)
        assert "Home Agent" in root_body, "Switcher UI did not load at /"

        pi_body = wait_for_200(f"http://127.0.0.1:{port}/pi/", deadline)
        assert "<html" in pi_body.lower(), "PI WEB did not return HTML at /pi/"

        term_body = wait_for_200(f"http://127.0.0.1:{port}/terminal/", deadline)
        assert "<html" in term_body.lower(), "Terminal did not return HTML at /terminal/"

        status_raw = wait_for_200(f"http://127.0.0.1:{port}/api/status", deadline)
        status = json.loads(status_raw)
        assert status["versions"]["agy"] != "unavailable", f"agy missing: {status}"
        assert status["versions"]["pi"] != "unavailable", f"pi missing: {status}"
        assert status["harnesses"]["pi_web"]["sessiond"] == "running", f"pi-web-sessiond not running: {status}"
        assert status["harnesses"]["pi_web"]["server"] == "running", f"pi-web-server not running: {status}"
        assert status["harnesses"]["terminal"]["state"] == "running", f"ttyd not running: {status}"
        assert status["harnesses"]["antigravity"]["remote_control_state"] == "awaiting_login", status

        print("[OK] Docker smoke test passed:")
        print(json.dumps(status, indent=2))
        return 0
    except Exception:
        logs = subprocess.run(["docker", "logs", name], capture_output=True, text=True, check=False)
        print("=== CONTAINER STDOUT ===", file=sys.stderr)
        print(logs.stdout, file=sys.stderr)
        print("=== CONTAINER STDERR ===", file=sys.stderr)
        print(logs.stderr, file=sys.stderr)
        raise
    finally:
        subprocess.run(["docker", "stop", "-t", "10", name], capture_output=True, check=False)


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
