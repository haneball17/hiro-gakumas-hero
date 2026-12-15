"""ADR-0003 独立审计整改第一批（R1）回归测试。"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from tools.compat_verify import check_core_standalone_tests, check_packaging_wheel_install  # noqa: E402

pytestmark = [pytest.mark.synthetic, pytest.mark.play_free]


def test_d01_no_sys_path_or_go_pythonpath_hacks() -> None:
    init_text = (ROOT / "src" / "hiro_local" / "__init__.py").read_text(encoding="utf-8")
    assert "sys.path" not in init_text
    assert "packages" not in init_text

    for rel in ("app/bootstrap.go", "app/upgrade.go", "app/wire.go"):
        go_text = (ROOT / rel).read_text(encoding="utf-8")
        assert "packages/hiro_local_core/src" not in go_text, rel
        assert "PYTHONPATH=" not in go_text, rel


def test_d01_wheel_install_imports_without_source_tree_or_pythonpath() -> None:
    res = check_packaging_wheel_install(ROOT, Path(sys.executable))
    assert res.status == "verified", res.details
    assert res.details["leaked"] == {}


def test_d01_core_standalone_wheel_without_hiro() -> None:
    res = check_core_standalone_tests(ROOT, Path(sys.executable))
    assert res.status == "verified", res.details
    assert res.details["hiro_absent"] is True


def test_d04_no_hardcoded_dev_paths_or_local_branch_names() -> None:
    compat_verify_src = (ROOT / "tools" / "compat_verify.py").read_text(encoding="utf-8")
    assert "D:/code/" not in compat_verify_src
    assert "D:\\code\\" not in compat_verify_src

    for p in sorted((ROOT / "tests").glob("test_adr0003_m*.py")):
        txt = p.read_text(encoding="utf-8")
        assert "feat/adr0003-m0-compat" not in txt, p.name
        assert "feat/adr0003-m1-r2-core" not in txt, p.name

    r2_test_src = (ROOT / "tests" / "test_dmm_r2_direct.py").read_text(encoding="utf-8")
    assert "pytest.mark.play_free" in r2_test_src
    assert "pytest.mark.synthetic" in r2_test_src
