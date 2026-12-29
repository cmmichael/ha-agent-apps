"""Unit tests for Home Agent process supervision, health checks, and status reporting."""

from __future__ import annotations

import pathlib
import sys
import tempfile
import unittest

ROOTFS = pathlib.Path(__file__).resolve().parents[1] / "rootfs"
sys.path.insert(0, str(ROOTFS / "usr/local/lib/home-agent"))

from config import AppOptions  # noqa: E402
from provision import RuntimePaths  # noqa: E402
from supervisor import (  # noqa: E402
    HomeAgentSupervisor,
    ManagedProcess,
    parse_agy_conversation_ids,
    parse_agy_conversations,
    parse_agy_login_status,
    parse_agy_server_status,
)


class TestSupervisor(unittest.TestCase):
    def test_parse_agy_login_status_extracts_account_and_method(self) -> None:
        self.assertEqual(
            parse_agy_login_status("Signed in as alex@example.com (Google OAuth).\n"),
            ("alex@example.com", "Google OAuth"),
        )
        self.assertEqual(
            parse_agy_login_status("\x1b[32mSigned in as alex@example.com.\x1b[0m"),
            ("alex@example.com", ""),
        )
        self.assertEqual(
            parse_agy_login_status("Signed in (Gemini API key)."),
            ("", "Gemini API key"),
        )
        self.assertEqual(parse_agy_login_status("Error: not signed in"), ("", ""))

    def test_parse_agy_conversations_and_server_status(self) -> None:
        self.assertEqual(
            parse_agy_conversations("No saved conversations found.\n"),
            {"total": 0, "active": 0, "waiting": 0},
        )
        sample = (
            "ID        SIZE   MODIFIED  STATUS                        TITLE\n"
            "conv-001  12 KB  2m ago    running, waiting for approval Fix kitchen lights\n"
            "conv-002  48 KB  5m ago    running                       Dashboard check\n"
            "conv-003  90 KB  2d ago    idle                          Old automation\n"
        )
        self.assertEqual(
            parse_agy_conversations(sample),
            {"total": 3, "active": 2, "waiting": 1},
        )
        self.assertEqual(
            parse_agy_server_status("Status: running\nActive turns: 2\n"),
            {"server_status": "running", "active_turns": 2},
        )
        self.assertEqual(
            parse_agy_server_status("Status: inactive\n"),
            {"server_status": "inactive"},
        )

    def test_parse_agy_conversation_ids(self) -> None:
        self.assertEqual(parse_agy_conversation_ids("No saved conversations found.\n"), [])
        uuid_table = (
            "ID                                    SIZE   MODIFIED  STATUS  TITLE\n"
            "------------------------------------  -----  --------  ------  -----\n"
            "\x1b[36maaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee\x1b[0m  18 KB  3m ago    idle    Initial audit\n"
            "11111111-2222-3333-4444-555555555555  42 KB  1d ago    idle    Dashboard check\n"
            "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee  18 KB  3m ago    idle    Duplicate row\n"
            "Total: 2 conversations\n"
        )
        self.assertEqual(
            parse_agy_conversation_ids(uuid_table),
            [
                "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee",
                "11111111-2222-3333-4444-555555555555",
            ],
        )
        non_uuid_table = (
            "ID        SIZE   MODIFIED  STATUS  TITLE\n"
            "conv-001  12 KB  2m ago    idle    First\n"
            "conv-002  24 KB  5m ago    idle    Second\n"
        )
        self.assertEqual(parse_agy_conversation_ids(non_uuid_table), ["conv-001", "conv-002"])

    def test_managed_process_starts_and_stops_cleanly(self) -> None:
        proc = ManagedProcess("sleeper", [sys.executable, "-c", "import time; time.sleep(30)"])
        proc.start()
        self.assertTrue(proc.running)
        self.assertEqual(proc.state(), "running")
        proc.stop(grace_s=2.0)
        self.assertFalse(proc.running)
        self.assertEqual(proc.state(), "stopped")

    def test_fast_fail_circuit_breaker_trips(self) -> None:
        proc = ManagedProcess(
            "bad",
            [sys.executable, "-c", "raise SystemExit(1)"],
            max_fast_fails=2,
            fast_fail_window_s=10.0,
        )
        proc.start()
        assert proc.proc is not None
        proc.proc.wait(timeout=5)
        proc.tick(now=proc.started_at + 0.1)
        self.assertFalse(proc.tripped)
        self.assertEqual(proc.state(), "restarting")

        proc.tick(now=proc.next_start_at + 0.1)
        assert proc.proc is not None
        proc.proc.wait(timeout=5)
        proc.tick(now=proc.started_at + 0.1)
        self.assertTrue(proc.tripped)
        self.assertEqual(proc.state(), "failed")

    def test_unlimited_restarts_never_trips_circuit_breaker(self) -> None:
        proc = ManagedProcess(
            "immortal",
            [sys.executable, "-c", "raise SystemExit(1)"],
            max_fast_fails=None,
            fast_fail_window_s=10.0,
        )
        for _ in range(3):
            proc.start()
            assert proc.proc is not None
            proc.proc.wait(timeout=5)
            proc.tick(now=proc.started_at + 0.1)
            self.assertFalse(proc.tripped)
            self.assertEqual(proc.state(), "restarting")
            proc.next_start_at = 0.0

    def test_agy_hub_token_hidden_from_status_snapshot(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            paths = RuntimePaths(
                home_dir=pathlib.Path(tmp) / "root",
                data_dir=pathlib.Path(tmp) / "data",
                run_dir=pathlib.Path(tmp) / "run",
            )
            sup = HomeAgentSupervisor(AppOptions(enable_agy_hub=True), paths, pathlib.Path(tmp) / "nginx.conf")
            sup._on_agy_hub_line("  ➜  Open in your browser:  http://localhost:4400/#t=abc123token")
            snap = sup.status_snapshot()
            self.assertTrue(snap["harnesses"]["antigravity"]["hub_ready"])
            self.assertNotIn("abc123token", str(snap))
            self.assertEqual(sup.hub_redirect_location(), "agy-hub/#t=abc123token")

    def test_health_requires_running_ttyd(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            paths = RuntimePaths(
                home_dir=pathlib.Path(tmp) / "root",
                data_dir=pathlib.Path(tmp) / "data",
                run_dir=pathlib.Path(tmp) / "run",
            )
            sup = HomeAgentSupervisor(AppOptions(), paths, pathlib.Path(tmp) / "nginx.conf")
            self.assertFalse(sup.is_healthy())

    def test_status_snapshot_never_leaks_gemini_key(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            paths = RuntimePaths(
                home_dir=pathlib.Path(tmp) / "root",
                data_dir=pathlib.Path(tmp) / "data",
                run_dir=pathlib.Path(tmp) / "run",
            )
            sup = HomeAgentSupervisor(AppOptions(gemini_api_key="AIzaSySecretKey"), paths, pathlib.Path(tmp) / "nginx.conf")
            snap = sup.status_snapshot()
            self.assertTrue(snap["gemini_api_key_configured"])
            self.assertNotIn("AIzaSySecretKey", str(snap))

    def test_one_click_agy_setup_persists_opt_in_and_can_pause_and_sign_out(self) -> None:
        import subprocess
        from unittest import mock

        with tempfile.TemporaryDirectory() as tmp:
            paths = RuntimePaths(
                home_dir=pathlib.Path(tmp) / "root",
                data_dir=pathlib.Path(tmp) / "data",
                run_dir=pathlib.Path(tmp) / "run",
            )
            sup = HomeAgentSupervisor(AppOptions(), paths, pathlib.Path(tmp) / "nginx.conf")
            self.assertFalse(sup.status_snapshot()["harnesses"]["antigravity"]["remote_control_enabled"])

            signed_out_auth = {"signed_in": False, "account": "", "auth_method": ""}
            with mock.patch("supervisor.probe_agy_auth", return_value=signed_out_auth), mock.patch.object(
                sup, "_launch_sticky_agy_setup_tmux", return_value=True
            ) as mock_tmux:
                res = sup.trigger_agy_setup()

            self.assertTrue(res["ok"])
            self.assertTrue(res["terminal_started"])
            mock_tmux.assert_called_once()
            self.assertTrue(res["status"]["harnesses"]["antigravity"]["remote_control_enabled"])
            self.assertEqual(res["status"]["harnesses"]["antigravity"]["remote_control_state"], "awaiting_login")

            # Persisted across supervisor re-instantiation
            sup2 = HomeAgentSupervisor(AppOptions(), paths, pathlib.Path(tmp) / "nginx.conf")
            self.assertTrue(sup2.agy_remote_enabled)

            # Pausing disables Remote Control and persists disabled state
            with mock.patch("supervisor.probe_agy_auth", return_value=signed_out_auth):
                paused = sup2.set_agy_remote_enabled(False)
            self.assertFalse(paused["harnesses"]["antigravity"]["remote_control_enabled"])
            self.assertEqual(paused["harnesses"]["antigravity"]["remote_control_state"], "disabled")

            # Sign out clears account, stats, and disables remote control
            sup2.agy_signed_in = True
            sup2.agy_account = "alex@example.com"
            sup2.agy_stats["conversations_total"] = 5
            ok_proc = subprocess.CompletedProcess(args=["agy", "logout"], returncode=0, stdout="", stderr="")
            with mock.patch("supervisor.subprocess.run", return_value=ok_proc), mock.patch(
                "supervisor.probe_agy_auth", return_value=signed_out_auth
            ):
                out = sup2.sign_out_agy()
            self.assertTrue(out["ok"])
            self.assertTrue(out["signed_out"])
            self.assertEqual(out["status"]["harnesses"]["antigravity"]["account"], "")
            self.assertIsNone(out["status"]["harnesses"]["antigravity"]["stats"]["conversations_total"])
            self.assertFalse(out["status"]["harnesses"]["antigravity"]["remote_control_enabled"])

    def test_host_permission_preset_turbo_updates_settings_and_rc_cmd(self) -> None:
        from config import read_json_safe

        with tempfile.TemporaryDirectory() as tmp:
            paths = RuntimePaths(
                home_dir=pathlib.Path(tmp) / "root",
                data_dir=pathlib.Path(tmp) / "data",
                run_dir=pathlib.Path(tmp) / "run",
            )
            sup = HomeAgentSupervisor(AppOptions(), paths, pathlib.Path(tmp) / "nginx.conf")
            self.assertEqual(sup.status_snapshot()["harnesses"]["antigravity"]["permission_preset"], "turbo")
            self.assertIn("--dangerously-skip-permissions", sup._agy_rc_cmd())

            res_review = sup.set_agy_permission_preset("request-review")
            self.assertTrue(res_review["ok"])
            self.assertEqual(res_review["permission_preset"], "request-review")
            self.assertNotIn("--dangerously-skip-permissions", sup._agy_rc_cmd())
            review_settings = read_json_safe(paths.gemini_state / "antigravity-cli/settings.json")
            self.assertEqual(review_settings["toolPermission"], "request-review")

            res = sup.set_agy_permission_preset("turbo")
            self.assertTrue(res["ok"])
            self.assertEqual(res["permission_preset"], "turbo")
            self.assertEqual(res["status"]["harnesses"]["antigravity"]["permission_preset"], "turbo")
            self.assertIn("--dangerously-skip-permissions", sup._agy_rc_cmd())

            settings = read_json_safe(paths.gemini_state / "antigravity-cli/settings.json")
            self.assertEqual(settings["toolPermission"], "always-proceed")
            self.assertTrue(settings["allowNonWorkspaceAccess"])
            self.assertEqual(settings["artifactReviewPolicy"], "always-proceed")

            # Persists across restarts cleanly via /data/state/agy-permission-preset.json
            sup2 = HomeAgentSupervisor(AppOptions(), paths, pathlib.Path(tmp) / "nginx.conf")
            self.assertEqual(sup2.agy_permission_preset, "turbo")
            self.assertIn("--dangerously-skip-permissions", sup2._agy_rc_cmd())

            sup2.set_agy_permission_preset("auto")
            sup3 = HomeAgentSupervisor(AppOptions(), paths, pathlib.Path(tmp) / "nginx.conf")
            self.assertEqual(sup3.agy_permission_preset, "auto")
            self.assertNotIn("--dangerously-skip-permissions", sup3._agy_rc_cmd())

            with self.assertRaises(ValueError):
                sup3.set_agy_permission_preset("invalid-mode")

    def test_pi_web_stats_parsing_and_probe(self) -> None:
        import http.server
        import json
        import threading
        from supervisor import parse_pi_web_status, probe_pi_web_stats

        self.assertEqual(
            parse_pi_web_status(
                {
                    "sessions": {
                        "s1": {"core:working": True},
                        "s2": {"core:intervention-required": True, "core:unread": True},
                        "s3": {"core:unread": True},
                        "s4": {},
                    }
                }
            ),
            {"sessions_active": 2, "sessions_waiting": 1, "sessions_unread": 2},
        )
        self.assertIsNone(parse_pi_web_status("not-a-dict"))

        class MockPiWeb(http.server.BaseHTTPRequestHandler):
            def do_GET(self) -> None:  # noqa: N802
                if self.path == "/api/status":
                    payload = {"sessions": {"a": {"core:working": True}}}
                elif self.path == "/api/projects":
                    payload = [{"id": "p1"}, {"id": "p2"}]
                else:
                    self.send_response(404)
                    self.end_headers()
                    return
                body = json.dumps(payload).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, format: str, *args: object) -> None:  # noqa: A002
                return

        srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), MockPiWeb)
        port = srv.server_address[1]
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        try:
            with tempfile.TemporaryDirectory() as tmp:
                pi_state = pathlib.Path(tmp) / "pi"
                sess_dir = pi_state / "agent" / "sessions" / "homeassistant"
                sess_dir.mkdir(parents=True)
                (sess_dir / "one.jsonl").write_text("{}\n", encoding="utf-8")
                (sess_dir / "two.jsonl").write_text("{}\n", encoding="utf-8")

                stats = probe_pi_web_stats(pi_state, base_url=f"http://127.0.0.1:{port}")
                self.assertEqual(stats["sessions_active"], 1)
                self.assertEqual(stats["sessions_waiting"], 0)
                self.assertEqual(stats["projects_total"], 2)
                self.assertEqual(stats["sessions_total"], 2)
        finally:
            srv.shutdown()
            srv.server_close()

    def test_reset_onboarding_default_is_safe_and_full_purge_preserves_short_user_notes_and_denylist(self) -> None:
        import subprocess
        from unittest import mock
        from provision import sync_agent_instructions

        with tempfile.TemporaryDirectory() as tmp:
            base = pathlib.Path(tmp)
            workdir = base / "homeassistant"
            workdir.mkdir()
            paths = RuntimePaths(
                home_dir=base / "root",
                data_dir=base / "data",
                run_dir=base / "run",
                share_dir=ROOTFS / "usr/local/share/home-agent",
            )
            paths.state_dir.mkdir(parents=True, exist_ok=True)
            marker = paths.state_dir / "first-run-completed.json"
            marker.write_text('{"completed": true}\n', encoding="utf-8")
            welcome_marker = paths.state_dir / "agy-welcome-seeded.json"
            welcome_marker.write_text(
                '{"status": "seeded", "conversation_id": "11111111-2222-3333-4444-555555555555"}\n',
                encoding="utf-8",
            )
            (paths.state_dir / "browser-tabs.json").write_text('{"tabs": []}\n', encoding="utf-8")
            denylist = paths.state_dir / "public-hygiene-denylist.txt"
            denylist.write_text("customterm\n", encoding="utf-8")
            (paths.pi_state / "agent" / "sessions").mkdir(parents=True, exist_ok=True)
            (paths.pi_state / "agent" / "auth.json").write_text('{"provider": "demo"}\n', encoding="utf-8")
            (paths.pi_state / "agent" / "sessions" / "s1.jsonl").write_text("{}\n", encoding="utf-8")
            paths.pi_web_data.mkdir(parents=True, exist_ok=True)
            (paths.pi_web_data / "state.json").write_text("{}\n", encoding="utf-8")
            paths.gh_state.mkdir(parents=True, exist_ok=True)
            (paths.gh_state / "hosts.yml").write_text("github.com:\n", encoding="utf-8")
            paths.git_state.mkdir(parents=True, exist_ok=True)
            (paths.git_state / "config").write_text("[user]\n\tname = demo\n", encoding="utf-8")

            opts = AppOptions(working_directory=str(workdir))
            # Generate AGENTS.user.md via sync_agent_instructions and append just ONE rule (5 lines total — Opus #1)
            sync_agent_instructions(opts, paths)
            user_notes = workdir / ".home-agent" / "AGENTS.user.md"
            user_notes.write_text(
                user_notes.read_text(encoding="utf-8") + "- Never turn off nursery nightlight.\n",
                encoding="utf-8",
            )

            sup = HomeAgentSupervisor(opts, paths, base / "nginx.conf")
            sup.set_agy_permission_preset("turbo")
            self.assertEqual(sup.agy_permission_preset, "turbo")
            self.assertTrue((paths.state_dir / "agy-permission-preset.json").exists())

            seen_cmds: list[list[str]] = []
            list_output = (
                "ID                                    SIZE   MODIFIED  STATUS  TITLE\n"
                "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee  12 KB  2m ago    idle    Previous chat\n"
                "22222222-3333-4444-5555-666666666666  48 KB  1d ago    idle    Older chat\n"
            )
            clean_rc = 0

            def fake_run(cmd: list[str], **_kwargs: object) -> subprocess.CompletedProcess[str]:
                seen_cmds.append(list(cmd))
                if cmd == ["agy", "conversations", "list", "--limit", "0"]:
                    return subprocess.CompletedProcess(args=cmd, returncode=0, stdout=list_output, stderr="")
                if cmd[:3] == ["agy", "conversations", "clean"]:
                    stderr = "Error: clean failed" if clean_rc != 0 else ""
                    return subprocess.CompletedProcess(args=cmd, returncode=clean_rc, stdout="", stderr=stderr)
                return subprocess.CompletedProcess(args=cmd, returncode=0, stdout="", stderr="")

            signed_out_auth = {"signed_in": False, "account": "", "auth_method": ""}

            # 1. Default reset (full_purge=False) stops local agy server, cleans only seeded conversation, and keeps Pi/gh/git state
            with mock.patch("supervisor.subprocess.run", side_effect=fake_run), mock.patch(
                "supervisor.probe_agy_auth", return_value=signed_out_auth
            ):
                res_safe = sup.reset_onboarding()

            self.assertTrue(res_safe["ok"])
            self.assertFalse(res_safe["full_purge"])
            self.assertFalse(marker.exists())
            self.assertFalse(welcome_marker.exists())
            self.assertIn(["agy", "server", "stop"], seen_cmds)
            self.assertIn(
                ["agy", "conversations", "clean", "-y", "11111111-2222-3333-4444-555555555555"],
                seen_cmds,
            )
            self.assertLess(
                seen_cmds.index(["agy", "server", "stop"]),
                seen_cmds.index(["agy", "conversations", "clean", "-y", "11111111-2222-3333-4444-555555555555"]),
            )
            self.assertNotIn(["agy", "conversations", "clean", "-y"], seen_cmds)
            self.assertTrue((paths.pi_state / "agent" / "auth.json").exists())
            self.assertTrue((paths.gh_state / "hosts.yml").exists())
            self.assertTrue(denylist.exists())

            # 2. Explicit full_purge=True stops agy server, lists all conversation IDs, passes them explicitly to clean,
            #    and STILL preserves 1-line custom AGENTS.user.md & denylist
            seen_cmds.clear()
            with mock.patch("supervisor.subprocess.run", side_effect=fake_run), mock.patch(
                "supervisor.probe_agy_auth", return_value=signed_out_auth
            ):
                res_full = sup.reset_onboarding(full_purge=True)

            self.assertTrue(res_full["ok"])
            self.assertTrue(res_full["full_purge"])
            self.assertIn(["agy", "server", "stop"], seen_cmds)
            self.assertIn(["agy", "conversations", "list", "--limit", "0"], seen_cmds)
            expected_clean = [
                "agy",
                "conversations",
                "clean",
                "-y",
                "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee",
                "22222222-3333-4444-5555-666666666666",
            ]
            self.assertIn(expected_clean, seen_cmds)
            self.assertLess(seen_cmds.index(["agy", "server", "stop"]), seen_cmds.index(expected_clean))
            self.assertLess(
                seen_cmds.index(["agy", "conversations", "list", "--limit", "0"]),
                seen_cmds.index(expected_clean),
            )
            self.assertNotIn(["agy", "conversations", "clean", "-y"], seen_cmds)
            self.assertIn("agy:conversations", res_full["removed"])
            self.assertFalse((paths.state_dir / "browser-tabs.json").exists())
            self.assertFalse((paths.pi_state / "agent" / "auth.json").exists())
            self.assertEqual(list((paths.pi_state / "agent" / "sessions").iterdir()), [])
            self.assertEqual(list(paths.pi_web_data.iterdir()), [])
            self.assertEqual(list(paths.gh_state.iterdir()), [])
            self.assertEqual(list(paths.git_state.iterdir()), [])
            self.assertTrue(denylist.exists(), "public-hygiene-denylist.txt must be preserved by default")
            self.assertIn("Never turn off nursery nightlight", user_notes.read_text(encoding="utf-8"))
            self.assertEqual(res_full["status"]["harnesses"]["antigravity"]["permission_preset"], "turbo")
            self.assertFalse(res_full["status"]["harnesses"]["antigravity"]["remote_control_enabled"])

            # 3. Non-zero exit from `agy conversations clean` logs a warning (never silent) and does not report cleaned
            seen_cmds.clear()
            clean_rc = 1
            with mock.patch("supervisor.subprocess.run", side_effect=fake_run), mock.patch(
                "supervisor.probe_agy_auth", return_value=signed_out_auth
            ), self.assertLogs("home-agent.supervisor", level="WARNING") as logs:
                res_warn = sup.reset_onboarding(full_purge=True)
            self.assertNotIn("agy:conversations", res_warn["removed"])
            self.assertTrue(any("agy conversations clean exited 1" in line for line in logs.output))

            # 4. Empty conversation list skips calling `agy conversations clean` altogether
            seen_cmds.clear()
            clean_rc = 0
            list_output = "No saved conversations found.\n"
            with mock.patch("supervisor.subprocess.run", side_effect=fake_run), mock.patch(
                "supervisor.probe_agy_auth", return_value=signed_out_auth
            ):
                res_empty = sup.reset_onboarding(full_purge=True)
            self.assertTrue(res_empty["ok"])
            self.assertFalse(any(cmd[:3] == ["agy", "conversations", "clean"] for cmd in seen_cmds))

    def test_full_purge_stops_and_restarts_pi_web_around_data_dir_clear_and_pauses_ticks(self) -> None:
        import subprocess
        from unittest import mock

        with tempfile.TemporaryDirectory() as tmp:
            base = pathlib.Path(tmp)
            workdir = base / "homeassistant"
            workdir.mkdir()
            paths = RuntimePaths(
                home_dir=base / "root",
                data_dir=base / "data",
                run_dir=base / "run",
                share_dir=ROOTFS / "usr/local/share/home-agent",
            )
            paths.pi_web_data.mkdir(parents=True, exist_ok=True)
            sock_placeholder = paths.pi_web_data / "sessiond.sock"
            sock_placeholder.write_text("sock", encoding="utf-8")

            sup = HomeAgentSupervisor(AppOptions(working_directory=str(workdir), enable_agy_hub=True), paths, base / "nginx.conf")
            events: list[str] = []

            def make_fake_svc(name: str) -> mock.MagicMock:
                svc = mock.MagicMock()
                svc.name = name
                svc.running = False
                svc.state.return_value = "running"
                svc.stop.side_effect = lambda **_kw: events.append(f"stop:{name}")
                svc.start.side_effect = lambda: events.append(f"start:{name}")
                svc.reset_and_start.side_effect = lambda: events.append(f"start:{name}")
                svc.tick.side_effect = lambda _now: events.append(f"tick:{name}")
                return svc

            sessiond = make_fake_svc("pi-web-sessiond")
            server = make_fake_svc("pi-web-server")
            hub = make_fake_svc("agy-hub")
            sup.services = [sessiond, server]
            sup.agy_hub_proc = hub

            orig_clear = sup._clear_dir_contents

            def tracked_clear(directory: pathlib.Path, removed: list[str]) -> None:
                if directory == paths.pi_web_data:
                    events.append("clear:pi_web_data")
                    # While resetting, _tick_once must not tick services or agy-hub!
                    sup._tick_once(100.0)
                orig_clear(directory, removed)

            signed_out_auth = {"signed_in": False, "account": "", "auth_method": ""}
            ok_proc = subprocess.CompletedProcess(args=["agy"], returncode=0, stdout="", stderr="")
            with mock.patch.object(sup, "_clear_dir_contents", side_effect=tracked_clear), mock.patch.object(
                sup, "_wait_for_sessiond_ready", return_value=True
            ), mock.patch("supervisor.subprocess.run", return_value=ok_proc), mock.patch(
                "supervisor.probe_agy_auth", return_value=signed_out_auth
            ):
                res = sup.reset_onboarding(full_purge=True)

            self.assertTrue(res["ok"])
            self.assertFalse(sock_placeholder.exists())
            self.assertFalse(sup._resetting)
            # Verify ordering: stop server -> stop sessiond -> clear pi_web_data -> start sessiond -> start server
            self.assertLess(events.index("stop:pi-web-server"), events.index("clear:pi_web_data"))
            self.assertLess(events.index("stop:pi-web-sessiond"), events.index("clear:pi_web_data"))
            self.assertLess(events.index("clear:pi_web_data"), events.index("start:pi-web-sessiond"))
            self.assertLess(events.index("start:pi-web-sessiond"), events.index("start:pi-web-server"))
            # Verify ticks were paused during reset
            self.assertNotIn("tick:pi-web-sessiond", events)
            self.assertNotIn("tick:pi-web-server", events)
            self.assertNotIn("tick:agy-hub", events)

    def test_sequential_welcome_seed_runs_before_rc_respects_opt_out_and_failed_cap(self) -> None:
        import json
        import threading
        from unittest import mock

        with tempfile.TemporaryDirectory() as tmp:
            base = pathlib.Path(tmp)
            paths = RuntimePaths(
                home_dir=base / "root",
                data_dir=base / "data",
                run_dir=base / "run",
            )
            paths.state_dir.mkdir(parents=True, exist_ok=True)

            # Defaults to True when no pref file exists; opt-out via Web UI trigger_agy_setup persists across restarts
            sup_off = HomeAgentSupervisor(
                AppOptions(working_directory=str(base)),
                paths,
                base / "nginx.conf",
            )
            self.assertTrue(sup_off.status_snapshot()["harnesses"]["antigravity"]["auto_seed_welcome"])
            with mock.patch("supervisor.probe_agy_auth", return_value={"signed_in": False, "account": "", "auth_method": ""}), mock.patch(
                "supervisor.subprocess.run"
            ):
                sup_off.trigger_agy_setup(auto_seed_welcome=False)
            self.assertFalse(sup_off.status_snapshot()["harnesses"]["antigravity"]["auto_seed_welcome"])
            self.assertFalse(sup_off._maybe_start_welcome_seed())

            # Reloading supervisor reads persisted opt-out from agy-welcome-pref.json
            sup_reloaded = HomeAgentSupervisor(
                AppOptions(working_directory=str(base)),
                paths,
                base / "nginx.conf",
            )
            self.assertFalse(sup_reloaded.status_snapshot()["harnesses"]["antigravity"]["auto_seed_welcome"])
            self.assertFalse(sup_reloaded._maybe_start_welcome_seed())

            # Clear pref file back to default-on; marker with 2 failed attempts skips seeding so RC isn't stalled across restarts (Opus #6)
            (paths.state_dir / "agy-welcome-pref.json").unlink()
            marker = paths.state_dir / "agy-welcome-seeded.json"
            marker.write_text(json.dumps({"status": "failed", "attempts": 2}), encoding="utf-8")
            sup_capped = HomeAgentSupervisor(
                AppOptions(working_directory=str(base)),
                paths,
                base / "nginx.conf",
            )
            self.assertTrue(sup_capped.status_snapshot()["harnesses"]["antigravity"]["auto_seed_welcome"])
            self.assertFalse(sup_capped._maybe_start_welcome_seed())

            # Remove failed marker: enabled starts welcome seed sequentially before agy-remote-control
            marker.unlink()
            sup = HomeAgentSupervisor(
                AppOptions(working_directory=str(base)),
                paths,
                base / "nginx.conf",
            )
            sup.agy_remote_enabled = True
            sup.agy_signed_in = True

            started = threading.Event()
            release = threading.Event()
            rc_ticked = threading.Event()

            def fake_seed(_gen: int) -> None:
                started.set()
                release.wait(timeout=5.0)

            dummy_proc = mock.MagicMock()
            dummy_proc.running = False
            dummy_proc.tick.side_effect = lambda _now: rc_ticked.set()

            with mock.patch.object(sup, "_run_welcome_seed_command", side_effect=fake_seed), mock.patch.object(
                sup, "_ensure_agy_rc_proc", return_value=dummy_proc
            ):
                self.assertTrue(sup._maybe_start_welcome_seed())
                self.assertTrue(started.wait(timeout=3.0))
                self.assertEqual(
                    sup.status_snapshot()["harnesses"]["antigravity"]["remote_control_state"],
                    "seeding_welcome",
                )
                self.assertFalse(rc_ticked.is_set())
                release.set()
                self.assertTrue(rc_ticked.wait(timeout=3.0))
                self.assertFalse(sup._agy_welcome_seeding)

    def test_reset_cancels_inflight_welcome_seed_and_prevents_stale_marker_or_rc(self) -> None:
        import json
        import subprocess
        import threading
        from unittest import mock

        with tempfile.TemporaryDirectory() as tmp:
            base = pathlib.Path(tmp)
            paths = RuntimePaths(
                home_dir=base / "root",
                data_dir=base / "data",
                run_dir=base / "run",
                share_dir=ROOTFS / "usr/local/share/home-agent",
            )
            paths.state_dir.mkdir(parents=True, exist_ok=True)
            sup = HomeAgentSupervisor(
                AppOptions(working_directory=str(base)),
                paths,
                base / "nginx.conf",
            )
            sup.agy_remote_enabled = True
            sup.agy_signed_in = True
            # Persist a false preference file to confirm reset_onboarding restores default-on True
            sup._agy_welcome_pref_file.write_text(json.dumps({"enabled": False}), encoding="utf-8")

            started = threading.Event()
            terminated = threading.Event()
            rc_ticked = threading.Event()

            class HangingProc:
                pid = 999997

                def __init__(self) -> None:
                    self.returncode: int | None = None

                def communicate(self, timeout: float | None = None) -> tuple[str, str]:
                    started.set()
                    terminated.wait(timeout=5.0)
                    self.returncode = -15
                    return "", "terminated"

                def poll(self) -> int | None:
                    return self.returncode

                def terminate(self) -> None:
                    terminated.set()

                def wait(self, timeout: float | None = None) -> int:
                    terminated.wait(timeout=timeout)
                    return -15

            def fake_killpg(_pid: int, _sig: int) -> None:
                terminated.set()

            dummy_rc = mock.MagicMock()
            dummy_rc.running = False
            dummy_rc.tick.side_effect = lambda _now: rc_ticked.set()

            signed_out_auth = {"signed_in": False, "account": "", "auth_method": ""}
            ok_proc = subprocess.CompletedProcess(args=["agy"], returncode=0, stdout="", stderr="")

            with mock.patch("supervisor.subprocess.Popen", return_value=HangingProc()), mock.patch(
                "supervisor.os.killpg", side_effect=fake_killpg
            ), mock.patch("supervisor.subprocess.run", return_value=ok_proc), mock.patch(
                "supervisor.probe_agy_auth", return_value=signed_out_auth
            ), mock.patch.object(sup, "_ensure_agy_rc_proc", return_value=dummy_rc):
                self.assertTrue(sup._maybe_start_welcome_seed())
                self.assertTrue(started.wait(timeout=3.0))

                # Calling reset while seed is in-flight must kill it, join worker, and prevent stale marker/RC start
                res = sup.reset_onboarding(full_purge=False)
                self.assertTrue(res["ok"])
                self.assertTrue(terminated.is_set())
                self.assertFalse(sup._agy_welcome_seeding)
                self.assertFalse(sup._agy_welcome_marker.exists())
                self.assertFalse(sup._agy_welcome_pref_file.exists())
                self.assertTrue(sup.agy_auto_seed_welcome)
                self.assertFalse(rc_ticked.is_set())

    def test_update_settings_persists_live_applies_and_never_exposes_secret(self) -> None:
        import json

        with tempfile.TemporaryDirectory() as tmp:
            base = pathlib.Path(tmp)
            workdir = base / "homeassistant"
            workdir.mkdir(parents=True, exist_ok=True)
            paths = RuntimePaths(
                home_dir=base / "root",
                data_dir=base / "data",
                run_dir=base / "run",
                share_dir=ROOTFS / "usr/local/share/home-agent",
            )
            paths.state_dir.mkdir(parents=True, exist_ok=True)
            paths.run_dir.mkdir(parents=True, exist_ok=True)
            sup = HomeAgentSupervisor(
                AppOptions(working_directory=str(workdir)),
                paths,
                paths.run_dir / "nginx.conf",
            )

            res = sup.update_settings(
                {
                    "terminal_theme": "light",
                    "agy_remote_name": "living-room-ha",
                    "agy_default_model": "gemini-3-pro",
                    "gemini_api_key": "AIzaSuperSecretTestKey",
                    "browser_allowed_hosts": ["docs.example.com"],
                }
            )
            self.assertTrue(res["ok"])
            self.assertEqual(res["settings"]["terminal_theme"], "light")
            self.assertEqual(res["settings"]["agy_remote_name"], "living-room-ha")
            self.assertEqual(res["settings"]["agy_default_model"], "gemini-3-pro")
            self.assertTrue(res["settings"]["gemini_api_key_set"])
            self.assertNotIn("AIzaSuperSecretTestKey", str(res))
            self.assertEqual(res["status"]["theme"], "light")
            self.assertEqual(res["status"]["hostname"], "living-room-ha")
            self.assertEqual(res["status"]["custom_hostname"], "living-room-ha")
            self.assertTrue(bool(res["status"]["default_hostname"]))
            self.assertTrue((paths.state_dir / "settings.json").is_file())
            self.assertEqual((paths.state_dir / "settings.json").stat().st_mode & 0o777, 0o600)
            agy_user_cfg = json.loads((paths.gemini_state / "config" / "config.json").read_text(encoding="utf-8"))
            self.assertEqual(agy_user_cfg["userSettings"]["cliRemoteControlHostname"], "living-room-ha")

            # Updating another field preserves stored key; clearing model removes it from agy settings.json
            res2 = sup.update_settings({"agy_default_model": "", "terminal_font_size": 16})
            self.assertTrue(res2["settings"]["gemini_api_key_set"])
            self.assertEqual(res2["settings"]["terminal_font_size"], 16)
            agy_cfg = json.loads((paths.gemini_state / "antigravity-cli" / "settings.json").read_text(encoding="utf-8"))
            self.assertNotIn("model", agy_cfg)

            # Inline device rename while Remote Control is live stops old RC, writes cliRemoteControlHostname, and restarts RC
            from unittest import mock

            sup.agy_remote_enabled = True
            sup.agy_signed_in = True
            old_rc = mock.MagicMock()
            new_rc = mock.MagicMock()
            sup.agy_rc_proc = old_rc
            with mock.patch.object(sup, "_ensure_agy_rc_proc", return_value=new_rc):
                res_rename = sup.update_settings({"agy_remote_name": "Home Assistant (Main)"})
            old_rc.stop.assert_called_once()
            new_rc.tick.assert_called_once()
            self.assertEqual(res_rename["status"]["hostname"], "Home Assistant (Main)")
            self.assertEqual(res_rename["status"]["custom_hostname"], "Home Assistant (Main)")
            agy_user_cfg2 = json.loads((paths.gemini_state / "config" / "config.json").read_text(encoding="utf-8"))
            self.assertEqual(agy_user_cfg2["userSettings"]["cliRemoteControlHostname"], "Home Assistant (Main)")

            # Reset defaults restores defaults and clears stored key
            sup.agy_rc_proc = None
            res3 = sup.update_settings({}, reset_defaults=True)
            self.assertEqual(res3["settings"]["terminal_theme"], "dark")
            self.assertFalse(res3["settings"]["gemini_api_key_set"])
            self.assertEqual(res3["status"]["custom_hostname"], "")
            self.assertEqual(res3["status"]["hostname"], res3["status"]["default_hostname"])

    def test_new_http_endpoints_validation_and_cooldown_recovery(self) -> None:
        import json
        import time
        import urllib.error
        import urllib.request

        with tempfile.TemporaryDirectory() as tmp:
            base = pathlib.Path(tmp)
            workdir = base / "homeassistant"
            workdir.mkdir()
            paths = RuntimePaths(
                home_dir=base / "root",
                data_dir=base / "data",
                run_dir=base / "run",
                share_dir=ROOTFS / "usr/local/share/home-agent",
            )
            paths.state_dir.mkdir(parents=True, exist_ok=True)
            paths.run_dir.mkdir(parents=True, exist_ok=True)

            secret_key = "AIza" + "Sy" + "1" * 33
            sup = HomeAgentSupervisor(
                AppOptions(working_directory=str(workdir), gemini_api_key=secret_key),
                paths,
                paths.run_dir / "nginx.conf",
            )
            # Attach a ManagedProcess with a cooldown-ready failure state and real log capture
            proc = ManagedProcess(
                name="ttyd",
                cmd=[
                    sys.executable,
                    "-c",
                    f"import time; print('Started with key {secret_key} and #t=secret99', flush=True); time.sleep(30)",
                ],
                env={},
                cwd=str(workdir),
                cooldown_s=0.05,
                capture_logs=True,
            )
            proc.tripped = True
            proc.tripped_at = time.monotonic() - 1.0
            sup.services = [proc]
            sup.ttyd_proc = proc

            sup._start_status_api(port=0)
            srv = sup._http_server
            assert srv is not None
            port = int(srv.server_address[1])
            try:
                # 1. POST /api/services/restart on unknown service -> 400; on ttyd -> 200 & clears tripped
                bad_svc = urllib.request.Request(
                    f"http://127.0.0.1:{port}/api/services/restart",
                    data=json.dumps({"service": "bogus"}).encode("utf-8"),
                    headers={"Content-Type": "application/json"},
                    method="POST",
                )
                with self.assertRaises(urllib.error.HTTPError) as ctx:
                    urllib.request.urlopen(bad_svc)
                self.assertEqual(ctx.exception.code, 400)

                ok_svc = urllib.request.Request(
                    f"http://127.0.0.1:{port}/api/services/restart",
                    data=json.dumps({"service": "ttyd"}).encode("utf-8"),
                    headers={"Content-Type": "application/json"},
                    method="POST",
                )
                with urllib.request.urlopen(ok_svc) as resp:
                    self.assertEqual(resp.status, 200)
                    res_data = json.loads(resp.read().decode("utf-8"))
                self.assertTrue(res_data["ok"])
                self.assertTrue(proc.running)

                # Wait briefly for stdout capture thread to record and redact the emitted line
                captured = ""
                for _ in range(30):
                    with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/logs?service=ttyd&lines=20") as resp:
                        self.assertEqual(resp.status, 200)
                        data = json.loads(resp.read().decode("utf-8"))
                    captured = "\n".join(data["lines"])
                    if "Started with key" in captured:
                        break
                    time.sleep(0.05)

                self.assertEqual(data["service"], "ttyd")
                self.assertIn("ttyd", data["available"])
                self.assertIn("Started with key", captured)
                self.assertNotIn(secret_key, captured)
                self.assertIn("[REDACTED_API_KEY]", captured)
                self.assertIn("#t=[REDACTED]", captured)
                proc.stop(grace_s=2.0)

                # 2. GET /api/logs with unknown service -> 404 or ok: False
                try:
                    with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/logs?service=nope") as resp:
                        bad_logs = json.loads(resp.read().decode("utf-8"))
                        self.assertFalse(bad_logs["ok"])
                except urllib.error.HTTPError as exc:
                    self.assertIn(exc.code, (400, 404))

                # 3. POST /api/settings with malformed JSON -> 400
                bad_req = urllib.request.Request(
                    f"http://127.0.0.1:{port}/api/settings",
                    data=b"{not-json",
                    headers={"Content-Type": "application/json"},
                    method="POST",
                )
                with self.assertRaises(urllib.error.HTTPError) as ctx:
                    urllib.request.urlopen(bad_req)
                self.assertEqual(ctx.exception.code, 400)

                # 4. POST /api/settings with invalid working_directory -> 400
                bad_wd = urllib.request.Request(
                    f"http://127.0.0.1:{port}/api/settings",
                    data=json.dumps({"working_directory": "../etc"}).encode("utf-8"),
                    headers={"Content-Type": "application/json"},
                    method="POST",
                )
                with self.assertRaises(urllib.error.HTTPError) as ctx:
                    urllib.request.urlopen(bad_wd)
                self.assertEqual(ctx.exception.code, 400)

                # 5. POST /api/agy/skip-welcome returns 200
                skip_req = urllib.request.Request(
                    f"http://127.0.0.1:{port}/api/agy/skip-welcome",
                    data=b"{}",
                    headers={"Content-Type": "application/json"},
                    method="POST",
                )
                with urllib.request.urlopen(skip_req) as resp:
                    self.assertEqual(resp.status, 200)
                    self.assertTrue(json.loads(resp.read().decode("utf-8"))["ok"])

                # 6. Mutations return 409 Conflict while _resetting is True
                sup._resetting = True
                try:
                    conflict_req = urllib.request.Request(
                        f"http://127.0.0.1:{port}/api/settings",
                        data=json.dumps({"terminal_theme": "light"}).encode("utf-8"),
                        headers={"Content-Type": "application/json"},
                        method="POST",
                    )
                    with self.assertRaises(urllib.error.HTTPError) as ctx:
                        urllib.request.urlopen(conflict_req)
                    self.assertEqual(ctx.exception.code, 409)
                finally:
                    sup._resetting = False

                # 7. ManagedProcess cooldown auto-retry brings a failed process back after cooldown elapses
                proc.tripped = True
                proc.tripped_at = time.monotonic() - 1.0
                proc.tick(time.monotonic())
                self.assertFalse(proc.tripped)
                self.assertTrue(proc.running)
                proc.stop(grace_s=2.0)
            finally:
                srv.shutdown()
                srv.server_close()


if __name__ == "__main__":
    unittest.main()
