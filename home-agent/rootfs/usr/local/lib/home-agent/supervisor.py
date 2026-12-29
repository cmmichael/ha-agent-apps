"""Multi-process supervisor and live status/health API for Home Agent."""

from __future__ import annotations

import collections
import datetime
import http.server
import json
import logging
import os
import pathlib
import re
import shutil
import signal
import socket
import subprocess
import threading
import time
import urllib.parse
import urllib.request
from typing import Any, Callable

from browser_discovery import probe_browser_status, resolve_browser_endpoint
from config import (
    DEFAULT_AGY_PERMISSION_PRESET,
    VALID_AGY_PERMISSION_PRESETS,
    AppOptions,
    _as_bool,
    options_to_dict,
    parse_options,
    read_json_safe,
    save_options,
    validate_working_directory,
    write_json_atomic,
)
from provision import (
    DEFAULT_AGENTS_USER_CONTENT,
    RuntimePaths,
    apply_agy_permission_preset,
    configure_antigravity,
    configure_pi_and_web,
    install_extra_npm_packages,
    render_nginx_config,
    resolve_agy_permission_preset,
    setup_persistent_links,
    sync_agent_instructions,
    sync_bundled_skills,
    write_runtime_env,
)

LOG = logging.getLogger("home-agent.supervisor")
HUB_TOKEN_RE = re.compile(r"http://(?:localhost|127\.0\.0\.1):(\d+)/#t=([A-Za-z0-9_-]+)")
MAX_WELCOME_SEED_ATTEMPTS = 2
MAX_POST_BODY_BYTES = 65536


ANSI_RE = re.compile(r"\x1b\[[0-9;]*[A-Za-z]")
CONVERSATION_UUID_RE = re.compile(
    r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\b",
    re.IGNORECASE,
)
SIGNED_IN_AS_PARENS_RE = re.compile(r"(?i)signed in as[:\s]+(.+?)\s*\(([^()]+)\)\s*\.?$")
SIGNED_IN_AS_RE = re.compile(r"(?i)(?:signed in as|authenticated as)[:\s]+([^\s(][^\r\n]*?)\s*\.?$")
SIGNED_IN_METHOD_RE = re.compile(r"(?i)signed in\s*\(([^()]+)\)\s*\.?$")
ACTIVE_TURNS_RE = re.compile(r"(?i)^\s*active turns:\s*(\d+)\b")
SERVER_STATUS_RE = re.compile(r"(?i)^\s*status:\s*([a-z0-9_-]+)")
LOG_REDACT_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"#t=[A-Za-z0-9_-]+"), "#t=[REDACTED]"),
    (re.compile(r"\bAIza[0-9A-Za-z_-]{35}\b"), "[REDACTED_API_KEY]"),
    (re.compile(r"\b(?:ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9]{30,}\b"), "[REDACTED_GH_TOKEN]"),
    (re.compile(r"\bgithub_pat_[A-Za-z0-9_]{30,}\b"), "[REDACTED_GH_TOKEN]"),
    (re.compile(r"\bsk-(?:ant-|proj-)?[A-Za-z0-9_-]{20,}\b"), "[REDACTED_API_KEY]"),
    (re.compile(r"\beyJ(?:hbGciOi|0eXAiOi)[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\b"), "[REDACTED_JWT]"),
)


def _strip_ansi(text: str) -> str:
    return ANSI_RE.sub("", text)


def _redact_log_line(line: str) -> str:
    cleaned = _strip_ansi(line)
    for pat, repl in LOG_REDACT_PATTERNS:
        cleaned = pat.sub(repl, cleaned)
    return cleaned


class _MemoryLogHandler(logging.Handler):
    """Captures redacted home-agent supervisor log lines into a bounded ring buffer."""

    def __init__(self, maxlen: int = 250) -> None:
        super().__init__()
        self._lock = threading.Lock()
        self._buf: collections.deque[str] = collections.deque(maxlen=maxlen)

    def emit(self, record: logging.LogRecord) -> None:
        try:
            msg = self.format(record)
            redacted = _redact_log_line(msg)
            with self._lock:
                self._buf.append(redacted)
        except Exception:
            pass

    def recent(self, limit: int = 120) -> list[str]:
        with self._lock:
            items = list(self._buf)
        return items[-max(1, limit) :]


def _terminate_process_group(proc: subprocess.Popen[Any], *, grace_s: float = 3.0) -> None:
    """Terminate a spawned process group cleanly (SIGTERM -> SIGKILL) so child processes exit too."""
    if proc.poll() is not None:
        return
    try:
        os.killpg(proc.pid, signal.SIGTERM)
    except (ProcessLookupError, PermissionError, OSError):
        try:
            proc.terminate()
        except OSError:
            pass
    try:
        proc.wait(timeout=grace_s)
        return
    except subprocess.TimeoutExpired:
        pass
    try:
        os.killpg(proc.pid, signal.SIGKILL)
    except (ProcessLookupError, PermissionError, OSError):
        try:
            proc.kill()
        except OSError:
            pass
    try:
        proc.wait(timeout=2.0)
    except subprocess.TimeoutExpired:
        pass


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


def parse_agy_conversation_ids(text: str) -> list[str]:
    """Extract saved conversation IDs from `agy conversations list --limit 0` output."""
    clean = _strip_ansi(text or "")
    if "no saved conversations found" in clean.lower():
        return []

    seen: set[str] = set()
    uuids: list[str] = []
    lines = clean.splitlines()
    for raw_line in lines:
        stripped = raw_line.strip()
        if not stripped:
            continue
        m = CONVERSATION_UUID_RE.match(stripped)
        if m:
            conv_id = m.group(0)
            if conv_id not in seen:
                seen.add(conv_id)
                uuids.append(conv_id)
    if uuids:
        return uuids

    # Fallback for table formats with non-UUID IDs (only when an ID/STATUS header is present)
    header_idx = -1
    for i, line in enumerate(lines):
        if re.search(r"\bID\b", line) and re.search(r"\bSTATUS\b", line):
            header_idx = i
            break
    if header_idx < 0:
        return []

    ids: list[str] = []
    for raw_line in lines[header_idx + 1 :]:
        stripped = raw_line.strip()
        if not stripped or set(stripped) <= {"-", "─", "═", " "}:
            continue
        lower = stripped.lower()
        if lower.startswith(("total", "showing ", "run ")):
            continue
        first_token = stripped.split(None, 1)[0]
        if len(first_token) < 4 or first_token.startswith("-"):
            continue
        if first_token not in seen:
            seen.add(first_token)
            ids.append(first_token)
    return ids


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
        first_token = stripped.split(None, 1)[0]
        if len(first_token) < 4:
            continue
        total += 1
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
    my_pgid = os.getpgrp()
    for pid in pane_pids:
        try:
            subprocess.run(["pkill", "-TERM", "-P", str(pid)], capture_output=True, timeout=3.0, check=False)
            pgid = os.getpgid(pid)
            if pgid != my_pgid:
                os.killpg(pgid, signal.SIGTERM)
            else:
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
    """Thread-safe child process supervisor with backoff, cooldown retry, and redacted log capture."""

    def __init__(
        self,
        name: str,
        cmd: list[str],
        *,
        cwd: str | None = None,
        env: dict[str, str] | None = None,
        max_fast_fails: int | None = 5,
        fast_fail_window_s: float = 5.0,
        cooldown_s: float = 120.0,
        on_line: Callable[[str], None] | None = None,
        capture_logs: bool = True,
    ) -> None:
        self.name = name
        self.cmd = cmd
        self.cwd = cwd
        self.env = env
        self.max_fast_fails = max_fast_fails
        self.fast_fail_window_s = fast_fail_window_s
        self.cooldown_s = cooldown_s
        self.on_line = on_line
        self.capture_logs = capture_logs

        self._lock = threading.RLock()
        self._logs: collections.deque[str] = collections.deque(maxlen=200)
        self.proc: subprocess.Popen[str] | None = None
        self.started_at: float = 0.0
        self.next_start_at: float = 0.0
        self.backoff_s: float = 2.0
        self.fast_fails: int = 0
        self.tripped: bool = False
        self.tripped_at: float = 0.0
        self.last_exit_code: int | None = None
        self._reader: threading.Thread | None = None

    @property
    def running(self) -> bool:
        with self._lock:
            return self.proc is not None and self.proc.poll() is None

    def state(self) -> str:
        with self._lock:
            if self.proc is not None and self.proc.poll() is None:
                return "running"
            if self.tripped:
                return "failed"
            if self.next_start_at > time.monotonic():
                return "restarting"
            return "stopped"

    def recent_logs(self, limit: int = 100) -> list[str]:
        with self._lock:
            items = list(self._logs)
        return items[-max(1, limit) :]

    def _effective_cwd(self) -> str | None:
        if not self.cwd:
            return None
        if os.path.isdir(self.cwd):
            return self.cwd
        for fallback in ("/homeassistant", "/"):
            if os.path.isdir(fallback):
                LOG.warning("[%s] Working directory %s missing; falling back to %s", self.name, self.cwd, fallback)
                return fallback
        return None

    def start(self) -> None:
        with self._lock:
            if (self.proc is not None and self.proc.poll() is None) or self.tripped:
                return
            LOG.info("[%s] Starting: %s", self.name, " ".join(self.cmd))
            now = time.monotonic()
            self.started_at = now
            use_pipe = bool(self.on_line or self.capture_logs)
            stdout_target = subprocess.PIPE if use_pipe else None
            stderr_target = subprocess.STDOUT if use_pipe else None
            try:
                proc = subprocess.Popen(
                    self.cmd,
                    cwd=self._effective_cwd(),
                    env=self.env,
                    stdout=stdout_target,
                    stderr=stderr_target,
                    text=True,
                    start_new_session=True,
                )
            except OSError as exc:
                self.proc = None
                self.last_exit_code = -1
                self.fast_fails += 1
                self._logs.append(f"[{self.name}] failed to start: {exc}")
                LOG.error("[%s] Failed to start: %s", self.name, exc)
                if self.max_fast_fails is not None and self.fast_fails >= self.max_fast_fails:
                    self.tripped = True
                    self.tripped_at = now
                else:
                    self.next_start_at = now + self.backoff_s
                    self.backoff_s = min(60.0, self.backoff_s * 2.0)
                return

            self.proc = proc
            if use_pipe and proc.stdout is not None:
                self._reader = threading.Thread(
                    target=self._pump_output,
                    args=(proc.stdout,),
                    name=f"log-{self.name}",
                    daemon=True,
                )
                self._reader.start()

    def _pump_output(self, stream: Any) -> None:
        try:
            for raw in stream:
                line = raw.rstrip("\r\n")
                if line:
                    redacted = _redact_log_line(line)
                    ts = time.strftime("%H:%M:%S")
                    with self._lock:
                        self._logs.append(f"[{ts}] {redacted}")
                if self.on_line:
                    self.on_line(line)
        except Exception:
            pass
        finally:
            try:
                stream.close()
            except Exception:
                pass

    def reset_and_start(self) -> None:
        with self._lock:
            self.tripped = False
            self.tripped_at = 0.0
            self.fast_fails = 0
            self.backoff_s = 2.0
            self.next_start_at = 0.0
        self.start()

    def tick(self, now: float | None = None) -> None:
        now = time.monotonic() if now is None else now
        with self._lock:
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
                    self.tripped_at = now
                    LOG.error(
                        "[%s] Exited %d times in <%.0fs (last rc=%s); pausing for %.0fs cooldown before auto-retry",
                        self.name,
                        self.fast_fails,
                        self.fast_fail_window_s,
                        rc,
                        self.cooldown_s,
                    )
                    return

                LOG.warning(
                    "[%s] Exited with code %s after %.1fs; restarting in %.0fs",
                    self.name,
                    rc,
                    uptime,
                    self.backoff_s,
                )
                self.next_start_at = now + self.backoff_s
                self.backoff_s = min(60.0, self.backoff_s * 2.0)

            if self.tripped and self.cooldown_s > 0 and self.tripped_at > 0 and (now - self.tripped_at) >= self.cooldown_s:
                LOG.info("[%s] Cooldown elapsed (%.0fs); retrying start", self.name, self.cooldown_s)
                self.tripped = False
                self.tripped_at = 0.0
                self.fast_fails = 0
                self.backoff_s = 2.0
                self.next_start_at = 0.0

            should_start = not self.tripped and now >= self.next_start_at

        if should_start:
            self.start()

    def stop(self, grace_s: float = 5.0) -> None:
        with self._lock:
            proc = self.proc
            self.proc = None
        if proc is None:
            return
        if proc.poll() is not None:
            return
        LOG.info("[%s] Stopping (pid=%d)", self.name, proc.pid)
        _terminate_process_group(proc, grace_s=grace_s)


class _StatusHTTPServer(http.server.ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True


class HomeAgentSupervisor:
    """Coordinate PI WEB, Antigravity Remote Control, optional Hub, ttyd, status API, and nginx."""

    def __init__(self, options: AppOptions, paths: RuntimePaths, nginx_conf: pathlib.Path) -> None:
        self.options = options
        self.paths = paths
        self.nginx_conf = nginx_conf
        self.stop_event = threading.Event()
        self.lock = threading.Lock()
        self._reset_lock = threading.Lock()
        self._settings_lock = threading.Lock()
        self._npm_lock = threading.Lock()
        self._resetting = False
        self._settings_file = paths.state_dir / "settings.json"
        self._sessiond_ready_timeout_s = 6.0

        self._mem_log_handler = _MemoryLogHandler(maxlen=250)
        self._mem_log_handler.setFormatter(
            logging.Formatter("[%(asctime)s] [%(levelname)s] %(name)s: %(message)s", datefmt="%H:%M:%S")
        )
        logging.getLogger("home-agent").addHandler(self._mem_log_handler)

        self.hostname = options.agy_remote_name or socket.gethostname()
        self.app_version = self._read_app_version()
        self.agy_version = probe_version(["agy", "--version"])
        self.pi_version = probe_version(["pi", "--version"])

        self.agy_signed_in = False
        self.agy_account = ""
        self.agy_auth_method = ""
        self.agy_stats: dict[str, Any] = self._empty_agy_stats()
        self.agy_last_auth_check = 0.0
        self.agy_last_stats_check = 0.0
        self._agy_auth_probing = False
        self._agy_stats_probing = False
        self._agy_fast_poll_until = 0.0
        self.pi_web_stats: dict[str, Any] = self._empty_pi_web_stats()
        self.pi_web_last_stats_check = 0.0
        self._pi_web_stats_probing = False
        self.agy_hub_ready = False
        self._agy_hub_token = ""
        self._agy_rc_state_file = paths.state_dir / "agy-remote-control.json"
        self._agy_preset_state_file = paths.state_dir / "agy-permission-preset.json"
        self._agy_welcome_pref_file = paths.state_dir / "agy-welcome-pref.json"
        self._agy_welcome_marker = paths.state_dir / "agy-welcome-seeded.json"
        self._agy_welcome_seeding = False
        self._agy_welcome_attempted = False
        self._agy_welcome_generation = 0
        self._agy_welcome_proc: subprocess.Popen[str] | None = None
        self._agy_welcome_thread: threading.Thread | None = None
        self.agy_remote_enabled = self._load_agy_remote_enabled()
        self.agy_permission_preset = resolve_agy_permission_preset(paths)
        self.agy_auto_seed_welcome = self._load_agy_auto_seed_welcome()
        self.browser_status: dict[str, Any] = {
            "state": "unknown",
            "slug": None,
            "endpoint": "",
            "version": "",
            "source": "override" if options.browser_cdp_host else "supervisor",
            "playwright_mcp_enabled": options.enable_playwright_mcp,
        }
        self.browser_last_check = 0.0
        self._browser_probing = False
        self._user_md_sig: tuple[int, int] | None = self._read_user_md_sig(options.working_directory)
        self._user_md_last_check = 0.0

        self.base_env = self._build_env()
        self.services: list[ManagedProcess] = []
        self.ttyd_proc: ManagedProcess | None = None
        self.agy_rc_proc: ManagedProcess | None = None
        self.agy_hub_proc: ManagedProcess | None = None
        self._http_server: _StatusHTTPServer | None = None

    def _read_user_md_sig(self, workdir: str) -> tuple[int, int] | None:
        user_file = pathlib.Path(workdir) / ".home-agent" / "AGENTS.user.md"
        try:
            st = user_file.stat()
            return (st.st_mtime_ns, st.st_size)
        except OSError:
            return None

    def _maybe_sync_user_instructions(self, now: float) -> None:
        if now - self._user_md_last_check < 10.0:
            return
        self._user_md_last_check = now
        with self.lock:
            opts = self.options
            prev_sig = self._user_md_sig
        cur_sig = self._read_user_md_sig(opts.working_directory)
        if cur_sig is not None and cur_sig != prev_sig:
            try:
                sync_agent_instructions(opts, self.paths)
                with self.lock:
                    self._user_md_sig = cur_sig
                LOG.info("Detected AGENTS.user.md change; re-synced GEMINI.md and AGENTS.md")
            except Exception as exc:
                LOG.warning("Could not auto-sync AGENTS.user.md: %s", exc)

    def _pi_auth_ready(self) -> bool:
        if self.options.gemini_api_key:
            return True
        auth_file = self.paths.pi_state / "agent" / "auth.json"
        if not auth_file.is_file():
            return False
        parsed = read_json_safe(auth_file, default=None)
        return isinstance(parsed, dict) and bool(parsed)

    def _wait_for_sessiond_ready(self, sessiond_proc: ManagedProcess | None) -> None:
        """Poll for PI WEB sessiond socket readiness before launching pi-web-server."""
        if sessiond_proc is None or not sessiond_proc.running:
            return
        if not sessiond_proc.cmd or os.path.basename(sessiond_proc.cmd[0]) != "pi-web-sessiond":
            return
        sock_path = self.paths.pi_web_data / "sessiond.sock"
        deadline = time.monotonic() + self._sessiond_ready_timeout_s
        while time.monotonic() < deadline and sessiond_proc.running and not self.stop_event.is_set():
            if sock_path.exists():
                return
            time.sleep(0.15)

    def _load_agy_remote_enabled(self) -> bool:
        saved = read_json_safe(self._agy_rc_state_file, default={})
        if isinstance(saved, dict) and isinstance(saved.get("enabled"), bool):
            return bool(saved["enabled"])
        return False

    def _load_agy_auto_seed_welcome(self) -> bool:
        saved = read_json_safe(self._agy_welcome_pref_file, default={})
        if isinstance(saved, dict) and isinstance(saved.get("enabled"), bool):
            return bool(saved["enabled"])
        return True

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
                {"preset": clean},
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
                restart_needed = self.agy_remote_enabled and self.agy_signed_in and not self._resetting

        if old_proc is not None:
            old_proc.stop(grace_s=4.0)

        if restart_needed:
            now = time.monotonic()
            proc_to_tick: ManagedProcess | None = None
            with self.lock:
                if not self._resetting and not self._agy_welcome_seeding:
                    proc_to_tick = self._ensure_agy_rc_proc()
                    proc_to_tick.tripped = False
                    proc_to_tick.tripped_at = 0.0
                    proc_to_tick.fast_fails = 0
                    proc_to_tick.next_start_at = 0.0
            if proc_to_tick is not None:
                proc_to_tick.tick(now)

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

    def _empty_pi_web_stats(self) -> dict[str, Any]:
        return {
            "sessions_active": None,
            "sessions_waiting": None,
            "sessions_unread": None,
            "sessions_total": None,
            "projects_total": None,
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

    def _should_seed_welcome_locked(self) -> bool:
        """Return True when we should seed a one-time welcome audit before starting Remote Control."""
        if not self.agy_auto_seed_welcome or self._resetting:
            return False
        if self._agy_welcome_seeding or self._agy_welcome_attempted:
            return False
        if self.agy_rc_proc is not None and self.agy_rc_proc.running:
            return False
        if (self.paths.state_dir / "first-run-completed.json").is_file():
            return False
        if self._agy_welcome_marker.is_file():
            marker = read_json_safe(self._agy_welcome_marker, default={})
            if not isinstance(marker, dict):
                return False
            status = str(marker.get("status") or "").strip().lower()
            if status == "failed":
                try:
                    attempts = int(marker.get("attempts") or 0)
                except (TypeError, ValueError):
                    attempts = MAX_WELCOME_SEED_ATTEMPTS
                return attempts < MAX_WELCOME_SEED_ATTEMPTS
            return False
        return True

    def _record_welcome_seed_failure_if_current(self, generation: int, err_text: str) -> None:
        with self.lock:
            if generation != self._agy_welcome_generation or self._resetting:
                return
        prev = read_json_safe(self._agy_welcome_marker, default={})
        prev_attempts = 0
        if isinstance(prev, dict) and str(prev.get("status") or "").strip().lower() == "failed":
            try:
                prev_attempts = int(prev.get("attempts") or 0)
            except (TypeError, ValueError):
                prev_attempts = 0
        payload = {
            "status": "failed",
            "attempts": prev_attempts + 1,
            "last_error": err_text[:300],
            "last_attempt_at": datetime.datetime.now(datetime.timezone.utc).isoformat(),
            "app_version": self.app_version,
        }
        try:
            write_json_atomic(self._agy_welcome_marker, payload, mode=0o644)
        except OSError as exc:
            LOG.warning("Could not persist welcome seed failure marker: %s", exc)

    def _run_welcome_seed_command(self, generation: int) -> None:
        """Execute `ha-first-run seed-agy` sequentially before starting `agy --remote-control server run`."""
        env = dict(self.base_env)
        env["HOME_AGENT_DATA_DIR"] = str(self.paths.data_dir)
        cmd = [str(self.paths.first_run_bin), "seed-agy", "--timeout", "90"]
        cwd = self.options.working_directory if pathlib.Path(self.options.working_directory).is_dir() else None
        LOG.info("Seeding initial Antigravity welcome & Home Assistant audit conversation")

        proc: subprocess.Popen[str] | None = None
        try:
            proc = subprocess.Popen(
                cmd,
                cwd=cwd,
                env=env,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                start_new_session=True,
            )
            with self.lock:
                if generation != self._agy_welcome_generation or self._resetting:
                    stale = True
                else:
                    self._agy_welcome_proc = proc
                    stale = False
            if stale:
                _terminate_process_group(proc)
                return

            # Allow outer timeout (150s) to exceed ha-first-run's inner 90s+20s grace window
            stdout_text, stderr_text = proc.communicate(timeout=150.0)
            if proc.returncode == 0:
                LOG.info("Antigravity welcome seed step completed: %s", (stdout_text or "").strip()[:240])
            else:
                LOG.warning(
                    "Antigravity welcome seed exited %d: %s",
                    proc.returncode,
                    (stderr_text or stdout_text or "").strip()[:240],
                )
        except subprocess.TimeoutExpired:
            if proc is not None:
                _terminate_process_group(proc)
            LOG.warning("Antigravity welcome seed timed out after 150s; terminated process group")
            self._record_welcome_seed_failure_if_current(generation, "welcome seed command timed out after 150s")
        except Exception as exc:
            if proc is not None:
                _terminate_process_group(proc)
            LOG.warning("Antigravity welcome seed failed: %s", exc)
            self._record_welcome_seed_failure_if_current(generation, str(exc))
        finally:
            if proc is not None:
                with self.lock:
                    if self._agy_welcome_proc is proc:
                        self._agy_welcome_proc = None

    def _cancel_welcome_seed(self) -> None:
        """Invalidate any in-flight welcome seed, kill its process group, and wait for its worker thread."""
        with self.lock:
            self._agy_welcome_generation += 1
            proc = self._agy_welcome_proc
            thread = self._agy_welcome_thread
            self._agy_welcome_seeding = False

        if proc is not None:
            _terminate_process_group(proc)
        if thread is not None and thread is not threading.current_thread():
            thread.join(timeout=5.0)

        with self.lock:
            self._agy_welcome_proc = None
            if self._agy_welcome_thread is thread:
                self._agy_welcome_thread = None

    def skip_welcome_seed(self) -> dict[str, Any]:
        """Cancel an in-flight welcome audit and immediately connect Antigravity Remote Control."""
        self._cancel_welcome_seed()
        try:
            write_json_atomic(
                self._agy_welcome_marker,
                {
                    "status": "skipped",
                    "reason": "user_skipped",
                    "skipped_at": datetime.datetime.now(datetime.timezone.utc).isoformat(),
                    "app_version": self.app_version,
                },
                mode=0o644,
            )
        except OSError as exc:
            LOG.warning("Could not write skip welcome marker: %s", exc)

        now = time.monotonic()
        proc_to_tick: ManagedProcess | None = None
        with self.lock:
            self._agy_welcome_attempted = True
            if self.agy_remote_enabled and self.agy_signed_in and not self._resetting:
                proc_to_tick = self._ensure_agy_rc_proc()
                proc_to_tick.tripped = False
                proc_to_tick.tripped_at = 0.0
                proc_to_tick.fast_fails = 0
                proc_to_tick.next_start_at = 0.0
        if proc_to_tick is not None:
            proc_to_tick.tick(now)

        return {"ok": True, "skipped": True, "status": self.status_snapshot()}

    def _maybe_start_welcome_seed(self) -> bool:
        """Start sequential welcome seeding in a background thread if eligible. Returns True if seeding is active."""
        with self.lock:
            if self._resetting:
                return False
            if self._agy_welcome_seeding:
                return True
            if not self._should_seed_welcome_locked():
                return False
            self._agy_welcome_seeding = True
            self._agy_welcome_attempted = True
            generation = self._agy_welcome_generation

        def _worker() -> None:
            try:
                self._run_welcome_seed_command(generation)
            finally:
                now = time.monotonic()
                proc_to_tick: ManagedProcess | None = None
                with self.lock:
                    if generation != self._agy_welcome_generation or self._resetting:
                        return
                    self._agy_welcome_seeding = False
                    self._agy_welcome_thread = None
                    self.agy_last_stats_check = 0.0
                    if self.agy_remote_enabled and self.agy_signed_in:
                        proc_to_tick = self._ensure_agy_rc_proc()
                        proc_to_tick.tripped = False
                        proc_to_tick.tripped_at = 0.0
                        proc_to_tick.fast_fails = 0
                        proc_to_tick.next_start_at = 0.0
                if proc_to_tick is not None:
                    proc_to_tick.tick(now)

        thread = threading.Thread(target=_worker, name="agy-welcome-seed", daemon=True)
        with self.lock:
            if generation != self._agy_welcome_generation or self._resetting:
                self._agy_welcome_seeding = False
                return False
            self._agy_welcome_thread = thread
        thread.start()
        return True

    def set_agy_remote_enabled(self, enabled: bool) -> dict[str, Any]:
        """Enable or disable Antigravity Remote Control at runtime and persist across restarts."""
        if not enabled:
            self._cancel_welcome_seed()
        try:
            write_json_atomic(self._agy_rc_state_file, {"enabled": bool(enabled)}, mode=0o600)
        except OSError as exc:
            LOG.warning("Could not persist agy-remote-control state: %s", exc)

        auth = probe_agy_auth(self.base_env)
        now = time.monotonic()
        start_rc = False
        rc_to_stop: ManagedProcess | None = None
        with self.lock:
            self.agy_remote_enabled = bool(enabled)
            _, signed_in = self._apply_agy_auth_locked(auth, now)
            if enabled:
                self._agy_fast_poll_until = max(self._agy_fast_poll_until, now + 300.0)
                start_rc = signed_in and not self._resetting
            else:
                rc_to_stop = self.agy_rc_proc

        if rc_to_stop is not None:
            rc_to_stop.stop(grace_s=4.0)

        if start_rc and not self._maybe_start_welcome_seed():
            proc_to_tick: ManagedProcess | None = None
            with self.lock:
                if not self._resetting:
                    proc_to_tick = self._ensure_agy_rc_proc()
                    proc_to_tick.tripped = False
                    proc_to_tick.tripped_at = 0.0
                    proc_to_tick.fast_fails = 0
                    proc_to_tick.next_start_at = 0.0
            if proc_to_tick is not None:
                proc_to_tick.tick(now)
        return self.status_snapshot()

    def sign_out_agy(self) -> dict[str, Any]:
        """Sign out of Google Antigravity, stop Remote Control, and clear cached auth/stats."""
        self._cancel_welcome_seed()
        try:
            write_json_atomic(self._agy_rc_state_file, {"enabled": False}, mode=0o600)
        except OSError as exc:
            LOG.warning("Could not persist agy-remote-control state on sign-out: %s", exc)

        with self.lock:
            self.agy_remote_enabled = False
            self._agy_fast_poll_until = 0.0
            self._agy_welcome_attempted = False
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

    def trigger_agy_setup(
        self,
        *,
        force_login: bool = False,
        auto_seed_welcome: bool | None = None,
    ) -> dict[str, Any]:
        """One-click Antigravity setup: opt in to Remote Control and launch sticky tmux login if needed."""
        auth = probe_agy_auth(self.base_env)
        now = time.monotonic()
        try:
            write_json_atomic(self._agy_rc_state_file, {"enabled": True}, mode=0o600)
        except OSError as exc:
            LOG.warning("Could not persist agy-remote-control state: %s", exc)

        if auto_seed_welcome is not None:
            try:
                write_json_atomic(self._agy_welcome_pref_file, {"enabled": bool(auto_seed_welcome)}, mode=0o600)
            except OSError as exc:
                LOG.warning("Could not persist agy-welcome-pref state: %s", exc)

        with self.lock:
            self.agy_remote_enabled = True
            if auto_seed_welcome is not None:
                self.agy_auto_seed_welcome = bool(auto_seed_welcome)
            _, signed_in = self._apply_agy_auth_locked(auth, now)
            self._agy_fast_poll_until = now + 300.0

        if signed_in and not force_login:
            if not self._maybe_start_welcome_seed():
                proc_to_tick: ManagedProcess | None = None
                with self.lock:
                    if not self._resetting:
                        proc_to_tick = self._ensure_agy_rc_proc()
                        proc_to_tick.tripped = False
                        proc_to_tick.tripped_at = 0.0
                        proc_to_tick.fast_fails = 0
                        proc_to_tick.next_start_at = 0.0
                if proc_to_tick is not None:
                    proc_to_tick.tick(now)
            return {
                "ok": True,
                "already_signed_in": True,
                "terminal_started": False,
                "status": self.status_snapshot(),
            }

        terminal_started = self._launch_sticky_agy_setup_tmux(force_login=force_login)
        return {
            "ok": True,
            "already_signed_in": signed_in,
            "terminal_started": terminal_started,
            "status": self.status_snapshot(),
        }

    def _launch_sticky_agy_setup_tmux(self, *, force_login: bool = False) -> bool:
        """Start or focus a sticky tmux window running /usr/local/bin/ha-agy-setup."""
        setup_cmd = "/usr/local/bin/ha-agy-setup --force" if force_login else "/usr/local/bin/ha-agy-setup"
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
        env["HOME_AGENT_WORKDIR"] = self.options.working_directory
        env["GIT_CONFIG_GLOBAL"] = str(self.paths.git_state / "config")
        env["npm_config_prefix"] = str(self.paths.npm_global_dir)
        env["AGY_CLI_DISABLE_AUTO_UPDATE"] = "1"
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
        else:
            env.pop("GEMINI_API_KEY", None)
        return env

    def _on_agy_hub_line(self, line: str) -> None:
        clean = _strip_ansi(line)
        match = HUB_TOKEN_RE.search(clean)
        if match:
            with self.lock:
                self.agy_hub_ready = True
                self._agy_hub_token = match.group(2)
            LOG.info("[agy-hub] Local Antigravity Web Hub is listening on port %s", match.group(1))
        elif clean.strip():
            if "#t=" not in clean:
                LOG.info("[agy-hub] %s", _redact_log_line(clean))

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
            if self.options.enable_agy_hub and self._agy_hub_token and self.agy_hub_ready:
                return f"agy-hub/#t={self._agy_hub_token}"
            return None

    def get_logs(self, *, service: str = "", limit: int = 120) -> dict[str, Any]:
        """Return recent redacted logs for supervisor and managed services."""
        capped = max(10, min(int(limit), 250))
        with self.lock:
            all_procs: dict[str, ManagedProcess] = {svc.name: svc for svc in self.services}
            if self.agy_rc_proc is not None:
                all_procs["agy-remote-control"] = self.agy_rc_proc
            if self.agy_hub_proc is not None:
                all_procs["agy-hub"] = self.agy_hub_proc

        wanted = (service or "").strip().lower()
        if wanted in ("", "supervisor"):
            lines = self._mem_log_handler.recent(capped)
            return {
                "ok": True,
                "service": "supervisor",
                "available": ["supervisor", *sorted(all_procs.keys())],
                "lines": lines,
            }
        proc = all_procs.get(wanted)
        if proc is None:
            return {
                "ok": False,
                "service": wanted,
                "available": ["supervisor", *sorted(all_procs.keys())],
                "lines": [],
                "error": f"Unknown service: {wanted}",
            }
        return {
            "ok": True,
            "service": wanted,
            "state": proc.state(),
            "last_exit_code": proc.last_exit_code,
            "available": ["supervisor", *sorted(all_procs.keys())],
            "lines": proc.recent_logs(capped),
        }

    def restart_service(self, service: str) -> dict[str, Any]:
        """Manually restart a named managed service and clear its backoff/circuit-breaker."""
        target = (service or "").strip().lower()
        if target in ("pi-web", "pi_web", "pi-web-server", "pi-web-sessiond"):
            with self.lock:
                if not self.options.enable_pi_web:
                    raise ValueError("PI WEB is disabled in Settings.")
                pi_sessiond = next((s for s in self.services if s.name == "pi-web-sessiond"), None)
                pi_server = next((s for s in self.services if s.name == "pi-web-server"), None)
            if pi_server is not None:
                pi_server.stop(grace_s=4.0)
            if pi_sessiond is not None:
                pi_sessiond.stop(grace_s=4.0)
                pi_sessiond.reset_and_start()
                self._wait_for_sessiond_ready(pi_sessiond)
            if pi_server is not None:
                pi_server.reset_and_start()
            return {"ok": True, "restarted": "pi-web", "status": self.status_snapshot()}

        if target in ("agy-remote-control", "agy_rc", "antigravity"):
            with self.lock:
                if not (self.agy_remote_enabled and self.agy_signed_in):
                    raise ValueError("Antigravity Remote Control requires sign-in and must be enabled.")
                rc_proc = self._ensure_agy_rc_proc()
            rc_proc.stop(grace_s=4.0)
            rc_proc.reset_and_start()
            return {"ok": True, "restarted": "agy-remote-control", "status": self.status_snapshot()}

        if target in ("agy-hub", "agy_hub"):
            with self.lock:
                if not self.options.enable_agy_hub or self.agy_hub_proc is None:
                    raise ValueError("Antigravity Local Hub is disabled in Settings.")
                hub_proc = self.agy_hub_proc
                self.agy_hub_ready = False
                self._agy_hub_token = ""
            hub_proc.stop(grace_s=4.0)
            hub_proc.reset_and_start()
            return {"ok": True, "restarted": "agy-hub", "status": self.status_snapshot()}

        if target in ("ttyd", "terminal"):
            with self.lock:
                ttyd = self.ttyd_proc
            if ttyd is None:
                raise ValueError("Terminal service is not initialized.")
            ttyd.stop(grace_s=3.0)
            ttyd.reset_and_start()
            return {"ok": True, "restarted": "ttyd", "status": self.status_snapshot()}

        raise ValueError(f"Unsupported service to restart: {service!r}")

    def start_browser(self) -> dict[str, Any]:
        """Discover and start the companion Playwright Browser App on demand and refresh status."""
        with self.lock:
            opts = self.options
        err = ""
        try:
            resolve_browser_endpoint(opts, auto_start=True, wait_timeout_s=120.0)
        except Exception as exc:
            err = str(exc)
        snapshot = probe_browser_status(opts)
        with self.lock:
            self.browser_status = snapshot
            self.browser_last_check = time.monotonic()
        return {
            "ok": not err and snapshot.get("state") == "ready",
            "error": err,
            "browser": snapshot,
            "status": self.status_snapshot(),
        }

    def status_snapshot(self) -> dict[str, Any]:
        with self.lock:
            svc_map = {svc.name: svc.state() for svc in self.services}
            pi_sessiond_proc = next((svc for svc in self.services if svc.name == "pi-web-sessiond"), None)
            pi_server_proc = next((svc for svc in self.services if svc.name == "pi-web-server"), None)
            pi_uptime_s: int | None = None
            if pi_server_proc is not None and pi_server_proc.running and pi_server_proc.started_at > 0:
                pi_uptime_s = max(0, int(time.monotonic() - pi_server_proc.started_at))

            rc_state = "disabled"
            rc_uptime_s: int | None = None
            rc_last_exit: int | None = None
            if self.agy_remote_enabled:
                if not self.agy_signed_in:
                    rc_state = "awaiting_login"
                elif self._agy_welcome_seeding:
                    rc_state = "seeding_welcome"
                elif self.agy_rc_proc is not None:
                    rc_state = self.agy_rc_proc.state()
                    rc_last_exit = self.agy_rc_proc.last_exit_code
                    if self.agy_rc_proc.running and self.agy_rc_proc.started_at > 0:
                        rc_uptime_s = max(0, int(time.monotonic() - self.agy_rc_proc.started_at))

            hub_state = "disabled"
            hub_last_exit: int | None = None
            if self.options.enable_agy_hub:
                hub_state = self.agy_hub_proc.state() if self.agy_hub_proc else "stopped"
                hub_last_exit = self.agy_hub_proc.last_exit_code if self.agy_hub_proc else None

            stats_payload = dict(self.agy_stats)
            stats_payload["uptime_seconds"] = rc_uptime_s

            pi_stats_payload = dict(self.pi_web_stats)
            pi_stats_payload["uptime_seconds"] = pi_uptime_s

            pi_auth_ready = self._pi_auth_ready()

            return {
                "app_version": self.app_version,
                "hostname": self.hostname,
                "default_hostname": socket.gethostname(),
                "custom_hostname": self.options.agy_remote_name,
                "working_directory": self.options.working_directory,
                "default_ui": self.options.default_ui,
                "theme": self.options.terminal_theme,
                "resetting": self._resetting,
                "versions": {
                    "agy": self.agy_version,
                    "pi": self.pi_version,
                },
                "harnesses": {
                    "pi_web": {
                        "enabled": self.options.enable_pi_web,
                        "sessiond": svc_map.get("pi-web-sessiond", "disabled"),
                        "server": svc_map.get("pi-web-server", "disabled"),
                        "auth_ready": pi_auth_ready,
                        "last_exit_code": (
                            pi_server_proc.last_exit_code
                            if pi_server_proc and pi_server_proc.last_exit_code not in (None, 0)
                            else (pi_sessiond_proc.last_exit_code if pi_sessiond_proc else None)
                        ),
                        "stats": pi_stats_payload,
                    },
                    "antigravity": {
                        "signed_in": self.agy_signed_in,
                        "account": self.agy_account,
                        "auth_method": self.agy_auth_method,
                        "permission_preset": self.agy_permission_preset,
                        "auto_seed_welcome": self.agy_auto_seed_welcome,
                        "remote_control_enabled": self.agy_remote_enabled,
                        "remote_control_state": rc_state,
                        "last_exit_code": rc_last_exit,
                        "remote_url": "https://antigravity.google.com",
                        "hub_enabled": self.options.enable_agy_hub,
                        "hub_state": hub_state,
                        "hub_ready": self.agy_hub_ready,
                        "hub_last_exit_code": hub_last_exit,
                        "stats": stats_payload,
                    },
                    "terminal": {
                        "state": svc_map.get("ttyd", "stopped"),
                        "persistence": self.options.terminal_persistence,
                        "last_exit_code": self.ttyd_proc.last_exit_code if self.ttyd_proc else None,
                    },
                },
                "gemini_api_key_configured": bool(self.options.gemini_api_key),
                "ha_mcp_enabled": self.options.enable_ha_mcp,
                "browser": dict(self.browser_status),
            }

    def _clear_dir_contents(self, directory: pathlib.Path, removed: list[str]) -> None:
        if not directory.is_dir():
            return
        for child in list(directory.iterdir()):
            try:
                if child.is_dir() and not child.is_symlink():
                    shutil.rmtree(child)
                else:
                    child.unlink(missing_ok=True)
                removed.append(str(child))
            except OSError as exc:
                LOG.warning("Could not remove %s during reset: %s", child, exc)

    def reset_onboarding(self, *, full_purge: bool = False, purge_user_notes: bool = False) -> dict[str, Any]:
        """Reset Antigravity sign-in, onboarding markers, and (when full_purge=True) Home Agent app state."""
        with self._reset_lock:
            with self.lock:
                self._resetting = True

            removed: list[str] = []
            pi_sessiond = next((svc for svc in self.services if svc.name == "pi-web-sessiond"), None)
            pi_server = next((svc for svc in self.services if svc.name == "pi-web-server"), None)

            try:
                # 1. Stop any in-flight welcome seed before touching markers or conversations
                self._cancel_welcome_seed()

                # Capture any seeded welcome conversation ID before deleting markers
                seeded_meta = read_json_safe(self._agy_welcome_marker, default={})
                seeded_conv_id = (
                    str(seeded_meta.get("conversation_id") or "").strip() if isinstance(seeded_meta, dict) else ""
                )

                # 2. Stop Antigravity Hub and sign out / stop Remote Control
                if self.agy_hub_proc is not None:
                    self.agy_hub_proc.stop(grace_s=4.0)
                    with self.lock:
                        self.agy_hub_ready = False
                        self._agy_hub_token = ""

                signout = self.sign_out_agy()

                # 3. Stop PI WEB daemons BEFORE purging PI_WEB_DATA_DIR so sessiond.sock is never unlinked live
                if full_purge:
                    if pi_server is not None:
                        pi_server.stop(grace_s=4.0)
                    if pi_sessiond is not None:
                        pi_sessiond.stop(grace_s=4.0)

                # 4. Stop any local shared `agy server` so conversations are not held active, then
                #    delete the seeded conversation (or all saved Antigravity conversations on full_purge).
                if full_purge or seeded_conv_id:
                    try:
                        stop_res = subprocess.run(
                            ["agy", "server", "stop"],
                            env=self.base_env,
                            capture_output=True,
                            text=True,
                            timeout=10.0,
                            check=False,
                        )
                        if stop_res.returncode != 0:
                            detail = (stop_res.stderr or stop_res.stdout or "").strip()
                            LOG.debug("agy server stop exited %d during reset: %s", stop_res.returncode, detail[:200])
                    except Exception as exc:
                        LOG.warning("Could not stop local agy server during reset: %s", exc)

                conv_ids: list[str] = []
                if full_purge:
                    try:
                        list_res = subprocess.run(
                            ["agy", "conversations", "list", "--limit", "0"],
                            env=self.base_env,
                            capture_output=True,
                            text=True,
                            timeout=15.0,
                            check=False,
                        )
                        if list_res.returncode == 0:
                            conv_ids = parse_agy_conversation_ids(
                                (list_res.stdout or "") + "\n" + (list_res.stderr or "")
                            )
                        else:
                            detail = (list_res.stderr or list_res.stdout or "").strip()
                            LOG.warning(
                                "Could not list Antigravity conversations during reset (rc=%d): %s",
                                list_res.returncode,
                                detail[:300],
                            )
                    except Exception as exc:
                        LOG.warning("Could not list Antigravity conversations during reset: %s", exc)
                    if seeded_conv_id and seeded_conv_id not in conv_ids:
                        conv_ids.append(seeded_conv_id)
                elif seeded_conv_id:
                    conv_ids = [seeded_conv_id]

                cleaned_any = False
                for i in range(0, len(conv_ids), 50):
                    batch = conv_ids[i : i + 50]
                    try:
                        res = subprocess.run(
                            ["agy", "conversations", "clean", "-y", *batch],
                            env=self.base_env,
                            capture_output=True,
                            text=True,
                            timeout=20.0,
                            check=False,
                        )
                        if res.returncode == 0:
                            cleaned_any = True
                        else:
                            detail = (res.stderr or res.stdout or "").strip()
                            LOG.warning(
                                "agy conversations clean exited %d during reset: %s",
                                res.returncode,
                                detail[:300],
                            )
                    except Exception as exc:
                        LOG.warning("Could not clean Antigravity conversations during reset: %s", exc)
                if cleaned_any:
                    removed.append("agy:conversations")

                state_files = [
                    self._agy_rc_state_file,
                    self._agy_preset_state_file,
                    self._agy_welcome_pref_file,
                    self.paths.state_dir / "first-run-completed.json",
                    self._agy_welcome_marker,
                    self.paths.state_dir / "browser-tabs.json",
                    self.paths.state_dir / "browser-tabs.lock",
                ]
                if full_purge:
                    state_files.append(self.paths.pi_state / "agent" / "auth.json")
                if purge_user_notes:
                    state_files.append(self.paths.state_dir / "public-hygiene-denylist.txt")

                for state_file in state_files:
                    try:
                        if state_file.exists() or state_file.is_symlink():
                            state_file.unlink(missing_ok=True)
                            removed.append(str(state_file))
                    except OSError as exc:
                        LOG.warning("Could not remove %s during reset: %s", state_file, exc)

                if full_purge:
                    for state_subdir in (
                        self.paths.gemini_state / "antigravity-cli" / "log",
                        self.paths.gemini_state / "antigravity-cli" / "brain",
                        self.paths.gemini_state / "antigravity-cli" / "scratch",
                        self.paths.pi_state / "agent" / "sessions",
                        self.paths.pi_web_data,
                        self.paths.gh_state,
                        self.paths.git_state,
                    ):
                        self._clear_dir_contents(state_subdir, removed)

                    ha_meta_dir = pathlib.Path(self.options.working_directory) / ".home-agent"
                    if ha_meta_dir.is_dir():
                        gen_agents = ha_meta_dir / "AGENTS.md"
                        if gen_agents.is_file():
                            try:
                                gen_agents.unlink(missing_ok=True)
                                removed.append(str(gen_agents))
                            except OSError as exc:
                                LOG.warning("Could not remove %s during reset: %s", gen_agents, exc)
                        user_notes = ha_meta_dir / "AGENTS.user.md"
                        if user_notes.is_file():
                            try:
                                body = user_notes.read_text(encoding="utf-8", errors="replace")
                                is_default = body.strip() == DEFAULT_AGENTS_USER_CONTENT.strip()
                                if purge_user_notes or is_default:
                                    user_notes.unlink(missing_ok=True)
                                    removed.append(str(user_notes))
                            except OSError as exc:
                                LOG.warning("Could not inspect/remove %s during reset: %s", user_notes, exc)

                default_preset = DEFAULT_AGY_PERMISSION_PRESET
                for step_name, fn in (
                    ("persistent links", lambda: setup_persistent_links(self.paths)),
                    ("antigravity config", lambda: configure_antigravity(self.options, self.paths)),
                    ("pi & pi-web config", lambda: configure_pi_and_web(self.options, self.paths)),
                    ("agent skills", lambda: sync_bundled_skills(self.paths)),
                    ("agent instructions", lambda: sync_agent_instructions(self.options, self.paths)),
                    ("permission preset", lambda: apply_agy_permission_preset(self.options, self.paths, default_preset)),
                ):
                    try:
                        fn()
                    except Exception as exc:
                        LOG.warning("Could not re-provision %s during reset: %s", step_name, exc)

                with self.lock:
                    self.agy_permission_preset = default_preset
                    self.agy_remote_enabled = False
                    self.agy_auto_seed_welcome = True
                    self.agy_rc_proc = None
                    self._agy_welcome_seeding = False
                    self._agy_welcome_attempted = False
                    self.agy_stats = self._empty_agy_stats()
                    self.pi_web_stats = self._empty_pi_web_stats()
                    self.pi_web_last_stats_check = 0.0

                # 5. Restart PI WEB cleanly against the fresh PI_WEB_DATA_DIR
                if full_purge:
                    if pi_sessiond is not None:
                        pi_sessiond.reset_and_start()
                        self._wait_for_sessiond_ready(pi_sessiond)
                    if pi_server is not None:
                        pi_server.reset_and_start()
            finally:
                with self.lock:
                    self._resetting = False

            return {
                "ok": bool(signout.get("ok", True)),
                "reset": True,
                "full_purge": bool(full_purge),
                "removed": removed,
                "error": str(signout.get("error") or ""),
                "status": self.status_snapshot(),
            }

    def get_settings(self) -> dict[str, Any]:
        """Return current Web UI settings with secrets redacted."""
        with self.lock:
            return options_to_dict(self.options, include_secrets=False)

    def _run_extra_npm_async(self, opts: AppOptions) -> None:
        if not opts.extra_npm_packages:
            return

        def _worker() -> None:
            with self._npm_lock:
                try:
                    install_extra_npm_packages(opts, self.paths)
                except Exception as exc:
                    LOG.warning("Background extra npm install failed: %s", exc)

        threading.Thread(target=_worker, name="extra-npm-install", daemon=True).start()

    def update_settings(
        self,
        payload: dict[str, Any],
        *,
        reset_defaults: bool = False,
    ) -> dict[str, Any]:
        """Validate, persist, and live-apply Home Agent settings from the Web UI."""
        with self._settings_lock:
            with self.lock:
                prev = self.options

            if reset_defaults:
                new_opts = AppOptions()
            else:
                if "working_directory" in payload:
                    raw_wd = str(payload.get("working_directory") or "").strip()
                    if raw_wd and raw_wd != prev.working_directory:
                        validate_working_directory(raw_wd)
                new_opts = parse_options(payload, base=prev)

            save_options(new_opts, self._settings_file)

            with self.lock:
                self.options = new_opts
                self.hostname = new_opts.agy_remote_name or socket.gethostname()
                self.base_env = self._build_env()
                self.browser_last_check = 0.0
                self.browser_status["source"] = "override" if new_opts.browser_cdp_host else "supervisor"
                self.browser_status["playwright_mcp_enabled"] = new_opts.enable_playwright_mcp

            logging.getLogger().setLevel(logging.DEBUG if new_opts.debug_logging else logging.INFO)

            # Re-provision all config files cleanly
            for step_name, fn in (
                ("agent instructions", lambda: sync_agent_instructions(new_opts, self.paths)),
                ("antigravity config", lambda: configure_antigravity(new_opts, self.paths)),
                ("pi & pi-web config", lambda: configure_pi_and_web(new_opts, self.paths)),
                ("runtime environment", lambda: write_runtime_env(new_opts, self.paths)),
                ("nginx ingress config", lambda: render_nginx_config(new_opts, self.paths)),
            ):
                try:
                    fn()
                except Exception as exc:
                    LOG.warning("Could not re-provision %s after settings update: %s", step_name, exc)

            with self.lock:
                self._user_md_sig = self._read_user_md_sig(new_opts.working_directory)

            # Reload nginx if Ingress routing changed
            nginx_changed = (
                prev.default_ui != new_opts.default_ui
                or prev.enable_pi_web != new_opts.enable_pi_web
                or prev.enable_agy_hub != new_opts.enable_agy_hub
            )
            if nginx_changed and self.nginx_conf.is_file():
                try:
                    subprocess.run(
                        ["nginx", "-s", "reload", "-c", str(self.nginx_conf)],
                        capture_output=True,
                        text=True,
                        timeout=5.0,
                        check=False,
                    )
                except Exception as exc:
                    LOG.debug("nginx reload skipped: %s", exc)

            # Apply PI WEB daemon changes (always stop pi-web-server BEFORE pi-web-sessiond)
            pi_changed = (
                prev.enable_pi_web != new_opts.enable_pi_web
                or prev.pi_web_allowed_hosts != new_opts.pi_web_allowed_hosts
                or prev.working_directory != new_opts.working_directory
                or prev.gemini_api_key != new_opts.gemini_api_key
                or prev.enable_ha_mcp != new_opts.enable_ha_mcp
                or prev.enable_playwright_mcp != new_opts.enable_playwright_mcp
            )
            if pi_changed:
                old_server: ManagedProcess | None = None
                old_sessiond: ManagedProcess | None = None
                with self.lock:
                    old_server = next((s for s in self.services if s.name == "pi-web-server"), None)
                    old_sessiond = next((s for s in self.services if s.name == "pi-web-sessiond"), None)
                    self.services = [s for s in self.services if s.name not in {"pi-web-server", "pi-web-sessiond"}]
                    self.pi_web_stats = self._empty_pi_web_stats()
                    self.pi_web_last_stats_check = 0.0
                if old_server is not None:
                    old_server.stop(grace_s=4.0)
                if old_sessiond is not None:
                    old_sessiond.stop(grace_s=4.0)

                had_runtime = (old_server is not None or old_sessiond is not None or self.ttyd_proc is not None)
                if new_opts.enable_pi_web and had_runtime:
                    new_sessiond = ManagedProcess(
                        "pi-web-sessiond",
                        ["pi-web-sessiond"],
                        cwd=new_opts.working_directory,
                        env=self.base_env,
                    )
                    new_server = ManagedProcess(
                        "pi-web-server",
                        ["pi-web-server"],
                        cwd=new_opts.working_directory,
                        env=self.base_env,
                    )
                    new_sessiond.start()
                    self._wait_for_sessiond_ready(new_sessiond)
                    new_server.start()
                    with self.lock:
                        self.services.insert(0, new_server)
                        self.services.insert(0, new_sessiond)

            # Apply terminal (ttyd) changes — stop old ttyd BEFORE registering new ttyd so port 7681 is free
            ttyd_changed = (
                prev.terminal_font_size != new_opts.terminal_font_size
                or prev.terminal_theme != new_opts.terminal_theme
                or prev.terminal_persistence != new_opts.terminal_persistence
                or prev.working_directory != new_opts.working_directory
                or prev.gemini_api_key != new_opts.gemini_api_key
            )
            if ttyd_changed and self.ttyd_proc is not None and self.ttyd_proc.running:
                old_ttyd = self.ttyd_proc
                with self.lock:
                    self.services = [s for s in self.services if s is not old_ttyd]
                old_ttyd.stop(grace_s=3.0)
                new_ttyd = ManagedProcess(
                    "ttyd",
                    self._ttyd_cmd(),
                    cwd=new_opts.working_directory,
                    env=self.base_env,
                    max_fast_fails=None,
                )
                new_ttyd.start()
                with self.lock:
                    self.ttyd_proc = new_ttyd
                    self.services.append(new_ttyd)

            # Apply Antigravity Remote Control & Local Hub changes
            agy_changed = (
                prev.agy_remote_name != new_opts.agy_remote_name
                or prev.agy_default_mode != new_opts.agy_default_mode
                or prev.agy_default_model != new_opts.agy_default_model
                or prev.working_directory != new_opts.working_directory
                or prev.gemini_api_key != new_opts.gemini_api_key
                or prev.enable_ha_mcp != new_opts.enable_ha_mcp
                or prev.enable_playwright_mcp != new_opts.enable_playwright_mcp
            )
            if agy_changed:
                old_rc: ManagedProcess | None = None
                restart_rc = False
                with self.lock:
                    if self.agy_rc_proc is not None:
                        old_rc = self.agy_rc_proc
                        self.agy_rc_proc = None
                        restart_rc = self.agy_remote_enabled and self.agy_signed_in and not self._resetting
                if old_rc is not None:
                    old_rc.stop(grace_s=4.0)
                    try:
                        configure_antigravity(new_opts, self.paths)
                    except Exception as exc:
                        LOG.warning("Could not re-write antigravity config after Remote Control stop: %s", exc)
                if restart_rc:
                    now = time.monotonic()
                    proc_to_tick: ManagedProcess | None = None
                    with self.lock:
                        if not self._resetting and not self._agy_welcome_seeding:
                            proc_to_tick = self._ensure_agy_rc_proc()
                            proc_to_tick.tripped = False
                            proc_to_tick.tripped_at = 0.0
                            proc_to_tick.fast_fails = 0
                            proc_to_tick.next_start_at = 0.0
                    if proc_to_tick is not None:
                        proc_to_tick.tick(now)

            # Apply Antigravity Local Hub toggle or restart on agy_changed
            hub_needs_rebuild = (prev.enable_agy_hub != new_opts.enable_agy_hub) or (
                agy_changed and new_opts.enable_agy_hub
            )
            if hub_needs_rebuild:
                old_hub: ManagedProcess | None = None
                with self.lock:
                    old_hub = self.agy_hub_proc
                    self.agy_hub_proc = None
                    self.agy_hub_ready = False
                    self._agy_hub_token = ""
                if old_hub is not None:
                    old_hub.stop(grace_s=4.0)
                if new_opts.enable_agy_hub:
                    with self.lock:
                        self.agy_hub_proc = ManagedProcess(
                            "agy-hub",
                            ["agy", "--hub", "--hub-port", "4400"],
                            cwd=new_opts.working_directory,
                            env=self.base_env,
                            on_line=self._on_agy_hub_line,
                        )

            # Install newly added extra npm packages asynchronously behind lock
            added_pkgs = tuple(p for p in new_opts.extra_npm_packages if p not in set(prev.extra_npm_packages))
            if added_pkgs:
                self._run_extra_npm_async(new_opts)

            return {
                "ok": True,
                "settings": self.get_settings(),
                "status": self.status_snapshot(),
            }

    def _start_status_api(self, port: int = 8098) -> None:
        supervisor = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def setup(self) -> None:
                super().setup()
                try:
                    self.connection.settimeout(30.0)
                except OSError:
                    pass

            def _send_json(self, status: int, payload: Any) -> None:
                body = json.dumps(payload).encode("utf-8")
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                self.wfile.write(body)

            def _read_json_body(self) -> tuple[dict[str, Any] | None, tuple[int, str] | None]:
                raw_clen = self.headers.get("Content-Length")
                if raw_clen is None or raw_clen == "":
                    return {}, None
                if not raw_clen.strip().isdigit():
                    return None, (400, "Invalid Content-Length header")
                clen = int(raw_clen.strip())
                if clen > MAX_POST_BODY_BYTES:
                    return None, (413, "Request body exceeds 64 KiB limit")
                if clen == 0:
                    return {}, None
                raw = self.rfile.read(clen)
                try:
                    parsed = json.loads(raw.decode("utf-8"))
                except (UnicodeDecodeError, json.JSONDecodeError) as exc:
                    return None, (400, f"Invalid JSON body: {exc}")
                if not isinstance(parsed, dict):
                    return None, (400, "JSON request body must be an object")
                return parsed, None

            def do_GET(self) -> None:  # noqa: N802
                parsed_url = urllib.parse.urlsplit(self.path)
                path = parsed_url.path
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

                if path == "/api/settings":
                    self._send_json(200, {"ok": True, "settings": supervisor.get_settings()})
                    return

                if path == "/api/logs":
                    qs = urllib.parse.parse_qs(parsed_url.query)
                    svc = (qs.get("service") or [""])[0]
                    raw_limit = (qs.get("limit") or ["120"])[0]
                    try:
                        limit = int(raw_limit)
                    except ValueError:
                        limit = 120
                    payload = supervisor.get_logs(service=svc, limit=limit)
                    self._send_json(200 if payload.get("ok") else 404, payload)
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
                path = urllib.parse.urlsplit(self.path).path
                data, body_err = self._read_json_body()
                if body_err is not None or data is None:
                    code, msg = body_err or (400, "Invalid request body")
                    self._send_json(code, {"ok": False, "error": msg})
                    return

                if path != "/api/reset":
                    with supervisor.lock:
                        if supervisor._resetting:
                            self._send_json(409, {"ok": False, "error": "Reset in progress; please retry shortly."})
                            return

                if path == "/api/settings":
                    reset_defaults = _as_bool(data.get("reset_defaults"), False)
                    try:
                        result = supervisor.update_settings(data, reset_defaults=reset_defaults)
                    except ValueError as exc:
                        self._send_json(400, {"ok": False, "error": str(exc)})
                        return
                    self._send_json(200, result)
                    return

                if path == "/api/agy/setup":
                    force_login = _as_bool(data.get("force_login"), False)
                    auto_seed = _as_bool(data["auto_seed_welcome"], True) if "auto_seed_welcome" in data else None
                    result = supervisor.trigger_agy_setup(
                        force_login=force_login,
                        auto_seed_welcome=auto_seed,
                    )
                    self._send_json(200, result)
                    return

                if path == "/api/agy/remote-control":
                    enabled = _as_bool(data.get("enabled"), True)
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

                if path == "/api/agy/skip-welcome":
                    result = supervisor.skip_welcome_seed()
                    self._send_json(200, result)
                    return

                if path == "/api/services/restart":
                    service_name = str(data.get("service") or "").strip()
                    try:
                        result = supervisor.restart_service(service_name)
                    except ValueError as exc:
                        self._send_json(400, {"ok": False, "error": str(exc)})
                        return
                    self._send_json(200, result)
                    return

                if path == "/api/browser/start":
                    result = supervisor.start_browser()
                    self._send_json(200 if result.get("ok") else 503, result)
                    return

                if path == "/api/reset":
                    full_purge = _as_bool(data.get("full_purge", data.get("purge_all")), False)
                    purge_user_notes = _as_bool(data.get("purge_user_notes"), False)
                    result = supervisor.reset_onboarding(
                        full_purge=full_purge,
                        purge_user_notes=purge_user_notes,
                    )
                    self._send_json(200, result)
                    return

                self.send_response(404)
                self.end_headers()

            def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
                return

        self._http_server = _StatusHTTPServer(("127.0.0.1", port), Handler)
        thread = threading.Thread(target=self._http_server.serve_forever, name="status-api", daemon=True)
        thread.start()
        LOG.info("Status/health API listening on 127.0.0.1:8098")

    def _maybe_probe_agy_stats(self, now: float) -> None:
        with self.lock:
            if self._resetting or not self.agy_signed_in or self._agy_stats_probing or self._agy_welcome_seeding:
                return
            if self.agy_last_stats_check > 0.0 and now - self.agy_last_stats_check < 15.0:
                return
            self._agy_stats_probing = True
            self.agy_last_stats_check = now
            env_copy = dict(self.base_env)

        def _probe() -> None:
            try:
                stats = probe_agy_stats(env_copy)
                with self.lock:
                    if self.agy_signed_in and not self._resetting:
                        self.agy_stats = stats
            finally:
                with self.lock:
                    self._agy_stats_probing = False

        threading.Thread(target=_probe, name="agy-stats-probe", daemon=True).start()

    def _maybe_probe_pi_web_stats(self, now: float) -> None:
        with self.lock:
            if self._resetting or not self.options.enable_pi_web or self._pi_web_stats_probing:
                return
            if self.pi_web_last_stats_check > 0.0 and now - self.pi_web_last_stats_check < 15.0:
                return
            self._pi_web_stats_probing = True
            self.pi_web_last_stats_check = now

        def _probe() -> None:
            try:
                stats = probe_pi_web_stats(self.paths.pi_state)
                with self.lock:
                    if not self._resetting:
                        self.pi_web_stats = stats
            finally:
                with self.lock:
                    self._pi_web_stats_probing = False

        threading.Thread(target=_probe, name="pi-web-stats-probe", daemon=True).start()

    def _maybe_probe_agy_auth(self, now: float) -> None:
        with self.lock:
            if self._resetting or self._agy_auth_probing:
                return
            fast_poll = now < self._agy_fast_poll_until and not self.agy_signed_in
            check_interval = 2.0 if fast_poll else (60.0 if self.agy_signed_in else 15.0)
            if self.agy_last_auth_check > 0.0 and now - self.agy_last_auth_check < check_interval:
                return
            self._agy_auth_probing = True
            env_copy = dict(self.base_env)

        def _probe() -> None:
            rc_to_stop: ManagedProcess | None = None
            start_rc = False
            try:
                auth = probe_agy_auth(env_copy)
                probe_now = time.monotonic()
                with self.lock:
                    if self._resetting:
                        return
                    prev, signed_in = self._apply_agy_auth_locked(auth, probe_now)
                    remote_enabled = self.agy_remote_enabled
                    if remote_enabled and not signed_in and prev:
                        rc_to_stop = self.agy_rc_proc
                    elif remote_enabled and signed_in and not prev:
                        start_rc = True

                if start_rc:
                    LOG.info("Antigravity CLI authentication detected; preparing Remote Control server")
                    if not self._maybe_start_welcome_seed():
                        proc_to_reset: ManagedProcess | None = None
                        with self.lock:
                            if not self._resetting:
                                proc_to_reset = self._ensure_agy_rc_proc()
                                proc_to_reset.tripped = False
                                proc_to_reset.tripped_at = 0.0
                                proc_to_reset.fast_fails = 0
                                proc_to_reset.next_start_at = 0.0
                        if proc_to_reset is not None:
                            proc_to_reset.tick(time.monotonic())
                elif rc_to_stop is not None:
                    LOG.warning("Antigravity CLI credentials no longer valid; pausing Remote Control server")
                    rc_to_stop.stop(grace_s=4.0)
            finally:
                with self.lock:
                    self._agy_auth_probing = False

        threading.Thread(target=_probe, name="agy-auth-probe", daemon=True).start()

    def _tick_agy(self, now: float) -> None:
        with self.lock:
            if self._resetting:
                return
            hub_proc = self.agy_hub_proc

        if hub_proc is not None:
            hub_proc.tick(now)
            if not hub_proc.running:
                with self.lock:
                    if self.agy_hub_ready or self._agy_hub_token:
                        self.agy_hub_ready = False
                        self._agy_hub_token = ""

        self._maybe_probe_agy_auth(now)

        with self.lock:
            if self._resetting:
                return
            rc_ready = self.agy_remote_enabled and self.agy_signed_in

        if rc_ready:
            if not self._maybe_start_welcome_seed():
                with self.lock:
                    rc_proc = self._ensure_agy_rc_proc() if not self._resetting else None
                if rc_proc is not None:
                    rc_proc.tick(now)

        if self.agy_signed_in:
            self._maybe_probe_agy_stats(now)

    def _tick_browser(self, now: float) -> None:
        with self.lock:
            if self._browser_probing:
                return
            if self.browser_last_check > 0.0 and now - self.browser_last_check < 30.0:
                return
            self._browser_probing = True
            self.browser_last_check = now
            opts = self.options

        def _probe() -> None:
            try:
                snapshot = probe_browser_status(opts)
                with self.lock:
                    self.browser_status = snapshot
            finally:
                with self.lock:
                    self._browser_probing = False

        threading.Thread(target=_probe, name="browser-status-probe", daemon=True).start()

    def handle_signal(self, signum: int, _frame: Any) -> None:
        LOG.info("Received signal %d; initiating graceful shutdown", signum)
        self.stop_event.set()

    def _tick_once(self, now: float) -> None:
        with self.lock:
            resetting = self._resetting
            services_copy = list(self.services)
        if not resetting:
            for svc in services_copy:
                svc.tick(now)
            self._tick_agy(now)
            self._maybe_probe_pi_web_stats(now)
            self._maybe_sync_user_instructions(now)
        self._tick_browser(now)

    def run(self) -> int:
        signal.signal(signal.SIGTERM, self.handle_signal)
        signal.signal(signal.SIGINT, self.handle_signal)

        self._init_services()
        self._start_status_api()

        for svc in list(self.services):
            svc.start()
            if svc.name == "pi-web-sessiond":
                self._wait_for_sessiond_ready(svc)

        if self.options.extra_npm_packages:
            self._run_extra_npm_async(self.options)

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
            self._tick_once(time.monotonic())
            self.stop_event.wait(2.0)

        self.shutdown()
        return 0

    def shutdown(self) -> None:
        LOG.info("Shutting down Home Agent services")
        self._cancel_welcome_seed()

        # Stop independent services in parallel under a tight grace window so container stop stays fast
        with self.lock:
            parallel_targets: list[ManagedProcess] = []
            if self.agy_rc_proc is not None:
                parallel_targets.append(self.agy_rc_proc)
            if self.agy_hub_proc is not None:
                parallel_targets.append(self.agy_hub_proc)
            for svc in self.services:
                if svc.name in ("pi-web-server", "nginx"):
                    parallel_targets.append(svc)
            remaining_targets = [s for s in reversed(self.services) if s not in parallel_targets]

        threads: list[threading.Thread] = []
        for proc in parallel_targets:
            t = threading.Thread(target=proc.stop, kwargs={"grace_s": 4.0}, daemon=True)
            t.start()
            threads.append(t)

        # Also stop any detached local `agy server` and tmux sessions in parallel with the above
        def _stop_agy_server() -> None:
            try:
                subprocess.run(
                    ["agy", "server", "stop"],
                    env=self.base_env,
                    capture_output=True,
                    timeout=3.0,
                    check=False,
                )
            except Exception:
                pass

        t_agy = threading.Thread(target=_stop_agy_server, daemon=True)
        t_tmux = threading.Thread(target=stop_tmux_sessions, kwargs={"grace_s": 3.0}, daemon=True)
        t_agy.start()
        t_tmux.start()
        threads.extend([t_agy, t_tmux])

        for t in threads:
            t.join(timeout=5.0)

        # Stop pi-web-sessiond and ttyd after server & tmux have drained
        for svc in remaining_targets:
            svc.stop(grace_s=3.0)

        if self._http_server is not None:
            self._http_server.shutdown()
            self._http_server.server_close()

        logging.getLogger("home-agent").removeHandler(self._mem_log_handler)
        LOG.info("Shutdown complete")
