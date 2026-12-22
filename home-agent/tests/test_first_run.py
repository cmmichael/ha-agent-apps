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
    """In-process mock Home Agent /api/status + /api/reset + Home Assistant Supervisor/Core API."""

    def __init__(
        self,
        expected_token: str,
        *,
        agy_status: dict[str, Any] | None = None,
        resolution_issues: list[dict[str, Any]] | None = None,
        backups: list[dict[str, Any]] | None = None,
        reset_response: tuple[int, dict[str, Any]] | None = None,
    ) -> None:
        self.expected_token = expected_token
        self.agy_status = agy_status or {
            "signed_in": False,
            "remote_control_enabled": False,
            "remote_control_state": "disabled",
            "permission_preset": "request-review",
        }
        self.resolution_issues = (
            resolution_issues
            if resolution_issues is not None
            else [{"type": "free_space", "context": "system", "reference": None}]
        )
        self.backups = backups if backups is not None else []
        self.reset_response = reset_response or (200, {"ok": True, "reset": True, "full_purge": True})
        self.reset_requests: list[dict[str, Any]] = []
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

            def do_POST(self) -> None:  # noqa: N802
                if self.path == "/api/reset":
                    clen = int(self.headers.get("Content-Length", "0") or "0")
                    raw = self.rfile.read(clen) if clen > 0 else b"{}"
                    outer.reset_requests.append(json.loads(raw.decode("utf-8")))
                    code, payload = outer.reset_response
                    self._send_json(payload, status=code)
                    return
                self.send_response(404)
                self.end_headers()

            def do_GET(self) -> None:  # noqa: N802
                if self.path == "/api/status":
                    self._send_json({
                        "app_version": "0.1.5",
                        "versions": {"agy": "1.6.1", "pi": "1.11.0"},
                        "harnesses": {
                            "pi_web": {"enabled": True, "sessiond": "running", "server": "running"},
                            "antigravity": dict(outer.agy_status),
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
                    self._send_json({"data": {"issues": outer.resolution_issues, "unhealthy": ["setup"], "unsupported": []}})
                elif self.path == "/backups":
                    self._send_json({"data": {"backups": outer.backups}})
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

    def _load_first_run_module(self) -> Any:
        import importlib.machinery
        import importlib.util

        loader = importlib.machinery.SourceFileLoader("ha_first_run_mod", str(FIRST_RUN_BIN))
        spec = importlib.util.spec_from_loader(loader.name, loader)
        assert spec is not None
        mod = importlib.util.module_from_spec(spec)
        loader.exec_module(mod)
        return mod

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
            env = {"HOME_AGENT_FIRST_RUN_MARKER": str(marker), "HOME_AGENT_DATA_DIR": str(pathlib.Path(tmp) / "data")}

            # Before completion: injects one-time non-intrusive first-run systemMessage
            hook1 = self._run_cli("--agy-session-start", env=env)
            self.assertEqual(hook1.returncode, 0)
            payload1 = json.loads(hook1.stdout)
            self.assertIn("injectSteps", payload1)
            msg1 = payload1["injectSteps"][0]["systemMessage"]["systemMessage"]
            self.assertIn("first-run", msg1)
            self.assertIn("Answer the user's actual request first", msg1)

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

    def test_diag_honors_live_ui_remote_control_and_permission_preset(self) -> None:
        secret_sup = "sup-token-live-ui-rc-123"
        live_agy = {
            "signed_in": True,
            "remote_control_enabled": True,
            "remote_control_state": "running",
            "permission_preset": "turbo",
        }
        with tempfile.TemporaryDirectory() as tmp, _MockEnvServers(secret_sup, agy_status=live_agy) as srv:
            tmp_path = pathlib.Path(tmp)
            opts_path = tmp_path / "options.json"
            opts_path.write_text(
                json.dumps({
                    "working_directory": str(tmp_path / "ha"),
                    "enable_agy_remote_control": False,
                    "agy_permission_preset": "request-review",
                }),
                encoding="utf-8",
            )
            env = {
                "HOME": tmp,
                "HOME_AGENT_DATA_DIR": str(tmp_path / "data"),
                "HOME_AGENT_OPTIONS_PATH": str(opts_path),
                "HOME_AGENT_FIRST_RUN_MARKER": str(tmp_path / "marker.json"),
                "HOME_AGENT_STATUS_API_URL": f"http://127.0.0.1:{srv.port}/api/status",
                "HA_SUPERVISOR_URL": f"http://127.0.0.1:{srv.port}",
                "SUPERVISOR_TOKEN": secret_sup,
                "GEMINI_API_KEY": "",
            }
            res = self._run_cli("diag", "--json", env=env)
            self.assertEqual(res.returncode, 0, res.stderr)
            data = json.loads(res.stdout)

            agy_self = data["self"]["harnesses"]["agy"]
            self.assertTrue(agy_self["remote_control_enabled"])
            self.assertEqual(agy_self["remote_control_state"], "running")
            self.assertEqual(agy_self["permission_preset"], "turbo")

            agy_remote = data["remote_setup"]["antigravity_remote_control"]
            self.assertTrue(agy_remote["enabled"])
            self.assertTrue(agy_remote["signed_in"])
            self.assertEqual(agy_remote["permission_preset"], "turbo")
            self.assertIn("Ready", agy_remote["next_step"])

            suggestions = data["suggestions"]
            self.assertFalse(any("Set up Antigravity Remote Control" in s["title"] for s in suggestions))
            pi_sugs = [s for s in suggestions if "Pi / PI WEB" in s["title"]]
            self.assertEqual(len(pi_sugs), 1)
            self.assertEqual(pi_sugs[0]["priority"], "low")

    def test_diag_falls_back_to_persisted_runtime_state_files(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = pathlib.Path(tmp)
            data_dir = tmp_path / "data"
            state_dir = data_dir / "state"
            state_dir.mkdir(parents=True)
            (state_dir / "agy-remote-control.json").write_text(json.dumps({"enabled": True}), encoding="utf-8")
            (state_dir / "agy-permission-preset.json").write_text(
                json.dumps({"preset": "auto", "base_option": "request-review"}),
                encoding="utf-8",
            )
            opts_path = tmp_path / "options.json"
            opts_path.write_text(
                json.dumps({
                    "working_directory": str(tmp_path / "ha"),
                    "enable_agy_remote_control": False,
                    "agy_permission_preset": "request-review",
                }),
                encoding="utf-8",
            )
            env = {
                "HOME": tmp,
                "HOME_AGENT_DATA_DIR": str(data_dir),
                "HOME_AGENT_OPTIONS_PATH": str(opts_path),
                "HOME_AGENT_FIRST_RUN_MARKER": str(tmp_path / "marker.json"),
                "HOME_AGENT_STATUS_API_URL": "http://127.0.0.1:1/api/status",
                "SUPERVISOR_TOKEN": "",
            }
            res = self._run_cli("diag", "--section", "self", "--json", env=env)
            self.assertEqual(res.returncode, 0, res.stderr)
            data = json.loads(res.stdout)
            self.assertFalse(data["self"]["status_api_reachable"])
            self.assertTrue(data["self"]["harnesses"]["agy"]["remote_control_enabled"])
            self.assertEqual(data["self"]["harnesses"]["agy"]["permission_preset"], "auto")

    def test_diag_detects_tracked_sensitive_files_and_summarizes_backups_safely(self) -> None:
        secret_sup = "sup-token-backup-git-456"
        fake_backups = [
            {
                "slug": "deadbeef01",
                "name": "Private Backup Name Should Never Leak",
                "type": "partial",
                "date": "2026-12-21T12:00:00+00:00",
                "locations": ["nas_private_share"],
            },
            {
                "slug": "deadbeef02",
                "name": "Old Full Backup Should Never Leak",
                "type": "full",
                "date": "2026-09-15T02:00:00+00:00",
                "locations": [None],
            },
        ]
        issues = [{"type": "no_current_backup", "context": "system", "reference": None}]

        with tempfile.TemporaryDirectory() as tmp, _MockEnvServers(
            secret_sup, resolution_issues=issues, backups=fake_backups
        ) as srv:
            tmp_path = pathlib.Path(tmp)
            repo_dir = tmp_path / "ha"
            repo_dir.mkdir()
            subprocess.run(["git", "-C", str(repo_dir), "init", "-q"], check=True)
            subprocess.run(["git", "-C", str(repo_dir), "config", "user.email", "test@example.com"], check=True)
            subprocess.run(["git", "-C", str(repo_dir), "config", "user.name", "Test User"], check=True)
            (repo_dir / "secrets.yaml").write_text("demo_key: synthetic-never-print-value\n", encoding="utf-8")
            subprocess.run(["git", "-C", str(repo_dir), "add", "secrets.yaml"], check=True)
            subprocess.run(["git", "-C", str(repo_dir), "commit", "-q", "-m", "initial"], check=True)

            opts_path = tmp_path / "options.json"
            opts_path.write_text(json.dumps({"working_directory": str(repo_dir)}), encoding="utf-8")

            env = {
                "HOME": tmp,
                "HOME_AGENT_DATA_DIR": str(tmp_path / "data"),
                "HOME_AGENT_OPTIONS_PATH": str(opts_path),
                "HOME_AGENT_FIRST_RUN_MARKER": str(tmp_path / "marker.json"),
                "HOME_AGENT_STATUS_API_URL": f"http://127.0.0.1:{srv.port}/api/status",
                "HA_SUPERVISOR_URL": f"http://127.0.0.1:{srv.port}",
                "SUPERVISOR_TOKEN": secret_sup,
            }
            res = self._run_cli("diag", "--json", env=env)
            self.assertEqual(res.returncode, 0, res.stderr)
            self.assertNotIn("Private Backup Name Should Never Leak", res.stdout)
            self.assertNotIn("nas_private_share", res.stdout)
            self.assertNotIn("deadbeef01", res.stdout)
            self.assertNotIn("synthetic-never-print-value", res.stdout)

            data = json.loads(res.stdout)
            self.assertTrue(data["self"]["workspace"]["git"]["tracks_sensitive_files"])
            self.assertEqual(data["home_assistant"]["backups"]["total"], 2)
            self.assertEqual(data["home_assistant"]["backups"]["full_count"], 1)
            self.assertEqual(data["home_assistant"]["backups"]["partial_count"], 1)
            self.assertEqual(data["home_assistant"]["backups"]["latest_partial_date"], "2026-12-21T12:00:00+00:00")

            git_sugs = [s for s in data["suggestions"] if "ha-git-guard" in s["title"]]
            self.assertEqual(len(git_sugs), 1)
            self.assertEqual(git_sugs[0]["priority"], "low")
            self.assertIn("secret-tracking", git_sugs[0]["title"].lower())

            res_sugs = [s for s in data["suggestions"] if "resolution" in s["title"].lower()]
            self.assertEqual(len(res_sugs), 1)
            self.assertIn("partial backup", res_sugs[0]["detail"].lower())

    def test_seed_agy_enforces_no_tools_parses_pretty_json_and_resets(self) -> None:
        import io
        from contextlib import redirect_stdout
        from unittest import mock

        mod = self._load_first_run_module()
        secret_sup = "sup-token-seed-never-leak-789"
        conv_uuid = "11111111-2222-3333-4444-555555555555"

        with tempfile.TemporaryDirectory() as tmp, _MockEnvServers(secret_sup) as srv:
            tmp_path = pathlib.Path(tmp)
            opts_path = tmp_path / "options.json"
            # Even with turbo preset configured, seed-agy MUST enforce strict no-tools settings on CLI
            opts_path.write_text(
                json.dumps({
                    "working_directory": str(tmp_path / "ha"),
                    "agy_permission_preset": "turbo",
                }),
                encoding="utf-8",
            )
            env_overrides = {
                "HOME": tmp,
                "HOME_AGENT_DATA_DIR": str(tmp_path / "data"),
                "HOME_AGENT_OPTIONS_PATH": str(opts_path),
                "HOME_AGENT_STATUS_API_URL": f"http://127.0.0.1:{srv.port}/api/status",
                "HA_SUPERVISOR_URL": f"http://127.0.0.1:{srv.port}",
                "SUPERVISOR_TOKEN": secret_sup,
            }

            popen_calls: list[dict[str, Any]] = []
            run_calls: list[list[str]] = []

            def fake_run(cmd: list[str], **_kwargs: Any) -> subprocess.CompletedProcess[str]:
                run_calls.append(list(cmd))
                if cmd[:3] == ["agy", "conversations", "list"]:
                    return subprocess.CompletedProcess(cmd, 0, "No saved conversations found.\n", "")
                if cmd[:4] == ["agy", "conversations", "clean", "-y"]:
                    return subprocess.CompletedProcess(cmd, 0, "Deleted 1 conversation\n", "")
                return subprocess.CompletedProcess(cmd, 0, "", "")

            class FakePopen:
                def __init__(self, cmd: list[str], **kwargs: Any) -> None:
                    self.cmd = list(cmd)
                    self.pid = 999999
                    self.returncode = 0
                    popen_calls.append({"cmd": list(cmd), "env": dict(kwargs.get("env") or {}), "start_new_session": kwargs.get("start_new_session")})

                def communicate(self, timeout: float | None = None) -> tuple[str, str]:
                    # Pretty-printed multi-line JSON output (Opus #7)
                    pretty = json.dumps(
                        {
                            "conversation_id": conv_uuid,
                            "status": "SUCCESS",
                            "response": "Welcome to Home Agent! Everything looks healthy.",
                        },
                        indent=2,
                    )
                    return pretty + "\n", ""

                def poll(self) -> int:
                    return self.returncode

            with mock.patch.dict(os.environ, env_overrides, clear=False), mock.patch.object(
                mod.subprocess, "run", side_effect=fake_run
            ), mock.patch.object(mod.subprocess, "Popen", side_effect=FakePopen):
                # Hook stays quiet while seeding env is set
                with mock.patch.dict(os.environ, {"HOME_AGENT_SEEDING_WELCOME": "1"}):
                    buf = io.StringIO()
                    with redirect_stdout(buf):
                        self.assertEqual(mod.run_agy_session_start(), 0)
                    self.assertEqual(json.loads(buf.getvalue()), {})

                buf = io.StringIO()
                with redirect_stdout(buf):
                    rc = mod.main(["seed-agy", "--timeout", "30"])
                self.assertEqual(rc, 0, buf.getvalue())
                seeded = json.loads(buf.getvalue())
                self.assertTrue(seeded["seeded"])
                self.assertEqual(seeded["conversation_id"], conv_uuid)

                # Assert CLI enforces plan mode, disabled slash commands, and strict deny-all settings even under turbo
                self.assertEqual(len(popen_calls), 1)
                cmd_args = popen_calls[0]["cmd"]
                self.assertTrue(popen_calls[0]["start_new_session"])
                self.assertEqual(popen_calls[0]["env"].get("HOME_AGENT_SEEDING_WELCOME"), "1")
                self.assertIn("--mode", cmd_args)
                self.assertEqual(cmd_args[cmd_args.index("--mode") + 1], "plan")
                self.assertIn("--disable-slash-commands", cmd_args)
                self.assertIn("--settings", cmd_args)
                settings_override = json.loads(cmd_args[cmd_args.index("--settings") + 1])
                self.assertEqual(settings_override["toolPermission"], "strict")
                for denied in ("command(*)", "write_file(*)", "read_file(*)", "read_url(*)", "execute_url(*)", "mcp(*)"):
                    self.assertIn(denied, settings_override["permissions"]["deny"])
                prompt_text = cmd_args[cmd_args.index("-p") + 1]
                self.assertNotIn(secret_sup, prompt_text)

                # Hook stays quiet after welcome thread is seeded
                buf = io.StringIO()
                with redirect_stdout(buf):
                    self.assertEqual(mod.run_agy_session_start(), 0)
                self.assertEqual(json.loads(buf.getvalue()), {})

                # Second seed is skipped idempotently
                buf = io.StringIO()
                with redirect_stdout(buf):
                    rc2 = mod.main(["seed-agy"])
                self.assertEqual(rc2, 0)
                self.assertEqual(json.loads(buf.getvalue())["skipped"], "already_seeded")

                # Reset removes welcome marker and cleans the seeded conversation
                buf = io.StringIO()
                with redirect_stdout(buf):
                    rc_rst = mod.main(["reset"])
                self.assertEqual(rc_rst, 0)
                rst_data = json.loads(buf.getvalue())
                self.assertEqual(rst_data["deleted_welcome_conversation"], conv_uuid)
                self.assertFalse((tmp_path / "data/state/agy-welcome-seeded.json").exists())

    def test_seed_agy_rejects_non_success_or_empty_envelope_and_caps_failed_attempts(self) -> None:
        import io
        from contextlib import redirect_stdout
        from unittest import mock

        mod = self._load_first_run_module()
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = pathlib.Path(tmp)
            opts_path = tmp_path / "options.json"
            opts_path.write_text(json.dumps({"working_directory": str(tmp_path / "ha")}), encoding="utf-8")
            env_overrides = {
                "HOME": tmp,
                "HOME_AGENT_DATA_DIR": str(tmp_path / "data"),
                "HOME_AGENT_OPTIONS_PATH": str(opts_path),
                "HOME_AGENT_STATUS_API_URL": "http://127.0.0.1:1/api/status",
                "SUPERVISOR_TOKEN": "",
            }

            responses = [
                # Attempt 1: exit 0 but non-SUCCESS status
                json.dumps({"conversation_id": "abc", "status": "ERROR", "response": "", "error": "quota exceeded"}),
                # Attempt 2: exit 0 and SUCCESS but empty response
                json.dumps({"conversation_id": "abc", "status": "SUCCESS", "response": "   "}),
            ]
            call_idx = {"n": 0}

            def fake_run(cmd: list[str], **_kwargs: Any) -> subprocess.CompletedProcess[str]:
                if cmd[:3] == ["agy", "conversations", "list"]:
                    return subprocess.CompletedProcess(cmd, 0, "No saved conversations found.\n", "")
                return subprocess.CompletedProcess(cmd, 0, "", "")

            class FakePopen:
                def __init__(self, _cmd: list[str], **_kwargs: Any) -> None:
                    self.pid = 999998
                    self.returncode = 0

                def communicate(self, timeout: float | None = None) -> tuple[str, str]:
                    out = responses[call_idx["n"]]
                    call_idx["n"] += 1
                    return out + "\n", ""

                def poll(self) -> int:
                    return self.returncode

            wpath = tmp_path / "data/state/agy-welcome-seeded.json"
            with mock.patch.dict(os.environ, env_overrides, clear=False), mock.patch.object(
                mod.subprocess, "run", side_effect=fake_run
            ), mock.patch.object(mod.subprocess, "Popen", side_effect=FakePopen):
                # Attempt 1 fails -> records status="failed", attempts=1
                buf = io.StringIO()
                with redirect_stdout(buf):
                    rc1 = mod.main(["seed-agy"])
                self.assertEqual(rc1, 1)
                marker1 = json.loads(wpath.read_text(encoding="utf-8"))
                self.assertEqual(marker1["status"], "failed")
                self.assertEqual(marker1["attempts"], 1)

                # Attempt 2 fails (empty response) -> records status="failed", attempts=2
                buf = io.StringIO()
                with redirect_stdout(buf):
                    rc2 = mod.main(["seed-agy"])
                self.assertEqual(rc2, 1)
                marker2 = json.loads(wpath.read_text(encoding="utf-8"))
                self.assertEqual(marker2["status"], "failed")
                self.assertEqual(marker2["attempts"], 2)

                # Attempt 3 skips automatically without invoking agy again so RC isn't stalled
                buf = io.StringIO()
                with redirect_stdout(buf):
                    rc3 = mod.main(["seed-agy"])
                self.assertEqual(rc3, 0)
                self.assertEqual(json.loads(buf.getvalue())["skipped"], "max_failed_attempts")
                self.assertEqual(call_idx["n"], 2)

    def test_seed_agy_skips_when_existing_conversations_present(self) -> None:
        import io
        from contextlib import redirect_stdout
        from unittest import mock

        mod = self._load_first_run_module()
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = pathlib.Path(tmp)
            env_overrides = {
                "HOME": tmp,
                "HOME_AGENT_DATA_DIR": str(tmp_path / "data"),
            }

            def fake_run(cmd: list[str], **_kwargs: Any) -> subprocess.CompletedProcess[str]:
                if cmd[:3] == ["agy", "conversations", "list"]:
                    out = (
                        "ID                                    SIZE  MODIFIED  STATUS  TITLE\n"
                        "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee  1 MB  now       idle    Existing chat\n"
                    )
                    return subprocess.CompletedProcess(cmd, 0, out, "")
                raise AssertionError(f"Unexpected command: {cmd}")

            with mock.patch.dict(os.environ, env_overrides, clear=False), mock.patch.object(
                mod.subprocess, "run", side_effect=fake_run
            ):
                buf = io.StringIO()
                with redirect_stdout(buf):
                    rc = mod.main(["seed-agy"])
                self.assertEqual(rc, 0, buf.getvalue())
                out = json.loads(buf.getvalue())
                self.assertFalse(out["seeded"])
                self.assertEqual(out["skipped"], "existing_conversations")
                self.assertEqual(out["existing_count"], 1)

    def test_reset_all_returns_nonzero_on_failure_and_succeeds_when_api_ok(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = pathlib.Path(tmp)
            marker = tmp_path / "first-run-completed.json"
            marker.write_text('{"completed": true}\n', encoding="utf-8")

            # Unreachable supervisor API -> MUST fail non-zero and NOT silently unlink marker
            bad_env = {
                "HOME": tmp,
                "HOME_AGENT_FIRST_RUN_MARKER": str(marker),
                "HOME_AGENT_STATUS_API_URL": "http://127.0.0.1:1/api/status",
            }
            fail_res = self._run_cli("reset", "--all", env=bad_env)
            self.assertNotEqual(fail_res.returncode, 0)
            self.assertFalse(json.loads(fail_res.stdout)["ok"])
            self.assertTrue(marker.is_file(), "reset --all must not silently fall back to local marker deletion")

            # Server returns ok: False -> MUST also exit non-zero
            with _MockEnvServers("tok", reset_response=(200, {"ok": False, "error": "logout failed"})) as srv_err:
                env_err = {
                    "HOME": tmp,
                    "HOME_AGENT_FIRST_RUN_MARKER": str(marker),
                    "HOME_AGENT_STATUS_API_URL": f"http://127.0.0.1:{srv_err.port}/api/status",
                }
                res_err = self._run_cli("reset", "--all", env=env_err)
                self.assertNotEqual(res_err.returncode, 0)
                self.assertEqual(srv_err.reset_requests, [{"full_purge": True}])

            # Server returns ok: True -> exits 0
            with _MockEnvServers("tok", reset_response=(200, {"ok": True, "reset": True, "full_purge": True})) as srv_ok:
                env_ok = {
                    "HOME": tmp,
                    "HOME_AGENT_FIRST_RUN_MARKER": str(marker),
                    "HOME_AGENT_STATUS_API_URL": f"http://127.0.0.1:{srv_ok.port}/api/status",
                }
                res_ok = self._run_cli("reset", "--all", env=env_ok)
                self.assertEqual(res_ok.returncode, 0, res_ok.stderr)
                self.assertTrue(json.loads(res_ok.stdout)["ok"])
                self.assertEqual(srv_ok.reset_requests, [{"full_purge": True}])


if __name__ == "__main__":
    unittest.main()
