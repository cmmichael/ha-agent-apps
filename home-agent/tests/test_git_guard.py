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

    def _run_guard(self, repo: pathlib.Path) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [sys.executable, str(GUARD_BIN), "check", str(repo)],
            capture_output=True,
            text=True,
            check=False,
        )

    def test_allows_valid_ha_yaml_with_secret_tag(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = self._init_repo(tmp)
            (repo / "configuration.yaml").write_text("homeassistant:\n  name: Home\n  latitude: !secret lat\n", encoding="utf-8")
            subprocess.run(["git", "-C", str(repo), "add", "configuration.yaml"], check=True)
            res = self._run_guard(repo)
            self.assertEqual(res.returncode, 0, res.stderr)

    def test_blocks_secrets_yaml_and_private_keys(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = self._init_repo(tmp)
            (repo / "secrets.yaml").write_text("lat: 37.0\n", encoding="utf-8")
            (repo / "notes.txt").write_text("-----BEGIN OPENSSH PRIVATE KEY-----\nabc\n", encoding="utf-8")
            subprocess.run(["git", "-C", str(repo), "add", "secrets.yaml", "notes.txt"], check=True)
            res = self._run_guard(repo)
            self.assertEqual(res.returncode, 1)
            self.assertIn("secrets.yaml", res.stderr)
            self.assertIn("notes.txt", res.stderr)

    def test_blocks_invalid_json(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = self._init_repo(tmp)
            (repo / "bad.json").write_text("{broken", encoding="utf-8")
            subprocess.run(["git", "-C", str(repo), "add", "bad.json"], check=True)
            res = self._run_guard(repo)
            self.assertEqual(res.returncode, 1)
            self.assertIn("bad.json", res.stderr)


if __name__ == "__main__":
    unittest.main()
