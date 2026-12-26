"""APドリンク 补充流程（hiro.loop.ap_refill.refill）。N276（12-07 Windows 第 51 张 N.I.A PRO）：点 AP不足 的「回復する」后，
「AP回復」列表和「APドリンクを消費して…」用量确认框叠着往上滑，确认框文字先出现、按钮还在屏幕外；原来看到文字就只截一次图找
「回復する」，没找到就判失败，并点了顶上正在淡出那个框的「キャンセル」(211,174)。"""

from hiro.loop import ap_refill as ap


def _box(text, x, y):
    return (text, 0.99, (x - 40, y - 15, x + 40, y + 15))


SHORT = [
    _box("AP不足", 360, 980),
    _box("APが4不足しています", 360, 1050),
    _box("キャンセル", 211, 1158),
    _box("回復する", 522, 1158),
]
LIST = [_box("AP回復", 360, 300), _box("APドリンク", 330, 440), _box("使う", 590, 440), _box("閉じる", 360, 670)]
# 三层叠着、还在滑：确认框的文字出来了，按钮在屏幕外；顶上是淡出中的 AP不足 框的按钮
SLIDING = [
    _box("キャンセル", 211, 174),
    _box("回復する", 522, 174),
    *LIST,
    _box("APドリンクを消費して、APを回復しますか？", 360, 850),
    _box("使用数", 160, 1080),
    _box("0", 330, 1080),
    _box("1", 520, 1080),
]
SETTLED = [*LIST, _box("APドリンクを消費して、APを回復しますか？", 360, 600), _box("使用数", 160, 830), _box("0", 330, 830),
           _box("1", 520, 830), _box("キャンセル", 211, 1158), _box("回復する", 522, 1158)]  # fmt: skip
AFTER = [*LIST, _box("持ち物を使用しました", 360, 900)]


def _run(frames):
    seq = iter(frames)
    cur = {"f": None}
    clicks = []
    t = {"now": 0.0}

    def shoot():
        cur["f"] = next(seq, frames[-1])
        return cur["f"]

    def sleep(s):
        t["now"] += s

    out = ap.refill(
        shoot,
        lambda x, y: clicks.append((x, y)),
        lambda img: img,
        sleep=sleep,
        clock=lambda: t["now"],
        log=lambda m: None,
    )
    return out, clicks


def test_waits_for_confirm_box_to_settle():
    out, clicks = _run([SHORT, LIST, SLIDING, SLIDING, SETTLED, SETTLED, AFTER])
    assert out["ok"] and out["drinks"] == 1, out
    assert clicks[1:].count((522, 1158)) == 1  # 停稳后点确认框的「回復する」
    assert (211, 174) not in clicks


def test_background_list_alone_leaves_result_unknown_without_resubmission():
    out, clicks = _run([SHORT, LIST, SLIDING, SETTLED, SETTLED, LIST])
    assert not out["ok"] and out["drinks"] == 0 and "结果不明" in out["error"]
    assert clicks[1:].count((522, 1158)) == 1


def test_never_settles_fails_without_tapping_faded_box():
    out, clicks = _run([SHORT, LIST, SLIDING])
    assert not out["ok"] and "回復する" in (out["error"] or "")
    assert (211, 174) not in clicks and (522, 174) not in clicks


def test_rewaited_frame_is_rechecked_for_jewel():
    """#449 review：按「＋」后那帧找不到「回復する」、重等出来的帧没再核ジュエル / 使用数就点了。重等的帧出现ジュエル → 不点、取消。"""
    no_btn = [
        *LIST,
        _box("APドリンクを消費して、APを回復しますか？", 360, 600),
        _box("使用数", 160, 830),
        _box("1", 520, 830),
    ]
    jewel = [*LIST, _box("ジュエルを消費して、APを回復しますか？", 360, 560),
             _box("APドリンクを消費して、APを回復しますか？", 360, 600), _box("使用数", 160, 830), _box("1", 520, 830),
             _box("キャンセル", 211, 1158), _box("回復する", 522, 1158)]  # fmt: skip
    out, clicks = _run([SHORT, LIST, SETTLED, no_btn, jewel, jewel, jewel])
    assert not out["ok"], out
    assert clicks.count((522, 1158)) == 1  # 只有一开始 AP不足 框的「回復する」，确认框的没点
