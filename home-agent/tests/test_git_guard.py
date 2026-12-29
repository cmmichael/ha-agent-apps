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

            # status reports installed, and uninstall removes core.hooksPath cleanly
            st = self._run_guard("status", str(repo))
            self.assertEqual(st.returncode, 0, st.stderr)
            self.assertIn("installed", st.stdout.lower())

            un = self._run_guard("uninstall", str(repo))
            self.assertEqual(un.returncode, 0, un.stderr)
            after = subprocess.run(
                ["git", "-C", str(repo), "config", "--get", "core.hooksPath"],
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertNotEqual(after.returncode, 0)

    def test_multi_doc_bom_yaml_symlinks_and_existing_precommit_hook(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = self._init_repo(tmp)
            # UTF-8 BOM + multi-document YAML passes cleanly
            (repo / "multi.yaml").write_bytes("\ufeff---\na: 1\n---\nb: !secret my_key\n".encode("utf-8"))
            # Symlink to a valid file should not crash check
            (repo / "link.yaml").symlink_to("multi.yaml")
            subprocess.run(["git", "-C", str(repo), "add", "multi.yaml", "link.yaml"], check=True)
            res = self._run_guard("check", str(repo))
            self.assertEqual(res.returncode, 0, res.stderr)

            # Existing executable .git/hooks/pre-commit blocks install unless --force
            hook = repo / ".git" / "hooks" / "pre-commit"
            hook.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
            hook.chmod(0o755)
            blocked = self._run_guard("install", str(repo))
            self.assertEqual(blocked.returncode, 1)
            self.assertIn("pre-commit", blocked.stderr)


if __name__ == "__main__":
    unittest.main()
