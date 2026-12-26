"""中断层：每一拍判页之前先过一遍，按优先级（去 KAA 设计稿 §3.4）。

每个中断是 fn(frame, rt) -> str | None：处理了返回一句说明（主循环下一拍重截），不是它管的返回 None；
要停机就抛 ResumeBlocked（维护 / 被踢 / 破弃框 / 认不出按钮的红线框），要回首页续跑就抛 DateChanged / CommErrorToTitle。
rt 是 hiro.runtime.loop.Runtime：rt.device（带危险点击拦截）、rt.screen、rt.sleep。

这里的几种都是带橙黄标题条的弹窗，先看像素（frame.has_dialog，约 20 ms），有弹窗才整帧 OCR；没弹窗的画面这一层不花 OCR 时间。
剧情 SKIP、横屏 LIVE、引导框等非弹窗的中断由页面层接（新主循环迁移时补进来）。
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from typing import Any

from hiro.loop import comm_error, date_change, skip_settings
from hiro.loop.errors import ResumeBlocked
from hiro.vision.ocr import screen_texts

logger = logging.getLogger(__name__)

# 维护进行中 / 别处登录被踢：用户 11-14 定直接停机，不重试、不等待。宁窄勿宽：登录后的「メンテナンスのお知らせ」（预告）
# 不能停，所以只认进行中的说法，或者标题就是「メンテナンス」的弹窗。还没有实机样本，碰到新说法再补（配实机帧当用例）。
STOP_WORDS = ("メンテナンス中", "メンテナンスを実施", "他の端末でログイン", "別の端末でログイン")
# 「通信エラー / 別の端末でログインされたか、アクセストークンの有効期限が切れたため、タイトルへ戻ります。」只有「タイトルへ」
# （12-05 rc013 偶像之路：comm 认出框读不到リトライ / 閉じる，返回 unknown 当成已处理，stop_notice 轮不到，空转 10 多分钟）。
# 认全了是 comm_error 的 session_expired（两帧核对后点一次タイトルへ 再停）；这里只管认不全、按钮也没读到的：不点、直接停
KICK_WORDS = ("他の端末でログイン", "別の端末でログイン", "アクセストークン")
# 标题页「確認：機種変更をした場合は、データ連携をしてアプリの再起動をお願いします。アプリを再起動してもゲームを開始できない場合は…
# お問い合わせ」（閉じる / お問い合わせ）：本机的登录已经失效，点開始就弹，重启游戏也一样（N240，12-06 Mac 重启后）。
# 两个词都在才算（只有「データ連携」的是标题页的按钮）
RELINK_WORDS = ("機種変更", "データ連携")


TAP_GAP_S = 1.5  # 同一个中断点了同一个框之后，这么久之内框还在就不再点（框淡出要时间：カスタマイズ確認 0.5 秒点了两次「決定」，h10 11-15）
CONFIRM_FADE_S = (
    8.0  # 点过「決定」之后这么久内框还在、按钮读不到，当成框在淡出（DMM 有时 3–4 秒才响应，qualifyz3 11-18）
)


def _recently(rt, key: str, gap: float = TAP_GAP_S) -> bool:
    last = getattr(rt, "_interrupt_tap", None)
    now = rt.clock() if callable(getattr(rt, "clock", None)) else 0.0
    return last is not None and last[0] == key and now - last[1] < gap


def _tapped(rt, key: str) -> None:
    rt._interrupt_tap = (key, rt.clock() if callable(getattr(rt, "clock", None)) else 0.0)


def _cancel(frame):
    return next((t for t in frame.texts if "キャンセル" in t.text), None)


def red_line(frame, rt) -> str | None:
    """危险弹窗（リタイア 确认、培育数据破棄、其他设备进行中）：只点唯一安全的キャンセル/取消。
    破棄/其他设备框点完交接并停机（是否破弃由用户决定）；找不到唯一安全取消按钮就停机不点。"""
    if not frame.has_dialog or (d := frame.dialog) is None or not d["danger"]:
        return None
    from hiro.devices.dmm_locale import resolve_dmm_locale

    eff_locale = resolve_dmm_locale(getattr(frame, "locale", None))
    if eff_locale == "zh-CN":
        from hiro.runtime.opening import _unique_safe_cancel

        cancel = _unique_safe_cancel(frame, locale="zh-CN")
        if cancel is None:
            raise ResumeBlocked(f"中文危险弹窗「{d['title']}」：未读到唯一安全的取消/关闭按钮，不点，停机")
        rt.device.tap(*cancel.rect.center)
        if d.get("kind") in ("data_discard", "other_device"):
            if callable(getattr(rt, "begin_handoff", None)):
                rt.begin_handoff("other_device_discard")
            raise ResumeBlocked(
                f"游戏提示「{d['title']}」（破棄 / 在其他设备有进行中的培育）：已点「{cancel.text}」，是否破弃由用户决定"
            )
        return f"中文危险弹窗「{d['title']}」：点「{cancel.text}」"
    cancel = _cancel(frame)
    if cancel is None:
        raise ResumeBlocked(f"危险弹窗「{d['title']}」：没读到「キャンセル」，不点，停机")
    rt.device.tap(*cancel.rect.center)
    if d["kind"] == "data_discard":
        raise ResumeBlocked(
            f"游戏提示「{d['title']}」（其他端末有进行中的培育）：已点「キャンセル」，是否破弃由用户决定"
        )
    return f"危险弹窗「{d['title']}」：点キャンセル"


COMM_RETRY_MAX = 10  # 通信エラー 连着点リトライ 这么多次还在就停机报警（11-17 Mac：10 分钟点了 162 次，没上限）
COMM_RETRY_MAX_S = 300.0  # 或者从第一次点起这么久还在
COMM_RESET_S = 60.0  # 这么久没再见到通信エラー 才重新计数（两次之间是读取画面，不能每拍清零）
COMM_UNKNOWN_MAX_S = 120.0  # 认出通信エラー、两种按钮都读不到，这么久还在就存帧停机（原来一直不点也不停）


def _comm_frame(rt, f) -> str | None:
    """停机前存一帧：有对局记录（trace）存进 trace；扫描等没有 trace 的任务存进任务目录 stop/（N295：原来这类任务一律「帧 None」）。"""
    try:
        if getattr(rt, "session", None) is not None:
            return rt.session.trace.save_frame(rt.session.trace.next_seq(), f.img)
    except Exception:  # noqa: BLE001
        pass
    return save_stop_frame(f.img, "comm")


def save_stop_frame(img, tag: str, env=None) -> str | None:
    """没有 trace 的任务（扫描 / 读首页数值等）停机时把画面存进任务目录 stop/<tag>-<时间>.jpg，返回路径；
    任务目录按任务服务设的 HIRO_LIVE_DIR（<任务目录>/live）找，没设（命令行直接跑）或存不下来返回 None。"""
    import os
    import time
    from pathlib import Path

    import cv2

    live = (os.environ if env is None else env).get("HIRO_LIVE_DIR")
    if not live or img is None:
        return None
    try:
        d = Path(live).parent / "stop"
        d.mkdir(parents=True, exist_ok=True)
        path = d / f"{tag}-{time.strftime('%Y%m%d-%H%M%S')}.jpg"
        return str(path) if cv2.imwrite(str(path), img, [cv2.IMWRITE_JPEG_QUALITY, 90]) else None
    except Exception:  # noqa: BLE001  存帧失败不能盖掉停机原因
        return None


def _shot_note(shot: str | None) -> str:
    # 「（截图在 …）」：任务的出错原因（jobs.failure_reason 的 _SHOT_SUFFIX）会去掉这段，路径只留在日志里，原因不被截断（#521 review）
    return f"（截图在 {shot}）" if shot else ""


def _comm_title_y(frame) -> int | None:
    """「通信エラー」字样在一条弹窗标题条上（字的那几行橙黄占比 ≥ HEADER_MIN_FRAC、字下方紧接白色正文框）时返回字的中线 y。"""
    from hiro.vision import pages

    import cv2

    title_hints = comm_error.TITLE_HINTS + comm_error.ZH_TITLE_HINTS
    for t in frame.texts:
        if not any(h in t.text.replace(" ", "") for h in title_hints):
            continue
        y1, y2 = int(t.rect.y1), int(t.rect.y2)
        band = frame.img[max(0, y1) : max(y1 + 1, y2), pages.HEADER_X[0] : pages.HEADER_X[1]]
        hsv = cv2.cvtColor(band, cv2.COLOR_BGR2HSV)
        frac = float(
            ((hsv[:, :, 0] >= 8) & (hsv[:, :, 0] <= 30) & (hsv[:, :, 1] >= 110) & (hsv[:, :, 2] >= 190)).mean()
        )
        if frac >= pages.HEADER_MIN_FRAC and any(pages._white_body(frame.img, y) for y in range(y2, y2 + 40, 4)):
            return (y1 + y2) // 2
    return None


def comm(frame, rt) -> str | None:
    """通信エラー（hiro.loop.comm_error）：有リトライ 只点リトライ；只能回标题时点閉じる并抛 CommErrorToTitle；
    登录失效款（session_expired）按安全红线不点「タイトルへ」，存帧直接停机（ResumeBlocked），不重新登录；
    只有「タイトルへ」但认不出款式（manual_title）不点、存帧停机。
    点之前确认弹窗确实在：标题条读出来是通信エラー、リトライ 在标题条下面，重截一帧还在同一个位置（11-17：リトライ 的位置 (299,1019)
    在首页上靠近「プロデュース中」）。连着点 COMM_RETRY_MAX 次 / COMM_RETRY_MAX_S 秒还在：存帧、停机报警。"""
    if not frame.has_dialog:
        return None
    from hiro.devices.dmm_locale import resolve_dmm_locale

    frame_locale = getattr(frame, "locale", None)
    eff_locale = resolve_dmm_locale(frame_locale)
    e = comm_error.comm_error(frame.boxes, locale=frame_locale)
    if e is None:
        return None
    d = frame.dialog or {}
    title_hints = comm_error.TITLE_HINTS + (comm_error.ZH_TITLE_HINTS if eff_locale == "zh-CN" else ())
    if d.get("kind") != "comm_error" and not any(h in (d.get("title") or "") for h in title_hints):
        # 加载画面整片橙黄时，按钮下方的橙色底也像一条「标题条」，排在真标题条下面被当成最上层弹窗（11-20 账号 2 LOADING 页，
        # E209 没点リトライ，180 s 停机）。这时直接核对「通信エラー」字样本身在不在一条标题条上：字所在的行是橙黄、正下方是白色正文框
        y = _comm_title_y(frame)
        if y is None:
            return None  # 画面上有「通信」字样，但不在弹窗标题条上：不点
        d = {"kind": "comm_error", "y": y}
    if e["kind"] == "retry" and d.get("y") is not None and e["retry"][1] <= d["y"]:
        return None  # 「リトライ」不在这个弹窗里（在标题条上面）
    if e["kind"] == "to_title" and d.get("y") is not None and e["close"][1] <= d["y"]:
        return None  # 「閉じる」不在这个弹窗里（在标题条上面）
    f2 = rt.screen.shot()  # 重截核对：弹窗还在、按钮没挪（也不允许左右交换）
    f2_locale = getattr(f2, "locale", frame_locale)
    e2 = comm_error.comm_error(f2.boxes, locale=f2_locale) if f2.has_dialog else None
    retry_moved = bool(
        e["retry"]
        and (
            e2 is None
            or e2["retry"] is None
            or abs(e2["retry"][0] - e["retry"][0]) > 20
            or abs(e2["retry"][1] - e["retry"][1]) > 20
        )
    )
    close_moved = bool(
        e["kind"] == "to_title"
        and e["close"]
        and (
            e2 is None
            or e2["close"] is None
            or abs(e2["close"][0] - e["close"][0]) > 20
            or abs(e2["close"][1] - e["close"][1]) > 20
        )
    )
    if e2 is None or e2["kind"] != e["kind"] or retry_moved or close_moved:
        return "通信エラー：重截时弹窗不在了 / 变了，这一拍不点"
    if e2["kind"] == "session_expired":
        # 本项目安全红线：登录失效弹窗绝不点「タイトルへ」，存帧并直接停机
        shot = _comm_frame(rt, f2)
        raise ResumeBlocked(comm_error.EXPIRED_STOP + _shot_note(shot))
    if e2["kind"] == "manual_title":
        shot = _comm_frame(rt, f2)
        raise ResumeBlocked(comm_error.MANUAL_TITLE_STOP + _shot_note(shot))
    if e2["kind"] == "retry":
        now = rt.clock() if callable(getattr(rt, "clock", None)) else 0.0
        st = getattr(rt, "_comm_retry", None)  # (第一次, 最近一次, 次数)
        if st is not None and now - st[1] > COMM_RESET_S:
            st = None
        n = (st[2] if st else 0) + 1
        first = st[0] if st else now
        if n > COMM_RETRY_MAX or now - first > COMM_RETRY_MAX_S:
            shot = _comm_frame(rt, f2)
            # N295（12-09 MuMu 断网实测）：原来是「通信エラー 点了 10 次リトライ（40s）还在，停机（帧 None）」，玩家看不懂该做什么
            raise ResumeBlocked(
                f"游戏连不上服务器（通信エラー）：自动点了 {n - 1} 次「リトライ」、{now - first:.0f} 秒还是失败，已停下。"
                f"请检查网络（Wi-Fi、代理或加速器），确认游戏能正常联网后点「重试」{_shot_note(shot)}"
            )
        rt._comm_retry = (first, now, n)
    if e2["kind"] == "unknown":
        kick = next((t.text for t in f2.texts if any(w in t.text.replace(" ", "") for w in KICK_WORDS)), None)
        # 被别的设备挤下线 / 登录过期，但框没认全（按钮没读到等，认全了是上面的 session_expired）：不点「タイトルへ」，
        # 也不自己重新登录（会把另一台设备挤下线）
        if kick is not None:
            raise ResumeBlocked(
                f"账号在别的设备登录了，或登录已过期，游戏要回标题：「{kick}」。已停下，没点「タイトルへ」、"
                "也没重新登录；确认没有别的设备在用这个账号后，从首页重新开始"
            )
        now = rt.clock() if callable(getattr(rt, "clock", None)) else 0.0
        st = getattr(rt, "_comm_unknown", None)  # (第一次, 最近一次)
        if st is not None and now - st[1] > COMM_RESET_S:
            st = None
        first = st[0] if st else now
        if now - first > COMM_UNKNOWN_MAX_S:
            shot = _comm_frame(rt, f2)
            raise ResumeBlocked(
                f"游戏弹出了通信错误框（通信エラー），{now - first:.0f} 秒都没找到「リトライ」/「閉じる」按钮，已停下。"
                f"请在游戏里手动关掉这个框、确认能正常联网后点「重试」{_shot_note(shot)}"
            )
        rt._comm_unknown = (first, now)
    r = comm_error.handle(f2.boxes, rt.device.tap, sleep=rt.sleep, locale=f2_locale)
    return f"通信エラー：{r}" if r else None


def stop_notice(frame, rt) -> str | None:
    """维护 / 被踢下线：停机，写清原因。"""
    if not frame.has_dialog:
        return None
    title = (frame.dialog or {}).get("title") or ""
    hit = next((t.text for t in frame.texts if any(w in t.text for w in STOP_WORDS)), None)
    if hit is None and title.startswith("メンテナンス") and "お知らせ" not in title:
        hit = title
    if hit is not None:
        raise ResumeBlocked(f"游戏维护 / 被踢下线：「{hit}」，停机（不重试）")
    joined = "".join(t.text.replace(" ", "") for t in frame.texts)
    if all(w in joined for w in RELINK_WORDS):
        # N240：原来没有处理器，交 LLM 兜底点了两次「閉じる」后停，只说「DIALOG 页认不出」
        raise ResumeBlocked(
            "游戏的登录失效了：标题页提示「機種変更をした場合は、データ連携をしてアプリの再起動を…」，点开始进不去。"
            "请在游戏标题页点「データ連携」，用这个账号的万代 ID 重新连上（确认框里核对プロデューサーID），再从首页开局；"
            "初星助手不替你做データ連携"
        )
    return None


def date_changed(frame, rt) -> str | None:
    """日期切换 / 数据更新（日本时间凌晨 5 点）：抛 DateChanged，run_hif 回首页从「プロデュース中」续跑。"""
    if frame.has_dialog and date_change.date_change_button(frame.boxes) is not None:
        raise date_change.DateChanged("日付変更")
    return None


def settings(frame, rt) -> str | None:
    """演出スキップ / 早送り / ボイス 等设置框：按用户设置勾选后点決定（hiro.loop.skip_settings）。"""
    if not frame.has_dialog:
        return None

    def ocr(img):
        return [(t.text, t.conf, tuple(t.rect)) for t in screen_texts(img)]

    r = skip_settings.handle(
        frame.boxes, shoot=lambda: rt.screen.shot().img, ocr=ocr, click=rt.device.tap, sleep=rt.sleep
    )
    return f"设置框 {r['kind']}" if r else None


def customize_confirm(frame, rt) -> str | None:
    """P 道具定制三选一选完、点了「受け取る」后游戏弹的「カスタマイズ確認」（「以下のPアイテムにカスタマイズを実行します」）：点右下「決定」。
    选哪个已经由 SELECT_PITEM 的决策定了，这里只是确认（旧主循环由 KAA 自动确认；框上勾了「次回以降表示しない」就不再弹）。
    只认 P 道具定制（正文带「Pアイテム」），特別指導的「カスタマイズ実行確認」由它自己的执行器处理。读不到「決定」停机。"""
    if not frame.has_dialog or (d := frame.dialog) is None or d["kind"] != "customize_confirm":
        return None
    if not any(
        "pアイテム" in t.text.lower() for t in frame.texts
    ):  # RapidOCR 小窗口会读成小写「pアイテム」（qualifyz3 11-18）
        return None
    if _recently(rt, "customize_confirm"):
        return f"P 道具定制确认「{d['title']}」：刚点过「決定」，等框关"
    btn = next(
        (t for t in frame.texts if t.text.strip() == "決定" and t.rect.center.x > 360 and t.rect.center.y > 1000), None
    )
    if btn is None:
        if _recently(rt, "customize_confirm", CONFIRM_FADE_S):
            return f"P 道具定制确认「{d['title']}」：点过「決定」，按钮已读不到，等框关"
        raise ResumeBlocked(f"P 道具定制确认框「{d['title']}」：没读到「決定」，不点，停机")
    rt.device.tap(*btn.rect.center)
    _tapped(rt, "customize_confirm")
    return f"P 道具定制确认「{d['title']}」：点「決定」"


# 教程框（新账号 / 新赛季第一次进 H.I.F 弹，「H.I.F開幕!」「3回の選抜試験を突破しよう」「スター性を獲得しよう」…）：
# 白底大卡片（x 27–693）+ 卡片下面一排页码点（当前页是橙色菱形，y≈1068）+ 底部正中只有一个按钮「次へ」/「閉じる」（y≈1160）。
# 没有橙黄标题条，走不到 has_dialog：先看像素（左右两条白边、页码点那一带白底里有少量橙色），对上了才 OCR 底部按钮。
TUTORIAL_EDGE_WHITE = (
    0.98  # 卡片左右白边（x 32–60 / 662–688，y 160–1100）白色比例：教程框 0.995–1.0；声音设置页 0.976、其他全屏页更低
)
TUTORIAL_DOT_ORANGE = (30, 200)  # 页码点那一带（y 1040–1100）的橙色像素：教程框 81–84；声音设置页的橙色滑条 379
TUTORIAL_BAND_WHITE = 0.97  # 同一带的白色比例：教程框 0.993；声音设置页 0.929
TUTORIAL_BUTTONS = ("次へ", "閉じる")


def _tutorial_card(img) -> bool:
    import cv2
    import numpy as np

    if img is None or img.shape[:2] != (1280, 720):
        return False
    hsv = cv2.cvtColor(img[150:1110], cv2.COLOR_BGR2HSV)

    def white(x1, x2, y1, y2):
        b = hsv[y1 - 150 : y2 - 150, x1:x2]
        return float(((b[..., 1] < 25) & (b[..., 2] > 235)).mean())

    if white(32, 60, 160, 1100) < TUTORIAL_EDGE_WHITE or white(662, 688, 160, 1100) < TUTORIAL_EDGE_WHITE:
        return False
    band = hsv[1040 - 150 : 1100 - 150, 70:650]
    orange = int(
        np.count_nonzero((band[..., 0] >= 5) & (band[..., 0] <= 22) & (band[..., 1] > 120) & (band[..., 2] > 200))
    )
    return (
        TUTORIAL_DOT_ORANGE[0] <= orange <= TUTORIAL_DOT_ORANGE[1] and white(70, 650, 1030, 1100) >= TUTORIAL_BAND_WHITE
    )


def tutorial(frame, rt) -> str | None:
    """教程框：点底部唯一的按钮（次へ / 閉じる）。底部那一带读到的不是正好一个、或者不是这两个字，不点（交给判页 / 看门狗）。"""
    import re

    if not _tutorial_card(frame.img):
        return None
    # 按钮左边的「→」「×」图标会被读成单独的一个框：只数带假名 / 汉字的。按钮在底部正中：
    # 右下角菜单图标「≡」会被 Vision（macOS 27.2.1）读成汉字「三」，只看中间那一段（A16）
    bottom = [
        (w, t)
        for t in frame.texts
        if 1120 <= t.rect.center.y <= 1200
        and 160 <= t.rect.center.x <= 560
        and (w := re.sub(r"[^\u3040-\u30ff\u4e00-\u9fff]", "", t.text))
    ]
    if len(bottom) != 1 or bottom[0][0] not in TUTORIAL_BUTTONS:
        return None
    word, btn = bottom[0]
    if _recently(rt, f"tutorial:{word}"):
        return f"教程框：刚点过「{word}」，等换页"
    rt.device.tap(*btn.rect.center)
    _tapped(rt, f"tutorial:{word}")
    return f"教程框：点「{word}」"


def reroll_confirm(frame, rt) -> str | None:
    """「スキルカード再抽選確認」开着（选卡处理器点了再抽選后进程停了、续跑时框已经在；或在页面之间撞上）：点「再抽選する」；
    框上有ジュエル等消耗字样点キャンセル，读不到キャンセル 停机。「次回以降表示しない」勾着也每次刷新都弹（协调 11-14）。"""
    from hiro.produce.ops import reroll_confirm_action

    if not frame.has_dialog or "再抽選確認" not in ((frame.dialog or {}).get("title") or ""):
        return None
    act = reroll_confirm_action(frame.texts)
    if act is None:
        return None
    kind, hit_raw, cost = act
    hit: Any = hit_raw
    if _recently(rt, "reroll_confirm"):
        return "再抽選确认框：刚点过，等框关"
    if kind == "cost":
        if hit is None:
            raise ResumeBlocked(f"再抽選确认框上有消耗字样「{cost}」，又没读到キャンセル：不点，停机")
        rt.device.tap(*hit.rect.center)
        _tapped(rt, "reroll_confirm")
        return f"再抽選确认框有消耗字样「{cost}」：点キャンセル"
    if hit is None:
        return None
    rt.device.tap(*hit.rect.center)
    _tapped(rt, "reroll_confirm")
    return f"再抽選确认框：点「{hit.text}」"


# 成就达成提示条（「手札の多さが武器 / 花海 咲季のPアイドルを合計5種類入手 ✓」）：白色圆角横条盖在画面顶部（y 36–150），
# 开局第 1 步的页头被它挡住认不出（Mac 11-16）。几秒后自己消失：不点（点了可能跳到成就页），这一拍当「处理过」等它走。
# 判据：横条上下两段白（x 120–580，y 40–56 / 124–146 白色比例 ≥ 0.9）+ 右边蓝色对勾（x 590–665，y 60–130 蓝像素 ≥ 150）。
# fixtures + Mac 实机帧 699 张里只有两张成就帧命中（517 个蓝像素）。
TOAST_MAX_S = 20.0  # 一直在超过这么久就不再当中断（交回判页 / 看门狗，防真卡住时死等）


def _achievement_toast(img) -> bool:
    import cv2
    import numpy as np

    if img is None or img.shape[:2] != (1280, 720):
        return False
    hsv = cv2.cvtColor(img[:170], cv2.COLOR_BGR2HSV)

    def white(y1, y2):
        b = hsv[y1:y2, 120:580]
        return float(((b[..., 1] < 25) & (b[..., 2] > 235)).mean())

    if white(40, 56) < 0.9 or white(124, 146) < 0.9:
        return False
    chk = hsv[60:130, 590:665]
    return (
        int(np.count_nonzero((chk[..., 0] >= 95) & (chk[..., 0] <= 118) & (chk[..., 1] >= 120) & (chk[..., 2] >= 180)))
        >= 150
    )


def achievement_toast(frame, rt) -> str | None:
    """成就达成提示条盖住页头：不点，等它自己消失（连续 TOAST_MAX_S 秒还在就不再拦）。"""
    now = rt.clock() if callable(getattr(rt, "clock", None)) else 0.0
    if not _achievement_toast(frame.img):
        rt._toast_since = None
        return None
    since = getattr(rt, "_toast_since", None)
    if since is None:
        rt._toast_since = since = now
    if now - since >= TOAST_MAX_S:
        return None
    return "成就提示条盖住页头：等它消失"


# 主页通知（Mac 11-17：重启、重新数据连携后续跑，主页一连弹 5 个「親愛度STEP3解放」，每个偶像一个，后面跟「使用期限確認」；
# 判页认不出 → 续跑当成「已在培育内」，182 秒停机）。
# 親愛度解放：全屏模糊背景 + 底部白色圆形 ×（中心 (360,1200)），没有橙黄标题条。先看 × 的像素（圆环白、中心有深色笔画，约 1 ms），
# 再 OCR 确认「親愛度」「解放」——日程表浮层底部也有同样的 ×（fixtures 610 张里只有它和这一张过像素判据）。
AFFECTION_CLOSE = (360, 1200)
USE_LIMIT_CANCEL = (212, 1161)  # 「使用期限確認」只有左下一个「キャンセル」


def _close_button(img, center: tuple[int, int] = AFFECTION_CLOSE) -> bool:
    import cv2
    import numpy as np

    if img is None or img.shape[:2] != (1280, 720):
        return False
    cx, cy = center
    yy, xx = np.mgrid[cy - 40 : cy + 40, cx - 40 : cx + 40]
    d = np.hypot(xx - cx, yy - cy)
    hsv = cv2.cvtColor(img[cy - 40 : cy + 40, cx - 40 : cx + 40], cv2.COLOR_BGR2HSV)
    white = (hsv[..., 1] < 30) & (hsv[..., 2] > 230)
    dark = hsv[..., 2] < 110
    return float(white[(d > 22) & (d < 34)].mean()) >= 0.8 and float(dark[d < 16].mean()) >= 0.1


def affection_unlock(frame, rt) -> str | None:
    """主页「親愛度STEPn解放」通知：点底部 ×。"""
    if not _close_button(frame.img):
        return None
    texts = [t.text.replace(" ", "") for t in frame.texts]
    if not (any("親愛度" in t for t in texts) and any("解放" in t for t in texts)):
        return None
    if _recently(rt, "affection_unlock"):
        return "親愛度解放通知：刚点过 ×，等它关掉"
    rt.device.tap(*AFFECTION_CLOSE)
    _tapped(rt, "affection_unlock")
    return "親愛度解放通知：点 ×"


# 活动模式培育结算的活动奖励弹层（12-09 千奈 H.I.F 活动模式 r3）：プロデュース完了 上先后弹「あさり先生シール獲得」
# 「アイテム獲得」（活动代币ゼミたぬき），只有底部白色圆钮 ✕ 关得掉，点左上角没用。判页认不出，主循环一直点 (12,12)；
# 第一个靠 LLM 兜底 tap_close 关掉，第二个停到用户接手。✕ 比親愛度通知的高 14 像素（实机帧圆面 y 1148–1224）。
REWARD_CLOSE = (360, 1186)
REWARD_TITLE_Y = (220, 420)  # 弹层大标题的中心 y（シール獲得 275、アイテム獲得 338）
REWARD_TITLE_DX = 80  # 标题居中：中心 x 离 360 不超过这么多
REWARD_TITLE_W = 150  # 大字标题至少这么宽（小字「Pアイテム獲得時…」说明不算）
# 主页初星課題的「課題CLEAR / 報酬獲得」弹窗（「報酬は自動で受け取られます」）长得一样，归 daily.main_task 点并记进 rewards
REWARD_LEAVE = "自動で受け取"


def reward_popup(frame, rt) -> str | None:
    """活动奖励弹层（「…獲得」大标题 + 底部白色圆钮 ✕）：点 ✕。先看 ✕ 的像素（约 1 ms）再读字；
    画面有购买 / 危险字样、是选择页、✕ 的位置是文字按钮时不点（同 LLM 兜底 tap_close 的核对）。"""
    if not _close_button(frame.img, REWARD_CLOSE):
        return None
    texts = [t.text.replace(" ", "") for t in frame.texts]
    if any(REWARD_LEAVE in t for t in texts):
        return None
    title = next((s for s, t in zip(texts, frame.texts)
                  if s.endswith("獲得") and t.rect.w >= REWARD_TITLE_W
                  and REWARD_TITLE_Y[0] <= t.rect.center.y <= REWARD_TITLE_Y[1]
                  and abs(t.rect.center.x - REWARD_CLOSE[0]) <= REWARD_TITLE_DX), None)  # fmt: skip
    if title is None:
        return None
    from hiro.loop.rescue import check

    if check({"action": "tap_close"}, frame.boxes)[1] is not None:
        return None
    if _recently(rt, "reward_popup"):
        return f"活动奖励「{title}」：刚点过 ✕，等它关掉"
    rt.device.tap(*REWARD_CLOSE)
    _tapped(rt, "reward_popup")
    return f"活动奖励「{title}」：点 ✕"


def use_limit(frame, rt) -> str | None:
    """主页「使用期限確認」（使用期限の近い持ち物があります）：点「キャンセル」（只是提示，不去持ち物页）。"""
    if not frame.has_dialog:
        return None
    title = (frame.dialog or {}).get("title") or ""
    if "使用期限" not in title and not any("使用期限の近い" in t.text.replace(" ", "") for t in frame.texts):
        return None
    if _recently(rt, "use_limit"):
        return "使用期限確認：刚点过キャンセル，等它关掉"
    cancel = _cancel(frame)
    rt.device.tap(*(cancel.rect.center if cancel is not None else USE_LIMIT_CANCEL))
    _tapped(rt, "use_limit")
    return "使用期限確認：点キャンセル"


LIVE_SETTING_DECIDE = (500, 1160)  # 「…ライブ設定」框右下「決定」（读不到字时）


SUPPORT_EVENT_INFO_TITLE = "サポートイベント効果"
SUPPORT_EVENT_INFO_BLOCK = (
    "キャンセル",
    "購入",
    "ジュエル",
    "ジユエル",
    "破棄",
    "削除",
    "リタイア",
    "決定",
    "使う",
    "捨てる",
)


def support_event_info(frame, rt) -> str | None:
    """本战/育成中「サポートイベント効果」纯说明弹窗（只有「OK」/「× OK」）：点 OK 继续。
    有キャンセル / ジュエル / 危险词或找不到 OK 时不点。"""
    if not frame.has_dialog or (d := frame.dialog) is None or d.get("danger"):
        return None
    title = (d.get("title") or "").replace(" ", "")
    if SUPPORT_EVENT_INFO_TITLE not in title:
        return None
    texts = [t.text.replace(" ", "") for t in frame.texts]
    if any(w in t for t in texts for w in SUPPORT_EVENT_INFO_BLOCK):
        return None
    min_y = max(1050, int(d.get("y") or 0) + 120)
    ok_btn = next(
        (
            t
            for t in frame.texts
            if t.rect.center.y > min_y and t.text.replace(" ", "").lstrip("×X").upper() in ("OK", "0K")
        ),
        None,
    )
    if ok_btn is None:
        return None
    if _recently(rt, "support_event_info"):
        return "サポートイベント効果：刚点过 OK，等框关"
    rt.device.tap(*ok_btn.rect.center)
    _tapped(rt, "support_event_info")
    return "サポートイベント効果：点 OK"


def live_setting(frame, rt) -> str | None:
    """N.I.A 第一次进第 2 步时弹的「NEXT IDOL AUDITIONライブ設定」（LIVE 演出用 Campus mode!! 还是 Pアイドル楽曲）：
    默认选项不改，点「決定」（协调 11-17：原来没处理，「第 1 步点次へ」20 秒超时停机）。"""
    if not frame.has_dialog or "ライブ設定" not in ((frame.dialog or {}).get("title") or ""):
        return None
    if _recently(rt, "live_setting"):
        return "ライブ設定：刚点过「決定」，等框关"
    btn = next(
        (t for t in frame.texts if t.text.strip() == "決定" and t.rect.center.x > 360 and t.rect.center.y > 1000), None
    )
    rt.device.tap(*(btn.rect.center if btn is not None else LIVE_SETTING_DECIDE))
    _tapped(rt, "live_setting")
    return "ライブ設定：默认选项，点「決定」"


CONSULT_END_DECIDE = (500, 1160)


def consult_end_confirm(frame, rt) -> str | None:
    """「相談終了確認」（まだ交換可能です。相談を終了しますか？）单独留在画面上（N.I.A 采样 11-17：人手点了「終了」后停在这里，
    DIALOG 没有处理器）：已经按了「終了」，点「決定」结束相談。相談处理器自己结束时会在执行器里点掉，不走到这里。"""
    if not frame.has_dialog or (frame.dialog or {}).get("kind") != "consult_end":
        return None
    if _recently(rt, "consult_end"):
        return "相談終了確認：刚点过「決定」，等框关"
    btn = next(
        (t for t in frame.texts if t.text.strip() == "決定" and t.rect.center.x > 360 and t.rect.center.y > 1000), None
    )
    rt.device.tap(*(btn.rect.center if btn is not None else CONSULT_END_DECIDE))
    _tapped(rt, "consult_end")
    return "相談終了確認：点「決定」"


INTERVAL_END_GO = (500, 1160)


def interval_end_confirm(frame, rt) -> str | None:
    """「インターバル終了確認」（使用できるPポイントが残っています。インターバルを終了して本戦へ進みますか？）留在画面上
    （mainz4 11-18 14:08：轮间还剩 10P，点「終了」后弹出，执行器在等轮间主画面、主循环判 DIALOG 没有处理器，247 秒停机）。
    这个框只在我们自己点了「終了」后出现（轮间决策已定结束），点「本戦へ」。"""
    if not frame.has_dialog or (frame.dialog or {}).get("kind") != "interval_end":
        return None
    if _recently(rt, "interval_end"):
        return "インターバル終了確認：刚点过「本戦へ」，等框关"
    btn = next(
        (t for t in frame.texts if "本戦へ" in t.text and t.rect.center.x > 360 and t.rect.center.y > 1000), None
    )
    rt.device.tap(*(btn.rect.center if btn is not None else INTERVAL_END_GO))
    _tapped(rt, "interval_end")
    return "インターバル終了確認：点「本戦へ」"


DRINK_DETAIL_CANCEL = (
    237,
    1162,
)  # 「Pドリンク詳細」左下「キャンセル」（实拍 tests/fixtures/pages/pdrink-detail-action-select.png）


def drink_detail(frame, rt) -> str | None:
    """「Pドリンク詳細」（捨てる / キャンセル / 使う）留在画面上：只点「キャンセル」，绝不点「捨てる」「使う」（协调 11-18 初 MASTER 20:31：
    剧情 SKIP 的第二下落在选行动页饮料栏上点开了它，盖住选行动页停机）。考试里用饮料由考试执行器自己开关这个框，不经过主循环中断层。
    「キャンセル」读不到时按实拍位置点（左下；「捨てる」在右上、「使う」在右下）。"""
    if not frame.has_dialog:
        return None
    title = (frame.dialog or {}).get("title") or ""
    if "Pドリンク詳細" not in title.replace(" ", "") and not any(
        "Pドリンク詳細" in t.text.replace(" ", "") for t in frame.texts
    ):
        return None
    if _recently(rt, "drink_detail"):
        return "Pドリンク詳細：刚点过キャンセル，等框关"
    cancel = _cancel(frame)
    pos = cancel.rect.center if cancel is not None and cancel.rect.center.x < 360 else DRINK_DETAIL_CANCEL
    rt.device.tap(*pos)
    _tapped(rt, "drink_detail")
    return "Pドリンク詳細：点キャンセル（不丢、不用）"


REST_CONFIRM_REST, REST_CONFIRM_CANCEL = (498, 1159), (236, 1161)


def rest_confirm(frame, rt) -> str | None:
    """「休み確認：休んで体力を回復させますか？」（キャンセル / 休む）单独留在画面上（初 Mac 11-17：续跑时停在这一框，DIALOG 没有处理器，
    181 秒停）。选行动的执行器（action_select._rest）自己会点掉，走到这里说明决策后的确认没在执行器里完成：
    session 记的最近一次决策是选行动「休息」就点「休む」，否则（续跑后不知道、或者选的不是休息）点「キャンセル」回选行动页重新决策。"""
    if not frame.has_dialog or "休み確認" not in str((frame.dialog or {}).get("title") or ""):
        return None
    if _recently(rt, "rest_confirm"):
        return "休み確認：刚点过，等框关"
    last = getattr(getattr(rt, "session", None), "last_decision", None)
    rest = bool(last) and last[0] == "ACTION_SELECT" and (last[1].action.args or {}).get("option") == "rest"
    word, fallback = ("休む", REST_CONFIRM_REST) if rest else ("キャンセル", REST_CONFIRM_CANCEL)
    btn = next((t for t in frame.texts if t.text.replace(" ", "").strip() == word and t.rect.center.y > 1000), None)
    rt.device.tap(*(btn.rect.center if btn is not None else fallback))
    _tapped(rt, "rest_confirm")
    return f"休み確認：{'刚才决策是休息，点「休む」' if rest else '最近的决策不是休息（或续跑后不知道），点「キャンセル」回选行动页重新决策'}"


LESSON_CONFIRM_START, LESSON_CONFIRM_CANCEL = (515, 1160), (236, 1161)


# 决策后游戏再弹的确认框（标题 → 哪些选行动决策算「已经决定了」）：最近一次决策是其中之一就点「開始する」（执行决策器已经做出的选择），
# 否则（含续跑不知道之前选了什么）点「キャンセル」回选行动页重新决策。协调 + 3940a9 11-17 定，不加开关。
DECISION_CONFIRMS = {
    "レッスン開始確認": ("training", "class"),  # 体力が低下しています（初 Mac 11-17 frames/00360）
}
# 一律点「キャンセル」、回选行动页时告诉决策器这一周别再选它（page_fields.declined_options，3940a9 07f1d30 已接）：
# 相談開始確認（Pポイントの所持数が少ないです）说明按游戏实际价 P 不够，进去也只能直接离开，这一周白费（3940a9 11-18，初第二局第 4 周）
DECLINE_CONFIRMS = {"相談開始確認": "shop"}


def kenshu_guide(frame, rt) -> str | None:
    """「研修案内」（练习课 FAILED 后あさり先生建议「プロデュースを一時中断し、研修を開始しますか？」）：点「キャンセル」继续培育。
    11-25 初 Vi 课没到目标值：框没有处理器，LLM 兜底不敢点，空等到 180 秒停机。只点キャンセル（決定 会中断培育去研修）。"""
    if not frame.has_dialog:
        return None
    title = (frame.dialog or {}).get("title") or ""
    if "研修案内" not in title and not any("研修を開始しますか" in t.text for t in frame.texts):
        return None
    if _recently(rt, "kenshu_guide"):
        return "研修案内：刚点过「キャンセル」，等框关"
    btn = _cancel(frame)
    if btn is None:
        return None
    rt.device.tap(*btn.rect.center)
    _tapped(rt, "kenshu_guide")
    return "研修案内：点「キャンセル」，不去研修、继续培育"


TURN_END_NO = (240, 1160)  # 「ターン終了」框的「いいえ」读不到时点的位置（实机帧 turn-end-dialog-resume-dmm-20261209）


FEATURE_NOTICE_WORDS = ("登場",)  # 「「アイドルへの道」に香名江が登場」这类新内容介绍
FEATURE_NOTICE_CLOSE_Y = 1120  # 底部白色圆形 ×（OCR 读成「×」）在 y≈1185、x≈360，同 REWARD_CLOSE


def feature_notice(frame, rt) -> str | None:
    """新内容介绍卡（整屏插图 +「…が登場」，只有底部一个白色圆形 ×，没有「閉じる」）：点 ×。
    N335（12-15 MuMu 账号 2 偶像之路 c51d）：进「アイドルへの道」弹「香名江が登場」，判页 unknown，没开 LLM 兜底时 180 秒停机；
    N283 当时靠 LLM 兜底 tap_close 关掉。× 只关介绍、不买东西；画面上有购买类字样不点。"""
    if not _close_button(frame.img, REWARD_CLOSE):  # 先看底部有没有白色圆形 ×（像素，不 OCR）：没弹窗时不碰 texts
        return None
    texts = [t.text.replace(" ", "") for t in frame.texts]
    if not any(w in t for t in texts for w in FEATURE_NOTICE_WORDS):
        return None
    close = next((t for t in frame.texts if t.text.strip() in ("×", "x", "X", "✕")
                  and t.rect.center.y > FEATURE_NOTICE_CLOSE_Y and 260 < t.rect.center.x < 460), None)  # fmt: skip
    if close is None:
        return None
    from hiro.vision.quick import has_purchase_words

    if has_purchase_words(texts):
        return None
    if _recently(rt, "feature_notice"):
        return "新内容介绍：刚点过 ×，等它关"
    rt.device.tap(*close.rect.center)
    _tapped(rt, "feature_notice")
    title = next((t for t in texts if any(w in t for w in FEATURE_NOTICE_WORDS)), "")
    return f"新内容介绍卡（{title}）：点底部 × 关掉"


def home_banner(frame, rt) -> str | None:
    """首页公告横幅（活动 / 卡池 / 公告：底部橙色「イベントへ / ガシャへ / お知らせへ」+ 下方白色圆形 ×，没有「閉じる」）：点 ×。
    N347（12-15 MuMu 账号 2，学マス 3.7.1）：登录后连弹几张，「千王邦矢のアイドル強化月間」关不掉，一键全收集第 1 步
    「进プロフィール读プロデューサーID」30 s 停。认法同 date_change.banner_close_button（原来只在日切换恢复里用）：
    导航钮那一行 + ✕ 圆钮面 + ✕ 附近没有危险词；点 × 只关横幅，不点导航钮、不进购买。"""
    # 先看像素：要有白环 + 中间深色叉的 ✕ 圆钮才 OCR。不用 rescue.close_face（只看够不够亮）：
    # 它在 936 张实机帧里过了 353 张（行动选择、考试、首页…），中断层每拍多一次整屏 OCR（#612 审查）
    if not _close_button(frame.img, date_change._banner_x()):
        return None
    if date_change.banner_close_button(frame.img, frame.boxes) is None:
        return None
    if _recently(rt, "home_banner"):
        return "首页公告横幅：刚点过 ×，等它关"
    rt.device.tap(*date_change._banner_x())
    _tapped(rt, "home_banner")
    nav = next((t for t, _, _ in frame.boxes if t.strip().endswith(("へ", "ヘ"))), "")
    return f"首页公告横幅（{nav.strip()}）：点下方 × 关掉"


def turn_end_confirm(frame, rt) -> str | None:
    """考试里「ターン終了」确认框（还有牌可打时跳过回合：「本当にターン終了しますか？」いいえ / はい）出现在主循环里：点「いいえ」。
    N290（12-09 DMM H.I.F 本战 2d0e → 续跑 7c14）：停下时框还开着，续跑一进来判成 DIALOG（kind=turn_end），考试循环里的
    HIF_DIALOGS 会点「はい」，但续跑时还没进考试循环，没有处理器，180 秒停机。不知道之前是不是真要跳过，点「いいえ」回考试画面，
    考试处理器按局面重新决定（要跳的话它自己点跳过、在考试循环里确认）。中断层只在主循环跑，进了考试循环不插手。"""
    if not frame.has_dialog:
        return None
    d = frame.dialog or {}
    title = str(d.get("title") or "")
    if d.get("kind") != "turn_end" and "ターン終了" not in title and "ーン終了" not in title:
        return None
    if _recently(rt, "turn_end_confirm"):
        return "ターン終了：刚点过「いいえ」，等框关"
    btn = next((t for t in frame.texts if t.text.replace(" ", "").strip() == "いいえ" and t.rect.center.y > 1000), None)
    rt.device.tap(*(btn.rect.center if btn is not None else TURN_END_NO))
    _tapped(rt, "turn_end_confirm")
    return "ターン終了 框在主循环里（续跑时框还开着）：点「いいえ」回考试画面，交给考试处理器重新决定"


def _decline(rt, option: str) -> None:
    """记进局面 produce.declined_options = {options, step}：reduce 在同一周的选行动页放进 page_fields，换周丢掉；选行动执行完清掉。"""
    session = getattr(rt, "session", None)
    state = getattr(session, "state", None)
    if state is None:
        return
    prod = dict(state.produce or {})
    cur = prod.get("declined_options") or {}
    opts = sorted({*(cur.get("options") or []), option}) if cur.get("step") == prod.get("step") else [option]
    prod["declined_options"] = {"options": opts, "step": prod.get("step")}
    state.produce = prod


def decision_confirm(frame, rt) -> str | None:
    """「レッスン開始確認」「相談開始確認」这类确认框（キャンセル / 開始する）。只认 DECISION_CONFIRMS / DECLINE_CONFIRMS 里的标题；
    「開始する」不会点在破棄框上（破棄框由 red_line 先处理，标题也不在表里）。"""
    if not frame.has_dialog:
        return None
    title = str((frame.dialog or {}).get("title") or "")
    decline = next(((t, o) for t, o in DECLINE_CONFIRMS.items() if t in title), None)
    if decline is not None:
        if _recently(rt, "decision_confirm"):
            return f"{decline[0]}：刚点过，等框关"
        btn = next((t for t in frame.texts if "キャンセル" in t.text and t.rect.center.y > 1000), None)
        rt.device.tap(*(btn.rect.center if btn is not None else LESSON_CONFIRM_CANCEL))
        _tapped(rt, "decision_confirm")
        _decline(rt, decline[1])
        return f"{decline[0]}：点「キャンセル」，这一周不再选 {decline[1]}（declined_options）"
    hit = next(((t, opts) for t, opts in DECISION_CONFIRMS.items() if t in title), None)
    if hit is None:
        return None
    name, opts = hit
    if _recently(rt, "decision_confirm"):
        return f"{name}：刚点过，等框关"
    last = getattr(getattr(rt, "session", None), "last_decision", None)
    go = bool(last) and last[0] == "ACTION_SELECT" and (last[1].action.args or {}).get("option") in opts
    if go:
        btn = next(
            (t for t in frame.texts if t.text.replace(" ", "").strip() == "開始する" and t.rect.center.y > 1000), None
        )
        pos = btn.rect.center if btn is not None else LESSON_CONFIRM_START
    else:
        btn = next((t for t in frame.texts if "キャンセル" in t.text and t.rect.center.y > 1000), None)
        pos = btn.rect.center if btn is not None else LESSON_CONFIRM_CANCEL
    rt.device.tap(*pos)
    _tapped(rt, "decision_confirm")
    what = "/".join(opts)
    return f"{name}：{f'刚才决策是 {what}，点「開始する」' if go else f'最近的决策不是 {what}（或续跑后不知道），点「キャンセル」回选行动页重新决策'}"


lesson_lowhp_confirm = decision_confirm  # 旧名（ea62356）


PARAM_CAP_TITLE = "レッスンパラメータ上限"
PARAM_CAP_BODY = "上限に到達"  # 正文「選択したレッスンで上昇するパラメータはすでに上限に到達しています。」


def _mark_param_capped(rt, attr: str) -> int | None:
    """把局面里这项属性记成上限值（produce.params[attr] = 上限），选行动的「到上限的课程不选」（hajime_nia._uncapped）下次就会跳过它。
    返回记的上限；不知道上限时 None（不改）。"""
    state = getattr(getattr(rt, "session", None), "state", None)
    if state is None:
        return None
    prod = dict(state.produce or {})
    cap = prod.get("param_cap")
    if not cap and prod.get("mode"):
        from hiro.brain.hajime_nia import param_cap

        cap = param_cap(prod["mode"])
    if not cap:
        return None
    prod["params"] = {**(prod.get("params") or {}), attr: int(cap)}
    state.produce = prod
    return int(cap)


def lesson_param_cap(frame, rt) -> str | None:
    """「レッスンパラメータ上限」（选的课程要涨的属性已经到上限，问还开不开始）：点「キャンセル」，把刚选那门课的属性记成上限值，
    回选行动页后决策器的上限过滤就会跳过它。N136（12-01 Windows 秦谷美鈴）：属性满值 1000 被读成 10、当读错丢掉，局面里还是旧值，
    规则照选 Vo SP；这个框没有处理器，LLM 兜底又不敢点「開始する / キャンセル」，180 秒停机。
    最近的决策读不到属性时（续跑后第一拍）只点キャンセル，这一周不再选课程（declined_options），换周再按读到的属性选。"""
    if not frame.has_dialog:
        return None
    title = str((frame.dialog or {}).get("title") or "")
    texts = [t.text.replace(" ", "") for t in frame.texts]
    if PARAM_CAP_TITLE not in title and not any(PARAM_CAP_TITLE in t or PARAM_CAP_BODY in t for t in texts):
        return None
    if _recently(rt, "lesson_param_cap"):
        return f"{PARAM_CAP_TITLE}：刚点过「キャンセル」，等框关"
    btn = next((t for t in frame.texts if "キャンセル" in t.text and t.rect.center.y > 1000), None)
    rt.device.tap(*(btn.rect.center if btn is not None else LESSON_CONFIRM_CANCEL))
    _tapped(rt, "lesson_param_cap")
    last = getattr(getattr(rt, "session", None), "last_decision", None)
    args = (last[1].action.args or {}) if last and last[0] == "ACTION_SELECT" else {}
    attr = args.get("attr") if args.get("option") == "training" else None
    cap = _mark_param_capped(rt, attr) if attr else None
    if cap is not None:
        return f"{PARAM_CAP_TITLE}：点「キャンセル」，{attr} 记成上限 {cap}，回选行动页不再选 {attr} 课程"
    _decline(rt, "training")
    return f"{PARAM_CAP_TITLE}：点「キャンセル」，不知道是哪门课的属性，这一周不再选课程（declined_options）"


SUPPORT_EVENT_TITLE = "サポートイベント効果"
SUPPORT_EVENT_OK = (382, 1160)  # 框底部唯一的「✕ OK」（读不到字时）
SUPPORT_EVENT_BLOCK = ("購入", "ジュエル", "破棄", "削除")
SUPPORT_EVENT_BODY = "発揮"  # 正文「…イベント効果は発揮されませんでした。」（OCR 常把它断成两行）


def support_event_effect(frame, rt) -> str | None:
    """培育里「サポートイベント効果」通知框（効果による影響がないため、イベント効果は発揮されませんでした。/ OK）：只有一个「OK」，
    点掉。N138（12-01 随机偶像探索）：一天 6 次都没有处理器、靠 LLM 兜底点 OK。"""
    if not frame.has_dialog:  # 没有弹窗不读字（frame.texts 会跑整帧 OCR）
        return None
    texts = [t.text.replace(" ", "") for t in frame.texts]
    if not any(SUPPORT_EVENT_TITLE in t for t in texts) or any(b in t for t in texts for b in SUPPORT_EVENT_BLOCK):
        return None
    if _recently(rt, "support_event"):
        return "サポートイベント効果：刚点过「OK」，等框关"
    btn = next((t for t in frame.texts if t.text.replace(" ", "").endswith("OK") and t.rect.center.y > 1000), None)
    if btn is None and not any(SUPPORT_EVENT_BODY in t for t in texts):
        return None  # 读不到「OK」、正文也不是见过的那种：不按固定坐标盲点，交给兜底（#285 review）
    rt.device.tap(*(btn.rect.center if btn is not None else SUPPORT_EVENT_OK))
    _tapped(rt, "support_event")
    return "サポートイベント効果：点「OK」"


LEGEND_CARD_TITLE = "レジェンドスキルカード獲得確認"
LEGEND_CARD_DECIDE = (523, 1160)
LEGEND_CARD_BLOCK = ("ジュエル", "購入", "破棄", "削除")


def legend_card_confirm(frame, rt) -> str | None:
    """初 LEGEND 选卡时选了レジェンドスキルカード，游戏弹「レジェンドスキルカード獲得確認」（所持上限说明、次回以降表示しない、
    キャンセル / 決定）：是程序自己选卡的确认、不花东西，点「決定」。N165（12-03 Mac 紫雲清夏 LEGEND）：没有处理器，LLM 判成
    「程序做到一半的确认」选停，180 s 停机。带ジュエル / 購入等字样的框不点。"""
    if not frame.has_dialog:
        return None
    title = str((frame.dialog or {}).get("title") or "")
    texts = [t.text.replace(" ", "") for t in frame.texts]
    if LEGEND_CARD_TITLE not in title and not any(LEGEND_CARD_TITLE in t for t in texts):
        return None
    if any(b in t for t in texts for b in LEGEND_CARD_BLOCK):
        return None
    if _recently(rt, "legend_card"):
        return "レジェンドスキルカード獲得確認：刚点过「決定」，等框关"
    btn = next((t for t in frame.texts if t.text.replace(" ", "").endswith("決定") and t.rect.center.y > 1000), None)
    rt.device.tap(*(btn.rect.center if btn is not None else LEGEND_CARD_DECIDE))
    _tapped(rt, "legend_card")
    return "レジェンドスキルカード獲得確認：点「決定」（程序自己选的卡）"


RETRY_END_TITLE = "再挑戦確認"
RETRY_END_ASK = "本当に終了"  # 「再挑戦が可能ですが本当に終了しますか？」


def retry_end_confirm(frame, rt) -> str | None:
    """「再挑戦確認：再挑戦が可能ですが本当に終了しますか？プロデュース終了を選択した場合は失敗となります」（不合格后程序没再挑戦、
    点了次へ）：选「プロデュース終了」这局就失败结束，不替用户选，停下写明。N199（12-03 Mac 藤田ことね N.I.A MASTER）：原来
    没有处理器，「DIALOG 页 16s 认不出」停机，看不出是要决定结束还是再挑戦。用券的再挑戦确认框（再挑戦チケットを消費して…）不归这里。"""
    if not frame.has_dialog:
        return None
    title = str((frame.dialog or {}).get("title") or "")
    texts = [t.text.replace(" ", "") for t in frame.texts]
    if RETRY_END_TITLE not in title and not any(RETRY_END_TITLE in t for t in texts):
        return None
    if not any(RETRY_END_ASK in t for t in texts):
        return None
    raise ResumeBlocked(
        "考试不合格 / 本战没拿第 1 后弹「再挑戦確認」（再挑戦が可能ですが本当に終了しますか）：程序没有再挑戦（次数到上限 / "
        "关了自动再挑戦 / 只剩要花ジュエル的次数 / H.I.F 本战离第 1 差距太大，原因见前面的日志），选「プロデュース終了」"
        "游戏按失败结束这局，不替你选；要再挑戦就点「再挑戦」后让我继续，确定结束就自己点「プロデュース終了」"
    )


TAP_NEXT = "TAPで次へ"
TAP_NEXT_BLOCK = ("キャンセル", "購入", "ジュエル", "破棄", "削除")


def tap_next_dialog(frame, rt) -> str | None:
    """弹窗样式的展示页、底部只有「TAPで次へ」（初结算的 True End 条件页：1 位 + 三个アチーブメント + 「3つのアチーブメントを獲得した
    状態で試験1位」，协调 11-17：判成 DIALOG 没处理器，182 秒停）：点「TAPで次へ」。有キャンセル / 購入 / ジュエル 等字样的框不点。"""
    if not frame.has_dialog:
        return None
    texts = [t.text.replace(" ", "") for t in frame.texts]
    if any(w in t for t in texts for w in TAP_NEXT_BLOCK):
        return None
    btn = next((t for t in frame.texts if TAP_NEXT in t.text.replace(" ", "") and t.rect.center.y > 1000), None)
    if btn is None:
        return None
    if _recently(rt, "tap_next"):
        return "「TAPで次へ」：刚点过，等翻页"
    rt.device.tap(*btn.rect.center)
    _tapped(rt, "tap_next")
    return f"展示页「{(frame.dialog or {}).get('title') or ''}」：点「TAPで次へ」"


LIVE_RESUME = "画面タップで再開"


def live_resume(frame, rt) -> str | None:
    """LIVE 暂停（「画面タップで再開」，初 True End LIVE 在全屏里暂停、退出全屏后竖屏带黑边显示，协调 11-17）：点这行字继续。
    先看版面（竖屏、上下两段黑、中间一条横向画面）再 OCR，平常的帧不多花整屏 OCR。"""
    img = frame.img
    if img is None or img.shape[0] <= img.shape[1]:
        return None
    h = img.shape[0]
    if (
        float(img[: h * 3 // 10].mean()) > 5
        or float(img[h * 7 // 10 :].mean()) > 5
        or float(img[h * 4 // 10 : h * 6 // 10].mean()) < 8
    ):
        return None
    btn = next((t for t in frame.texts if LIVE_RESUME in t.text.replace(" ", "")), None)
    if btn is None:
        return None
    if _recently(rt, "live_resume"):
        return "LIVE 暂停：刚点过「画面タップで再開」，等继续"
    rt.device.tap(*btn.rect.center)
    _tapped(rt, "live_resume")
    return "LIVE 暂停：点「画面タップで再開」"


Interrupt = Callable[[object, object], "str | None"]
DEFAULT: tuple[Interrupt, ...] = (
    red_line,
    comm,
    stop_notice,
    date_changed,
    settings,
    support_event_info,
    customize_confirm,
    tutorial,
    reroll_confirm,
    achievement_toast,
    affection_unlock,
    feature_notice,
    home_banner,
    reward_popup,
    use_limit,
    live_setting,
    consult_end_confirm,
    interval_end_confirm,
    drink_detail,
    rest_confirm,
    kenshu_guide,
    turn_end_confirm,
    lesson_param_cap,
    decision_confirm,
    support_event_effect,
    legend_card_confirm,
    retry_end_confirm,
    tap_next_dialog,
    live_resume,
)


STREAK_MAX_S = 90.0  # 同一个中断连着处理这么久（框一直不关）：不再拦，交回判页 / 看门狗（N143）
STREAK_GAP_S = (
    10.0  # 两次处理隔了这么久（中间它没被轮到：前面的处理器拿了拍、抛了异常、日切恢复）就不算「连着」，重新计时
)
STREAK_EXEMPT = (
    "red_line",  # 自己有上限 / 本来就该停的
    "comm",
    "stop_notice",
    "date_changed",
    "achievement_toast",
    "customize_confirm",  # 带「没读到 決定 / キャンセル、有消耗字样就停机」「婉拒」判断：跳过就少一层保护（CodeRabbit #292）
    "reroll_confirm",
    "decision_confirm",
)  # 可调用对象（日常的 Popup 等）没有函数名：自己设 streak_exempt = True


def check(frame, rt, interrupts: tuple[Interrupt, ...] = DEFAULT) -> str | None:
    """按顺序过中断，第一个处理了的返回它的说明；都不是返回 None。
    N143（CodeRabbit #285）：点按钮的中断处理器点了框没关时会每拍重复点、把这一拍吃掉，看门狗永远等不到「没进展」。
    同一个处理器连着处理超过 STREAK_MAX_S 秒就跳过它（记一次警告），让主循环的判页 / 兜底 / 停机去管；它有一拍没处理就重新计时。
    跳过时不调用它（调用就会点），冷却 STREAK_MAX_S 秒后再给它机会。"""
    streak = rt.__dict__.setdefault("_interrupt_streak", {})
    now = rt.clock() if callable(getattr(rt, "clock", None)) else None
    for fn in interrupts:
        name = getattr(fn, "__name__", repr(fn))
        capped = name not in STREAK_EXEMPT and not getattr(fn, "streak_exempt", False)
        if capped and now is not None:
            off = f"{name}:off"
            if (until := streak.get(off)) is not None:
                if now < until:
                    continue  # 冷却中：不调用它（一调用就会点按钮，主循环再拿同一帧判页 / 兜底就成了一拍两方动手）
                streak.pop(off)  # 冷却完：重新给它机会
            elif (run := streak.get(name)) is not None and now - run[1] <= STREAK_GAP_S and now - run[0] > STREAK_MAX_S:
                streak[off] = now + STREAK_MAX_S
                streak.pop(name)
                logger.warning("中断「%s」连着处理了 %.0fs 还没过去，不再拦（交回判页 / 看门狗）", name, now - run[0])
                continue
        if (done := fn(frame, rt)) is None:
            streak.pop(name, None)
            continue
        if capped and now is not None:
            run = streak.get(name)
            streak[name] = (run[0] if run is not None and now - run[1] <= STREAK_GAP_S else now, now)
        return done
    return None
