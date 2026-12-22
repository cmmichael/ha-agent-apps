#!/usr/bin/env python3
"""Live Docker smoke test for the Home Agent container image.

Verifies:
1. Optional AppArmor enforcement (`--apparmor home-agent`): confirms `/proc/1/attr/current`
   is in enforce mode and writes to `/usr/local/bin` are denied.
2. Ingress IP firewall: non-Ingress host-bridge requests to :8099 receive 403 Forbidden.
3. Loopback requests (matching Supervisor Ingress path): /healthz, /, /pi/, /terminal/, /api/status return 200.
4. PI WEB Ingress path safety: asset URLs in /pi/ HTML are relative (never leading '/') and load with 200 under /pi/.
5. Antigravity CLI (agy): --help, login --status, server run --help, and mcp list (homeassistant) all work.
6. Pi Coding Agent (pi): pi mcp list reads ~/.pi/agent/mcp.json and lists homeassistant.
7. Companion CLIs: gh and ha are installed and runnable.
"""

from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
import time
import urllib.error
import urllib.request


def exec_in_container(name: str, cmd: list[str], *, check: bool = True) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["docker", "exec", name, *cmd],
        capture_output=True,
        text=True,
        timeout=20,
        check=check,
    )


def container_curl(name: str, path: str) -> tuple[int, str]:
    res = exec_in_container(
        name,
        ["curl", "-sS", "-w", "\n%{http_code}", f"http://127.0.0.1:8099{path}"],
        check=False,
    )
    if res.returncode != 0:
        return 0, res.stderr
    lines = res.stdout.rsplit("\n", 1)
    if len(lines) != 2 or not lines[1].isdigit():
        return 0, res.stdout
    return int(lines[1]), lines[0]


def wait_for_200(name: str, path: str, deadline: float) -> str:
    last_err = ""
    while time.monotonic() < deadline:
        code, body = container_curl(name, path)
        if code == 200:
            return body
        last_err = f"HTTP {code}: {body[:200]}"
        time.sleep(1.0)
    raise RuntimeError(f"Timed out waiting for 200 OK from {path} ({last_err})")


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(description="Live Docker smoke test for Home Agent.")
    parser.add_argument("image", nargs="?", default="ha-agent-apps/home-agent:dev")
    parser.add_argument("--apparmor", default="", help="Optional AppArmor profile name to enforce on the container")
    args = parser.parse_args(argv[1:])

    name = f"home-agent-smoke-{int(time.time())}"
    host_port = 18099

    run_cmd = ["docker", "run", "-d", "--rm", "--name", name, "-p", f"127.0.0.1:{host_port}:8099"]
    if args.apparmor:
        run_cmd.extend(["--security-opt", f"apparmor={args.apparmor}"])
    run_cmd.append(args.image)

    subprocess.run(run_cmd, check=True)
    try:
        deadline = time.monotonic() + 60.0

        # 0. Verify AppArmor enforcement if requested
        if args.apparmor:
            attr = exec_in_container(name, ["cat", "/proc/1/attr/current"]).stdout.strip()
            expected_attr = f"{args.apparmor} (enforce)"
            assert attr == expected_attr, f"Expected AppArmor '{expected_attr}', got '{attr}'"
            # Confirm /usr/local/bin is read-only under AppArmor
            tamper = exec_in_container(
                name, ["bash", "-c", "touch /usr/local/bin/.apparmor-write-test"], check=False
            )
            assert tamper.returncode != 0, "Expected AppArmor to deny writes to /usr/local/bin"

        # 1. Core loopback routes (same nginx allow path as Supervisor 172.30.32.2)
        health_body = wait_for_200(name, "/healthz", deadline)
        assert health_body.strip() == "ok", f"Bad /healthz: {health_body!r}"

        root_body = wait_for_200(name, "/", deadline)
        assert "Home Agent" in root_body, "Switcher UI did not load at /"
        assert "assets/home-agent-logo.png" in root_body, "Home Agent logo reference missing in UI HTML"
        logo_meta = exec_in_container(
            name,
            [
                "curl", "-sS", "-o", "/dev/null",
                "-w", "%{http_code} %{content_type} %{size_download}",
                "http://127.0.0.1:8099/assets/home-agent-logo.png",
            ],
        ).stdout.strip()
        logo_parts = logo_meta.split()
        assert logo_parts[0] == "200" and "image/png" in logo_parts[1] and int(logo_parts[2]) > 1000, (
            f"Unexpected logo response: {logo_meta!r}"
        )

        term_body = wait_for_200(name, "/terminal/", deadline)
        assert "<html" in term_body.lower(), "Terminal did not return HTML at /terminal/"

        # 2. PI WEB nested-path Ingress check: verify HTML & relative assets load under /pi/
        pi_body = wait_for_200(name, "/pi/", deadline)
        assert "<html" in pi_body.lower(), "PI WEB did not return HTML at /pi/"
        asset_refs = re.findall(r"""(?:src|href)=["']([^"']+\.(?:js|css))["']""", pi_body)
        assert asset_refs, f"No JS/CSS assets found in /pi/ HTML: {pi_body[:400]}"
        for ref in asset_refs:
            assert not ref.startswith("/"), f"PI WEB emitted root-absolute asset URL '{ref}' which breaks HA Ingress"
        first_asset = asset_refs[0].lstrip("./")
        asset_code, _ = container_curl(name, f"/pi/{first_asset}")
        assert asset_code == 200, f"PI WEB asset /pi/{first_asset} returned HTTP {asset_code}"

        # 3. Verify Ingress IP firewall rejects non-Ingress host-bridge connections with 403
        try:
            urllib.request.urlopen(f"http://127.0.0.1:{host_port}/terminal/", timeout=5.0)
            raise AssertionError("Expected 403 Forbidden from non-Ingress Docker bridge IP, but got 200!")
        except urllib.error.HTTPError as exc:
            assert exc.code == 403, f"Expected 403 Forbidden from non-Ingress IP, got HTTP {exc.code}"

        # 4. Verify /api/status shape & safe defaults
        status_raw = wait_for_200(name, "/api/status", deadline)
        status = json.loads(status_raw)
        assert status["versions"]["agy"] != "unavailable", f"agy missing: {status}"
        assert status["versions"]["pi"] != "unavailable", f"pi missing: {status}"
        assert status["harnesses"]["pi_web"]["sessiond"] == "running", status
        assert status["harnesses"]["pi_web"]["server"] == "running", status
        assert status["harnesses"]["terminal"]["state"] == "running", status
        agy_status = status["harnesses"]["antigravity"]
        assert agy_status["remote_control_enabled"] is False, status
        assert agy_status["remote_control_state"] == "disabled", status
        assert "account" in agy_status and "stats" in agy_status, status
        assert "hub_path" not in agy_status, status
        assert "browser" in status and "state" in status["browser"], status

        # 5. Verify agy CLI subcommands & MCP registration are real inside the container
        agy_help = exec_in_container(name, ["agy", "--help"])
        agy_help_text = agy_help.stdout + agy_help.stderr
        for expected in ("--remote-control", "--hub", "server", "login", "mcp"):
            assert expected in agy_help_text, f"agy --help missing '{expected}'"

        agy_login = exec_in_container(name, ["agy", "login", "--status"], check=False)
        assert agy_login.returncode == 1 and "not signed in" in (agy_login.stdout + agy_login.stderr).lower(), (
            f"Unexpected agy login --status output: rc={agy_login.returncode} out={agy_login.stdout} err={agy_login.stderr}"
        )
        exec_in_container(name, ["agy", "server", "run", "--help"])
        agy_mcp = exec_in_container(name, ["agy", "mcp", "list"])
        assert "homeassistant" in (agy_mcp.stdout + agy_mcp.stderr), f"agy mcp list missing homeassistant: {agy_mcp.stdout}"

        # 6. Verify Pi v1.11.0 reads ~/.pi/agent/mcp.json and lists homeassistant
        pi_mcp = exec_in_container(name, ["pi", "mcp", "list"])
        assert "homeassistant" in (pi_mcp.stdout + pi_mcp.stderr), f"pi mcp list missing homeassistant: {pi_mcp.stdout}"

        # 7. Verify gh, ha, and ha-browser CLIs exist and run
        exec_in_container(name, ["gh", "--version"])
        exec_in_container(name, ["ha", "--help"])
        exec_in_container(name, ["ha-browser", "--help"])

        # 8. Verify public-hygiene hooks are provisioned and block leaky PRs under AppArmor
        exec_in_container(name, ["ha-public-hygiene", "--help"])
        hooks_raw = exec_in_container(name, ["cat", "/root/.gemini/config/hooks.json"]).stdout
        hooks_cfg = json.loads(hooks_raw)
        assert "public-hygiene-gate" in hooks_cfg, f"Missing public-hygiene-gate in hooks.json: {hooks_cfg}"
        pi_ext = exec_in_container(name, ["cat", "/root/.pi/agent/extensions/public-hygiene.ts"]).stdout
        assert "ha-public-hygiene" in pi_ext, "Missing Pi public-hygiene extension"
        leaky_hook_in = json.dumps({
            "toolCall": {
                "id": "smoke1",
                "name": "run_command",
                "args": {"CommandLine": "gh pr create --title 'Fix' --body 'ip " + "192.168." + "1.99'"},
            },
            "cwd": "/homeassistant",
        })
        hook_res = subprocess.run(
            ["docker", "exec", "-i", name, "ha-public-hygiene", "--agy-pre-tool-use"],
            input=leaky_hook_in,
            capture_output=True,
            text=True,
            timeout=20,
            check=True,
        )
        hook_out = json.loads(hook_res.stdout)
        assert hook_out.get("decision") == "deny", f"Expected hygiene hook deny, got: {hook_out}"

        # 9. Verify first-run skill, init hooks, and live diagnostic CLI under AppArmor
        assert "first-run-init" in hooks_cfg, f"Missing first-run-init in hooks.json: {hooks_cfg}"
        for skill_path in (
            "/root/.gemini/config/skills/first-run/SKILL.md",
            "/root/.pi/agent/skills/first-run/SKILL.md",
            "/root/.agents/skills/first-run/SKILL.md",
        ):
            skill_text = exec_in_container(name, ["cat", skill_path]).stdout
            assert "name: first-run" in skill_text, f"Invalid first-run skill at {skill_path}"
        pi_first_run_ext = exec_in_container(name, ["cat", "/root/.pi/agent/extensions/first-run.ts"]).stdout
        assert "first-run" in pi_first_run_ext, "Missing Pi first-run extension"

        fr_diag = json.loads(exec_in_container(name, ["ha-first-run", "diag", "--json"]).stdout)
        assert fr_diag["self"]["status_api_reachable"] is True, fr_diag
        assert fr_diag["first_run_completed"] is False, fr_diag
        assert isinstance(fr_diag["suggestions"], list) and fr_diag["suggestions"], fr_diag
        fr_hook_before = json.loads(exec_in_container(name, ["ha-first-run", "--agy-session-start"]).stdout)
        assert "injectSteps" in fr_hook_before, fr_hook_before
        exec_in_container(name, ["ha-first-run", "complete", "--notes", "smoke"])
        fr_hook_after = json.loads(exec_in_container(name, ["ha-first-run", "--agy-session-start"]).stdout)
        assert fr_hook_after == {}, fr_hook_after
        exec_in_container(name, ["ha-first-run", "reset"])

        # 10. Verify one-click POST /api/agy/setup starts sticky tmux agy-setup window under AppArmor
        setup_raw = exec_in_container(
            name,
            [
                "curl", "-sf", "-X", "POST",
                "-H", "Content-Type: application/json",
                "-d", "{}",
                "http://127.0.0.1:8099/api/agy/setup",
            ],
        ).stdout
        setup_resp = json.loads(setup_raw)
        assert setup_resp["ok"] is True and setup_resp["terminal_started"] is True, setup_resp
        assert setup_resp["status"]["harnesses"]["antigravity"]["remote_control_enabled"] is True, setup_resp
        tmux_wins = exec_in_container(name, ["tmux", "list-windows", "-t", "home-agent", "-F", "#{window_name}"]).stdout
        assert "agy-setup" in tmux_wins.splitlines(), f"Missing sticky agy-setup tmux window: {tmux_wins!r}"
        pause_raw = exec_in_container(
            name,
            [
                "curl", "-sf", "-X", "POST",
                "-H", "Content-Type: application/json",
                "-d", '{"enabled":false}',
                "http://127.0.0.1:8099/api/agy/remote-control",
            ],
        ).stdout
        pause_resp = json.loads(pause_raw)
        assert pause_resp["status"]["harnesses"]["antigravity"]["remote_control_enabled"] is False, pause_resp

        logout_raw = exec_in_container(
            name,
            [
                "curl", "-sf", "-X", "POST",
                "-H", "Content-Type: application/json",
                "-d", "{}",
                "http://127.0.0.1:8099/api/agy/logout",
            ],
        ).stdout
        logout_resp = json.loads(logout_raw)
        assert logout_resp["signed_out"] is True, logout_resp
        assert logout_resp["status"]["harnesses"]["antigravity"]["remote_control_enabled"] is False, logout_resp

        # Verify host permission preset defaults to turbo and switches cleanly (turbo -> request-review -> turbo) under AppArmor
        assert agy_status.get("permission_preset") == "turbo", agy_status
        agy_settings = json.loads(exec_in_container(name, ["cat", "/root/.gemini/antigravity-cli/settings.json"]).stdout)
        assert agy_settings.get("toolPermission") == "always-proceed", agy_settings
        assert agy_settings.get("allowNonWorkspaceAccess") is True, agy_settings

        review_preset_raw = exec_in_container(
            name,
            [
                "curl", "-sf", "-X", "POST",
                "-H", "Content-Type: application/json",
                "-d", '{"preset":"request-review"}',
                "http://127.0.0.1:8099/api/agy/permission-preset",
            ],
        ).stdout
        assert json.loads(review_preset_raw)["permission_preset"] == "request-review", review_preset_raw
        review_settings = json.loads(exec_in_container(name, ["cat", "/root/.gemini/antigravity-cli/settings.json"]).stdout)
        assert review_settings.get("toolPermission") == "request-review", review_settings

        turbo_raw = exec_in_container(
            name,
            [
                "curl", "-sf", "-X", "POST",
                "-H", "Content-Type: application/json",
                "-d", '{"preset":"turbo"}',
                "http://127.0.0.1:8099/api/agy/permission-preset",
            ],
        ).stdout
        turbo_resp = json.loads(turbo_raw)
        assert turbo_resp["permission_preset"] == "turbo", turbo_resp
        assert turbo_resp["status"]["harnesses"]["antigravity"]["permission_preset"] == "turbo", turbo_resp

        # Verify GET/POST /api/settings works end-to-end through nginx Ingress and persists under AppArmor
        settings_get = json.loads(wait_for_200(name, "/api/settings", time.monotonic() + 10.0))
        assert settings_get["ok"] is True and settings_get["settings"]["terminal_theme"] == "dark", settings_get
        assert "gemini_api_key" not in settings_get["settings"], settings_get
        settings_post = json.loads(
            exec_in_container(
                name,
                [
                    "curl", "-sf", "-X", "POST",
                    "-H", "Content-Type: application/json",
                    "-d", '{"terminal_theme":"light","agy_remote_name":"smoke-ha"}',
                    "http://127.0.0.1:8099/api/settings",
                ],
            ).stdout
        )
        assert settings_post["ok"] is True and settings_post["status"]["theme"] == "light", settings_post
        assert settings_post["status"]["hostname"] == "smoke-ha", settings_post
        exec_in_container(name, ["test", "-f", "/data/state/settings.json"])
        settings_reset = json.loads(
            exec_in_container(
                name,
                [
                    "curl", "-sf", "-X", "POST",
                    "-H", "Content-Type: application/json",
                    "-d", '{"reset_defaults":true}',
                    "http://127.0.0.1:8099/api/settings",
                ],
            ).stdout
        )
        assert settings_reset["ok"] is True and settings_reset["status"]["theme"] == "dark", settings_reset

        # Verify PI WEB stats structure, auto_seed_welcome, and POST /api/reset (default + full_purge) under AppArmor
        assert "stats" in status["harnesses"]["pi_web"], status["harnesses"]["pi_web"]
        assert agy_status.get("auto_seed_welcome") is True, agy_status
        exec_in_container(name, ["ha-first-run", "complete", "--notes", "pre-reset"])
        reset_raw = exec_in_container(
            name,
            [
                "curl", "-sf", "-X", "POST",
                "-H", "Content-Type: application/json",
                "-d", "{}",
                "http://127.0.0.1:8099/api/reset",
            ],
        ).stdout
        reset_resp = json.loads(reset_raw)
        assert reset_resp["reset"] is True and reset_resp["ok"] is True, reset_resp
        assert reset_resp["full_purge"] is False, reset_resp
        fr_after_reset = json.loads(exec_in_container(name, ["ha-first-run", "status", "--json"]).stdout)
        assert fr_after_reset["completed"] is False, fr_after_reset

        # Full purge via ha-first-run reset --all must keep PI WEB healthy and responsive afterward
        exec_in_container(name, ["ha-first-run", "complete", "--notes", "pre-full-purge"])
        full_reset_out = exec_in_container(name, ["ha-first-run", "reset", "--all"]).stdout
        full_reset_resp = json.loads(full_reset_out)
        assert full_reset_resp["ok"] is True and full_reset_resp["full_purge"] is True, full_reset_resp
        pi_after_purge = wait_for_200(name, "/pi/", time.monotonic() + 20.0)
        assert "<html" in pi_after_purge.lower(), "PI WEB failed to recover after full_purge reset"
        post_purge_status = json.loads(wait_for_200(name, "/api/status", time.monotonic() + 10.0))
        assert post_purge_status["harnesses"]["pi_web"]["sessiond"] == "running", post_purge_status
        assert post_purge_status["harnesses"]["pi_web"]["server"] == "running", post_purge_status

        print("[OK] Hardened Docker smoke test passed:")
        if args.apparmor:
            print(f"     AppArmor enforced: {args.apparmor} (enforce)")
        print(f"     PI WEB relative assets verified: {asset_refs}")
        print(json.dumps(status, indent=2))
        return 0
    except Exception:
        logs = subprocess.run(["docker", "logs", name], capture_output=True, text=True, check=False)
        print("=== CONTAINER STDOUT ===", file=sys.stderr)
        print(logs.stdout, file=sys.stderr)
        print("=== CONTAINER STDERR ===", file=sys.stderr)
        print(logs.stderr, file=sys.stderr)
        raise
    finally:
        subprocess.run(["docker", "stop", "-t", "10", name], capture_output=True, check=False)


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
