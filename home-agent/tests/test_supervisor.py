"""Unit tests for Home Agent process supervision and status reporting."""

from __future__ import annotations

import pathlib
import sys
import tempfile
import time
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

        # Advance past backoff for second launch
        proc.tick(now=proc.next_start_at + 0.1)
        assert proc.proc is not None
        proc.proc.wait(timeout=5)
        proc.tick(now=proc.started_at + 0.1)
        self.assertTrue(proc.tripped)
        self.assertEqual(proc.state(), "failed")

    def test_agy_hub_token_parsing(self) -> None:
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
            self.assertEqual(snap["harnesses"]["antigravity"]["hub_path"], "agy-hub/#t=abc123token")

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
            time.sleep(0.01)


if __name__ == "__main__":
    unittest.main()
