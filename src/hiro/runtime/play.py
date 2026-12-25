"""主循环跑一局（去 KAA 第 6 步接线；2026-11-24 起是唯一的主循环）：设备（hiro.devices）→ Runtime（自有判页 + HifCore 处理器 + 中断层）
→ 开局 / 续跑（hiro.runtime.opening / finish）→ rt.run 到培育结束。不 import KAA / kotonebot。

run_hif 调 run(args, session)；参数、trace、报告、退出码沿用旧主循环的约定。
没有处理器的页面交给 advance：剧情 SKIP → 横屏 LIVE 曲目页 → 一次性设置框 → 安全空白连点（hiro.loop.advance.burst，同旧主循环）。
日切换（DateChanged）按旧主循环的做法回首页再续跑，一局最多 MAX_DATE_CHANGES 次。
"""

from __future__ import annotations

import logging

from hiro import outcome
from hiro.devices.base import DeviceError
from hiro.loop.errors import ResumeBlocked

logger = logging.getLogger(__name__)

MAX_DATE_CHANGES = 2
# 只在这些页上安全连点。后一行是只展示结果、点一下就过的页（自有判页认得出、但不用决策）：旧主循环里 KAA 判不出它们，
# 走的也是这条连点（2026-11-14 DMM 实机：外出拿到「眠気」的获得演出盖在剧情上，181 秒没人点被看门狗停机）
ADVANCE_PAGES = ("unknown", "IDLE", "TRANSITION", "LOADING", "commu", "LIVE",
                 "ACQUIRE", "STAR_GAIN", "UPGRADE_RESULT", "DELETE_RESULT", "CUSTOMIZE_RESULT")  # fmt: skip
# 没有按钮、只有效果说明的展示页：说明文字常带 BLOCK_WORDS（「レッスン終了時」的「終了」），不过文字过滤，没有弹窗标题条就点一下空白
# （P 道具「カスタマイズ完了」：Mac h10 11-15 原来没人点，180 秒停机）
# 结果气泡页（「〜を強化しました」「〜をカスタマイズしました」「〜を削除しました」）也只是展示：页面判页（page_ocr）认出来时
# 交 advance 会被禁点词「強化 / 削除」拦住不点（N.I.A 采样 11-17：支援卡事件强化后停了；H.I.F 平时由快速判页先认出、点 (12,12)）
SHOW_PAGES = ("PITEM_CUSTOMIZE_DONE", "UPGRADE_RESULT", "CUSTOMIZE_RESULT", "DELETE_RESULT")
# 快速判页（hiro.vision.quick）认出的「点一下就过」的页（获得演出、结果气泡、TAP 提示、礼物箱…）带 tap 直接点；
# 不点的页（读取 / 闪屏 / 考前说明演出）同一种连续 QUICK_WAIT_TAP_S 秒没过就点一下兜底（同旧主循环 HiroController._quick_page）
IDLE_STOP_S = 180.0  # H.I.F：这么久没有任何操作就停机（会动的画面「画面没变」看门狗管不到）
QUICK_WAIT_TAP_S = 15.0
QUICK_WAIT_TAP_BY_KIND = {"gift_effect": 1.0, "day_countdown": 4.0}
# 选拔 / 本战通关后的结算流程开头几页（选回忆照片、选拔突破证书），判页认不出：交 finish.finish_produce_end 一路点到开始确认页停
# （同旧主循环 HiroController._is_produce_finished）
END_MARKERS = ("メモリーにするフォト", "選抜試験突破者")
# 剧情 SKIP（左下 (225,1200)）在选行动页上正是饮料栏第 3 格（协调 11-18 初 MASTER 20:31：剧情帧上隔 0.36 秒点了两次 SKIP，
# 第一下已经跳过、第二下落在刚出来的选行动页上，点开「Pドリンク詳細」盖住页面，选行动读不到选项停机）。
# 点过 SKIP 这么久之内不再点；点之前对新截的帧再核一次底栏还在
COMMU_RETAP_S = 2.0
# 快速判页带 tap 的页：同一页、同一位置，截图和上次点的那帧完全一样（游戏卡住，WGC / PrintWindow 一直给旧帧）就这么久之内不再点。
# 12-13 Windows DMM：课程 PERFECT 页的 P 道具说明浮条，游戏卡了约 5 秒，每 0.1 秒点一次 (360,250)，54 下全排进卡住窗口的消息队列，
# 之后才判出「応答なし」。画面在动就照旧点；等够这么久仍是同一帧再补一下（游戏真没收到那一下）
QUICK_RETAP_FROZEN_S = 2.0
QUICK_WAIT_TAP_POS = {"day_countdown": "safe"}  # 倒计时下面就是选行动页，(12,12) 会点进左上框：改点安全空白
# 刚看到「選抜試験Nまで N日」倒计时的这几秒，认不出的画面不连点 (12,12)：倒计时后游戏自己切到选行动页，
# 淡入时 HUD 还没出来、认不出，连点会落进刚出现的左上「選抜試験Nまで」框打开日程表（11-11 dmm2、12-02 千奈 H.I.F 都是这样停机）。
# 12-02 实拍：最后一帧倒计时到右上 HUD 出现约 5–7 秒
COUNTDOWN_QUIET_S = 10.0


def _produce_finished(frame) -> bool:
    texts = [t.text.strip() for t in frame.texts]
    return any(m in t for t in texts for m in END_MARKERS) or "完了する" in texts


RESULT_BUBBLE_WORDS = (
    "上昇した",
    "を強化しました",
    "をカスタマイズしまし",
    "を削除しまし",
    "を除去しまし",
    "獲得しました",
)
RESULT_BUBBLE_TAP = (12, 12)


def _result_bubble(rt, frame) -> bool:
    """认不出的画面底部有白色消息气泡、写的是结算类的话（「Vo.が0上昇した!」）：点一下就过。快速判页认气泡要右上「審査基準」HUD，
    初的课程结束属性面板（追い込み 之后那页、满属性白上一节）没有 HUD，落成 unknown 交 LLM（N148，Mac 12-02 第 15 张 13 秒）。
    N.I.A 采样有同样的 _nia_bubble，这里给初 / H.I.F 的主循环也接上。"""
    from hiro.vision.quick import bottom_bubble

    if frame.img is None or frame.img.shape[:2] != (1280, 720):
        return False
    bubble = bottom_bubble(frame.img)
    if bubble is None:
        return False
    page, fields = bubble
    text = (fields or {}).get("text") or ""
    if page != "TRANSITION" or not any(w in text for w in RESULT_BUBBLE_WORDS):
        return False
    logger.info("认不出的画面底部气泡「%s」：点一下过", text)
    rt.device.tap(*RESULT_BUBBLE_TAP)
    return True


def advance(rt, frame, hit) -> bool:
    """没有处理器的页面：先认非弹窗场景，再按旧主循环的规则安全连点。返回这一拍是否处理了（点了，或日初倒计时后的静默期在等）。"""
    if hit.name == "unknown" and _produce_finished(frame):
        from hiro.runtime import finish

        logger.info("认到结算流程（回忆照片 / 突破证书）：交给结算收尾，点到开始确认页停")
        finish.finish_produce_end(rt)
        rt.finished = True  # 这一段打完了：run 的 until 看它
        return True
    from hiro.loop import advance as adv
    from hiro.runtime import scenes
    from hiro.vision.pages import dialog_header

    if (q := (getattr(hit, "fields", None) or {}).get("_quick")) is not None and q.get("dispatch") is None:
        return _quick_tap(rt, q, frame.t, frame.img)
    if scenes.live_start(rt, frame):
        return True
    if frame.img is not None and frame.img.shape[1] > frame.img.shape[0]:
        return False  # 横屏演出中：不点
    if hit.name in ADVANCE_PAGES and scenes.tap_next(rt, frame):
        return True
    if hit.name in ("unknown", "commu") and scenes.next_goal_talk(rt, frame):
        # N230（12-06 Mac 手毬 初 PRO）：台词框样式像剧情，KAA 模板判成 commu（不是 unknown），原来不走这里；
        # 提示条「スキルカードを選択して強化」的「選択」「強化」又挡住连点 → 180 s 停机
        return True
    if hit.name == "unknown" and _result_bubble(rt, frame):
        return True
    if scenes.commu_skip(rt, frame):
        _flag_deck_after_commu(rt)
        return True
    if scenes.first_run_settings(rt, frame):
        return True
    if hit.name in SHOW_PAGES:
        if frame.img is not None and dialog_header(frame.img) is not None:
            return False
        rt.device.tap(*adv.ADVANCE_TAP)
        return True
    if hit.name == "TRANSITION" and (getattr(hit, "fields", None) or {}).get("kind") == "dialog_lookalike":
        # N348：像弹窗的演出（パラメータボーナス / オーディションクリア 名牌）。dialog_header 照样认得出「标题条」，
        # burst 见到就一下不点：这里直接点角落；画面上有按钮 / 危险字样就不点（判页时已核过，这里按这一拍的字再核一次：
        # 判页用的同一份停止词和归一化 pages.lookalike_blocked，外加 adv.blocked）
        from hiro.vision.pages import lookalike_blocked

        texts = [t.text for t in frame.texts]
        if adv.blocked(texts) or lookalike_blocked(texts):
            return False
        rt.device.tap(*adv.ADVANCE_TAP)
        return True
    if hit.name not in ADVANCE_PAGES:
        return False
    if _after_countdown(rt, frame):
        return True  # 算「在等」：不累计空闲，LLM 兜底不会在淡入时被叫起来点空白
    n = adv.burst([t.text for t in frame.texts], shoot=lambda: rt.screen.shot().img, click=rt.device.tap, sleep=rt.sleep,
                  in_live=lambda img: img is not None and img.shape[1] > img.shape[0], header=dialog_header)  # fmt: skip
    return n > 0


def _flag_deck_after_commu(rt) -> None:
    """培育中跳过了一段剧情：支援事件给的技能卡在跳过后不弹获得页，账本记不上（DMM mainverify2 11-17：支援卡 s_card-3-0094 的事件给
    「頭上に注意！」，R1 起手就有、模拟器牌组里没有，搜索整场跟丢）。把牌组标成待复核（UNMODELED_CHANGE），下次到选行动页读一次牌组。"""
    session = getattr(rt, "session", None)
    if session is None:
        return
    state = getattr(session, "state", None)
    prod = getattr(state, "produce", None) or {}
    if not prod.get("deck") or "produce.deck" in (getattr(state, "pending_review", None) or []):
        return
    from hiro.contracts import Event

    session.emit(Event(seq=session.trace.next_seq(), kind="UNMODELED_CHANGE", origin="inferred",
                       args={"field": "produce.deck", "why": "跳过了培育剧情（支援事件可能给卡，不弹获得页）"}, basis="observe_only"))  # fmt: skip
    logger.info("跳过培育剧情：牌组标成待复核，下次选行动页读一次牌组")


def _clock(rt) -> float:
    import time

    return rt.clock() if callable(getattr(rt, "clock", None)) else time.monotonic()


def _commu_tap_ok(rt) -> bool:
    """剧情 SKIP 能不能点：上次点 SKIP 不到 COMMU_RETAP_S 秒不点（剧情正在收尾，下一帧多半已是选行动页）；
    新截一帧底栏不在了也不点。"""
    from hiro.vision.quick import commu_bar

    last = getattr(rt, "_commu_tap_at", None)
    if last is not None and _clock(rt) - last < COMMU_RETAP_S:
        logger.info("快速判页 commu：%.1f 秒前刚点过 SKIP，不再点（等剧情收尾）", _clock(rt) - last)
        return False
    if getattr(rt, "screen", None) is None:
        return True  # 没有截图通道（离线替身）：只按间隔
    try:
        fresh = rt.screen.shot().img
    except Exception:  # noqa: BLE001  截不到图：不点，下一拍再看
        return False
    if not commu_bar(fresh):
        logger.info("快速判页 commu：点之前重截，剧情底栏已经不在，不点 SKIP")
        return False
    return True


def _after_countdown(rt, frame) -> bool:
    """刚看到日初倒计时（COUNTDOWN_QUIET_S 内）：认不出的画面先不连点，等选行动页自己出来（这段算在等、不算没操作）。"""
    at, t = getattr(rt, "_countdown_at", None), getattr(frame, "t", None)
    if at is None or t is None or not 0 <= t - at < COUNTDOWN_QUIET_S:
        return False
    if getattr(rt, "_countdown_quiet_logged", None) != at:
        rt._countdown_quiet_logged = at
        logger.info("刚过日初倒计时 %.1f 秒：认不出的画面先不连点（左上框会打开日程表），等选行动页", t - at)
    return True


def _frozen_retap(rt, q: dict, now: float, img) -> bool:
    """这一下是不是在对着卡住的游戏重复点：同一页、同一位置，截图和上次点时一样，且离上次不到 QUICK_RETAP_FROZEN_S 秒。
    顺带记下这一下（不重复时）。没有截图（离线替身）不判。"""
    import numpy as np

    if img is None:
        return False
    key = (q["page"], (q.get("fields") or {}).get("kind"), tuple(q["tap"]))
    thumb = np.ascontiguousarray(img[::8, ::8]).copy()  # 存一份缩略副本：截图通道复用缓冲区时也比得对
    last = getattr(rt, "_quick_tap_last", None)
    if last is not None and last[0] == key and now - last[1] < QUICK_RETAP_FROZEN_S and np.array_equal(last[2], thumb):
        if not getattr(rt, "_quick_frozen_logged", False):
            logger.info(
                "快速判页 %s：画面和上次点的那帧一样（游戏可能卡住），%.0f 秒内不再点 %s",
                q["page"],
                QUICK_RETAP_FROZEN_S,
                q["tap"],
            )
            rt._quick_frozen_logged = True
        return True
    rt._quick_tap_last, rt._quick_frozen_logged = (key, now, thumb), False
    return False


def _quick_tap(rt, q: dict, now: float, img=None) -> bool:
    """快速判页带 tap 的页直接点；不带 tap 的页同一种等太久点兜底位置。返回是否点了。
    img 是这一拍的截图：和上次点的那帧一样时不重复点（_frozen_retap）。"""
    from hiro.vision.quick import SAFE_BLANK_TAP

    if (q.get("fields") or {}).get("kind") == "day_countdown":
        rt._countdown_at = now
    if q.get("tap") is not None:
        rt._quick_wait = None
        skip = q["page"] == "commu" and not (q.get("fields") or {}).get(
            "kind"
        )  # 剧情底栏 SKIP（事件台词框 event_dialogue 点的是台词框，不管）
        if skip and not _commu_tap_ok(rt):
            return False
        if not skip and _frozen_retap(rt, q, now, img):
            return False
        rt.device.tap(*q["tap"])
        if skip:
            rt._commu_tap_at = _clock(rt)
        if q["page"] == "commu":
            _flag_deck_after_commu(rt)
        logger.info(
            "快速判页 %s %s：点 %s",
            q["page"],
            (q.get("fields") or {}).get("text") or (q.get("fields") or {}).get("name") or "",
            q["tap"],
        )
        return True
    kind_raw = (q.get("fields") or {}).get("kind")
    kind = str(kind_raw) if isinstance(kind_raw, str) else ""
    key = (q["page"], kind_raw)
    wait = getattr(rt, "_quick_wait", None)
    if wait is None or wait[0] != key:
        rt._quick_wait = (key, now)
        return False
    if now - wait[1] < QUICK_WAIT_TAP_BY_KIND.get(kind, QUICK_WAIT_TAP_S):
        return False
    pos = SAFE_BLANK_TAP if QUICK_WAIT_TAP_POS.get(kind) == "safe" else (12, 12)
    logger.info("快速判页 %s 已等 %.0f 秒，点 %s", key, now - wait[1], pos)
    rt._quick_wait = (key, now)
    rt.device.tap(*pos)
    return True


def fit_dmm_window(device, session) -> str | None:
    """DMM 版开局检查：游戏客户区按显示器算的 9:16 目标（hiro.devices.win_window，用户 11-14）不对就调；调不了返回原因（停机）。
    实际客户区尺寸记进 trace 备注。HIRO_DMM_FIT=0 不查（非 DMM 设备也不查）。"""
    import os

    from hiro.devices import device_name

    if device_name() not in ("dmm", "dmm-gaku", "dmm-win32") or os.environ.get("HIRO_DMM_FIT") == "0":
        return None
    if hasattr(device, "fit_window"):
        try:
            before, after = device.fit_window()
        except Exception as e:  # noqa: BLE001
            return f"DMM 窗口尺寸检查没过：{e}"
        before_s = f"{before[0]}x{before[1]}" if before else "unknown"
        note = f"DMM 游戏客户区 {before_s}" + (f" → {after[0]}x{after[1]}" if before != after else "")
        logger.info("%s", note)
        session.note(note)
        return None
    from hiro.devices import win_window

    try:
        before, after = win_window.ensure()
    except Exception as e:  # noqa: BLE001  找不到窗口 / 显示器放不下 540x960 / 不是 Windows
        return f"DMM 窗口尺寸检查没过：{e}"
    device.screenshot()  # 改完重截一张，LogicalScreen 记下新的原生尺寸
    native = getattr(getattr(device, "screen", None), "native", None)
    note = (
        f"DMM 游戏客户区 {before[0]}x{before[1]}"
        + (f" → {after[0]}x{after[1]}" if after != before else "")
        + f"（截图原生 {native}）"
    )
    logger.info("%s", note)
    session.note(note)
    if native is not None and tuple(native) != tuple(after):
        return f"DMM 窗口调成 {after[0]}x{after[1]}，截图原生尺寸却是 {native}：停下报告"
    return None


def build(args, session, device):
    """HifCore + Runtime（调用方负责 device.connect / close 和 active.use）。"""
    from hiro.produce.handlers import make_handlers
    from hiro.produce.hif import HifCore
    from hiro.runtime.loop import Runtime
    from hiro.vision.classify import classify

    for k, v in {"session": session, "use_llm": not args.no_llm, "llm_spec": args.llm, "main_attr": args.main_attr,
                 "exams_done": args.exams_done}.items():  # fmt: skip
        setattr(HifCore, k, v)
    from hiro.loop.landscape import LandscapeGuard

    core = HifCore(scenario=args.mode, idol=args.idol)
    # 横屏 LIVE 黑屏切全屏只在 Mac PlayCover（MaaTools）上做；其他设备只用 in_live 让看门狗别在 LIVE 里停（同旧主循环）
    guard = LandscapeGuard(active=getattr(device, "name", "") == "maatools")
    return core, Runtime(raw_device=device, classify=classify, handlers=make_handlers(core), advance=advance, session=session,
                         landscape=guard, idle_stop_s=IDLE_STOP_S, rescue=not args.no_llm)  # fmt: skip


def recover_date_change(rt, session) -> None:
    """游戏日切换（「日付変更」框，点任何要联网的按钮都可能弹）：タイトルへ → TAP TO START → 登录奖励 → 首页
    （hiro.loop.date_change.recover_to_home，首页按自有判页认）。回不到首页就停机。"""
    from hiro.loop.date_change import recover_to_home
    from hiro.produce.ops import ocr_boxes
    from hiro.vision.classify import classify

    session.recover("date_change", "游戏日切换「日付変更」：回标题再进首页")
    from hiro.runtime import nav
    from hiro.runtime.frame import Frame

    def home_button(img):
        m = nav.home_button(Frame(img, 0.0))
        if m is None:
            return None
        x, y = m.center
        return int(x), int(y)

    ok = recover_to_home(
        lambda: rt.screen.shot().img,
        rt.device.tap,
        ocr_boxes,
        lambda img: classify(img).name == "home",
        home_button=home_button,
    )
    if not ok:
        raise ResumeBlocked("日切换后没回到首页，停机")


def segment_with_date_changes(rt, session, *, new, resume, play_until) -> None:
    """一段培育的外壳（初 / N.I.A 用；H.I.F 的 run 同样的规则）：new 开局（None = 续跑段）、resume 续跑、play_until 打到结束。
    日切换（日本时间 5 点「日付変更」，只有「タイトルへ」）：回首页后，还没开成就重新开局，已经在培育里就续跑；最多 MAX_DATE_CHANGES 次。
    11-25：开「初」正赶上日切换，开局前的结算收尾抛 DateChanged，hajime.run 没接住，整段 traceback 退出。"""
    from hiro.loop.date_change import DateChanged

    try:
        started = new is None
        for attempt in range(MAX_DATE_CHANGES + 1):
            try:
                if not started and new is not None:
                    new()
                    started = True
                elif attempt or new is None:
                    resume()
                play_until()
                return
            except DateChanged:
                if attempt >= MAX_DATE_CHANGES:
                    raise ResumeBlocked(f"一段里日切换超过 {MAX_DATE_CHANGES} 次，停机") from None
                logger.warning("日切换（第 %d 次，%s）：回首页后%s", attempt + 1, "已开局" if started else "还没开局",
                               "续跑" if started else "重新开局")  # fmt: skip
                recover_date_change(rt, session)
    finally:
        # N332：最終結算页等还在缓冲里的观察补写进 trace（报告取结算分）。N266 只在 run_hif 的 finally 里补了，
        # 初 / N.I.A 的这个外壳没有，最終分退回考试最后一帧的画面分（12-14 N.I.A 194,050 报成 155,214）。
        # 正常结束、停机、异常退出都要补；flush 把缓冲清空，重复调用不会重复写
        try:
            session.flush()
        except Exception as e:  # noqa: BLE001 补写失败不能挡住停机原因往上抛、写报告
            logger.warning("结束前补写观察失败：%s", e)


def run(args, session) -> int:
    """跑一段：new = 开局后打到结束；resume = 续跑到结束。返回退出码（0 正常，3 停机交给人）。
    日切换在开局或打的过程中都可能出现：回首页后，开局没开成就重新开局，已经在培育里就续跑；一段最多 MAX_DATE_CHANGES 次。
    （开局已经点了开始、正在开场剧情时日切换：重新开局会被「本机有进行中的培育」拦住停机，交给人，不盲目破弃。）"""
    from hiro import formation_env
    from hiro.devices import active, device_name, open_device
    from hiro.devices.dmm_components import PendingVerificationBlockedError, assert_dmm_tasks_allowed
    from hiro.devices.dmm_lifecycle import ManualInterventionRequired, prepare_gaku_task_device
    from hiro.loop.date_change import DateChanged
    from hiro.runtime import finish, opening

    formation_env.apply_formation_plan(args.idol)
    # 本战不走编成步骤（opening.prepare 本战分支只核对选拔回忆），不要编成号：原来一律要，只开本战又没方案时一启动就退出码 2，
    # 界面上看是「点了开始没反应 / 要填编成号」（12-03 群反馈）
    needs_sets = args.command == "new" and getattr(args, "mode", "qualify") != "main"
    if needs_sets and (formation_env.SUPPORT_SET is None or formation_env.MEMORY_SET is None):
        outcome.stop("new 开局要编成号：设 HIRO_SUPPORT_SET / HIRO_MEMORY_SET，或先生成开局编成方案", kind="usage")
        return 2
    if device_name() in ("dmm", "dmm-gaku"):
        try:
            from hiro.devices.dmm_components import discover_dmm_game_dir, resolve_dmm_locale

            eff_locale = resolve_dmm_locale()
            assert_dmm_tasks_allowed(game_dir=discover_dmm_game_dir(), locale=eff_locale)
        except (PendingVerificationBlockedError, ValueError) as e:
            logger.error("%s", e)
            print(f"设备出错，停机：{e}")
            return 3
    device = open_device()
    try:
        lease = prepare_gaku_task_device(device, owner_prefix="play")
    except (DeviceError, ManualInterventionRequired) as e:
        logger.error("设备出错，停机：%s: %s", type(e).__name__, e)
        print(f"设备出错，停机：{e}")
        return 3
    if (err := fit_dmm_window(device, session)) is not None:
        outcome.stop(err)
        device.close()
        if lease is not None:
            lease.release()
        return 3
    _core, rt = build(args, session, device)
    active.use(rt)
    started = args.command != "new"  # resume：本来就在培育里
    chained = getattr(args, "chained", False)  # 选拔任务带 --then-main 接着开的本战：只从结算停下的本战开始页开
    try:
        for attempt in range(MAX_DATE_CHANGES + 1):
            try:
                if not started:
                    if not chained and not (args.mode == "main" and opening.on_finals_page(rt.screen.shot())):
                        # 上一局停在结算页时先回首页；本战开局时已经在本战开始确认页 / 本战第 1 步就留着（new_produce 从这里接着走，
                        # 原来点回首页，再从首页进本战走完整编成，Mac p15-main 11-17；第 1 步：玩家先在游戏里选好回忆，12-16）
                        finish.finish_produce_end(rt, go_home=True)
                    opening.new_produce(rt, args.mode, idol=args.idol, support_set=formation_env.SUPPORT_SET, memory_set=formation_env.MEMORY_SET,
                                        plan=formation_env.ACTIVE_PLAN, rental_attr=args.main_attr, main_attr=args.main_attr,
                                        expect_memory=tuple(v.strip() for v in args.expect_memory.split(",") if v.strip()),
                                        event=opening.event_kw(getattr(args, "event", None)),
                                        require_finals_page=chained,
                                        **opening.boost_kw(getattr(args, "boost", None)))  # fmt: skip
                    started = True
                elif attempt or args.command == "resume":
                    finish.resume_produce(rt)
                rt.run(until=lambda: getattr(rt, "finished", False))
                return 0
            except opening.NotOnFinalsPage as e:
                outcome.result(str(e))  # 选拔没过是正常结局：不当停机（不劝「接着打」）
                logger.warning("%s", e)
                return 0
            except DateChanged:
                if attempt >= MAX_DATE_CHANGES:
                    raise ResumeBlocked(f"一段里日切换超过 {MAX_DATE_CHANGES} 次，停机") from None
                logger.warning("日切换（第 %d 次，%s）：回首页后%s", attempt + 1, "已开局" if started else "还没开局",
                               "续跑" if started else "重新开局")  # fmt: skip
                recover_date_change(rt, session)
                chained = False  # 日切换回了首页：开始页没了，照常从首页进本战（选拔回忆还在）
    except (ResumeBlocked, DeviceError) as e:  # 设备没了 / 连续空帧也停机交给人，不带着 traceback 整个崩掉
        return outcome.stop_for(e)
    finally:
        active.use(None)
        device.close()
        if lease is not None:
            lease.release()
    return 0
