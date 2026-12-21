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
        deadline = time.monotonic() + 45.0
        last_err = ""
        while time.monotonic() < deadline:
            try:
                code, body = http_get(f"http://127.0.0.1:{port}/api/status")
                if code == 200:
                    status = json.loads(body)
                    pi_state = status["harnesses"]["pi_web"]
                    term_state = status["harnesses"]["terminal"]["state"]
                    if pi_state["server"] == "running" and pi_state["sessiond"] == "running" and term_state == "running":
                        break
                    last_err = f"waiting for services: {status}"
            except Exception as exc:
                last_err = str(exc)
            time.sleep(1.0)
        else:
            logs = subprocess.run(["docker", "logs", name], capture_output=True, text=True, check=False).stdout
            raise RuntimeError(f"Container did not become ready ({last_err})\n--- LOGS ---\n{logs}")

        health_code, health_body = http_get(f"http://127.0.0.1:{port}/healthz")
        assert health_code == 200 and health_body.strip() == "ok", f"Bad /healthz: {health_code} {health_body}"

        root_code, root_body = http_get(f"http://127.0.0.1:{port}/")
        assert root_code == 200 and "Home Agent" in root_body, "Switcher UI did not load at /"

        pi_code, pi_body = http_get(f"http://127.0.0.1:{port}/pi/")
        assert pi_code == 200 and "<html" in pi_body.lower(), f"PI WEB failed at /pi/: {pi_code}"

        term_code, term_body = http_get(f"http://127.0.0.1:{port}/terminal/")
        assert term_code == 200 and "<html" in term_body.lower(), f"Terminal failed at /terminal/: {term_code}"

        _, status_raw = http_get(f"http://127.0.0.1:{port}/api/status")
        status = json.loads(status_raw)
        assert status["versions"]["agy"] != "unavailable", f"agy missing: {status}"
        assert status["versions"]["pi"] != "unavailable", f"pi missing: {status}"
        assert status["harnesses"]["antigravity"]["remote_control_state"] == "awaiting_login", status

        print("[OK] Docker smoke test passed:")
        print(json.dumps(status, indent=2))
        return 0
    finally:
        subprocess.run(["docker", "stop", "-t", "10", name], capture_output=True, check=False)


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
