from types import SimpleNamespace as NS

from hiro.vision import ocr, pages

import pytest


@pytest.mark.parametrize(
    "extra",
    ["", "購入", "ジュエルを消費", "確認", "有償", "他の端末でログイン", "別の端末", "ガシャ", "破棄", "通信エラー"],
)
def test_calendar_only_with_no_actions(monkeypatch, extra):
    def text(s, y):
        return NS(text=s, rect=NS(center=NS(y=y)))

    lines = [
        text("LOGIN BONUS", 90),
        text("ログインボーナズ", 149),
        text("ジュエル", 600),
        text("650日ログインまで", 720),
        text("あと49日", 777),
        text(extra, 990),
    ]
    monkeypatch.setattr(ocr, "screen_texts", lambda _: lines)
    assert pages.daily_login_calendar(None) == (not extra)
    lines.pop(0)
    assert not pages.daily_login_calendar(None)


def test_new_run_cannot_replace_interrupted_section(tmp_path):
    from hiro.runtime.tops_play import ResumeBlocked, TopsPlay

    tp = TopsPlay.__new__(TopsPlay)
    tp.state = NS(section=3, run_no=30)
    tp.state_path = tmp_path / "ledger.json"
    tp.state_path.write_text("{}")
    with pytest.raises(ResumeBlocked, match="不覆盖"):
        tp.on_prep_3(None, None, None)
    assert tp.state_path.read_text() == "{}"


@pytest.mark.parametrize(
    "extra,close,expected",
    [
        ("", (360, 1195), True),
        ("", None, False),
        ("購入", (360, 1195), False),
        ("有償", (360, 1195), False),
        ("消費", (360, 1195), False),
        ("通信エラー", (360, 1195), False),
        ("決定", (360, 1195), False),
    ],
)
def test_panel_mission_requires_navigation_and_safe_close(monkeypatch, extra, close, expected):
    from hiro.loop import date_change

    lines = ["パネルミッション", "パネル全クリアで", "ジュエル2,500もらえる!", extra, "イベントへ"]
    monkeypatch.setattr(ocr, "ocr_boxes", lambda _: [(s, 1, ()) for s in lines])
    monkeypatch.setattr(date_change, "banner_close_button", lambda *args: close)
    assert pages.panel_mission_banner(None) is expected
    lines.pop()
    assert not pages.panel_mission_banner(None)
