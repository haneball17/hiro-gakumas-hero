"""Outer-shell wrapper around hiro_local_core.resolve_dmm_locale that reads os.environ."""

from __future__ import annotations

import os
from collections.abc import Mapping

from hiro_local_core import DmmLocale
from hiro_local_core import resolve_dmm_locale as _core_resolve_dmm_locale


def resolve_dmm_locale(raw: str | None = None, *, env: Mapping[str, str] | None = None) -> DmmLocale:
    """Resolve HIRO_DMM_LOCALE ('ja' default, 'zh-CN'); read os.environ when raw and env are omitted."""
    if raw is None and env is None:
        return _core_resolve_dmm_locale(None, env=os.environ)
    return _core_resolve_dmm_locale(raw, env=env)
