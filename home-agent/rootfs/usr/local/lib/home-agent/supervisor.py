"""Multi-process supervisor and live status/health API for Home Agent."""

from __future__ import annotations

import http.server
import json
import logging
import os
import pathlib
import re
import signal
import socket
import subprocess
import threading
import time
from typing import Any, Callable

from browser_discovery import probe_browser_status
from config import AppOptions, read_json_safe, write_json_atomic
from provision import RuntimePaths

LOG = logging.getLogger("home-agent.supervisor")
HUB_TOKEN_RE = re.compile(r"http://(?:localhost|127\.0\.0\.1):(\d+)/#t=([A-Za-z0-9_-]+)")


def probe_version(cmd: list[str], timeout: float = 10.0) -> str:
    try:
        res = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, check=False)
        if res.returncode == 0:
            lines = (res.stdout or res.stderr).strip().splitlines()
            if lines:
                return lines[0]
    except Exception:
        pass
    return "unavailable"


def check_agy_signed_in(env: dict[str, str], timeout: float = 10.0) -> bool:
    try:
        res = subprocess.run(
            ["agy", "login", "--status"],
            env=env,
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        )
        return res.returncode == 0
    except Exception:
        return False


def stop_tmux_sessions(grace_s: float = 4.0) -> None:
    """Gracefully signal processes running inside tmux panes before killing the server."""
    try:
        res = subprocess.run(
            ["tmux", "list-panes", "-a", "-F", "#{pane_pid}"],
            capture_output=True,
            text=True,
            timeout=5.0,
            check=False,
        )
    except Exception:
        return

    if res.returncode != 0:
        return

    pane_pids = [int(p) for p in res.stdout.split() if p.isdigit()]
    for pid in pane_pids:
        try:
            subprocess.run(["pkill", "-TERM", "-P", str(pid)], capture_output=True, timeout=3.0, check=False)
            os.kill(pid, signal.SIGTERM)
        except OSError:
            pass

    deadline = time.monotonic() + grace_s
    while pane_pids and time.monotonic() < deadline:
        alive = []
        for pid in pane_pids:
            try:
                os.kill(pid, 0)
                alive.append(pid)
            except OSError:
                pass
        if not alive:
            break
        pane_pids = alive
        time.sleep(0.2)

    try:
        subprocess.run(["tmux", "kill-server"], capture_output=True, timeout=3.0, check=False)
    except Exception:
        pass


class ManagedProcess:
    """Supervise a child process with exponential backoff and optional circuit breaker."""

    def __init__(
        self,
        name: str,
        cmd: list[str],
        *,
        cwd: str | None = None,
        env: dict[str, str] | None = None,
        max_fast_fails: int | None = 5,
        fast_fail_window_s: float = 5.0,
        on_line: Callable[[str], None] | None = None,
    ) -> None:
        self.name = name
        self.cmd = cmd
        self.cwd = cwd
        self.env = env
        self.max_fast_fails = max_fast_fails
        self.fast_fail_window_s = fast_fail_window_s
        self.on_line = on_line

        self.proc: subprocess.Popen[str] | None = None
        self.started_at: float = 0.0
        self.next_start_at: float = 0.0
        self.backoff_s: float = 2.0
        self.fast_fails: int = 0
        self.tripped: bool = False
        self.last_exit_code: int | None = None
        self._reader: threading.Thread | None = None

    @property
    def running(self) -> bool:
        return self.proc is not None and self.proc.poll() is None

    def state(self) -> str:
        if self.running:
            return "running"
        if self.tripped:
            return "failed"
        if self.next_start_at > time.monotonic():
            return "restarting"
        return "stopped"

    def start(self) -> None:
        if self.running or self.tripped:
            return
        LOG.info("[%s] Starting: %s", self.name, " ".join(self.cmd))
        self.started_at = time.monotonic()
        stdout_target = subprocess.PIPE if self.on_line else None
        stderr_target = subprocess.STDOUT if self.on_line else None
        self.proc = subprocess.Popen(
            self.cmd,
            cwd=self.cwd,
            env=self.env,
            stdout=stdout_target,
            stderr=stderr_target,
            text=True,
            start_new_session=True,
        )
        if self.on_line and self.proc.stdout is not None:
            self._reader = threading.Thread(
                target=self._pump_output,
                args=(self.proc.stdout,),
                name=f"log-{self.name}",
                daemon=True,
            )
            self._reader.start()

    def _pump_output(self, stream: Any) -> None:
        try:
            for raw in stream:
                line = raw.rstrip("\r\n")
                if self.on_line:
                    self.on_line(line)
        except Exception:
            pass

    def tick(self, now: float | None = None) -> None:
        now = time.monotonic() if now is None else now
        if self.proc is not None:
            rc = self.proc.poll()
            if rc is None:
                if now - self.started_at >= 60.0:
                    self.backoff_s = 2.0
                    self.fast_fails = 0
                return
            self.last_exit_code = rc
            uptime = now - self.started_at
            self.proc = None
            if uptime < self.fast_fail_window_s:
                self.fast_fails += 1
            else:
                self.fast_fails = 0
                self.backoff_s = 2.0

            if self.max_fast_fails is not None and self.fast_fails >= self.max_fast_fails:
                self.tripped = True
                LOG.error(
                    "[%s] Exited %d times in <%.0fs (last rc=%s); halting restarts to avoid thrashing",
                    self.name,
                    self.fast_fails,
                    self.fast_fail_window_s,
                    rc,
                )
                return

            LOG.warning("[%s] Exited with code %s after %.1fs; restarting in %.0fs", self.name, rc, uptime, self.backoff_s)
            self.next_start_at = now + self.backoff_s
            self.backoff_s = min(60.0, self.backoff_s * 2.0)

        if not self.tripped and now >= self.next_start_at:
            self.start()

    def stop(self, grace_s: float = 5.0) -> None:
        if not self.proc:
            return
        if self.proc.poll() is not None:
            self.proc = None
            return
        LOG.info("[%s] Stopping (pid=%d)", self.name, self.proc.pid)
        try:
            os.killpg(self.proc.pid, signal.SIGTERM)
        except ProcessLookupError:
            self.proc = None
            return
        deadline = time.monotonic() + grace_s
        while time.monotonic() < deadline:
            if self.proc.poll() is not None:
                self.proc = None
                return
            time.sleep(0.1)
        LOG.warning("[%s] Force-killing after %.1fs grace period", self.name, grace_s)
        try:
            os.killpg(self.proc.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        self.proc = None


class HomeAgentSupervisor:
    """Coordinate PI WEB, Antigravity Remote Control, optional Hub, ttyd, status API, and nginx."""

    def __init__(self, options: AppOptions, paths: RuntimePaths, nginx_conf: pathlib.Path) -> None:
        self.options = options
        self.paths = paths
        self.nginx_conf = nginx_conf
        self.stop_event = threading.Event()
        self.lock = threading.Lock()

        self.hostname = options.agy_remote_name or socket.gethostname()
        self.app_version = self._read_app_version()
        self.agy_version = probe_version(["agy", "--version"])
        self.pi_version = probe_version(["pi", "--version"])

        self.agy_signed_in = False
        self.agy_last_auth_check = 0.0
        self._agy_fast_poll_until = 0.0
        self.agy_hub_ready = False
        self._agy_hub_token = ""
        self._agy_rc_state_file = paths.state_dir / "agy-remote-control.json"
        self.agy_remote_enabled = self._load_agy_remote_enabled()
        self.browser_status: dict[str, Any] = {
            "state": "unknown",
            "slug": None,
            "endpoint": "",
            "version": "",
            "source": "override" if options.browser_cdp_host else "supervisor",
            "playwright_mcp_enabled": options.enable_playwright_mcp,
        }
        self.browser_last_check = 0.0

        self.base_env = self._build_env()
        self.services: list[ManagedProcess] = []
        self.ttyd_proc: ManagedProcess | None = None
        self.agy_rc_proc: ManagedProcess | None = None
        self.agy_hub_proc: ManagedProcess | None = None
        self._http_server: http.server.ThreadingHTTPServer | None = None

    def _load_agy_remote_enabled(self) -> bool:
        if self.options.enable_agy_remote_control:
            return True
        saved = read_json_safe(self._agy_rc_state_file, default={})
        if isinstance(saved, dict) and isinstance(saved.get("enabled"), bool):
            return bool(saved["enabled"])
        return False

    def _ensure_agy_rc_proc(self) -> ManagedProcess:
        if self.agy_rc_proc is None:
            self.agy_rc_proc = ManagedProcess(
                "agy-remote-control",
                ["agy", "--remote-control", "server", "run"],
                cwd=self.options.working_directory,
                env=self.base_env,
            )
        return self.agy_rc_proc

    def set_agy_remote_enabled(self, enabled: bool) -> dict[str, Any]:
        """Enable or disable Antigravity Remote Control at runtime and persist across restarts."""
        try:
            write_json_atomic(self._agy_rc_state_file, {"enabled": bool(enabled)}, mode=0o600)
        except OSError as exc:
            LOG.warning("Could not persist agy-remote-control state: %s", exc)

        signed_in = check_agy_signed_in(self.base_env)
        now = time.monotonic()
        with self.lock:
            self.agy_remote_enabled = bool(enabled)
            self.agy_signed_in = signed_in
            self.agy_last_auth_check = now
            if enabled:
                self._agy_fast_poll_until = max(self._agy_fast_poll_until, now + 300.0)
                proc = self._ensure_agy_rc_proc()
                proc.tripped = False
                proc.fast_fails = 0
                proc.next_start_at = 0.0
                if signed_in:
                    proc.tick(now)
            elif self.agy_rc_proc is not None:
                self.agy_rc_proc.stop()
        return self.status_snapshot()

    def trigger_agy_setup(self, *, force_login: bool = False) -> dict[str, Any]:
        """One-click Antigravity setup: opt in to Remote Control and launch sticky tmux login if needed."""
        signed_in = check_agy_signed_in(self.base_env)
        now = time.monotonic()
        try:
            write_json_atomic(self._agy_rc_state_file, {"enabled": True}, mode=0o600)
        except OSError as exc:
            LOG.warning("Could not persist agy-remote-control state: %s", exc)

        with self.lock:
            self.agy_remote_enabled = True
            self.agy_signed_in = signed_in
            self.agy_last_auth_check = now
            self._agy_fast_poll_until = now + 300.0
            proc = self._ensure_agy_rc_proc()
            proc.tripped = False
            proc.fast_fails = 0
            proc.next_start_at = 0.0

        if signed_in and not force_login:
            proc.tick(now)
            return {
                "ok": True,
                "already_signed_in": True,
                "terminal_started": False,
                "status": self.status_snapshot(),
            }

        terminal_started = self._launch_sticky_agy_setup_tmux()
        return {
            "ok": True,
            "already_signed_in": signed_in,
            "terminal_started": terminal_started,
            "status": self.status_snapshot(),
        }

    def _launch_sticky_agy_setup_tmux(self) -> bool:
        """Start or focus a sticky tmux window running /usr/local/bin/ha-agy-setup."""
        setup_cmd = "/usr/local/bin/ha-agy-setup"
        workdir = self.options.working_directory
        try:
            has = subprocess.run(
                ["tmux", "has-session", "-t", "home-agent"],
                env=self.base_env,
                capture_output=True,
                timeout=5.0,
                check=False,
            )
            if has.returncode != 0:
                res = subprocess.run(
                    ["tmux", "new-session", "-d", "-s", "home-agent", "-n", "agy-setup", "-c", workdir, setup_cmd],
                    env=self.base_env,
                    capture_output=True,
                    text=True,
                    timeout=5.0,
                    check=False,
                )
                return res.returncode == 0

            # Replace any stale agy-setup window cleanly so a fresh login prompt starts right away
            subprocess.run(
                ["tmux", "kill-window", "-t", "home-agent:agy-setup"],
                env=self.base_env,
                capture_output=True,
                timeout=5.0,
                check=False,
            )
            res = subprocess.run(
                ["tmux", "new-window", "-t", "home-agent", "-n", "agy-setup", "-c", workdir, setup_cmd],
                env=self.base_env,
                capture_output=True,
                text=True,
                timeout=5.0,
                check=False,
            )
            subprocess.run(
                ["tmux", "select-window", "-t", "home-agent:agy-setup"],
                env=self.base_env,
                capture_output=True,
                timeout=5.0,
                check=False,
            )
            return res.returncode == 0
        except Exception as exc:
            LOG.warning("Failed to start sticky tmux agy-setup window: %s", exc)
            return False

    def _read_app_version(self) -> str:
        ver_file = pathlib.Path("/etc/home-agent-version")
        try:
            return ver_file.read_text(encoding="utf-8").strip() or "dev"
        except OSError:
            return "dev"

    def _build_env(self) -> dict[str, str]:
        env = os.environ.copy()
        env["HOME"] = str(self.paths.home_dir)
        env["PI_WEB_DATA_DIR"] = str(self.paths.pi_web_data)
        env["PI_WEB_CONFIG"] = str(self.paths.pi_web_config_dir / "config.json")
        env["PI_WEB_HOST"] = "127.0.0.1"
        env["PI_WEB_PORT"] = "8504"
        if self.options.pi_web_allowed_hosts:
            env["PI_WEB_HOST_ACCESS"] = json.dumps(
                {"mode": "restricted", "hosts": list(self.options.pi_web_allowed_hosts)}
            )
        else:
            env["PI_WEB_HOST_ACCESS"] = json.dumps({"mode": "any"})
        if self.options.gemini_api_key:
            env["GEMINI_API_KEY"] = self.options.gemini_api_key
        return env

    def _on_agy_hub_line(self, line: str) -> None:
        match = HUB_TOKEN_RE.search(line)
        if match:
            with self.lock:
                self.agy_hub_ready = True
                self._agy_hub_token = match.group(2)
            LOG.info("[agy-hub] Local Antigravity Web Hub is listening on port %s", match.group(1))
        elif line.strip():
            if "#t=" not in line:
                LOG.info("[agy-hub] %s", line)

    def _ttyd_cmd(self) -> list[str]:
        theme_json = (
            '{"background":"#0f172a","foreground":"#e2e8f0","cursor":"#38bdf8"}'
            if self.options.terminal_theme == "dark"
            else '{"background":"#ffffff","foreground":"#0f172a","cursor":"#0284c7"}'
        )
        return [
            "ttyd",
            "--interface",
            "127.0.0.1",
            "--port",
            "7681",
            "--writable",
            "--client-option",
            f"fontSize={self.options.terminal_font_size}",
            "--client-option",
            f"theme={theme_json}",
            "--client-option",
            "enableTrzsz=false",
            "--client-option",
            "enableSixel=false",
            "/usr/local/bin/home-agent-shell",
        ]

    def _init_services(self) -> None:
        workdir = self.options.working_directory

        if self.options.enable_pi_web:
            self.services.append(
                ManagedProcess("pi-web-sessiond", ["pi-web-sessiond"], cwd=workdir, env=self.base_env)
            )
            self.services.append(
                ManagedProcess("pi-web-server", ["pi-web-server"], cwd=workdir, env=self.base_env)
            )

        # Core fallback terminal and Ingress proxy keep recovering with capped backoff (never tripped permanently)
        self.ttyd_proc = ManagedProcess(
            "ttyd",
            self._ttyd_cmd(),
            cwd=workdir,
            env=self.base_env,
            max_fast_fails=None,
        )
        self.services.append(self.ttyd_proc)
        self.services.append(
            ManagedProcess(
                "nginx",
                ["nginx", "-g", "daemon off;", "-c", str(self.nginx_conf)],
                cwd=workdir,
                env=self.base_env,
                max_fast_fails=None,
            )
        )

        if self.agy_remote_enabled:
            self._ensure_agy_rc_proc()

        if self.options.enable_agy_hub:
            self.agy_hub_proc = ManagedProcess(
                "agy-hub",
                ["agy", "--hub", "--hub-port", "4400"],
                cwd=workdir,
                env=self.base_env,
                on_line=self._on_agy_hub_line,
            )

    def is_healthy(self) -> bool:
        return self.ttyd_proc is not None and self.ttyd_proc.running

    def hub_redirect_location(self) -> str | None:
        with self.lock:
            if self.options.enable_agy_hub and self._agy_hub_token:
                return f"agy-hub/#t={self._agy_hub_token}"
            return None

    def status_snapshot(self) -> dict[str, Any]:
        with self.lock:
            svc_map = {svc.name: svc.state() for svc in self.services}
            rc_state = "disabled"
            if self.agy_remote_enabled:
                if not self.agy_signed_in:
                    rc_state = "awaiting_login"
                elif self.agy_rc_proc is not None:
                    rc_state = self.agy_rc_proc.state()

            hub_state = "disabled"
            if self.options.enable_agy_hub:
                hub_state = self.agy_hub_proc.state() if self.agy_hub_proc else "stopped"

            return {
                "app_version": self.app_version,
                "hostname": self.hostname,
                "working_directory": self.options.working_directory,
                "default_ui": self.options.default_ui,
                "theme": self.options.terminal_theme,
                "versions": {
                    "agy": self.agy_version,
                    "pi": self.pi_version,
                },
                "harnesses": {
                    "pi_web": {
                        "enabled": self.options.enable_pi_web,
                        "sessiond": svc_map.get("pi-web-sessiond", "disabled"),
                        "server": svc_map.get("pi-web-server", "disabled"),
                    },
                    "antigravity": {
                        "signed_in": self.agy_signed_in,
                        "remote_control_enabled": self.agy_remote_enabled,
                        "remote_control_state": rc_state,
                        "remote_url": "https://antigravity.google.com",
                        "hub_enabled": self.options.enable_agy_hub,
                        "hub_state": hub_state,
                        "hub_ready": self.agy_hub_ready,
                    },
                    "terminal": {
                        "state": svc_map.get("ttyd", "stopped"),
                        "persistence": self.options.terminal_persistence,
                    },
                },
                "gemini_api_key_configured": bool(self.options.gemini_api_key),
                "ha_mcp_enabled": self.options.enable_ha_mcp,
                "browser": dict(self.browser_status),
            }

    def _start_status_api(self) -> None:
        supervisor = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def _send_json(self, status: int, payload: Any) -> None:
                body = json.dumps(payload).encode("utf-8")
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                self.wfile.write(body)

            def do_GET(self) -> None:  # noqa: N802
                path = self.path.split("?", 1)[0]
                if path == "/healthz":
                    healthy = supervisor.is_healthy()
                    body = b"ok\n" if healthy else b"degraded: terminal not running\n"
                    self.send_response(200 if healthy else 503)
                    self.send_header("Content-Type", "text/plain")
                    self.send_header("Content-Length", str(len(body)))
                    self.send_header("Cache-Control", "no-store")
                    self.end_headers()
                    self.wfile.write(body)
                    return

                if path == "/api/status":
                    self._send_json(200, supervisor.status_snapshot())
                    return

                if path == "/api/hub-redirect":
                    location = supervisor.hub_redirect_location()
                    if not location:
                        self.send_response(503)
                        self.send_header("Cache-Control", "no-store")
                        self.end_headers()
                        return
                    self.send_response(302)
                    self.send_header("Location", location)
                    self.send_header("Cache-Control", "no-store")
                    self.end_headers()
                    return

                self.send_response(404)
                self.end_headers()

            def do_POST(self) -> None:  # noqa: N802
                path = self.path.split("?", 1)[0]
                clen = int(self.headers.get("Content-Length", "0") or "0")
                raw = self.rfile.read(min(clen, 16384)) if clen > 0 else b""
                try:
                    data = json.loads(raw.decode("utf-8")) if raw else {}
                    if not isinstance(data, dict):
                        data = {}
                except Exception:
                    data = {}

                if path == "/api/agy/setup":
                    force_login = bool(data.get("force_login", False))
                    result = supervisor.trigger_agy_setup(force_login=force_login)
                    self._send_json(200, result)
                    return

                if path == "/api/agy/remote-control":
                    enabled = bool(data.get("enabled", True))
                    snap = supervisor.set_agy_remote_enabled(enabled)
                    self._send_json(200, {"ok": True, "status": snap})
                    return

                self.send_response(404)
                self.end_headers()

            def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
                return

        self._http_server = http.server.ThreadingHTTPServer(("127.0.0.1", 8098), Handler)
        thread = threading.Thread(target=self._http_server.serve_forever, name="status-api", daemon=True)
        thread.start()
        LOG.info("Status/health API listening on 127.0.0.1:8098")

    def _tick_agy(self, now: float) -> None:
        if self.agy_hub_proc is not None:
            self.agy_hub_proc.tick(now)

        fast_poll = now < self._agy_fast_poll_until and not self.agy_signed_in
        check_interval = 2.0 if fast_poll else (60.0 if self.agy_signed_in else 15.0)
        if now - self.agy_last_auth_check >= check_interval:
            signed_in = check_agy_signed_in(self.base_env)
            with self.lock:
                prev = self.agy_signed_in
                self.agy_signed_in = signed_in
                self.agy_last_auth_check = now
                remote_enabled = self.agy_remote_enabled
            if remote_enabled:
                if signed_in and not prev:
                    LOG.info("Antigravity CLI authentication detected; starting Remote Control server")
                    proc = self._ensure_agy_rc_proc()
                    proc.tripped = False
                    proc.fast_fails = 0
                    proc.next_start_at = 0.0
                elif not signed_in and prev:
                    LOG.warning("Antigravity CLI credentials no longer valid; pausing Remote Control server")
                    if self.agy_rc_proc is not None:
                        self.agy_rc_proc.stop()

        if self.agy_remote_enabled and self.agy_signed_in:
            self._ensure_agy_rc_proc().tick(now)

    def _tick_browser(self, now: float) -> None:
        if now - self.browser_last_check < 30.0:
            return
        self.browser_last_check = now

        def _probe() -> None:
            snapshot = probe_browser_status(self.options)
            with self.lock:
                self.browser_status = snapshot

        threading.Thread(target=_probe, name="browser-status-probe", daemon=True).start()

    def handle_signal(self, signum: int, _frame: Any) -> None:
        LOG.info("Received signal %d; initiating graceful shutdown", signum)
        self.stop_event.set()

    def run(self) -> int:
        signal.signal(signal.SIGTERM, self.handle_signal)
        signal.signal(signal.SIGINT, self.handle_signal)

        self._init_services()
        self._start_status_api()

        for svc in self.services:
            svc.start()
            if svc.name == "pi-web-sessiond":
                time.sleep(1.0)

        LOG.info(
            "Home Agent ready (host=%s, default_ui=%s, pi_web=%s, agy_rc=%s, agy_hub=%s)",
            self.hostname,
            self.options.default_ui,
            self.options.enable_pi_web,
            self.options.enable_agy_remote_control,
            self.options.enable_agy_hub,
        )

        while not self.stop_event.is_set():
            now = time.monotonic()
            for svc in self.services:
                svc.tick(now)
            self._tick_agy(now)
            self._tick_browser(now)
            self.stop_event.wait(2.0)

        self.shutdown()
        return 0

    def shutdown(self) -> None:
        LOG.info("Shutting down Home Agent services")
        if self.agy_rc_proc is not None:
            self.agy_rc_proc.stop(grace_s=6.0)
        if self.agy_hub_proc is not None:
            self.agy_hub_proc.stop(grace_s=4.0)
        # Gracefully stop processes inside detached tmux sessions before stopping ttyd
        if self.options.terminal_persistence:
            stop_tmux_sessions(grace_s=4.0)
        for svc in reversed(self.services):
            svc.stop(grace_s=4.0)
        if self._http_server is not None:
            self._http_server.shutdown()
            self._http_server.server_close()
        LOG.info("Shutdown complete")
