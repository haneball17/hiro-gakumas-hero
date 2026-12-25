"""N193（12-03 Windows 第 21 张 葛城リーリヤ）：偶像之路开局时游戏停在「メモリー一覧」（回忆列表），偶像之路判页认不出、
也没有处理器，181 秒停机。开局先看第一帧：首页 / 偶像之路自己的页（或日切换后的再开框）照常；别的页先回首页（同初 / H.I.F 开局准备）；
回不了首页就停下，写明停在哪页。"""

from pathlib import Path
from types import SimpleNamespace as NS

from hiro.loop.errors import ResumeBlocked
from hiro.runtime import tower_play

import pytest

pytestmark = pytest.mark.synthetic


class RT:
    def __init__(self, frames, home_raises=False):
        self.frames, self.home_raises, self.went_home, self.slept = list(frames), home_raises, 0, 0

    def drive(self, step, timeout, what):
        # 帧用完了就一直是最后一帧（画面没变）
        return step(self.frames.pop(0) if len(self.frames) > 1 else self.frames[0])

    def sleep(self, s):
        self.slept += 1


def _frame(page, texts=()):
    return NS(img=page, texts=[NS(text=t) for t in texts])


@pytest.fixture
def patched(monkeypatch):
    calls = []

    def classify(img):
        return NS(name=img)

    def goto_home(rt, timeout=60.0):
        calls.append("home")
        if rt.home_raises:
            raise ResumeBlocked("回首页：60s 没完成")
        return _frame("home")

    monkeypatch.setattr(tower_play, "tower_classify", classify)
    monkeypatch.setattr(tower_play.nav, "goto_home", goto_home)
    return calls


@pytest.mark.parametrize("page", ["home", "TOWER_LAYERS", "TOWER_EXAM", "TOWER_RESULT", "TOWER_RESUME"])
def test_known_pages_start_in_place(patched, page):
    tower_play.ensure_start_page(RT([_frame(page)]))
    assert patched == []  # 不回首页（打到一半的考试 / 结果页不能离开）


def test_unknown_page_goes_home_first(patched):
    rt = RT([_frame("unknown", ["メモリー一覧", "詳細を見る"])])  # 再取一帧还是 unknown
    tower_play.ensure_start_page(rt)
    assert patched == ["home"]
    assert rt.slept == 1  # 回首页前隔一会儿再看一帧


@pytest.mark.parametrize("page", ["LOADING", "commu", "DIALOG"])
@pytest.mark.parametrize("texts", [[], ["メモリー一覧", "詳細を見る"], ["SKIP", "AUTO"]])
def test_loading_commu_dialog_never_go_home(patched, page, texts):
    """加载页 / 剧情（偶像之路入口剧情）/ 弹窗：画面上不管读到什么，都不回首页，照常交给 rt.run。"""
    tower_play.ensure_start_page(RT([_frame(page, texts)]))
    assert patched == []


@pytest.mark.parametrize(
    "words",
    [["コンテスト", "アイドル", "への道"], ["アイドルへの道", "STAGE"], ["ステージ別ランキング", "挑戦する"],
     ["審査基準", "編成中"], ["残りターン", "13"], ["同じ編成で再挑戦"], ["アイドルヘの道"]],
)  # fmt: skip
def test_unknown_with_tower_words_stays(patched, words):
    """判页没认出来、但画面上有偶像之路的字：是偶像之路自己的过渡帧，不回首页。"""
    tower_play.ensure_start_page(RT([_frame("unknown", words)]))
    assert patched == []


def test_unknown_for_one_frame_then_tower_page_stays(patched):
    """第一帧 unknown（过渡帧）、第二帧已经是偶像之路的页：不回首页。"""
    rt = RT([_frame("unknown", ["メモリー一覧"]), _frame("TOWER_LAYERS")])
    tower_play.ensure_start_page(rt)
    assert patched == []
    assert rt.slept == 1


@pytest.mark.parametrize("second", ["LOADING", "commu", "DIALOG", "home"])
def test_unknown_for_one_frame_then_known_page_stays(patched, second):
    tower_play.ensure_start_page(RT([_frame("unknown"), _frame(second)]))
    assert patched == []


def test_unknown_then_tower_words_stays(patched):
    tower_play.ensure_start_page(RT([_frame("unknown", ["メモリー一覧"]), _frame("unknown", ["残りターン"])]))
    assert patched == []


def test_cannot_go_home_stops_and_says_where(patched):
    with pytest.raises(ResumeBlocked, match=r"偶像之路开局.*回不到首页.*unknown.*メモリー一覧"):
        tower_play.ensure_start_page(RT([_frame("unknown", ["メモリー一覧", "詳細を見る"])], home_raises=True))


PAGES = Path(__file__).parent / "fixtures" / "tower" / "pages"


@pytest.mark.parametrize(
    "name",
    ["00_contest.png", "01_entry.png", "02_after_story.png", "03_list.png", "04_idol_layers.png", "05_layer_info.png",
     "06_challenge.png", "07_memory_select.png", "08_after_challenge.png", "09_result.png", "10_retry_confirm.png",
     "11_retry_started.png", "60_failed_ranking.png"],
)  # fmt: skip
def test_real_tower_frames_do_not_go_home(monkeypatch, name):
    """实机偶像之路各页（入口剧情 / 挑战后等）真跑 tower_classify + OCR：不触发 goto_home。"""
    cv2 = pytest.importorskip("cv2")
    path = PAGES / name
    if not path.exists():
        pytest.skip(f"需要实机截图 tests/fixtures/tower/pages/{name}")
    from hiro.vision.ocr import screen_texts

    calls = []
    monkeypatch.setattr(tower_play.nav, "goto_home", lambda rt, timeout=60.0: calls.append("home"))
    img = cv2.imread(str(path))
    f = NS(img=img, texts=screen_texts(img))
    tower_play.ensure_start_page(RT([f]))
    assert calls == [], name


def test_date_change_during_start_is_recovered(monkeypatch):
    """开局准备时碰上日切换：交给日切换外壳回首页、重来，不直接抛出去（CodeRabbit #343）。"""
    from hiro.loop.date_change import DateChanged
    from hiro.runtime import play

    calls = []

    def start():
        calls.append("start")
        if calls.count("start") == 1:
            raise DateChanged("日付変更")

    monkeypatch.setattr(play, "recover_date_change", lambda rt, session: calls.append("recover"))
    tp = NS(finished=True, run=NS(tries={}, best={}, cleared=set(), gave_up_three=set()), result_handled=False,
            _acted=None, _partial_since=None, exam_draws=None, _nav_reset=lambda: calls.append("reset"),
            _list_reset=lambda: None)  # fmt: skip
    rt = NS(run=lambda until: calls.append("run"))
    tower_play.play_segment(rt, None, tp, start=start)
    assert calls == ["reset", "start", "recover", "reset", "start", "run"]  # 每次开局准备前都先对游戏日（reset）
