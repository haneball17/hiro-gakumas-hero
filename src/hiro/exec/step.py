"""关键点击：等画面稳了再点、点前存帧、等预期结果出现、没确认到按步骤性质重试（issue #453）。

设计稿 docs/ryugi/specs/2026-12-07-key-step-retry-design.md。一口气点好几下的多步流程（主循环之外）用它，主循环的判页重试不走这里。

每次 press：
1. 等点击位置那块稳下来（最多 SETTLE_MAX 秒，超时照样点，记一笔）；
2. 存「前」帧，点；
3. timeout 内等 expect(img) 为真（面板盖上来、页面换了……），不是只看画面变没变；
4. 没确认到，按 kind：
   - open（打开 / 展开，重点无害）、advance（推进，点两次可能多走一步）：隔 BACKOFF 秒、重新等稳，先看 expect 是不是已经成立
     （成立 = 算成功，不再点）、目标还在不在（不在 = 画面去了别处，不重点，交回调用方）；advance 还要求整屏和点之前差不多；
   - commit（会改东西、花资源）：不自动重点，停下交回调用方（调用方照旧走自己的兜底 / 停机），只存帧、记原因。
5. 结果写进 log（trace 事件 step_press）。前后帧：失败或用了重试的一律存，截图设置为「不保存」也存、任务正常结束也不删
   （hiro.cli.storage.after_job 跳过 *-press-* 目录），这时每局最多留 KEEP_PAIRS 对，按存储空间总量上限和别的截图一起清；
   HIRO_SHOTS_KEEP_ERROR=0（出错也不留画面）时不存。一次就成的按截图设置走（不保存时不存），不占名额。

危险操作（ジュエル、破棄等）照旧由 hiro.runtime.guard 拦，这里不放宽。坐标是 720x1280 逻辑坐标。
"""

from __future__ import annotations

import logging
import re
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

from hiro import imgio, shots
from hiro.devices.active import sleep as _sleep
from hiro.produce import ops

import numpy as np

logger = logging.getLogger(__name__)

KINDS = ("open", "advance", "commit")
SETTLE_MAX = 3.0  # 点之前最多等这么久画面稳下来
BACKOFF = (0.5, 1.5)  # 第 1、2 次重点前隔多久（再往后沿用最后一个）
GONE_ROI_DIFF = ops.ROI_DIFF_THRESHOLD  # 点击位置那块和第一次点之前差这么多：目标不在了
# advance：整屏灰度缩略图平均差小于这个算「画面没变」（同一考试画面角色在动实测 < 4，见 schedule_probe）
SCREEN_SAME = 8.0
MIN_CHECKS = 2  # 等确认时超时前至少看几帧（expect 本身慢时不能只看点完立刻截的那一帧）
KEEP_PAIRS = 10  # 失败 / 补点过的点击前后帧每局（每个进程、每个排查截图目录）最多留几对（matto 12-08，#460）
_kept: dict[str, int] = {}  # 排查截图目录 → 这一局已经留了几对


@dataclass
class StepResult:
    """一次关键点击的结果。reason：confirmed（点后确认到）/ late（补点前发现已经生效）/ gone（目标不在了，没重点）/
    unconfirmed（点满了或 commit 不重点，没确认到）。"""

    name: str
    kind: str
    ok: bool
    reason: str
    taps: list[list[int]]
    attempts: list[dict]
    img: np.ndarray | None
    frames: list[str] = field(default_factory=list)
    seconds: float = 0.0

    @property
    def retries(self) -> int:
        return max(0, len(self.taps) - 1)

    def record(self) -> dict:
        return {"name": self.name, "step_kind": self.kind, "ok": self.ok, "reason": self.reason, "taps": self.taps,
                "attempts": self.attempts, "frames": self.frames, "seconds": self.seconds}  # fmt: skip


def _xy(target) -> tuple[int, int]:
    return ops.center(target)


def _screen_diff(a: np.ndarray, b: np.ndarray) -> float:
    import cv2

    ga = ops._gray(cv2.resize(a, (180, 320)))
    gb = ops._gray(cv2.resize(b, (180, 320)))
    return float(cv2.absdiff(ga, gb).mean())


def press(
    name: str,
    target,
    *,
    expect: Callable[[np.ndarray], bool],
    kind: str,
    retries: int = 2,
    settle: bool = True,
    roi=None,
    timeout: float = 5.0,
    still_there: Callable[[np.ndarray], bool] | None = None,
    shoot: Callable[[], np.ndarray] | None = None,
    click: Callable[[int, int], None] | None = None,
    clock: Callable[[], float] = time.monotonic,
    sleep: Callable[[float], None] = _sleep,
    log: Callable[..., object] | None = None,
) -> StepResult:
    """点 target（(x, y) / (x, y, w, h) / 带 xywh 的框），确认 expect 成立；见模块说明。

    roi：等稳、判断目标还在用的区域，缺省是 target（点给的就取以它为中心的 140x70）。
    still_there(img)：目标还在不在，缺省 = roi 那块和第一次点之前的样子还像（advance 另外要求整屏没变）。
    给了 still_there 就整个替换缺省判据（含 advance 的整屏检查）：调用方有更准的判据时用，例如审查日程关面板传 panel_open——
    面板开着时 ✕ 点在面板上，整屏会因为滚动惯性变化（第一下 ✕ 只停住滚动），这时仍该补点。"""
    if kind not in KINDS:
        raise ValueError(f"press kind 只能是 {KINDS}，收到 {kind!r}")
    if shoot is None or click is None:
        from hiro.devices.active import device

        shoot = shoot or device.screenshot
        click = click or device.click
    x, y = _xy(target)
    roi = target if roi is None else roi
    t0 = clock()
    taps: list[list[int]] = []
    attempts: list[dict] = []
    pairs: list[tuple[str, np.ndarray]] = []  # (标签, 帧)：点前 / 点后
    first: np.ndarray | None = None
    ok, reason, img = False, "unconfirmed", None

    def there(cur: np.ndarray) -> bool:
        if still_there is not None:
            return bool(still_there(cur))
        if first is None:
            return True
        if ops.roi_diff(first, cur, roi) > GONE_ROI_DIFF:
            return False
        return kind != "advance" or _screen_diff(first, cur) < SCREEN_SAME

    for n in range(retries + 1 if kind != "commit" else 1):
        att: dict = {"n": n + 1, "xy": [x, y]}
        if n > 0:
            back = BACKOFF[min(n - 1, len(BACKOFF) - 1)]
            sleep(back)
            att["backoff_s"] = back
        if settle:
            w = ops.wait_stable(roi=roi, timeout=SETTLE_MAX, shoot=shoot, clock=clock, sleep=sleep)
            before, att["settled"], att["settle_s"] = w.img, w.changed, round(w.waited_s, 3)
            if not w.changed:
                logger.info("%s：点击位置 %.1fs 没稳下来，照样点（第 %d 次）", name, w.waited_s, n + 1)
        else:
            before, att["settled"], att["settle_s"] = shoot(), None, 0.0
        assert before is not None
        if n > 0:
            # 补点前：其实已经生效了 → 算成功；目标不在了 → 画面去了别处，不重点
            if expect(before):
                ok, reason, img = True, "late", before
                att["skipped"] = "late"
                attempts.append(att)
                break
            if not there(before):
                reason, img = "gone", before
                att["skipped"] = "gone"
                attempts.append(att)
                break
        else:
            first = before
        pairs.append((f"{n + 1}-before", before))
        click(x, y)
        taps.append([x, y])
        t1 = clock()
        got, img, checks = False, before, 0
        while True:
            img = shoot()
            checks += 1
            if expect(img):
                got = True
                break
            if clock() - t1 >= timeout and checks >= MIN_CHECKS:
                break
            sleep(ops.POLL_INTERVAL)
        att["waited_s"] = round(clock() - t1, 3)
        att["confirmed"] = got
        attempts.append(att)
        pairs.append((f"{n + 1}-after", img))
        if got:
            ok, reason = True, "confirmed"
            break
        logger.info("%s：点击 (%d, %d) 后 %.1fs 没确认到（第 %d 次，%s）", name, x, y, att["waited_s"], n + 1, kind)
    res = StepResult(name=name, kind=kind, ok=ok, reason=reason, taps=taps, attempts=attempts, img=img,
                     seconds=round(clock() - t0, 3))  # fmt: skip
    forced = not ok or len(taps) > 1  # 失败或用了重试：出错现场
    res.frames = _save(name, pairs, forced)
    msg = f"{name}（{kind}）：{'成功' if ok else '没成功'}，原因 {reason}，点 {len(taps)} 次，用时 {res.seconds:.1f}s"
    (logger.info if ok and not forced else logger.warning)(msg)
    if log is not None:
        try:
            log("step_press", **res.record())
        except Exception as e:  # noqa: BLE001  记录失败不能打断对局
            logger.warning("%s：写 trace 失败 %r", name, e)
    return res


def _want_frames(forced: bool) -> bool:
    if shots.mode() != "off":
        return True
    return forced and shots.keep_on_error()


def _save(name: str, pairs: list[tuple[str, np.ndarray]], forced: bool) -> list[str]:
    """存前后帧到排查截图目录（imgio.calib_root()/<时间>-press-<步骤名>/）；不走 shots.written 的滚动删除。返回路径。
    截图「不保存」时 forced（失败 / 补点过）的每局最多留 KEEP_PAIRS 对：超出时只留最近的几次点击，名额用完不再存。"""
    if not pairs or not _want_frames(forced):
        return []
    import cv2

    root = imgio.calib_root()
    if forced and shots.mode() == "off":  # 截图设成保存时本来就都留，不设上限
        key = str(root.resolve())
        left = KEEP_PAIRS - _kept.get(key, 0)
        taps = (len(pairs) + 1) // 2  # 一次点击 = 点前、点后两帧
        if left <= 0:
            logger.info("%s：这一局已经留了 %d 对点击前后帧，不再存", name, KEEP_PAIRS)
            return []
        if taps > left:
            pairs = pairs[-2 * left :]
            taps = left
        _kept[key] = _kept.get(key, 0) + taps
    safe = re.sub(r"[^\w.-]+", "_", name)
    d = root / f"{time.strftime('%Y%m%d-%H%M%S')}{shots.PRESS_MARK}{safe}"
    out: list[str] = []
    try:
        d.mkdir(parents=True, exist_ok=True)
        for i, (tag, img) in enumerate(pairs, 1):
            p = _unique(d / f"{i:02d}-{tag}.jpg")
            if imgio.imwrite(str(p), img, [cv2.IMWRITE_JPEG_QUALITY, 90]):
                out.append(str(p))
    except OSError as e:
        logger.warning("%s：存帧失败 %s", name, e)
    if out:
        logger.info("%s：前后帧存在 %s", name, d)
    return out


def _unique(p: Path) -> Path:
    """同一秒里同名步骤又点了一次：不覆盖上一次的帧。"""
    k = 1
    q = p
    while q.exists():
        k += 1
        q = p.with_name(f"{p.stem}-{k}{p.suffix}")
    return q
