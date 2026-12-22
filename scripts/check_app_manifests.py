#!/usr/bin/env python3
"""Validate Home Assistant App manifests, options schemas, and translations."""

from __future__ import annotations

import pathlib
import re
import sys
from typing import Any

import yaml

REQUIRED_CONFIG_KEYS = ("name", "version", "slug", "description", "arch")
SUPPORTED_ARCHES = {"amd64", "aarch64", "armv7", "armhf", "i386"}
# Mirrors home-assistant/supervisor/supervisor/apps/validate.py RE_DOCKER_IMAGE_BUILD
SUPERVISOR_RE_DOCKER_IMAGE_BUILD = re.compile(
    r"^([a-zA-Z\-\.:\d{}]+/)*?([\-\w{}]+)/([\-\w{}]+)(:[\.\-\w{}]+)?$"
)


def load_yaml(path: pathlib.Path) -> Any:
    with path.open("r", encoding="utf-8") as handle:
        return yaml.safe_load(handle)


def validate_app_dir(app_dir: pathlib.Path) -> list[str]:
    errors: list[str] = []
    config_path = app_dir / "config.yaml"
    if not config_path.is_file():
        return [f"{app_dir}: missing config.yaml"]

    cfg = load_yaml(config_path)
    if not isinstance(cfg, dict):
        return [f"{config_path}: expected a YAML mapping"]

    for key in REQUIRED_CONFIG_KEYS:
        if key not in cfg or not cfg[key]:
            errors.append(f"{config_path}: missing required key '{key}'")

    arches = cfg.get("arch", [])
    if not isinstance(arches, list) or not arches:
        errors.append(f"{config_path}: 'arch' must be a non-empty list")
    else:
        for arch in arches:
            if arch not in SUPPORTED_ARCHES:
                errors.append(f"{config_path}: unsupported arch '{arch}'")

    build_path = app_dir / "build.yaml"
    if build_path.is_file():
        build_cfg = load_yaml(build_path) or {}
        build_from = build_cfg.get("build_from", {})
        for arch in arches:
            if arch not in build_from:
                errors.append(f"{build_path}: missing build_from entry for arch '{arch}'")
            else:
                img = str(build_from[arch])
                if not SUPERVISOR_RE_DOCKER_IMAGE_BUILD.match(img):
                    errors.append(
                        f"{build_path}: build_from[{arch}] ({img!r}) does not match Home Assistant Supervisor "
                        "RE_DOCKER_IMAGE_BUILD (Supervisor would silently fall back to Alpine!)"
                    )

    options = cfg.get("options") or {}
    schema = cfg.get("schema") or {}
    if not isinstance(options, dict) or not isinstance(schema, dict):
        errors.append(f"{config_path}: 'options' and 'schema' must be mappings")
        return errors

    opt_keys = set(options.keys())
    schema_keys = set(schema.keys())
    if opt_keys != schema_keys:
        missing_in_schema = sorted(opt_keys - schema_keys)
        missing_in_options = sorted(schema_keys - opt_keys)
        if missing_in_schema:
            errors.append(f"{config_path}: options missing from schema: {missing_in_schema}")
        if missing_in_options:
            errors.append(f"{config_path}: schema keys missing from options: {missing_in_options}")

    trans_dir = app_dir / "translations"
    trans_files = sorted(trans_dir.glob("*.yaml")) if trans_dir.is_dir() else []
    if not trans_files:
        errors.append(f"{app_dir}: no translation files found in translations/")

    for trans_path in trans_files:
        tdata = load_yaml(trans_path) or {}
        cfg_trans = tdata.get("configuration") or {}
        if not isinstance(cfg_trans, dict):
            errors.append(f"{trans_path}: 'configuration' must be a mapping")
            continue
        trans_keys = set(cfg_trans.keys())
        missing = sorted(opt_keys - trans_keys)
        extra = sorted(trans_keys - opt_keys)
        if missing:
            errors.append(f"{trans_path}: missing translations for options: {missing}")
        if extra:
            errors.append(f"{trans_path}: unknown translation keys: {extra}")
        for key in sorted(opt_keys & trans_keys):
            entry = cfg_trans[key]
            if not isinstance(entry, dict) or not entry.get("name"):
                errors.append(f"{trans_path}: option '{key}' must define a non-empty 'name'")

    return errors


def main(argv: list[str]) -> int:
    if len(argv) < 2:
        print("Usage: check_app_manifests.py <app-dir> [<app-dir> ...]", file=sys.stderr)
        return 2

    all_errors: list[str] = []
    for raw in argv[1:]:
        all_errors.extend(validate_app_dir(pathlib.Path(raw)))

    if all_errors:
        for err in all_errors:
            print(f"[ERROR] {err}", file=sys.stderr)
        return 1

    print(f"[OK] Validated {len(argv) - 1} Home Assistant App manifest(s)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
