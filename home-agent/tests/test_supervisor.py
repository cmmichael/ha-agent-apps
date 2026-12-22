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
from supervisor import HomeAgentSupervisor, ManagedProcess  # noqa: E402


class TestSupervisor(unittest.TestCase):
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

    def test_one_click_agy_setup_persists_opt_in_and_can_pause(self) -> None:
        from unittest import mock

        with tempfile.TemporaryDirectory() as tmp:
            paths = RuntimePaths(
                home_dir=pathlib.Path(tmp) / "root",
                data_dir=pathlib.Path(tmp) / "data",
                run_dir=pathlib.Path(tmp) / "run",
            )
            sup = HomeAgentSupervisor(AppOptions(enable_agy_remote_control=False), paths, pathlib.Path(tmp) / "nginx.conf")
            self.assertFalse(sup.status_snapshot()["harnesses"]["antigravity"]["remote_control_enabled"])

            with mock.patch("supervisor.check_agy_signed_in", return_value=False), mock.patch.object(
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
            with mock.patch("supervisor.check_agy_signed_in", return_value=False):
                paused = sup2.set_agy_remote_enabled(False)
            self.assertFalse(paused["harnesses"]["antigravity"]["remote_control_enabled"])
            self.assertEqual(paused["harnesses"]["antigravity"]["remote_control_state"], "disabled")


if __name__ == "__main__":
    unittest.main()
