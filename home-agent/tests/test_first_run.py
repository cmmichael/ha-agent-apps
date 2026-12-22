"""Unit and integration tests for ha-first-run diagnostics, hooks, and first-run skill."""

from __future__ import annotations

import http.server
import json
import os
import pathlib
import subprocess
import sys
import tempfile
import threading
import unittest
from typing import Any

import yaml

ROOTFS = pathlib.Path(__file__).resolve().parents[1] / "rootfs"
FIRST_RUN_BIN = ROOTFS / "usr/local/bin/ha-first-run"
SKILL_MD = ROOTFS / "usr/local/share/home-agent/skills/first-run/SKILL.md"


class _MockEnvServers:
    """In-process mock Home Agent /api/status + Home Assistant Supervisor/Core API."""

    def __init__(self, expected_token: str) -> None:
        self.expected_token = expected_token
        self._srv: http.server.ThreadingHTTPServer | None = None
        self.port = 0

    def __enter__(self) -> _MockEnvServers:
        outer = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def _send_json(self, payload: Any, status: int = 200) -> None:
                body = json.dumps(payload).encode("utf-8")
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_GET(self) -> None:  # noqa: N802
                if self.path == "/api/status":
                    self._send_json({
                        "app_version": "0.1.0",
                        "versions": {"agy": "1.6.1", "pi": "1.11.0"},
                        "harnesses": {
                            "pi_web": {"enabled": True, "sessiond": "running", "server": "running"},
                            "antigravity": {"signed_in": False, "remote_control_enabled": False, "remote_control_state": "disabled"},
                            "terminal": {"state": "running", "persistence": True},
                        },
                        "browser": {"state": "not_installed", "slug": None, "endpoint": "", "version": ""},
                    })
                    return

                if self.headers.get("Authorization") != f"Bearer {outer.expected_token}":
                    self._send_json({"error": "unauthorized"}, status=401)
                    return

                if self.path == "/core/info":
                    self._send_json({"data": {"version": "2026.12.1", "version_latest": "2026.12.1", "update_available": False, "ssl": False}})
                elif self.path == "/core/api/config":
                    self._send_json({
                        "state": "RUNNING",
                        "safe_mode": False,
                        "components": ["automation", "sensor", "light", "cloud"],
                        "external_url": "https://ha.example.com",
                        "internal_url": "",
                    })
                elif self.path == "/supervisor/info":
                    self._send_json({"data": {"version": "2026.12.0", "healthy": False, "supported": True, "channel": "stable"}})
                elif self.path == "/host/info":
                    self._send_json({"data": {"operating_system": "Home Assistant OS 16.0", "chassis": "embedded", "disk_used": 12.4, "disk_free": 44.2}})
                elif self.path == "/resolution/info":
                    self._send_json({"data": {"issues": [{"type": "free_space", "context": "system", "reference": None}], "unhealthy": ["setup"], "unsupported": []}})
                elif self.path == "/addons":
                    self._send_json({"data": {"addons": [{"slug": "local_home-agent", "name": "Home Agent", "update_available": False}]}})
                elif self.path == "/core/api/states":
                    states = [
                        {"entity_id": "persistent_notification.invalid_config", "state": "notifying"},
                        {"entity_id": "automation.porch_lights", "state": "off"},
                        *[{"entity_id": f"sensor.offline_{i}", "state": "unavailable"} for i in range(12)],
                        {"entity_id": "light.kitchen", "state": "on"},
                    ]
                    self._send_json(states)
                elif self.path == "/core/logs":
                    log_text = (
                        "2026-12-21 10:00:00.000 ERROR (MainThread) [homeassistant.components.mqtt] Connection refused\n"
                        "2026-12-21 10:00:01.000 ERROR (MainThread) [homeassistant.components.mqtt] Retry failed\n"
                        "2026-12-21 10:00:02.000 WARNING (MainThread) [homeassistant.components.zha] Slow response\n"
                    ).encode("utf-8")
                    self.send_response(200)
                    self.send_header("Content-Type", "text/plain")
                    self.send_header("Content-Length", str(len(log_text)))
                    self.end_headers()
                    self.wfile.write(log_text)
                else:
                    self.send_response(404)
                    self.end_headers()

            def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
                return

        self._srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.port = int(self._srv.server_address[1])
        threading.Thread(target=self._srv.serve_forever, daemon=True).start()
        return self

    def __exit__(self, *_args: Any) -> None:
        if self._srv:
            self._srv.shutdown()
            self._srv.server_close()


class TestFirstRun(unittest.TestCase):
    def _run_cli(self, *args: str, env: dict[str, str] | None = None) -> subprocess.CompletedProcess[str]:
        run_env = os.environ.copy()
        if env:
            run_env.update(env)
        return subprocess.run(
            [sys.executable, str(FIRST_RUN_BIN), *args],
            capture_output=True,
            text=True,
            env=run_env,
            check=False,
        )

    def test_skill_frontmatter_is_valid_agent_skill(self) -> None:
        text = SKILL_MD.read_text(encoding="utf-8")
        self.assertTrue(text.startswith("---\n"))
        _, fm_raw, body = text.split("---\n", 2)
        fm = yaml.safe_load(fm_raw)
        self.assertEqual(fm["name"], "first-run")
        self.assertTrue(isinstance(fm["description"], str) and len(fm["description"]) > 30)
        self.assertIn("ha-first-run diag", body)
        self.assertIn("ha-first-run complete", body)

    def test_diag_collects_self_remote_hass_and_suggestions_without_leaking_secrets(self) -> None:
        secret_sup = "super-secret-first-run-sup-token-778899"
        secret_gem = "fake-gemini-key-should-never-appear-12345"
        with tempfile.TemporaryDirectory() as tmp, _MockEnvServers(secret_sup) as srv:
            marker = pathlib.Path(tmp) / "first-run-completed.json"
            env = {
                "HOME": tmp,
                "HOME_AGENT_FIRST_RUN_MARKER": str(marker),
                "HOME_AGENT_STATUS_API_URL": f"http://127.0.0.1:{srv.port}/api/status",
                "HA_SUPERVISOR_URL": f"http://127.0.0.1:{srv.port}",
                "SUPERVISOR_TOKEN": secret_sup,
                "GEMINI_API_KEY": secret_gem,
            }
            res = self._run_cli("diag", "--json", env=env)
            self.assertEqual(res.returncode, 0, res.stderr)
            self.assertNotIn(secret_sup, res.stdout)
            self.assertNotIn(secret_gem, res.stdout)

            data = json.loads(res.stdout)
            self.assertFalse(data["first_run_completed"])
            self.assertTrue(data["self"]["status_api_reachable"])
            self.assertTrue(data["home_assistant"]["supervisor_reachable"])
            self.assertEqual(data["home_assistant"]["core"]["version"], "2026.12.1")
            self.assertEqual(data["home_assistant"]["entities"]["unavailable_count"], 12)
            self.assertEqual(data["home_assistant"]["entities"]["active_persistent_notifications"], 1)
            self.assertEqual(data["home_assistant"]["logs"]["error_lines"], 2)
            self.assertIn("homeassistant.components.mqtt", data["home_assistant"]["logs"]["top_error_components"])

            titles = " | ".join(s["title"] for s in data["suggestions"])
            self.assertIn("resolution", titles.lower())
            self.assertIn("playwright browser", titles.lower())
            self.assertIn("unavailable", titles.lower())
            self.assertIn("notification", titles.lower())

    def test_session_start_hook_complete_and_reset_lifecycle(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            marker = pathlib.Path(tmp) / "first-run-completed.json"
            env = {"HOME_AGENT_FIRST_RUN_MARKER": str(marker)}

            # Before completion: injects one-time first-run systemMessage
            hook1 = self._run_cli("--agy-session-start", env=env)
            self.assertEqual(hook1.returncode, 0)
            payload1 = json.loads(hook1.stdout)
            self.assertIn("injectSteps", payload1)
            self.assertIn("first-run", payload1["injectSteps"][0]["systemMessage"]["systemMessage"])

            # Mark complete
            done = self._run_cli("complete", "--notes", "reviewed", env=env)
            self.assertEqual(done.returncode, 0)
            self.assertTrue(marker.is_file())

            # After completion: returns empty JSON object (no repeat nudge)
            hook2 = self._run_cli("--agy-session-start", env=env)
            self.assertEqual(hook2.returncode, 0)
            self.assertEqual(json.loads(hook2.stdout), {})

            # Reset restores first-run trigger
            rst = self._run_cli("reset", env=env)
            self.assertEqual(rst.returncode, 0)
            self.assertFalse(marker.is_file())
            hook3 = self._run_cli("--agy-session-start", env=env)
            self.assertIn("injectSteps", json.loads(hook3.stdout))


if __name__ == "__main__":
    unittest.main()
