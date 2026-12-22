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
import urllib.request
from typing import Any, Callable

from browser_discovery import probe_browser_status
from config import VALID_AGY_PERMISSION_PRESETS, AppOptions, read_json_safe, write_json_atomic
from provision import RuntimePaths, apply_agy_permission_preset, resolve_agy_permission_preset

LOG = logging.getLogger("home-agent.supervisor")
HUB_TOKEN_RE = re.compile(r"http://(?:localhost|127\.0\.0\.1):(\d+)/#t=([A-Za-z0-9_-]+)")


ANSI_RE = re.compile(r"\x1b\[[0-9;]*[A-Za-z]")
SIGNED_IN_AS_PARENS_RE = re.compile(r"(?i)signed in as[:\s]+(.+?)\s*\(([^()]+)\)\s*\.?$")
SIGNED_IN_AS_RE = re.compile(r"(?i)(?:signed in as|authenticated as)[:\s]+([^\s(][^\r\n]*?)\s*\.?$")
SIGNED_IN_METHOD_RE = re.compile(r"(?i)signed in\s*\(([^()]+)\)\s*\.?$")
ACTIVE_TURNS_RE = re.compile(r"(?i)^\s*active turns:\s*(\d+)\b")
SERVER_STATUS_RE = re.compile(r"(?i)^\s*status:\s*([a-z0-9_-]+)")


def _strip_ansi(text: str) -> str:
    return ANSI_RE.sub("", text)


def parse_agy_login_status(text: str) -> tuple[str, str]:
    """Extract (account, auth_method) from `agy login --status` output if present."""
    clean = _strip_ansi(text or "")
    for raw_line in clean.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        m = SIGNED_IN_AS_PARENS_RE.search(line)
        if m:
            return m.group(1).strip(), m.group(2).strip()
        m = SIGNED_IN_AS_RE.search(line)
        if m:
            return m.group(1).strip(), ""
        m = SIGNED_IN_METHOD_RE.search(line)
        if m:
            return "", m.group(1).strip()
    return "", ""


def parse_agy_conversations(text: str) -> dict[str, int] | None:
    """Parse `agy conversations list --limit 0` into conversation counts."""
    clean = _strip_ansi(text or "")
    lowered = clean.lower()
    if "no saved conversations found" in lowered:
        return {"total": 0, "active": 0, "waiting": 0}

    lines = clean.splitlines()
    header_idx = -1
    status_start = -1
    title_start = -1
    for i, line in enumerate(lines):
        if re.search(r"\bID\b", line) and re.search(r"\bSTATUS\b", line):
            header_idx = i
            status_start = line.find("STATUS")
            title_start = line.find("TITLE")
            break
    if header_idx < 0:
        return None

    total = 0
    active = 0
    waiting = 0
    for raw_line in lines[header_idx + 1 :]:
        stripped = raw_line.strip()
        if not stripped:
            continue
        if set(stripped) <= {"-", "─", "═", " "}:
            continue
        lower = stripped.lower()
        if lower.startswith(("total", "showing ", "run ")):
            continue
        # Data rows start with a conversation ID token
        first_token = stripped.split(None, 1)[0]
        if len(first_token) < 4:
            continue
        total += 1
        status_cell = ""
        if status_start >= 0 and len(raw_line) > status_start:
            end = title_start if title_start > status_start else len(raw_line)
            status_cell = raw_line[status_start:end].strip().lower()
        else:
            status_cell = lower
        if "waiting" in status_cell:
            waiting += 1
            active += 1
        elif "running" in status_cell or "active" in status_cell:
            active += 1

    return {"total": total, "active": active, "waiting": waiting}


def parse_agy_server_status(text: str) -> dict[str, Any]:
    """Parse `agy server status` output for server state and active turns."""
    clean = _strip_ansi(text or "")
    result: dict[str, Any] = {}
    for line in clean.splitlines():
        m_status = SERVER_STATUS_RE.match(line)
        if m_status:
            result["server_status"] = m_status.group(1).lower()
        m_turns = ACTIVE_TURNS_RE.match(line)
        if m_turns:
            result["active_turns"] = int(m_turns.group(1))
    return result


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


def probe_agy_auth(env: dict[str, str], timeout: float = 10.0) -> dict[str, Any]:
    """Check Antigravity CLI sign-in status and parse account info if printed."""
    try:
        res = subprocess.run(
            ["agy", "login", "--status"],
            env=env,
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        )
        if res.returncode == 0:
            account, auth_method = parse_agy_login_status((res.stdout or "") + "\n" + (res.stderr or ""))
            return {"signed_in": True, "account": account, "auth_method": auth_method}
    except Exception:
        pass
    return {"signed_in": False, "account": "", "auth_method": ""}


def check_agy_signed_in(env: dict[str, str], timeout: float = 10.0) -> bool:
    return bool(probe_agy_auth(env, timeout=timeout)["signed_in"])


def probe_agy_stats(env: dict[str, str], timeout: float = 6.0) -> dict[str, Any]:
    """Collect directly available Antigravity conversation and server stats."""
    stats: dict[str, Any] = {
        "conversations_total": None,
        "conversations_active": None,
        "conversations_waiting": None,
        "active_turns": None,
    }
    try:
        res = subprocess.run(
            ["agy", "conversations", "list", "--limit", "0", "--sort", "age"],
            env=env,
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        )
        if res.returncode == 0:
            parsed = parse_agy_conversations((res.stdout or "") + "\n" + (res.stderr or ""))
            if parsed is not None:
                stats["conversations_total"] = parsed["total"]
                stats["conversations_active"] = parsed["active"]
                stats["conversations_waiting"] = parsed["waiting"]
    except Exception:
        pass

    try:
        res = subprocess.run(
            ["agy", "server", "status"],
            env=env,
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        )
        if res.returncode == 0:
            srv = parse_agy_server_status((res.stdout or "") + "\n" + (res.stderr or ""))
            if "active_turns" in srv:
                stats["active_turns"] = srv["active_turns"]
    except Exception:
        pass

    return stats


def parse_pi_web_status(snapshot: Any) -> dict[str, int] | None:
    """Parse PI WEB /api/status machine status snapshot into session activity counts."""
    if not isinstance(snapshot, dict):
        return None
    sessions = snapshot.get("sessions")
    if not isinstance(sessions, dict):
        return None
    active = 0
    waiting = 0
    unread = 0
    for flags in sessions.values():
        if not isinstance(flags, dict):
            continue
        is_working = bool(flags.get("core:working"))
        is_waiting = bool(flags.get("core:intervention-required"))
        is_unread = bool(flags.get("core:unread"))
        if is_waiting:
            waiting += 1
        if is_working or is_waiting:
            active += 1
        if is_unread:
            unread += 1
    return {
        "sessions_active": active,
        "sessions_waiting": waiting,
        "sessions_unread": unread,
    }


def probe_pi_web_stats(
    pi_state_dir: pathlib.Path,
    *,
    base_url: str = "http://127.0.0.1:8504",
    timeout: float = 3.0,
) -> dict[str, Any]:
    """Collect directly available PI WEB live session, saved thread, and project stats."""
    stats: dict[str, Any] = {
        "sessions_active": None,
        "sessions_waiting": None,
        "sessions_unread": None,
        "sessions_total": None,
        "projects_total": None,
    }

    try:
        req = urllib.request.Request(f"{base_url.rstrip('/')}/api/status", headers={"Accept": "application/json"})
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            parsed = parse_pi_web_status(json.loads(resp.read().decode("utf-8")))
            if parsed is not None:
                stats.update(parsed)
    except Exception:
        pass

    try:
        req = urllib.request.Request(f"{base_url.rstrip('/')}/api/projects", headers={"Accept": "application/json"})
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            projects_payload = json.loads(resp.read().decode("utf-8"))
            if isinstance(projects_payload, list):
                stats["projects_total"] = len(projects_payload)
            elif isinstance(projects_payload, dict) and isinstance(projects_payload.get("projects"), list):
                stats["projects_total"] = len(projects_payload["projects"])
    except Exception:
        pass

    try:
        sessions_root = pi_state_dir / "agent" / "sessions"
        if sessions_root.is_dir():
            stats["sessions_total"] = sum(1 for p in sessions_root.rglob("*.jsonl") if p.is_file())
        else:
            stats["sessions_total"] = 0
    except OSError:
        pass

    return stats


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
        self.agy_account = ""
        self.agy_auth_method = ""
        self.agy_stats: dict[str, Any] = {
            "conversations_total": None,
            "conversations_active": None,
            "conversations_waiting": None,
            "active_turns": None,
        }
        self.agy_last_auth_check = 0.0
        self.agy_last_stats_check = 0.0
        self._agy_stats_probing = False
        self._agy_fast_poll_until = 0.0
        self.pi_web_stats: dict[str, Any] = {
            "sessions_active": None,
            "sessions_waiting": None,
            "sessions_unread": None,
            "sessions_total": None,
            "projects_total": None,
        }
        self.pi_web_last_stats_check = 0.0
        self._pi_web_stats_probing = False
        self.agy_hub_ready = False
        self._agy_hub_token = ""
        self._agy_rc_state_file = paths.state_dir / "agy-remote-control.json"
        self._agy_preset_state_file = paths.state_dir / "agy-permission-preset.json"
        self.agy_remote_enabled = self._load_agy_remote_enabled()
        self.agy_permission_preset = resolve_agy_permission_preset(options, paths)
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

    def _agy_rc_cmd(self) -> list[str]:
        if self.agy_permission_preset == "turbo":
            return ["agy", "--dangerously-skip-permissions", "--remote-control", "server", "run"]
        return ["agy", "--remote-control", "server", "run"]

    def _ensure_agy_rc_proc(self) -> ManagedProcess:
        desired_cmd = self._agy_rc_cmd()
        if self.agy_rc_proc is None or self.agy_rc_proc.cmd != desired_cmd:
            self.agy_rc_proc = ManagedProcess(
                "agy-remote-control",
                desired_cmd,
                cwd=self.options.working_directory,
                env=self.base_env,
            )
        return self.agy_rc_proc

    def set_agy_permission_preset(self, preset: str) -> dict[str, Any]:
        """Update the host-default Antigravity permission preset at runtime and restart Remote Control if live."""
        clean = str(preset or "").strip().lower()
        if clean not in VALID_AGY_PERMISSION_PRESETS:
            raise ValueError(f"Unsupported permission preset: {preset!r}")

        apply_agy_permission_preset(self.options, self.paths, clean)
        try:
            write_json_atomic(
                self._agy_preset_state_file,
                {"preset": clean, "base_option": self.options.agy_permission_preset},
                mode=0o600,
            )
        except OSError as exc:
            LOG.warning("Could not persist agy-permission-preset state: %s", exc)

        old_proc: ManagedProcess | None = None
        restart_needed = False
        with self.lock:
            changed = self.agy_permission_preset != clean
            self.agy_permission_preset = clean
            if changed and self.agy_rc_proc is not None:
                old_proc = self.agy_rc_proc
                self.agy_rc_proc = None
                restart_needed = self.agy_remote_enabled and self.agy_signed_in

        if old_proc is not None:
            old_proc.stop(grace_s=4.0)

        if restart_needed:
            now = time.monotonic()
            with self.lock:
                proc = self._ensure_agy_rc_proc()
                proc.tripped = False
                proc.fast_fails = 0
                proc.next_start_at = 0.0
                proc.tick(now)

        return {
            "ok": True,
            "permission_preset": clean,
            "status": self.status_snapshot(),
        }

    def _empty_agy_stats(self) -> dict[str, Any]:
        return {
            "conversations_total": None,
            "conversations_active": None,
            "conversations_waiting": None,
            "active_turns": None,
        }

    def _apply_agy_auth_locked(self, auth: dict[str, Any], now: float) -> tuple[bool, bool]:
        prev = self.agy_signed_in
        signed_in = bool(auth.get("signed_in"))
        self.agy_signed_in = signed_in
        self.agy_account = str(auth.get("account") or "") if signed_in else ""
        self.agy_auth_method = str(auth.get("auth_method") or "") if signed_in else ""
        self.agy_last_auth_check = now
        if not signed_in:
            self.agy_stats = self._empty_agy_stats()
            self.agy_last_stats_check = 0.0
        elif not prev:
            self.agy_last_stats_check = 0.0
        return prev, signed_in

    def set_agy_remote_enabled(self, enabled: bool) -> dict[str, Any]:
        """Enable or disable Antigravity Remote Control at runtime and persist across restarts."""
        try:
            write_json_atomic(self._agy_rc_state_file, {"enabled": bool(enabled)}, mode=0o600)
        except OSError as exc:
            LOG.warning("Could not persist agy-remote-control state: %s", exc)

        auth = probe_agy_auth(self.base_env)
        now = time.monotonic()
        with self.lock:
            self.agy_remote_enabled = bool(enabled)
            _, signed_in = self._apply_agy_auth_locked(auth, now)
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

    def sign_out_agy(self) -> dict[str, Any]:
        """Sign out of Google Antigravity, stop Remote Control, and clear cached auth/stats."""
        try:
            write_json_atomic(self._agy_rc_state_file, {"enabled": False}, mode=0o600)
        except OSError as exc:
            LOG.warning("Could not persist agy-remote-control state on sign-out: %s", exc)

        with self.lock:
            self.agy_remote_enabled = False
            self._agy_fast_poll_until = 0.0
            rc_proc = self.agy_rc_proc

        if rc_proc is not None:
            rc_proc.stop(grace_s=4.0)

        try:
            subprocess.run(
                ["tmux", "kill-window", "-t", "home-agent:agy-setup"],
                env=self.base_env,
                capture_output=True,
                timeout=3.0,
                check=False,
            )
        except Exception:
            pass

        err_msg = ""
        try:
            res = subprocess.run(
                ["agy", "logout"],
                env=self.base_env,
                capture_output=True,
                text=True,
                timeout=15.0,
                check=False,
            )
            if res.returncode != 0:
                detail = (res.stderr or res.stdout or "").strip()
                err_msg = detail[:200] if detail else f"agy logout exited with code {res.returncode}"
        except Exception as exc:
            err_msg = str(exc)

        auth = probe_agy_auth(self.base_env)
        now = time.monotonic()
        with self.lock:
            self._apply_agy_auth_locked(auth, now)
            signed_out = not self.agy_signed_in

        return {
            "ok": signed_out,
            "signed_out": signed_out,
            "error": "" if signed_out else (err_msg or "Still signed in after logout"),
            "status": self.status_snapshot(),
        }

    def trigger_agy_setup(self, *, force_login: bool = False) -> dict[str, Any]:
        """One-click Antigravity setup: opt in to Remote Control and launch sticky tmux login if needed."""
        auth = probe_agy_auth(self.base_env)
        now = time.monotonic()
        try:
            write_json_atomic(self._agy_rc_state_file, {"enabled": True}, mode=0o600)
        except OSError as exc:
            LOG.warning("Could not persist agy-remote-control state: %s", exc)

        with self.lock:
            self.agy_remote_enabled = True
            _, signed_in = self._apply_agy_auth_locked(auth, now)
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
        env["GIT_CONFIG_GLOBAL"] = str(self.paths.git_state / "config")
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
            '{"background":"#0b1120","foreground":"#e2e8f0","cursor":"#38bdf8"}'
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
            pi_server_proc = next((svc for svc in self.services if svc.name == "pi-web-server"), None)
            pi_uptime_s: int | None = None
            if pi_server_proc is not None and pi_server_proc.running and pi_server_proc.started_at > 0:
                pi_uptime_s = max(0, int(time.monotonic() - pi_server_proc.started_at))

            rc_state = "disabled"
            rc_uptime_s: int | None = None
            if self.agy_remote_enabled:
                if not self.agy_signed_in:
                    rc_state = "awaiting_login"
                elif self.agy_rc_proc is not None:
                    rc_state = self.agy_rc_proc.state()
                    if self.agy_rc_proc.running and self.agy_rc_proc.started_at > 0:
                        rc_uptime_s = max(0, int(time.monotonic() - self.agy_rc_proc.started_at))

            hub_state = "disabled"
            if self.options.enable_agy_hub:
                hub_state = self.agy_hub_proc.state() if self.agy_hub_proc else "stopped"

            stats_payload = dict(self.agy_stats)
            stats_payload["uptime_seconds"] = rc_uptime_s

            pi_stats_payload = dict(self.pi_web_stats)
            pi_stats_payload["uptime_seconds"] = pi_uptime_s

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
                        "stats": pi_stats_payload,
                    },
                    "antigravity": {
                        "signed_in": self.agy_signed_in,
                        "account": self.agy_account,
                        "auth_method": self.agy_auth_method,
                        "permission_preset": self.agy_permission_preset,
                        "remote_control_enabled": self.agy_remote_enabled,
                        "remote_control_state": rc_state,
                        "remote_url": "https://antigravity.google.com",
                        "hub_enabled": self.options.enable_agy_hub,
                        "hub_state": hub_state,
                        "hub_ready": self.agy_hub_ready,
                        "stats": stats_payload,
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

    def reset_onboarding(self) -> dict[str, Any]:
        """Reset Antigravity sign-in, runtime overrides, and first-run marker for clean onboarding tests."""
        signout = self.sign_out_agy()

        for state_file in (
            self._agy_rc_state_file,
            self._agy_preset_state_file,
            self.paths.state_dir / "first-run-completed.json",
        ):
            try:
                state_file.unlink(missing_ok=True)
            except OSError as exc:
                LOG.warning("Could not remove %s during reset: %s", state_file, exc)

        default_preset = self.options.agy_permission_preset
        try:
            apply_agy_permission_preset(self.options, self.paths, default_preset)
        except Exception as exc:
            LOG.warning("Could not reset Antigravity settings.json during reset: %s", exc)

        with self.lock:
            self.agy_permission_preset = default_preset
            self.agy_remote_enabled = False
            self.agy_rc_proc = None

        return {
            "ok": bool(signout.get("ok", True)),
            "reset": True,
            "error": str(signout.get("error") or ""),
            "status": self.status_snapshot(),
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

                if path == "/api/agy/permission-preset":
                    preset = str(data.get("preset") or "").strip().lower()
                    try:
                        result = supervisor.set_agy_permission_preset(preset)
                    except ValueError as exc:
                        self._send_json(400, {"ok": False, "error": str(exc)})
                        return
                    self._send_json(200, result)
                    return

                if path == "/api/agy/logout":
                    result = supervisor.sign_out_agy()
                    self._send_json(200, result)
                    return

                if path == "/api/reset":
                    result = supervisor.reset_onboarding()
                    self._send_json(200, result)
                    return

                self.send_response(404)
                self.end_headers()

            def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
                return

        self._http_server = http.server.ThreadingHTTPServer(("127.0.0.1", 8098), Handler)
        thread = threading.Thread(target=self._http_server.serve_forever, name="status-api", daemon=True)
        thread.start()
        LOG.info("Status/health API listening on 127.0.0.1:8098")

    def _maybe_probe_agy_stats(self, now: float) -> None:
        with self.lock:
            if not self.agy_signed_in or self._agy_stats_probing:
                return
            if self.agy_last_stats_check > 0.0 and now - self.agy_last_stats_check < 15.0:
                return
            self._agy_stats_probing = True
            self.agy_last_stats_check = now

        def _probe() -> None:
            try:
                stats = probe_agy_stats(self.base_env)
                with self.lock:
                    if self.agy_signed_in:
                        self.agy_stats = stats
            finally:
                with self.lock:
                    self._agy_stats_probing = False

        threading.Thread(target=_probe, name="agy-stats-probe", daemon=True).start()

    def _maybe_probe_pi_web_stats(self, now: float) -> None:
        with self.lock:
            if not self.options.enable_pi_web or self._pi_web_stats_probing:
                return
            if self.pi_web_last_stats_check > 0.0 and now - self.pi_web_last_stats_check < 15.0:
                return
            self._pi_web_stats_probing = True
            self.pi_web_last_stats_check = now

        def _probe() -> None:
            try:
                stats = probe_pi_web_stats(self.paths.pi_state)
                with self.lock:
                    self.pi_web_stats = stats
            finally:
                with self.lock:
                    self._pi_web_stats_probing = False

        threading.Thread(target=_probe, name="pi-web-stats-probe", daemon=True).start()

    def _tick_agy(self, now: float) -> None:
        if self.agy_hub_proc is not None:
            self.agy_hub_proc.tick(now)

        fast_poll = now < self._agy_fast_poll_until and not self.agy_signed_in
        check_interval = 2.0 if fast_poll else (60.0 if self.agy_signed_in else 15.0)
        if now - self.agy_last_auth_check >= check_interval:
            auth = probe_agy_auth(self.base_env)
            with self.lock:
                prev, signed_in = self._apply_agy_auth_locked(auth, now)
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

        if self.agy_signed_in:
            self._maybe_probe_agy_stats(now)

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
            "Home Agent ready (host=%s, default_ui=%s, pi_web=%s, agy_rc=%s, agy_preset=%s, agy_hub=%s)",
            self.hostname,
            self.options.default_ui,
            self.options.enable_pi_web,
            self.agy_remote_enabled,
            self.agy_permission_preset,
            self.options.enable_agy_hub,
        )

        while not self.stop_event.is_set():
            now = time.monotonic()
            for svc in self.services:
                svc.tick(now)
            self._tick_agy(now)
            self._maybe_probe_pi_web_stats(now)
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
