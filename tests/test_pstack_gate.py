"""tools/pstack_gate.py 单元测试：基线多重集棘轮、Batch 1 零豁免与 JUnit 必验用例零跳过校验。"""

from __future__ import annotations

import json
from pathlib import Path

from tools.pstack_gate import compare_baselines, verify_junit_cases

import pytest

pytestmark = pytest.mark.synthetic


def _entry(col: int = 10, code: str = "reportArgumentType") -> dict:
    return {"code": code, "range": {"startColumn": col, "endColumn": col + 5, "lineCount": 1}}


def test_tracked_baseline_has_unique_json_keys():
    def unique_object(pairs):
        obj = {}
        for key, value in pairs:
            assert key not in obj, f"基线重复键会覆盖之前的豁免记录：{key}"
            obj[key] = value
        return obj

    path = Path(__file__).resolve().parents[1] / ".basedpyright/baseline.json"
    json.loads(path.read_text(encoding="utf-8"), object_pairs_hook=unique_object)


def test_baseline_ratchet_tracks_multiset_duplicates() -> None:
    """相同键的重复诊断次数从 1 增至 2 必须被拦截，减少条目则允许。"""
    base = {"files": {"./src/hiro/state/context.py": [_entry(10)]}}
    grown_dup = {"files": {"./src/hiro/state/context.py": [_entry(10), _entry(10)]}}
    shrunk = {"files": {"./src/hiro/state/context.py": []}}

    res_dup = compare_baselines(grown_dup, base, allow_growth=False)
    assert res_dup["ok"] is False
    assert res_dup["added_total"] == 1
    assert any("新增 1 条" in err for err in res_dup["errors"])

    res_allowed = compare_baselines(grown_dup, base, allow_growth=True)
    assert res_allowed["ok"] is True

    res_shrunk = compare_baselines(shrunk, base, allow_growth=False)
    assert res_shrunk["ok"] is True
    assert res_shrunk["removed_total"] == 1


def test_baseline_ratchet_blocks_nonzero_batch1_dmm_files() -> None:
    """Batch 1 DMM 目标文件在基线中出现任何豁免即失败。"""
    cur = {"files": {"./src/hiro/devices/gaku_autotools.py": [_entry(4)]}}
    res = compare_baselines(cur, None)
    assert res["ok"] is False
    assert res["batch1_total"] == 1
    assert any("Batch 1" in err for err in res["errors"])


def test_verify_junit_cases_rejects_missing_or_skipped(tmp_path: Path) -> None:
    """JUnit 必验用例缺失或被跳过都必须判定失败。"""
    req = ("tests/test_a.py::test_one", "tests/test_a.py::test_two")

    xml_ok = tmp_path / "ok.xml"
    xml_ok.write_text(
        '<testsuite><testcase classname="tests.test_a" name="test_one"/>'
        '<testcase classname="tests.test_a" name="test_two"/></testsuite>',
        encoding="utf-8",
    )
    assert verify_junit_cases(xml_ok, req)["ok"] is True

    xml_skip = tmp_path / "skip.xml"
    xml_skip.write_text(
        '<testsuite><testcase classname="tests.test_a" name="test_one"><skipped message="x"/></testcase>'
        '<testcase classname="tests.test_a" name="test_two"/></testsuite>',
        encoding="utf-8",
    )
    res_skip = verify_junit_cases(xml_skip, req)
    assert res_skip["ok"] is False
    assert res_skip["skipped"] == 1

    xml_missing = tmp_path / "missing.xml"
    xml_missing.write_text(
        '<testsuite><testcase classname="tests.test_a" name="test_one"/></testsuite>',
        encoding="utf-8",
    )
    res_missing = verify_junit_cases(xml_missing, req)
    assert res_missing["ok"] is False
    assert res_missing["missing"] == ["tests/test_a.py::test_two"]
