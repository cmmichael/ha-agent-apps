"""Unit tests for Home Agent configuration loading and atomic JSON helpers."""

from __future__ import annotations

import pathlib
import sys
import tempfile
import unittest

LIB_DIR = pathlib.Path(__file__).resolve().parents[1] / "rootfs/usr/local/lib/home-agent"
sys.path.insert(0, str(LIB_DIR))

from config import load_options, read_json_safe, write_json_atomic  # noqa: E402


class TestConfig(unittest.TestCase):
    def test_defaults_when_file_missing(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            opts = load_options(pathlib.Path(tmp) / "missing.json")
            self.assertEqual(opts.default_ui, "switcher")
            self.assertTrue(opts.enable_pi_web)
            self.assertFalse(opts.enable_agy_remote_control)
            self.assertFalse(opts.enable_agy_hub)
            self.assertEqual(opts.agy_default_mode, "default")
            self.assertEqual(opts.agy_permission_preset, "request-review")
            self.assertTrue(opts.auto_seed_welcome)
            self.assertEqual(opts.terminal_font_size, 14)

    def test_invalid_json_falls_back_safely(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            bad = pathlib.Path(tmp) / "options.json"
            bad.write_text("{not valid json", encoding="utf-8")
            opts = load_options(bad)
            self.assertEqual(opts.working_directory, "/homeassistant")

    def test_validation_clamping_and_secret_redaction(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = pathlib.Path(tmp) / "options.json"
            write_json_atomic(
                path,
                {
                    "default_ui": "unknown",
                    "terminal_font_size": 99,
                    "agy_default_mode": "invalid",
                    "agy_permission_preset": "bogus",
                    "auto_seed_welcome": False,
                    "gemini_api_key": "super-secret-value",
                    "pi_web_allowed_hosts": ["ha.example.com", ""],
                },
            )
            opts = load_options(path)
            self.assertEqual(opts.default_ui, "switcher")
            self.assertEqual(opts.terminal_font_size, 24)
            self.assertEqual(opts.agy_default_mode, "default")
            self.assertEqual(opts.agy_permission_preset, "request-review")
            self.assertFalse(opts.auto_seed_welcome)
            self.assertEqual(opts.pi_web_allowed_hosts, ("ha.example.com",))
            summary = opts.redacted_summary()
            self.assertEqual(summary["gemini_api_key"], "***set***")
            self.assertNotIn("super-secret-value", str(summary))

            write_json_atomic(path, {"agy_permission_preset": "turbo"})
            self.assertEqual(load_options(path).agy_permission_preset, "turbo")

    def test_atomic_json_roundtrip(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            target = pathlib.Path(tmp) / "nested" / "cfg.json"
            write_json_atomic(target, {"a": 1, "b": ["x"]}, mode=0o600)
            self.assertEqual(read_json_safe(target), {"a": 1, "b": ["x"]})
            self.assertEqual(target.stat().st_mode & 0o777, 0o600)


if __name__ == "__main__":
    unittest.main()
