"""Offline proof for the minimal safety-preserving adapter of upstream 15ecc6ba comm_error.py.

Verifies without merging upstream or modifying src/hiro/loop/comm_error.py that:
1. Raw upstream 15ecc6ba:src/hiro/loop/comm_error.py fails analyze_comm_error_source_static.
2. Replacing only the session_expired click('タイトルへ') action with a zero-click ResumeBlocked
   passes analyze_comm_error_source_static with zero violations.
3. The adapted module recognizes session_expired and manual_title and stops with 0 clicks,
   while preserving retry ('リトライ') and to_title ('閉じる') behavior.
"""

from __future__ import annotations

import hashlib
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from tools.upstream_triage import analyze_comm_error_source_static  # noqa: E402

pytestmark = [pytest.mark.synthetic, pytest.mark.play_free]

UPSTREAM_SHA = "15ecc6ba6a7ac13efcc860f04689b2b7ef9b1e2d"
UPSTREAM_COMM_ERROR_LF_SHA256 = "06ee654e92b2d4722f7861caf95af66d8a74cd4d7ee96bbf4c77ee99ee1fba07"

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
        check=True,
    )
    normalized = proc.stdout.replace(b"\r\n", b"\n")
    digest = hashlib.sha256(normalized).hexdigest()
    assert digest == UPSTREAM_COMM_ERROR_LF_SHA256, f"unexpected upstream comm_error.py SHA256: {digest}"
    return normalized.decode("utf-8")


def _apply_minimal_adapter(source: str) -> str:
    assert _OLD_BLOCK in source, "expected session_expired click block in upstream comm_error.py"
    return source.replace(_OLD_BLOCK, _NEW_BLOCK, 1)


def _run_adapted_in_subprocess(source: str, tmp_path: Path) -> dict[str, object]:
    """Run the statically verified adapter in an isolated child process without mutating pytest sys.modules."""
    import json
    import os

    static_res = analyze_comm_error_source_static(source)
    assert static_res["safe"] is True and static_res["reasons"] == [], static_res

    module_path = tmp_path / "adapted_comm_error.py"
    module_path.write_text(source, encoding="utf-8")
    runner = tmp_path / "runner.py"
    runner.write_text(
        """
import importlib.util, json, sys, types
from pathlib import Path

class _DateChanged(Exception): pass
class _ResumeBlocked(Exception): pass

mod_date = types.ModuleType("hiro.loop.date_change")
mod_date.DateChanged = _DateChanged
mod_err = types.ModuleType("hiro.loop.errors")
mod_err.ResumeBlocked = _ResumeBlocked
mod_tn = types.ModuleType("hiro.vision.textnorm")
mod_tn.fold = lambda s: s.replace("夕", "タ").replace("べ", "へ").replace(" ", "").replace("\\u3000", "")
mod_tn.contains = lambda text, needle: mod_tn.fold(needle) in mod_tn.fold(text)
sys.modules["hiro.loop.date_change"] = mod_date
sys.modules["hiro.loop.errors"] = mod_err
sys.modules["hiro.vision.textnorm"] = mod_tn

spec = importlib.util.spec_from_file_location("adapted_comm_error", Path(sys.argv[1]))
mod = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mod)

clicks = []
out = {}

expired_boxes = [
    ("通信エラー", 0.99, (260, 420, 460, 460)),
    ("別の端末でログインされたか、アクセストークンの有効", 0.99, (80, 500, 640, 535)),
    ("期限が切れたため、タイトルへ戻ります。", 0.99, (80, 540, 640, 575)),
    ("タイトルへ", 0.99, (280, 720, 440, 760)),
]
out["expired_kind"] = mod.comm_error(expired_boxes)["kind"]
try:
    mod.handle(expired_boxes, lambda x, y: clicks.append((x, y)), sleep=lambda _s: None)
    out["expired_raised"] = False
except _ResumeBlocked:
    out["expired_raised"] = True
out["expired_clicks"] = list(clicks)

manual_boxes = [
    ("通信エラー", 0.99, (260, 420, 460, 460)),
    ("不明なエラー内容です", 0.99, (120, 520, 600, 560)),
    ("タイトルへ", 0.99, (280, 720, 440, 760)),
]
out["manual_kind"] = mod.comm_error(manual_boxes)["kind"]
try:
    mod.handle(manual_boxes, lambda x, y: clicks.append((x, y)), sleep=lambda _s: None)
    out["manual_raised"] = False
except _ResumeBlocked:
    out["manual_raised"] = True
out["manual_clicks"] = list(clicks)

retry_boxes = [
    ("通信エラー", 0.99, (260, 420, 460, 460)),
    ("タイトルへ", 0.99, (160, 720, 320, 760)),
    ("リトライ", 0.99, (400, 720, 560, 760)),
]
out["retry_ret"] = mod.handle(retry_boxes, lambda x, y: clicks.append((x, y)), sleep=lambda _s: None)
out["retry_clicks"] = list(clicks)

close_boxes = [
    ("通信エラー", 0.99, (260, 420, 460, 460)),
    ("閉じる", 0.99, (280, 720, 440, 760)),
]
try:
    mod.handle(close_boxes, lambda x, y: clicks.append((x, y)), sleep=lambda _s: None)
    out["close_raised"] = False
except _DateChanged:
    out["close_raised"] = True
out["close_clicks"] = list(clicks)

print(json.dumps(out))
""",
        encoding="utf-8",
    )
    minimal_env = {"PYTHONUTF8": "1", "PATH": os.environ.get("PATH", "")}
    for key in ("SYSTEMROOT", "SystemRoot", "WINDIR", "TEMP", "TMP"):
        if key in os.environ:
            minimal_env[key] = os.environ[key]
    proc = subprocess.run(
        [sys.executable, "-I", "-X", "utf8", str(runner), str(module_path)],
        cwd=tmp_path,
        env=minimal_env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,
    )
    assert proc.returncode == 0, f"stdout={proc.stdout}\nstderr={proc.stderr}"
    return json.loads(proc.stdout)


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
    out = _run_adapted_in_subprocess(adapted_src, tmp_path)

    assert out["expired_kind"] == "session_expired"
    assert out["expired_raised"] is True
    assert out["expired_clicks"] == []
    assert out["manual_kind"] == "manual_title"
    assert out["manual_raised"] is True
    assert out["manual_clicks"] == []
    assert out["retry_ret"] == "retry"
    assert out["retry_clicks"] == [[480, 740]]
    assert out["close_raised"] is True
    assert out["close_clicks"] == [[480, 740], [360, 740]]
