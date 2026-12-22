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
            sup = HomeAgentSupervisor(AppOptions(enable_agy_remote_control=False), paths, pathlib.Path(tmp) / "nginx.conf")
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
            sup2 = HomeAgentSupervisor(AppOptions(enable_agy_remote_control=False), paths, pathlib.Path(tmp) / "nginx.conf")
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
            sup = HomeAgentSupervisor(AppOptions(agy_permission_preset="request-review"), paths, pathlib.Path(tmp) / "nginx.conf")
            self.assertEqual(sup.status_snapshot()["harnesses"]["antigravity"]["permission_preset"], "request-review")
            self.assertNotIn("--dangerously-skip-permissions", sup._agy_rc_cmd())

            res = sup.set_agy_permission_preset("turbo")
            self.assertTrue(res["ok"])
            self.assertEqual(res["permission_preset"], "turbo")
            self.assertEqual(res["status"]["harnesses"]["antigravity"]["permission_preset"], "turbo")
            self.assertIn("--dangerously-skip-permissions", sup._agy_rc_cmd())

            settings = read_json_safe(paths.gemini_state / "antigravity-cli/settings.json")
            self.assertEqual(settings["toolPermission"], "always-proceed")
            self.assertTrue(settings["allowNonWorkspaceAccess"])
            self.assertEqual(settings["artifactReviewPolicy"], "always-proceed")

            # Persists across restarts while App option remains unchanged
            sup2 = HomeAgentSupervisor(AppOptions(agy_permission_preset="request-review"), paths, pathlib.Path(tmp) / "nginx.conf")
            self.assertEqual(sup2.agy_permission_preset, "turbo")
            self.assertIn("--dangerously-skip-permissions", sup2._agy_rc_cmd())

            # Changing the HA App option overrides prior runtime UI toggle
            sup3 = HomeAgentSupervisor(AppOptions(agy_permission_preset="auto"), paths, pathlib.Path(tmp) / "nginx.conf")
            self.assertEqual(sup3.agy_permission_preset, "auto")
            self.assertNotIn("--dangerously-skip-permissions", sup3._agy_rc_cmd())

            with self.assertRaises(ValueError):
                sup3.set_agy_permission_preset("invalid-mode")


if __name__ == "__main__":
    unittest.main()
