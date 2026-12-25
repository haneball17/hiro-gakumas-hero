"""数据目录可配置（设计稿 2026-12-07-data-dir-setting-design.md 2.1）：HIRO_HOME → location.json → 系统目录。"""

from __future__ import annotations

import json

from hiro.cli import home

import pytest


@pytest.fixture
def sysdir(tmp_path, monkeypatch):
    d = tmp_path / "Roaming" / "hiro-console"
    monkeypatch.setattr(home, "system_dir", lambda: d)
    monkeypatch.delenv("HIRO_HOME", raising=False)
    return d


def test_env_wins(sysdir, tmp_path, monkeypatch):
    target = tmp_path / "D" / "data"
    target.mkdir(parents=True)
    home.write_pointer(target)
    monkeypatch.setenv("HIRO_HOME", str(tmp_path / "explicit"))
    assert home.hiro_home() == tmp_path / "explicit"


def test_pointer_used_when_target_exists(sysdir, tmp_path):
    target = tmp_path / "D 盘" / "初星助手" / "data"
    target.mkdir(parents=True)
    home.write_pointer(target)
    assert home.hiro_home() == target
    raw = json.loads(home.pointer_path().read_text(encoding="utf-8"))
    assert "\\" not in raw["home"]  # 一律正斜杠：卸载脚本（NSIS）手写 JSON 时不用转义反斜杠
    assert not home.pointer_path().read_bytes().startswith(b"\xef\xbb\xbf")  # 无 BOM


def test_pointer_to_missing_dir_falls_back(sysdir, tmp_path):
    home.write_pointer(tmp_path / "gone")
    assert home.hiro_home() == sysdir


def test_no_pointer_is_system_dir(sysdir):
    assert home.hiro_home() == sysdir


def test_has_data_looks_at_contents_not_dir(sysdir):
    sysdir.mkdir(parents=True)
    home.write_pointer(sysdir.parent / "x")  # 只有 location.json：不算有数据
    assert not home.has_data(sysdir)
    (sysdir / "settings.json").write_text("{}", encoding="utf-8")
    assert home.has_data(sysdir)


def test_clear_pointer(sysdir, tmp_path):
    target = tmp_path / "t"
    target.mkdir()
    home.write_pointer(target)
    home.clear_pointer()
    assert home.read_pointer() is None
    home.clear_pointer()  # 没有也不报错


def test_pointer_written_by_uninstaller_utf16(sysdir, tmp_path):
    """卸载时保留数据（installer.nsh）：NSIS 只能可靠地写 UTF-16LE（带 BOM），中文路径也要读得出来。"""
    target = tmp_path / "D" / "初星助手-数据"
    target.mkdir(parents=True)
    sysdir.mkdir(parents=True)
    home.pointer_path().write_bytes(
        b"\xff\xfe" + json.dumps({"home": target.as_posix()}, ensure_ascii=False).encode("utf-16-le")
    )
    assert home.hiro_home() == target
