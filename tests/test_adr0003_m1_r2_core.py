"""ADR-0003 M1 专项验收测试：独立核心打包、协议兼容、新旧对照、去重、同源一致性与边界隔离。"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from hiro import plugins, strategy
from hiro.brain.state import ExamMemory
from hiro.defaults import exam_state
from hiro.defaults.exam_bridge import ObservationExamStateSource
from hiro.defaults.exam_state import ScreenExamStateSource
from hiro.devices.exam_direct import HifR2DirectObserver, extract_r2_snapshot_from_ui
from hiro.sim.screen_source import SimScreenExamStateSource
from hiro_local.bridge.exam_r2 import HostFrameAdapter, R2ExamBridge
from hiro_local.gaku_client.r2 import decode_r2_ui_snapshot, parse_status_v1
from hiro_local_core import (
    ApprovedCombination,
    DecisionPoint,
    ProtocolRange,
    R2Selector,
    StatusV1,
    negotiate,
)

import numpy as np
import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from tools.compat_verify import audit_core_isolation  # noqa: E402

pytestmark = [pytest.mark.synthetic, pytest.mark.play_free]


def _load_vectors() -> dict[str, Any]:
    return json.loads((ROOT / "compat" / "fixtures" / "gaku_protocol_vectors.json").read_text(encoding="utf-8"))


# ---------------------------------------------------------------- 1. 脱离 Hiro 仓库独立打包与运行


def test_core_installs_and_passes_detached_from_hiro_repo(tmp_path: Path) -> None:
    uv_exe = shutil.which("uv")

    detached_pkg = tmp_path / "detached_core"
    shutil.copytree(ROOT / "packages" / "hiro_local_core", detached_pkg)

    dist_dir = tmp_path / "dist"
    dist_dir.mkdir(parents=True, exist_ok=True)
    import importlib.util

    has_setuptools = importlib.util.find_spec("setuptools") is not None
    use_pip = has_setuptools and importlib.util.find_spec("pip") is not None
    venv_dir = tmp_path / "bare-venv"
    venv_py = venv_dir / "Scripts" / "python.exe"
    if use_pip:
        build = subprocess.run(
            [
                sys.executable,
                "-m",
                "pip",
                "wheel",
                "--no-index",
                "--no-cache-dir",
                "--no-deps",
                "--no-build-isolation",
                "-w",
                str(dist_dir),
                ".",
            ],
            cwd=detached_pkg,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            check=False,
        )
        assert build.returncode == 0, build.stdout + "\n" + build.stderr
        wheels = list(dist_dir.glob("hiro_local_core-*.whl"))
        assert len(wheels) == 1, f"expected 1 wheel, got {wheels}"

        mk_venv = subprocess.run(
            [sys.executable, "-m", "venv", str(venv_dir)],
            cwd=tmp_path,
            capture_output=True,
            text=True,
            check=False,
        )
        assert mk_venv.returncode == 0, mk_venv.stderr
        if not venv_py.is_file():
            venv_py = venv_dir / "bin" / "python"

        inst = subprocess.run(
            [str(venv_py), "-m", "pip", "install", "--no-index", "--no-cache-dir", "--no-deps", str(wheels[0])],
            cwd=tmp_path,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            check=False,
        )
    elif uv_exe is not None:
        build = subprocess.run(
            [uv_exe, "build", "--wheel", "--offline", "--out-dir", str(dist_dir)],
            cwd=detached_pkg,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            check=False,
        )
        assert build.returncode == 0, build.stdout + "\n" + build.stderr
        wheels = list(dist_dir.glob("hiro_local_core-*.whl"))
        assert len(wheels) == 1, f"expected 1 wheel, got {wheels}"

        mk_venv = subprocess.run(
            [uv_exe, "venv", "--offline", "--python", sys.executable, str(venv_dir)],
            cwd=tmp_path,
            capture_output=True,
            text=True,
            check=False,
        )
        assert mk_venv.returncode == 0, mk_venv.stderr
        if not venv_py.is_file():
            venv_py = venv_dir / "bin" / "python"

        inst = subprocess.run(
            [uv_exe, "pip", "install", "--offline", "--no-deps", "--python", str(venv_py), str(wheels[0])],
            cwd=tmp_path,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            check=False,
        )
    else:
        raise AssertionError("离线打包测试需要 setuptools+pip 或 uv")
    assert inst.returncode == 0, inst.stdout + "\n" + inst.stderr

    # 确认脱离 Hiro：import hiro 必须失败
    no_hiro = subprocess.run(
        [str(venv_py), "-c", "import hiro"],
        cwd=tmp_path,
        env={"PATH": os.environ.get("PATH", ""), "SYSTEMROOT": os.environ.get("SYSTEMROOT", "")},
        capture_output=True,
        text=True,
        check=False,
    )
    assert no_hiro.returncode != 0
    assert "ModuleNotFoundError" in no_hiro.stderr

    # 在隔离环境运行核心单元测试
    run_tests = subprocess.run(
        [str(venv_py), "-B", "-m", "unittest", "discover", "-s", str(detached_pkg / "tests"), "-v"],
        cwd=tmp_path,
        env={"PATH": os.environ.get("PATH", ""), "SYSTEMROOT": os.environ.get("SYSTEMROOT", "")},
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,
    )
    assert run_tests.returncode == 0, run_tests.stdout + "\n" + run_tests.stderr


# ---------------------------------------------------------------- 2. 反向导入守卫与拦截证明


def test_core_and_gaku_client_have_zero_reverse_imports_plus_canary() -> None:
    audit = audit_core_isolation(ROOT)
    assert audit["ok"] is True, audit

    canary = audit_core_isolation(ROOT, extra_core_files={"bad_reverse.py": "import hiro\n"})
    assert canary["ok"] is False
    assert any("bad_reverse.py" in v and "import hiro" in v for v in canary["violations"])


# ---------------------------------------------------------------- 3. 协议协商与新旧 GakuAutoTools 样例


def test_protocol_negotiation_and_old_new_gaku_vectors() -> None:
    vectors = _load_vectors()
    versions = vectors["versions"]
    snaps = vectors["r2_snapshots"]

    approved = ApprovedCombination(
        combination_id="m1-compat-matrix",
        allowed_capabilities=frozenset({"present_capture", "unity_ui_snapshot", "ui_snapshot_seq", "r2_exam_direct"}),
        allowed_legacy_decoders=frozenset({"gaku_v0_1_0", "gaku_d97cc20", "gaku_6fc355e"}),
    )

    st_v01 = parse_status_v1(versions["g_v0_1_0_25ffe01"]["status"])
    assert st_v01.legacy_decoder_id == "gaku_v0_1_0"
    neg_v01 = negotiate(st_v01, approved, frozenset({"r2_exam_direct"}))
    assert neg_v01.ready is False
    assert "r2_exam_direct" in (neg_v01.reason or "")

    st_d97 = parse_status_v1(versions["g_candidate_d97cc20"]["status"])
    assert st_d97.legacy_decoder_id == "gaku_d97cc20"
    assert negotiate(st_d97, approved, frozenset({"ui_snapshot_seq"})).ready is True
    assert negotiate(st_d97, approved, frozenset({"r2_exam_direct"})).ready is False

    st_6fc = parse_status_v1(versions["g_r2_recovery_6fc355e"]["status"])
    assert st_6fc.legacy_decoder_id == "gaku_6fc355e"
    neg_6fc = negotiate(st_6fc, approved, frozenset({"r2_exam_direct"}))
    assert neg_6fc.ready is True and neg_6fc.is_legacy is True

    # 模拟未来 G v1.1 带未知扩展字段：次版本向后兼容，忽略未知字段
    pt = DecisionPoint(binding_key="pid=42420|dir=synth", exam_id="r2:1", decision_id=1, sample_id="v11")
    v11_status = parse_status_v1(
        {
            **versions["g_r2_recovery_6fc355e"]["status"],
            "protocol": [[1, 0, 2]],
            "futureField": "ignored",
        }
    )
    neg_v11 = negotiate(v11_status, approved, frozenset({"r2_exam_direct"}))
    assert neg_v11.ready is True and neg_v11.negotiated_protocol == (1, 1)

    v11_ui = json.loads(json.dumps(snaps["valid_runtime_model_zero_score"]["payload"]))
    v11_ui["examState"]["futureMetric"] = 999
    decoded = decode_r2_ui_snapshot(v11_ui, point=pt, declared_capabilities=st_6fc.capabilities)
    assert decoded is not None and decoded.score == 0 and decoded.remaining_turns == 5

    # 主版本不兼容拒绝
    v20 = StatusV1(
        protocol=(ProtocolRange(2, 0, 0),),
        version="2.0.0",
        capabilities=frozenset({"r2_exam_direct"}),
        readiness=True,
    )
    assert negotiate(v20, approved, frozenset({"r2_exam_direct"})).reason == "protocol_major_mismatch"


# ---------------------------------------------------------------- 4. 新旧实现对照与差异说明


def test_old_vs_new_r2_parity_and_documented_differences() -> None:
    vectors = _load_vectors()["r2_snapshots"]
    vision_fb = {"remaining_turns": 4, "hp": 15, "score": 320}

    obs = HifR2DirectObserver(session_key="pid=42420|dir=synth", exam_id="r2:1", exam_label="r2", dual_compare=False)

    for dp, (name, item) in enumerate(vectors.items(), 1):
        payload = item["payload"]
        snap = extract_r2_snapshot_from_ui(
            payload, session_key="pid=42420|dir=synth", exam_id="r2:1", decision_point=dp
        )
        res = obs.resolve(decision_point=dp, vision_fields=vision_fb, direct_snapshot=snap)
        if item["expected"] == "accept":
            assert res.source == "direct", f"expected direct on {name}, got {res}"
            obs.mark_action_sent()
        elif name == "reject_wrong_instance":
            assert res.source == "stop" and res.fallback_reason == "exam_instance_mismatch"
        else:
            assert res.source == "vision", f"expected vision fallback on {name}, got {res}"
            assert res.values == vision_fb

    # 受控新行为差异 1：相同 sample_id 重复请求保持幂等且不重复计数
    pt = DecisionPoint(binding_key="pid=42420|dir=synth", exam_id="r2:1", decision_id=1, sample_id="same-sample")
    sel = R2Selector(binding_key="pid=42420|dir=synth", exam_id="r2:1", exam_label="r2")
    s1 = decode_r2_ui_snapshot(vectors["valid_runtime_model_zero_score"]["payload"], point=pt)
    c1 = sel.select(pt, s1, lambda: vision_fb)
    c2 = sel.select(pt, s1, lambda: vision_fb)
    assert c1.kind == "direct" and c2.from_cache is True and sel.summary()["direct_count"] == 1

    # 受控新行为差异 2：strict_identity_stop=True 时身份不符返回 stop 而非回退视觉
    sel_stop = R2Selector(binding_key="pid=42420|dir=synth", exam_id="r2:1", exam_label="r2", strict_identity_stop=True)
    wrong_pt = DecisionPoint(binding_key="pid=99999|dir=synth", exam_id="r2:1", decision_id=1, sample_id="bad")
    s_wrong = decode_r2_ui_snapshot(vectors["valid_runtime_model_zero_score"]["payload"], point=wrong_pt)
    c_stop = sel_stop.select(wrong_pt, s_wrong, lambda: vision_fb)
    assert c_stop.kind == "stop" and c_stop.reason == "session_mismatch"


# ---------------------------------------------------------------- 5. 模拟上游接口改名：仅改适配层即可兼容


def test_simulated_upstream_frame_drift_only_changes_bridge_adapter() -> None:
    vectors = _load_vectors()["r2_snapshots"]
    sel = R2Selector(binding_key="pid=42420|dir=synth", exam_id="r2:1", exam_label="r2")
    renamed_adapter = HostFrameAdapter(remaining_attr="turns_left", hp_attr="stamina_now", score_attr="pts_now")
    bridge = R2ExamBridge(selector=sel, frame_adapter=renamed_adapter)

    # 模拟上游将 Frame 字段改名为 turns_left / stamina_now / pts_now
    renamed_frame = SimpleNamespace(turns_left=4, stamina_now=15, pts_now=320)
    choice, _ = bridge.resolve_frame(
        renamed_frame,
        fetch_raw=lambda _dp: vectors["valid_runtime_model_zero_score"]["payload"],
        declared_capabilities=frozenset({"r2_exam_direct"}),
        read_vision_fields=lambda _skip: {},
    )
    assert choice.kind == "direct" and choice.values is not None
    assert choice.values.to_dict() == {"remaining_turns": 5, "hp": 17, "score": 0}
    assert renamed_frame.turns_left == 5 and renamed_frame.stamina_now == 17


# ---------------------------------------------------------------- 6. 同一决策点不重复拉取、不重复计数


def test_same_decision_point_no_duplicate_fetch_or_double_count(monkeypatch: pytest.MonkeyPatch) -> None:
    vectors = _load_vectors()["r2_snapshots"]
    fetch_calls = 0
    seen_skips: list[frozenset[str]] = []

    def fake_read_screen(_img: Any, *, skip_fields: frozenset[str] = frozenset()) -> dict[str, Any]:
        seen_skips.append(skip_fields)
        return {"remaining_turns": None, "hp": None, "score": None, "genki": 10, "hand": [], "drinks": []}

    monkeypatch.setattr(exam_state, "read_screen", fake_read_screen)

    def fetch_once(_dp: int) -> dict[str, Any]:
        nonlocal fetch_calls
        fetch_calls += 1
        return vectors["valid_runtime_model_zero_score"]["payload"]

    src = ScreenExamStateSource()
    src.begin(
        {"exam": "r2", "direct_provider": fetch_once, "session_key": "pid=42420|dir=synth", "dual_compare": False}
    )
    mem = ExamMemory(exam="r2")
    frame = SimpleNamespace(
        img=np.full((16, 16, 3), 120, dtype=np.uint8), cards=[], drinks=[], remaining=None, hp=None, genki=10, raw=None
    )

    src.prepare_frame(frame)
    src.prepare_frame(frame)
    src.prepare_frame(frame)
    st1, _ = src.read(frame, mem)
    st2, _ = src.read(frame, mem)

    assert fetch_calls == 1
    assert st1 is not None and st2 is not None
    assert (st1.remaining_turns, st1.hp, st1.score) == (5, 17, 0)
    assert src.r2_stats.direct == 1
    assert src._r2_observer.source_counts["direct"] == 1
    assert all(sk == frozenset({"remaining_turns", "hp", "score"}) for sk in seen_skips)


# ---------------------------------------------------------------- 7. 记账、出牌、模拟器与插件混源防护一致性


def test_r2_atomic_fallback_recovery_and_accounting_sim_plugin_consistency(monkeypatch: pytest.MonkeyPatch) -> None:
    vectors = _load_vectors()["r2_snapshots"]
    seq = iter(
        [
            vectors["valid_runtime_model_zero_score"]["payload"],
            vectors["reject_missing_score"]["payload"],
            vectors["valid_runtime_model_after_action"]["payload"],
        ]
    )
    monkeypatch.setattr(
        exam_state,
        "read_screen",
        lambda _img, *, skip_fields=frozenset(): {
            "remaining_turns": None if "remaining_turns" in skip_fields else 4,
            "hp": None if "hp" in skip_fields else 15,
            "score": None if "score" in skip_fields else 320,
            "my_score": None if "score" in skip_fields else 320,
            "genki": 10,
            "hand": [],
            "drinks": [],
        },
    )

    # 注册一个试图混写 remaining_turns=99 的同档 observation_source 插件
    class _PartialPlugin:
        id = "m1_test_partial"
        trust = "screen"
        pages = ("HIF_EXAM",)

        def start(self, _ctx: dict[str, Any]) -> None:
            pass

        def read(self, _page: str, frame_t: float, _state: Any) -> Any:
            return SimpleNamespace(t=frame_t, fields={"remaining_turns": 99, "genki": 55}, hidden=None, meta={})

        def stop(self) -> None:
            pass

    monkeypatch.setattr(plugins, "get_by_id", lambda kind, sid: _PartialPlugin() if sid == "m1_test_partial" else None)
    monkeypatch.setattr(
        strategy,
        "current",
        lambda: SimpleNamespace(
            sources=("m1_test_partial",), source_timeout_for=lambda _sid: 1.0, options_for=lambda _sid: {}
        ),
    )

    sim_src = SimScreenExamStateSource()
    wrapped = ObservationExamStateSource(sim_src)
    wrapped.begin(
        {
            "exam": "r2",
            "direct_provider": lambda _dp: next(seq),
            "session_key": "pid=42420|dir=synth",
            "dual_compare": False,
        }
    )
    mem = ExamMemory(exam="r2")

    f1 = SimpleNamespace(
        img=np.full((16, 16, 3), 120, dtype=np.uint8), cards=[], drinks=[], remaining=None, hp=None, genki=10, raw=None
    )
    wrapped.prepare_frame(f1)
    s1, _ = wrapped.read(f1, mem)
    assert s1 is not None
    assert (s1.remaining_turns, s1.hp, s1.score) == (5, 17, 0)
    assert mem.last_remaining == 5
    wrapped.executed("card", None)

    f2 = SimpleNamespace(
        img=np.full((16, 16, 3), 120, dtype=np.uint8), cards=[], drinks=[], remaining=4, hp=15, genki=10, raw=None
    )
    wrapped.prepare_frame(f2)
    s2, _ = wrapped.read(f2, mem)
    assert s2 is not None
    assert (s2.remaining_turns, s2.hp, s2.score) == (4, 15, 320)
    assert mem.last_remaining == 4
    wrapped.executed("card", None)

    f3 = SimpleNamespace(
        img=np.full((16, 16, 3), 120, dtype=np.uint8), cards=[], drinks=[], remaining=None, hp=None, genki=10, raw=None
    )
    wrapped.prepare_frame(f3)
    s3, _ = wrapped.read(f3, mem)
    assert s3 is not None
    assert (s3.remaining_turns, s3.hp, s3.score) == (4, 15, 320)
    assert wrapped.last_r2_resolution.source == "direct"


# ---------------------------------------------------------------- 8. M1 不越界改动 M2 与红线文件


def test_m1_does_not_touch_m2_or_safety_redline_files() -> None:
    import ast

    m1_modules = (
        ROOT / "packages" / "hiro_local_core" / "src" / "hiro_local_core" / "r2.py",
        ROOT / "src" / "hiro_local" / "gaku_client" / "r2.py",
        ROOT / "src" / "hiro_local" / "bridge" / "exam_r2.py",
    )
    forbidden_prefixes = (
        "hiro.devices.gaku_autotools",
        "hiro.devices.dmm_lifecycle",
        "hiro.devices.dmm_components",
        "hiro.devices.unity_menu",
        "hiro.runtime.guard",
        "hiro.loop.comm_error",
        "hiro.loop.report",
    )
    violations: list[str] = []
    for mod_path in m1_modules:
        tree = ast.parse(mod_path.read_text(encoding="utf-8"), filename=str(mod_path))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    if alias.name.startswith(forbidden_prefixes):
                        violations.append(f"{mod_path.name}:{alias.name}")
            elif isinstance(node, ast.ImportFrom) and node.module and node.module.startswith(forbidden_prefixes):
                violations.append(f"{mod_path.name}:{node.module}")
    assert violations == [], f"M1 modules imported forbidden M2/safety modules: {violations}"
