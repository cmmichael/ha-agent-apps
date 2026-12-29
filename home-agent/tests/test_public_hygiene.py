"""Unit and integration tests for ha-public-hygiene scanner and AGY/Pi hooks."""

from __future__ import annotations

import importlib.machinery
import importlib.util
import json
import os
import pathlib
import subprocess
import sys
import tempfile
import unittest

HYGIENE_BIN = pathlib.Path(__file__).resolve().parents[1] / "rootfs/usr/local/bin/ha-public-hygiene"


def _load_hygiene_module():
    loader = importlib.machinery.SourceFileLoader("ha_public_hygiene_test", str(HYGIENE_BIN))
    spec = importlib.util.spec_from_loader("ha_public_hygiene_test", loader)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    sys.modules["ha_public_hygiene_test"] = mod
    spec.loader.exec_module(mod)
    return mod


HYGIENE = _load_hygiene_module()


class TestPublicHygieneScanner(unittest.TestCase):
    def _run_cli(self, *args: str, stdin_text: str = "", env: dict[str, str] | None = None) -> subprocess.CompletedProcess[str]:
        run_env = os.environ.copy()
        if env:
            run_env.update(env)
        return subprocess.run(
            [sys.executable, str(HYGIENE_BIN), *args],
            input=stdin_text,
            capture_output=True,
            text=True,
            env=run_env,
            check=False,
        )

    def _init_git_repo(self, path: pathlib.Path) -> None:
        subprocess.run(["git", "init", "-q", str(path)], check=True)
        subprocess.run(["git", "-C", str(path), "config", "user.name", "Test User"], check=True)
        subprocess.run(["git", "-C", str(path), "config", "user.email", "test@example.com"], check=True)

    def test_detects_pii_and_allows_safe_placeholders(self) -> None:
        # Build synthetic PII samples dynamically so this test file stays clean under --repo scanning
        samples = [
            ("pii-email", "Contact: " + "jane.doe" + "@personal-mail.test"),
            ("pii-phone", "Call " + "(415) " + "555-0199 for details"),
            ("pii-gps", "latitude" + ": 37.774929"),
            ("pii-address", "home_address" + ": 742 Evergreen Terrace Ave"),
            ("pii-lan-ip", "host: " + "192.168." + "1.42"),
            ("pii-lan-ip", "gateway: " + "10.0." + "0.1"),
            ("pii-hostname", "url: https://" + "abc123def456" + ".ui.nabu.casa"),
            ("pii-hostname", "ssh " + "mybox" + ".tail1234" + ".ts.net"),
            ("pii-path", "path: " + "/Users/" + "janesmith/code"),
            ("pii-mac", "mac: " + "A4:83:E7:" + "11:22:33"),
            ("instance-entity", "entity: " + "person." + "janesmith"),
            ("instance-entity", "service: " + "notify.mobile_app_" + "janes_iphone"),
            ("instance-slug", "path: /addon_configs/" + "a0d7b954_" + "custom_app"),
            ("origin-reference", "ported from " + "con" + "-ant/hass-" + "addons"),
        ]
        for expected_cat, text in samples:
            findings = HYGIENE.scan_text(text, source="sample")
            cats = {f.category for f in findings}
            self.assertIn(expected_cat, cats, f"Expected {expected_cat} for sample {text!r}, got {findings}")

        safe_text = "\n".join([
            "Supervisor Ingress IP: 172.30.32.2 and loopback 127.0.0.1",
            "Docs IP: 192.0.2.10, email: tester@example.com, bot@users.noreply.github.com",
            "Placeholder entity: person.example and notify.mobile_app_example",
            "Container path: /home/antigravity/workspace and /homeassistant",
            "Package: @earendil-works/pi-coding-agent@1.11.0",
        ])
        self.assertEqual(HYGIENE.scan_text(safe_text, source="safe"), [])

        # Intentional inspiration shoutout is allowed in README.md and docs/index.html, but blocked elsewhere
        shoutout_line = "Inspired by " + "con" + "-ant/hass-" + "addons"
        self.assertEqual(HYGIENE.scan_text(shoutout_line, source="README.md"), [])
        self.assertEqual(HYGIENE.scan_text(shoutout_line, source="docs/index.html"), [])
        self.assertEqual(
            {f.category for f in HYGIENE.scan_text(shoutout_line, source="home-agent/app.py")},
            {"origin-reference"},
        )

    def test_live_ha_storage_rules_block_without_echoing_raw_values(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            storage = pathlib.Path(tmp) / ".storage"
            storage.mkdir()
            secret_house = "Maple" + "Ridge" + "Manor"
            secret_host = "myprivateha" + ".customdomain.test"
            secret_person = "alexandra" + "_home"
            (storage / "core.config").write_text(
                json.dumps({
                    "data": {
                        "location_name": secret_house,
                        "external_url": f"https://{secret_host}:8123",
                        "latitude": 47.62051,
                        "longitude": -122.34928,
                    }
                }),
                encoding="utf-8",
            )
            (storage / "person").write_text(
                json.dumps({"data": {"items": [{"id": secret_person, "name": "Alexandra"}]}}),
                encoding="utf-8",
            )

            rules = HYGIENE.load_live_ha_instance_rules(storage)
            findings = HYGIENE.scan_text(
                f"Tested at {secret_house} on {secret_host} with {secret_person}",
                source="pr-body",
                dynamic_rules=rules,
            )
            self.assertGreaterEqual(len(findings), 3)
            rendered = "\n".join(f.format() for f in findings)
            # Raw instance values must NOT be echoed in findings
            self.assertNotIn(secret_house, rendered)
            self.assertNotIn(secret_host, rendered)
            self.assertNotIn(secret_person, rendered)

    def test_custom_denylist_blocks_integration_terms(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            deny = pathlib.Path(tmp) / "denylist.txt"
            custom_term = "AcmeSolarInverterIntegration"
            deny.write_text(f"# House-specific integration\n{custom_term}\n", encoding="utf-8")

            res = self._run_cli(
                "--text",
                f"Fix bug discovered while debugging {custom_term}",
                env={"HOME_AGENT_HYGIENE_DENYLIST": str(deny)},
            )
            self.assertEqual(res.returncode, 1)
            self.assertIn("custom-denylist", res.stderr)

    def test_agy_pre_tool_use_allows_clean_and_denies_leaky_git_and_gh(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = pathlib.Path(tmp) / "public-repo"
            repo.mkdir()
            self._init_git_repo(repo)
            (repo / "README.md").write_text("# Clean Repo\n", encoding="utf-8")
            subprocess.run(["git", "-C", str(repo), "add", "README.md"], check=True)

            # 1. Clean commit is allowed with exit 0
            clean_payload = {
                "toolCall": {
                    "id": "t1",
                    "name": "run_command",
                    "args": {"CommandLine": "git commit -m 'Add generic README'", "Cwd": str(repo)},
                },
                "cwd": str(repo),
            }
            res = self._run_cli("--agy-pre-tool-use", stdin_text=json.dumps(clean_payload))
            self.assertEqual(res.returncode, 0)
            self.assertEqual(json.loads(res.stdout)["decision"], "allow")

            # 2. Staged file containing LAN IP blocks commit with exit 0 + decision=deny
            leaky_ip = "192.168." + "50.10"
            (repo / "notes.md").write_text(f"Server at {leaky_ip}\n", encoding="utf-8")
            subprocess.run(["git", "-C", str(repo), "add", "notes.md"], check=True)
            res = self._run_cli("--agy-pre-tool-use", stdin_text=json.dumps(clean_payload))
            self.assertEqual(res.returncode, 0)
            out = json.loads(res.stdout)
            self.assertEqual(out["decision"], "deny")
            self.assertIn("pii-lan-ip", out["reason"])

            # 3. Leaky gh pr create --body-file is blocked with exit 0 + decision=deny
            body_file = repo / "pr_body.md"
            body_file.write_text("Reproduced on " + "person." + "myfamilymember\n", encoding="utf-8")
            gh_payload = {
                "toolCall": {
                    "id": "t2",
                    "name": "run_command",
                    "args": {"CommandLine": f"gh pr create --title 'Fix bug' --body-file {body_file}"},
                },
                "cwd": str(repo),
            }
            res = self._run_cli("--agy-pre-tool-use", stdin_text=json.dumps(gh_payload))
            self.assertEqual(res.returncode, 0)
            out = json.loads(res.stdout)
            self.assertEqual(out["decision"], "deny")
            self.assertIn("instance-entity", out["reason"])

            # 4. Non-git/gh command passes through immediately
            benign_payload = {
                "toolCall": {
                    "id": "t3",
                    "name": "run_command",
                    "args": {"CommandLine": "python3 -m unittest"},
                },
                "cwd": str(repo),
            }
            res = self._run_cli("--agy-pre-tool-use", stdin_text=json.dumps(benign_payload))
            self.assertEqual(res.returncode, 0)
            self.assertEqual(json.loads(res.stdout)["decision"], "allow")

    def test_agy_and_pi_hooks_fail_closed_on_malformed_json(self) -> None:
        for flag in ("--agy-pre-tool-use", "--pi-tool-call"):
            res = self._run_cli(flag, stdin_text="{not-valid-json")
            # Must exit 0 for Antigravity fail-closed contract and emit decision=deny
            self.assertEqual(res.returncode, 0, f"{flag} exited {res.returncode}")
            out = json.loads(res.stdout)
            self.assertEqual(out["decision"], "deny")
            self.assertIn("failed closed", out["reason"].lower())

    def test_pi_tool_call_blocks_leaky_pr_command(self) -> None:
        leaky_cmd = "gh pr create --title 'Fix' --body 'Tested via " + "myhome" + ".tail99" + ".ts.net'"
        res = self._run_cli("--pi-tool-call", stdin_text=json.dumps({"command": leaky_cmd, "cwd": "."}))
        self.assertEqual(res.returncode, 0)
        out = json.loads(res.stdout)
        self.assertEqual(out["decision"], "deny")
        self.assertIn("pii-hostname", out["reason"])

    def test_compound_shell_segments_and_expanded_gh_and_secrets(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ext_repo = pathlib.Path(tmp) / "ext"
            ext_repo.mkdir()
            subprocess.run(["git", "init", "-q", str(ext_repo)], check=True)
            subprocess.run(["git", "-C", str(ext_repo), "config", "user.email", "dev@example.com"], check=True)
            subprocess.run(["git", "-C", str(ext_repo), "config", "user.name", "Dev"], check=True)

            # Compound command starting in /homeassistant cannot bypass scan on an external git -C repo
            compound_cmd = f"cd /homeassistant && git -C {ext_repo} commit -m 'Found at " + "192.168." + "42.9'"
            res = self._run_cli(
                "--pi-tool-call",
                stdin_text=json.dumps({"command": compound_cmd, "cwd": "/homeassistant"}),
            )
            self.assertEqual(res.returncode, 0)
            out = json.loads(res.stdout)
            self.assertEqual(out["decision"], "deny")
            self.assertIn("pii-lan-ip", out["reason"])

            # gh pr merge --body and gh api -X post with lowercase method are both scanned
            merge_cmd = "gh pr merge 5 --body 'From " + "person." + "alice'"
            res_merge = self._run_cli("--pi-tool-call", stdin_text=json.dumps({"command": merge_cmd, "cwd": str(ext_repo)}))
            self.assertEqual(json.loads(res_merge.stdout)["decision"], "deny")

            api_cmd = "gh api repos/o/r/issues -X post -fbody='Host " + "mybox" + ".duckdns." + "org'"
            res_api = self._run_cli("--pi-tool-call", stdin_text=json.dumps({"command": api_cmd, "cwd": str(ext_repo)}))
            self.assertEqual(json.loads(res_api.stdout)["decision"], "deny")

            # Expanded secret patterns (AWS, GitLab, Slack)
            aws_tok = "AKIA" + "IOSFODNN7EXAMPLE"
            gl_tok = "glpat-" + "abcdef1234567890ABCD"
            slack_tok = "xoxb-" + "12345678901-abcdefghijkl"
            for tok in (aws_tok, gl_tok, slack_tok):
                scan_res = self._run_cli("--text", tok)
                self.assertEqual(scan_res.returncode, 1, f"Expected secret detection for prefix {tok[:5]}")


if __name__ == "__main__":
    unittest.main()
