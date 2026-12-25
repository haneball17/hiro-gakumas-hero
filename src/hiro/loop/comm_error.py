"""「通信エラー」弹窗（第二十二局本战轮间 12:26：游戏弹「通信エラー / 通信中にエラーが発生しました」，按钮 タイトルへ / リトライ；
轮间每步「8s 内轮间主画面没出现」失败重试，主循环把它判成 unknown，195s 后停机。总控点了リトライ后又弹
「通信エラー / 時間が経っているのでタイトルに戻します」，只有「閉じる」，只能回标题）。

几种（本项目安全红线：通信错误弹窗一律绝不自动点击「タイトルへ」）：
- retry：有「リトライ」按钮 → 点リトライ；问「リトライしますか?」、按钮是「キャンセル」「はい」→ 点はい；同框的「タイトルへ」不点；
- to_title：没有リトライ、只有「閉じる」（强制回标题）→ 点閉じる，抛 CommErrorToTitle，
  由 run_hif 按日期切换同一条路回首页、从「プロデュース中」续跑；
- session_expired：「別の端末でログインされたか、アクセストークンの有効期限が切れたため、タイトルへ戻ります。」，只有居中一个
  「タイトルへ」（12-05 rc013、12-08 Mac 偶像之路实机）。标题、正文、按钮各认出恰好一个、上下次序对、按钮居中、同一行没有别的字，
  再拿另一帧核对按钮位置一致（recheck），才点一次タイトルへ，然后抛 ResumeBlocked 停机。不自己 TAP TO START 重新登录：
  如果真是别的设备登录了，自动登回去会把那台设备挤下线（还可能撞上「别的设备开着的培育」）；
- manual_title：只有居中一个「タイトルへ」、但认不出是哪一款 → 不点，抛 ResumeBlocked 交给人；
- unknown：认出通信エラー、按钮都没读到（或「タイトルへ」不居中，旁边该有的リトライ 没读到）→ 不点，调用方等一会儿再停。
日付変更 / データ更新 只有タイトルへ 的框不归这里，见 hiro.loop.date_change（点タイトルへ 回首页续跑）。
输入是 OCR 结果：[(text, conf, (x1, y1, x2, y2))]（hiro.produce.ops.ocr_boxes / hiro.vision.ocr.ocr_boxes 格式），坐标是整帧坐标。
"""

from __future__ import annotations

import logging
import time
from collections.abc import Callable

from hiro.loop.date_change import DateChanged
from hiro.loop.errors import ResumeBlocked
from hiro.vision.textnorm import contains, fold

logger = logging.getLogger(__name__)

TITLE_HINTS = ("通信エラー", "通信工ラー")  # OCR 偶尔把「エ」读成「工」
ZH_TITLE_HINTS = ("通信错误", "网络错误", "网路错误", "通信錯誤", "網路錯誤")
RETRY = "リトライ"
ZH_RETRY = "重试"
CLOSE = "閉じる"
ZH_CLOSE = "关闭"
YES = "はい"  # 「リトライしますか?」框的确认按钮（OCR 会带上按钮图标，读成「✓はい」等）
TO_TITLE_BUTTON = "タイトルへ"  # 绝不点（本项目安全红线；LLM 兜底同样一律不点）
# 登录失效款的正文（实机两行：「…アクセストークンの有効」/「期限が切れたため、タイトルへ戻ります。」，OCR 会把「タ」读成「夕」、
# 「へ」读成「べ」）：三段关键句都要在，拼起来的正文不能比原句长太多（多出来的是别的内容，不是这一款）
EXPIRED_BODY = "別の端末でログインされたか、アクセストークンの有効期限が切れたため、タイトルへ戻ります。"
EXPIRED_KEYS = ("別の端末でログイン", "アクセストークン", "有効期限が切れた")
SCREEN_CX = 360  # 竖屏 720 宽的中线；只有一个按钮时它居中
CENTER_TOL = 60  # 两个按钮时タイトルへ 在 x≈238（左边那个），离中线 120 多
SAME_BUTTON_PX = 12  # 两帧「タイトルへ」中心差不超过这么多算同一个位置
ROW_PX = 40  # 和按钮中心上下差这么多以内的字算同一行（另一个按钮）

ZH_YES = "是"
TO_TITLE_BUTTON = "タイトルへ"  # 绝不点
ZH_TO_TITLE_BUTTONS = ("返回标题", "返回標題", "回到标题", "回到標題", "标题", "標題")
RETRY_SETTLE = 3.0
EXPIRED_STOP = (
    "游戏提示登录已失效（别的设备登录了这个账号，或登录过期），按安全红线未点击「タイトルへ」，已直接停下，没有自动重新登录。"
    "请先确认没有别的设备在用这个账号，再在游戏里重新登录，然后点「重试」接着原来的培育"
)
MANUAL_TITLE_STOP = (
    "游戏弹出了通信错误框（通信エラー），只有「タイトルへ」一个按钮，但认不出是哪一种，没有点、已停下。"
    "请在游戏里自己点「タイトルへ」并重新登录，确认能正常进游戏后点「重试」接着原来的培育"
)


class CommErrorToTitle(DateChanged):
    """通信エラー 只能回标题：已点「閉じる」，run_hif 应从标题回首页续跑同一局（与日期切换同路）。"""


def _norm(t: str) -> str:
    return t.replace(" ", "").replace("　", "")


def _norm_zh(t: str) -> str:
    from hiro.vision.localify_dict import normalize_display_text

    return normalize_display_text(t, field_scope="dialog")[0].replace(" ", "")


def _center(b) -> tuple[int, int]:
    return (b[0] + b[2]) // 2, (b[1] + b[3]) // 2


from hiro.loop.errors import ResumeBlocked
from hiro.vision.textnorm import contains, fold

SCREEN_CX = 360
CENTER_TOL = 60
SAME_BUTTON_PX = 12
ROW_PX = 40
EXPIRED_BODY = "別の端末でログインされたか、アクセストークンの有効期限が切れたため、タイトルへ戻ります。"
EXPIRED_KEYS = ("別の端末でログイン", "アクセストークン", "有効期限が切れた")
EXPIRED_STOP = (
    "游戏提示登录已失效（别的设备登录了这个账号，或登录过期），按安全红线未点击「タイトルへ」，已直接停下，没有自动重新登录。"
    "请先确认没有别的设备在用这个账号，再在游戏里重新登录，然后点「重试」接着原来的培育"
)
MANUAL_TITLE_STOP = (
    "游戏弹出了通信错误框（通信エラー），只有「タイトルへ」一个按钮，但认不出是哪一种，没有点、已停下。"
    "请在游戏里自己点「タイトルへ」并重新登录，确认能正常进游戏后点「重试」接着原来的培育"
)


def _is_header(t: str) -> bool:
    return any(h in t for h in TITLE_HINTS) or ("通信" in t and ("エラー" in t or "工ラー" in t))


def _is_title_button(t: str) -> bool:
    return contains(t, TO_TITLE_BUTTON) and len(fold(t)) <= len(TO_TITLE_BUTTON) + 2


def _title_only(texts) -> tuple[int, int] | None:
    head = next((b for t, b in texts if _is_header(t)), None)
    buttons = [b for t, b in texts if _is_title_button(t) and (head is None or b[1] > head[3])]
    if len(buttons) != 1:
        return None
    cx, cy = _center(buttons[0])
    if abs(cx - SCREEN_CX) > CENTER_TOL:
        return None
    if any(abs(_center(b)[1] - cy) <= ROW_PX and b is not buttons[0] for _, b in texts):
        return None
    return cx, cy


def _session_expired(texts) -> tuple[int, int] | None:
    button = _title_only(texts)
    headers = [b for t, b in texts if _is_header(t) and len(fold(t)) <= len(TITLE_HINTS[0]) + 2]
    if button is None or len(headers) != 1:
        return None
    head = headers[0]
    btn = next(b for t, b in texts if _is_title_button(t) and _center(b) == button)
    body = [(t, b) for t, b in texts if b[1] >= head[3] and b[3] <= btn[1] and not _is_header(t)]
    if not body:
        return None
    joined = "".join(t for t, _ in sorted(body, key=lambda tb: (tb[1][1], tb[1][0])))
    if not all(contains(joined, k) for k in EXPIRED_KEYS) or len(fold(joined)) > len(EXPIRED_BODY) + 4:
        return None
    return button


def same_title_button(first: dict | None, second: dict | None) -> bool:
    a = (first or {}).get("title_button") if (first or {}).get("kind") == "session_expired" else None
    b = (second or {}).get("title_button") if (second or {}).get("kind") == "session_expired" else None
    return bool(a and b and max(abs(a[0] - b[0]), abs(a[1] - b[1])) <= SAME_BUTTON_PX)


def comm_error(boxes, *, locale: str | None = None) -> dict | None:
    """认出通信エラー框 → {kind: retry | to_title | unknown, retry, close}（按钮中心，没有为 None）；不是返回 None。
    zh-CN 模式复用 H2 简繁规整并要求重试/关闭按钮唯一，绝不点返回标题 / 返回標題。"""
    from hiro.devices.dmm_locale import resolve_dmm_locale

    eff = resolve_dmm_locale(locale)
    texts = [(_norm(t), b) for t, _, b in boxes]
    if eff == "zh-CN":
        norm_texts = [(_norm_zh(t), b) for t, _, b in boxes]
        is_comm = any(
            any(h in t for h in TITLE_HINTS)
            or ("通信" in t and ("エラー" in t or "工ラー" in t))
            or any(h in nt for h in ("通信错误", "网络错误", "网路错误"))
            or ("通信" in nt and "错误" in nt)
            for (t, _), (nt, _) in zip(texts, norm_texts)
        )
        if not is_comm:
            return None
        # 重试候选按钮：严格排除说明句、问句、以及含「标题/タイトル」的框
        retry_hits = [
            (nt, b)
            for (t, _), (nt, b) in zip(texts, norm_texts)
            if (ZH_RETRY in nt or RETRY in t)
            and not contains(t, TO_TITLE_BUTTON)
            and not any(w in nt for w in ("标题", "タイトル", "请", "是否", "?", "？", "ください", "しますか"))
            and (nt.endswith(ZH_RETRY) or t.endswith(RETRY))
            and len(nt) <= len(RETRY) + 2
        ]
        # 按钮必须唯一（重复/重叠/歧义框时拒绝点击）
        retry = _center(retry_hits[0][1]) if len(retry_hits) == 1 else None
        if retry is None and len(retry_hits) == 0:
            ask_retry = any(
                (ZH_RETRY in nt and ("是否" in nt or "吗" in nt)) or (RETRY in t and "しますか" in t)
                for (t, _), (nt, _) in zip(texts, norm_texts)
            )
            if ask_retry:
                yes_hits = [
                    (nt, b)
                    for (t, _), (nt, b) in zip(texts, norm_texts)
                    if (nt.lstrip("✓✔○・• ") == ZH_YES and "不是" not in nt and nt != "否")
                    or (t.endswith(YES) and len(t) <= len(YES) + 2)
                ]
                if len(yes_hits) == 1:
                    retry = _center(yes_hits[0][1])
        close_hits = [
            (nt, b)
            for (t, _), (nt, b) in zip(texts, norm_texts)
            if (nt.endswith(ZH_CLOSE) or t.endswith(CLOSE))
            and not any(w in nt for w in ("标题", "タイトル"))
            and len(nt) <= len(CLOSE) + 2
        ]
        close = _center(close_hits[0][1]) if len(close_hits) == 1 else None
        if len(retry_hits) > 1 or len(close_hits) > 1:
            return {"kind": "unknown", "retry": None, "close": None}
        kind = "retry" if retry else "to_title" if close else "unknown"
        return {"kind": kind, "retry": retry, "close": close}

    if not any(
        any(h in t for h in TITLE_HINTS) or ("通信" in t and ("エラー" in t or "工ラー" in t)) for t, _ in texts
    ):
        return None
    # 按钮是「リトライ」短字（OCR 会多读按钮图标成「くリトライ」）；E209「アセット取得に失敗」的说明句「通信環境の良い場所でリトライしてください」
    # 也含リトライ，排在按钮上面，原来先命中它、点了 10 次说明文字都没重试（11-19）。先找以リトライ结尾的短字，说明句不点
    # 问句「リトライしますか?」也不是按钮：这种框的按钮是「キャンセル」/「はい」，点「はい」（11-28 DMM：FBR_ERR_IDLE_TIMEOUT，
    # 原来点了 10 次问句文字都没重试，停机）
    cands = [(t, b) for t, b in texts if RETRY in t and not contains(t, TO_TITLE_BUTTON) and "ください" not in t
             and "しますか" not in t and "?" not in t and "？" not in t]  # fmt: skip
    button = [(t, b) for t, b in cands if t.endswith(RETRY) and len(t) <= len(RETRY) + 2]
    retry = next((_center(b) for t, b in (button or cands)), None)
    if retry is None and any(RETRY in t and "しますか" in t for t, _ in texts):
        retry = next((_center(b) for t, b in texts if t.endswith(YES) and len(t) <= len(YES) + 2), None)
    close = next((_center(b) for t, b in texts if t.endswith(CLOSE)), None)
    kind = "retry" if retry else "to_title" if close else "unknown"
    title_button = None
    if kind == "unknown" and (title_button := _session_expired(texts)) is not None:
        kind = "session_expired"
    elif kind == "unknown" and _title_only(texts) is not None:
        kind = "manual_title"
    return {"kind": kind, "retry": retry, "close": close, "title_button": title_button}


def handle(
    boxes,
    click: Callable[[int, int], None],
    *,
    sleep: Callable[[float], None] = time.sleep,
    recheck: Callable[[], list] | None = None,
    locale: str | None = None,
) -> str | None:
    """按 OCR 结果处理通信エラー（本项目安全红线：绝不自动点击「タイトルへ」）：
    retry 点リトライ并等一下，返回 "retry"；to_title 点閉じる并抛 CommErrorToTitle；
    session_expired/manual_title 不点并直接抛 ResumeBlocked（recheck 仅保留调用签名兼容）；
    认出但按钮没读到返回 "unknown"。"""
    del recheck
    e = comm_error(boxes, locale=locale)
    if e is None:
        return None
    if e["kind"] == "retry":
        logger.warning("通信エラー：点「リトライ / 重试」%s", e["retry"])
        click(*e["retry"])
        sleep(RETRY_SETTLE)
        return "retry"
    if e["kind"] == "to_title":
        logger.warning("通信エラー（只能回标题）：点「閉じる / 关闭」%s，回首页续跑", e["close"])
        click(*e["close"])
        sleep(RETRY_SETTLE)
        raise CommErrorToTitle("通信エラー：タイトルに戻ります")
    if e["kind"] == "session_expired":
        # 本项目安全红线：通信错误/登录失效绝不自动点击「タイトルへ」，直接停机交给人处理
        logger.warning("通信エラー（登录失效）：按安全红线不点「タイトルへ」，直接停机")
        raise ResumeBlocked(EXPIRED_STOP)
    if e["kind"] == "manual_title":
        logger.warning("通信エラー：只有「タイトルへ」，认不出是哪一款，不点，停机")
        raise ResumeBlocked(MANUAL_TITLE_STOP)
    logger.warning("通信エラー框认出了，但没读到唯一的「リトライ/重试」/「閉じる/关闭」，不点")
    return "unknown"
