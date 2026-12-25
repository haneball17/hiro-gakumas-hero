"""再挑戦缺省全用（用户 12-13 定，对应 N175 / N242）：没设任何开关时，H.I.F / 初 / N.I.A 不合格都自动再挑戦，
先用免费、免费用完用再挑戦チケット，绝不花ジュエル；每场上限同游戏 3 次。这里把这些缺省钉住，改缺省要先改这条测试。"""

import inspect

from hiro.cli import play_prefs
from hiro.produce import hif
from hiro.produce.hif import HifCore
from hiro.runtime import hajime, nia_sample

import pytest


@pytest.fixture
def no_retry_env(monkeypatch):
    for k in ("HIRO_RETRY_MAX", "HIRO_NIA_RETRY", "HIRO_RETRY_HANDOFF"):
        monkeypatch.delenv(k, raising=False)


def test_settings_without_retry_keys_use_full_retries(tmp_path, no_retry_env):
    env = play_prefs.env_from_settings(tmp_path)  # 没有 settings.json
    assert env["HIRO_RETRY_MAX"] == "3" and env["HIRO_RETRY_HANDOFF"] == "0"
    # Windows 上现有的设置：没写 retry_max
    (tmp_path / "settings.json").write_text('{"live": "auto"}', encoding="utf-8")
    assert play_prefs.env_from_settings(tmp_path)["HIRO_RETRY_MAX"] == "3"


def test_hif_and_hajime_retry_by_default(no_retry_env):
    for cls in (HifCore, hajime.hajime_core("legend")):
        core = cls.__new__(cls)
        assert core.retry_allowed() is True and core.retry_cap() == 3, cls.__name__


def test_nia_retries_by_default(no_retry_env, monkeypatch):
    core = nia_sample.nia_core("pro").__new__(nia_sample.nia_core("pro"))
    assert core.retry_allowed() is True and core.retry_cap() == 3
    monkeypatch.setenv("HIRO_NIA_RETRY", "0")  # 只有显式关才不用
    assert core.retry_allowed() is False


def test_retry_paths_allow_tickets_but_never_jewels():
    # 三处调 _click_retry 都不带 free_only=True（免费用完就用券）；ジュエル在 _click_retry 里一律取消
    for mod in (hif, hajime, nia_sample):
        assert "free_only=True" not in inspect.getsource(mod), mod.__name__
    assert "ジュエル" in HifCore.RETRY_JEWEL
