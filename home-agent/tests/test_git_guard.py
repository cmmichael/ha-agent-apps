"""Tests for the ha-git-guard secret and syntax pre-commit validator."""

from __future__ import annotations

import pathlib
import subprocess
import sys
import tempfile
import unittest

GUARD_BIN = pathlib.Path(__file__).resolve().parents[1] / "rootfs/usr/local/bin/ha-git-guard"


class TestGitGuard(unittest.TestCase):
    def _init_repo(self, tmp: str) -> pathlib.Path:
        repo = pathlib.Path(tmp)
        subprocess.run(["git", "init", "-q", str(repo)], check=True)
        return repo

    def _run_guard(self, *args: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [sys.executable, str(GUARD_BIN), *args],
            capture_output=True,
            text=True,
            check=False,
        )

    def test_allows_valid_ha_yaml_with_secret_tag(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = self._init_repo(tmp)
            (repo / "configuration.yaml").write_text("homeassistant:\n  name: Home\n  latitude: !secret lat\n", encoding="utf-8")
            subprocess.run(["git", "-C", str(repo), "add", "configuration.yaml"], check=True)
            res = self._run_guard("check", str(repo))
            self.assertEqual(res.returncode, 0, res.stderr)

    def test_blocks_secrets_yaml_private_keys_and_tokens(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = self._init_repo(tmp)
            (repo / "secrets.yaml").write_text("lat: 37.0\n", encoding="utf-8")
            (repo / ".git-credentials").write_text("https://user:pass@example.com\n", encoding="utf-8")
            pem_header = "-----BEGIN " + "OPENSSH PRIVATE KEY-----"
            (repo / "notes.txt").write_text(f"{pem_header}\nabc\n", encoding="utf-8")
            custom = repo / "custom_components" / "demo"
            custom.mkdir(parents=True)
            fake_google_key = "AIza" + "SyA12345678901234567890123456789012"
            (custom / "leak.py").write_text(f"KEY = '{fake_google_key}'\n", encoding="utf-8")
            subprocess.run(
                ["git", "-C", str(repo), "add", "secrets.yaml", ".git-credentials", "notes.txt", "custom_components/demo/leak.py"],
                check=True,
            )
            res = self._run_guard("check", str(repo))
            self.assertEqual(res.returncode, 1)
            self.assertIn("secrets.yaml", res.stderr)
            self.assertIn(".git-credentials", res.stderr)
            self.assertIn("notes.txt", res.stderr)
            self.assertIn("custom_components/demo/leak.py", res.stderr)

    def test_blocks_invalid_json(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = self._init_repo(tmp)
            (repo / "bad.json").write_text("{broken", encoding="utf-8")
            subprocess.run(["git", "-C", str(repo), "add", "bad.json"], check=True)
            res = self._run_guard("check", str(repo))
            self.assertEqual(res.returncode, 1)
            self.assertIn("bad.json", res.stderr)

    def test_install_refuses_to_overwrite_existing_hooks_path_without_force(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = self._init_repo(tmp)
            subprocess.run(["git", "-C", str(repo), "config", "core.hooksPath", "/existing/hooks"], check=True)

            res = self._run_guard("install", str(repo))
            self.assertEqual(res.returncode, 1)
            self.assertIn("/existing/hooks", res.stderr)

            forced = self._run_guard("install", str(repo), "--force")
            self.assertEqual(forced.returncode, 0, forced.stderr)
            actual = subprocess.run(
                ["git", "-C", str(repo), "config", "--get", "core.hooksPath"],
                capture_output=True,
                text=True,
                check=True,
            ).stdout.strip()
            self.assertEqual(actual, "/usr/local/share/home-agent/git-hooks")


if __name__ == "__main__":
    unittest.main()
