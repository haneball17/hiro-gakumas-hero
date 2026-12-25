"""AP 不够时喝 APドリンク 补（用户规则：AP 不够喝 APドリンク，绝不用ジュエル）。

第二十一局开局：AP 10/100（选拔 / 本战各 20），KAA 打印「AP insufficient. Exiting produce.」退出（use_ap_drink=false）。
不打开 KAA 的 use_ap_drink：它连点 ButtonUse / ButtonRefillAP，不核对ジュエル。

流程（KAA 参考图 screenshot_no_enough_ap_1..3，720x1280）：
1. 「AP不足 / APがN不足しています」→ 点「回復する」（读出缺口 N）；
2. 「AP回復」列表 → 只点与「APドリンク」同一行的「使う」（行里有ジュエル字样就不点）；
3. 确认框「APドリンクを消費して、APを回復しますか？」→ 按「＋」把使用数加到需要的瓶数，核对「使用数 → n」，
   确认框文字必须含「APドリンクを消費」、整屏不含「ジュエル」才点「回復する」，否则点「キャンセル」、返回失败；
4. 回到列表点「閉じる」。
弹窗会叠在下层弹窗上面（下层压暗但文字还读得出），每一步都取最下面那层（y 最大）的按钮。
"""

from __future__ import annotations

import math
import re
import time
from collections.abc import Callable

AP_PER_DRINK = 20
MAX_DRINKS = 3  # 一次最多喝几瓶（整局 40 AP = 2 瓶；多给 1 瓶余量）
PLUS_TAP = (584, 1033)  # 确认框滑条右端「＋」（参考图 3）
STEP_TIMEOUT = 6.0
# 当前这层弹窗的按钮行（キャンセル / 回復する / 閉じる y≈1158）；上面叠着的旧框按钮（淡出中 y≈174）不点
BUTTON_MIN_Y = 1000
# 失败时取消只点画面下半的キャンセル / 閉じる（N276：原来点到了顶上正在淡出那个框的キャンセル）
CANCEL_MIN_Y = 600
POLL = 0.5
JEWEL = "ジュエル"


LATIN_FIX = str.maketrans(
    {"Ä": "A", "Á": "A", "À": "A", "Â": "A", "Ã": "A", "Å": "A", "Ｐ": "P", "Ａ": "A"}
)  # RapidOCR 把「AP」读成「ÄP」（Windows 第十二局）


def _texts(boxes) -> list[tuple[str, int, int]]:
    return [(t.replace(" ", "").translate(LATIN_FIX), (b[0] + b[2]) // 2, (b[1] + b[3]) // 2) for t, _, b in boxes]


def _lowest(texts, word, *, exact=False, min_y=0):
    hits = [(x, y) for t, x, y in texts if (t == word if exact else word in t) and y >= min_y]
    return max(hits, key=lambda p: p[1]) if hits else None


def shortfall(texts) -> int | None:
    """「APがN不足しています」的 N（取最下面那条）。"""
    hits = [(y, int(m.group(1))) for t, _, y in texts if (m := re.search(r"が(\d+)不足", t))]
    return max(hits)[1] if hits else None


def drink_use_button(texts) -> tuple[int, int] | None:
    """「AP回復」列表里与「APドリンク」同一行的「使う」。同一行（名字上下 70px 内）有ジュエル字样就不给。"""
    names = [(x, y) for t, x, y in texts if t.startswith("APドリンク") and "消費" not in t]
    for nx, ny in sorted(names, key=lambda p: -p[1]):
        if any(JEWEL in t and abs(y - ny) <= 70 for t, _, y in texts):
            continue
        use = [(x, y) for t, x, y in texts if t == "使う" and x > nx and abs(y - ny) <= 70]
        if use:
            return use[0]
    return None


def use_count(texts) -> int | None:
    """确认框「使用数 0 → n」的 n：优先取「使用数」同行最右边的数字；若合并在同一框（如「使用数0→2」），取箭头右侧数字。"""
    row = _lowest(texts, "使用数")
    if row is None:
        return None
    nums = [(x, int(t)) for t, x, y in texts if t.isdigit() and abs(y - row[1]) <= 15 and x > row[0]]
    if nums:
        return max(nums)[1]
    row_texts = [t for t, _, y in texts if abs(y - row[1]) <= 15]
    for rt in row_texts:
        if m := re.search(r"(?:→|->)\s*(\d+)\s*$", rt):
            return int(m.group(1))
    return None


def _confirm_ap_transition(texts) -> tuple[int | None, int | None]:
    """确认框「AP X → Y」里的补药前后 AP (X, Y)；读不到返回 (None, None)。"""
    row = _lowest(texts, "AP", exact=True)
    if row is None:
        return None, None
    nums = sorted((x, int(t)) for t, x, y in texts if t.isdigit() and abs(y - row[1]) <= 15 and x > row[0])
    if len(nums) >= 2:
        return nums[0][1], nums[-1][1]
    if len(nums) == 1:
        return None, nums[0][1]
    row_texts = [t for t, _, y in texts if abs(y - row[1]) <= 15]
    for rt in row_texts:
        if m := re.search(r"(\d+)\s*(?:→|->)\s*(\d+)", rt):
            return int(m.group(1)), int(m.group(2))
        if m := re.search(r"(?:→|->)\s*(\d+)\s*$", rt):
            return None, int(m.group(1))
    return None, None


def _confirm_after_ap(texts) -> int | None:
    """确认框「AP X → Y」里的补药后 AP（Y）；读不到返回 None。"""
    return _confirm_ap_transition(texts)[1]


def _has_confirm_dialog(texts) -> bool:
    """只要前层确认框任一特征仍在（文案、使用数、或确认框底部的「回復する」），就判定前层弹窗未关。"""
    for s, _, y in texts:
        if "APドリンクを消費" in s or "使用数" in s:
            return True
        if y >= 1000 and "回復する" in s:
            return True
    return False


def _read_reconciled_ap(
    texts,
    *,
    before_ap: int | None,
    expected_ap: int | None,
    min_gain: int,
) -> int | None:
    """从顶部状态栏或开局消耗预览提取可对账的正向 AP；不满足正向增量要求时返回 None。"""
    candidates: list[int] = []
    for s, _, y in texts:
        if y <= 200 and (m := re.search(r"(\d+)\s*/\s*(\d+)", s)):
            cur, cap = int(m.group(1)), int(m.group(2))
            if 0 < cap <= 999 and cur <= cap + 200:
                candidates.append(cur)
        if m := re.search(r"(\d+)\s*(?:→|->)\s*(\d+)", s):
            cur, after = int(m.group(1)), int(m.group(2))
            if cur > after:
                candidates.append(cur)
    for cur in candidates:
        if expected_ap is not None:
            if cur >= expected_ap and (before_ap is None or cur > before_ap):
                return cur
        elif before_ap is not None:
            if cur >= before_ap + min_gain and cur > before_ap:
                return cur
        elif cur >= min_gain:
            return cur
    return None


def _post_refill_evidence(
    texts,
    *,
    before_ap: int | None = None,
    expected_ap: int | None = None,
    drinks: int = 1,
) -> str | None:
    """确认框提交后的正向可见证据；OCR 读空、确认框仍在、或仅见背景弹窗/模糊页面词时一律返回 None。"""
    if not texts:
        return None
    joined = [s for s, _, _ in texts]
    if any(JEWEL in s or "ジユエル" in s for s in joined):
        return None
    if _has_confirm_dialog(texts):
        return None

    # 1. 道具消耗完成提示（实机 frames/00005.jpg / 00007.jpg：「持ち物を使用しました」）
    if any(k in s for s in joined for k in ("持ち物を使用", "APを回復しました", "回復しました")):
        return "toast_used"

    # 2. 无 AP不足 提示且读取到可对账的正向 AP（如 51/100 或开局确认页 51→31 / 25→5）
    if not any("AP不足" in s or "不足しています" in s for s in joined):
        min_gain = max(1, drinks) * AP_PER_DRINK
        if _read_reconciled_ap(texts, before_ap=before_ap, expected_ap=expected_ap, min_gain=min_gain) is not None:
            return "reconciled_ap"

    return None


HIF_BUTTON_TEXT = {"main": "本戦", "qualify": "選抜試験"}
HIF_BUTTON_Y = (800, 1000)  # H.I.F 页两个大按钮的文字行（720×1280：選抜試験 / 本戦 y≈890）
OPEN_TIMEOUT = 8.0


def open_hif(shoot: Callable, click: Callable[[int, int], None], ocr: Callable, *, mode: str, try_template: Callable[[], bool] | None = None,
             sleep: Callable[[float], None] = time.sleep, clock: Callable[[], float] | None = None) -> bool:  # fmt: skip
    """在培育的 H.I.F 页点「本戦 / 選抜試験」按钮（AP 不够时游戏会弹「AP不足」）。先试 KAA 模板（try_template），没中就按 OCR 文字定位；
    OPEN_TIMEOUT 内每帧都试（页面在过场 / 刚日切换时第一帧可能还没到）。第二十七局：只截一次图、模板没中就报「没找到 H.I.F 按钮」，
    实际按钮在（日切换后多了「あさり先生のプロデュースゼミ」横幅、「イベントモード」开关，本戦 文字在 (570,890)）。"""
    if clock is None:
        from hiro.loop.pause_flag import active_clock

        clock = active_clock  # 录屏暂停期间不计时
    from hiro.produce.ops import button_text

    want = HIF_BUTTON_TEXT[mode]
    deadline = clock() + OPEN_TIMEOUT
    while True:
        img = shoot()
        if try_template is not None and try_template():
            return True
        hit = next(
            (
                b
                for t, _, b in ocr(img)
                if button_text(t, want) and HIF_BUTTON_Y[0] <= (b[1] + b[3]) / 2 <= HIF_BUTTON_Y[1]
            ),
            None,
        )
        if hit is not None:
            click((hit[0] + hit[2]) // 2, (hit[1] + hit[3]) // 2)
            return True
        if clock() >= deadline:
            return False
        sleep(0.8)


def refill(shoot: Callable, click: Callable[[int, int], None], ocr: Callable, *, extra_ap: int = 0, sleep: Callable[[float], None] = time.sleep,
           clock: Callable[[], float] | None = None, max_drinks: int = MAX_DRINKS, log: Callable[[str], None] = print) -> dict:  # fmt: skip
    """从「AP不足」弹窗开始喝 APドリンク。extra_ap：这一局之后还要用的 AP（只打选拔时本战还要 20）。
    返回 {ok, drinks, shortfall, error}。任何一步没认出来 / 出现ジュエル：点キャンセル / 閉じる，ok=False。"""
    if clock is None:
        from hiro.loop.pause_flag import active_clock

        clock = active_clock  # 录屏暂停期间不计时
    out = {"ok": False, "drinks": 0, "shortfall": None, "error": None}

    def look():
        return _texts(ocr(shoot()))

    def wait_for(pred):
        deadline = clock() + STEP_TIMEOUT
        while True:
            t = look()
            if pred(t):
                return t
            if clock() >= deadline:
                return None
            sleep(POLL)

    def wait_stable_pos(finder, extra_pred=None, *, max_delta: int = 6):
        """等待底部滑入弹窗按钮位置在连续两帧内稳定（位移 <= max_delta），防止动画中途点空。"""
        deadline = clock() + STEP_TIMEOUT
        prev_pos = None
        while True:
            t = look()
            ok_extra = True if extra_pred is None else bool(extra_pred(t))
            pos = finder(t) if ok_extra else None
            if (
                pos is not None
                and prev_pos is not None
                and abs(pos[0] - prev_pos[0]) <= max_delta
                and abs(pos[1] - prev_pos[1]) <= max_delta
            ):
                return t, pos
            prev_pos = pos
            if clock() >= deadline:
                return None, None
            sleep(POLL)

    def fail(why, texts=None):
        out["error"] = why
        texts = texts or look()
        btn = _lowest(texts, "キャンセル", min_y=CANCEL_MIN_Y) or _lowest(texts, "閉じる", min_y=CANCEL_MIN_Y)
        if btn:
            click(*btn)
        log(f"AP 补充失败：{why}，已取消")
        return out

    # 1. AP不足
    t, btn = wait_stable_pos(
        lambda ts: _lowest(ts, "回復する"),
        lambda ts: shortfall(ts) is not None,
    )
    if t is None:
        return fail("没看到「AP不足」弹窗")
    if any(JEWEL in s or "ジユエル" in s for s, _, _ in t):
        return fail("AP不足弹窗里有ジュエル字样", t)
    out["shortfall"] = gap = shortfall(t)
    if gap is None or gap <= 0:
        return fail(f"AP 缺口无效：{gap}", t)
    need = max(1, min(max_drinks, math.ceil((gap + max(0, extra_ap)) / AP_PER_DRINK)))
    if btn is None:
        return fail("AP不足弹窗没有「回復する」", t)
    click(*btn)

    # 2. AP回復 列表 → APドリンク 的「使う」（等滑入动画稳定后再点）
    t, use_btn = wait_stable_pos(drink_use_button)
    if t is None or use_btn is None:
        return fail("AP回復列表里没找到 APドリンク 的「使う」")
    click(*use_btn)

    # 3. 确认框：等滑入稳定后再加到 need 瓶，点击前重读确认框，核对无ジュエル且使用数明确等于 need 才提交
    t, _ = wait_stable_pos(
        lambda ts: _lowest(ts, "回復する", min_y=BUTTON_MIN_Y),
        lambda ts: any("APドリンクを消費" in s for s, _, _ in ts),
    )
    if t is None:
        last = look()
        if any("APドリンクを消費" in s for s, _, _ in last):
            return fail("确认框没有「回復する」", last)
        return fail("没看到「APドリンクを消費して…」确认框", last)
    for _ in range(need - 1):
        click(*PLUS_TAP)
        sleep(0.3)
    t = look()
    n = use_count(t)
    if n is not None and 0 < n < need:
        for _ in range(need - n):
            click(*PLUS_TAP)
            sleep(0.3)
    # 提交前重读当前确认框进行最终校验
    t = look()
    if not any("APドリンクを消費" in s for s, _, _ in t) or any(JEWEL in s or "ジユエル" in s for s, _, _ in t):
        return fail("确认框不是「APドリンクを消費」或出现ジュエル", t)
    n = use_count(t)
    if n is None:
        return fail("确认框读不到「使用数」，拒绝提交", t)
    if n != need or n < 1 or n > max_drinks:
        return fail(f"使用数读到 {n}，与预期 {need} 瓶不符（可能受库存或上限 {max_drinks} 限制）", t)
    before_ap, expected_ap = _confirm_ap_transition(t)
    btn = _lowest(t, "回復する", min_y=BUTTON_MIN_Y)
    if btn is None:
        return fail("确认框没有「回復する」", t)
    click(*btn)  # 只提交一次；若抛出输入冻结等异常直接向上传播，不重试

    # 4. 等待正向可见证据（消耗完成提示 / 可对账正向 AP）；OCR 读空、确认框仍在或仅有背景列表一律不判成功，禁止重复提交
    evidence: list[str | None] = [None]

    def _confirmed(ts):
        ev = _post_refill_evidence(ts, before_ap=before_ap, expected_ap=expected_ap, drinks=n)
        if ev is None:
            return False
        evidence[0] = ev
        return True

    t = wait_for(_confirmed)
    if t is None:
        out["error"] = "点击「回復する」后未观测到可确认的补药结果（结果不明），安全停止，禁止重复提交"
        log(f"AP 补充不确定：{out['error']}")
        return out
    if not _has_confirm_dialog(t) and (close := _lowest(t, "閉じる")):
        click(*close)
    out["drinks"] = n
    out["ok"] = True
    log(f"AP 补充：缺 {gap}（预留 {extra_ap}，预期 {need} 瓶），实测使用数 {n} 瓶（证据 {evidence[0]}）")
    return out
