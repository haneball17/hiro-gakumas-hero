"""Offline proof for the minimal safety-preserving adapter of upstream 15ecc6ba comm_error.py.

Verifies without merging upstream or modifying src/hiro/loop/comm_error.py that:
1. Raw upstream 15ecc6ba:src/hiro/loop/comm_error.py fails analyze_comm_error_source_static.
2. Replacing only the session_expired click('タイトルへ') action with a zero-click ResumeBlocked
   passes analyze_comm_error_source_static with zero violations.
3. The adapted module recognizes session_expired and manual_title and stops with 0 clicks,
   while preserving retry ('リトライ') and to_title ('閉じる') behavior.
"""

from __future__ import annotations

import importlib.util
import subprocess
import sys
import types
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from tools.upstream_triage import analyze_comm_error_source_static  # noqa: E402

pytestmark = [pytest.mark.synthetic, pytest.mark.play_free]

UPSTREAM_SHA = "15ecc6ba6a7ac13efcc860f04689b2b7ef9b1e2d"

_OLD_BLOCK = """    if e["kind"] == "session_expired":
        again = comm_error(recheck()) if recheck is not None else None
        if not same_title_button(e, again):
            logger.warning("通信エラー（登录失效）：另一帧没核对上「タイトルへ」的位置（%s），这一拍不点", again)
            return "session_expired_unverified"
        logger.warning("通信エラー（登录失效）：两帧核对过，点一次「タイトルへ」%s，然后停机", e["title_button"])
        click(*e["title_button"])
        sleep(RETRY_SETTLE)
        raise ResumeBlocked(EXPIRED_STOP)"""

_NEW_BLOCK = """    if e["kind"] == "session_expired":
        logger.warning("通信エラー（登录失效）：按本地安全规则不点「タイトルへ」，直接停机交给人处理")
        raise ResumeBlocked("游戏提示登录已失效（别的设备登录了这个账号，或登录过期），已按安全规则停下且未点击「タイトルへ」。")"""


def _load_upstream_comm_error() -> str:
    proc = subprocess.run(
        ["git", "show", f"{UPSTREAM_SHA}:src/hiro/loop/comm_error.py"],
        cwd=ROOT,
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=True,
    )
    return proc.stdout


def _apply_minimal_adapter(source: str) -> str:
    assert _OLD_BLOCK in source, "expected session_expired click block in upstream comm_error.py"
    return source.replace(_OLD_BLOCK, _NEW_BLOCK, 1)


def _load_adapted_module(source: str, tmp_path: Path) -> tuple[types.ModuleType, type[Exception], type[Exception]]:
    class _DateChanged(Exception):
        pass

    class _ResumeBlocked(Exception):
        pass

    mod_date = types.ModuleType("hiro.loop.date_change")
    mod_date.DateChanged = _DateChanged  # type: ignore[attr-defined]
    mod_err = types.ModuleType("hiro.loop.errors")
    mod_err.ResumeBlocked = _ResumeBlocked  # type: ignore[attr-defined]
    mod_tn = types.ModuleType("hiro.vision.textnorm")
    mod_tn.fold = lambda s: s.replace("夕", "タ").replace("べ", "へ").replace(" ", "").replace("　", "")  # type: ignore[attr-defined]
    mod_tn.contains = lambda text, needle: mod_tn.fold(needle) in mod_tn.fold(text)  # type: ignore[attr-defined]

    module_path = tmp_path / "adapted_comm_error.py"
    module_path.write_text(source, encoding="utf-8")
    spec = importlib.util.spec_from_file_location("adapted_comm_error", module_path)
    assert spec is not None and spec.loader is not None

    saved = {k: sys.modules.get(k) for k in ("hiro.loop.date_change", "hiro.loop.errors", "hiro.vision.textnorm")}
    try:
        sys.modules["hiro.loop.date_change"] = mod_date
        sys.modules["hiro.loop.errors"] = mod_err
        sys.modules["hiro.vision.textnorm"] = mod_tn
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        return mod, _DateChanged, _ResumeBlocked
    finally:
        for k, v in saved.items():
            if v is None:
                sys.modules.pop(k, None)
            else:
                sys.modules[k] = v


def test_upstream_15ecc6ba_fails_static_guard_and_minimal_adapter_passes() -> None:
    upstream_src = _load_upstream_comm_error()
    raw_res = analyze_comm_error_source_static(upstream_src)
    assert raw_res["safe"] is False
    assert any("title_button" in r for r in raw_res["reasons"])

    adapted_src = _apply_minimal_adapter(upstream_src)
    adapted_res = analyze_comm_error_source_static(adapted_src)
    assert adapted_res["safe"] is True
    assert adapted_res["reasons"] == []


def test_minimal_adapter_stops_on_session_expired_with_zero_clicks(tmp_path: Path) -> None:
    adapted_src = _apply_minimal_adapter(_load_upstream_comm_error())
    mod, date_changed_exc, resume_blocked_exc = _load_adapted_module(adapted_src, tmp_path)

    expired_boxes = [
        ("通信エラー", 0.99, (260, 420, 460, 460)),
        ("別の端末でログインされたか、アクセストークンの有効", 0.99, (80, 500, 640, 535)),
        ("期限が切れたため、タイトルへ戻ります。", 0.99, (80, 540, 640, 575)),
        ("タイトルへ", 0.99, (280, 720, 440, 760)),
    ]
    clicks: list[tuple[int, int]] = []
    assert mod.comm_error(expired_boxes)["kind"] == "session_expired"
    with pytest.raises(resume_blocked_exc):
        mod.handle(expired_boxes, lambda x, y: clicks.append((x, y)), sleep=lambda _s: None)
    assert clicks == []

    manual_boxes = [
        ("通信エラー", 0.99, (260, 420, 460, 460)),
        ("不明なエラー内容です", 0.99, (120, 520, 600, 560)),
        ("タイトルへ", 0.99, (280, 720, 440, 760)),
    ]
    assert mod.comm_error(manual_boxes)["kind"] == "manual_title"
    with pytest.raises(resume_blocked_exc):
        mod.handle(manual_boxes, lambda x, y: clicks.append((x, y)), sleep=lambda _s: None)
    assert clicks == []

    retry_boxes = [
        ("通信エラー", 0.99, (260, 420, 460, 460)),
        ("タイトルへ", 0.99, (160, 720, 320, 760)),
        ("リトライ", 0.99, (400, 720, 560, 760)),
    ]
    assert mod.handle(retry_boxes, lambda x, y: clicks.append((x, y)), sleep=lambda _s: None) == "retry"
    assert clicks == [(480, 740)]

    close_boxes = [
        ("通信エラー", 0.99, (260, 420, 460, 460)),
        ("閉じる", 0.99, (280, 720, 440, 760)),
    ]
    with pytest.raises(date_changed_exc):
        mod.handle(close_boxes, lambda x, y: clicks.append((x, y)), sleep=lambda _s: None)
    assert clicks == [(480, 740), (360, 740)]
