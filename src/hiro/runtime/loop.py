"""新主循环的骨架（去 KAA 设计稿 §3.1、§3.3、§3.4）：暂停检查点、wait_until、页面处理器注册表、Runner。不 import KAA / kotonebot。

每一拍：暂停检查点 → 截图 → 中断层 → classify（纯函数，判页不点）→ Session 观测 → 页面处理器；没有处理器的页交给 advance。
处理器返回 done / stay / stop(原因)；stop 和停机类异常（ResumeBlocked 及其子类）一样，Runner 抛出去由调用方（run_hif）停机。
等待一律走 wait_until：每拍都过暂停检查点和中断层，都带超时，不会死等。计时用 pause_flag.active_clock（录屏暂停期间不走）。
"""

from __future__ import annotations

import logging
import threading
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from typing import Any, Protocol

from hiro import outcome
from hiro.loop import pause_flag
from hiro.loop.errors import DriveTimeoutError, HandBack, ResumeBlocked
from hiro.progress import report as report_progress
from hiro.runtime import interrupts as _interrupts
from hiro.runtime.frame import Frame, Screen
from hiro.runtime.guard import GuardedDevice
from hiro.vision.classify import UNKNOWN, PageHit

import numpy as np

logger = logging.getLogger(__name__)


_PASS: list = []


class TakeoverInterrupted(Exception):
    pass


def _pass_through() -> tuple[type[BaseException], ...]:
    """总兜底不接的异常：停机类、日切换 / 通信错误回标题（run_hif 回首页续跑）、设备没了、日常单项超时（Deadline 用异常打断）、
    执行层交回主循环（HandBack：drive / wait_until 里的步骤、中断层不接，一直传到 step 再处理）。
    第一次用到时才 import（hiro.daily 反过来要 import 主循环）。"""
    if not _PASS:
        from hiro.daily.common import TaskTimeout
        from hiro.devices.base import DeviceError
        from hiro.loop.date_change import DateChanged

        _PASS.extend((ResumeBlocked, DateChanged, DeviceError, TaskTimeout, HandBack, TakeoverInterrupted))
    return tuple(_PASS)


def _is_recoverable_geometry_change(e: BaseException) -> bool:
    """横竖屏切换 / 客户区尺寸变化抛出的瞬态 GeometryChangedError 可在下一拍重抓恢复；窗口最小化仍立即透传。"""
    from hiro.devices.gaku_autotools import GeometryChangedError

    if not isinstance(e, GeometryChangedError):
        return False
    details = getattr(e, "details", None) or {}
    return details.get("kind") != "window_minimized"


def _is_pass_through(e: BaseException) -> bool:
    return isinstance(e, _pass_through()) and not _is_recoverable_geometry_change(e)


TICK = 0.3  # wait_until 两拍之间至少隔这么久
UNKNOWN_ALERT_S = 30.0  # 认不出的画面连续这么久起报警
INTERRUPT_EXTRA = 3.0  # drive / wait_until：处理中断（设置弹窗等）花的时间不算超时，最多顺延 timeout 的这么多倍
# （DMM own 本战开局 11-14：三个设置弹窗各约 6 秒，把「本战第 1 步点次へ」的 20 秒用完，最后一个弹窗处理完当拍就超时停机）
ERROR_LIMIT = (
    10  # 识别 / 中断 / 处理器抛的普通异常：接住、记 trace、这一拍按认不出处理；同一处同一异常连续这么多次才停机
)
# （用户 11-15 测稳定性：一处识别异常不能让整局退出，Mac h8 read_dialog 空图那次 exit 1）
LIVE_MAX_S = 600.0  # LIVE 演出（含黑屏切全屏）最多不受看门狗管这么久；一直黑 / 横着超过这个就照常停机
# drive：读取画面（NOW LOADING 花纹底）的时间不算这一段的超时，最多顺延这么久（12-09 Windows 第 66 张 H.I.F 选拔：选完租借卡
# 回编成页读取了 25 秒以上，「第 2 步点次へ」的 20 秒全花在 NOW LOADING 上，一下都没点就停机）
LOADING_STEP_MAX_S = 120.0
# 读取画面整屏偏白（实机 248）；全黑帧也满足 classify.loading 的「上方只剩 ≤2 种颜色」，不算读取
LOADING_BRIGHT_MIN = 200
INTERRUPT_FRAME_GAP_S = 60.0  # 同一句中断说明这么久内只存一帧
STALL_S = 180.0  # 页面没变、画面也没变（缩略图差 < repeat_guard.SCREEN_DIFF）这么久就停机；认不出的画面同样适用
# 进程 / 系统被卡住（N225）：空闲 / 冻结 / 认不出 / LOADING 计时从恢复时重算。两拍之间的间隔从 tick() 开头（截图前、暂停检查点前）
# 量到上一拍结束，所以 DMM 截图重试里的慢截图（最坏约 140 s）、录屏暂停等待都不算被卡住；拍内的截图 + 中断层、classify 各自单独计时，
# 不到下面的阈值不算。处理器不计：有的处理器本来就在里面等很久再返回 stay（反复这样时每次重算会让看门狗永远不触发），卡在处理器里的冻结不覆盖。
STEP_GAP_S = 120.0  # 两拍之间隔这么久（比截图等游戏窗口恢复的 60 秒还长）= 被卡住；classify 同用这个阈值
SHOT_STALL_S = 300.0  # 拍内截图 + 中断层这一段这么久才算被卡住（高于 DMM 慢截图最坏约 140 s）
# 执行层看门狗（12-04 千奈选拔①：考试循环里一个没有上限的内层循环空转 13 分钟、没有日志；主循环的看门狗只在每拍查，管不到处理器里面）：
# 处理器连续这么久没有进展（会话没观测到新局面）就在检查点打断它，交回主循环重新判页。考试每出一张牌都会观测到新局面；
# 等人（pause_flag.hold）、录屏暂停不计时（active_clock）；drive 里的横屏 LIVE 算进展
EXEC_STALL_S = 300.0
EXEC_STALL_LIMIT = 3  # 本局第几次打断就停机（一直卡住）
# 两个检查点之间隔这么久 = 进程 / 系统被卡住（N225，12-04 卡了 20 分钟），那段不算没进展。比单次长调用（Codex 最长约 240s、
# DMM 慢截图约 140s）都长：每轮都含一次长调用的循环照样会被看门狗管到
EXEC_GAP_S = 300.0
LOADING_DL_CHECK_S = 60.0  # 在 LOADING 页待了这么久才开始读下载百分比（N145，#293 review）
LOADING_DL_RECHECK_S = 20.0  # 之后隔这么久才再读（百分比不动 / 读不到时别每帧整帧 OCR，CodeRabbit #293）
DL_REREAD = 2  # 要交 LLM 的那一拍读不到下载百分比时，重截几帧再读（N159）


DOWNLOAD_WORDS = ("ダウンロード中",)


def download_percent(f) -> float | None:
    """资源下载页的进度百分比（「データダウンロード中」旁的「27.27%」）；不是下载页返回 None。"""
    import re

    texts = [t.text.replace(" ", "") for t in f.texts]
    if not any(w in t for t in texts for w in DOWNLOAD_WORDS):
        return None
    for t in texts:
        m = re.fullmatch(r"(\d{1,3}(?:\.\d+)?)%", t)
        if m and float(m.group(1)) <= 100:
            return float(m.group(1))
    return None


class _Flow:
    """检查点直接核对暂停旗标，开局尚未进入 run 时也能暂停。"""

    def __init__(self) -> None:
        self._go = threading.Event()
        self._go.set()
        self.watcher = pause_flag.Watcher(self)

    def request_pause(self) -> None:
        self._go.clear()

    def request_resume(self) -> None:
        self._go.set()

    def wait(self) -> bool:
        if pause_flag.ENABLED:
            self.watcher.tick()
        ready = (
            pause_flag.FLAG.with_suffix(".flag.ready") if not self._go.is_set() and pause_flag.FLAG.exists() else None
        )
        manual = None
        if ready is not None:
            manual = pause_flag.FLAG.with_suffix(".flag.manual")
            manual.unlink(missing_ok=True)
            ready.touch()
            logger.info("已暂停：自动操作已停到检查点")
        try:
            if pause_flag.ENABLED:
                while not self._go.wait(pause_flag.POLL):
                    self.watcher.tick()
            else:
                self._go.wait()
        finally:
            if ready is not None:
                ready.unlink(missing_ok=True)
        if manual is not None and manual.exists():
            manual.unlink(missing_ok=True)
            return True
        return False


@dataclass(frozen=True)
class Outcome:
    kind: str  # done（已离开本页）/ stay（还在本页，下一拍再来）/ stop（停机）/ end（这一局打完了，run 正常结束）
    reason: str = ""


DONE, STAY = Outcome("done"), Outcome("stay")


def stop(reason: str) -> Outcome:
    return Outcome("stop", reason)


Handler = Callable[["Runtime", Frame, PageHit], Outcome]


class _Rescuer(Protocol):
    """hiro.loop.rescue.Rescuer 里主循环用到的部分（测试可以换成假的）。"""

    @property
    def pending(self) -> bool: ...

    def due(self, stuck_s: float, *, dialog: bool = False, img=None) -> bool: ...

    def begin(self, img, context: dict, boxes=None) -> dict | None: ...

    def poll(self) -> dict | None: ...

    def progressed(self) -> None: ...


class ExecStalled(HandBack):
    """处理器 EXEC_STALL_S 秒没有进展：Runtime.checkpoint 抛，打断处理器里的执行层循环。"""


def _loading_beat(f) -> bool:
    """这一拍是读取画面（右下 NOW LOADING、整屏浅色花纹底）：classify.loading（上方 35% 二值化后只剩 ≤2 种颜色，同 KAA）且整屏偏白。
    私有样例 888 张竖屏帧只命中 3 张，都是读取 / 下载页（12-09 核对）。"""
    img = getattr(f, "img", None)
    if not isinstance(img, np.ndarray) or img.ndim != 3 or img.size == 0:
        return False
    from hiro.vision.classify import loading

    return float(img.mean()) > LOADING_BRIGHT_MIN and loading(img)


@dataclass
class Runtime:
    """一局的运行环境。device 是原始设备（hiro.devices），对外给的 self.device 是带拦截的。"""

    raw_device: object
    classify: Callable[[object], PageHit]  # img → PageHit，纯函数（hiro.vision.classify.classify）
    handlers: dict[str, Handler] = field(default_factory=dict)
    advance: Callable[[Runtime, Frame, PageHit], bool] = lambda rt, f, hit: (
        False
    )  # 没有处理器的页：安全推进，点了返回 True
    session: Any = None  # hiro.loop.session.Session；有就每拍观测
    interrupts: tuple = _interrupts.DEFAULT
    clock: Callable[[], float] = pause_flag.active_clock
    sleep: Callable[[float], None] = time.sleep
    flow: _Flow = field(default_factory=_Flow)
    idle_stop_s: float | None = (
        None  # 这么久没有任何操作（处理器没做事、advance 没点、中断没处理）就写日志停机；None = 不管
    )
    landscape: Any = (
        None  # hiro.loop.landscape.LandscapeGuard：横屏 LIVE 黑屏切全屏（只 MaaTools 上 active）+ in_live 判断
    )
    dialog_words: tuple[
        str, ...
    ] = ()  # 模式自带的弹窗危险词（GuardedDevice 第 3 条；偶像之路用 hiro.runtime.tower.DIALOG_WORDS）
    rescue: bool = False  # 没有处理器的页长时间没操作时交 LLM 看图（hiro.loop.rescue）；各模式按 --no-llm 传，HIRO_RESCUE_LLM=0 也关
    rescuer: _Rescuer | None = None  # 测试注入；None 且 rescue 开着时按本局的截图 / OCR / 带拦截的点击建一个
    exec_stall_s: float | None = EXEC_STALL_S  # 执行层看门狗（见 EXEC_STALL_S）；None = 不管
    _step_depth: int = field(default=0, init=False)
    handoff: Any = None  # GakuAutoTools 人工接管控制器（hiro.devices.unity_menu.HandoffController）
    menu_navigator: Any = None  # GakuAutoTools Unity 菜单导航器（按设备类型懒初始化）
    locale: str | None = None

    def __post_init__(self) -> None:
        self._progress_page = ""
        from hiro.devices.dmm_locale import resolve_dmm_locale

        eff_locale = resolve_dmm_locale(self.locale) if self.locale is not None else None
        if eff_locale == "zh-CN":
            import os

            local_root = (os.environ.get("HIRO_LOCALIFY_ROOT") or "").strip()
            if local_root:
                from hiro.vision.localify_dict import configure_hosted_dictionary

                configure_hosted_dictionary(local_root, locale=eff_locale)
        self.screen = Screen(self.raw_device, self.clock, locale=eff_locale)
        self.device = GuardedDevice(self.raw_device, self.screen, self.dialog_words, locale=eff_locale)
        self._exec: list | None = None
        self._handbacks: dict[str, int] = {}
        self.flow.watcher.session = self.session
        from hiro.devices import is_gaku_autotools_device

        if is_gaku_autotools_device(self.raw_device):
            from hiro.devices.unity_menu import HandoffController, navigator_for_runtime

            if self.handoff is None:
                self.handoff = HandoffController()
            if self.menu_navigator is None:
                self.menu_navigator = navigator_for_runtime(self)
        self._unknown_since: float | None = None
        self._download_pct: float | None = None  # 资源下载页上次读到的百分比
        self._rescue_download_pct: float | None = None  # 资源下载页上次要交 LLM 时读到的百分比（_download_moving）
        # LOADING 页上次读下载百分比的时刻（_loading_download_moved 限频）、连续停在 LOADING 页的起始时刻
        self._loading_dl_checked: float | None = None
        self._loading_since: float | None = None
        self._base: tuple[str, object, float] | None = None  # 进展看门狗的基准：(页面, 缩略图, 时刻)
        self._live_since: float | None = None
        self._acted_at: float | None = None  # 最近一次有操作（处理器 DONE / advance 点了 / 中断处理）的时刻
        self._idle_warned = False  # 进入 LIVE 演出（横屏 / 黑屏 / 全屏）的时刻：这期间看门狗不按「没变化 / 认不出」停机
        self._err: tuple[str, int] | None = None  # 上一个接住的异常（签名, 连续次数）
        self._step_end: float | None = None  # 上一拍主循环结束的时刻（N225：判两拍之间是不是被卡住了）
        self._tick_t0: float = 0.0  # 最近一次 tick() 开头（截图前、检查点前）的时刻
        self._shot_t0: float = 0.0  # 最近一次 tick() 里过完检查点、开始截图的时刻
        if self.rescuer is None and self.rescue:
            self.rescuer = _make_rescuer(self)

    def begin_handoff(self, reason: str = "manual_handoff") -> None:
        """进入人工接管：暂停主循环流控，并在 GakuAutoTools 控制器上保留操作权、禁止自动输入。"""
        self.flow.request_pause()
        if self.handoff is not None:
            session_key = getattr(self.raw_device, "session_key", "")
            self.handoff.begin(session_key=session_key, reason=reason)

    def end_handoff(self) -> None:
        """结束人工接管：按当前会话归属核对交回，标记需要从当前画面重新定位，并恢复主循环流控。"""
        if self.handoff is not None:
            session_key = getattr(self.raw_device, "session_key", "")
            self.handoff.resume(current_session_key=session_key)
        self.flow.request_resume()

    # ---------------------------------------------------------------- 等待
    @contextmanager
    def step_scope(self) -> Iterator[None]:
        self._step_depth += 1
        try:
            yield
        finally:
            self._step_depth -= 1

    def checkpoint(self) -> None:
        """暂停检查点：录屏暂停旗标在（pause_flag.Watcher 置的）就等到恢复；处理器里的执行层没有进展太久就打断（_check_exec）。
        执行层的 sleep / Loop 每拍都经过这里（hiro.devices.active._tick），主循环的 tick 也是。"""
        if self.flow.wait() and self._step_depth > 0:
            raise TakeoverInterrupted()
        self._check_exec()

    def _progress_mark(self) -> object:
        """会话的进展时刻（Session.observe 观测到新局面时变：guard.progress_t）；没有会话时 None。"""
        return getattr(getattr(self.session, "guard", None), "progress_t", None)

    def exec_progress(self) -> None:
        """处理器里有进展（会话之外的，例如 drive 里的横屏 LIVE）：执行层看门狗重新计时。"""
        if self._exec is not None:
            self._exec[1] = self.clock()

    def _check_exec(self) -> None:
        """执行层看门狗：处理器连续 exec_stall_s 秒没有进展就抛 ExecStalled（一直卡住时每个检查点都抛，中途被吞掉也还会再抛）。"""
        ex = self._exec
        if ex is None or not self.exec_stall_s:
            return
        now, mark = self.clock(), self._progress_mark()
        last, ex[3] = ex[3], now
        if mark != ex[2] or now - last >= EXEC_GAP_S:
            # 有进展；或者两个检查点之间隔了 EXEC_GAP_S 以上（进程 / 系统被卡住，N225）：那段时间处理器没在空转，从现在重新计时
            ex[1], ex[2] = now, mark
            return
        if now - ex[1] >= self.exec_stall_s:
            raise ExecStalled(
                f"{ex[0]} 页的处理器 {self.exec_stall_s:.0f}s 没有进展（局面没变），打断它、交回主循环重新判页",
                kind="exec_stall",
                limit=EXEC_STALL_LIMIT,
            )

    def tick(self) -> tuple[Frame, str | None]:
        """一拍：检查点 → 截图 → 中断层。返回 (帧, 中断说明或 None)。"""
        self._tick_t0 = self.clock()  # 这一拍开头（N225：量拍间隔用，不含检查点等待和截图）
        self.checkpoint()
        self._shot_t0 = self.clock()
        f = self.screen.shot()
        try:
            done = _interrupts.check(f, self, self.interrupts)
        except Exception as e:  # noqa: BLE001  中断层的识别异常：记下来，这一拍当「处理过」（不拿这一帧做判断），下一拍重截
            if _is_pass_through(e):
                raise
            self.absorb(e, "中断层", f)
            done = f"中断层异常（{type(e).__name__}）"
        self._log_interrupt(done, f)
        return f, done

    def _log_interrupt(self, done: str | None, f: Frame) -> None:
        """中断日志：同一句连续出现只记第一拍，换了 / 没了再记一句结束（成就提示条等每拍都会命中，11-17 一次记了 7 行）。
        第一拍存一帧进 trace（同一句 INTERRUPT_FRAME_GAP_S 内不重复存；11-17 通信エラー 点了 162 次リトライ，一帧都没有）。"""
        t = f.t
        last = getattr(self, "_int_log", None)  # (说明, 起始时刻, 拍数)
        if last is not None and done == last[0]:
            self._int_log = (last[0], last[1], last[2] + 1)
            return
        if last is not None and last[2] > 1:
            logger.info("中断结束：%s（连续 %d 拍，%.1fs）", last[0], last[2], t - last[1])
        self._int_log = (done, t, 1) if done is not None else None
        if done is None:
            return
        logger.info("中断：%s", done)
        saved = self.__dict__.setdefault("_int_saved", {})
        if self.session is not None and t - saved.get(done, -1e9) >= INTERRUPT_FRAME_GAP_S:
            saved[done] = t
            try:
                shot = self.session.trace.save_frame(self.session.trace.next_seq(), f.img)
                self.session.note(f"中断：{done}（帧 {shot}）")
            except Exception:  # noqa: BLE001  存帧失败不影响
                pass

    def wait_until(self, pred: Callable[[Frame], bool], timeout: float, *, every: float = TICK) -> tuple[bool, Frame]:
        """每拍过检查点和中断层后看 pred(帧)；成立返回 (True, 帧)，超时返回 (False, 最后一帧)。中断处理过的那一拍不算 pred。"""
        t0, paused = self.clock(), 0.0
        while True:
            t1 = self.clock()
            f, done = self.tick()
            if done is None and self._guarded(pred, f, "等待条件"):
                return True, f
            if done is not None:
                paused = min(
                    paused + self.clock() - t1 + every, timeout * INTERRUPT_EXTRA
                )  # 处理中断的那拍不算等待时间
            if self.clock() - t0 - paused >= timeout:
                return False, f
            self.sleep(every)

    def drive(
        self,
        step: Callable[[Frame], object],
        timeout: float,
        what: str,
        *,
        every: float = TICK,
        progress_text: str | None = None,
    ):
        """多步流程的一段：每拍过检查点和中断层后调 step(帧)（可以点），返回非 None 就结束并返回它；
        超时抛 DriveTimeoutError（ResumeBlocked 子类）（what 写进原因）；progress_text 仅用于界面进度，省略时沿用 what。
        开局 / 续跑这类「看画面 → 点 → 等下一页」的步骤都用它。"""
        text = what if progress_text is None else progress_text
        report_progress(text)
        self._progress_page = ""  # 下一次主循环重新判页，即使回到同一页也更新状态
        t0, paused, live, loading = self.clock(), 0.0, 0.0, 0.0
        was_live = False
        while True:
            t1 = self.clock()
            f, done = self.tick()
            if done is None and self._guarded(self._live_beat, f, "横屏 LIVE"):
                if not was_live:
                    report_progress("等待 LIVE 演出结束")
                    was_live = True
                # 横屏 LIVE（初 True End 等结算流程里的演出，协调 11-17）：步骤是竖屏流程，不交给它点（原来点 (12,12) 空点、黑屏也不切全屏）；
                # 演出的时间不算这一段的超时（最多 LIVE_MAX_S）
                live = min(live + self.clock() - t1 + every, LIVE_MAX_S)
                self.exec_progress()  # 演出在播：处理器里调 drive 时，执行层看门狗不算没进展
                if self.clock() - t0 - paused - live - loading >= timeout:
                    raise DriveTimeoutError(f"{what}：{timeout:.0f}s 没完成")
                self.sleep(every)
                continue
            if done is None and was_live:
                report_progress(text)
                was_live = False
            if done is None:
                try:
                    with self.step_scope():
                        r = self._guarded(step, f, what)
                except TakeoverInterrupted:
                    if self._step_depth:
                        raise  # 外层步骤也在用旧画面，由它重新判页
                    continue
                if r is not None:
                    return r
                if loading < LOADING_STEP_MAX_S and _loading_beat(f):
                    # 读取画面：步骤照常调（认得出就结束），但这一拍不算超时；读取本身不是卡住，执行层看门狗也重新计时
                    if not loading:
                        logger.info(
                            "%s：游戏在读取（NOW LOADING），读取的时间不算超时（最多 %.0f 秒）",
                            what,
                            LOADING_STEP_MAX_S,
                        )
                    loading = min(loading + self.clock() - t1 + every, LOADING_STEP_MAX_S)
                    self.exec_progress()
            if done is not None:
                paused = min(
                    paused + self.clock() - t1 + every, timeout * INTERRUPT_EXTRA
                )  # 处理中断的那拍不算这一段的时间
            if self.clock() - t0 - paused - live - loading >= timeout:
                raise DriveTimeoutError(f"{what}：{timeout:.0f}s 没完成")
            self.sleep(every)

    def _live_beat(self, f: Frame) -> bool:
        """drive 的一拍是不是横屏 LIVE：黑屏够久切全屏（LandscapeGuard.tick，同主循环）、曲目页点「TAP TO START」（scenes.live_start），
        演出中不点。是 LIVE 返回 True（这一拍不交给步骤）。"""
        img = getattr(f, "img", None)
        lg = self.landscape
        if img is None:
            return False
        if lg is not None and lg.tick(img):
            return True  # 刚切了全屏 / 退了全屏：下一拍重截
        if img.shape[1] <= img.shape[0] and not (lg is not None and lg.active and lg.in_live(img)):
            return False  # 竖屏、也不是 LIVE 黑屏（只在 LandscapeGuard 开着的设备上把黑屏当 LIVE）
        from hiro.runtime import scenes

        scenes.live_start(self, f)
        return True

    # ---------------------------------------------------------------- 主循环
    def step(self) -> Outcome:
        """主循环一拍。stop 时抛 ResumeBlocked。识别 / 处理器抛的普通异常接住（absorb），这一拍按认不出处理，下一拍重来；
        停机类（ResumeBlocked）、日切换 / 通信错误回标题（DateChanged）、设备没了（DeviceError）照常抛出。"""
        try:
            out = self._step()
        except TakeoverInterrupted:
            self._base = self._err = None
            self._acted_at = self.clock()
            return STAY
        except HandBack as e:
            self._hand_back(e)
            return STAY
        except Exception as e:  # noqa: BLE001  总兜底：一处异常不打死整局
            if _is_pass_through(e):
                raise
            self.absorb(e, "判页 / 处理器", self.screen.frame)
            self.sleep(TICK)
            return STAY
        finally:
            self._step_end = self.clock()
        self._err = None
        return out

    def _resync_after_gap(self, f: Frame) -> None:
        """N225（12-04 Windows：同一台机器克隆 MuMu 实例把系统拖住约 20 分钟）：任务进程本身被卡住，两拍之间什么都没跑，
        恢复后第一拍空闲计时按时钟算成「1198s 没有任何操作」立刻停机。上一拍结束到这一拍 tick() 开头隔了 STEP_GAP_S 以上：
        空闲 / 画面冻结 / 认不出的计时都从这一刻重新算。间隔量到 tick() 开头（截图前），慢截图和录屏暂停等待不算。"""
        last = self._step_end
        if last is not None and self._tick_t0 - last >= STEP_GAP_S:
            self._resync(f, self.clock(), self._tick_t0 - last, "两拍之间")

    def _resync_if_stalled(self, f: Frame, since: float, limit: float, what: str) -> bool:
        """拍内的一段（截图 + 中断层 / classify）从 since 到现在隔了 limit 以上：卡在这一拍里，同样重算，返回 True。
        调用方随即结束这一拍：手上这帧是卡住之前截的，画面可能早变了，不拿它判页 / 交处理器（CodeRabbit #391）。"""
        now = self.clock()
        if now - since < limit:
            return False
        self._resync(f, now, now - since, what)
        return True

    def _resync(self, f: Frame, now: float, gap: float, what: str) -> None:
        logger.warning("主循环%s隔了 %.0fs（进程 / 系统被卡住？），空闲和画面冻结的计时从现在重新算", what, gap)
        # f.t 保留真实截图时刻（不把旧画面当成新截的）；拍内卡住时调用方直接结束这一拍，下一拍重新截图
        self._acted_at, self._idle_warned = now, False
        self._base = None
        if self._unknown_since is not None:
            self._unknown_since = now
        if self._loading_since is not None:
            self._loading_since = now

    def _hand_back(self, e: HandBack) -> None:
        """执行层交回主循环：记日志、trace（存帧），这一拍当「有操作」（处理器刚做过事，不立刻按空闲 / 画面没变停机），
        下一拍重新判页。同一类本局累计到 e.limit 次停机。"""
        n = self._handbacks[e.kind] = self._handbacks.get(e.kind, 0) + 1
        logger.warning("执行层交回主循环：%s（本局第 %d 次，到 %d 次停机）", e, n, e.limit)
        s: Any = self.session
        if s is not None:
            shot = None
            try:
                img = getattr(self.screen.frame, "img", None)
                if img is not None:
                    shot = s.trace.save_frame(s.trace.next_seq(), img)
            except Exception:  # noqa: BLE001  存帧失败不影响
                pass
            s.recover(e.category, f"执行层交回主循环（本局第 {n} 次）：{e}；帧 {shot}")
        if n >= e.limit:
            raise ResumeBlocked(f"{e}；本局第 {n} 次，停机") from e
        self._base, self._unknown_since = None, None
        self._mark_acted(self.clock())

    def _guarded(self, fn, f: Frame, where: str):
        """drive / wait_until 里调流程自己的 step / pred（开局、收尾的点击和判断）：普通异常接住（absorb），这一拍当没完成（None），
        下一拍重来；同一异常连续 ERROR_LIMIT 次停机。停机类照常抛。"""
        try:
            r = fn(f)
        except Exception as e:  # noqa: BLE001
            if _is_pass_through(e):
                raise
            self.absorb(e, where, f)
            return None
        self._err = None
        return r

    def absorb(self, e: Exception, where: str, f: Frame | None) -> None:
        """接住一个普通异常：日志带栈，trace 记备注（异常、栈的最后几行、存帧路径）；同一处同一异常连续 ERROR_LIMIT 次抛 ResumeBlocked 停机。"""
        import traceback

        sig = f"{where}|{type(e).__name__}|{str(e)[:120]}"
        n = self._err[1] + 1 if self._err is not None and self._err[0] == sig else 1
        self._err = (sig, n)
        tb = "".join(traceback.format_exception(type(e), e, e.__traceback__))
        if _is_recoverable_geometry_change(e):
            logger.warning("窗口几何变化，放弃本拍并重抓定位（连续第 %d 次，到 %d 次停机）：%s", n, ERROR_LIMIT, e)
        else:
            logger.error(
                "%s抛了异常（连续第 %d 次，到 %d 次停机）：%s: %s\n%s", where, n, ERROR_LIMIT, type(e).__name__, e, tb
            )
        if self.session is not None:
            shot = None
            try:
                img = getattr(f, "img", None)
                if img is not None:
                    shot = self.session.trace.save_frame(self.session.trace.next_seq(), img)
            except Exception:  # noqa: BLE001  存帧失败不影响
                pass
            tail = " | ".join(line.strip() for line in tb.strip().splitlines()[-4:])
            self.session.recover(
                "unhandled", f"{where}异常（连续第 {n} 次）{type(e).__name__}: {e}；帧 {shot}；栈尾 {tail}"
            )
        if n >= ERROR_LIMIT:
            raise ResumeBlocked(f"{where}同一异常连续 {n} 次，停机：{type(e).__name__}: {e}") from e

    def _step(self) -> Outcome:
        f, done = self.tick()
        self._resync_after_gap(f)
        if self._resync_if_stalled(f, self._shot_t0, SHOT_STALL_S, "截图 / 中断层"):
            return STAY  # 卡在截图 / 中断层里：这帧是旧的，下一拍重截
        if done is not None:
            self._mark_acted(f.t)
            return STAY
        if self.landscape is not None and self.landscape.tick(f.img):
            self._mark_acted(f.t)
            return STAY  # 刚切了全屏 / 退了全屏（窗口操作）：下一拍重截
        t_cls = self.clock()
        hit = self.classify(f.img)
        if self._resync_if_stalled(f, t_cls, STEP_GAP_S, "判页"):
            return STAY  # 卡在判页里：不拿卡住前的画面交处理器，下一拍重截重判
        if hit.name != self._progress_page:
            self._progress_page = hit.name
            report_progress("识别游戏画面中" if hit.name == UNKNOWN.name else "", page=hit.name)
        self._watch_progress(hit, f)
        if self.session is not None:
            # 判页给了字段就带上；没给不在这里做完整字段提取（贵），由处理器自己观测
            self.session.observe(scene=hit.name, img=f.img, fields=hit.fields if hit.fields is not None else False,
                                 page_source=hit.source)  # fmt: skip
        handler = self.handlers.get(hit.name)
        with self.step_scope():
            if handler is not None:
                t = self.clock()
                # 页面、上次有进展的时刻、那时的进展标记、上次过检查点的时刻
                self._exec = [hit.name, t, self._progress_mark(), t]
                try:
                    out = handler(self, f, hit)
                finally:
                    self._exec = None
            else:
                out = DONE if self.advance(self, f, hit) else STAY
        if out.kind == "stop":
            raise ResumeBlocked(f"{hit.name}：{out.reason}")
        frozen = self._frozen_s(hit, f)
        if handler is None and out.kind != "stay" and frozen is not None and self.rescuer is not None:
            # G0b 后半（11-26 03:44 偶像之路从 H.I.F 回忆编成页起跑）：认不出的画面上 advance 一直点空白，每点一下都算有操作，
            # 兜底的空闲计时永远到不了点，只能等 STALL_S 停机。画面冻住（点了也不变）就按冻住的时长交给 LLM 看；点空白不算进展
            if self._rescue(f, hit, stuck=frozen):
                self._mark_acted(self.clock())
            else:
                self._mark_acted(f.t)
            return out
        if out.kind != "stay" or (self.landscape is not None and self.landscape.in_live(f.img)):
            # 按处理器返回时的时刻记（LIVE 演出里本来就不点：不算没进展）。原来记的是进处理器前那帧的时刻：考试处理器跑了 5 分钟，
            # 出来第一帧是结算后的过场，马上判成「284s 没有任何操作」停机（初 PRO 最終 11-18）
            now = self.clock() if handler is not None else f.t
            self._mark_acted(now)
            if handler is not None and out.kind != "stay" and now - f.t >= 10.0:
                # 长耗时处理器（如整场考试后点再挑戦重开同一页面）已完成多步交互，重置看门狗基准避免重入相似画面被 STALL_S 误杀
                self._base = None
            if self.rescuer is not None:
                self.rescuer.progressed()
        elif handler is None and self._rescue(f, hit):
            self._mark_acted(self.clock())
        else:
            self._check_idle(hit, f.t, handler is not None)
        return out

    def _frozen_s(self, hit: PageHit, f: Frame) -> float | None:
        """同一页、画面（缩略图）一直没变已经多久（看门狗 _watch_progress 记的基准）；刚变过、或不到 1 拍时返回 None。"""
        base = self._base
        if base is None or base[0] != hit.name:
            return None
        stuck = f.t - base[2]
        return stuck if stuck > 0 else None

    def _rescue(self, f: Frame, hit: PageHit, *, stuck: float | None = None) -> bool:
        """没有处理器、advance 也没点的页：没操作够久就把截图交给 LLM（后台问，主循环照常跑），回复到了按它点 / 等。
        返回这一拍有没有做事（点了 / 等了）。LLM 说停 / 被拦截：报警放手，仍由 idle_stop_s 停机。"""
        r = self.rescuer
        if r is None:
            return False
        idle = stuck if stuck is not None else (0.0 if self._acted_at is None else f.t - self._acted_at)
        try:
            if r.pending:
                rec = r.poll()
                if rec is None:
                    return False
            else:
                if not r.due(idle, dialog=hit.name == "DIALOG", img=f.img):
                    return False
                if self._download_moving(hit, f):
                    return True
                logger.info("页面 %s：%.0fs 没有操作、没有处理器，截图交给 LLM 看（后台）", hit.name, idle)
                rec = r.begin(f.img, {"page": hit.name, "idle_s": round(idle)})
                if rec is None:
                    return False
        except Exception as e:  # noqa: BLE001  兜底出错：照旧按空闲计时；设备没了 / 停机类照常传出主循环（CodeRabbit #312）
            if _is_pass_through(e):
                raise
            outcome.degraded("LLM 兜底", f"出错：{type(e).__name__}: {e}", where=hit.name)
            return False
        a = (rec.get("action") or {}).get("action")
        return a in ("tap_box", "tap_blank", "tap_close", "wait") and not rec.get("blocked") and not rec.get("skipped")

    def _download_moving(self, hit: PageHit, f: Frame) -> bool:
        """资源下载页（「データダウンロード中 16.46%」）百分比比上次要交 LLM 时涨了：在下载，不交 LLM，算有进展。
        12-01 Mac 【極光】リーリヤ：首次播 LIVE 前下载，快速判页认成 LOADING（认不出的页由 _watch_progress 管，LOADING 不管），
        LLM 连着两次说「等」就判成「停」。只在要交 LLM 的那一拍读字；百分比不动照常交 LLM。"""
        if hit.name not in ("LOADING", UNKNOWN.name):
            return False
        pct = download_percent(f)
        texts = [t.text.replace(" ", "") for t in (getattr(f, "texts", None) or [])]  # 同 download_percent 去空格
        if pct is None and not any(w in t for t in texts for w in DOWNLOAD_WORDS):
            return False  # 画面上没有「ダウンロード中」：不是下载页，不多截图（DMM 上多截一帧可能抛错停机，CodeRabbit #312）
        for _ in range(DL_REREAD):
            if pct is not None:
                break
            # N159（12-02 Windows）：每拍都认出「还在下」，偶尔一帧 OCR 没读到百分比，那一拍就交了 LLM（20 s、129 s 各一次）。
            # 读不到就重截几帧再读；真读不到才交
            try:
                pct = download_percent(self.screen.shot())
            except Exception as e:  # noqa: BLE001  截不到：照常交 LLM；设备没了 / 停机类照常往外抛（CodeRabbit #312）
                if _is_pass_through(e):
                    raise
                break
        if pct is None:
            return False
        last = self._rescue_download_pct
        if last is not None and pct <= last:
            return False  # 没涨（不动或变小）：照常交 LLM
        self._rescue_download_pct = pct
        self._base = (
            None  # 在下载：看门狗「画面没变」的基准重来（冻结计时原来一直累计，N159 第二次交 LLM 时已经 129 s）
        )
        if self._unknown_since is not None:
            self._unknown_since = f.t  # 「认不出」的停机计时也重来（主循环帧一直漏读百分比时，CodeRabbit #312）
        logger.info("页面 %s 是资源下载页，%.2f%%，还在下：不交 LLM", hit.name, pct)
        return True

    def _loading_download_moved(self, f: Frame) -> bool:
        """LOADING 页上的下载百分比比读到过的最高值还高（第一次读到也算）。隔 LOADING_DL_RECHECK_S 才读一次；变小不算进展。
        涨了顺带清掉通信エラー 的连续リトライ 计数（同 UNKNOWN 页）。"""
        if self._loading_dl_checked is not None and f.t - self._loading_dl_checked < LOADING_DL_RECHECK_S:
            return False
        self._loading_dl_checked = f.t
        if (pct := download_percent(f)) is None:
            return False
        last = self._download_pct
        if last is not None and pct <= last:
            return False
        self._download_pct = pct
        if last is not None:  # 第一次读到还不知道在不在涨：不动通信エラー 的计数
            self._comm_retry = None  # 下载在涨：两次 E209 之间有进展，通信エラー 的连续リトライ 计数重新算
            self._comm_unknown = None  # 读不到按钮的通信エラー 计时也重新算（CodeRabbit #397）
        self._mark_acted(f.t)  # 下载在涨也算有操作：关了 LLM 兜底时空闲计时（idle_stop_s）不停机（CodeRabbit #293）
        logger.info("LOADING 页是资源下载页，%.2f%%，还在下：不按画面没变停机", pct)
        return True

    def _mark_acted(self, t: float) -> None:
        self._acted_at, self._idle_warned = t, False

    def _check_idle(self, hit: PageHit, t: float, handled: bool) -> None:
        """没有操作的时间：过一半写一次 WARNING，到 idle_stop_s 写日志停机（偶像之路 g5 11-17：停在首页 4 分钟一直存帧、没有任何日志）。
        首页这类会动的画面，「画面没变」的看门狗管不到，所以另按「没有操作」计时。"""
        if self.idle_stop_s is None:
            return
        if self._acted_at is None:
            self._acted_at = t
        idle = t - self._acted_at
        what = "处理器一直在等" if handled else f"这一页没有处理器，程序也认不出该点哪里；{self._rescue_state()}"
        if idle >= self.idle_stop_s:
            logger.error("页面 %s：%.0fs 没有任何操作（%s），停机", hit.name, idle, what)
            raise ResumeBlocked(f"{hit.name} 页 {idle:.0f}s 没有任何操作（{what}），停机")
        if idle >= self.idle_stop_s / 2 and not self._idle_warned:
            self._idle_warned = True
            logger.warning("页面 %s：%.0fs 没有任何操作（%s），到 %.0fs 停机", hit.name, idle, what, self.idle_stop_s)

    def _rescue_state(self) -> str:
        """停机说明里的 LLM 兜底情况（12-08：GIFT 页兜底超时才停的，说明里却没提）。"""
        if self.rescuer is None:
            return "LLM 兜底没开"
        describe = getattr(self.rescuer, "describe", None)
        try:
            return f"LLM 兜底：{describe()}" if callable(describe) else "LLM 兜底情况不明"
        except Exception:  # noqa: BLE001  说明拼不出来不影响停机
            return "LLM 兜底情况不明"

    def _watch_progress(self, hit: PageHit, f: Frame) -> None:
        """进展看门狗：页面没变、画面也没变 STALL_S 秒就停机（处理器一直 stay、没处理器的已知页、认不出的画面都管）。
        认不出的画面另外连续 UNKNOWN_ALERT_S 秒起报警、STALL_S 秒停机（不管画面变没变）。"""
        from hiro.loop.repeat_guard import SCREEN_DIFF, _thumb

        if self.landscape is not None and self.landscape.in_live(f.img):
            # 横屏 LIVE（PlayCover 黑屏、全屏中截图也是黑的）：画面本来就认不出 / 不变，交给 LandscapeGuard 切全屏、退全屏，
            # 不按看门狗停（p13 11-16：LIVE 黑屏 181 秒 LOADING 停机）。连续 LIVE_MAX_S 还在「LIVE」才照常管
            if self._live_since is None:
                self._live_since = f.t
            if f.t - self._live_since < LIVE_MAX_S:
                self._base, self._unknown_since = None, None
                return
        else:
            self._live_since = None
        th = _thumb(f.img)
        # 资源下载页被认成 LOADING（N145）：进度条那点变化到不了 SCREEN_DIFF，下得慢时 STALL_S 就停机；画面有动画时看门狗基准
        # 一直重置、却不算「有操作」，关了 LLM 兜底就按空闲计时停机（CodeRabbit #293）。在 LOADING 页待满 LOADING_DL_CHECK_S
        # 才读百分比（不给普通加载页 OCR；之后限频见 _loading_download_moved），涨了算进展、也算有操作
        if hit.name != "LOADING":
            self._loading_since = None
        elif self._loading_since is None:
            self._loading_since = f.t
        moved = (
            self._loading_since is not None
            and f.t - self._loading_since >= LOADING_DL_CHECK_S
            and self._loading_download_moved(f)
        )
        if (
            moved
            or self._base is None
            or self._base[0] != hit.name
            or float(np.abs(th - self._base[1]).mean()) >= SCREEN_DIFF
        ):
            self._base = (hit.name, th, f.t)
        elif (stuck := f.t - self._base[2]) >= STALL_S:
            raise ResumeBlocked(f"{hit.name} 页面和画面 {stuck:.0f}s 没变化，停机（{self._rescue_state()}）")
        if hit.name != UNKNOWN.name:
            self._unknown_since = None
        elif (pct := download_percent(f)) is not None and pct != self._download_pct:
            # 资源下载页（「データダウンロード中 27.27%」）：百分比在动就是有进展，不按认不出计时（11-20：网络不稳，
            # E209 每 10 秒一次、リトライ 后接着下，180 秒按认不出停机）。百分比不动照常计时
            last = self._download_pct
            self._download_pct, self._unknown_since = pct, f.t
            self._base = None
            self._comm_retry = None  # 下载在涨：两次 E209 之间有进展，通信エラー 的连续リトライ 计数重新算
            # 读不到按钮的通信エラー 计时只在真涨了才重算（读数抖动 / 变小不算，同 LOADING；CodeRabbit #397）
            if last is not None and pct > last:
                self._comm_unknown = None
            self._mark_acted(f.t)  # 同上：空闲计时也算进展（CodeRabbit #293）
            logger.info("资源下载中 %.2f%%", pct)
        elif self._unknown_since is None:
            self._unknown_since = f.t
        elif (unknown := f.t - self._unknown_since) >= STALL_S:
            # 画面一直在变（循环动画）也停；说明带上 LLM 兜底情况（#533 CodeRabbit，放「停机」后面：reason_text 的白话替换照常命中）
            raise ResumeBlocked(f"画面连续 {unknown:.0f}s 认不出，停机（{self._rescue_state()}）")
        elif unknown >= UNKNOWN_ALERT_S:
            logger.warning("画面已连续 %.0fs 认不出", unknown)

    def run(self, until: Callable[[], bool], *, max_steps: int | None = None) -> int:
        """跑到 until() 为真（或 max_steps 拍），返回跑了几拍。录屏暂停看守在这期间开着。"""
        self.flow.watcher = watcher = pause_flag.Watcher(self.flow, session=self.session).start()
        n = 0
        try:
            while not until() and (max_steps is None or n < max_steps):
                n += 1
                if self.step().kind == "end":  # 处理器报这一局打完了（培育结束）
                    break
        finally:
            watcher.stop()
        return n


def _make_rescuer(rt: Runtime):
    """本局的 LLM 兜底：截图 / OCR 用 runtime 的，点击走带拦截的设备（危险词同样拦）。HIRO_RESCUE_LLM=0 时不建。"""
    from hiro.loop import rescue

    if not rescue.LLM_UNKNOWN:
        return None

    def ocr(img):
        from hiro.vision.ocr import screen_texts

        return [(t.text, 1.0, tuple(int(v) for v in t.rect)) for t in screen_texts(img)]

    return rescue.Rescuer(
        ocr=ocr, shoot=lambda: rt.screen.shot().img, click=rt.device.tap, sleep=rt.sleep, clock=rt.clock
    )
