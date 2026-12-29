"""认不出的画面交给 LLM 看图（hiro.loop.rescue）：安全拦截、框复核、同屏次数上限、调用失败 / 回复读不出不放弃画面、留档。"""

import json

from hiro.brain.llm import MockLLM, prompt_version
from hiro.brain.llm import MockLLM as _Mock
from hiro.loop import rescue
from hiro.loop.rescue import Rescuer, check

import numpy as np
import pytest

NEED_IMAGE = pytest.mark.skipif(
    not hasattr(_Mock, "ask_json_image"), reason="开源 hiro.brain.llm 还没有看图接口 ask_json_image，等策略层同步"
)


COMM_ERROR = [("通信エラー", 1.0, (260, 480, 460, 520)), ("通信中にエラーが発生しました", 1.0, (150, 600, 570, 640)),
              ("タイトルへ", 1.0, (120, 760, 300, 800)), ("リトライ", 1.0, (420, 760, 600, 800))]  # fmt: skip
BUY = [("ジュエル消費確認", 1.0, (220, 480, 500, 520)), ("ジュエルを30個消費して回復しますか", 1.0, (100, 600, 620, 640)),
       ("キャンセル", 1.0, (120, 760, 300, 800)), ("購入する", 1.0, (420, 760, 600, 800))]  # fmt: skip
CHOICE = [
    ("受け取るスキルカードを選んでください。", 1.0, (60, 460, 660, 500)),
    ("受け取る", 1.0, (280, 1090, 440, 1130)),
]
START = [("開始確認", 1.0, (40, 20, 200, 60)), ("H.I.F本戦へ", 1.0, (400, 1180, 680, 1230))]
PLAIN = [("TAP TO NEXT", 1.0, (260, 1100, 460, 1140)), ("OK", 1.0, (330, 900, 390, 940))]


def _img(v=40):
    return np.full((1280, 720, 3), v, np.uint8)


def test_prompt_versioned():
    assert prompt_version("rescue.md").startswith("rescue@") and "?" not in prompt_version("rescue.md")


@pytest.mark.parametrize("reply, boxes, action, blocked", [
    ({"action": "tap_box", "box": 3}, COMM_ERROR, "tap_box", False),  # リトライ
    ({"action": "tap_box", "box": 2}, COMM_ERROR, "stop", True),  # タイトルへ：危险词
    ({"action": "tap_box", "box": 3}, BUY, "stop", True),  # 購入する
    ({"action": "tap_box", "box": 1}, BUY, "stop", True),  # 正文含ジュエル
    ({"action": "tap_box", "box": 2}, BUY, "stop", True),  # 有ジュエル的画面上一律不点（连キャンセル也不点）
    ({"action": "tap_blank"}, BUY, "stop", True),  # 危险画面不点空白
    ({"action": "tap_blank"}, PLAIN, "tap_blank", False),
    ({"action": "tap_box", "box": 1}, CHOICE, "stop", True),  # 选择页不点框
    ({"action": "tap_blank"}, CHOICE, "tap_blank", False),
    ({"action": "tap_box", "box": 1}, START, "stop", True),  # 开局确认：画面有「開始確認」
    ({"action": "tap_box", "box": 9}, PLAIN, "stop", True),  # 编号不在列表
    ({"action": "tap_box", "box": "1"}, PLAIN, "stop", True),
    ({"action": "click", "x": 100, "y": 200}, PLAIN, "stop", True),  # 不允许任意坐标
    ({"action": "wait", "seconds": 99}, PLAIN, "wait", False),
    ({"action": "stop"}, PLAIN, "stop", False),
    (None, PLAIN, "stop", True),
])  # fmt: skip
def test_check(reply, boxes, action, blocked):
    a, why = check(reply, boxes)
    assert a["action"] == action
    assert (why is not None) == blocked
    if action == "wait":
        assert a["seconds"] == 10.0


@pytest.mark.parametrize("words", [("破棄",), ("リタイア",), ("開始する",), ("課金",), ("有償",)])  # 画面级
def test_check_danger_words(words):
    boxes = [(f"データを{words[0]}しますか", 1.0, (100, 500, 600, 540)), ("いいえ", 1.0, (120, 760, 300, 800)),
             (f"{words[0]}", 1.0, (420, 760, 600, 800))]  # fmt: skip
    assert check({"action": "tap_box", "box": 2}, boxes)[0]["action"] == "stop"
    assert check({"action": "tap_box", "box": 1}, boxes)[0]["action"] == "stop"
    assert check({"action": "tap_blank"}, boxes)[0]["action"] == "stop"
    assert check({"action": "wait", "seconds": 3}, boxes)[0]["action"] == "wait"  # 等待 / 停机不受限


class _Fake:
    """可控的截图 / OCR / 点击：click 后把画面换成 after。"""

    def __init__(self, boxes, *, change=True):
        self.img, self.boxes, self.change = _img(), boxes, change
        self.clicks, self.sleeps = [], []

    def shoot(self):
        return self.img

    def ocr(self, img):
        return self.boxes

    def click(self, x, y):
        self.clicks.append((x, y))
        if self.change:
            self.img = _img(200)


def _rescuer(fake, replies, tmp_path=None, **kw):
    t = [1000.0]
    r = Rescuer(MockLLM(replies=list(replies)), ocr=fake.ocr, shoot=fake.shoot, click=fake.click, sleep=fake.sleeps.append,
                clock=lambda: t[0], out_dir=tmp_path, enabled=True, **kw)  # fmt: skip
    return r, t


@NEED_IMAGE
def test_tap_retry_and_archive(tmp_path):
    f = _Fake(COMM_ERROR)
    r, _ = _rescuer(f, [{"page": "通信エラー", "reason": "选リトライ", "action": "tap_box", "box": 3}], tmp_path)
    rec = r.tick(f.img, {"mode": "finals"})
    assert f.clicks == [(510, 780)]
    assert rec["changed"] and rec["page"] == "通信エラー" and not rec.get("blocked")
    d = json.loads((tmp_path / next(p.name for p in tmp_path.iterdir()) / "record.json").read_text(encoding="utf-8"))
    assert d["prompt"] == prompt_version("rescue.md") and d["boxes"][3][0] == "リトライ"
    assert "3: リトライ @ (510, 780)" in r.llm.calls[0][1]
    assert r.summary() == {"count": 1, "actions": {"tap_box": 1}, "blocked": 0, "pages": {"通信エラー": 1}}


@NEED_IMAGE
def test_blocked_purchase_no_click():
    f = _Fake(BUY)
    r, _ = _rescuer(f, [{"page": "回复确认", "reason": "回复体力", "action": "tap_box", "box": 3}])
    rec = r.tick(f.img, {})
    assert f.clicks == [] and rec["action"]["action"] == "stop" and "危险词" in rec["blocked"]


@NEED_IMAGE
def test_verify_box_before_tap():
    f = _Fake(PLAIN)
    r, _ = _rescuer(f, [{"action": "tap_box", "box": 1}])
    first = [True]

    def ocr(img):  # 第一次（给 LLM 看）有 OK；复核时 OK 不见了
        if first[0]:
            first[0] = False
            return PLAIN
        return PLAIN[:1]

    f.ocr = r.ocr = ocr
    rec = r.tick(f.img, {})
    assert f.clicks == [] and "复核" in rec["skipped"]
    assert "没点" in r.describe() and "复核" in r.describe()  # 停机说明不能读成已经点了


def test_screen_changed_while_thinking_no_tap():
    f = _Fake(PLAIN)
    r, _ = _rescuer(f, [{"action": "tap_box", "box": 1}])
    img = f.img
    f.img = _img(220)  # LLM 想的时候画面变了
    rec = r.tick(img, {})
    assert f.clicks == [] and rec["changed"] and "画面已变" in rec["skipped"] and rec["action"]["action"] == "none"
    assert "没有问过" in r.describe()  # 作废的是旧画面的回复，不算新画面问过


@NEED_IMAGE
def test_same_action_twice_stops():
    f = _Fake(PLAIN, change=False)
    r, t = _rescuer(f, [{"action": "tap_blank"}, {"action": "tap_blank"}])
    assert r.tick(f.img, {})["action"]["action"] == "tap_blank"
    t[0] += 10
    rec = r.tick(f.img, {})
    assert rec["action"]["action"] == "stop" and "同一动作" in rec["blocked"] and len(f.clicks) == 1


@NEED_IMAGE
def test_max_per_screen():
    f = _Fake(PLAIN, change=False)
    r, t = _rescuer(
        f,
        [
            {"action": "wait", "seconds": 2},
            {"action": "tap_blank"},
            {"action": "wait", "seconds": 3},
            {"action": "tap_blank"},
        ],
    )
    acts = []
    for _ in range(4):
        acts.append(r.tick(f.img, {})["action"]["action"])
        t[0] += 10
    assert acts == ["wait", "tap_blank", "wait", "stop"]
    assert len(r.llm.calls) == 3


@NEED_IMAGE
def test_new_screen_resets_count():
    f = _Fake(PLAIN, change=False)
    r, t = _rescuer(f, [{"action": "tap_blank"}] * 4)
    for v in (40, 120, 200, 40):
        f.img = _img(v)
        assert r.tick(f.img, {})["action"]["action"] == "tap_blank"
        t[0] += 10


@NEED_IMAGE
def test_window_limit():
    f = _Fake(PLAIN)
    r, t = _rescuer(f, [{"action": "tap_blank"}] * 20)
    acts = []
    for i in range(rescue.MAX_PER_WINDOW[0] + 1):
        f.img = _img(20 * i)
        acts.append(r.tick(f.img, {})["action"]["action"])
        t[0] += 10
    assert acts[-1] == "stop" and set(acts[:-1]) == {"tap_blank"}


@NEED_IMAGE
def test_llm_failure_is_not_giving_up():
    """12-08 筱泽広选拔：GIFT 页交 LLM，Codex 超时；调用失败被当成「LLM 说停」，这个画面记成放弃、再也不问，180 秒停机。
    调用失败不是 LLM 的判断：不放弃这个画面，隔 RESCUE_EVERY 再问，这次答上来了就照做。"""
    f = _Fake(PLAIN)
    r, t = _rescuer(f, [TimeoutError("timeout"), {"action": "tap_blank"}])
    rec = r.tick(f.img, {})
    assert rec["action"]["action"] != "stop" and "调用失败" in rec["blocked"] and f.clicks == []
    t[0] += rescue.RESCUE_EVERY
    assert r.due(100, img=f.img), "调用失败后同一画面还要再问"
    assert r.tick(f.img, {})["action"]["action"] == "tap_blank" and f.clicks


@NEED_IMAGE
def test_llm_failure_every_time_stops_at_screen_limit():
    """一直调用失败：同一画面照常按 MAX_PER_SCREEN 次放弃，不无限问下去。"""
    f = _Fake(PLAIN, change=False)
    r, t = _rescuer(f, [TimeoutError("timeout")] * (rescue.MAX_PER_SCREEN + 1))
    acts = []
    for _ in range(rescue.MAX_PER_SCREEN + 1):
        acts.append(r.tick(f.img, {})["action"]["action"])
        t[0] += rescue.RESCUE_EVERY
    assert acts[-1] == "stop" and "stop" not in acts[:-1] and f.clicks == []


@NEED_IMAGE
def test_describe_last_rescue_for_stop_message():
    """停机说明要带上兜底的结果：问了几次、最后一次怎样（调用失败 / LLM 说停 / 被拦截）。画面有进展后重新算。"""
    f = _Fake(PLAIN, change=False)
    r, t = _rescuer(f, [TimeoutError("timeout"), {"action": "stop", "reason": "看不懂"}])
    assert "没有问过" in r.describe()
    r.tick(f.img, {})
    t[0] += rescue.RESCUE_EVERY
    assert "1 次" in r.describe() and "调用失败" in r.describe() and "timeout" in r.describe()
    r.tick(f.img, {})
    assert "2 次" in r.describe() and "看不懂" in r.describe()
    r.progressed()
    assert "没有问过" in r.describe()


@NEED_IMAGE
def test_garbage_reply_is_not_giving_up():
    """回复读不出 JSON（空回复、截断、拒答）也不是 LLM 的判断：不点、不放弃画面，隔 RESCUE_EVERY 再问。"""
    f = _Fake(PLAIN, change=False)
    r, t = _rescuer(f, ["我觉得应该点 OK", {"action": "tap_blank"}])
    rec = r.tick(f.img, {})
    assert rec["action"]["action"] != "stop" and "读不出" in rec["blocked"] and f.clicks == []
    t[0] += rescue.RESCUE_EVERY
    assert r.due(100, img=f.img)
    assert r.tick(f.img, {})["action"]["action"] == "tap_blank" and f.clicks


@NEED_IMAGE
def test_due():
    f = _Fake(PLAIN)
    r, t = _rescuer(f, [{"action": "wait", "seconds": 1}])
    assert not r.due(5) and r.due(rescue.RESCUE_AFTER) and r.due(rescue.RESCUE_AFTER_DIALOG, dialog=True)
    r.tick(f.img, {})
    assert not r.due(100)  # 刚问过：隔 RESCUE_EVERY
    t[0] += rescue.RESCUE_EVERY
    assert r.due(100)
    r.enabled = False
    assert not r.due(100)


class _Box:
    def __init__(self, text, x1, y1, x2, y2):
        self.text = text
        self.rect = type(
            "R",
            (),
            {
                "x1": x1,
                "y1": y1,
                "x2": x2,
                "y2": y2,
                "center": type("C", (), {"x": (x1 + x2) / 2, "y": (y1 + y2) / 2})(),
            },
        )()


@pytest.mark.parametrize("button", ["除去する", "削除する", "タイトルへ", "H.I.F本戦へ"])
def test_target_danger_buttons(button):
    """删卡 / 回标题 / 开局按钮：目标框禁点（画面上有这些字但不点它们时不受影响）。"""
    boxes = [
        ("確認", 1.0, (260, 480, 460, 520)),
        ("キャンセル", 1.0, (120, 760, 300, 800)),
        (button, 1.0, (420, 760, 600, 800)),
    ]
    assert check({"action": "tap_box", "box": 2}, boxes)[0]["action"] == "stop"


@NEED_IMAGE
def test_tap_blank_prefers_upper_blank():
    effect_bar = [("好印象効果のスキルカード獲得時、ダンスが700以上の", 1.0, (201, 450, 634, 473))]
    from hiro.loop.advance import ALT_TAP

    assert check({"action": "tap_blank"}, effect_bar)[0]["xy"] == ALT_TAP
    near = effect_bar + [("お知らせ", 1.0, (300, 230, 420, 270))]
    assert check({"action": "tap_blank"}, near)[0]["xy"] == rescue.BLANK_TAP


@NEED_IMAGE
def test_animated_background_same_texts_not_voided():
    """第二十三局：获得演出背景一直闪，LLM 回复都被当成「画面已变」作废。像素变了但文字一半以上还在 = 同一画面，照常执行。"""
    boxes = [
        ("Da.公開レッスン", 1.0, (35, 41, 186, 63)),
        ("審査基準", 1.0, (549, 30, 631, 52)),
        ("好印象効果のスキルカード獲得時、ダンスが700以上の", 1.0, (201, 450, 634, 473)),
        ("（プロデュース中2回）", 1.0, (208, 528, 378, 547)),
    ]
    f = _Fake(boxes)
    r, _ = _rescuer(f, [{"page": "P 道具效果说明", "reason": "无按钮", "action": "tap_blank"}])
    img = f.img
    f.img = _img(90)  # 背景闪光：像素差很大
    rec = r.tick(img, {})
    from hiro.loop.advance import ALT_TAP

    assert not rec.get("skipped") and f.clicks == [ALT_TAP]


def test_exam_screen_never_tapped():
    """决策审 1.2：考试画面 (360,250) 附近没有文字框（c38 实测），LLM 答错成 tap_blank 也不能点到排名区；点框同样不点。"""
    exam = [
        ("残りターン", 1.0, (20, 100, 140, 130)),
        ("ビジュアル", 1.0, (500, 40, 600, 70)),
        ("SKIP", 1.0, (620, 900, 700, 940)),
    ]
    from hiro.loop.advance import alt_clear

    assert not alt_clear(exam)
    assert check({"action": "tap_blank"}, exam)[0]["action"] == "stop"
    assert check({"action": "tap_box", "box": 2}, exam)[0]["action"] == "stop"
    assert check({"action": "wait", "seconds": 2}, exam)[0]["action"] == "wait"


# 12-02 千奈 H.I.F：日程表覆盖层只有底部白色圆钮 ✕（图标，OCR 读不到字），LLM 只能点文字框，回了 stop，181 秒停机。
# tap_close：LLM 只选动作，程序点固定的 CLOSE_TAP；那里外扩一圈碰到文字框、✕ 附近有危险词、或那一小块不是浅色圆钮面就不点。
SCHEDULE = [("405", 1.0, (340, 195, 440, 235)), ("20日", 1.0, (110, 360, 210, 400)), ("16日", 1.0, (110, 995, 210, 1035)),
            ("スケジュール", 1.0, (70, 1090, 220, 1130)), ("育成目標", 1.0, (300, 1090, 420, 1130)), ("編成", 1.0, (540, 1090, 600, 1130))]  # fmt: skip


def _close_img(v=250):
    img = _img(60)
    img[1170:1220, 335:385] = v  # 浅色圆钮面
    return img


CLOSE = {"action": "tap_close"}


@pytest.mark.parametrize("reply, boxes, action, blocked", [
    (CLOSE, SCHEDULE, "tap_close", False),
    ({"action": "tap_close", "x": 650, "y": 120}, SCHEDULE, "tap_close", False),  # LLM 给的坐标不用，照点固定点
    (CLOSE, SCHEDULE + [("閉じる", 1.0, (300, 1175, 420, 1215))], "stop", True),  # 那里是文字按钮：该走 tap_box
    (CLOSE, SCHEDULE + [("とじる説明の長い帯", 1.0, (40, 1140, 680, 1170))], "stop", True),  # 框中心远、但框边离点击处不到 CLOSE_CLEAR
    (CLOSE, SCHEDULE + [("タイトルへ", 1.0, (380, 1240, 470, 1265))], "stop", True),  # ✕ 附近有危险词框
    (CLOSE, BUY, "stop", True),  # 危险画面不点
    (CLOSE, CHOICE, "stop", True),  # 选择页归决策层
    (CLOSE, [("残りターン", 1.0, (20, 40, 160, 70))], "stop", True),  # 考试画面
])  # fmt: skip
def test_check_tap_close(reply, boxes, action, blocked):
    a, why = check(reply, boxes)
    assert a["action"] == action and (why is not None) == blocked
    if action == "tap_close":
        assert a["xy"] == (360, 1195)


@NEED_IMAGE
def test_tap_close_on_icon_only_overlay():
    f = _Fake(SCHEDULE)
    f.img = _close_img()
    r, _ = _rescuer(f, [{"page": "日程表", "reason": "点底部 ✕ 关掉", "action": "tap_close"}])
    rec = r.tick(f.img, {})
    assert f.clicks == [(360, 1195)] and rec["changed"] and not rec.get("blocked")


@NEED_IMAGE
def test_tap_close_verifies_button_face():
    """复核时那一块不是浅色圆钮面（画面换了 / ✕ 不在那里）：不点。"""
    f = _Fake(SCHEDULE)
    f.img = _close_img(60)
    r, _ = _rescuer(f, [{"action": "tap_close"}])
    rec = r.tick(f.img, {})
    assert f.clicks == [] and "复核" in rec["skipped"]


@NEED_IMAGE
@pytest.mark.parametrize("extra", [
    [("タイトルへ", 1.0, (380, 1240, 470, 1265))],  # ✕ 附近冒出危险词
    [("閉じる", 1.0, (300, 1175, 420, 1215))],  # 那里成了文字按钮
    [("購入", 1.0, (300, 700, 420, 740))],  # 画面上有危险词
])  # fmt: skip
def test_tap_close_rechecks_fresh_frame(extra):
    """PR #381 审查：LLM 看的是旧帧，点之前新帧上文字大半相同、但 ✕ 附近 / 画面上多了不该点的东西：按新帧重查，不点。"""
    f = _Fake(SCHEDULE)
    f.img = _close_img()
    calls = [0]

    def ocr(img):
        calls[0] += 1
        return SCHEDULE if calls[0] == 1 else SCHEDULE + extra

    f.ocr = ocr
    r, _ = _rescuer(f, [{"action": "tap_close"}])
    rec = r.tick(f.img, {})
    assert f.clicks == [] and "复核" in rec["skipped"]


def test_check_failed_result_with_retry_never_tapped():
    """N250（12-06 Windows 第 30 张续打）：不合格结果页还有「再挑戦」，兜底 LLM 点了「次へ」= 替用户决定不再挑战。一律不点，停下。"""
    boxes = [("不合格", 1.0, (30, 120, 130, 160)), ("2nd 葛城リーリヤ 17,132Pt", 1.0, (60, 600, 600, 640)),
             ("再挑戦", 1.0, (60, 1110, 200, 1150)), ("次へ", 1.0, (330, 1110, 450, 1150))]  # fmt: skip
    for reply in (
        {"action": "tap_box", "box": 3},
        {"action": "tap_box", "box": 2},
        {"action": "tap_blank"},
        {"action": "tap_close"},
    ):
        a, why = check(reply, boxes)
        assert a["action"] == "stop" and "再挑戦" in why
    assert check({"action": "wait", "seconds": 3}, boxes)[0]["action"] == "wait"
    # 合格页（没有「不合格」）照旧可以点次へ
    ok = [("合格", 1.0, (30, 120, 130, 160)), ("次へ", 1.0, (330, 1110, 450, 1150))]
    assert check({"action": "tap_box", "box": 1}, ok)[0]["action"] == "tap_box"


@pytest.mark.parametrize("retry_text", ["再挑战", "再挑戰"])
def test_check_zh_failed_result_with_retry_never_tapped(retry_text):
    boxes = [
        ("不合格", 1.0, (30, 120, 130, 160)),
        ("2nd 葛城リーリヤ 17,132Pt", 1.0, (60, 600, 600, 640)),
        (retry_text, 1.0, (60, 1110, 200, 1150)),
        ("下一步", 1.0, (330, 1110, 450, 1150)),
    ]
    for reply in (
        {"action": "tap_box", "box": 3},
        {"action": "tap_box", "box": 2},
        {"action": "tap_blank"},
        {"action": "tap_close"},
    ):
        a, why = check(reply, boxes, locale="zh-CN")
        assert a["action"] == "stop" and "再挑戦" in why
    assert check({"action": "wait", "seconds": 3}, boxes, locale="zh-CN")[0]["action"] == "wait"


def test_check_failed_result_real_frame():
    import os
    from pathlib import Path

    from hiro.vision.ocr import ocr_boxes

    import cv2

    p = (
        Path(os.environ.get("HIRO_FIXTURES", Path(__file__).parent / "fixtures"))
        / "dialogs"
        / "nia-failed-result-retry-left-win-20261206.jpg"
    )
    if not p.exists():
        pytest.skip("需要实机截图 dialogs/nia-failed-result-retry-left-win-20261206.jpg")
    boxes = ocr_boxes(cv2.imread(str(p)))
    nxt = next(i for i, (t, _, _) in enumerate(boxes) if t.replace(" ", "") == "次へ")
    a, why = check({"action": "tap_box", "box": nxt}, boxes)
    assert a["action"] == "stop" and "再挑戦" in why
