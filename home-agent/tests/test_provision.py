"""Unit tests for Home Agent boot provisioning."""

from __future__ import annotations

import pathlib
import sys
import tempfile
import unittest

ROOTFS = pathlib.Path(__file__).resolve().parents[1] / "rootfs"
sys.path.insert(0, str(ROOTFS / "usr/local/lib/home-agent"))

from config import AppOptions, read_json_safe  # noqa: E402
from provision import (  # noqa: E402
    RuntimePaths,
    configure_antigravity,
    configure_pi_and_web,
    render_nginx_config,
    setup_persistent_links,
    sync_agent_instructions,
    sync_bundled_skills,
    write_runtime_env,
)


class TestProvision(unittest.TestCase):
    def _make_paths(self, tmp: str) -> RuntimePaths:
        base = pathlib.Path(tmp)
        return RuntimePaths(
            home_dir=base / "root",
            data_dir=base / "data",
            run_dir=base / "run",
            share_dir=ROOTFS / "usr/local/share/home-agent",
            mcp_launcher=pathlib.Path("/usr/local/bin/ha-mcp-launch"),
        )

    def test_persistent_links_and_dual_harness_config(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            paths = self._make_paths(tmp)
            workdir = pathlib.Path(tmp) / "homeassistant"
            opts = AppOptions(
                working_directory=str(workdir),
                agy_remote_name="my-ha-box",
                agy_default_mode="default",
                agy_default_model="Gemini 4 Neon",
                pi_web_allowed_hosts=("ha.example.com",),
                gemini_api_key="test-key-123",
                enable_ha_mcp=True,
            )

            setup_persistent_links(paths)
            self.assertTrue((paths.home_dir / ".gemini").is_symlink())
            self.assertTrue((paths.home_dir / ".pi").is_symlink())
            self.assertTrue((paths.home_dir / ".agents").is_symlink())
            self.assertTrue((paths.home_dir / ".pi-web").is_symlink())
            self.assertTrue((paths.home_dir / ".config/pi-web").is_symlink())
            self.assertTrue((paths.home_dir / ".config/gh").is_symlink())
            self.assertTrue((paths.home_dir / ".config/git").is_symlink())

            sync_bundled_skills(paths)
            self.assertTrue((paths.gemini_state / "config/skills/first-run/SKILL.md").is_file())
            self.assertTrue((paths.pi_state / "agent/skills/first-run/SKILL.md").is_file())
            self.assertTrue((paths.agents_state / "skills/first-run/SKILL.md").is_file())

            # Pre-seed an existing user hook to confirm provisioning preserves it
            user_hooks_path = paths.gemini_state / "config/hooks.json"
            user_hooks_path.parent.mkdir(parents=True, exist_ok=True)
            user_hooks_path.write_text('{"my-custom-hook": {"Stop": []}}\n', encoding="utf-8")

            configure_antigravity(opts, paths)
            agy_cfg = read_json_safe(paths.gemini_state / "config/config.json")
            self.assertEqual(agy_cfg["userSettings"]["cliRemoteControlHostname"], "my-ha-box")
            agy_settings = read_json_safe(paths.gemini_state / "antigravity-cli/settings.json")
            self.assertEqual(agy_settings["$schema"], "https://antigravity.google/schemas/v1/settings.json")
            self.assertEqual(agy_settings["sharedServer"], "attach")
            self.assertEqual(agy_settings["agentMode"], "accept-edits")
            self.assertEqual(agy_settings["toolPermission"], "always-proceed")
            self.assertNotIn("defaultMode", agy_settings)
            self.assertEqual(agy_settings["model"], "Gemini 4 Neon")
            agy_mcp = read_json_safe(paths.gemini_state / "config/mcp_config.json")
            self.assertEqual(agy_mcp["mcpServers"]["homeassistant"]["command"], "/usr/local/bin/ha-mcp-launch")
            self.assertFalse(agy_mcp["mcpServers"]["homeassistant"]["disabled"])
            self.assertEqual(agy_mcp["mcpServers"]["playwright"]["command"], "/usr/local/bin/ha-playwright-mcp-launch")
            self.assertTrue(agy_mcp["mcpServers"]["playwright"]["disabled"])
            agy_hooks = read_json_safe(user_hooks_path)
            self.assertIn("my-custom-hook", agy_hooks)
            self.assertIn("public-hygiene-gate", agy_hooks)
            self.assertIn("first-run-init", agy_hooks)
            self.assertEqual(
                agy_hooks["public-hygiene-gate"]["PreToolUse"][0]["matcher"],
                "run_command",
            )
            self.assertIn("SessionStart", agy_hooks["first-run-init"])

            configure_pi_and_web(opts, paths)
            pi_mcp = read_json_safe(paths.pi_state / "agent/mcp.json")
            self.assertTrue(pi_mcp["mcpServers"]["homeassistant"]["enabled"])
            self.assertFalse(pi_mcp["mcpServers"]["playwright"]["enabled"])
            self.assertEqual(pi_mcp["mcpServers"]["playwright"]["command"], "/usr/local/bin/ha-playwright-mcp-launch")
            pi_ext = paths.pi_state / "agent/extensions/public-hygiene.ts"
            self.assertTrue(pi_ext.is_file())
            self.assertIn("ha-public-hygiene", pi_ext.read_text(encoding="utf-8"))
            pi_first_run = paths.pi_state / "agent/extensions/first-run.ts"
            self.assertTrue(pi_first_run.is_file())
            self.assertIn("first-run", pi_first_run.read_text(encoding="utf-8"))
            pi_web_cfg = read_json_safe(paths.pi_web_config_dir / "config.json")
            self.assertEqual(pi_web_cfg["hostAccess"], {"mode": "restricted", "hosts": ["ha.example.com"]})
            self.assertIn(str(workdir), pi_web_cfg["pathAccess"]["allowedPaths"])

            write_runtime_env(opts, paths)
            shell_env = (paths.run_dir / "shell.env").read_text(encoding="utf-8")
            self.assertIn(f"GIT_CONFIG_GLOBAL={paths.git_state / 'config'}", shell_env)
            secrets_file = paths.run_dir / "secrets.env"
            self.assertEqual(secrets_file.stat().st_mode & 0o777, 0o600)
            self.assertIn("GEMINI_API_KEY", secrets_file.read_text(encoding="utf-8"))

    def test_agy_non_default_mode_written_verbatim(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            paths = self._make_paths(tmp)
            setup_persistent_links(paths)
            configure_antigravity(AppOptions(agy_default_mode="plan"), paths)
            agy_settings = read_json_safe(paths.gemini_state / "antigravity-cli/settings.json")
            self.assertEqual(agy_settings["agentMode"], "plan")
            self.assertEqual(agy_settings["toolPermission"], "always-proceed")

    def test_agy_turbo_and_auto_permission_presets(self) -> None:
        from config import write_json_atomic
        from provision import resolve_agy_permission_preset

        with tempfile.TemporaryDirectory() as tmp:
            paths = self._make_paths(tmp)
            setup_persistent_links(paths)
            self.assertEqual(resolve_agy_permission_preset(paths), "turbo")

            configure_antigravity(AppOptions(working_directory="/homeassistant"), paths)
            turbo = read_json_safe(paths.gemini_state / "antigravity-cli/settings.json")
            self.assertEqual(turbo["toolPermission"], "always-proceed")
            self.assertTrue(turbo["allowNonWorkspaceAccess"])
            self.assertEqual(turbo["artifactReviewPolicy"], "always-proceed")
            self.assertFalse(turbo["enableTerminalSandbox"])
            self.assertEqual(turbo["agentMode"], "accept-edits")
            self.assertIn("/homeassistant", turbo["trustedWorkspaces"])

            write_json_atomic(paths.state_dir / "agy-permission-preset.json", {"preset": "request-review"})
            configure_antigravity(AppOptions(), paths)
            review = read_json_safe(paths.gemini_state / "antigravity-cli/settings.json")
            self.assertEqual(review["toolPermission"], "request-review")
            self.assertFalse(review["allowNonWorkspaceAccess"])
            self.assertEqual(review["agentMode"], "")

            write_json_atomic(paths.state_dir / "agy-permission-preset.json", {"preset": "auto"})
            configure_antigravity(AppOptions(), paths)
            auto = read_json_safe(paths.gemini_state / "antigravity-cli/settings.json")
            self.assertEqual(auto["toolPermission"], "proceed-in-sandbox")
            self.assertFalse(auto["allowNonWorkspaceAccess"])
            self.assertTrue(auto["enableTerminalSandbox"])
            self.assertEqual(auto["agentMode"], "auto")

            # Invalid persisted preset safely falls back to turbo default
            write_json_atomic(paths.state_dir / "agy-permission-preset.json", {"preset": "bogus"})
            self.assertEqual(resolve_agy_permission_preset(paths), "turbo")

    def test_instructions_preserve_user_file(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            paths = self._make_paths(tmp)
            workdir = pathlib.Path(tmp) / "homeassistant"
            opts = AppOptions(working_directory=str(workdir))
            setup_persistent_links(paths)

            sync_agent_instructions(opts, paths)
            user_md = workdir / ".home-agent/AGENTS.user.md"
            user_md.write_text("Custom rule: never touch bedroom lights at night.\n", encoding="utf-8")

            sync_agent_instructions(opts, paths)
            self.assertIn("never touch bedroom lights", (paths.gemini_state / "GEMINI.md").read_text(encoding="utf-8"))
            self.assertIn("never touch bedroom lights", (paths.pi_state / "agent/AGENTS.md").read_text(encoding="utf-8"))

    def test_nginx_config_restricts_ingress_ip_and_renders_routes(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            paths = self._make_paths(tmp)
            paths.run_dir.mkdir(parents=True)
            opts = AppOptions(default_ui="switcher", enable_pi_web=True, enable_agy_hub=True)
            conf_path = render_nginx_config(opts, paths)
            text = conf_path.read_text(encoding="utf-8")
            self.assertIn("allow 172.30.32.2;", text)
            self.assertIn("allow 127.0.0.1;", text)
            self.assertIn("deny all;", text)
            self.assertIn("proxy_pass http://127.0.0.1:8098/healthz;", text)
            self.assertIn("location ^~ /api/agy/", text)
            self.assertIn("location = /api/logs", text)
            self.assertIn("location ^~ /api/services/", text)
            self.assertIn("location ^~ /api/browser/", text)
            self.assertIn("location = /api/reset", text)
            self.assertIn("location ^~ /assets/", text)
            self.assertIn("location = /agy-hub-launch", text)
            self.assertIn("location ^~ /pi/", text)
            self.assertIn("proxy_set_header Host $http_host;", text)
            self.assertIn("proxy_set_header Origin $http_origin;", text)
            self.assertIn("location ^~ /terminal/", text)
            self.assertIn("location ^~ /agy-hub/", text)

            # Even when default_ui is pi_web, root serves switcher shell (never 302 trap)
            pi_conf = render_nginx_config(AppOptions(default_ui="pi_web", enable_pi_web=True), paths).read_text(encoding="utf-8")
            self.assertNotIn("return 302 pi/", pi_conf)
            self.assertIn("try_files /index.html =404;", pi_conf)


if __name__ == "__main__":
    unittest.main()
