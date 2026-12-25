"""读首页数值 + プロデューサーID（hiro.daily.account_scan）：首页读 PLv / AP / ジュエル，再从菜单进プロフィール读 P-ID 和名字。"""

import re
from pathlib import Path
from types import SimpleNamespace as NS

from hiro.daily import account_scan

import pytest

PROFILE = Path(__file__).with_name("fixtures") / "pages" / "profile-account2.png"

# 11-25 プロフィール页的 OCR 框（实机）
PROFILE_BOXES = [("%プロフィール", 0.9, (24, 36, 233, 79)), ("花子", 0.9, (54, 147, 113, 179)),
                 ("P-ID QWER5678", 0.9, (43, 543, 236, 564)), ("誕生日", 0.9, (329, 543, 389, 564)),
                 ("花子", 0.9, (65, 629, 128, 661)), ("PLV 65", 0.9, (65, 684, 153, 710))]  # fmt: skip


def test_parse_profile():
    assert account_scan.parse_profile(PROFILE_BOXES) == {"producer_id": "QWER5678", "name": "花子"}


def test_parse_profile_id_in_separate_box():
    boxes = [("P-ID", 0.9, (43, 543, 90, 564)), ("ZXCV9012", 0.9, (100, 543, 236, 564)),
             ("プロデューサー", 0.9, (65, 629, 260, 661)), ("PLv 15", 0.9, (65, 684, 153, 710))]  # fmt: skip
    assert account_scan.parse_profile(boxes) == {"producer_id": "ZXCV9012", "name": "プロデューサー"}


def test_parse_profile_not_profile_page():
    assert account_scan.parse_profile([("ホーム", 0.9, (329, 1185, 389, 1204))]) is None


def test_parse_profile_real_frame():
    if not PROFILE.exists():
        pytest.skip("需要实机截图 pages/profile-account2.png")
    from hiro.runtime.frame import Frame

    import cv2

    pid = account_scan.parse_profile(Frame(cv2.imread(str(PROFILE)), 0).boxes)["producer_id"]
    assert re.fullmatch(r"[A-Z0-9]{8}", pid or "")  # 实机截图里的真实 P-ID 不写进仓库
    expected = PROFILE.with_suffix(".pid")  # 私有夹具旁边可放一份预期 ID（不进仓库），有就精确比对
    if expected.exists():
        assert pid == expected.read_text(encoding="utf-8").strip()


@pytest.mark.parametrize("retry", [False, True])
def test_run_reads_home_then_profile(monkeypatch, retry):
    from hiro.loop.errors import DriveTimeoutError
    from hiro.runtime import nav

    home = [("ホーム", 0.9, (329, 1185, 389, 1204))]
    menu = [("プロフィール", 0.9, (60, 430, 170, 455)), ("名刺", 0.9, (420, 430, 470, 455))]
    screens = {"now": home}
    taps, homes = [], []

    def tap(x, y):
        taps.append((x, y))
        if (x, y) == account_scan.MENU_TAP:
            screens["now"] = menu
        elif screens["now"] is menu:
            screens["now"] = PROFILE_BOXES

    def drive(step, timeout, what, every=0.5):
        if retry and len(homes) == 1:
            raise DriveTimeoutError(what)
        for _ in range(10):
            if (r := step(NS(boxes=screens["now"], img=None))) is not None:
                return r
        raise AssertionError(what)

    monkeypatch.setattr(nav, "goto_home", lambda rt: homes.append(1) or screens.update(now=home))
    monkeypatch.setattr(nav, "at_home", lambda f: f.boxes is home)
    monkeypatch.setattr(
        account_scan, "read_home_values", lambda img: {"plv": 65, "ap": 100, "ap_max": 100, "jewel": 15720}
    )
    monkeypatch.setattr(account_scan.common, "frame", lambda rt: NS(boxes=screens["now"], img=None))
    rt = NS(device=NS(tap=tap), sleep=lambda s: None, drive=drive)
    out = account_scan.run(rt)
    assert out == {"plv": 65, "ap": 100, "ap_max": 100, "jewel": 15720, "producer_id": "QWER5678", "name": "花子"}
    assert taps == [account_scan.MENU_TAP] * (1 + retry) + [(115, 442)]
    assert len(homes) == 2 + retry


def test_scan_account_job_uses_account_scan():
    from hiro.cli.jobs import KINDS

    k = KINDS["scan-account"]
    argv = k.argv({}, Path("/tmp/job"))
    assert "hiro.daily.account_scan" in argv and k.output == "account"


def test_parse_profile_rapidocr_mixed_case():
    """G1 第 4 轮 11-26（Mac，Vision 坏了换 RapidOCR）：这一行读成「P-Id QwEr5678」，原来区分大小写认不出，30 秒超时。"""
    boxes = [(t, 1.0, b) if t != "P-ID QWER5678" else ("P-Id QwEr5678", 1.0, b) for t, _, b in PROFILE_BOXES]
    assert account_scan.parse_profile(boxes)["producer_id"] == "QWER5678"


def test_parse_profile_ignores_pid_inside_other_text():
    """#177 review：名字等其他文字里带「pid」（不分大小写后会撞上）不能当成 P-ID 标签。"""
    noise = [("Rapid 12345678", 1.0, (40, 300, 300, 330))]
    assert account_scan.parse_profile(noise + list(PROFILE_BOXES))["producer_id"] == "QWER5678"
    assert account_scan.parse_profile(noise) is None


DATE_FRAME = Path(__file__).with_name("fixtures") / "date_change" / "date-change-20261030.png"


def _fake_run_env(monkeypatch, goto_home):
    from hiro.runtime import nav

    home = [("ホーム", 0.9, (329, 1185, 389, 1204))]
    menu = [("プロフィール", 0.9, (60, 430, 170, 455)), ("名刺", 0.9, (420, 430, 470, 455))]
    screens = {"now": home}

    def tap(x, y):
        if (x, y) == account_scan.MENU_TAP:
            screens["now"] = menu
        elif screens["now"] is menu:
            screens["now"] = PROFILE_BOXES

    def drive(step, timeout, what, every=0.5):
        for _ in range(10):
            if (r := step(NS(boxes=screens["now"], img=None))) is not None:
                return r
        raise AssertionError(what)

    monkeypatch.setattr(nav, "goto_home", lambda rt: goto_home() or screens.update(now=home))
    monkeypatch.setattr(account_scan, "read_home_values", lambda img: {"plv": 81, "ap": 47, "ap_max": 100, "jewel": 1})
    monkeypatch.setattr(account_scan.common, "frame", lambda rt: NS(boxes=screens["now"], img=None))
    return NS(device=NS(tap=tap), sleep=lambda s: None, drive=drive)


def test_run_recovers_from_date_change(monkeypatch):
    """12-09 DMM 读账号 ad3f：游戏停在「日付変更」框，goto_home 抛 DateChanged 没人接，读首页数值直接失败。
    现在回标题再进首页（nav.recover_date_change_home），从头再读一遍。"""
    from hiro.loop.date_change import DateChanged
    from hiro.runtime import nav

    calls = {"home": 0, "recover": 0}

    def goto_home():
        calls["home"] += 1
        if calls["home"] == 1:
            raise DateChanged("日付変更")

    rt = _fake_run_env(monkeypatch, goto_home)
    monkeypatch.setattr(nav, "recover_date_change_home", lambda rt: calls.update(recover=calls["recover"] + 1) or True)
    out = account_scan.run(rt)
    assert out["producer_id"] == "QWER5678" and out["plv"] == 81
    assert calls == {"home": 3, "recover": 1}  # 第一次抛、恢复后重读：开头回首页 + 读完回首页


def test_run_date_change_end_home_does_not_reread(monkeypatch):
    """ID 已经读到、收尾回首页时日切换：回标题进首页就行，不再重读一遍。"""
    from hiro.loop.date_change import DateChanged
    from hiro.runtime import nav

    calls = {"home": 0, "recover": 0}

    def goto_home():
        calls["home"] += 1
        if calls["home"] == 2:
            raise DateChanged("日付変更")

    rt = _fake_run_env(monkeypatch, goto_home)
    monkeypatch.setattr(nav, "recover_date_change_home", lambda rt: calls.update(recover=calls["recover"] + 1) or True)
    assert account_scan.run(rt)["producer_id"] == "QWER5678"
    assert calls == {"home": 2, "recover": 1}


def test_run_date_change_recover_fails_raises(monkeypatch):
    """回标题后回不到首页（要データ連携等）：照样抛 DateChanged，不假装读成功。"""
    from hiro.loop.date_change import DateChanged
    from hiro.runtime import nav

    def goto_home():
        raise DateChanged("日付変更")

    rt = _fake_run_env(monkeypatch, goto_home)
    monkeypatch.setattr(nav, "recover_date_change_home", lambda rt: False)
    with pytest.raises(DateChanged):
        account_scan.run(rt)


def test_date_change_real_frame_raises_in_home_nav():
    """实机帧（日付変更 框）：回首页路上的打断处理认出它、抛 DateChanged——也就是 run 要接住的那个异常。"""
    if not DATE_FRAME.exists():
        pytest.skip("需要实机截图 date_change/date-change-20261030.png")
    from hiro.loop.date_change import DateChanged
    from hiro.runtime import interrupts
    from hiro.runtime.frame import Frame

    import cv2

    with pytest.raises(DateChanged):
        interrupts.date_changed(Frame(cv2.imread(str(DATE_FRAME)), 0.0), NS())


def test_run_end_home_recover_fails_returns_result_once(monkeypatch):
    """#519 review：收尾回首页时日切换、回标题也回不到首页——ID 已读到，照样返回，只恢复一次、不重读。"""
    from hiro.loop.date_change import DateChanged
    from hiro.runtime import nav

    calls = {"home": 0, "recover": 0}

    def goto_home():
        calls["home"] += 1
        if calls["home"] >= 2:
            raise DateChanged("日付変更")

    rt = _fake_run_env(monkeypatch, goto_home)
    monkeypatch.setattr(nav, "recover_date_change_home", lambda rt: calls.update(recover=calls["recover"] + 1) or False)
    assert account_scan.run(rt)["producer_id"] == "QWER5678"
    assert calls == {"home": 2, "recover": 1}


def test_run_date_change_every_time_gives_up(monkeypatch):
    """每次恢复后又碰到日切换：最多恢复 MAX_DATE_CHANGES 次，之后照抛，不死循环。"""
    from hiro.loop.date_change import DateChanged
    from hiro.runtime import nav

    recovers = []

    def goto_home():
        raise DateChanged("日付変更")

    rt = _fake_run_env(monkeypatch, goto_home)
    monkeypatch.setattr(nav, "recover_date_change_home", lambda rt: recovers.append(1) or True)
    with pytest.raises(DateChanged):
        account_scan.run(rt)
    assert len(recovers) == account_scan.MAX_DATE_CHANGES


def test_profile_timeout_retries_only_once(monkeypatch):
    from hiro.loop.errors import DriveTimeoutError

    homes = []
    rt = _fake_run_env(monkeypatch, lambda: homes.append(1))

    def timeout(step, timeout, what, every):
        raise DriveTimeoutError(what)

    rt.drive = timeout
    with pytest.raises(DriveTimeoutError):
        account_scan.run(rt)
    assert len(homes) == 2


def test_run_resume_blocked_not_swallowed(monkeypatch):
    """停机信号（ResumeBlocked）照常往外抛，不当日切换处理。"""
    from hiro.loop.errors import ResumeBlocked
    from hiro.runtime import nav

    def goto_home():
        raise ResumeBlocked("danger")

    rt = _fake_run_env(monkeypatch, goto_home)
    monkeypatch.setattr(nav, "recover_date_change_home", lambda rt: pytest.fail("不该恢复"))
    with pytest.raises(ResumeBlocked):
        account_scan.run(rt)
