"""续跑进培育、结算收尾回首页、活動支給（去 KAA 设计稿 §3.5；替代 hiro.loop.resume.enter_produce / finish_produce_end 和 KAA 的
AllowanceContext.claim）。跑在 hiro.runtime.Runtime 上，判据和旧版同一份（hiro.loop.resume_rules），不 import KAA / kotonebot。

规矩（同旧版）：破弃框只点キャンセル并停（中断层 red_line + opening.enter_produce）；结算后到了培育 / 本战开始确认页就到此为止、
绝不点开始（是否开下一局由上层决定）；有购买 / ジュエル字样的领奖页不点；关注制作人等花费类按钮不点。
"""

from __future__ import annotations

import logging
import re

from hiro.loop import resume_rules as rr
from hiro.progress import report as report_progress
from hiro.runtime import nav, photo_pick
from hiro.runtime.loop import DONE, Outcome
from hiro.vision.ui_templates import box

logger = logging.getLogger(__name__)

RESUME_TIMEOUT = 40.0
LESSON_PARAM_UP = "上昇した"  # 课程结束属性上涨条「Vo.が0上昇した!」
LESSON_PARAM_UP_TAP = (360, 640)  # 画面中间空白（12-01 Windows 实机：点这里翻到「PERFECT / 獲得Pポイント」）
BRIEFING_HEAD, BRIEFING_PASS = "審査基準", "合格条件"  # 考前说明页（初 / H.I.F / N.I.A）的两个标题，N231
UNKNOWN_HOME_S = 8.0  # 续跑时画面一直认不出这么久：按回首页的按钮点一下（主页通知框之类，中断层没接的）
FINISH_TIMEOUT = 180.0
BLANK_TAP = (12, 12)  # 没有按钮的过场：点左上角空白（同 KAA skip() / hiro.loop.advance.ADVANCE_TAP）
END = Outcome("end", "培育结束")  # 页面处理器返回它：这一局打完了，Runtime.run 正常结束


def _texts(f) -> list[str]:
    return [t.text.replace(" ", "") for t in f.texts]


# 标题画面（左上「Ver. x.y.z」「プロデューサーID: タップで表示」、右下「メニュー」）：游戏刚重开时续跑会停在这里
# （11-26 C1：游戏卡死后重开，续跑 40 秒没进培育，因为不认识标题页）
TITLE_ID_HINT = "プロデューサーID"
TITLE_OTHER_HINTS = ("Ver.", "メニュー", "データ連携", "BANDAI")
ZH_TITLE_ID_HINTS = ("制作人ID", "製作人ID")
ZH_TITLE_OTHER_HINTS = ("Ver.", "菜单", "数据联动", "数据继承", "BANDAI")


def at_title(texts: list[str], *, locale: str | None = None) -> bool:
    from hiro.devices.dmm_locale import resolve_dmm_locale

    if any(TITLE_ID_HINT in t for t in texts) and any(h in t for t in texts for h in TITLE_OTHER_HINTS):
        return True
    if resolve_dmm_locale(locale) == "zh-CN":
        from hiro.vision.localify_dict import normalize_display_text

        norm = [normalize_display_text(t, field_scope="general")[0].replace(" ", "") for t in texts]
        return any(h in t for t in norm for h in ZH_TITLE_ID_HINTS) and any(
            h in t for t in norm for h in ZH_TITLE_OTHER_HINTS
        )
    return False


def leave_title(rt) -> None:
    """标题页 → 首页，走日切换恢复同一条路（TAP TO START / 空白处、数据下载点确认、登录奖励 / 公告点掉，有购买字样不点）。
    点进去弹「機種変更…データ連携」框时 recover_to_home 抛 DataLinkBlocked 停机，交给玩家（登录 / 连携是用户本人的事）。"""
    from hiro.loop import date_change
    from hiro.produce.ops import ocr_boxes
    from hiro.runtime.loop import ResumeBlocked
    from hiro.vision.classify import classify

    logger.info("续跑：游戏在标题页，先回首页")

    from hiro.devices.gaku_autotools import CapabilityMissingError
    from hiro.devices.unity_menu import MissingTargetError, UnknownMenuPathError, try_click_rule

    try:
        try_click_rule(rt, "title.tap_to_start")
    except (MissingTargetError, UnknownMenuPathError, CapabilityMissingError) as exc:
        logger.debug("标题页 Unity 节点不可用，退回视觉恢复：%s", exc)  # 不算降级
    ok = date_change.recover_to_home(
        lambda: rt.screen.shot().img, rt.device.tap, ocr_boxes, lambda img: classify(img).name == "home"
    )
    if not ok:
        raise ResumeBlocked("续跑：游戏停在标题页，没能回到首页")


def resume_produce(rt, timeout: float = RESUME_TIMEOUT) -> str:
    """进行中的培育续跑：首页 / 「プロデュース再開」框 → 点「再開する」→ 进培育。返回 resumed（点了再開）/ already（本来就在培育里）。
    活动登录奖励挡在前面时点底部空白翻掉。
    认不出的画面（unknown）不当成「已在培育内」（Mac 11-17：主页连弹 5 个「親愛度STEP3解放」+「使用期限確認」，判成 unknown
    → 直接开主循环，182 秒停机）：先交中断层处理，一直认不出 UNKNOWN_HOME_S 秒就点回首页的按钮；认出培育页 / 剧情才算 already，
    到超时还认不出就停机（ResumeBlocked），不盲进主循环。"""
    from hiro.loop import comm_error
    from hiro.vision.classify import classify_scene
    from hiro.vision.quick import quick_page

    state = {"tapped_resume": False, "clicked_ongoing": False, "unknown_since": None}
    if at_title([t.text for t in rt.screen.shot().texts]):
        leave_title(rt)  # 回首页可能要下载数据，单独计时，不占续跑的 40 秒

    def step(f):
        if (btn := rr.resume_button(f.texts)) is not None or (btn := nav.find(f, "Produce.ButtonResume")) is not None:
            rt.device.tap(*btn.rect.center)
            state["tapped_resume"] = True
            return None
        if rr.resume_title(f.texts):
            # N117（11-30 Windows）：框正在往上滑，「再開する」还在屏幕外。判页会先认成 DIALOG（area produce），
            # 不能当成「已在培育内」去开主循环（那边没有这个框的处理器、LLM 见リタイア不点，180 秒停机）：等按钮滑进来
            return None
        home = nav.at_home(f)
        if state["tapped_resume"] and not home:
            return "resumed"
        if not home:
            texts = [t.text for t in f.texts]
            frame_locale = getattr(f, "locale", None)
            title_hints = comm_error.TITLE_HINTS + (comm_error.ZH_TITLE_HINTS if frame_locale == "zh-CN" else ())
            if any(h in t for t in texts for h in title_hints):  # noqa: SIM102
                # 通信エラー（E209 资源下载失败等）：有リトライ 只点リトライ；按安全红线绝不点击「タイトルへ」。
                if (
                    comm_error.handle(
                        f.boxes,
                        rt.device.tap,
                        sleep=rt.sleep,
                        recheck=lambda: rt.screen.shot().boxes,
                        locale=frame_locale,
                    )
                    is not None
                ):
                    state["unknown_since"] = None
                    return None
            if any(LESSON_PARAM_UP in t for t in texts):
                # N137（12-01 Windows 秦谷美鈴）：续跑起点停在课程结束的「Vo.が0上昇した!」（属性上涨条），判页认不出（unknown），
                # 40 秒「续跑进培育」超时。点一下空白翻过去，下一页（PERFECT / 獲得Pポイント）判得出是培育内
                rt.device.tap(*LESSON_PARAM_UP_TAP)
                state["unknown_since"] = None
                return None
            q = quick_page(f.img)
            if (
                q
                and q.get("page") == "TRANSITION"
                and (q.get("fields") or {}).get("kind") == "login_bonus"
                and q.get("tap")
            ):
                rt.device.tap(*q["tap"])  # 活动登录奖励（培育外）：翻掉再说
                return None
            if (pos := nav._login_bonus_step(f)) is not None:
                # N151（12-02 Mac）：日切换后续跑停在每日登录奖励页，判页认成 DIALOG（area produce）当「已在培育内」开主循环，
                # 主循环没有首页处理器，LLM 把首页「課題」TAP 横幅当プロデュース中点进初星課題。先翻掉再判
                logger.info("续跑：每日登录奖励，点空白翻掉")
                rt.device.tap(*pos)
                state["unknown_since"] = None
                return None
            hit = classify_scene(f.img)
            if hit.area == "produce" or hit.name in ("commu", "LIVE"):
                # LIVE：培育里的横屏演出（初 True End 等，协调 11-17）。主循环有 LandscapeGuard 和「TAP TO START」，交给它
                logger.info("已在培育内（%s），直接开始主循环", hit.name)
                return "already"
            alt = getattr(rt, "classify", None)
            if callable(alt):
                h2 = alt(f.img)
                h2_name = str(getattr(h2, "name", ""))
                if h2_name.startswith("NIA_") or h2_name == "HIF_EXAM_BRIEFING":
                    # Runtime 自己的判页认出了 N.I.A 特有页（营業场所 / 话题 / 试镜选档 / 加分，hiro.runtime.nia_sample 的判页包装）：
                    # 也是在培育内（协调 11-17：在营業事件页 resume，40 秒「续跑进培育」没完成）。
                    # 初的考前说明页（審査基準 / 合格条件 / タップして次へ）同样靠这层 OCR 兜底才认得出（协调 11-20：停在这一页 resume 40 秒超时）
                    logger.info("已在培育内（%s），直接开始主循环", h2_name)
                    return "already"
            flat = _texts(f)  # 去掉空格再比：OCR 常把标题读成「審査 基準」（CodeRabbit #402）
            if any(BRIEFING_HEAD in t for t in flat) and any(BRIEFING_PASS in t for t in flat):
                logger.info("已在培育内（考前说明页，「タップして次へ」读不到），直接开始主循环")
                return "already"
            now = rt.clock()
            if state["unknown_since"] is None:
                state["unknown_since"] = now
                logger.info("续跑：画面认不出（%s），不当成培育内，等中断层 / 回首页", hit.name)
            elif now - state["unknown_since"] >= UNKNOWN_HOME_S:
                if any(comm_error.TO_TITLE_BUTTON in t for t in texts):
                    # 画面上有「タイトルへ」：关闭图标可能就是这个按钮上的 X，不点，等它变（タイトルへ 只由 comm_error / date_change 认准了点）
                    logger.warning("续跑：画面认不出，但有「タイトルへ」，不点关闭按钮")
                    return None
                for name in nav.HOME_BUTTONS:
                    if (m := nav.find(f, name)) is not None:
                        logger.info("续跑：画面认不出 %.0fs，点 %s 回首页", now - state["unknown_since"], name)
                        nav.tap_match(rt, m)
                        state["unknown_since"] = now
                        break
            return None
        state["unknown_since"] = None
        if home and not state["clicked_ongoing"]:
            rt.device.tap(*box("Produce.BoxProduceOngoing").center)
            state["clicked_ongoing"] = True
        return None

    return rt.drive(step, timeout, "续跑进培育")


_BUTTON_ARROWS = re.compile(r"^[→＞>›»➡︎]+")


def _farm_result(rt) -> None:
    """刷回忆：这局留下的回忆带什么卡，写日志和 trace（任务结果读它）。出错不影响收尾。"""
    from hiro.brain import farm

    try:
        trace = getattr(getattr(rt, "session", None), "trace", None)
        text = farm.write_result(getattr(trace, "dir", None))
    except Exception as e:  # noqa: BLE001
        logger.warning("刷回忆：整理结果出错：%s", e)
        return
    if text:
        logger.info("%s", text)
        if (s := getattr(rt, "session", None)) is not None:
            s.note(text)


def finish_produce_end(rt, *, go_home: bool = False, timeout: float = FINISH_TIMEOUT) -> bool:
    """培育结束后的结算画面（プロデュース完了、获得道具、升级、活动积分、回忆照片…）点回首页。返回 True：回到首页，或停在了
    开始确认页（go_home=False 时到此为止，是否开下一局由上层决定）。超时抛 ResumeBlocked。"""
    t = {"home_icon": (85, 1185), "settled": False}
    last_progress = ""

    def photo_progress(text: str) -> None:
        nonlocal last_progress
        if text != last_progress:
            report_progress(text)
            last_progress = text

    photo_state = {"confirmed": False, "noted_confirm": False}
    memory_gen = {"clicked": False, "result_observed": False, "result_saved": False, "result_path": None}
    memory_result_features = (
        "再生成",
        "アビリティ",
        "メモリー",
        "開始時に獲得",
        "後に獲得",
        "パラメータボーナス",
        "初期ボーカル",
        "初期ダンス",
        "初期ビジュアル",
        "初期体力",
        "初期Pポイント",
    )

    def first(f, words, *, exact=True, min_y=0):
        from hiro.devices.dmm_locale import resolve_dmm_locale

        eff_locale = resolve_dmm_locale(getattr(f, "locale", None))
        for b in f.texts:
            # 按钮左边的箭头图标常被 OCR 读进来（11-25 初结算总览页「→完了する」，精确比对不上，一直点空白 180 秒停机）
            s = _BUTTON_ARROWS.sub("", b.text.replace(" ", "").strip())
            if (s in words if exact else any(w in s for w in words)) and b.rect.center.y > min_y:
                return b
            if eff_locale == "zh-CN" and b.rect.center.y > min_y:
                from hiro.vision.localify_dict import normalize_display_text

                ns = normalize_display_text(s, field_scope="button")[0].replace(" ", "")
                zh_words = set()
                for w in words:
                    if w in ("次へ",):
                        zh_words.add("下一步")
                    elif w in ("完了する", "完了"):
                        zh_words.update(("完成", "完毕"))
                    elif w in ("閉じる",):
                        zh_words.add("关闭")
                    elif w in ("決定",):
                        zh_words.update(("确定", "决定"))
                    elif w in ("OK",):
                        zh_words.add("OK")
                    else:
                        zh_words.add(w)
                if ns in zh_words if exact else any(zw in ns for zw in zh_words):
                    return b
        return None

    def _note_photo_saved() -> None:
        s = getattr(rt, "session", None)
        if photo_state["confirmed"] and s is not None:
            s.note("结算：回忆照片已确认保存并离开结算页")
        if not memory_gen["clicked"]:
            return
        if memory_gen["result_saved"] and memory_gen["result_path"]:
            if s is not None:
                s.note(f"结算：回忆生成结果已确认并存帧（{memory_gen['result_path']}），已离开结算页")
        elif memory_gen["result_observed"]:
            if s is not None:
                s.note("结算：回忆生成结果页已观测但截图未落盘（证据未完整验证），已离开结算页")
        else:
            logger.warning("结算：已点击回忆「生成」但未观测到可信结果页（证据未验证），已离开结算页")
            if s is not None:
                s.note("结算：已点击回忆「生成」但未观测到可信结果页（证据未验证），已离开结算页")

    def _is_credible_memory_result(f, texts: list[str]) -> bool:
        from hiro.brain import farm

        if nav.at_home(f):
            return False
        if not texts or all("NOWLOADING" in t.upper() for t in texts):
            return False
        if nav.find(f, "InProduce.End.ButtonGenerate") is not None:
            return False
        if photo_pick.is_photo_page(texts) or photo_pick.is_photo_confirm(texts):
            return False
        if rr.is_home_move_confirm(texts) or any("開始確認" in s or "本戦へ" in s for s in texts):
            return False
        if any("キャンセル" in s for s in texts):
            return False
        if farm.memory_result(f.texts) is not None:
            return True
        if any("獲得可能スキルカード" in s for s in texts) and any(
            feat in s for s in texts for feat in memory_result_features
        ):
            return first(f, ("次へ", "完了する", "閉じる"), min_y=700) is not None
        return False

    def _record_memory_result(f, texts: list[str]) -> None:
        if not memory_gen["clicked"] or memory_gen["result_observed"]:
            return
        if not _is_credible_memory_result(f, texts):
            return
        memory_gen["result_observed"] = True
        summary = " / ".join(texts[:12])
        logger.info("结算：观测到可信回忆生成结果页：%s", summary)
        s = getattr(rt, "session", None)
        saved_path: str | None = None
        trace_dir = getattr(getattr(s, "trace", None), "dir", None) if s is not None else None
        img = getattr(f, "img", None)
        if trace_dir is not None and img is not None:
            try:
                from pathlib import Path

                import cv2

                out_path = Path(trace_dir) / "frames" / "memory_generated_result.jpg"
                out_path.parent.mkdir(parents=True, exist_ok=True)
                ok_enc, buf = cv2.imencode(".jpg", img)
                if not ok_enc:
                    raise RuntimeError("cv2.imencode returned False")
                out_path.write_bytes(buf.tobytes())
                if out_path.is_file() and out_path.stat().st_size > 0:
                    saved_path = str(out_path)
                    memory_gen["result_saved"] = True
                    memory_gen["result_path"] = saved_path
            except Exception as exc:  # noqa: BLE001
                logger.warning("结算：保存回忆生成结果页帧失败：%s", exc)
        if saved_path is not None:
            logger.info("结算：回忆生成结果页已存帧：%s", saved_path)
            if s is not None:
                s.note(f"结算：观测到可信回忆生成结果页（已存帧：{saved_path}）：{summary}")
        else:
            logger.warning("结算：已观测到可信回忆生成结果页，但截图未落盘（证据未完整验证）")
            if s is not None:
                s.note(f"结算：观测到可信回忆生成结果页，但截图未落盘（证据未完整验证）：{summary}")

    def step(f):
        nonlocal last_progress
        if nav.at_home(f):
            if not t["settled"]:
                # 一路没点过结算画面（开局前「先确保在首页」：一上来就在首页，或从编成菜单点 ⌂ 回来）。N139：原来照样写
                # 「结算画面已点完」，开局路上每局冒一句；刷回忆时还会把上一局的回忆当成这局结果再记一遍
                logger.info("回到首页（没有结算画面要点）")
                return True
            logger.info("结算画面已点完，回到首页")
            _note_photo_saved()
            _farm_result(rt)
            return True
        texts = _texts(f)
        _record_memory_result(f, texts)
        if go_home and rr.is_home_move_confirm(texts):
            ok = next((b for b in f.texts if "OK" in b.text.upper() and b.rect.center.y > 1000), None)
            rt.device.tap(
                *(ok.rect.center if ok is not None else rr.HOME_MOVE_OK)
            )  # ホーム移動確認：OK 只是回首页，回忆保留
            return None
        if any("開始確認" in s or "本戦へ" in s for s in texts):
            if not go_home:
                logger.info("结算后到了培育开始确认页，停止点击（是否开局由上层决定）")
                _note_photo_saved()
                _farm_result(rt)  # 这个出口也是这局结束：刷回忆结果照样记（CodeRabbit #219）
                return True
            if (m := nav.find(f, "Common.ButtonHome")) is not None:
                nav.tap_match(rt, m)
            else:
                rt.device.tap(*t["home_icon"])  # 左下角首页图标；绝不点「本戦へ」
            return None
        from hiro.brain import farm

        if (xy := farm.regen_step(f.texts)) is not None:
            if xy == farm.WAIT:  # 在等再生成的确认框：这一帧什么都不点（也不走下面的通用按钮）
                rt.sleep(0.5)
                return None
            t["settled"] = True
            rt.device.tap(*xy)  # 刷回忆：回忆不是目标就再生成一次（确认框有钻石 / 不是免费一律取消）
            rt.sleep(1.0)
            return None
        if photo_pick.is_saving(texts):
            photo_progress("结算：正在保存回忆照片")
            rt.sleep(0.5)  # N163：照片在保存（转圈），等转完；通信エラー 盖上来由中断层点リトライ
            return None
        if photo_pick.is_photo_confirm(texts):
            # 先判确认框：它弹出来后上面还露着选照片页的标题，先判选照片页会一直点 (360,1157)（键间空隙，N118 11-30 Windows）
            t["settled"] = True
            logger.info("结算：回忆照片保存确认框，点「決定」")
            photo_progress("结算：确认保存回忆照片")
            photo_state["confirmed"] = True
            if not photo_state["noted_confirm"] and (s := getattr(rt, "session", None)) is not None:
                s.note("结算：回忆照片保存确认框，已点「決定」")
                photo_state["noted_confirm"] = True
            ok = first(f, ("決定",), min_y=700) or first(f, ("決定",), exact=False, min_y=700)
            if ok is not None:
                rt.device.tap(*ok.rect.center)
            elif (m := nav.find(f, "Produce.SaveMemoPic.ButtonConfirm")) is not None:
                nav.tap_match(rt, m)
            else:
                rt.device.tap(500, 1157)
            return None
        if photo_pick.should_wait(texts):
            photo_progress("结算：等待你选择回忆照片")
            t["settled"] = True  # 人在游戏里点过结算画面（选照片），回首页要记刷回忆结果
            photo_pick.wait(
                texts=lambda: _texts(rt.screen.shot())
            )  # HIRO_PHOTO_PICK=stop：停下等人自己选照片（用户 11-21）
            return None
        if photo_pick.is_photo_page(texts):
            t["settled"] = True
            logger.info("结算：选回忆照片页，用选中的那张点「次へ」")  # N50：这两个分支原来不写日志，卡住时看不出点没点
            photo_progress("结算：选择回忆照片")
            nxt = first(f, ("次へ",), min_y=700) or first(f, ("次へ",), exact=False, min_y=700)
            rt.device.tap(*(nxt.rect.center if nxt is not None else (360, 1157)))  # 选回忆照片：默认第一张
            return None
        if last_progress:
            report_progress("结算收尾回首页")
            last_progress = ""
        if go_home:
            # 编成页 / 偶像一览 / 设置这类菜单页：左下工具栏的 ⌂ 是 Common.ButtonToolbarHome（Mac 的メモリー編成页 0.87，
            # Common.ButtonHome 只有 0.36）。原来只认 ButtonHome，认不到就一直点 (12,12)，180 秒超时停机（协调 11-14）
            if (m := nav.home_button(f)) is not None:
                nav.tap_match(rt, m)
                return None
            if (b := nav.tower_back(f)) is not None:
                rt.device.tap(*b.rect.center)  # 偶像之路结果页 / 不合格名次页：回层选择页，下一拍点那里的首页
                return None
        t["settled"] = True  # 往下都是结算画面的点法（结算按钮、奖励、空白）；上面 go_home 那几支只是导航
        for name in ("InProduce.End.ButtonGenerate", "Produce.SaveMemoPic.ButtonConfirm", "Common.ButtonIconClose",
                     "InProduce.ButtonNextNoIcon", "Common.ButtonNext"):  # fmt: skip
            if (m := nav.find(f, name)) is not None:
                if name == "InProduce.End.ButtonGenerate":
                    memory_gen["clicked"] = True
                    logger.info("结算：点击回忆「生成」")
                    if (s := getattr(rt, "session", None)) is not None:
                        s.note("结算：已点击回忆「生成」")
                nav.tap_match(rt, m)
                return None
        if (hit := first(f, rr.END_BUTTON_TEXTS, min_y=700)) is not None:
            rt.device.tap(*hit.rect.center)
        elif (tap := rr.reward_tap(f.texts)) is not None:
            rt.device.tap(*tap)
        else:
            rt.device.tap(*BLANK_TAP)
        return None

    return rt.drive(step, timeout, "结算收尾回首页")


# ---------------------------------------------------------------- 页面处理器（平台模块挂进 handlers 注册表）
def on_produce_end(rt, f, hit) -> Outcome:
    """PRODUCE_END：点完结算回首页，这一局结束。"""
    finish_produce_end(rt)
    return END


def on_allowance(rt, f, hit) -> Outcome:
    """ALLOWANCE（活動支給）：有宝箱锁先点开，再点空白推进（同 KAA AllowanceContext.claim）；之后的选饮料 / 选卡由各自的处理器决策。"""
    if (m := nav.find(f, "InProduce.LootboxSliverLock")) is not None:
        nav.tap_match(rt, m)
        rt.sleep(1.0)
    rt.device.tap(*BLANK_TAP)
    return DONE
