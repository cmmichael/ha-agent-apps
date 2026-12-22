#!/usr/bin/env python3
"""Repository wrapper delegating to the canonical ha-public-hygiene scanner."""

from __future__ import annotations

import importlib.machinery
import importlib.util
import pathlib
import sys

CANONICAL = pathlib.Path(__file__).resolve().parents[1] / "home-agent/rootfs/usr/local/bin/ha-public-hygiene"


def _load_canonical():
    loader = importlib.machinery.SourceFileLoader("ha_public_hygiene", str(CANONICAL))
    spec = importlib.util.spec_from_loader("ha_public_hygiene", loader)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules["ha_public_hygiene"] = module
    spec.loader.exec_module(module)
    return module


def main(argv: list[str] | None = None) -> int:
    mod = _load_canonical()
    return int(mod.main(argv))


if __name__ == "__main__":
    raise SystemExit(main())
