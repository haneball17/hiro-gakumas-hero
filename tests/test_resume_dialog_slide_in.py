"""N117（11-30 Windows rc.17 清理局）：标题页回首页后「プロデュース再開」框正在往上滑，「再開する」还在屏幕外；
判页先认成 DIALOG（area produce）→ 续跑当成「已在培育内」直接开主循环，主循环没有这个框的处理器、LLM 见「リタイア」不点，180 秒停机。
现在看到「プロデュース再開」标题就等按钮滑进来再点，不当成培育内。"""

from hiro.runtime import finish
from hiro.vision.classify import PageHit
from hiro.vision.ocr import Box, Text

from test_opening import HOME, frame, rig  # 同目录（pytest 把测试目录放进 sys.path）


def T(text, x, y):
    return Text(text, Box(x - 20, y - 10, x + 20, y + 10))


SLIDING = [
    T("プロデュース再開", 190, 790),
    T("リタイア", 580, 790),
    T("定期公演『初』", 280, 872),
    T("6/13週目", 575, 928),
]
SETTLED = [
    T("プロデュース再開", 190, 438),
    T("リタイア", 580, 438),
    T("キャンセル", 240, 1160),
    T("再開する", 520, 1160),
]


def test_waits_for_resume_button_while_dialog_slides_in(monkeypatch):
    monkeypatch.setattr("hiro.vision.quick.quick_page", lambda img: None)
    monkeypatch.setattr("hiro.vision.classify.classify_scene", lambda img: PageHit("DIALOG", "page_ocr"))
    seq = [frame({}, SLIDING), frame({}, SLIDING), frame({}, SETTLED)]
    rt, _ = rig(monkeypatch, [frame(HOME)], on_tap=lambda taps: list(seq) if len(taps) == 1 else [frame({})])
    assert finish.resume_produce(rt) == "resumed"
    assert rt.raw_device.taps[1] == (520, 1160)  # 点的是「再開する」，没点リタイア / キャンセル


def test_resume_title_alone_never_counts_as_in_produce(monkeypatch):
    """按钮一直没出来：到超时停机（ResumeBlocked），不当成已在培育内去开主循环。"""
    from hiro.loop.errors import ResumeBlocked

    import pytest

    monkeypatch.setattr("hiro.vision.quick.quick_page", lambda img: None)
    monkeypatch.setattr("hiro.vision.classify.classify_scene", lambda img: PageHit("DIALOG", "page_ocr"))
    rt, _ = rig(monkeypatch, [frame({}, SLIDING)])
    with pytest.raises(ResumeBlocked, match="续跑进培育"):
        finish.resume_produce(rt, timeout=20)
    assert rt.raw_device.taps == []


def test_real_frames():
    """实机两帧（Windows DMM 11-30）：滑入中只认出标题、没有按钮；停稳后认出「再開する」。"""
    from pathlib import Path

    from hiro.loop import resume_rules as rr
    from hiro.vision.ocr import screen_texts

    import cv2
    import pytest

    fix = Path(__file__).with_name("fixtures") / "opening"
    imgs = {}
    for k in ("sliding", "settled"):
        p = fix / f"resume-dialog-{k}-dmm-20261130.jpg"
        if not p.exists():
            pytest.skip(f"没有 {p.name}")
        imgs[k] = screen_texts(cv2.imread(str(p)))
    assert rr.resume_title(imgs["sliding"]) and rr.resume_button(imgs["sliding"]) is None
    assert rr.resume_title(imgs["settled"]) and rr.resume_button(imgs["settled"]) is not None


def test_resume_label_tolerates_icon_prefix():
    from hiro.loop import resume_rules as rr

    assert rr._is_resume_label("再開する") and rr._is_resume_label("く再開する") and rr._is_resume_label("✓ 再開する")
    assert not rr._is_resume_label("画面タップで再開") and not rr._is_resume_label("プロデュースを再開する")


PARAM_UP = [T("Vo.が0上昇した!", 380, 1040), T("1000", 150, 825), T("/1000", 150, 860)]


def test_lesson_param_up_toast_is_tapped_through(monkeypatch):
    """N137（12-01 Windows 秦谷美鈴）：续跑起点停在课程结束的「Vo.が0上昇した!」，判页认不出（unknown），40 秒超时停机。
    现在点一下空白翻过去，下一页认得出是培育内就开主循环。"""
    in_produce = PageHit("ACQUIRE", "page_ocr")
    hits = {"n": 0}

    def scene(img):
        return in_produce if hits["n"] else PageHit("unknown", "none")

    monkeypatch.setattr("hiro.vision.quick.quick_page", lambda img: None)
    monkeypatch.setattr("hiro.vision.classify.classify_scene", scene)

    def after_tap(taps):
        hits["n"] = len(taps)
        return [frame({})]

    rt, _ = rig(monkeypatch, [frame({}, PARAM_UP)], on_tap=after_tap)
    assert finish.resume_produce(rt) == "already"
    assert rt.raw_device.taps == [finish.LESSON_PARAM_UP_TAP]


def test_real_param_up_frame_reads_toast():
    """实机帧（Windows 12-01 job 20261201-134743-29ac 停的那一帧）：OCR 读得到「上昇した」。"""
    from pathlib import Path

    from hiro.vision.ocr import screen_texts

    import cv2
    import pytest

    p = Path(__file__).with_name("fixtures") / "opening" / "lesson-param-up-win-20261201.jpg"
    if not p.exists():
        pytest.skip(f"没有 {p.name}")
    assert any(finish.LESSON_PARAM_UP in t.text for t in screen_texts(cv2.imread(str(p))))


def test_unknown_param_up_page_tapped_in_play():
    """N148（Mac 12-02 第 15 张）：正常打局里课程结束属性面板「Vo.が0上昇した!」认不出（没有「審査基準」HUD，快速判页不认），
    原来 13 秒后交 LLM。play.advance 认出底部结算气泡就点一下。"""
    from pathlib import Path

    from hiro.runtime import play
    from hiro.runtime.frame import Frame

    import cv2
    import pytest
    from test_runtime import runtime  # 同目录

    p = Path(__file__).with_name("fixtures") / "opening" / "lesson-param-up-win-20261201.jpg"
    if not p.exists():
        pytest.skip(f"没有 {p.name}")
    rt, _ = runtime([Frame(cv2.imread(str(p)), 0.0)])
    assert play.advance(rt, Frame(cv2.imread(str(p)), 0.0), PageHit("unknown", "none"))
    assert rt.raw_device.taps == [play.RESULT_BUBBLE_TAP]
