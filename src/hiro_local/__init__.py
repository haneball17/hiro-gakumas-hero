"""Local compatibility adapters and protocol clients for Hiro (ADR-0003)."""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path


def ensure_core_importable() -> None:
    """Resolve hiro_local_core from packages/hiro_local_core/src when not installed as a wheel."""
    if importlib.util.find_spec("hiro_local_core") is not None:
        return
    core_src = Path(__file__).resolve().parents[2] / "packages" / "hiro_local_core" / "src"
    if core_src.is_dir():
        core_str = str(core_src)
        if core_str not in sys.path:
            sys.path.append(core_str)


ensure_core_importable()
