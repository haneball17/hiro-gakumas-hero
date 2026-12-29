"""新主循环的 LLM 看图兜底（hiro.loop.rescue 接到 hiro.runtime）：11-23 Mac 初 REGULAR，「サポートイベント効果」只有 OK 的通知框
没有处理器，等到 180 秒停机；旧主循环有 LLM 兜底，换成 runtime 后没接上。全用假设备 / 假兜底，不调模型。"""

from hiro.loop.errors import ResumeBlocked
from hiro.runtime import DONE, STAY, PageHit, Runtime
from hiro.runtime.frame import Frame

import numpy as np
import pytest


class Clock:
    def __init__(self):
        self.now = 0.0

    def __call__(self):
        return self.now

    def sleep(self, s):
        self.now += s


class Dev:
    name = "fake"

    def __init__(self):
        self.taps = []

    def screenshot(self):
        return np.zeros((1280, 720, 3), np.uint8)

    def tap(self, x, y):
        self.taps.append((x, y))


class FakeRescuer:
    """due 到点就 begin（后台），下一拍 poll 回一条记录；action 由测试给。"""

    def __init__(self, action="tap_box"):
        self.action, self.pending, self.begun, self.progress = action, False, [], 0

    def due(self, stuck_s, *, dialog=False, img=None):
        return stuck_s >= (3 if dialog else 12)

    def begin(self, img, context, boxes=None):
        self.begun.append(context)
        self.pending = True

    def poll(self):
        self.pending = False
        return {"action": {"action": self.action}, "blocked": None}

    def progressed(self):
        self.progress += 1


def make(rescuer, handlers=None, page="DIALOG"):
    clock = Clock()
    rt = Runtime(Dev(), lambda img: PageHit(page, "template"), handlers=handlers or {}, clock=clock, sleep=clock.sleep,
                 idle_stop_s=180, rescuer=rescuer)  # fmt: skip
    n = {"i": 0}

    def shot():
        n["i"] += 1
        f = Frame(np.full((1280, 720, 3), n["i"] % 2 * 100, np.uint8), clock.now)  # 画面一直在变：只有「没有操作」会停
        f.__dict__.update(texts=[], has_dialog=False, dialog=None)
        return f

    rt.screen.shot = shot
    return rt, clock


def run(rt, clock, seconds, every=5):
    for _ in range(int(seconds / every)):
        rt.step()
        clock.now += every


@pytest.mark.parametrize("action", ["tap_box", "tap_close"])  # tap_close：12-02 日程表 ✕（漏了它会照样按空闲停机）
def test_unhandled_dialog_goes_to_llm_and_counts_as_acted(action):
    r = FakeRescuer(action)
    rt, clock = make(r)
    run(rt, clock, 400)  # 远超 180 秒：兜底一直有动作，不停机
    assert r.begun and r.begun[0]["page"] == "DIALOG"


def test_rescue_giving_up_still_stops_on_idle():
    rt, clock = make(FakeRescuer("stop"))
    with pytest.raises(ResumeBlocked, match="没有任何操作"):
        run(rt, clock, 400)


class DescribingRescuer(FakeRescuer):
    def describe(self):
        return "问了 1 次，最后一次调用失败（timeout）"


def test_idle_stop_message_says_what_rescue_did():
    """12-08 筱泽広选拔：停机说明写「这一页没有处理器、也没有可以点过去的地方」——画面上有礼物袋，是程序没认出来；
    真正卡住的原因（LLM 兜底超时）只在日志里。说明改成「程序认不出该点哪里」，并带上兜底的结果。"""
    rt, clock = make(DescribingRescuer("stop"))
    with pytest.raises(ResumeBlocked) as e:
        run(rt, clock, 400)
    msg = str(e.value)
    assert "没有可以点过去的地方" not in msg and "认不出该点哪里" in msg
    assert "LLM 兜底：问了 1 次，最后一次调用失败（timeout）" in msg


def test_idle_stop_message_without_rescue():
    clock = Clock()
    rt = Runtime(Dev(), lambda img: PageHit("GIFT", "template"), clock=clock, sleep=clock.sleep, idle_stop_s=180)
    rt.screen.shot = lambda: Frame(np.full((1280, 720, 3), int(clock.now) % 2 * 100, np.uint8), clock.now)
    with pytest.raises(ResumeBlocked) as e:
        run(rt, clock, 400)
    assert "LLM 兜底没开" in str(e.value)


def test_progress_resets_rescuer():
    r = FakeRescuer("tap_box")
    rt, clock = make(r, handlers={"home": lambda rt, f, hit: DONE}, page="home")
    run(rt, clock, 30)
    assert r.progress >= 1 and not r.begun  # 有处理器在干活：不问 LLM


def test_off_by_default_without_rescue_flag():
    clock = Clock()
    rt = Runtime(Dev(), lambda img: PageHit("DIALOG", "template"), clock=clock, sleep=clock.sleep)
    assert rt.rescuer is None
    _ = STAY


def test_rescue_flag_builds_real_rescuer_unless_env_off(monkeypatch):
    from hiro.loop import rescue

    clock = Clock()
    rt = Runtime(Dev(), lambda img: PageHit("DIALOG", "template"), clock=clock, sleep=clock.sleep, rescue=True)
    assert isinstance(rt.rescuer, rescue.Rescuer)
    monkeypatch.setattr(rescue, "LLM_UNKNOWN", False)  # HIRO_RESCUE_LLM=0
    rt2 = Runtime(Dev(), lambda img: PageHit("DIALOG", "template"), clock=clock, sleep=clock.sleep, rescue=True)
    assert rt2.rescuer is None


def test_frozen_unknown_screen_goes_to_llm_even_if_advance_keeps_tapping():
    """G0b 后半（11-26 03:44 偶像之路从 H.I.F 回忆编成页起跑）：认不出的画面上 advance 一直点空白（跳过场用），每点一下都算「有操作」，
    兜底的空闲计时永远到不了 12s，只能等 180s 停机。画面冻住（点了也不变）够久就交给 LLM 看。"""
    from hiro.runtime import UNKNOWN

    r = FakeRescuer("tap_box")
    clock = Clock()
    rt = Runtime(Dev(), lambda img: UNKNOWN, handlers={}, advance=lambda rt, f, hit: True, clock=clock, sleep=clock.sleep,
                 idle_stop_s=180, rescuer=r)  # fmt: skip

    def shot():
        f = Frame(np.full((1280, 720, 3), 50, np.uint8), clock.now)  # 点了也不变：冻住的画面
        f.__dict__.update(texts=[], has_dialog=False, dialog=None)
        return f

    rt.screen.shot = shot
    run(rt, clock, 30)
    assert r.begun, "冻住的认不出画面要交给 LLM 兜底"
    assert r.progress <= 1, "第一帧建立基准算一次进展；之后点空白、画面没变都不算"


def test_changing_unknown_screen_with_advance_does_not_bother_llm():
    """过场动画（画面一直在变）照旧由 advance 点过去，不找 LLM。"""
    from hiro.runtime import UNKNOWN

    r = FakeRescuer("tap_box")
    clock = Clock()
    rt = Runtime(Dev(), lambda img: UNKNOWN, handlers={}, advance=lambda rt, f, hit: True, clock=clock, sleep=clock.sleep,
                 idle_stop_s=180, rescuer=r)  # fmt: skip
    n = {"i": 0}

    def shot():
        n["i"] += 1
        f = Frame(np.full((1280, 720, 3), n["i"] % 2 * 100, np.uint8), clock.now)
        f.__dict__.update(texts=[], has_dialog=False, dialog=None)
        return f

    rt.screen.shot = shot
    run(rt, clock, 30)
    assert not r.begun


# ---- 12-01 Mac 【極光】リーリヤ：首次播 LIVE 前下载资源，快速判页认成 LOADING，「データダウンロード中」百分比在涨也交了 LLM，
# LLM 连着两次说等就判成「停」。百分比在涨就不交 LLM；不动才交。----


def _download_rt(rescuer, pcts):
    """LOADING 页，画面每拍读到下一个百分比（读完停在最后一个）。"""
    from types import SimpleNamespace as T

    rt, clock = make(rescuer, page="LOADING")
    seq = iter(pcts)
    last = {"p": pcts[0]}
    old = rt.screen.shot

    def shot():
        f = old()
        last["p"] = next(seq, last["p"])
        f.__dict__.update(texts=[T(text="データダウンロード中"), T(text=f"{last['p']}%")])
        return f

    rt.screen.shot = shot
    return rt, clock


def test_download_page_with_moving_percent_skips_llm():
    r = FakeRescuer("wait")
    rt, clock = _download_rt(r, [f"{p:.2f}" for p in range(1, 60, 2)])
    run(rt, clock, 120)
    assert r.begun == []


def test_download_page_stuck_percent_still_goes_to_llm():
    r = FakeRescuer("wait")
    rt, clock = _download_rt(r, ["16.46"])
    run(rt, clock, 60)
    assert r.begun and r.begun[0]["page"] == "LOADING"


def _static_download_rt(rescuer, pcts):
    """LOADING 页、画面完全不变（进度条那点变化到不了 SCREEN_DIFF），只有百分比的字在变。"""
    from types import SimpleNamespace as T

    rt, clock = make(rescuer, page="LOADING")
    seq = iter(pcts)
    last = {"p": pcts[0]}
    img = np.full((1280, 720, 3), 60, np.uint8)

    def shot():
        last["p"] = next(seq, last["p"])
        f = Frame(img.copy(), clock.now)
        f.__dict__.update(
            texts=[T(text="データダウンロード中"), T(text=f"{last['p']}%")], has_dialog=False, dialog=None
        )
        return f

    rt.screen.shot = shot
    return rt, clock


def test_long_download_on_loading_page_is_not_stopped_by_watchdog():
    """下载超过 STALL_S：画面不变，但百分比在涨，看门狗不停机（#293 review：原来 180 s 就「LOADING 页面和画面没变化」停机）。"""
    r = FakeRescuer("wait")
    rt, clock = _static_download_rt(r, [f"{p / 4:.2f}" for p in range(1, 400)])
    run(rt, clock, 600)
    assert r.begun == []


def test_stuck_download_on_loading_page_still_stops():
    rt, clock = _static_download_rt(FakeRescuer("wait"), ["16.46"])
    with pytest.raises(ResumeBlocked, match="没变化"):
        run(rt, clock, 600)


def test_loading_download_check_is_rate_limited(monkeypatch):
    """百分比卡住时，过了 LOADING_DL_CHECK_S 也不每帧都 OCR：之后隔 LOADING_DL_RECHECK_S 才再读（CodeRabbit #293）。"""
    import itertools

    from hiro.runtime import loop

    calls = []
    real = loop.download_percent

    def counted(f):
        calls.append(f.t)
        return real(f)

    monkeypatch.setattr(loop, "download_percent", counted)
    rt, clock = _static_download_rt(FakeRescuer("wait"), ["16.46"])
    rt.rescuer = None  # 只看看门狗这一侧
    with pytest.raises(ResumeBlocked):
        run(rt, clock, 600)
    gaps = [b - a for a, b in itertools.pairwise(calls)]
    assert calls and all(g >= loop.LOADING_DL_RECHECK_S for g in gaps)


def test_loading_download_progress_resets_comm_retry_and_ignores_decrease():
    """LOADING 页读到下载在涨：通信エラー 的连续リトライ 计数清掉（同 UNKNOWN 页）；百分比变小不算进展（CodeRabbit #293）。"""
    from types import SimpleNamespace as T

    rt, clock = make(FakeRescuer("wait"), page="LOADING")
    rt.rescuer = None
    img = np.full((1280, 720, 3), 60, np.uint8)
    seq = iter(["10.00"] * 20 + ["20.00"] * 20 + ["5.00"] * 100)

    def shot():
        f = Frame(img.copy(), clock.now)
        f.__dict__.update(
            texts=[T(text="データダウンロード中"), T(text=f"{next(seq, '5.00')}%")], has_dialog=False, dialog=None
        )
        return f

    rt.screen.shot = shot
    rt._comm_retry = (3, 0.0)
    rt._comm_unknown = (0.0, 0.0)
    run(rt, clock, 160)  # 10% → 20%：有进展
    assert rt._comm_retry is None and rt._comm_unknown is None
    with pytest.raises(ResumeBlocked):  # 之后掉到 5%：不算进展，照常停机
        run(rt, clock, 400)


def test_long_download_without_rescuer_not_stopped_by_idle_timer():
    """关了 LLM 兜底（rescuer=None）、idle_stop_s=180：LOADING 页百分比在涨，空闲计时也不停机（CodeRabbit #293）。"""
    rt, clock = _static_download_rt(FakeRescuer("wait"), [f"{p / 4:.2f}" for p in range(1, 400)])
    rt.rescuer = None
    run(rt, clock, 600)


def test_stuck_download_without_rescuer_still_stops():
    rt, clock = _static_download_rt(FakeRescuer("wait"), ["16.46"])
    rt.rescuer = None
    with pytest.raises(ResumeBlocked):
        run(rt, clock, 600)


def test_long_download_with_animated_screen_without_rescuer_not_stopped():
    """画面有动画（每帧都和基准差很多，看门狗基准一直重置）、关了 LLM 兜底：百分比在涨就不按空闲计时停机（CodeRabbit #293）。"""
    rt, clock = _download_rt(FakeRescuer("wait"), [f"{p / 4:.2f}" for p in range(1, 400)])
    rt.rescuer = None
    run(rt, clock, 600)


def test_download_with_occasional_unread_percent_skips_llm():
    """N159（12-02 Windows 第 11 张倉本千奈）：下载页每拍都认出「还在下」，但偶尔一帧 OCR 没读到百分比，那一拍就交了 LLM
    （20 s、129 s 各一次；冻结计时一直没清，LLM 第二次说「停」）。刚认出在下载的一小段时间里读不到百分比也不交 LLM。"""
    from types import SimpleNamespace as T

    r = FakeRescuer("wait")
    rt, clock = make(r, page="LOADING")
    img = np.full((1280, 720, 3), 60, np.uint8)
    n = {"i": 0}

    def shot():
        n["i"] += 1
        f = Frame(img.copy(), clock.now)
        texts = [T(text="データダウンロード中")]
        if n["i"] % 5:  # 每 5 帧有 1 帧读不到百分比
            texts.append(T(text=f"{n['i'] / 4:.2f}%"))
        f.__dict__.update(texts=texts, has_dialog=False, dialog=None)
        return f

    rt.screen.shot = shot
    run(rt, clock, 300, every=2)
    assert r.begun == []


def test_download_that_stops_moving_still_goes_to_llm_after_grace():
    """读到过在下、之后百分比再也读不到（换了画面 / 卡住）：过了宽限照常交 LLM。"""
    from types import SimpleNamespace as T

    r = FakeRescuer("wait")
    rt, clock = make(r, page="LOADING")
    img = np.full((1280, 720, 3), 60, np.uint8)
    n = {"i": 0}

    def shot():
        n["i"] += 1
        f = Frame(img.copy(), clock.now)
        texts = [T(text="データダウンロード中"), T(text=f"{n['i']:.2f}%")] if n["i"] <= 10 else []
        f.__dict__.update(texts=texts, has_dialog=False, dialog=None)
        return f

    rt.screen.shot = shot
    run(rt, clock, 100, every=2)  # 画面不变：180 s 看门狗会停，在那之前看
    assert r.begun


def test_device_gone_during_reread_propagates():
    """重截那几帧时设备没了（DeviceError 等停机类）：照常往外抛，不能当「没读到百分比」吞掉、再拿旧帧交 LLM（CodeRabbit #312）。"""
    from types import SimpleNamespace as T

    from hiro.devices.base import DeviceGone

    r = FakeRescuer("wait")
    rt, clock = make(r, page="LOADING")
    img = np.full((1280, 720, 3), 60, np.uint8)
    f = Frame(img.copy(), clock.now)
    f.__dict__.update(texts=[T(text="データダウンロード中")], has_dialog=False, dialog=None)

    def gone():
        raise DeviceGone("窗口没了")

    rt.screen.shot = gone
    with pytest.raises(DeviceGone):
        rt._download_moving(PageHit("LOADING", "template"), f)


def test_device_gone_in_rescue_reaches_the_loop():
    """兜底路径里抛出的停机类异常（设备没了）要传出主循环 step，不能被 _rescue 的兜底 except 吞掉（CodeRabbit #312）。"""
    from hiro.devices.base import DeviceGone

    r = FakeRescuer("wait")
    rt, clock = make(r, page="LOADING")

    def gone(hit, f):
        raise DeviceGone("窗口没了")

    rt._download_moving = gone
    with pytest.raises(DeviceGone):
        run(rt, clock, 120)


def test_no_reread_without_download_words():
    """画面上没有「ダウンロード中」：不是下载页，不多截图（多截一帧在 DMM 上可能抛 DeviceUnavailable 停掉整局，CodeRabbit #312）。"""
    from types import SimpleNamespace as T

    rt, clock = make(FakeRescuer("wait"), page="LOADING")
    f = Frame(np.full((1280, 720, 3), 60, np.uint8), clock.now)
    f.__dict__.update(texts=[T(text="NOW LOADING")], has_dialog=False, dialog=None)
    shots = []
    rt.screen.shot = lambda: shots.append(1)
    assert rt._download_moving(PageHit("LOADING", "template"), f) is False
    assert shots == []


def test_reread_progress_refreshes_unknown_timer():
    """重读确认还在下：「认不出」的停机计时也要重来，不然主循环帧一直漏读百分比时 STALL_S 照样停（CodeRabbit #312）。"""
    from types import SimpleNamespace as T

    from hiro.runtime import UNKNOWN

    rt, clock = make(FakeRescuer("wait"), page="UNKNOWN")
    clock.now = 500.0
    rt._unknown_since = 100.0
    f = Frame(np.full((1280, 720, 3), 60, np.uint8), clock.now)
    f.__dict__.update(texts=[T(text="データダウンロード中")], has_dialog=False, dialog=None)

    def shot():
        g = Frame(np.full((1280, 720, 3), 60, np.uint8), clock.now)
        g.__dict__.update(texts=[T(text="データダウンロード中"), T(text="42.00%")], has_dialog=False, dialog=None)
        return g

    rt.screen.shot = shot
    assert rt._download_moving(PageHit(UNKNOWN.name, "template"), f) is True
    assert rt._unknown_since == 500.0


def test_reread_when_download_words_have_spaces():
    """OCR 读成「データダウンロード 中」（带空格）、又漏读百分比：照样算下载页去重截（同 download_percent 去空格，CodeRabbit #312）。"""
    from types import SimpleNamespace as T

    rt, clock = make(FakeRescuer("wait"), page="LOADING")
    f = Frame(np.full((1280, 720, 3), 60, np.uint8), clock.now)
    f.__dict__.update(texts=[T(text="データダウンロード 中")], has_dialog=False, dialog=None)

    def shot():
        g = Frame(np.full((1280, 720, 3), 60, np.uint8), clock.now)
        g.__dict__.update(texts=[T(text="データダウンロード中"), T(text="42.00%")], has_dialog=False, dialog=None)
        return g

    rt.screen.shot = shot
    assert rt._download_moving(PageHit("LOADING", "template"), f) is True


def test_quiet_after_day_countdown_does_not_wake_llm(monkeypatch):
    """12-02 千奈 H.I.F：倒计时那几秒本来就没有操作（倒计时页不点），接着选行动页淡入认不出。
    静默期 advance 不连点、但算在等：空闲不累计，LLM 兜底不会在淡入时被叫起来点空白；过了静默期照常交 LLM。"""
    import hiro.loop.advance as adv
    from hiro.runtime import play, scenes

    monkeypatch.setattr(adv, "burst", lambda texts, **kw: 0)  # 连点也点不到东西
    for name in ("commu_skip", "first_run_settings", "next_goal_talk"):
        monkeypatch.setattr(scenes, name, lambda rt, f: False)
    r = FakeRescuer("tap_blank")
    rt, clock = make(r, page="unknown")
    rt.advance = play.advance
    rt._acted_at, rt._countdown_at = clock.now - 20, clock.now  # 已经 20 秒没操作（超过兜底的 12 秒）
    run(rt, clock, play.COUNTDOWN_QUIET_S - 1, every=1)
    assert r.begun == [] and rt.raw_device.taps == []
    run(rt, clock, 20, every=1)
    assert r.begun  # 过了静默期还认不出：照常交 LLM


@pytest.mark.parametrize(
    ("rescuer", "state"),
    [(None, "LLM 兜底没开"), (DescribingRescuer("stop"), "LLM 兜底：问了 1 次，最后一次调用失败（timeout）")],
)
def test_stall_stop_messages_mention_llm_rescue_state(rescuer, state):
    """#533 CodeRabbit：180 s 画面不变的停机原话也带上 LLM 兜底情况，放在「停机」后面（日志、明细里看得到）。
    N122：白话（任务列表里的原因）把这段拿掉，只说游戏画面多久没变、接下来怎么办。"""
    from hiro.cli.reason_text import plain

    clock = Clock()
    rt = Runtime(Dev(), lambda img: PageHit("DIALOG", "template"), clock=clock, sleep=clock.sleep,
                 idle_stop_s=100000, rescuer=rescuer)  # fmt: skip

    def shot():
        f = Frame(np.full((1280, 720, 3), 50, np.uint8), clock.now)  # 画面冻住：看门狗 180 秒停
        f.__dict__.update(texts=[], has_dialog=False, dialog=None)
        return f

    rt.screen.shot = shot
    with pytest.raises(ResumeBlocked) as e:
        run(rt, clock, 400)
    raw = str(e.value)
    assert raw == f"DIALOG 页面和画面 180s 没变化，停机（{state}）"
    assert plain(raw) == "游戏画面 3 分钟没有变化，任务已停下：看看游戏停在哪一页，处理好后可以接着打"
