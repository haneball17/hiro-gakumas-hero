"""通用导航（新主循环、开局 / 续跑、日常任务共用）：从任意页回首页、按模板找 / 点。不 import KAA / kotonebot。"""

from __future__ import annotations

import logging
import time
from collections.abc import Callable

from hiro.vision.ui_templates import tpl

logger = logging.getLogger(__name__)

HOME_TIMEOUT = 60.0
# 回首页途中点过剧情 SKIP 后，这么久之内认到的首页不算（N257：生日剧情 SKIP 后约 5 s 首页上才盖出「メディアへ」浮层，
# 先返回的话开局点「プロデュース」会点进メディア页；浮层出来时 home_button 认的是下方 ✕，点掉再回）
SKIP_SETTLE_S = 8.0
HOME_BUTTONS = ("Common.ButtonHome", "Common.ButtonToolbarHome", "Common.ButtonIconClose")


def find(f, name: str, **kw):
    """模板在这一帧的命中（ui_templates.Match）或 None。测试替身换这一个函数。"""
    return tpl(name).find(f.img, **kw)


def tap_match(rt, m) -> None:
    rt.device.tap(*m.rect.center)


def at_home(f) -> bool:
    """首页（底栏「ホーム」高亮，同 hiro.vision.classify.at_home）。"""
    return find(f, "Daily.ButtonHomeCurrent") is not None


TOWER_BACK = "一覧に戻る"  # 偶像之路结果页 / 不合格名次页底部：回层选择页（那里有左下首页按钮）
ZH_TOWER_BACK = ("返回列表", "回到列表")


def _frame_locale(f, locale: str | None = None) -> str:
    from hiro.devices.dmm_locale import resolve_dmm_locale

    if locale is not None:
        return resolve_dmm_locale(locale)
    return resolve_dmm_locale(getattr(f, "locale", None))


def tower_back(f, *, locale: str | None = None):
    """偶像之路结果页 / 不合格名次页的「一覧に戻る」按钮（底部）；没有返回 None。这两页没有首页按钮（11-17 Mac：
    run_hif new 起跑时停在第 19 层 PERFECT 结果页，结算收尾一直点空白，180 秒超时）。旁边的「再挑戦」绝不点。"""
    hit = next((t for t in f.texts if TOWER_BACK in t.text.replace(" ", "") and t.rect.center.y > 1000), None)
    if hit is not None:
        return hit
    if _frame_locale(f, locale) == "zh-CN":
        from hiro.vision.localify_dict import normalize_display_text

        for t in f.texts:
            if t.rect.center.y <= 1000:
                continue
            norm = normalize_display_text(t.text, field_scope="button")[0].replace(" ", "")
            if any(w in norm for w in ZH_TOWER_BACK):
                return t
    return None


def _tower_ranking_next(f):
    """偶像之路过关名次页（1st–6th + Pt + 底部「次へ」，左上「N位」徽章）的「次へ」；不是这一页返回 None。名次和分数考完就结算了，
    点「次へ」只是到 CLEAR 结果页（那里有「一覧に戻る」）。徽章没读到时（N336：Windows SIMD 把「2位」读成「R」「8」）按左栏名次标签认。
    初 / N.I.A 的考试结果页长得一样（连「1位」徽章都有，共用判页也会认成 TOWER_RANKING），培育里点「次へ」会往下走，这种页不认：
    画面上有「合格 / 不合格」、右上建议气泡、「再挑戦」（过关名次页只有「次へ」），或右下有培育的「≡」菜单键。"""
    from hiro.vision.tower import tower_page

    if not any("次へ" in t.text for t in f.texts):
        return None  # 先便宜地挡掉别的页
    boxes = [(t.text, tuple(t.rect)) for t in f.texts]
    if (
        any("合格" in t or "再挑戦" in t for t, _ in boxes)
        or any(b[0] > 250 and b[3] < 230 for _, b in boxes)
        or _produce_menu_key(f.img)
    ):
        return None
    hit = tower_page(f.img, boxes) or tower_page(f.img, boxes, in_tower=True)
    if hit is None or hit[0] != "TOWER_RANKING" or hit[1].get("failed") or not hit[1].get("next"):
        return None
    return tuple(hit[1]["next"])


def _produce_menu_key(img) -> bool:
    """右下有培育的「≡」菜单键（深色圆底上三道白横条，720x1280 下约 x 640–670、y 1180–1230）。按像素认，不做模板：
    竖着取一条，亮（> 200）的横条至少 3 段、底色暗。偶像之路的过关名次页那里是背景，亮度平滑变化。"""
    if img is None or getattr(img, "ndim", 0) != 3:
        return False
    import cv2
    import numpy as np

    h, w = img.shape[:2]
    g = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)
    strip = g[int(h * 1160 / 1280) : int(h * 1250 / 1280), int(w * 640 / 720) : int(w * 670 / 720)].mean(axis=1)
    bright = strip > 200
    bars = int(bright[0]) + int(np.count_nonzero(bright[1:] & ~bright[:-1]))
    return bars >= 3 and float(np.median(strip)) < 100


DARK_TOOLBAR_HOME = ("Common.ButtonToolbarHome", 0.75, (0, 1140, 200, 140))
# 竞赛「ユニット編成」这类深色工具栏（深底白图标）：同一模板只有 0.79（默认线 0.8），只在左下角放宽到 0.75
# （11-25：goto_home 60 秒回不去；51 张培育中帧在这个区域 0.75 下没有误命中）


def home_button(f):
    """这一帧能点回首页的按钮（ui_templates.Match）；没有 None。先按 HOME_BUTTONS 默认阈值，再试深色工具栏。"""
    for name in HOME_BUTTONS:
        if (m := find(f, name)) is not None:
            return m
    name, threshold, region = DARK_TOOLBAR_HOME
    return find(f, name, threshold=threshold, region=region)


_TITLE = object()  # goto_home 的 step 认出标题页时返回它（交给 finish.leave_title，不在 drive 的计时里走）


def at_title_screen(f, *, locale: str | None = None) -> bool:
    """游戏刚打开的标题页（背景是视频，下面「TAP TO START」一明一暗地闪）。按不闪的字认：左上「プロデューサーID: タップで表示」
    + 「Ver.」/「メニュー」等（finish.at_title）；要求「タップで表示」或读到 TAP TO START，免得把プロフィール页（也有プロデューサーID）认成标题页。"""
    from hiro.runtime.finish import at_title

    eff_locale = _frame_locale(f, locale)
    texts = [t.text for t in f.texts]
    if not at_title(texts, locale=eff_locale):
        return False
    if any("タップで表示" in t for t in texts) or any("TAPTOSTART" in t.upper().replace(" ", "") for t in texts):
        return True
    if eff_locale == "zh-CN":
        from hiro.vision.localify_dict import normalize_display_text

        norm = [normalize_display_text(t, field_scope="general")[0].replace(" ", "") for t in texts]
        return any("点击显示" in t or "轻触显示" in t for t in norm)
    return False


def goto_home(rt, timeout: float = HOME_TIMEOUT):
    """回首页：点首页 / 工具栏首页 / ✕，直到认出首页（同 KAA goto_home）；偶像之路结果页先点「一覧に戻る」，过关名次页先点「次へ」。返回首页那一帧。
    游戏停在标题页（刚打开游戏就发起日常、扫描等）：走续跑同一条「标题页 → 首页」的路（finish.leave_title：点 TAP TO START，
    闪到暗处读不到就点上方空白；数据下载确认、登录奖励 / 公告点掉；要「データ連携」就停下交给人）。"""

    skipped_at: list[float] = []  # 最近一次点剧情 SKIP 的时刻

    clock: Callable[[], float] = getattr(rt, "clock", None) or time.monotonic

    def now() -> float:
        return clock()

    def step(f):
        if at_home(f):
            if skipped_at and now() - skipped_at[-1] < SKIP_SETTLE_S:
                return None  # 刚跳过剧情：生日浮层可能还没盖上来，再看几秒
            return f
        if at_title_screen(f):
            return _TITLE
        if (xy := _home_move_ok(f)) is not None:
            # N282（12-08 DMM）：本战「開始確認」页点了 ⌂ 会弹「ホーム移動確認」；原来只认首页按钮 / ✕，框后面变暗的 ⌂ 还会再被点，
            # 一直停在框上直到「回首页没完成」。OK 只是回首页，本战之后仍可从「プロデュース > 本戦」开（同 runtime.finish）
            rt.device.tap(*xy)
            return None
        if (m := home_button(f)) is not None:
            tap_match(rt, m)
            return None
        if (b := tower_back(f)) is not None:
            rt.device.tap(*b.rect.center)
            return None
        if (xy := _tower_ranking_next(f)) is not None:
            # N338（12-15 MuMu）：上个任务停在偶像之路过关名次页（只有「次へ」），回首页 60 秒停。点「次へ」到结果页，再「一覧に戻る」
            rt.device.tap(*xy)
            return None
        if (xy := _idol_list_back(f)) is not None:
            # N286（12-08 DMM）：扫偶像卡中途被停，游戏留在偶像卡一览页（左下只有「≪」没有 ⌂），原来一下不点、60 秒停
            rt.device.tap(*xy)
            return None
        if (xy := _photo_step(f)) is not None:
            if xy is not _PHOTO_SAVING:
                rt.device.tap(*xy)
            return None
        if (xy := _login_bonus_step(f)) is not None:
            rt.device.tap(*xy)
            return None
        # N257（12-07 01:55 Windows 第 37 张）：过 0 点后游戏放了偶像生日剧情（底栏 SKIP / ログ / AUTO / 早送り），回首页只认首页按钮 / ✕，
        # 60 秒一下没点就「回首页没完成」停。剧情底栏的 SKIP 照主循环点（scenes.commu_skip：点之前重截核对底栏；未读剧情确认框按 HIRO_UNREAD_STORY）
        # 未读剧情点 SKIP 后弹「スキップ確認：未読のコミュです」：rt.drive 的中断层不管它（主循环靠 play.py 的 first_run_settings），
        # 这里同样交给它（HIRO_UNREAD_STORY：skip 点「決定」/ stop 停下等人），不然卡在确认框上 60 秒停（#422 review）
        from hiro.runtime import scenes

        if scenes.commu_skip(rt, f):
            skipped_at.append(now())
        else:
            scenes.first_run_settings(rt, f)
        return None

    for _ in range(2):
        r = rt.drive(step, timeout, "回首页")
        if r is not _TITLE:
            return r
        from hiro.runtime.finish import leave_title

        leave_title(rt)  # 回首页可能要下载数据，单独计时；回不到首页抛 ResumeBlocked
    r = rt.drive(step, timeout, "回首页")
    if r is _TITLE:  # 离开标题页两次都又回到标题页：停下，别把内部记号当首页帧交出去
        from hiro.loop.errors import ResumeBlocked

        raise ResumeBlocked("回不到首页：点了两次还停在游戏标题页")
    return r


IDOL_LIST_BACK = (85, 1210)  # 偶像卡一览页左下「≪」（同 hiro.produce.idol_scan.BACK）：不点「決定」直接退出


def _idol_list_back(f):
    """偶像卡一览页（顶部选中卡详情的「おすすめ効果」+「現在状態」，下面卡片网格和「決定」）：左下只有「≪」、没有 ⌂。
    Pアイドル 详情页也有「おすすめ効果」但没有「現在状態」（它左下是 ⌂，先由 home_button 接）。
    开局第 1 步「アイドル選択」点开的偶像一览也是这个样子、也会认成这一页：那里 (85,1210) 同样是「≪」，只是取消一览回第 1 步，
    不会提交选卡；第 1 步页面左下是 ⌂，照样一路回首页（#497 review）。不是这一页返回 None。"""
    texts = [t.text for t in f.texts]
    if any("現在状態" in t for t in texts) and any("おすすめ効果" in t for t in texts):
        return IDOL_LIST_BACK
    return None


def _home_move_ok(f):
    """「ホーム移動確認」框（本战开始确认页点 ⌂ 后弹出）的 OK；OK 读不到时点固定位置。不是这个框返回 None。"""
    from hiro.loop.resume_rules import HOME_MOVE_OK, is_home_move_confirm

    if not is_home_move_confirm([t.text for t in f.texts]):
        return None
    ok = next((t for t in f.texts if "OK" in t.text.upper() and t.rect.center.y > 1000), None)  # 同 runtime.finish
    return tuple(ok.rect.center) if ok is not None else HOME_MOVE_OK


def _login_bonus_step(f, *, locale: str | None = None):
    """每日登录奖励页（ログインボーナス，送マニー / ジュエル 等，没有按钮）：点上方空白翻页。N130（12-01 Mac）：换日后会话过期，
    回标题再进来停在这一页，回首页只认首页按钮 / ✕，60 秒「回首页没完成」。有购买类字样（購入 / 円 / ガシャ / パック / 引く）不点。"""
    from hiro.loop.date_change import BLANK_TAP, is_login_bonus
    from hiro.vision.quick import has_purchase_words

    eff_locale = _frame_locale(f, locale)
    texts = [t.text.replace(" ", "") for t in f.texts]
    is_login = any(is_login_bonus(t) for t in texts)
    if not is_login and eff_locale == "zh-CN":
        from hiro.vision.localify_dict import normalize_display_text

        norm = [normalize_display_text(t, field_scope="general")[0].replace(" ", "") for t in texts]
        is_login = any("登录奖励" in t or "登入奖励" in t for t in norm)
    if not is_login or has_purchase_words(texts, locale=eff_locale):
        return None
    return BLANK_TAP


_PHOTO_SAVING = (-1, -1)  # _photo_step：照片在保存，等着别点


def _photo_step(f, *, locale: str | None = None):
    """上一局结算停在选回忆照片页 / 保存确认框时（N50：G3 第 3 轮收尾没走完，下一个任务回首页 60 秒失败）：
    用已选中的那张（缺省第一张）点「次へ」，确认框点「決定」。玩家设了自己选照片（HIRO_PHOTO_PICK=stop / HIRO_LIVE=watch|pick）就不替他点。"""
    from hiro.runtime import photo_pick

    eff_locale = _frame_locale(f, locale)
    texts = [t.text.replace(" ", "") for t in f.texts]
    if photo_pick.mode() == "stop":
        return None
    if photo_pick.is_saving(texts):
        return _PHOTO_SAVING  # N163：照片在保存（转圈），这一拍不点
    if photo_pick.is_photo_confirm(texts):
        ok = next((t for t in f.texts if "決定" in t.text and t.rect.center.y > 1000), None)
        if ok is None and eff_locale == "zh-CN":
            from hiro.vision.localify_dict import normalize_display_text

            ok = next(
                (
                    t
                    for t in f.texts
                    if t.rect.center.y > 1000
                    and any(
                        w in normalize_display_text(t.text, field_scope="dialog")[0].replace(" ", "")
                        for w in ("确定", "决定", "決定")
                    )
                ),
                None,
            )
            return ok.rect.center if ok is not None else None
        return ok.rect.center if ok is not None else (500, 1157)
    if photo_pick.is_photo_page(texts):
        nxt = next((t for t in f.texts if t.text.replace(" ", "") == "次へ"), None)
        if nxt is None and eff_locale == "zh-CN":
            from hiro.vision.localify_dict import normalize_display_text

            nxt = next(
                (
                    t
                    for t in f.texts
                    if normalize_display_text(t.text, field_scope="button")[0].replace(" ", "") == "下一步"
                ),
                None,
            )
            return nxt.rect.center if nxt is not None else None
        return nxt.rect.center if nxt is not None else (360, 1157)
    return None


def back_home(device, timeout: float = HOME_TIMEOUT) -> bool:
    """工具脚本（库存扫描等）用：给设备（hiro.devices 原始设备，或 hiro.tool_device 包过的），走 goto_home 回首页。
    回到首页返回 True；回不去记一条 WARNING、返回 False，不抛异常（让调用方自己说清楚停在哪）。
    G1-F1（11-26 Mac 小白验收）：扫回忆读完停在「メモリー編成」页，下一个扫偶像卡开头盲点首页底栏，12 秒就失败。"""
    from hiro.daily import Popup, make_runtime
    from hiro.devices.base import DeviceError
    from hiro.loop.date_change import DateChanged
    from hiro.runtime.loop import ResumeBlocked

    raw = getattr(device, "_device", device)  # hiro.tool_device.ToolDevice（GuardedDevice）里的原始设备
    rt = make_runtime(raw, popup=Popup())
    try:
        goto_home(rt, timeout)
    except DateChanged as e:
        # N267（12-07 Windows 一键全收集）：回忆 12 片读完、结果已存，回首页时游戏弹「日付変更」，DateChanged 没人接 → 退出码 1，
        # 一键全收集把这步记成失败 /「没做完」。日切换（含通信错误回标题）按主循环同样的路：タイトルへ → TAP TO START → 首页
        logger.warning(
            "回首页时游戏%s：回标题再进首页",
            "通信错误回标题" if type(e).__name__ == "CommErrorToTitle" else "日切换（日付変更）",
        )
        return recover_date_change_home(rt)
    except (ResumeBlocked, DeviceError) as e:  # 收尾时设备断了也不能盖掉调用方原来的错误（#108 review）
        logger.warning("回首页没成功：%s", e)
        return False
    return True


def recover_date_change_home(rt) -> bool:
    """日切换后回首页（hiro.loop.date_change.recover_to_home，首页按自有判页认）；回不去 / 设备出错返回 False，不抛异常。"""
    return recover_forced_title(lambda: rt.screen.shot().img, rt.device.tap)


def recover_forced_title(shoot, tap) -> bool:
    """游戏强制回标题（日付変更 / データ更新 / 通信错误回标题）后回首页：点「タイトルへ」→ TAP TO START → 登录奖励 / 公告 → 首页。
    只要截图（返回图像）和点击，回首页路上的各处（nav.back_home、编成菜单入口 Menu.open，N311）共用这一条；
    回不去 / 要データ連携 / 设备出错返回 False，不抛异常。"""
    from hiro.devices.base import DeviceError
    from hiro.loop.date_change import DataLinkBlocked, recover_to_home
    from hiro.produce.ops import ocr_boxes
    from hiro.runtime.frame import Frame
    from hiro.vision.classify import classify

    def home_btn(img):
        m = home_button(Frame(img, 0.0))
        return None if m is None else (int(m.center[0]), int(m.center[1]))

    try:
        ok = recover_to_home(shoot, tap, ocr_boxes, lambda img: classify(img).name == "home", home_button=home_btn)
    except DataLinkBlocked as e:  # 要「データ連携」：不点，交给人（CodeRabbit #434），back_home 照样只返回 False
        logger.warning("日切换后游戏要データ連携，没回首页（请在游戏里处理）：%s", e)
        return False
    except DeviceError as e:
        logger.warning("日切换后回首页时设备出错：%s", e)
        return False
    if not ok:
        logger.warning("日切换后没回到首页")
    return ok
