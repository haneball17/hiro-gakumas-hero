"""N144（12-01 Mac 探索，秦谷美鈴【Campus mode!!】）：写回忆编成第 4 格时选择页打开慢，原来看 4 次（6 秒）没开就报
「点回忆格没打开回忆选择页」停下，实际随后开了（停下时游戏就停在选择页里）。现在多看几次。"""

from types import SimpleNamespace as NS

from hiro.produce import formation_writer as fw

OPEN = [
    ("キャンセル", 0.9, (150, 1140, 280, 1180)),
    ("決定", 0.9, (440, 1140, 510, 1180)),
    ("編成詳細", 0.9, (60, 1030, 200, 1060)),
]


def _picker(opens_after):
    n = {"shots": 0}

    def shoot():
        n["shots"] += 1
        return n["shots"]

    return NS(shoot=shoot, ocr=lambda img: OPEN if img > opens_after else []), n


def test_slow_picker_open_is_waited_for(monkeypatch):
    clicks = []
    monkeypatch.setattr(fw, "_on_menu", lambda dev, img: True)  # 补点要认得出还在编成页（#281），这里当作认得出
    dev = NS(click=lambda x, y: clicks.append((x, y)), sleep=lambda s: None)
    picker, _ = _picker(opens_after=5)  # 第 6 次看才开（约 9 秒）
    assert fw._open_slot(dev, lambda: picker, (200, 760)) is picker
    assert clicks == [(200, 760), (200, 760)]  # 起手点一次，中途补点一次


def test_slow_picker_open_no_retap_when_menu_not_recognised():
    """#281：认不出还在编成页（选择页可能其实开了、只是读歪）就不补点，接着等。"""
    clicks = []
    dev = NS(click=lambda x, y: clicks.append((x, y)), sleep=lambda s: None)
    picker, _ = _picker(opens_after=5)
    assert fw._open_slot(dev, lambda: picker, (200, 760)) is picker
    assert clicks == [(200, 760)]


def test_never_opens_still_raises():
    import pytest

    dev = NS(click=lambda x, y: None, sleep=lambda s: None)
    picker, n = _picker(opens_after=10**6)
    with pytest.raises(fw.FormationWriteError, match="没打开回忆选择页"):
        fw._open_slot(dev, lambda: picker, (200, 760))
    assert n["shots"] == fw.PICKER_OPEN_TRIES
