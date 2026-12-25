"""N170（12-03 Mac 探索第 35 张，篠澤広 偶像之路 3 层）：进路线列表后 182 s「画面认不出」停机。
1) SIMD 把左上角「アイドルへの道」的「へ」读成片假名「ヘ」，列表页判不出来（LLM 兜底去点灰着的「獲得する」）；
2) 篠澤広那张卡不在第一屏，原来第一屏没有就直接停——要往下滑。"""

from pathlib import Path
from types import SimpleNamespace as NS

from hiro.loop.errors import ResumeBlocked
from hiro.runtime import tower_play as tp
from hiro.runtime.loop import DONE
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
    assert p.on_list(rt, None, first) is DONE and swipes == [tp.LIST_SWIPE] and taps == []
    assert holds and all(h > 0 for h in holds)  # 拖到终点停一下再松手，列表不带惯性（CodeRabbit #320）
    later = NS(fields={"idols": [{"name": "篠澤広", "center": [358, 700]}]})
    assert p.on_list(rt, None, later) is DONE and taps == [(358, 700)]


def _rt(swipes, taps=None):
    def swipe(*a, **k):
        swipes.append(a)

    return NS(
        device=NS(tap=lambda x, y: (taps if taps is not None else []).append((x, y)), swipe=swipe), sleep=lambda s: None
    )


def test_list_gives_up_after_max_scrolls(tmp_path, monkeypatch):
    """往下滑满还没有：先回到顶从头再找一遍（N283），第二遍也滑满才停。"""
    p = _play(tmp_path, monkeypatch)
    swipes = []
    rt = _rt(swipes)
    page = NS(fields={"idols": [{"name": "花海咲季", "center": [134, 874]}]})
    calls = tp.LIST_SCROLL_MAX + tp.LIST_REWIND_SWIPES + tp.LIST_SCROLL_MAX
    for _ in range(calls):
        assert p.on_list(rt, None, page) is DONE  # 每次滑动都算一次操作（不按「没有操作」计时）
    with pytest.raises(ResumeBlocked, match="回到顶又找了一遍"):
        p.on_list(rt, None, page)
    assert swipes.count(tp.LIST_SWIPE_UP) == tp.LIST_REWIND_SWIPES


def test_list_rewinds_to_top_then_finds(tmp_path, monkeypatch):
    """N283（12-08 Mac 28df，十王星南 3 层）：进「アイドルへの道」时弹新内容公告，列表在公告下面被滑了两次，
    LLM 兜底关掉公告时已经滑过第一行的十王星南 → 原来滑满 3 次就报「列表里没找到」。现在先往回滑到顶再找。"""
    p = _play(tmp_path, monkeypatch)
    p.idol_name = "十王星南"
    swipes, taps = [], []
    rt = _rt(swipes, taps)
    past = NS(fields={"idols": [{"name": "雨夜燕", "center": [134, 700]}, {"name": "篠澤広", "center": [584, 1100]}]})
    for _ in range(tp.LIST_SCROLL_MAX + tp.LIST_REWIND_SWIPES):
        assert p.on_list(rt, None, past) is DONE
    assert swipes == [tp.LIST_SWIPE] * tp.LIST_SCROLL_MAX + [tp.LIST_SWIPE_UP] * tp.LIST_REWIND_SWIPES
    top = NS(fields={"idols": [{"name": "十王星南", "center": [358, 760]}]})
    assert p.on_list(rt, None, top) is DONE and taps == [(358, 760)]


def test_real_scrolled_past_frame_rewinds_instead_of_failing(tmp_path, monkeypatch):
    """实机帧（28df 停下时那一屏：公告关掉后列表已在第二、三排）真跑 rapidocr：滑满后接着往回滑，不报错。"""
    from hiro.runtime.tower_play import tower_classify

    import cv2

    path = FIX / "list-jsna-scrolled-past-mac-20261208.png"
    if not path.exists():
        pytest.skip(f"需要实机截图 {path.name}")
    hit = tower_classify(cv2.imread(str(path)))
    assert hit.name == "TOWER_LIST" and tp.find_idol(hit.fields.get("idols") or [], "十王星南") is None
    p = _play(tmp_path, monkeypatch)
    p.idol_name = "十王星南"
    swipes = []
    rt = _rt(swipes)
    for _ in range(tp.LIST_SCROLL_MAX + 1):
        assert p.on_list(rt, None, hit) is DONE
    assert swipes[-1] == tp.LIST_SWIPE_UP


def test_list_state_reset_after_found_and_on_resume(tmp_path, monkeypatch):
    """找到以后再进列表（打完几层回来）、日切换后重进列表：都能完整地再滑满 + 回到顶一遍（#495 review）。"""
    p = _play(tmp_path, monkeypatch)
    swipes = []
    rt = _rt(swipes, [])
    miss = NS(fields={"idols": [{"name": "花海咲季", "center": [134, 874]}]})
    for _ in range(tp.LIST_SCROLL_MAX + 2):  # 滑满 + 开始回到顶
        p.on_list(rt, None, miss)
    assert p._list_rewound
    p._list_reset()  # resume() 里调的就是它
    swipes.clear()
    for _ in range(tp.LIST_SCROLL_MAX + tp.LIST_REWIND_SWIPES + tp.LIST_SCROLL_MAX):
        assert p.on_list(rt, None, miss) is DONE
    assert (
        swipes.count(tp.LIST_SWIPE) == 2 * tp.LIST_SCROLL_MAX
        and swipes.count(tp.LIST_SWIPE_UP) == tp.LIST_REWIND_SWIPES
    )
    found = NS(fields={"idols": [{"name": "篠澤広", "center": [358, 700]}]})
    assert p.on_list(rt, None, found) is DONE
    assert (p._list_scrolls, p._list_rewinding, p._list_rewound) == (0, 0, False)
