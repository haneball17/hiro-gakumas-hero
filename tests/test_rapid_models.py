"""RapidOCR 的 PP-OCRv3 日文 / 英文识别模型自己托管（去 KAA 第 2 批）：不再从 kaa 包里找，
缺了就提示跑 tools/assets/rapid_models.py（从本仓库 GitHub Release 下载、校验 SHA256）。"""

import hashlib
import importlib.util
import io
from pathlib import Path

from hiro.vision import ocr

import pytest

pytestmark = [pytest.mark.synthetic, pytest.mark.play_free]

ROOT = Path(__file__).resolve().parents[1]


def _tool():
    spec = importlib.util.spec_from_file_location("rapid_models", ROOT / "tools/assets/rapid_models.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_missing_model_points_to_download_script_not_kaa(tmp_path, monkeypatch):
    monkeypatch.setattr(ocr, "RAPID_DIR", tmp_path)
    real = importlib.util.find_spec

    def no_kaa(name, *a, **kw):
        assert name != "kaa", "不该再去 kaa 包里找模型"
        return real(name, *a, **kw)

    monkeypatch.setattr(importlib.util, "find_spec", no_kaa)
    with pytest.raises(RuntimeError, match=r"rapid_models\.py"):
        ocr._rapid_model("ja")
    (tmp_path / ocr.RAPID_MODELS["ja"]).write_bytes(b"x")
    assert ocr._rapid_model("ja") == tmp_path / ocr.RAPID_MODELS["ja"]


def test_download_checks_sha256(tmp_path, monkeypatch):
    tool = _tool()
    assert set(tool.MODELS) == set(ocr.RAPID_MODELS.values())
    good = b"onnx-bytes"
    models = {name: (f"https://example/{name}", hashlib.sha256(good).hexdigest()) for name in tool.MODELS}
    monkeypatch.setattr(tool, "MODELS", models)
    monkeypatch.setattr(tool.urllib.request, "urlopen", lambda url, timeout=0: io.BytesIO(good))
    assert tool.fetch(tmp_path) == sorted(models)
    assert all((tmp_path / n).read_bytes() == good for n in models)
    assert tool.fetch(tmp_path) == []  # 已有且校验对：不重复下载

    (tmp_path / next(iter(models))).write_bytes(b"broken")
    monkeypatch.setattr(tool.urllib.request, "urlopen", lambda url, timeout=0: io.BytesIO(b"tampered"))
    with pytest.raises(SystemExit, match="校验不对"):
        tool.fetch(tmp_path)


def test_release_urls_and_hashes_are_pinned():
    tool = _tool()
    for name, (url, sha) in tool.MODELS.items():
        assert url.startswith("https://github.com/matto49/hiro-gakumas-hero/releases/download/") and url.endswith(
            "/" + name
        )
        assert len(sha) == 64


def test_install_package_skips_when_already_installed(monkeypatch):
    tool = _tool()
    monkeypatch.setattr(tool.importlib.util, "find_spec", lambda name: object())
    monkeypatch.setattr(tool.subprocess, "run", lambda *a, **k: pytest.fail("已安装时不应调安装命令"))
    assert tool.install_package() is False


def test_install_package_uses_uv_with_pinned_constraints(monkeypatch):
    tool = _tool()
    calls = []
    monkeypatch.setattr(tool.importlib.util, "find_spec", lambda name: None)
    monkeypatch.setattr(tool, "_find_uv", lambda: "/usr/local/bin/uv")

    class _Done:
        returncode = 0

    def fake_run(cmd, **kw):
        calls.append(cmd)
        return _Done()

    monkeypatch.setattr(tool.subprocess, "run", fake_run)
    assert tool.install_package() is True
    assert calls and calls[0][0] == "/usr/local/bin/uv"
    assert "rapidocr_onnxruntime~=1.4" in calls[0]
    assert "onnxruntime~=1.14.0" in calls[0]
    assert "numpy<2.0" in calls[0]


def test_simd_fallback_rapidocr_runs_only_on_simd_failure(tmp_path, monkeypatch):
    spec = importlib.util.spec_from_file_location("simd_ocr_fallback_test", ROOT / "tools/assets/simd_ocr.py")
    assert spec is not None and spec.loader is not None
    simd_tool = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(simd_tool)

    monkeypatch.setattr(simd_tool.sys, "platform", "win32")
    called = []
    monkeypatch.setattr(simd_tool, "_install_rapidocr_fallback", lambda: called.append("fallback") or True)

    # SIMD 成功：不应触发 RapidOCR 按需下载
    monkeypatch.setattr(simd_tool, "run", lambda *a, **k: [])
    monkeypatch.setattr(simd_tool.simd_deps, "unusable_reason", lambda deps: None)
    assert simd_tool.main(["--deps", str(tmp_path), "--fallback-rapidocr"]) == 0
    assert called == []

    # SIMD 失败 + --fallback-rapidocr：自动按需安装 RapidOCR
    monkeypatch.setattr(simd_tool, "run", lambda *a, **k: ["下载失败"])
    assert simd_tool.main(["--deps", str(tmp_path), "--fallback-rapidocr"]) == 1
    assert called == ["fallback"]


def test_runtime_on_demand_rapidocr_triggers_once_and_respects_disable_env(tmp_path, monkeypatch):
    monkeypatch.setattr(ocr, "RAPID_DIR", tmp_path)
    monkeypatch.setattr(ocr, "_rapid_autodownload_tried", False)
    monkeypatch.setattr(ocr, "_rapid_ready", lambda: False)
    monkeypatch.setenv("HIRO_RAPIDOCR_AUTO_DOWNLOAD", "0")
    assert ocr._ensure_rapidocr_on_demand() is False

    monkeypatch.setenv("HIRO_RAPIDOCR_AUTO_DOWNLOAD", "1")
    ran = []

    class _Done:
        returncode = 0

    def fake_run(cmd, **kw):
        ran.append(cmd)
        return _Done()

    import subprocess

    monkeypatch.setattr(subprocess, "run", fake_run)
    # 第一次尝试调用 rapid_models.py --with-pkg；第二次不会重复拉起
    assert ocr._ensure_rapidocr_on_demand() is False
    assert len(ran) == 1 and "--with-pkg" in ran[0]
    assert ocr._ensure_rapidocr_on_demand() is False
    assert len(ran) == 1
