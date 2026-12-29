"""Idempotent, fault-isolated container provisioning for Home Agent."""

from __future__ import annotations

import logging
import os
import pathlib
import shlex
import shutil
import socket
import subprocess
from dataclasses import dataclass
from typing import Callable

from config import (
    DEFAULT_AGY_PERMISSION_PRESET,
    VALID_AGY_PERMISSION_PRESETS,
    AppOptions,
    read_json_safe,
    validate_npm_package_spec,
    write_json_atomic,
    write_text_atomic,
)

LOG = logging.getLogger("home-agent.provision")

DEFAULT_AGENTS_USER_CONTENT = (
    "# User Home Assistant Instructions\n\n"
    "Home Agent creates this file once and never overwrites it.\n"
    "Add house-specific conventions, entity naming rules, and safety preferences below.\n"
)


@dataclass(frozen=True)
class RuntimePaths:
    home_dir: pathlib.Path = pathlib.Path("/root")
    data_dir: pathlib.Path = pathlib.Path("/data")
    run_dir: pathlib.Path = pathlib.Path("/run/home-agent")
    share_dir: pathlib.Path = pathlib.Path("/usr/local/share/home-agent")
    mcp_launcher: pathlib.Path = pathlib.Path("/usr/local/bin/ha-mcp-launch")
    playwright_mcp_launcher: pathlib.Path = pathlib.Path("/usr/local/bin/ha-playwright-mcp-launch")
    hygiene_bin: pathlib.Path = pathlib.Path("/usr/local/bin/ha-public-hygiene")
    first_run_bin: pathlib.Path = pathlib.Path("/usr/local/bin/ha-first-run")

    @property
    def state_dir(self) -> pathlib.Path:
        return self.data_dir / "state"

    @property
    def gemini_state(self) -> pathlib.Path:
        return self.state_dir / "gemini"

    @property
    def pi_state(self) -> pathlib.Path:
        return self.state_dir / "pi"

    @property
    def agents_state(self) -> pathlib.Path:
        return self.state_dir / "agents"

    @property
    def pi_web_data(self) -> pathlib.Path:
        return self.state_dir / "pi-web"

    @property
    def pi_web_config_dir(self) -> pathlib.Path:
        return self.state_dir / "config-pi-web"

    @property
    def gh_state(self) -> pathlib.Path:
        return self.state_dir / "gh"

    @property
    def git_state(self) -> pathlib.Path:
        return self.state_dir / "git"

    @property
    def npm_global_dir(self) -> pathlib.Path:
        return self.state_dir / "npm-global"


def run_step(name: str, fn: Callable[[], None]) -> bool:
    """Execute a provisioning step without letting failures block the UI/terminal."""
    try:
        fn()
        LOG.info("Step succeeded: %s", name)
        return True
    except Exception as exc:  # pragma: no cover - defensive boot guard
        LOG.warning("Step failed (%s): %s — continuing startup", name, exc)
        return False


def _migrate_dir_contents(src_dir: pathlib.Path, dst_dir: pathlib.Path) -> None:
    """Copy non-conflicting files from an existing real directory into persistent storage before symlinking."""
    for child in src_dir.iterdir():
        dest = dst_dir / child.name
        if dest.exists() or dest.is_symlink():
            if child.is_dir() and not child.is_symlink() and dest.is_dir() and not dest.is_symlink():
                _migrate_dir_contents(child, dest)
            continue
        try:
            if child.is_symlink():
                dest.symlink_to(os.readlink(child))
            elif child.is_dir():
                shutil.copytree(child, dest, symlinks=True)
            else:
                shutil.copy2(child, dest)
        except OSError as exc:
            LOG.warning("Could not migrate %s -> %s: %s", child, dest, exc)


def _ensure_symlink(link_path: pathlib.Path, target_path: pathlib.Path) -> None:
    target_path.mkdir(parents=True, exist_ok=True)
    link_path.parent.mkdir(parents=True, exist_ok=True)
    if link_path.is_symlink():
        if link_path.resolve() == target_path.resolve():
            return
        link_path.unlink()
    elif link_path.exists():
        if link_path.is_dir():
            _migrate_dir_contents(link_path, target_path)
            shutil.rmtree(link_path)
        else:
            link_path.unlink()
    link_path.symlink_to(target_path)


def setup_persistent_links(paths: RuntimePaths) -> None:
    """Bind all agent credentials and state to persistent /data/state storage."""
    paths.run_dir.mkdir(parents=True, exist_ok=True)
    os.chmod(paths.run_dir, 0o700)
    paths.state_dir.mkdir(parents=True, exist_ok=True)
    os.chmod(paths.state_dir, 0o700)
    paths.npm_global_dir.mkdir(parents=True, exist_ok=True)

    _ensure_symlink(paths.home_dir / ".gemini", paths.gemini_state)
    _ensure_symlink(paths.home_dir / ".pi", paths.pi_state)
    _ensure_symlink(paths.home_dir / ".agents", paths.agents_state)
    _ensure_symlink(paths.home_dir / ".pi-web", paths.pi_web_data)
    _ensure_symlink(paths.home_dir / ".config" / "pi-web", paths.pi_web_config_dir)
    _ensure_symlink(paths.home_dir / ".config" / "gh", paths.gh_state)
    _ensure_symlink(paths.home_dir / ".config" / "git", paths.git_state)

    for private_dir in (
        paths.gemini_state,
        paths.pi_state,
        paths.pi_web_config_dir,
        paths.gh_state,
        paths.git_state,
    ):
        try:
            os.chmod(private_dir, 0o700)
        except OSError:
            pass


def sync_agent_instructions(options: AppOptions, paths: RuntimePaths) -> None:
    """Write live-HA instructions and link them into both AGY and Pi user scopes."""
    work_dir = pathlib.Path(options.working_directory)
    work_dir.mkdir(parents=True, exist_ok=True)
    ha_meta_dir = work_dir / ".home-agent"
    ha_meta_dir.mkdir(parents=True, exist_ok=True)

    template_path = paths.share_dir / "AGENTS.template.md"
    template_body = template_path.read_text(encoding="utf-8") if template_path.is_file() else "# Home Agent\n"

    user_file = ha_meta_dir / "AGENTS.user.md"
    if not user_file.exists():
        write_text_atomic(user_file, DEFAULT_AGENTS_USER_CONTENT, mode=0o644)

    user_body = user_file.read_text(encoding="utf-8").strip()
    combined = f"{template_body.rstrip()}\n\n---\n\n{user_body}\n"

    generated = ha_meta_dir / "AGENTS.md"
    write_text_atomic(generated, combined, mode=0o644)

    # Wire user-level instruction files for both Antigravity CLI and Pi Coding Agent
    agy_gemini_md = paths.gemini_state / "GEMINI.md"
    write_text_atomic(agy_gemini_md, combined, mode=0o644)

    pi_agents_md = paths.pi_state / "agent" / "AGENTS.md"
    write_text_atomic(pi_agents_md, combined, mode=0o644)


def sync_bundled_skills(paths: RuntimePaths) -> None:
    """Install bundled portable Agent Skills for Antigravity, Pi, and ~/.agents/skills."""
    src_root = paths.share_dir / "skills"
    if not src_root.is_dir():
        return

    target_roots = (
        paths.gemini_state / "config" / "skills",
        paths.pi_state / "agent" / "skills",
        paths.agents_state / "skills",
    )
    for skill_dir in sorted(src_root.iterdir()):
        if not skill_dir.is_dir() or not (skill_dir / "SKILL.md").is_file():
            continue
        for dst_root in target_roots:
            dst_dir = dst_root / skill_dir.name
            dst_dir.parent.mkdir(parents=True, exist_ok=True)
            # Cleanly replace bundled skill dir so obsolete files from previous versions never linger
            if dst_dir.is_symlink():
                dst_dir.unlink()
            elif dst_dir.exists():
                shutil.rmtree(dst_dir)
            shutil.copytree(skill_dir, dst_dir)


def resolve_agy_permission_preset(paths: RuntimePaths) -> str:
    """Resolve the persisted Web UI host permission preset (defaulting to turbo)."""
    state_file = paths.state_dir / "agy-permission-preset.json"
    saved = read_json_safe(state_file, default={})
    if isinstance(saved, dict):
        preset = str(saved.get("preset") or "").strip().lower()
        if preset in VALID_AGY_PERMISSION_PRESETS:
            return preset
    return DEFAULT_AGY_PERMISSION_PRESET


def apply_agy_permission_preset(options: AppOptions, paths: RuntimePaths, preset: str) -> dict[str, object]:
    """Write Antigravity CLI settings.json reflecting the selected host permission preset."""
    if preset not in VALID_AGY_PERMISSION_PRESETS:
        raise ValueError(f"Unsupported Antigravity permission preset: {preset}")

    settings_path = paths.gemini_state / "antigravity-cli" / "settings.json"
    settings = read_json_safe(settings_path, default={})
    if not isinstance(settings, dict):
        settings = {}
    settings.setdefault("$schema", "https://antigravity.google/schemas/v1/settings.json")
    settings.setdefault("sharedServer", "attach")
    settings.pop("defaultMode", None)

    if preset == "turbo":
        settings["toolPermission"] = "always-proceed"
        settings["allowNonWorkspaceAccess"] = True
        settings["artifactReviewPolicy"] = "always-proceed"
        settings["enableTerminalSandbox"] = False
        # In Turbo mode, also auto-approve workspace edits unless user picked another explicit mode
        settings["agentMode"] = "accept-edits" if options.agy_default_mode == "default" else options.agy_default_mode
        trusted = settings.get("trustedWorkspaces")
        if not isinstance(trusted, list):
            trusted = []
        if options.working_directory and options.working_directory not in trusted:
            trusted = [*trusted, options.working_directory]
        settings["trustedWorkspaces"] = trusted
    elif preset == "auto":
        settings["toolPermission"] = "proceed-in-sandbox"
        settings["allowNonWorkspaceAccess"] = False
        settings["artifactReviewPolicy"] = "asks-for-review"
        settings["enableTerminalSandbox"] = True
        settings["agentMode"] = "auto" if options.agy_default_mode == "default" else options.agy_default_mode
    else:
        # Per https://antigravity.google/schemas/v1/settings.json, "" enforces default mode
        # (omitting agentMode defaults to "auto" on CLI 1.5.7+).
        settings["toolPermission"] = "request-review"
        settings["allowNonWorkspaceAccess"] = False
        settings["artifactReviewPolicy"] = "asks-for-review"
        settings["enableTerminalSandbox"] = False
        settings["agentMode"] = "" if options.agy_default_mode == "default" else options.agy_default_mode

    if options.agy_default_model:
        settings["model"] = options.agy_default_model
    else:
        settings.pop("model", None)
    write_json_atomic(settings_path, settings, mode=0o600)
    return settings


def configure_antigravity(options: AppOptions, paths: RuntimePaths) -> None:
    """Configure Antigravity CLI hostname, execution defaults, MCP servers, and lifecycle hooks."""
    remote_name = options.agy_remote_name or socket.gethostname()

    cfg_path = paths.gemini_state / "config" / "config.json"
    cfg = read_json_safe(cfg_path, default={})
    if not isinstance(cfg, dict):
        cfg = {}
    user_settings = cfg.get("userSettings")
    if not isinstance(user_settings, dict):
        user_settings = {}
    user_settings["cliRemoteControlHostname"] = remote_name
    cfg["userSettings"] = user_settings
    write_json_atomic(cfg_path, cfg, mode=0o600)

    effective_preset = resolve_agy_permission_preset(paths)
    apply_agy_permission_preset(options, paths, effective_preset)

    mcp_path = paths.gemini_state / "config" / "mcp_config.json"
    mcp = read_json_safe(mcp_path, default={})
    if not isinstance(mcp, dict):
        mcp = {}
    servers = mcp.get("mcpServers")
    if not isinstance(servers, dict):
        servers = {}
    servers["homeassistant"] = {
        "command": str(paths.mcp_launcher),
        "disabled": not options.enable_ha_mcp,
    }
    servers["playwright"] = {
        "command": str(paths.playwright_mcp_launcher),
        "disabled": not options.enable_playwright_mcp,
    }
    mcp["mcpServers"] = servers
    write_json_atomic(mcp_path, mcp, mode=0o600)

    hooks_path = paths.gemini_state / "config" / "hooks.json"
    hooks = read_json_safe(hooks_path, default={})
    if not isinstance(hooks, dict):
        hooks = {}
    hooks["public-hygiene-gate"] = {
        "PreToolUse": [
            {
                "matcher": "run_command",
                "hooks": [
                    {
                        "type": "command",
                        "command": f"{paths.hygiene_bin} --agy-pre-tool-use",
                        "timeout": 15,
                    }
                ],
            }
        ]
    }
    hooks["first-run-init"] = {
        "SessionStart": [
            {
                "type": "command",
                "command": f"{paths.first_run_bin} --agy-session-start",
                "timeout": 10,
            }
        ]
    }
    write_json_atomic(hooks_path, hooks, mode=0o600)


def configure_pi_and_web(options: AppOptions, paths: RuntimePaths) -> None:
    """Configure Pi Coding Agent MCP, bundled extensions, and PI WEB gateway settings."""
    pi_mcp_path = paths.pi_state / "agent" / "mcp.json"
    pi_mcp = read_json_safe(pi_mcp_path, default={})
    if not isinstance(pi_mcp, dict):
        pi_mcp = {}
    pi_mcp.setdefault("$schema", "https://pi.dev/schemas/mcp.schema.json")
    servers = pi_mcp.get("mcpServers")
    if not isinstance(servers, dict):
        servers = {}
    servers["homeassistant"] = {
        "command": str(paths.mcp_launcher),
        "args": [],
        "description": "Home Assistant entities, states, services, automations, and diagnostics",
        "enabled": options.enable_ha_mcp,
    }
    servers["playwright"] = {
        "command": str(paths.playwright_mcp_launcher),
        "args": [],
        "description": "Optional external Chromium CDP browser (off by default; prefer ha-browser CLI)",
        "enabled": options.enable_playwright_mcp,
    }
    pi_mcp["mcpServers"] = servers
    write_json_atomic(pi_mcp_path, pi_mcp, mode=0o600)

    ext_src_dir = paths.share_dir / "pi-extensions"
    if ext_src_dir.is_dir():
        ext_dst_dir = paths.pi_state / "agent" / "extensions"
        ext_dst_dir.mkdir(parents=True, exist_ok=True)
        for ext_src in sorted(ext_src_dir.glob("*.ts")):
            ext_dst = ext_dst_dir / ext_src.name
            write_text_atomic(ext_dst, ext_src.read_text(encoding="utf-8"), mode=0o644)

    pi_web_cfg_path = paths.pi_web_config_dir / "config.json"
    pi_web_cfg = read_json_safe(pi_web_cfg_path, default={})
    if not isinstance(pi_web_cfg, dict):
        pi_web_cfg = {}

    pi_web_cfg["host"] = "127.0.0.1"
    pi_web_cfg["port"] = 8504
    if options.pi_web_allowed_hosts:
        pi_web_cfg["hostAccess"] = {
            "mode": "restricted",
            "hosts": list(options.pi_web_allowed_hosts),
        }
    else:
        pi_web_cfg["hostAccess"] = {"mode": "any"}

    allowed_paths = [
        options.working_directory,
        "/homeassistant",
        "/share",
        "/media",
        "/addon_configs",
    ]
    raw_existing = (
        pi_web_cfg.get("pathAccess", {}).get("allowedPaths", [])
        if isinstance(pi_web_cfg.get("pathAccess"), dict)
        else []
    )
    existing_paths = [p.strip() for p in raw_existing if isinstance(p, str) and p.strip()] if isinstance(raw_existing, list) else []
    merged_paths = list(dict.fromkeys([*allowed_paths, *existing_paths]))
    pi_web_cfg["pathAccess"] = {"allowedPaths": merged_paths}
    pi_web_cfg.setdefault("spawnSessions", True)
    pi_web_cfg.setdefault("subsessions", True)

    write_json_atomic(pi_web_cfg_path, pi_web_cfg, mode=0o600)


def write_runtime_env(options: AppOptions, paths: RuntimePaths) -> None:
    """Write shell environment exports atomically (keeping secrets in a 0600 file under /run)."""
    shell_env = paths.run_dir / "shell.env"
    lines = [
        f"export HOME_AGENT_WORKDIR={shlex.quote(options.working_directory)}",
        f"export HOME_AGENT_THEME={shlex.quote(options.terminal_theme)}",
        f"export HOME_AGENT_PERSIST_TMUX={shlex.quote('1' if options.terminal_persistence else '0')}",
        f"export PI_WEB_DATA_DIR={shlex.quote(str(paths.pi_web_data))}",
        f"export PI_WEB_CONFIG={shlex.quote(str(paths.pi_web_config_dir / 'config.json'))}",
        f"export GIT_CONFIG_GLOBAL={shlex.quote(str(paths.git_state / 'config'))}",
        f"export npm_config_prefix={shlex.quote(str(paths.npm_global_dir))}",
        "export AGY_CLI_DISABLE_AUTO_UPDATE='1'",
        f"export HOME_AGENT_BROWSER_CDP_HOST={shlex.quote(options.browser_cdp_host)}",
        f"export HOME_AGENT_BROWSER_ALLOWED_HOSTS={shlex.quote(','.join(options.browser_allowed_hosts))}",
        f"export HOME_AGENT_BROWSER_ALLOW_EXTERNAL={shlex.quote('1' if options.browser_allow_external else '0')}",
        f"export HOME_AGENT_BROWSER_MAX_TABS={shlex.quote(str(options.browser_max_tabs))}",
    ]
    write_text_atomic(shell_env, "\n".join(lines) + "\n", mode=0o644)

    secrets_env = paths.run_dir / "secrets.env"
    if options.gemini_api_key:
        secret_content = f"export GEMINI_API_KEY={shlex.quote(options.gemini_api_key)}\n"
    else:
        secret_content = "unset GEMINI_API_KEY\n"
    write_text_atomic(secrets_env, secret_content, mode=0o600)


def install_extra_npm_packages(options: AppOptions, paths: RuntimePaths) -> None:
    """Install user-requested npm packages into persistent /data/state/npm-global."""
    if not options.extra_npm_packages:
        return
    valid_pkgs: list[str] = []
    for pkg in options.extra_npm_packages:
        if validate_npm_package_spec(pkg):
            valid_pkgs.append(pkg)
        else:
            LOG.warning("Skipping invalid extra npm package spec: %r", pkg)
    if not valid_pkgs:
        return
    env = os.environ.copy()
    env["npm_config_prefix"] = str(paths.npm_global_dir)
    cmd = ["npm", "install", "-g", "--no-fund", "--no-audit", "--", *valid_pkgs]
    LOG.info("Installing extra npm packages: %s", ", ".join(valid_pkgs))
    result = subprocess.run(cmd, env=env, capture_output=True, text=True, timeout=300, check=False)
    if result.returncode != 0:
        LOG.warning("Extra npm package install returned %d: %s", result.returncode, result.stderr.strip()[:400])


def render_nginx_config(options: AppOptions, paths: RuntimePaths) -> pathlib.Path:
    """Generate nginx reverse proxy config for Home Assistant Ingress on port 8099."""
    ui_root = paths.share_dir / "ui"
    nginx_conf_path = paths.run_dir / "nginx.conf"

    # Always serve the Home Agent switcher shell at `/` so Settings, Logs, and Antigravity
    # remain reachable; the frontend activates `options.default_ui` inside the tab bar.
    root_block = f"""
        location = / {{
            root {ui_root};
            try_files /index.html =404;
            add_header Cache-Control "no-store";
        }}
    """

    pi_web_block = ""
    if options.enable_pi_web:
        pi_web_block = """
        location = /pi {
            return 308 pi/$is_args$args;
        }
        location ^~ /pi/ {
            proxy_pass http://127.0.0.1:8504/;
            proxy_http_version 1.1;
            proxy_set_header Host $http_host;
            proxy_set_header Origin $http_origin;
            proxy_set_header X-Forwarded-Proto $scheme;
            proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
            proxy_set_header Authorization $http_authorization;
            proxy_set_header Cookie $http_cookie;
            proxy_set_header Upgrade $http_upgrade;
            proxy_set_header Connection $connection_upgrade;
            proxy_buffering off;
            proxy_read_timeout 3600s;
            proxy_send_timeout 3600s;
        }
        """
    else:
        pi_web_block = """
        location ^~ /pi {
            default_type application/json;
            return 503 '{"error":"PI WEB is disabled in Home Agent settings"}';
        }
        """

    agy_hub_block = ""
    if options.enable_agy_hub:
        agy_hub_block = """
        location = /agy-hub {
            return 308 agy-hub/$is_args$args;
        }
        location ^~ /agy-hub/ {
            proxy_pass http://127.0.0.1:4400/;
            proxy_http_version 1.1;
            proxy_set_header Host 127.0.0.1:4400;
            proxy_set_header Upgrade $http_upgrade;
            proxy_set_header Connection $connection_upgrade;
            proxy_buffering off;
            proxy_read_timeout 3600s;
            proxy_send_timeout 3600s;
        }
        """
    else:
        agy_hub_block = """
        location ^~ /agy-hub {
            default_type application/json;
            return 503 '{"error":"Antigravity Local Hub is disabled in Home Agent settings"}';
        }
        """

    config_text = f"""worker_processes 1;
pid {paths.run_dir}/nginx.pid;
error_log /dev/stderr warn;

events {{
    worker_connections 1024;
}}

http {{
    include /etc/nginx/mime.types;
    default_type application/octet-stream;
    sendfile on;
    tcp_nopush on;
    keepalive_timeout 65;
    client_max_body_size 50m;
    access_log off;

    map $http_upgrade $connection_upgrade {{
        default upgrade;
        '' close;
    }}

    server {{
        listen 8099 default_server;
        absolute_redirect off;
        port_in_redirect off;

        # Restrict Ingress port strictly to Home Assistant Supervisor and local health checks.
        allow 172.30.32.2;
        allow 127.0.0.1;
        allow ::1;
        deny all;

        location = /healthz {{
            proxy_pass http://127.0.0.1:8098/healthz;
            proxy_http_version 1.1;
            proxy_set_header Host $http_host;
            add_header Cache-Control "no-store";
        }}

        location = /api/status {{
            proxy_pass http://127.0.0.1:8098/api/status;
            proxy_http_version 1.1;
            proxy_set_header Host $http_host;
            add_header Cache-Control "no-store";
        }}

        location = /api/logs {{
            proxy_pass http://127.0.0.1:8098/api/logs;
            proxy_http_version 1.1;
            proxy_set_header Host $http_host;
            add_header Cache-Control "no-store";
        }}

        location ^~ /api/agy/ {{
            proxy_pass http://127.0.0.1:8098/api/agy/;
            proxy_http_version 1.1;
            proxy_set_header Host $http_host;
            add_header Cache-Control "no-store";
        }}

        location ^~ /api/services/ {{
            proxy_pass http://127.0.0.1:8098/api/services/;
            proxy_http_version 1.1;
            proxy_set_header Host $http_host;
            add_header Cache-Control "no-store";
        }}

        location ^~ /api/browser/ {{
            proxy_pass http://127.0.0.1:8098/api/browser/;
            proxy_http_version 1.1;
            proxy_set_header Host $http_host;
            proxy_read_timeout 150s;
            add_header Cache-Control "no-store";
        }}

        location = /api/settings {{
            proxy_pass http://127.0.0.1:8098/api/settings;
            proxy_http_version 1.1;
            proxy_set_header Host $http_host;
            add_header Cache-Control "no-store";
        }}

        location = /api/reset {{
            proxy_pass http://127.0.0.1:8098/api/reset;
            proxy_http_version 1.1;
            proxy_set_header Host $http_host;
            proxy_read_timeout 120s;
            add_header Cache-Control "no-store";
        }}

        location = /agy-hub-launch {{
            proxy_pass http://127.0.0.1:8098/api/hub-redirect;
            proxy_http_version 1.1;
            proxy_set_header Host $http_host;
            add_header Cache-Control "no-store";
        }}

        location = /switcher {{
            return 302 switcher/;
        }}
        location ^~ /switcher/ {{
            alias {ui_root}/;
            index index.html;
            add_header Cache-Control "no-store";
        }}
        location ^~ /assets/ {{
            alias {ui_root}/assets/;
            add_header Cache-Control "public, max-age=3600";
        }}
{root_block}
{pi_web_block}
{agy_hub_block}
        location = /terminal {{
            return 308 terminal/$is_args$args;
        }}
        location ^~ /terminal/ {{
            proxy_pass http://127.0.0.1:7681/;
            proxy_http_version 1.1;
            proxy_set_header Host $http_host;
            proxy_set_header Upgrade $http_upgrade;
            proxy_set_header Connection $connection_upgrade;
            proxy_buffering off;
            proxy_read_timeout 3600s;
            proxy_send_timeout 3600s;
        }}
    }}
}}
"""
    write_text_atomic(nginx_conf_path, config_text, mode=0o644)
    return nginx_conf_path


def provision_all(
    options: AppOptions,
    paths: RuntimePaths = RuntimePaths(),
    *,
    skip_extra_npm: bool = False,
) -> pathlib.Path:
    """Run all boot provisioning steps safely, returning the nginx config path."""
    run_step("persistent state links", lambda: setup_persistent_links(paths))
    run_step("agent instructions", lambda: sync_agent_instructions(options, paths))
    run_step("bundled agent skills", lambda: sync_bundled_skills(paths))
    run_step("antigravity config", lambda: configure_antigravity(options, paths))
    run_step("pi & pi-web config", lambda: configure_pi_and_web(options, paths))
    run_step("runtime environment", lambda: write_runtime_env(options, paths))
    if not skip_extra_npm:
        run_step("extra npm packages", lambda: install_extra_npm_packages(options, paths))
    nginx_conf = paths.run_dir / "nginx.conf"
    run_step("nginx ingress config", lambda: render_nginx_config(options, paths))
    return nginx_conf
