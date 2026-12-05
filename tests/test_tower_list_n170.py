"""N170（12-03 Mac 探索第 35 张，篠澤広 偶像之路 3 层）：进路线列表后 182 s「画面认不出」停机。
1) SIMD 把左上角「アイドルへの道」的「へ」读成片假名「ヘ」，列表页判不出来（LLM 兜底去点灰着的「獲得する」）；
2) 篠澤広那张卡不在第一屏，原来第一屏没有就直接停——要往下滑。"""

from pathlib import Path
from types import SimpleNamespace as NS

from hiro.loop.errors import ResumeBlocked
from hiro.runtime import tower_play as tp
from hiro.runtime.loop import DONE, STAY
from hiro.runtime.tower import TowerRun
from hiro.vision import tower

import pytest

FIX = Path(__file__).parent / "fixtures" / "tower" / "pages"


def _box(t, x, y):
    return (t, (x - 60, y - 15, x + 60, y + 15))


def test_list_page_with_katakana_he():
    """SIMD 实读：「アイドルヘの道」（片假名ヘ）。"""
    boxes = [
        _box("アイドルヘの道", 137, 55),
        _box("STAGE 22", 134, 660),
        _box("花海 咲季", 134, 874),
        _box("62/81", 170, 933),
    ]
    page = tower.tower_page(None, boxes)
    assert page is not None and page[0] == "TOWER_LIST"


def test_real_frame_classifies_as_list():
    """实机帧真跑 rapidocr：判成路线列表，第一屏没有篠澤広。"""
    from hiro.runtime.tower_play import tower_classify

    import cv2

    p = FIX / "list-hiro-offscreen-mac-20261203.png"
    if not p.exists():
        pytest.skip(f"需要实机截图 {p.name}")
    hit = tower_classify(cv2.imread(str(p)))
    assert hit.name == "TOWER_LIST"
    assert tp.find_idol(hit.fields.get("idols") or [], "篠澤広") is None


def _play(tmp_path, monkeypatch):
    monkeypatch.setenv("HIRO_TOWER_CACHE", str(tmp_path / "cache"))
    return tp.TowerPlay(NS(), TowerRun("t"), idol_name="篠澤広", layers=1, loadout_path=tmp_path / "lo.json")


def test_list_scrolls_then_taps(tmp_path, monkeypatch):
    p = _play(tmp_path, monkeypatch)
    taps, swipes, holds = [], [], []

    def swipe(*a, **k):
        swipes.append(a)
        holds.append(k.get("hold", 0.0))

    rt = NS(device=NS(tap=lambda x, y: taps.append((x, y)), swipe=swipe), sleep=lambda s: None)
    first = NS(
        fields={"idols": [{"name": "花海咲季", "center": [134, 874]}, {"name": "月村手毬", "center": [358, 874]}]}
    )
    assert p.on_list(rt, None, first) is STAY and swipes == [tp.LIST_SWIPE] and taps == []
    assert holds and all(h > 0 for h in holds)  # 拖到终点停一下再松手，列表不带惯性（CodeRabbit #320）
    later = NS(fields={"idols": [{"name": "篠澤広", "center": [358, 700]}]})
    assert p.on_list(rt, None, later) is DONE and taps == [(358, 700)]


def test_list_gives_up_after_max_scrolls(tmp_path, monkeypatch):
    p = _play(tmp_path, monkeypatch)
    rt = NS(device=NS(tap=lambda x, y: None, swipe=lambda *a, **k: None), sleep=lambda s: None)
    page = NS(fields={"idols": [{"name": "花海咲季", "center": [134, 874]}]})
    for _ in range(tp.LIST_SCROLL_MAX):
        assert p.on_list(rt, None, page) is STAY
    with pytest.raises(ResumeBlocked, match="往下滑了"):
        p.on_list(rt, None, page)
