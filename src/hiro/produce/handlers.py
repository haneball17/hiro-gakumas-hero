"""新主循环（hiro.runtime）的页面处理器：页面名 → handler(rt, frame, hit) -> Outcome，调 HifCore 的页面方法。

    rt = Runtime(raw_device=dev, classify=hiro.vision.classify.classify, handlers=make_handlers(core), ...)

HifCore 的页面方法都已经不需要 KAA 上下文（ctx 传 None）。活動支給、培育结束的执行在 hiro.runtime.finish（这里只先记观测）。没登记的页面 Runtime 交给 advance。

考试入口：KAA 的 _dispatch 只在「上一页不是考试」时调 on_exam_entered；新主循环每拍都会调处理器，考试打完（run_exam 返回）后
残留的考试帧会让它再进一次（场次重复计数、重复记录）。所以考试打完以后关门，直到处理过一个非考试页才重新开门；
再挑戦（core.exam_restarted）不关门，直接重进。
"""

from __future__ import annotations

import inspect
import logging
from collections.abc import Callable

from hiro.loop.errors import ResumeBlocked
from hiro.runtime.loop import DONE, STAY, Outcome

EXAM_PAGES = ("HIF_EXAM", "EXAM")
# 考试里的技能卡移动选卡页（N280，标题 / 按钮「移動」）：考试循环交回后主循环看到它，重进考试（考试循环先处理这一页）
EXAM_OVERLAY_PAGES = ("EXAM_CARD_MOVE",)
# 考试 / 初练习课本身：中途交回后重进它们时要沿用场次（core.exam_resume_label），不清
RESUME_PAGES = (*EXAM_PAGES, *EXAM_OVERLAY_PAGES, "PRACTICE")
# 培育的删卡 / 强化页：考试里卡效果 / 饮料弹的选卡页和它们同一个布局（N280）。考试刚交回主循环（exam_resume_label 还在、中间没处理过别的页）
# 就判成这两页，多半是考试里的选卡页被误判：停机交给人，不按培育规则删 / 强化（#473 review）
# 换卡页（SKILL_CARD_CHANGE_1 / 2）同属培育的不可逆卡操作（loop.transitions.CARD_OPS），一并拦
CARD_EDIT_PAGES = ("SKILL_CARD_REMOVAL", "SKILL_CARD_ENHANCE", "SKILL_CARD_CHANGE_1", "SKILL_CARD_CHANGE_2")
ONGOING = "プロデュース中"  # 首页中间的按钮：有进行中的培育
ONGOING_BOX = (179, 937, 551, 1091)  # Produce.BoxProduceOngoing 兜底区域（720x1280）
ONGOING_PAD = 20

logger = logging.getLogger(__name__)


def _ongoing_box() -> tuple[int, int, int, int]:
    try:
        from hiro.vision.ui_templates import box

        b = box("Produce.BoxProduceOngoing")
        return (b.x1, b.y1, b.x2, b.y2)
    except Exception:  # noqa: BLE001
        return ONGOING_BOX


def _in_ongoing_box(t, rect: tuple[int, int, int, int]) -> bool:
    r = getattr(t, "rect", None)
    if r is None:
        return False
    cx, cy = r.center.x, r.center.y
    return rect[0] - ONGOING_PAD <= cx <= rect[2] + ONGOING_PAD and rect[1] - ONGOING_PAD <= cy <= rect[3] + ONGOING_PAD


def _is_ongoing_text(text: str) -> bool:
    from hiro.vision.textnorm import contains, fold

    return "中" in fold(text) and contains(text, ONGOING)


def make_handlers(core) -> dict[str, Callable]:
    gate = {"exam_done": False}  # 考试打完、还没见过别的已处理页面
    action_select = getattr(core, "on_action_select", None)

    def left_action_select() -> None:
        """处理了选行动以外的页面：「选行动页没有行动按钮」的计时清零（N201，#352 review），下一段演出重新算 60 秒。"""
        reset = getattr(core, "reset_no_action_wait", None)
        if reset is not None:
            reset()

    def forget_resume(hit) -> None:
        """处理过考试以外的页：中途交回主循环的那场考试不会再接着打了，下一场重新定场次。"""
        if getattr(core, "exam_resume_label", None) is not None and getattr(hit, "name", None) not in RESUME_PAGES:
            core.exam_resume_label = None

    def page(fn) -> Callable:
        def handler(rt, frame, hit) -> Outcome:
            name = getattr(hit, "name", None)
            if name in CARD_EDIT_PAGES and getattr(core, "exam_resume_label", None) is not None:
                # 放在 forget_resume 之前：它会清掉标签
                raise ResumeBlocked(
                    f"考试（{core.exam_resume_label}）刚交回主循环就判成 {name}：多半是考试里的选卡页被误判，停下交给人，不按培育规则动手"
                )
            gate["exam_done"] = False
            forget_resume(hit)
            if fn != action_select:
                left_action_select()
            out = fn(None)
            return (
                out if isinstance(out, Outcome) else DONE
            )  # 处理器明说 STAY（没做事）/ stop 就照办，不一律当「有操作」

        handler.__name__ = f"handle_{fn.__name__}"
        return handler

    def exam(rt, frame, hit) -> Outcome:
        if gate["exam_done"] and not getattr(core, "exam_restarted", False):
            return STAY  # 刚打完的考试还有残帧：不重进，等画面走到下一页
        left_action_select()
        core.exam_restarted = False
        core.on_exam_entered(None)
        gate["exam_done"] = not getattr(core, "exam_restarted", False)
        return DONE

    def produce_end(rt, frame, hit) -> Outcome:
        """培育结算：同 HifCore.on_produce_end 先存帧记一笔，点完回首页交给 hiro.runtime.finish（返回 END，这一局结束）。"""
        from hiro.runtime import finish

        gate["exam_done"] = False
        forget_resume(hit)
        left_action_select()
        core.s.record(core.s.observe(scene="PRODUCE_END", fields=False, save_frame=True))
        return finish.on_produce_end(rt, frame, hit)

    def allowance(rt, frame, hit) -> Outcome:
        """活動支給：观测记一笔，领取交给 hiro.runtime.finish.on_allowance（之后的选饮料 / 选卡由各自的处理器决策）。"""
        from hiro.runtime import finish

        gate["exam_done"] = False
        forget_resume(hit)
        left_action_select()
        obs = core.s.observe(scene="ALLOWANCE")
        out = finish.on_allowance(rt, frame, hit)
        core.s.record(obs)
        return out

    def home(rt, frame, hit) -> Outcome:
        """培育中途回到了首页（11-29：通信エラー 点リトライ 后游戏重新加载，直接回首页，培育还挂着「プロデュース中 3日目」）：
        只在 Produce.BoxProduceOngoing 区域内明确读到「プロデュース中」（含「中」）才续跑；读不到就不动，照旧停机。"""
        from hiro.runtime import finish

        area = _ongoing_box()
        if not any(_in_ongoing_box(t, area) and _is_ongoing_text(t.text) for t in frame.texts):
            return STAY
        gate["exam_done"] = False
        forget_resume(hit)
        left_action_select()
        logger.warning("培育中回到了首页（通信错误重连 / 游戏重新加载）：点「%s」接着打", ONGOING)
        finish.resume_produce(rt)
        return DONE

    def pitem_customize(ctx):
        try:
            sig = inspect.signature(core.on_select_pitem)
            if "custom" in sig.parameters:
                return core.on_select_pitem(ctx, custom=True)
        except (TypeError, ValueError):
            pass
        return core.on_select_pitem(ctx)

    handlers: dict[str, Callable] = {
        "PRODUCE_END": produce_end,
        "home": home,
        "ALLOWANCE": allowance,
        "CONSULT": page(core.on_consult),
        "SKILL_CARD_ENHANCE": page(core.on_skill_card_enhance),
        "SKILL_CARD_REMOVAL": page(core.on_skill_card_removal),
        "PDRINK_MAX": page(core.on_pdrink_max),
        "PDRINK_MAX_CONFIRM": page(core.on_pdrink_max_confirm),
        "HIF_ROUND_INTERVAL": page(core.on_hif_round_interval),
        "SELECT_PITEM": page(core.on_select_pitem),
        # 选拔②③后的 P 道具定制三选一（「カスタム後を選択してください」）：快速判页的标题模板没认出时，OCR 判成 PITEM_CUSTOMIZE，
        # 同一个处理器（并显式传 custom=True 防止重拍时 OCR 波动退回按背包颜色选）。
        "PITEM_CUSTOMIZE": page(pitem_customize),
        "SELECT_DRINK": page(core.on_select_drink),
        "SELECT_CARD": page(core.on_select_card),
        "SKILL_CARD_COPY": page(core.on_skill_card_copy),  # N.I.A P 道具「スキルカードを選択してコピー」（N171）
        "LEGEND_CARD_PICK": page(core.on_legend_card_pick),  # 初 LEGEND 中間後「SELECT 獲得」：几张里选一张
        "ACTION_SELECT": page(core.on_action_select),
        "STUDY": page(core.on_study),
        "OUTING": page(core.on_outing),
        "SKILL_CARD_CHANGE_1": page(lambda ctx: core.on_skill_card_change(ctx, stage=1)),
        "SKILL_CARD_CHANGE_2": page(lambda ctx: core.on_skill_card_change(ctx, stage=2)),
        "PRACTICE": page(core.on_practice_entered),  # H.I.F 不该出现练习课：停机
        "HIF_FINALS_RANKING": page(
            core.on_finals_ranking
        ),  # 本战名次页（开考前 / R1 后 / R2 后）：记一笔、按规则再挑戦或点次へ
        "OUTING_STAMINA_MAX": page(core.on_outing_stamina_max),  # 体力已满确认：按已做的决策继续
        "INITIAL_CHOICE": page(core.on_event_choice),  # 事件选项页（随机事件 / 开局二选一）：EVENT_CHOICE 决策
        # 特別指導 定制选卡页：定制中途的 ACQUIRE 演出让定制循环先退出（交主循环点过），回到这一页再接着按决策定制 / 结束
        # （Mac h11 11-15：原来没有处理器，回到这页 180 秒停机，少定制 2 张）
        "SPECIAL_GUIDANCE": page(core.on_special_guidance),
    }
    for name in (*EXAM_PAGES, *EXAM_OVERLAY_PAGES):
        handlers[name] = exam
    return handlers
