"""pstack 隔离架构守卫、素材/敏感物隔离与安全红线契约测试。

全部标记为 synthetic 且不可跳过，由 tools/pstack_gate.py 与 CI 门禁强制执行。
"""

from __future__ import annotations

import ast
import re
import subprocess
from pathlib import Path
from types import SimpleNamespace

from hiro.loop import ap_refill, comm_error
from hiro.loop.errors import ResumeBlocked
from hiro.runtime import UNKNOWN, DangerBlocked, Frame, Runtime, guard, interrupts, nav, opening
from hiro.vision.ocr import Box, Text
from hiro.vision.ui_templates import Match

import numpy as np
import pytest

ROOT = Path(__file__).resolve().parents[1]
pytestmark = [pytest.mark.synthetic, pytest.mark.play_free]

PURE_STATE_MODULES = (
    "src/hiro/loop/reduce.py",
    "src/hiro/loop/transitions.py",
    "src/hiro/loop/events.py",
    "src/hiro/state/invariants.py",
    "src/hiro/state/produce.py",
    "src/hiro/state/modes.py",
    "src/hiro/state/events.py",
    "src/hiro/state/memory_priority.py",
)

DESIGNATED_IO_ENTRIES = (
    "src/hiro/state/master_update.py",
    "src/hiro/state/catalog.py",
    "src/hiro/state/schedule_templates.py",
)

FORBIDDEN_PURE_IMPORTS = (
    "hiro.devices",
    "hiro.runtime",
    "hiro.vision",
    "hiro.exec",
    "urllib",
    "http",
    "socket",
    "requests",
    "httpx",
    "sqlite3",
    "subprocess",
    "shutil",
    "pathlib",
    "io",
    "os",
)

FORBIDDEN_PURE_CALLS = frozenset({"open", "read_text", "write_text", "read_bytes", "write_bytes", "urlopen", "connect"})

ALLOWED_CONTRACTS_LAZY_HOOKS = frozenset(
    {
        ("src/hiro/contracts/trace.py", "hiro.devices.base", "native_for"),
        ("src/hiro/contracts/trace.py", "hiro.devices.base", "platform_meta"),
    }
)

ALLOWED_NON_PACK_IMAGES = frozenset(
    {
        "app/icon/hiro-mark.png",
        "app/kit/logo.png",
        "app/resources/icon.png",
    }
)

IMAGE_EXTS = frozenset({".png", ".jpg", ".jpeg", ".webp", ".bmp", ".gif"})
SECRET_EXTS = frozenset({".pem", ".key", ".p12", ".pfx"})
SECRET_NAMES = frozenset({"id_rsa", "id_ed25519", "credentials.json", "secrets.json"})


def _iter_python_files(*rel_dirs: str) -> list[Path]:
    out: list[Path] = []
    for rel in rel_dirs:
        base = ROOT / rel
        if not base.exists():
            continue
        for p in sorted(base.rglob("*.py")):
            parts = p.relative_to(ROOT).parts
            if "vendor" in parts or "__pycache__" in parts:
                continue
            out.append(p)
    return out


def _import_names(tree: ast.AST) -> list[tuple[str, tuple[str, ...], int]]:
    items: list[tuple[str, tuple[str, ...], int]] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                items.append((alias.name, (), node.lineno))
        elif isinstance(node, ast.ImportFrom) and node.module:
            items.append((node.module, tuple(a.name for a in node.names), node.lineno))
    return items


def _matches_prefix(mod: str, prefix: str) -> bool:
    return mod == prefix or mod.startswith(prefix + ".")


def test_no_kaa_or_kotonebot_imports() -> None:
    """源码、工具、脚本与 app/ 中不得出现 kaa / kotonebot 导入。"""
    py_violations: list[str] = []
    for p in _iter_python_files("src", "tools", "scripts"):
        tree = ast.parse(p.read_text(encoding="utf-8"), filename=str(p))
        for mod, _, lineno in _import_names(tree):
            top = mod.split(".", 1)[0]
            if top in ("kaa", "kotonebot"):
                py_violations.append(f"{p.relative_to(ROOT).as_posix()}:{lineno} -> {mod}")
    assert not py_violations, f"发现禁止的 KAA/kotonebot 导入：{py_violations}"

    app_dir = ROOT / "app"
    if app_dir.exists():
        app_violations: list[str] = []
        pattern = re.compile(r"(?:^|\s)(?:from|import)\s+(?:kaa|kotonebot)\b|['\"](?:kaa|kotonebot)(?:[./]|['\"])")
        for p in sorted(app_dir.rglob("*")):
            if not p.is_file() or p.suffix.lower() not in {".go", ".py", ".js", ".ts"}:
                continue
            if "__pycache__" in p.parts:
                continue
            for lineno, line in enumerate(p.read_text(encoding="utf-8", errors="ignore").splitlines(), 1):
                if pattern.search(line):
                    app_violations.append(f"{p.relative_to(ROOT).as_posix()}:{lineno}")
        assert not app_violations, f"app/ 中发现禁止的 KAA 引用：{app_violations}"


def test_contracts_layer_isolation() -> None:
    """hiro.contracts 不得依赖 devices/runtime/loop/vision（仅精确白名单保留既有 2 处 trace 延迟钩子）。"""
    forbidden_prefixes = ("hiro.devices", "hiro.runtime", "hiro.loop", "hiro.vision")
    found_hooks: set[tuple[str, str, str]] = set()
    bad_imports: list[str] = []

    for p in _iter_python_files("src/hiro/contracts"):
        rel = p.relative_to(ROOT).as_posix()
        tree = ast.parse(p.read_text(encoding="utf-8"), filename=str(p))
        for node in tree.body:
            if isinstance(node, (ast.Import, ast.ImportFrom)):
                for mod, _, lineno in _import_names(node):
                    if any(_matches_prefix(mod, pref) for pref in forbidden_prefixes):
                        bad_imports.append(f"{rel}:{lineno} (top-level) -> {mod}")

        for mod, names, lineno in _import_names(tree):
            if any(_matches_prefix(mod, pref) for pref in forbidden_prefixes):
                if not names:
                    bad_imports.append(f"{rel}:{lineno} -> {mod}")
                    continue
                for name in names:
                    hook = (rel, mod, name)
                    if hook in ALLOWED_CONTRACTS_LAZY_HOOKS:
                        found_hooks.add(hook)
                    else:
                        bad_imports.append(f"{rel}:{lineno} -> {mod}.{name}")

    assert not bad_imports, f"hiro.contracts 存在越界依赖：{bad_imports}"
    assert found_hooks == ALLOWED_CONTRACTS_LAZY_HOOKS, (
        f"contracts 白名单钩子与预期不符：got={sorted(found_hooks)}, want={sorted(ALLOWED_CONTRACTS_LAZY_HOOKS)}"
    )


def test_pure_state_modules_have_no_io_network_or_device() -> None:
    """纯状态模块清单不得导入设备/网络/文件 I/O 模块或调用文件/网络 I/O 函数。"""
    for rel in DESIGNATED_IO_ENTRIES:
        assert rel not in PURE_STATE_MODULES
        assert (ROOT / rel).is_file(), f"缺少指定 I/O 入口文件：{rel}"

    violations: list[str] = []
    for rel in PURE_STATE_MODULES:
        p = ROOT / rel
        assert p.is_file(), f"缺少纯状态模块：{rel}"
        tree = ast.parse(p.read_text(encoding="utf-8"), filename=str(p))
        for mod, _, lineno in _import_names(tree):
            if any(_matches_prefix(mod, pref) for pref in FORBIDDEN_PURE_IMPORTS):
                violations.append(f"{rel}:{lineno} import {mod}")
        for node in ast.walk(tree):
            if isinstance(node, ast.Call):
                fn = node.func
                name = fn.id if isinstance(fn, ast.Name) else fn.attr if isinstance(fn, ast.Attribute) else None
                if name in FORBIDDEN_PURE_CALLS:
                    violations.append(f"{rel}:{node.lineno} call {name}()")
    assert not violations, f"纯状态模块出现 I/O、网络或设备依赖：{violations}"


def test_no_forbidden_assets_or_secrets_tracked() -> None:
    """禁止在 assets/pack/ 之外追踪截图、大体积二进制、忽略目录产物或密钥文件。"""
    tracked = subprocess.check_output(["git", "ls-files"], cwd=ROOT, text=True, encoding="utf-8").splitlines()
    untracked_raw = subprocess.check_output(
        ["git", "status", "--porcelain", "--untracked-files=all"],
        cwd=ROOT,
        text=True,
        encoding="utf-8",
    ).splitlines()
    untracked = [line[3:] for line in untracked_raw if line.startswith("?? ")]
    candidates = sorted(set(tracked + untracked))

    violations: list[str] = []
    for rel in candidates:
        norm = rel.replace("\\", "/")
        if norm.startswith(("assets/pack/", "vendor/")):
            continue
        if norm.startswith(("traces/", "resources/", "cache/", "tests/fixtures/")):
            violations.append(f"forbidden_dir:{norm}")
            continue
        p = ROOT / norm
        if not p.is_file():
            continue
        name = p.name
        suf = p.suffix.lower()
        if (name == ".env" or name.startswith(".env.")) and name != ".env.example":
            violations.append(f"secret_env:{norm}")
        if suf in SECRET_EXTS or name in SECRET_NAMES:
            violations.append(f"secret_file:{norm}")
        if suf in IMAGE_EXTS:
            is_template = norm.startswith("src/hiro/vision/templates/") and suf == ".png"
            if not is_template and norm not in ALLOWED_NON_PACK_IMAGES:
                violations.append(f"non_pack_image:{norm}")
        if p.stat().st_size > 1024 * 1024:
            violations.append(f"large_binary:{norm} ({p.stat().st_size}B)")

    assert not violations, f"发现违反素材/敏感物隔离规则的文件：{violations}"


# ---------------------------------------------------------------- 安全红线契约守护


class _RecordingDevice:
    name = "fake"

    def __init__(self) -> None:
        self.taps: list[tuple[int, int]] = []

    def screenshot(self) -> np.ndarray:
        return np.zeros((1280, 720, 3), np.uint8)

    def tap(self, x: int, y: int) -> None:
        self.taps.append((x, y))


def _fake_frame(texts: list[Text], dialog: dict | None = None, seen: dict[str, tuple[int, int]] | None = None) -> Frame:
    f = Frame(np.zeros((1280, 720, 3), np.uint8), 0.0)
    f.__dict__.update(texts=list(texts), has_dialog=dialog is not None, dialog=dialog)
    f.seen = seen or {}
    return f


def _text(label: str, x: int, y: int) -> Text:
    return Text(label, Box(x - 30, y - 12, x + 30, y + 12))


def test_safety_runtime_guard_blocks_jewel_and_retire(monkeypatch: pytest.MonkeyPatch) -> None:
    """实际 Runtime + GuardedDevice 入口必须拦截ジュエル / 購入 / 破棄 / リタイア，危险弹窗仅放行キャンセル。"""
    frames = [
        _fake_frame([_text("ジュエルで回復", 360, 900), _text("リタイア", 600, 1000)]),
        _fake_frame(
            [_text("キャンセル", 200, 1160), _text("リタイア", 500, 1160)],
            dialog={"kind": "retire", "title": "プロデュース・リタイア確認", "danger": True, "y": 600},
        ),
    ]
    dev = _RecordingDevice()
    now = {"t": 0.0}
    rt = Runtime(dev, lambda _img: UNKNOWN, clock=lambda: now["t"], sleep=lambda s: now.__setitem__("t", now["t"] + s))
    monkeypatch.setattr(
        guard,
        "word_at",
        lambda f, x, y: next(
            (t.text for t in f.texts if t.rect.x1 - 6 <= x <= t.rect.x2 + 6 and t.rect.y1 - 6 <= y <= t.rect.y2 + 6),
            None,
        ),
    )

    cur = {"idx": 0}

    def shot() -> Frame:
        f = frames[cur["idx"]]
        f.t = now["t"]
        rt.screen.frame = f
        return f

    rt.screen.shot = shot
    rt.screen.shot()

    with pytest.raises(DangerBlocked):
        rt.device.tap(360, 900)
    with pytest.raises(DangerBlocked):
        rt.device.tap(600, 1000)
    assert dev.taps == []

    cur["idx"] = 1
    rt.screen.shot()
    with pytest.raises(DangerBlocked):
        rt.device.tap(500, 1160)
    with pytest.raises(DangerBlocked):
        rt.device.tap(360, 640)
    assert dev.taps == []

    rt.device.tap(200, 1160)
    assert dev.taps == [(200, 1160)]


def test_safety_ap_refill_rejects_jewel_dialog() -> None:
    """ap_refill.refill 确认框出现ジュエル时必须取消，绝不提交回復する。"""
    stage = {"name": "shortfall"}
    clicks: list[tuple[int, int]] = []
    now = {"t": 0.0}

    def box(text: str, x: int, y: int) -> tuple[str, float, tuple[int, int, int, int]]:
        return (text, 0.99, (x - 40, y - 15, x + 40, y + 15))

    def ocr(_img) -> list[tuple[str, float, tuple[int, int, int, int]]]:
        if stage["name"] == "shortfall":
            return [box("AP不足", 360, 500), box("APが10不足しています", 360, 620), box("回復する", 480, 900)]
        if stage["name"] == "list":
            return [box("AP回復", 160, 200), box("APドリンク", 200, 938), box("使う", 550, 938)]
        return [
            box("ジュエルを消費してAPを回復しますか？", 360, 640),
            box("キャンセル", 220, 1160),
            box("回復する", 500, 1160),
        ]

    def click(x: int, y: int) -> None:
        clicks.append((x, y))
        if stage["name"] == "shortfall" and y == 900:
            stage["name"] = "list"
        elif stage["name"] == "list" and x == 550:
            stage["name"] = "confirm"

    def sleep(dt: float) -> None:
        now["t"] += dt

    res = ap_refill.refill(
        lambda: np.zeros((1280, 720, 3), np.uint8),
        click,
        ocr,
        sleep=sleep,
        clock=lambda: now["t"],
        log=lambda _msg: None,
    )
    assert res["ok"] is False
    assert (500, 1160) not in clicks
    assert (220, 1160) in clicks


def test_safety_opening_other_device_discard_never_taps_start(monkeypatch: pytest.MonkeyPatch) -> None:
    """别设备培育破弃框必须点キャンセル并停机，绝不点「開始する」。"""
    dev = _RecordingDevice()
    now = {"t": 0.0}
    rt = Runtime(dev, lambda _img: UNKNOWN, clock=lambda: now["t"], sleep=lambda s: now.__setitem__("t", now["t"] + s))
    home = _fake_frame([], seen={"Daily.ButtonHomeCurrent": (359, 1155)})
    discard = _fake_frame(
        [_text("キャンセル", 220, 1160), _text("開始する", 500, 1160)],
        seen={"Produce.BreakProduceDialog.Title": (360, 500)},
    )
    queue = [home]

    def shot() -> Frame:
        f = queue.pop(0) if len(queue) > 1 else queue[0]
        f.t = now["t"]
        rt.screen.frame = f
        return f

    orig_tap = dev.tap

    def tap(x: int, y: int) -> None:
        orig_tap(x, y)
        queue[:] = [discard]

    dev.tap = tap  # type: ignore[method-assign]
    rt.screen.shot = shot
    monkeypatch.setattr(
        nav,
        "find",
        lambda f, name, **kw: (
            Match(Box(*(p := f.seen[name]), p[0] + 1, p[1] + 1), 0.9) if name in getattr(f, "seen", {}) else None
        ),
    )
    monkeypatch.setattr(guard, "word_at", lambda f, x, y: None)

    with pytest.raises(ResumeBlocked, match="破棄"):
        opening.enter_produce(rt, new=True)
    assert dev.taps[-1] == (220, 1160)
    assert (500, 1160) not in dev.taps


def test_safety_comm_error_never_taps_to_title() -> None:
    """通信エラー弹窗无论能否重试都绝不点击「タイトルへ」。"""
    retry_clicks: list[tuple[int, int]] = []
    retry_boxes = [
        ("通信エラー", 1.0, (80, 960, 220, 990)),
        ("タイトルへ", 1.0, (180, 1148, 300, 1172)),
        ("リトライ", 1.0, (440, 1148, 540, 1172)),
    ]
    assert comm_error.handle(retry_boxes, lambda x, y: retry_clicks.append((x, y)), sleep=lambda _s: None) == "retry"
    assert retry_clicks == [(490, 1160)]

    close_clicks: list[tuple[int, int]] = []
    close_boxes = [
        ("通信エラー", 1.0, (80, 960, 220, 990)),
        ("タイトルへ", 1.0, (180, 1148, 300, 1172)),
        ("閉じる", 1.0, (310, 1148, 410, 1172)),
    ]
    with pytest.raises(comm_error.CommErrorToTitle):
        comm_error.handle(close_boxes, lambda x, y: close_clicks.append((x, y)), sleep=lambda _s: None)
    assert close_clicks == [(360, 1160)]

    rt_taps: list[tuple[int, int]] = []
    f = _fake_frame(
        [_text("通信エラー", 150, 975), _text("タイトルへ", 240, 1160), _text("リトライ", 490, 1160)],
        dialog={"kind": "comm_error", "title": "通信エラー", "danger": False, "y": 900},
    )
    rt = SimpleNamespace(
        screen=SimpleNamespace(shot=lambda: f),
        device=SimpleNamespace(tap=lambda x, y: rt_taps.append((x, y))),
        sleep=lambda _s: None,
        clock=lambda: 0.0,
    )
    assert interrupts.comm(f, rt) == "通信エラー：retry"
    assert rt_taps == [(490, 1160)]


def test_pstack_skills_and_agents_pointer() -> None:
    """确认精简 pstack 技能、AGENTS.md 末尾指针及原有 5 个技能完整无损。"""
    for name in ("pstack-mode", "pstack-verify", "pstack-upstream"):
        skill = ROOT / "skills" / name / "SKILL.md"
        assert skill.is_file(), f"缺少技能：{skill}"
        text = skill.read_text(encoding="utf-8")
        assert text.startswith("---\n") and f"name: {name}" in text and "description:" in text

    for orig in ("capture-assets", "hiro-cli", "play-hif", "review", "setup"):
        assert (ROOT / "skills" / orig / "SKILL.md").is_file(), f"原有技能缺失：{orig}"

    agents = (ROOT / "AGENTS.md").read_text(encoding="utf-8")
    assert "pstack-mode" in agents and "pstack-verify" in agents and "pstack-upstream" in agents
