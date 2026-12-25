"""「通信エラー」（第二十二局本战轮间 12:26 卡死 195s 停机）：有リトライ就点リトライ（不点タイトルへ；登录失效款例外，见文件末尾）；
只有「閉じる」（時間が経っているのでタイトルに戻します）就点閉じる、抛 CommErrorToTitle 走回首页续跑。"""

import contextlib
import importlib.util as _iu
import importlib.util as _kiu
from pathlib import Path
from pathlib import Path as _P

from hiro.loop import comm_error as ce
from hiro.loop.date_change import DateChanged

import cv2
import pytest

NEED_KAA = pytest.mark.skipif(
    _kiu.find_spec("kotonebot") is None or _kiu.find_spec("kaa") is None,
    reason='操作层：要装 KAA / kotonebot（pip install -e ".[play]"）',
)


def _real(*rel):
    """用实机截图的用例：截图放在 tests/fixtures/…（开源仓库不带，用自己的截图），识别层（hiro.vision.ocr）也要装。"""
    have = (
        all((_P(__file__).parent / "fixtures" / r).exists() for r in rel)
        and _iu.find_spec("hiro.vision.ocr") is not None
    )
    return pytest.mark.skipif(not have, reason="需要实机截图 tests/fixtures/" + ", ".join(rel) + " 和识别层")


FIX = Path(__file__).parent / "fixtures/comm_error"


def _boxes(*items):
    return [(t, 1.0, (x - 30, y - 12, x + 30, y + 12)) for t, (x, y) in items]


@_real("comm_error/m22-retry.png")
def test_real_frame_retry():
    from hiro.produce.ops import ocr_boxes

    e = ce.comm_error(ocr_boxes(cv2.imread(str(FIX / "m22-retry.png"))))
    assert e["kind"] == "retry" and abs(e["retry"][0] - 486) <= 40 and abs(e["retry"][1] - 1160) <= 15


def test_retry_never_taps_to_title():
    clicks = []
    b = _boxes(
        ("通信エラー", (140, 973)),
        ("通信中にエラーが発生しました", (228, 1055)),
        ("タイトルへ", (238, 1160)),
        ("リトライ", (486, 1160)),
    )
    assert ce.handle(b, lambda x, y: clicks.append((x, y)), sleep=lambda s: None) == "retry"
    assert clicks == [(486, 1160)]


def test_forced_title_closes_and_raises():
    clicks = []
    b = _boxes(
        ("通信工ラー", (140, 973)), ("時間が経っているのでタイトルに戻します", (300, 1055)), ("閉じる", (360, 1160))
    )
    with pytest.raises(ce.CommErrorToTitle) as ex:
        ce.handle(b, lambda x, y: clicks.append((x, y)), sleep=lambda s: None)
    assert clicks == [(360, 1160)] and isinstance(ex.value, DateChanged)  # run_hif 按日期切换同一条路回首页续跑


def test_not_comm_error():
    assert ce.comm_error(_boxes(("体力回復確認", (150, 640)), ("キャンセル", (220, 1160)))) is None


def test_e209_retry_hits_button_not_hint_sentence():
    """11-19：E209「アセット取得に失敗」的说明句含「リトライ」、排在按钮上面；原来点的是说明句 (299,1019)，10 次都没重试。
    按钮 OCR 读成「くリトライ」也要认。"""
    from hiro.loop.comm_error import comm_error

    boxes = [("通信エラー", 1, (60, 885, 220, 920)), ("アセット取得に失敗", 1, (60, 965, 280, 1000)),
             ("通信環境の良い場所でリトライしてください", 1, (60, 1002, 540, 1036)), ("(E209)", 1, (60, 1040, 140, 1072)),
             ("X タイトルへ", 1, (130, 1145, 295, 1178)), ("くリトライ", 1, (410, 1145, 546, 1178))]  # fmt: skip
    got = comm_error(boxes)
    assert got["kind"] == "retry" and got["retry"] == (478, 1161)


# E209 弹窗右边「リトライ」按钮（两张实机帧都是 720x1280，看图量的范围、两端圆角往里收了一点；左边「タイトルへ」在 x < 350）。
# 原来比 OCR 框中心 475±30：那是 Apple Vision 的框（含左边对勾），SIMD 只框文字、中心约 522，点的仍是同一个按钮
RETRY_BUTTON = (394, 1128, 606, 1190)


def _on_retry(pt) -> bool:
    x1, y1, x2, y2 = RETRY_BUTTON
    return x1 <= pt[0] <= x2 and y1 <= pt[1] <= y2


@pytest.mark.fixtures
def test_e209_on_orange_loading_screen_is_a_dialog():
    """11-19：资源下载的加载画面整片橙黄，E209 弹窗的标题条和背景连成一片，has_dialog=False，中断层没点リトライ，180 s 停机。"""
    import os
    from pathlib import Path

    from hiro.loop.comm_error import comm_error
    from hiro.runtime.frame import Frame

    import cv2

    path = (
        Path(os.environ.get("HIRO_FIXTURES", Path(__file__).parent / "fixtures")) / "pages" / "comm-e209-on-loading.png"
    )
    if not path.exists():
        pytest.skip("需要实机截图 pages/comm-e209-on-loading.png")
    f = Frame(cv2.imread(str(path)), 0)
    assert f.has_dialog and (f.dialog or {}).get("kind") == "comm_error"
    e = comm_error(f.boxes)
    assert e["kind"] == "retry" and _on_retry(e["retry"]), e


@pytest.mark.fixtures
def test_e209_on_loading_with_orange_bottom_still_retries():
    """11-20 LOADING 页：按钮下方的橙色底被当成最下面的「标题条」，弹窗 kind 读成别的，中断层不点リトライ、180 s 停机。
    现在核对「通信エラー」字样本身在标题条上（橙色行 + 下方白色正文框），照样只点リトライ。"""
    import os
    from pathlib import Path
    from types import SimpleNamespace

    from hiro.runtime import interrupts
    from hiro.runtime.frame import Frame

    import cv2

    path = (
        Path(os.environ.get("HIRO_FIXTURES", Path(__file__).parent / "fixtures"))
        / "pages"
        / "comm-e209-on-loading-move.png"
    )
    if not path.exists():
        pytest.skip("需要实机截图 pages/comm-e209-on-loading-move.png")
    img = cv2.imread(str(path))
    taps = []
    rt = SimpleNamespace(screen=SimpleNamespace(shot=lambda: Frame(img, 0)), device=SimpleNamespace(tap=lambda x, y: taps.append((x, y))),
                         sleep=lambda s: None, clock=lambda: 0.0)  # fmt: skip
    assert interrupts.comm(Frame(img, 0), rt) == "通信エラー：retry"
    assert len(taps) == 1 and _on_retry(taps[0]), taps


def test_retry_question_taps_hai():
    """11-28 DMM：「通信エラー / リトライしますか? (FBR_ERR_IDLE_TIMEOUT)」，按钮「キャンセル」「はい」。原来把问句当按钮点了 10 次、停机。"""
    from hiro.loop.comm_error import comm_error

    boxes = [("通信エラー", 0.99, (60, 920, 220, 960)), ("リトライしますか?", 0.99, (60, 1000, 260, 1035)),
             ("(FBR_ERR_IDLE_TIMEOUT)", 0.99, (60, 1040, 400, 1070)), ("キャンセル", 0.99, (170, 1140, 310, 1180)),
             ("はい", 0.99, (495, 1140, 550, 1176))]  # fmt: skip
    e = comm_error(boxes)
    assert e["kind"] == "retry" and e["retry"] == (522, 1158)


# 登录失效款（12-05 rc013、12-08 Mac 偶像之路实机）：只有居中一个「タイトルへ」。12-13 维护者批准：两帧核对后点一次、停机，不重新登录
_EXPIRED = (
    ("通信エラー", (140, 940)),
    ("別の端末でログインされたか、アクセストークンの有効", (360, 1020)),
    ("期限が切れたため、タイトルへ戻ります。", (300, 1060)),
)


def _expired(button=(360, 1160), *extra):
    return _boxes(*_EXPIRED, ("タイトルへ", button), *extra)


def test_session_expired_taps_title_once_after_recheck():
    """本项目安全红线：登录失效款绝不点击「タイトルへ」，直接停机。"""
    from hiro.loop.errors import ResumeBlocked

    clicks = []
    b = _expired()
    assert ce.comm_error(b)["kind"] == "session_expired"
    with pytest.raises(ResumeBlocked, match="没有自动重新登录"):
        ce.handle(b, lambda x, y: clicks.append((x, y)), sleep=lambda s: None, recheck=lambda: _expired((364, 1158)))
    assert clicks == []


def test_session_expired_without_recheck_or_moved_does_not_tap():
    """本项目安全红线：无 recheck 或位置偏移时同样绝不点击「タイトルへ」，直接停机。"""
    from hiro.loop.errors import ResumeBlocked

    clicks = []
    tap = lambda x, y: clicks.append((x, y))  # noqa: E731
    with pytest.raises(ResumeBlocked, match="未点击「タイトルへ」"):
        ce.handle(_expired(), tap, sleep=lambda s: None)
    with pytest.raises(ResumeBlocked, match="未点击「タイトルへ」"):
        ce.handle(_expired(), tap, sleep=lambda s: None, recheck=lambda: _expired((360, 1100)))
    with pytest.raises(ResumeBlocked, match="未点击「タイトルへ」"):
        ce.handle(_expired(), tap, sleep=lambda s: None, recheck=list)
    assert clicks == []


@pytest.mark.parametrize(
    "boxes",
    [
        # 按钮不居中（两按钮款里的左边那个）
        _boxes(*_EXPIRED, ("タイトルへ", (238, 1160))),
        # 同一行还有别的按钮
        _boxes(*_EXPIRED, ("タイトルへ", (360, 1160)), ("キャンセル", (560, 1160))),
        # 正文不是登录失效那句
        _boxes(
            ("通信エラー", (140, 940)), ("サーバーとの通信に失敗しました。", (360, 1030)), ("タイトルへ", (360, 1160))
        ),
        # 正文多出一大段别的内容
        _boxes(
            *_EXPIRED,
            (
                "データの引き継ぎを行ってください。アプリを再起動してもゲームを開始できない場合はお問い合わせください",
                (360, 1100),
            ),
            ("タイトルへ", (360, 1160)),
        ),
    ],
)
def test_not_session_expired_never_taps_title(boxes):
    from hiro.loop.errors import ResumeBlocked

    clicks = []
    assert ce.comm_error(boxes)["kind"] != "session_expired"
    with contextlib.suppress(ResumeBlocked):
        ce.handle(boxes, lambda x, y: clicks.append((x, y)), sleep=lambda s: None, recheck=lambda: boxes)
    assert clicks == []


def test_manual_title_stops_without_tapping():
    from hiro.loop.errors import ResumeBlocked

    clicks = []
    b = _boxes(
        ("通信エラー", (140, 940)), ("サーバーとの通信に失敗しました。", (360, 1030)), ("タイトルへ", (360, 1160))
    )
    assert ce.comm_error(b)["kind"] == "manual_title"
    with pytest.raises(ResumeBlocked, match="认不出是哪一种，没有点"):
        ce.handle(b, lambda x, y: clicks.append((x, y)), sleep=lambda s: None, recheck=lambda: b)
    assert clicks == []


def test_ocr_variants_of_expired_body_still_match():
    """OCR 把「タ」读成「夕」、「へ」读成「ヘ」，按钮带上 ✕ 图标：照样认成登录失效款。"""
    b = _boxes(
        ("通信工ラー", (140, 940)),
        ("別の端末でログインされたか、アクセストークンの有効", (360, 1020)),
        ("期限が切れたため、夕イトルヘ戻ります。", (300, 1060)),
        ("Xタイトルヘ", (360, 1160)),
    )
    assert ce.comm_error(b)["kind"] == "session_expired"
