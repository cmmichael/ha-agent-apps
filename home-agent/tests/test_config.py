"""Unit tests for Home Agent configuration loading and atomic JSON helpers."""

from __future__ import annotations

import pathlib
import sys
import tempfile
import unittest

LIB_DIR = pathlib.Path(__file__).resolve().parents[1] / "rootfs/usr/local/lib/home-agent"
sys.path.insert(0, str(LIB_DIR))

from unittest import mock  # noqa: E402

import config as config_mod  # noqa: E402
from config import (  # noqa: E402
    AppOptions,
    load_options,
    options_to_dict,
    parse_options,
    read_json_safe,
    save_options,
    write_json_atomic,
)


class TestConfig(unittest.TestCase):
    def test_defaults_when_file_missing(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            opts = load_options(pathlib.Path(tmp) / "missing.json")
            self.assertEqual(opts.default_ui, "switcher")
            self.assertTrue(opts.enable_pi_web)
            self.assertFalse(opts.enable_agy_hub)
            self.assertEqual(opts.agy_default_mode, "default")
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
                    "gemini_api_key": "super-secret-value",
                    "pi_web_allowed_hosts": ["ha.example.com", ""],
                },
            )
            opts = load_options(path)
            self.assertEqual(opts.default_ui, "switcher")
            self.assertEqual(opts.terminal_font_size, 24)
            self.assertEqual(opts.agy_default_mode, "default")
            self.assertEqual(opts.pi_web_allowed_hosts, ("ha.example.com",))
            summary = opts.redacted_summary()
            self.assertEqual(summary["gemini_api_key"], "***set***")
            self.assertNotIn("super-secret-value", str(summary))

    def test_atomic_json_roundtrip(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            target = pathlib.Path(tmp) / "nested" / "cfg.json"
            write_json_atomic(target, {"a": 1, "b": ["x"]}, mode=0o600)
            self.assertEqual(read_json_safe(target), {"a": 1, "b": ["x"]})
            self.assertEqual(target.stat().st_mode & 0o777, 0o600)

    def test_parse_options_preserves_and_clears_secret_and_redacts_api_dict(self) -> None:
        base = AppOptions(gemini_api_key="AIzaExistingKey", terminal_theme="dark")
        # Updating an unrelated field with empty gemini_api_key preserves existing stored key
        updated = parse_options({"terminal_theme": "light", "gemini_api_key": ""}, base=base)
        self.assertEqual(updated.terminal_theme, "light")
        self.assertEqual(updated.gemini_api_key, "AIzaExistingKey")

        redacted = options_to_dict(updated, include_secrets=False)
        self.assertNotIn("gemini_api_key", redacted)
        self.assertTrue(redacted["gemini_api_key_set"])

        # Explicit clear_gemini_api_key removes stored key
        cleared = parse_options({"clear_gemini_api_key": True}, base=updated)
        self.assertEqual(cleared.gemini_api_key, "")
        self.assertFalse(options_to_dict(cleared, include_secrets=False)["gemini_api_key_set"])

    def test_legacy_options_migrates_once_to_settings_json(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp)
            settings_path = root / "state" / "settings.json"
            legacy_path = root / "options.json"
            write_json_atomic(legacy_path, {"terminal_theme": "light", "agy_remote_name": "migrated-ha"})

            with mock.patch.object(config_mod, "DEFAULT_SETTINGS_PATH", settings_path):
                opts = load_options(legacy_path=legacy_path)
                self.assertEqual(opts.terminal_theme, "light")
                self.assertEqual(opts.agy_remote_name, "migrated-ha")
                self.assertTrue(settings_path.is_file())
                self.assertEqual(settings_path.stat().st_mode & 0o777, 0o600)

                # Subsequent edits to settings.json take precedence over legacy options.json
                save_options(AppOptions(terminal_theme="dark", agy_remote_name="web-ui-ha"), settings_path)
                reloaded = load_options(legacy_path=legacy_path)
                self.assertEqual(reloaded.terminal_theme, "dark")
                self.assertEqual(reloaded.agy_remote_name, "web-ui-ha")

    def test_agy_remote_name_sanitization(self) -> None:
        opts = parse_options({"agy_remote_name": "  Main\n\tHouse   HA (Garage)  "})
        self.assertEqual(opts.agy_remote_name, "Main House HA (Garage)")
        long_opts = parse_options({"agy_remote_name": "x" * 100})
        self.assertEqual(len(long_opts.agy_remote_name), 64)

    def test_working_directory_and_npm_package_validation(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            resolved = str(pathlib.Path(tmp).resolve())
            self.assertEqual(config_mod.validate_working_directory(tmp), resolved)
        with self.assertRaises(ValueError):
            config_mod.validate_working_directory("relative/path")
        with self.assertRaises(ValueError):
            config_mod.validate_working_directory("/nonexistent/home-agent-dir-xyz")
        with self.assertRaises(ValueError):
            config_mod.validate_working_directory("/homeassistant/../../etc")

        self.assertTrue(config_mod.validate_npm_package_spec("yaml@2.5.0"))
        self.assertTrue(config_mod.validate_npm_package_spec("@scope/pkg-name@^1.2.3"))
        for bad in ("--registry=https://evil.example", "https://evil.example/pkg.tgz", "pkg;rm -rf /", "file:../local"):
            self.assertFalse(config_mod.validate_npm_package_spec(bad), f"Should reject {bad}")

    def test_corrupt_settings_file_is_backed_up(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            bad = pathlib.Path(tmp) / "settings.json"
            bad.write_text("{corrupt", encoding="utf-8")
            opts = load_options(bad)
            self.assertEqual(opts.working_directory, "/homeassistant")
            self.assertTrue((pathlib.Path(tmp) / "settings.json.corrupt").is_file())


if __name__ == "__main__":
    unittest.main()
