"""培育结束后的 LIVE：看不看、跳不跳、照片谁来选（用户 2026-11-21）。

开关 HIRO_LIVE：
- play（缺省，和以前一样）：点「TAP TO START」开始演出，演出不点，等它播完；照片按 HIRO_PHOTO_PICK。
- watch（我亲自看）：开始前的曲目页不点，像未读剧情一样停下等人——发通知、写等人文件、DMM 版把窗口挪到屏幕正中。
  你自己点开始、看完，程序接着走；照片你自己选（hiro.runtime.photo_pick）。
  曲目页 HIRO_LIVE_TIMEOUT_S 秒（缺省 60）还在 = 没人在，关游戏 / 模拟器（同未读剧情），抛 LiveWatchTimeout（run_hif 退出码 3，之后 resume）。
  删掉等人文件 = 这场不看了：程序点开始再跳过，照片仍然等你选。
  没有曲目页、直接开播的 LIVE（12-17 H.I.F 选拔突破后：剧情一跳过就横屏开播）：停不下来，播了 NO_START_PAGE_S 秒还没见曲目页
  就发一次通知、把窗口挪到正中，演出照样不点。
- pick（跳过 LIVE，我自己选照片）：演出里点右上角 SKIP；照片你自己选。
- auto（全自动）：跳过 LIVE，照片用默认的第一张（不管 HIRO_PHOTO_PICK）。
LIVE 里游戏照样自动拍照，跳过不影响选照片（用户 11-21）。

SKIP：横屏帧右上区域 OCR 认到「SKIP」字，或认出跳过图标（⏭，find_skip_icon，实机是没有字的图标）就点；都认不到时每 REVEAL_S 秒
点一下屏幕中间（演出中点一下会显示菜单），最多 REVEAL_MAX 次。
点了 SKIP 弹确认框（「スキップしますか」或实机的「ライブ終了確認：Pライブを終了しますか?」）时点「スキップ」/「終了する」/「はい」/「OK」/「決定」，不点キャンセル。
"""

from __future__ import annotations

import contextlib
import logging
import os
import time
from collections.abc import Callable, Mapping

from hiro.loop.errors import ResumeBlocked

logger = logging.getLogger(__name__)

MODES = ("play", "watch", "pick", "auto")
LIVE_START_TEXT = "TAPTOSTART"
LIVE_INFO_TEXTS = ("作詞", "作曲", "編曲")
CONFIRM_BUTTONS = ("スキップする", "スキップ", "終了する", "はい", "OK", "決定")
SKIP_RETAP_S = 3.0  # 点过跳过后这么久内不再点（等确认框出来；11-28 实机 1 秒点了 4 次）
POLL_S = 3.0
STARTED_POLLS = 2  # 连续这么多次不在曲目页 = 你点了开始
REVEAL_S = 8.0
REVEAL_MAX = 6
NO_START_PAGE_S = 6.0  # watch：横屏这么久还没见曲目页 = 这场直接开播了，发通知
NEW_LIVE_GAP_S = 30.0  # 这么久没见横屏帧，下一次横屏算新的一场 LIVE

Items = list  # [(文字, (cx, cy))]


class LiveWatchTimeout(ResumeBlocked):
    """LIVE 开始前等人超时，已关游戏。"""


def mode(env: Mapping[str, str] | None = None) -> str:
    v = ((env if env is not None else os.environ).get("HIRO_LIVE") or "play").strip().lower()
    if v not in MODES:
        logger.warning("HIRO_LIVE=%r 不认识（%s），按 play", v, " / ".join(MODES))
        return "play"
    return v


def photo_override(env: Mapping[str, str] | None = None) -> str | None:
    """LIVE 模式定下的照片选法：watch / pick → stop（自己选），auto → auto（默认那张）；play → None（按 HIRO_PHOTO_PICK）。"""
    return {"watch": "stop", "pick": "stop", "auto": "auto"}.get(mode(env))


def timeout_s(env: Mapping[str, str] | None = None) -> float:
    try:
        return max(15.0, float((env if env is not None else os.environ).get("HIRO_LIVE_TIMEOUT_S") or 60))
    except ValueError:
        return 60.0


def _norm(t: str) -> str:
    return t.replace(" ", "").replace("　", "")


def start_point(w: int, h: int, items: Items) -> tuple[int, int] | None:
    """曲目页（开始前）：「TAP TO START」的位置；只认到曲目信息（作詞 / 作曲 / 編曲）时点下方中间；不是曲目页 None。"""
    for t, c in items:
        if LIVE_START_TEXT in _norm(t).upper():
            return int(c[0]), int(c[1])
    if any(k in t for t, _ in items for k in LIVE_INFO_TEXTS):
        return w // 2, int(h * 0.85)
    return None


def find_skip(w: int, h: int, items: Items) -> tuple[int, int] | None:
    """右上角的 SKIP（中心在右 40%、上 30%）。"""
    for t, c in items:
        if "SKIP" in _norm(t).upper() and c[0] > w * 0.6 and c[1] < h * 0.3:
            return int(c[0]), int(c[1])
    return None


SKIP_ICON_MIN = (
    0.65  # 跳过图标（⏭）灰度模板匹配：在画面上 0.75–0.81，不在 0.3–0.54、黑屏 0（11-28 DMM 初 LEGEND 结算 LIVE 120 帧）
)
SKIP_ICON_BOX = (0.88, 0.04, 0.98, 0.20)  # 右上角（宽高的比例）


def _skip_icon_tpl(scale: float):
    """跳过图标的形状（空心三角 + 右边竖条，1280×720 下约 22×34），代码画，不用游戏素材。"""
    import cv2  # pyright: ignore[reportMissingImports]  # CI 的类型检查环境不装 opencv
    import numpy as np

    def s(v: float) -> int:
        return round(v * scale)

    t = np.zeros((s(38), s(26)), np.uint8)
    o = s(2)
    cv2.line(t, (o + s(1), o + s(1)), (o + s(1), o + s(32)), 255, max(2, s(4)))
    cv2.line(t, (o + s(1), o + s(1)), (o + s(18), o + s(17)), 255, max(1, s(3)))
    cv2.line(t, (o + s(1), o + s(32)), (o + s(18), o + s(17)), 255, max(1, s(3)))
    cv2.rectangle(t, (o + s(19), o + s(0)), (o + s(21), o + s(33)), 255, -1)
    return t


def find_skip_icon(img) -> tuple[int, int] | None:
    """横屏 LIVE 右上角的跳过图标（⏭，没有「SKIP」字样）：中心坐标；没有 None。
    11-28 用户：跳过从来没生效过——原来只按 OCR 找「SKIP」字，这个图标一直在（演出中几乎全程显示），从没点到。"""
    import cv2  # pyright: ignore[reportMissingImports]  # CI 的类型检查环境不装 opencv

    if img is None or img.shape[1] < img.shape[0]:
        return None
    h, w = img.shape[:2]
    x1, y1, x2, y2 = (
        int(SKIP_ICON_BOX[0] * w),
        int(SKIP_ICON_BOX[1] * h),
        int(SKIP_ICON_BOX[2] * w),
        int(SKIP_ICON_BOX[3] * h),
    )
    roi = cv2.cvtColor(img[y1:y2, x1:x2], cv2.COLOR_BGR2GRAY)
    t = _skip_icon_tpl(h / 720)
    if roi.shape[0] < t.shape[0] or roi.shape[1] < t.shape[1]:
        return None
    _, mx, _, loc = cv2.minMaxLoc(cv2.matchTemplate(roi, t, cv2.TM_CCOEFF_NORMED))
    if mx < SKIP_ICON_MIN:
        return None
    return x1 + loc[0] + t.shape[1] // 2, y1 + loc[1] + t.shape[0] // 2


def find_confirm(items: Items) -> tuple[int, int] | None:
    """跳过确认框：画面上有「スキップ」字样的问句时，点确认按钮（不点キャンセル）。"""
    texts = [_norm(t) for t, _ in items]
    asks_skip = any("スキップ" in t and ("?" in t or "？" in t or "しますか" in t) for t in texts)
    # 实机（11-28 DMM）是「ライブ終了確認：Pライブを終了しますか? 撮影可能枚数が残っています」，按钮「キャンセル」「終了する」
    asks_end = any("ライブ" in t and "終了しますか" in t for t in texts) or (
        any("終了確認" in t for t in texts) and any("終了しますか" in t for t in texts)
    )
    if not (asks_skip or asks_end):
        return None
    for want in CONFIRM_BUTTONS:
        for t, c in items:
            if _norm(t) == want:
                return int(c[0]), int(c[1])
    return None


def watch_wait(*, items: Callable[[], tuple[int, int, Items]], sleep: Callable[[float], None] = time.sleep,
               clock: Callable[[], float] = time.monotonic, close: Callable[..., object] | None = None,
               notifier: Callable[[str, str], None] | None = None, env: Mapping[str, str] | None = None) -> str:  # fmt: skip
    """曲目页上、watch 模式时调。items() → (宽, 高, [(文字, 中心)])。返回 "user"（你点了开始）/ "file"（删了等人文件：不看了）；
    曲目页一直在到超时：关游戏并抛 LiveWatchTimeout。"""
    from hiro.loop.pause_flag import hold
    from hiro.runtime import unread_story

    env = env if env is not None else os.environ
    notifier = notifier or unread_story.notify
    path = unread_story.wait_file(env)
    limit = timeout_s(env)
    unread_story._show_game(env, "LIVE")
    msg = (
        f"{time.strftime('%Y-%m-%d %H:%M:%S')} LIVE 要开始了，已暂停。\n"
        f"在游戏里点开始看 LIVE，看完程序会自己继续；删掉这个文件 = 这场不看（程序跳过）；{limit:.0f} 秒没人点开始会关闭游戏。\n"
    )
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(msg, encoding="utf-8")
    except OSError as e:
        logger.warning("写等人文件 %s 失败：%r", path, e)
    logger.warning("LIVE：开始前暂停等人（%s；%.0f 秒没人点开始就关游戏）", path, limit)
    notifier(
        "数字小广：LIVE 要开始了",
        f"已暂停，请在游戏里点开始。删掉 {path.name} 就跳过；{limit:.0f} 秒没人点会关闭游戏。",
    )
    with hold():
        start, away = clock(), 0
        while clock() - start < limit:
            sleep(POLL_S)
            if not path.exists():
                logger.warning("LIVE：等人文件删了，这场不看，跳过")
                return "file"
            try:
                w, h, cur = items()
            except Exception as e:  # noqa: BLE001
                logger.warning("LIVE：等人时截图失败：%r", e)
                continue
            away = away + 1 if start_point(w, h, cur) is None else 0
            if away >= STARTED_POLLS:
                path.unlink(missing_ok=True)
                logger.warning("LIVE：开始了，你在看；演出完程序接着走")
                return "user"
    with contextlib.suppress(OSError):
        path.write_text(msg + f"{time.strftime('%H:%M:%S')} 超时没人点开始，已关闭游戏。\n", encoding="utf-8")
    from hiro.runtime import close_game

    what = close_game.target(env)
    (close or close_game.close)("emulator" if what == "off" else what, why="LIVE 开始前等人超时")
    raise LiveWatchTimeout(f"LIVE 开始前 {limit:.0f} 秒没人点开始，已关闭游戏；之后 run_hif resume 续跑")


class LiveDriver:
    """横屏 LIVE 的一拍（hiro.runtime 用；原来也给 2026-11-24 删掉的旧主循环 hiro.loop.controller 用）。"""

    def __init__(self, env: Mapping[str, str] | None = None, clock: Callable[[], float] = time.monotonic, **wait_kw):
        self.env, self.clock, self.wait_kw = env, clock, wait_kw
        self._reset(None)

    def _reset(self, now: float | None) -> None:
        self.first, self.last, self.watched, self.skip_this, self.noted = now, now, False, False, False
        self.reveal_at, self.reveals, self.skip_taps, self.skip_at = now, 0, 0, None

    def step(self, w: int, h: int, items: Items, tap: Callable[[int, int], object],
             shoot: Callable[[], tuple[int, int, Items]], img=None) -> str | None:  # fmt: skip
        """一张横屏帧（已 OCR；img 给了就也按图标找跳过）。返回做了什么（start / watched / skip / confirm / reveal）或 None。"""
        now = self.clock()
        if self.last is None or now - self.last > NEW_LIVE_GAP_S:
            self._reset(now)
        self.last = now
        m = mode(self.env)
        skipping = m in ("pick", "auto") or self.skip_this
        if skipping:
            if (c := find_confirm(items)) is not None:
                tap(*c)
                logger.info("LIVE：跳过确认框，点 %s", c)
                return "confirm"
            if (
                (s := find_skip(w, h, items) or find_skip_icon(img)) is not None
                and self.skip_taps < REVEAL_MAX
                and (self.skip_at is None or now - self.skip_at >= SKIP_RETAP_S)
            ):
                tap(*s)
                self.skip_taps, self.skip_at = self.skip_taps + 1, now
                logger.info("LIVE：点右上角 SKIP %s", s)
                return "skip"
        p = start_point(w, h, items)
        if p is not None:
            if m == "watch" and not self.watched:
                self.watched = True
                if watch_wait(items=shoot, env=self.env, **self.wait_kw) == "user":
                    self.last = self.clock()
                    return "watched"
                self.skip_this = True
            tap(*p)
            logger.info("LIVE 曲目页：点 %s 开始演出", p)
            return "start"
        if (
            m == "watch"
            and not self.watched
            and not self.noted
            and now - (now if self.first is None else self.first) >= NO_START_PAGE_S
        ):
            self.noted = True
            self._note_playing()
            return "noted"
        if (
            skipping
            and self.reveals < REVEAL_MAX
            and now - (now if self.reveal_at is None else self.reveal_at) >= REVEAL_S
        ):
            self.reveal_at, self.reveals = now, self.reveals + 1
            tap(w // 2, h // 2)
            logger.info("LIVE：没认到 SKIP，点一下画面中间调出菜单（第 %d 次）", self.reveals)
            return "reveal"
        return None

    def _note_playing(self) -> None:
        """watch：这场 LIVE 没有曲目页、已经在播，停不下来：通知你来看（不写等人文件，不等）。"""
        from hiro.runtime import unread_story

        env = self.env if self.env is not None else os.environ
        logger.warning("LIVE：这场没有开始前的曲目页，已经直接开播了（停不下来），发通知；演出照样不点")
        unread_story._show_game(env, "LIVE")
        (self.wait_kw.get("notifier") or unread_story.notify)(
            "数字小广：LIVE 已经开始了", "这场 LIVE 没有开始页，已经直接开播，程序不点、等它播完；照片你自己选。"
        )


_driver: list = [None]


def driver() -> LiveDriver:
    if _driver[0] is None:
        _driver[0] = LiveDriver()
    return _driver[0]
