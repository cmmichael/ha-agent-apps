"""Configuration loading and atomic JSON persistence helpers for Home Agent."""

from __future__ import annotations

import dataclasses
import json
import os
import pathlib
import tempfile
from typing import Any

DEFAULT_OPTIONS_PATH = pathlib.Path("/data/options.json")
VALID_DEFAULT_UIS = {"switcher", "pi_web", "agy_hub", "terminal"}
VALID_AGY_MODES = {"default", "accept-edits", "auto", "plan"}
VALID_AGY_PERMISSION_PRESETS = {"request-review", "auto", "turbo"}
VALID_THEMES = {"dark", "light"}


@dataclasses.dataclass(frozen=True)
class AppOptions:
    default_ui: str = "switcher"
    working_directory: str = "/homeassistant"
    enable_pi_web: bool = True
    pi_web_allowed_hosts: tuple[str, ...] = ()
    enable_agy_remote_control: bool = False
    agy_remote_name: str = ""
    enable_agy_hub: bool = False
    agy_default_mode: str = "default"
    agy_permission_preset: str = "request-review"
    agy_default_model: str = ""
    auto_seed_welcome: bool = True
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
    if not isinstance(value, list):
        return ()
    cleaned = []
    for item in value:
        if item is None:
            continue
        text = str(item).strip()
        if text:
            cleaned.append(text)
    return tuple(cleaned)


def read_json_safe(path: pathlib.Path, default: Any = None) -> Any:
    """Read JSON from disk, returning `default` on missing or invalid JSON."""
    try:
        with path.open("r", encoding="utf-8") as handle:
            return json.load(handle)
    except (OSError, json.JSONDecodeError):
        return {} if default is None else default


def write_json_atomic(path: pathlib.Path, data: Any, mode: int = 0o644) -> None:
    """Atomically write formatted JSON to `path`, creating parent directories."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=f".{path.name}.", dir=str(path.parent))
    tmp_path = pathlib.Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(data, handle, indent=2, sort_keys=True)
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.chmod(tmp_path, mode)
        os.replace(tmp_path, path)
    except Exception:
        tmp_path.unlink(missing_ok=True)
        raise


def load_options(path: pathlib.Path = DEFAULT_OPTIONS_PATH) -> AppOptions:
    """Load Home Assistant App options with resilient fallbacks."""
    raw = read_json_safe(path, default={})
    if not isinstance(raw, dict):
        raw = {}

    default_ui = str(raw.get("default_ui") or "switcher").strip()
    if default_ui not in VALID_DEFAULT_UIS:
        default_ui = "switcher"

    working_directory = str(raw.get("working_directory") or "/homeassistant").strip() or "/homeassistant"

    agy_mode = str(raw.get("agy_default_mode") or "default").strip()
    if agy_mode not in VALID_AGY_MODES:
        agy_mode = "default"

    agy_preset = str(raw.get("agy_permission_preset") or "request-review").strip()
    if agy_preset not in VALID_AGY_PERMISSION_PRESETS:
        agy_preset = "request-review"

    theme = str(raw.get("terminal_theme") or "dark").strip()
    if theme not in VALID_THEMES:
        theme = "dark"

    return AppOptions(
        default_ui=default_ui,
        working_directory=working_directory,
        enable_pi_web=_as_bool(raw.get("enable_pi_web"), True),
        pi_web_allowed_hosts=_as_str_tuple(raw.get("pi_web_allowed_hosts")),
        enable_agy_remote_control=_as_bool(raw.get("enable_agy_remote_control"), False),
        agy_remote_name=str(raw.get("agy_remote_name") or "").strip(),
        enable_agy_hub=_as_bool(raw.get("enable_agy_hub"), False),
        agy_default_mode=agy_mode,
        agy_permission_preset=agy_preset,
        agy_default_model=str(raw.get("agy_default_model") or "").strip(),
        auto_seed_welcome=_as_bool(raw.get("auto_seed_welcome"), True),
        gemini_api_key=str(raw.get("gemini_api_key") or "").strip(),
        enable_ha_mcp=_as_bool(raw.get("enable_ha_mcp"), True),
        browser_cdp_host=str(raw.get("browser_cdp_host") or "").strip(),
        browser_allowed_hosts=_as_str_tuple(raw.get("browser_allowed_hosts")),
        browser_allow_external=_as_bool(raw.get("browser_allow_external"), False),
        browser_max_tabs=_as_int(raw.get("browser_max_tabs"), 4, 1, 16),
        enable_playwright_mcp=_as_bool(raw.get("enable_playwright_mcp"), False),
        terminal_font_size=_as_int(raw.get("terminal_font_size"), 14, 10, 24),
        terminal_theme=theme,
        terminal_persistence=_as_bool(raw.get("terminal_persistence"), True),
        extra_npm_packages=_as_str_tuple(raw.get("extra_npm_packages")),
        debug_logging=_as_bool(raw.get("debug_logging"), False),
    )
