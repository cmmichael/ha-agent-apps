"""Configuration loading and atomic JSON persistence helpers for Home Agent."""

from __future__ import annotations

import dataclasses
import json
import logging
import os
import pathlib
import re
import shutil
import tempfile
from typing import Any

LOG = logging.getLogger("home-agent.config")

DEFAULT_SETTINGS_PATH = pathlib.Path("/data/state/settings.json")
LEGACY_OPTIONS_PATH = pathlib.Path("/data/options.json")
DEFAULT_OPTIONS_PATH = DEFAULT_SETTINGS_PATH
VALID_DEFAULT_UIS = {"switcher", "pi_web", "agy_hub", "terminal"}
VALID_AGY_MODES = {"default", "accept-edits", "auto", "plan"}
VALID_AGY_PERMISSION_PRESETS = {"request-review", "auto", "turbo"}
DEFAULT_AGY_PERMISSION_PRESET = "turbo"
VALID_THEMES = {"dark", "light"}
NPM_PACKAGE_SPEC_RE = re.compile(r"^(?:@[a-z0-9._-]+/)?[a-z0-9._-]+(?:@[A-Za-z0-9._^~>=<+-]+)?$", re.IGNORECASE)


@dataclasses.dataclass(frozen=True)
class AppOptions:
    default_ui: str = "switcher"
    working_directory: str = "/homeassistant"
    enable_pi_web: bool = True
    pi_web_allowed_hosts: tuple[str, ...] = ()
    agy_remote_name: str = ""
    enable_agy_hub: bool = False
    agy_default_mode: str = "default"
    agy_default_model: str = ""
    gemini_api_key: str = ""
    enable_ha_mcp: bool = True
    browser_cdp_host: str = ""
    browser_allowed_hosts: tuple[str, ...] = ()
    browser_allow_external: bool = False
    browser_max_tabs: int = 4
    enable_playwright_mcp: bool = False
    terminal_font_size: int = 14
    terminal_theme: str = "dark"
    terminal_persistence: bool = True
    extra_npm_packages: tuple[str, ...] = ()
    debug_logging: bool = False

    def redacted_summary(self) -> dict[str, Any]:
        """Return a log-safe dictionary with secrets masked."""
        data = dataclasses.asdict(self)
        data["gemini_api_key"] = "***set***" if self.gemini_api_key else ""
        return data


def _as_bool(value: Any, default: bool) -> bool:
    if isinstance(value, bool):
        return value
    if value is None:
        return default
    return str(value).strip().lower() not in {"false", "0", "no", "off", ""}


def _as_int(value: Any, default: int, minimum: int, maximum: int) -> int:
    if isinstance(value, bool) or value is None:
        return default
    try:
        parsed = int(value)
    except (TypeError, ValueError):
        return default
    return max(minimum, min(maximum, parsed))


def _as_str_tuple(value: Any) -> tuple[str, ...]:
    if isinstance(value, str):
        items = [part.strip() for part in value.replace("\n", ",").split(",")]
        return tuple(item for item in items if item)
    if not isinstance(value, (list, tuple)):
        return ()
    cleaned = []
    for item in value:
        if item is None:
            continue
        text = str(item).strip()
        if text:
            cleaned.append(text)
    return tuple(cleaned)


def validate_working_directory(raw_path: str) -> str:
    """Validate that a user-supplied working_directory is a safe, existing absolute directory."""
    text = str(raw_path or "").strip()
    if not text or "\x00" in text:
        raise ValueError("Working directory must be a non-empty absolute path.")
    p = pathlib.Path(text)
    if not p.is_absolute():
        raise ValueError(f"Working directory must be an absolute path: {text!r}")
    if ".." in p.parts:
        raise ValueError(f"Working directory must not contain '..' segments: {text!r}")
    if not p.is_dir():
        raise ValueError(f"Working directory does not exist or is not a directory: {text!r}")
    return str(p)


def validate_npm_package_spec(spec: str) -> bool:
    """Return True if `spec` is a safe npm package identifier (rejecting flags/shell chars)."""
    cleaned = str(spec or "").strip()
    if not cleaned or cleaned.startswith("-") or len(cleaned) > 160:
        return False
    return bool(NPM_PACKAGE_SPEC_RE.match(cleaned))


def read_json_safe(path: pathlib.Path, default: Any = None) -> Any:
    """Read JSON from disk, returning `default` on missing or invalid JSON."""
    try:
        with path.open("r", encoding="utf-8") as handle:
            return json.load(handle)
    except (OSError, json.JSONDecodeError):
        return {} if default is None else default


def write_text_atomic(path: pathlib.Path, content: str, mode: int = 0o644) -> None:
    """Atomically write UTF-8 text to `path`, creating parent directories."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=f".{path.name}.", dir=str(path.parent))
    tmp_path = pathlib.Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(content)
            handle.flush()
            os.fsync(handle.fileno())
        os.chmod(tmp_path, mode)
        os.replace(tmp_path, path)
    except Exception:
        tmp_path.unlink(missing_ok=True)
        raise


def write_json_atomic(path: pathlib.Path, data: Any, mode: int = 0o644) -> None:
    """Atomically write formatted JSON to `path`, creating parent directories."""
    rendered = json.dumps(data, indent=2, sort_keys=True) + "\n"
    write_text_atomic(path, rendered, mode=mode)


def options_to_dict(options: AppOptions, *, include_secrets: bool = False) -> dict[str, Any]:
    """Serialize AppOptions to a JSON-friendly dict (redacting secrets by default)."""
    data: dict[str, Any] = {
        "default_ui": options.default_ui,
        "working_directory": options.working_directory,
        "enable_pi_web": options.enable_pi_web,
        "pi_web_allowed_hosts": list(options.pi_web_allowed_hosts),
        "agy_remote_name": options.agy_remote_name,
        "enable_agy_hub": options.enable_agy_hub,
        "agy_default_mode": options.agy_default_mode,
        "agy_default_model": options.agy_default_model,
        "enable_ha_mcp": options.enable_ha_mcp,
        "browser_cdp_host": options.browser_cdp_host,
        "browser_allowed_hosts": list(options.browser_allowed_hosts),
        "browser_allow_external": options.browser_allow_external,
        "browser_max_tabs": options.browser_max_tabs,
        "enable_playwright_mcp": options.enable_playwright_mcp,
        "terminal_font_size": options.terminal_font_size,
        "terminal_theme": options.terminal_theme,
        "terminal_persistence": options.terminal_persistence,
        "extra_npm_packages": list(options.extra_npm_packages),
        "debug_logging": options.debug_logging,
    }
    if include_secrets:
        data["gemini_api_key"] = options.gemini_api_key
    else:
        data["gemini_api_key_set"] = bool(options.gemini_api_key)
    return data


def parse_options(raw: dict[str, Any], *, base: AppOptions | None = None) -> AppOptions:
    """Validate and coerce a raw settings mapping into AppOptions."""
    if not isinstance(raw, dict):
        raw = {}

    merged: dict[str, Any] = options_to_dict(base, include_secrets=True) if base is not None else {}
    for key, value in raw.items():
        if key == "gemini_api_key":
            # Keep existing stored key unless explicitly set non-empty or cleared via clear_gemini_api_key
            text = str(value or "").strip()
            if text:
                merged["gemini_api_key"] = text
            elif base is None:
                merged["gemini_api_key"] = ""
            continue
        if key == "clear_gemini_api_key":
            continue
        merged[key] = value
    if _as_bool(raw.get("clear_gemini_api_key"), False):
        merged["gemini_api_key"] = ""

    default_ui = str(merged.get("default_ui") or "switcher").strip()
    if default_ui not in VALID_DEFAULT_UIS:
        default_ui = "switcher"

    working_directory = str(merged.get("working_directory") or "/homeassistant").strip() or "/homeassistant"

    agy_mode = str(merged.get("agy_default_mode") or "default").strip()
    if agy_mode not in VALID_AGY_MODES:
        agy_mode = "default"

    theme = str(merged.get("terminal_theme") or "dark").strip()
    if theme not in VALID_THEMES:
        theme = "dark"

    raw_remote_name = str(merged.get("agy_remote_name") or "")
    agy_remote_name = "".join(ch if ch.isprintable() and ch not in "\r\n\t" else " " for ch in raw_remote_name).strip()
    agy_remote_name = " ".join(agy_remote_name.split())[:64]

    return AppOptions(
        default_ui=default_ui,
        working_directory=working_directory,
        enable_pi_web=_as_bool(merged.get("enable_pi_web"), True),
        pi_web_allowed_hosts=_as_str_tuple(merged.get("pi_web_allowed_hosts")),
        agy_remote_name=agy_remote_name,
        enable_agy_hub=_as_bool(merged.get("enable_agy_hub"), False),
        agy_default_mode=agy_mode,
        agy_default_model=str(merged.get("agy_default_model") or "").strip(),
        gemini_api_key=str(merged.get("gemini_api_key") or "").strip(),
        enable_ha_mcp=_as_bool(merged.get("enable_ha_mcp"), True),
        browser_cdp_host=str(merged.get("browser_cdp_host") or "").strip(),
        browser_allowed_hosts=_as_str_tuple(merged.get("browser_allowed_hosts")),
        browser_allow_external=_as_bool(merged.get("browser_allow_external"), False),
        browser_max_tabs=_as_int(merged.get("browser_max_tabs"), 4, 1, 16),
        enable_playwright_mcp=_as_bool(merged.get("enable_playwright_mcp"), False),
        terminal_font_size=_as_int(merged.get("terminal_font_size"), 14, 10, 24),
        terminal_theme=theme,
        terminal_persistence=_as_bool(merged.get("terminal_persistence"), True),
        extra_npm_packages=_as_str_tuple(merged.get("extra_npm_packages")),
        debug_logging=_as_bool(merged.get("debug_logging"), False),
    )


def save_options(options: AppOptions, path: pathlib.Path = DEFAULT_SETTINGS_PATH) -> None:
    """Persist Web UI settings atomically with restrictive permissions."""
    write_json_atomic(path, options_to_dict(options, include_secrets=True), mode=0o600)


def _read_settings_file(path: pathlib.Path) -> dict[str, Any]:
    try:
        with path.open("r", encoding="utf-8") as handle:
            data = json.load(handle)
        if isinstance(data, dict):
            return data
        LOG.warning("Settings file %s did not contain a JSON object; using defaults", path)
    except json.JSONDecodeError as exc:
        LOG.warning("Corrupt settings JSON in %s (%s); preserving backup and using defaults", path, exc)
        backup = path.with_name(f"{path.name}.corrupt")
        try:
            shutil.copy2(path, backup)
        except OSError:
            pass
    except OSError as exc:
        LOG.warning("Could not read settings file %s (%s); using defaults", path, exc)
    return {}


def load_options(
    path: pathlib.Path | None = None,
    *,
    legacy_path: pathlib.Path | None = LEGACY_OPTIONS_PATH,
) -> AppOptions:
    """Load Home Agent settings from Web UI state, migrating legacy HA options.json once if present."""
    if path is not None:
        raw = _read_settings_file(path) if path.is_file() else {}
        return parse_options(raw)

    settings_path = DEFAULT_SETTINGS_PATH
    if settings_path.is_file():
        return parse_options(_read_settings_file(settings_path))

    if legacy_path is not None and legacy_path.is_file():
        legacy_raw = read_json_safe(legacy_path, default={})
        if isinstance(legacy_raw, dict) and legacy_raw:
            migrated = parse_options(legacy_raw)
            try:
                save_options(migrated, settings_path)
            except OSError:
                pass
            return migrated

    return AppOptions()
