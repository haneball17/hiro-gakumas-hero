"""「初」（はじめ）新主循环：从プロデュース选初 + 难度开局，打完一局（协调 11-17 ①，目标初 REGULAR）。

    PYTHONPATH=src python -m hiro.runtime.hajime new    --idol i_card-skin-shro-3-007 [--difficulty regular|pro|master|legend] [--main-attr Vo]
    PYTHONPATH=src python -m hiro.runtime.hajime resume --idol i_card-skin-shro-3-007   # 难度不给就接上一段 trace 的

- 开局：培育入口 → 剧本页翻到初（Produce.LogoHajime）→ OCR 点「レギュラー / REGULAR」（--difficulty pro / master 同理；legend 在「初 LEGEND」那张剧本页，
  页面不对时点左下「初 ⇄」切换）→ 第 1–4 步同
  H.I.F 选拔（选偶像 / 支援卡 + 租借 / 回忆 / 加成，编成号按开局编成方案）→ プロデュース開始。
- 状态里写 produce.mode = produce-001 / 002 / 003 / 006（LEGEND），决策器按它走 3940a9 的 hiro.brain.hajime_nia（选行动、授業、外出）。
- 选行动页（hiro.vision.action）：初的「授業」不分属性、「活動支給」= allowance、追い込み三选一 = training + oikomi + 页头 exam_next。
- 练习课（PRACTICE）：按考试打（run_exam），标签 hajime-lesson-<vo|da|vi>[-sp|-hard]：属性看练习课右上图标（图标优先），认不出用选的
  课程；SP 看选的按钮，追い込み = hard（8a3a1e7 的中转层按它查 step_type）。「CLEARまで / PERFECTまで」消失 LESSON_END_S 秒算结束。
- 考试：判成 TOWER_EXAM（偶像之路的考试判据会认中初的考试页）的当 EXAM 打，标签 hajime-mid1 / hajime-final（按选行动页头「中間まで /
  最終まで」，没读到按第几场）。结算名次页按名次判过线（初前 3，modes.pass_rank），没过用再挑戦：免费 / 已有チケット、每场最多 3 次，
  确认框出现ジュエル / マニー就取消（协调 11-17）。
- 认不出的画面照 H.I.F 主循环点空白推进（play.advance：有禁点词 / 弹窗标题条不点）；Sampler 照样存帧，方便之后补识别。
退出码：0 打完，3 停下交人（ResumeBlocked / 设备错误），2 参数 / 编成号缺。
"""

from __future__ import annotations

import argparse
import logging
import os
import time
from pathlib import Path
from typing import Any

from hiro import outcome
from hiro.loop.errors import HandBack, ResumeBlocked
from hiro.runtime import opening

logger = logging.getLogger(__name__)

MODES = {"regular": "produce-001", "pro": "produce-002", "master": "produce-003", "legend": "produce-006"}
DIFFICULTY_WORDS = {
    "regular": ("レギュラー", "REGULAR"),
    "pro": ("プロ", "PRO"),
    "master": ("マスター", "MASTER"),
    # 初 LEGEND 在另一张剧本页（左下「初 ⇄」切换，nia_sample.choose_difficulty 处理）；OCR 常把「レジェンド」读成「レジエンド」
    "legend": ("レジェンド", "レジエンド", "LEGEND"),
}
DEFAULT_DIFFICULTY = "regular"
DEFAULT_OUT = Path(".temp") / "hajime-mac" / "frames"  # 相对仓库根目录（已被 .gitignore 挡住）
LESSON_END_S = 2.0  # 练习课 HUD（CLEARまで / PERFECTまで）连续消失这么久算练习课结束（出牌动画不会盖住它）
LESSON_REENTER_S = (
    8.0  # 判了练习课结束、PRACTICE（CLEAR / PERFECT HUD）却一直还在这么久：当误判，重进这一节（G1-F6 11-26）
)
LESSON_REENTER_MAX = 2  # 同一节最多重进几次，再多停机交人
RESULT_WAIT_S = 12.0  # 考试打完后等结算名次页出来
FINAL_LABEL = "hajime-final"


def need_rank(label: str, pass_rank: int, final_rank: int | None) -> int:
    """这场考试要到的名次：默认过线名次（初前 3）；--final-rank N 只收紧期末（初星課題「最終試験で1位」、
    偶像亲爱度「プロ最終試験 1位」：没到就和落选一样用再挑戦，次数 / ジュエル 规则不变），不会放宽。"""
    if label == FINAL_LABEL and final_rank:
        return min(pass_rank, final_rank)
    return pass_rank


def new_produce(rt, difficulty: str, *, event: bool | None = None, **prep) -> None:
    """培育入口 → 初 →（按 event 切剧本页イベントモード）→ 难度 → 第 1–4 步（同 H.I.F 选拔）→ プロデュース開始（使用者放行开局后才跑）。"""
    from hiro.runtime import nia_sample

    if opening.enter_produce(rt, new=True) != "new":
        raise ResumeBlocked("没进到剧本选择页")
    opening.select_scenario(rt, "Produce.LogoHajime")
    # 剧本页「イベントモード」开关：到了对的那一种初（初 / 初 LEGEND）、点难度之前切（None = 保持游戏现状）
    nia_sample.choose_difficulty(
        rt, difficulty, words=DIFFICULTY_WORDS[difficulty], mode="hajime", event=event, set_event=True
    )
    opening.prepare(rt, "qualify", scope=f"hajime:{difficulty}", **prep)
    opening.start(rt)


def lesson_label(attr: str | None, choice, options: list[dict]) -> str:
    """练习课标签：hajime-lesson-<vo|da|vi>[-sp|-hard]。attr 是画面右上图标认出的属性，认不出用选的按钮的；
    追い込み（选行动页的选项带 oikomi）= hard，否则按选的按钮有没有 SP。属性都不知道时给 hajime-lesson（中转层按缺省处理）。"""
    a = attr or (getattr(choice, "attr", None) if choice is not None else None)
    if not a:
        return "hajime-lesson"
    if any(o.get("oikomi") for o in options or []):
        kind = "-hard"
    elif choice is not None and getattr(choice, "sp", None):
        kind = "-sp"
    else:
        kind = ""
    return f"hajime-lesson-{a.lower()}{kind}"


def lesson_kind(label: str) -> tuple[str | None, str]:
    """hajime-lesson-vo-sp → ("Vo", "sp")；没有属性 → (None, normal)。"""
    parts = label.split("-")[2:]
    attr = {"vo": "Vo", "da": "Da", "vi": "Vi"}.get(parts[0]) if parts else None
    kind = parts[1] if len(parts) > 1 and parts[1] in ("sp", "hard") else "normal"
    return attr, kind


EXTRA_TURN_MAX = 3  # 追加回合超过这个（或负数）就当回合数读错


class LessonInfo:
    """一节初课程的画面读数 + 主数据对照（协调 11-18，配合 8a3a1e7 把课程接到 GNRPA；写进 exam_session.lesson）：
    - turns_total：开课时「残りターン数」（= limitTurn + 追加回合）；clear_target：开课时「CLEARまで」的数（还没得分）；
    - perfect_target：第一次出现「PERFECTまで N」时 = (当前属性值 − 开课时属性值) + N（课程分实时加在右上属性值上）；
    - 主数据：按 plan + 种类 + CLEAR 线找档位（modes.lesson_levels），数值唯一时 exam_extra_turn = turns_total − limitTurn、
      lesson_limit_up_score = perfect_target − resultTargetValueLimit；对不上 / 不唯一就留 None。
    - nth：这一局第几次上同种同属性的课（hajime-lesson-<attr>-<normal|sp|hard> 计数）。"""

    def __init__(self, label: str, nth: int, produce_id: str | None, idol_card_id: str | None):
        attr, kind = lesson_kind(label)
        self.produce_id, self.idol_card_id = produce_id, idol_card_id
        self.d = {"kind": kind, "attr": attr, "nth": nth, "turns_total": None, "clear_target": None, "perfect_target": None,
                  "param_start": None, "level_ids": None, "exam_extra_turn": None, "lesson_limit_up_score": None}  # fmt: skip
        self._limits = None
        self._pending_perfect = None
        self._turns_bad = False

    def restore(self, saved: dict) -> None:
        """续跑时课程已经开始：沿用上一段 trace 里这一节课的读数（回合数 / CLEAR 线 / 开课属性值 / 满分线），不再从画面重读。"""
        from hiro.state import modes

        for k in self.d:
            if k not in ("nth",) and saved.get(k) is not None:
                self.d[k] = saved[k]
        if self.d["clear_target"] is not None:
            self._limits = modes.lesson_limits(
                modes.lesson_levels(self.produce_id, self.idol_card_id, self.d["kind"], self.d["clear_target"])
            )
        self._turns_bad = (
            self.d["turns_total"] is None and saved.get("clear_target") is not None
        )  # 上一段已经判过读错：不再读

    @property
    def done(self) -> bool:
        return self.d["perfect_target"] is not None

    def feed(self, goal: str | None, hud: dict | None, turns: int | None) -> bool:
        """喂一帧的读数（goal 来自模板，hud / turns 只在需要时读）。返回有没有新内容。"""
        from hiro.state import modes

        d, changed = self.d, False
        if d["turns_total"] is None and turns is not None and not self._turns_bad:
            d["turns_total"], changed = turns, True
        if hud is None:
            return changed
        if (
            goal == "clear"
            and d["clear_target"] is None
            and hud.get("left") is not None
            and hud.get("param") is not None
        ):
            d["clear_target"], d["param_start"], changed = hud["left"], hud["param"], True
            levels = modes.lesson_levels(self.produce_id, self.idol_card_id, d["kind"], d["clear_target"])
            d["level_ids"] = [r["id"] for r in levels] or None
            self._limits = modes.lesson_limits(levels)
        if (
            goal == "perfect"
            and d["perfect_target"] is None
            and None not in (hud.get("left"), hud.get("param"), d["param_start"])
        ):
            v = hud["param"] - d["param_start"] + hud["left"]
            if v == self._pending_perfect:  # 加分动画中属性值还在跳：连续两次一样才采用
                d["perfect_target"], changed = v, True
            self._pending_perfect = v
        if self._limits is not None:
            limit_turn, perfect_limit = self._limits
            if d["turns_total"] is not None:
                extra = d["turns_total"] - limit_turn
                if not 0 <= extra <= EXTRA_TURN_MAX:
                    # 追加回合离谱（续跑时 6 回合读成 19 → +13，协调 11-18）：当读错，回合数和追加回合都留空，这节课不再读
                    logger.warning(
                        "初练习课：回合数 %s 比档位 limitTurn %s 多 %+d，当读错留空",
                        d["turns_total"],
                        limit_turn,
                        extra,
                    )
                    d["turns_total"], d["exam_extra_turn"], self._turns_bad, changed = None, None, True, True
                else:
                    d["exam_extra_turn"] = extra
            if d["perfect_target"] is not None:
                d["lesson_limit_up_score"] = max(0, d["perfect_target"] - perfect_limit)
        return changed

    def needs(self, goal: str | None) -> bool:
        """这一帧要不要 OCR：开课读数还缺，或者刚到 PERFECT 段、满分线还没算。"""
        d = self.d
        return ((goal == "clear" and d["clear_target"] is None) or (goal == "perfect" and d["perfect_target"] is None)
                or (d["turns_total"] is None and not self._turns_bad))  # fmt: skip


def lesson_clear_left(shot, hv) -> int | None:
    """练习课画面「CLEARまで N」的 N：目标不是通关线（PERFECT 段等）或读不到时 None。刷回忆 BAD 在出牌决策时现读（审查 #198 第 4 条）。"""
    if hv.lesson_goal(shot) != "clear":
        return None
    return (hv.read_lesson_hud(shot) or {}).get("left")


def hajime_core(scenario_mode: str):
    """HifCore 的初版：练习课按考试打、考试标签 hajime-mid1 / hajime-final、按名次判过线和再挑戦。"""
    from hiro.devices import active  # 用时再取 active.device / active.sleep（测试可替换）
    from hiro.exec.exam import run_exam
    from hiro.produce.hif import HifCore
    from hiro.state import modes
    from hiro.vision import hajime as hv

    class HajimeCore(HifCore):
        RETRY_JEWEL = (
            "ジュエル",
            "マニー",
        )  # 再挑戦确认框要花ジュエル或用マニー买券：取消（协调 11-17：只用免费次数和已有チケット）
        last_action_choice = None
        last_action_options: list = []  # noqa: RUF012
        last_exam_next = None
        _lesson_done = False  # 刚打完的练习课还有残帧：不重进，等处理过选行动页再开门

        # ---------------------------------------------------------------- 选行动
        def on_action_select(self, ctx=None):
            self._lesson_done = False
            self._lesson_done_at, self._lesson_reentries = None, 0
            return super().on_action_select(ctx)

        # ---------------------------------------------------------------- 练习课
        def on_practice_entered(self, ctx: Any) -> Any:
            from hiro.runtime.loop import STAY, stop

            reenter = False
            # 这一节中途交回了主循环（画面离开考试 / 执行层看门狗）时的课程标签：回到课程画面重进同一节不重复计数（下面按标签比对）
            resume, self.exam_resume_label = self.exam_resume_label, None
            if self._lesson_done:
                done_at = getattr(self, "_lesson_done_at", None) or time.monotonic()
                self._lesson_done_at = done_at
                if time.monotonic() - done_at < LESSON_REENTER_S:
                    return STAY  # 刚打完的残帧：不算「有操作」，主循环的空闲看门狗照常计时
                n = (getattr(self, "_lesson_reentries", 0) or 0) + 1
                if n > LESSON_REENTER_MAX:
                    return stop(f"练习课判了结束，课程 HUD 一直还在，重进 {n - 1} 次仍没打完")
                self._lesson_reentries = n
                logger.warning("初练习课：判了结束 %.0fs 后课程 HUD 还在，当误判，重进这一节（第 %d 次）",
                               time.monotonic() - done_at, n)  # fmt: skip
                recover = getattr(getattr(self, "s", None), "recover", None)
                if callable(recover):
                    recover("page_misjudged", f"练习课误判结束，HUD 还在，重进（第 {n} 次）")
                self._lesson_done, reenter = False, True
            img = active.device.screenshot()
            label = lesson_label(hv.lesson_attr(img), self.last_action_choice, self.last_action_options)
            key = "-".join(str(x) for x in lesson_kind(label))
            reenter = reenter or (resume is not None and resume == label)
            counts = self.__dict__.setdefault("_lesson_counts", {})
            if not reenter:  # 重进同一节：不重复计数
                self.lesson_count += 1
                type(self).lessons_done = self.lesson_count
                counts[key] = counts.get(key, 0) + 1
            counts.setdefault(key, 1)
            prod = self.s.state.produce or {}
            info = LessonInfo(
                label,
                counts[key],
                prod.get("mode") or scenario_mode,
                prod.get("idol_card_id") or getattr(self.profile, "idol_id", None),
            )
            logger.info("初练习课：%s（第 %d 节，同种同属性第 %d 次）", label, self.lesson_count, counts[key])
            if (saved := self._lesson_from_trace(label, reenter=reenter)) is not None:
                info.restore(saved)
                logger.info("初练习课：续跑，沿用上一段 trace 的课程读数 %s", info.d)
            self._lessons_entered = getattr(self, "_lessons_entered", 0) + 1
            self.rec.log("exam_enter", image=img, exam=label)
            self.s.state.exam_session.label = label
            self.s.state.exam_session.lesson = dict(info.d)
            gone: dict[str, float | None] = {"since": None}
            from hiro.brain import farm

            farming = farm.mode() == "bad"
            live: dict = {}  # 刷回忆：每帧的「CLEARまで N」（BadLessonAdvisor 看它决定还出不出牌）

            def ended(shot) -> bool:
                goal = hv.lesson_goal(shot)
                if farming and goal == "clear":
                    hud = hv.read_lesson_hud(shot) or {}
                    if hud.get("left") is not None:
                        live["left"] = hud["left"]
                if goal is not None and info.needs(goal):
                    turns = hv.lesson_turns(shot) if info.d["turns_total"] is None else None
                    if info.feed(goal, hv.read_lesson_hud(shot), turns):
                        self.s.state.exam_session.lesson = dict(info.d)
                        logger.info("初练习课读数：%s", info.d)
                if goal is not None or hv.lesson_turns_shown(shot):
                    # 左上剩余回合还在：卡停在选中态（正中换成分数预览）之类，课程没结束（G1-F6）
                    gone["since"] = None
                    return False
                now = time.monotonic()
                gone_since = gone["since"]
                if gone_since is None:
                    gone["since"] = now
                    return False
                return now - gone_since >= LESSON_END_S

            wrap = None
            if farming:
                # 包在 run_exam 最后选定的出招外面（strategy.json 换了出牌插件也照样停手，CodeRabbit #198）
                wrap = lambda a: farm.BadLessonAdvisor(a, live, lambda: info.d.get("clear_target"), farm.margin_ratio(),  # noqa: E731
                                                       read_left=lambda: lesson_clear_left(active.device.screenshot(), hv))  # fmt: skip

                logger.info("刷回忆 BAD：这节课离通关线还差通关线的 %.0f%% 以内就不再出牌", farm.margin_ratio() * 100)
            rec = self.rec
            assert rec is not None
            try:
                run_exam(
                    self.brain,
                    label,
                    rec,
                    ended,
                    session=self.s,
                    advisor=self.advisor,
                    wrap=wrap,
                    deciders=getattr(self, "deciders", None),
                )
            except HandBack:
                self.exam_resume_label = label
                raise
            if farming and self.s is not None:
                self.s.note(f"刷回忆 BAD：{label} 结束时离通关还差 {live.get('left')}")
            self.rec.log("exam_end", image=active.device.screenshot(), exam=label, lesson=info.d)
            self.s.note(f"初练习课 {label}：{info.d}")
            self._lesson_done, self._lesson_done_at = True, time.monotonic()

        def _lesson_from_trace(self, label: str, reenter: bool = False) -> dict | None:
            """上一段 trace 停在这一节课里（最后一步的 exam_session.label 就是它、带课程读数）：返回那份读数；否则 None。
            只在这个进程进第一节课时沿用（续跑刚起来）：N273（12-07 Windows 第 49 张）当前段也算在 trace 里、课程标签不分第几节，
            同一段一直在跑时第 3 节 Vi 课沿用了第 2 节的读数（param_start 是第 2 节开课时的属性，课程预览也没读）。
            reenter：这一节中途交回主循环后重进同一节（执行层看门狗 / 画面离开考试），照旧沿用本节读数。"""
            import json

            if getattr(self, "_lessons_entered", 0) and not reenter:
                return None
            last = None
            try:
                dirs = self._prior_trace_dirs()
            except Exception:  # noqa: BLE001  没有 trace（测试替身）
                return None
            for d in dirs:
                try:
                    with (d / "steps.jsonl").open(encoding="utf-8") as f:
                        for line in f:
                            try:
                                step = json.loads(line)
                            except ValueError:
                                continue
                            es = (step.get("state_after") or step.get("state") or {}).get("exam_session")
                            if es is not None:
                                last = es
                except OSError:
                    continue
            if (
                last
                and last.get("label") == label
                and isinstance(last.get("lesson"), dict)
                and last["lesson"].get("clear_target") is not None
            ):
                return last["lesson"]
            return None

        def on_practice_exited(self):
            pass

        # ---------------------------------------------------------------- 考试
        def _battle_label(self, ctx) -> str:
            if getattr(self, "s", None) is not None:
                self.s.state.exam_session.lesson = None  # 考试不是课程
            n = self.exam_count
            self.exam_count += 1
            type(self).exams_done = self.exam_count
            stage = (
                self.last_exam_next
                or self._exam_next_from_trace()
                or self._stage_by_turns()
                or ("mid1" if n == 0 else "final")
            )
            return f"hajime-{stage}"

        def _exam_next_from_trace(self) -> str | None:
            """续跑：本进程还没到过选行动页（last_exam_next 是空的）时，取之前 trace 段里最后一次读到的页头 exam_next
            （协调 11-18：最終第 1 回合停机后续跑，被按「第几场」标成了 hajime-mid1）。"""
            import json

            last = None
            try:
                dirs = self._prior_trace_dirs()
            except Exception:  # noqa: BLE001  没有 trace（测试替身）
                return None
            for d in dirs:
                try:
                    with (d / "steps.jsonl").open(encoding="utf-8") as f:
                        for line in f:
                            if '"exam_next"' not in line:
                                continue
                            try:
                                step = json.loads(line)
                            except ValueError:
                                continue
                            v = ((step.get("state_after") or step.get("state") or {}).get("page_fields") or {}).get(
                                "exam_next"
                            )
                            last = v or last
                except OSError:
                    continue
            return last if last in ("mid1", "mid2", "final") else None

        def _stage_by_turns(self) -> str | None:
            """画面上的剩余回合比中間的总回合数多：只能是最終（初：中間 9 回合、最終 11 回合，主数据战斗配置）。读不到 / 分不出 None。"""
            try:
                from hiro.vision.hif import read_hif_exam

                remaining = read_hif_exam(active.device.screenshot()).get("remaining_turns")
                if not remaining:
                    return None
                prod = self.s.state.produce or {}
                idol = str(prod.get("idol_card_id") or getattr(self.profile, "idol_id", None) or "")
                mode_name = str(prod.get("mode") or scenario_mode)
                turns = {
                    st.kind: modes.audition_turns(mode_name, idol, st.kind) for st in modes.auditions(mode_name, idol)
                }
            except Exception:  # noqa: BLE001  识别 / 主数据不可用
                return None
            mid = turns.get("mid1")
            return "final" if mid and remaining > mid else None

        def _retry_if_failed(self, label: str, *, timeout: float = RESULT_WAIT_S) -> bool:
            """结算名次页：名次没进前 pass_rank（初前 3）就再挑戦（_click_retry：免费 / 已有チケット、每场最多 3 次、ジュエル / マニー 取消）。
            返回是否已发起再挑戦。"""
            from hiro.produce.ops import button_text
            from hiro.vision.ocr import screen_texts

            deadline = time.monotonic() + timeout
            res = None
            img: Any = None
            while res is None:
                img = active.device.screenshot()
                res = hv.exam_rank(img)
                if res is None:
                    if time.monotonic() >= deadline:
                        logger.warning("%s 打完 %.0fs 没等到结算名次页，交回主循环", label, timeout)
                        return False
                    active.sleep(0.5)
            assert img is not None
            need = need_rank(label, modes.mode(scenario_mode).pass_rank, getattr(self, "final_rank", None))
            passed = hv.result_passed(res, need)
            self.rec.log("exam_result", image=img, exam=label, result={**res, "passed": passed})
            # 结算页字段转换（vision.observe._hif_result_observation）按 my_score 取玩家分：原来传 score，trace 里分数一直是空，
            # 结束报告只好退回用考试最后一步的画面分（N80：中间考试报 857、结算 900 Pt）
            self.s.observe(scene="HIF_EXAM_RESULT", img=img, fields={"my_score": res.get("score"), "rank": res["rank"], "passed": passed,
                                                                      "retry": res.get("retry")})  # fmt: skip
            logger.info(
                "%s 结算：第 %s 名（%s Pt），%s",
                label,
                res["rank"],
                res.get("score"),
                "过线" if passed else f"没进前 {need}",
            )
            if passed:
                return False
            from hiro.devices.dmm_locale import resolve_dmm_locale

            eff_locale = resolve_dmm_locale()
            texts = screen_texts(img) if eff_locale == "ja" else screen_texts(img, locale=eff_locale)
            btn = next((t for t in texts if button_text(t.text, "再挑戦") and t.rect.center.y > 900), None)
            if btn is None:
                self.s.note(f"{label} 第 {res['rank']} 名没进前 {need}，没有再挑戦按钮，继续")
                return False
            kind = (
                self._click_retry(label, btn, texts)
                if eff_locale == "ja"
                else self._click_retry(label, btn, texts, locale=eff_locale)
            )
            if kind is None:
                return False
            # 初不核对考试有没有重开：点了「決定」就记账（同原来；_click_retry 只记「点了決定」）
            self._retry_used(label)
            self.s.note(f"{label} 第 {res['rank']} 名没进前 {need}，使用再挑戦（{kind}）")
            self.exam_restarted = True
            self.exam_count -= 1
            type(self).exams_done = self.exam_count
            self.rec.log("exam_retry", exam=label, retry_kind=kind)
            return True

    HajimeCore.__name__ = HajimeCore.__qualname__ = "HajimeCore"
    return HajimeCore


def hajime_main_attr(idol: str, mode: str, plan: dict | None) -> str | None:
    """初没给 --main-attr 时的主属性：开局编成方案是为初生成的（plan.mode 是初）就用方案的；否则按项目定的默认（formation_plan.default_main，
    广在初是 Vo，用户 11-20）；都没有 None（决策器按支援卡编成 / 成长率推）。为 H.I.F 生成的方案（主 Da）不拿来开初。"""
    from hiro.brain.formation_plan import default_main
    from hiro.state.modes import HAJIME, family

    if plan and plan.get("main_attr") and family(plan.get("mode")) == HAJIME:
        logger.info("初主属性：开局编成方案（%s）的 %s", plan.get("mode"), plan["main_attr"])
        return plan["main_attr"]
    attr = default_main(idol, mode)
    if attr:
        logger.info(
            "初主属性：项目默认 %s%s",
            attr,
            "（编成方案不是为初生成的，没用它的主属性）" if plan and plan.get("main_attr") else "",
        )
    return attr


def run(args) -> int:
    from hiro import formation_env
    from hiro.brain import guides
    from hiro.contracts import TraceWriter
    from hiro.devices import active, open_device
    from hiro.devices.base import DeviceError
    from hiro.loop.landscape import LandscapeGuard
    from hiro.loop.session import Session
    from hiro.produce.handlers import make_handlers
    from hiro.runtime import finish, play
    from hiro.runtime.loop import Runtime
    from hiro.runtime.nia_sample import Sampler, set_mode
    from hiro.vision.classify import PageHit, classify

    guides.refresh_if_stale()  # 偶像卡攻略包：没有或超过 24 小时就下载，失败不阻塞（协调 11-20）
    sup_arg = getattr(args, "support_set", None)
    mem_arg = getattr(args, "memory_set", None)
    if sup_arg is not None or mem_arg is not None:
        formation_env.apply_formation_plan(args.idol, support_set=sup_arg, memory_set=mem_arg)
    else:
        formation_env.apply_formation_plan(args.idol)
    from hiro.brain import farm

    if farm.mode() == "bad":
        try:
            targets = farm.check_targets()  # 转写目标解析不出就开局前停下，不让相談删卡删掉它（审查 #198 第 2 条）
        except ResumeBlocked as e:
            return outcome.stop_for(e)
        logger.info("刷回忆：转写目标 %s", "、".join(sorted(targets)))
    support_set = sup_arg if sup_arg is not None else formation_env.SUPPORT_SET
    memory_set = mem_arg if mem_arg is not None else formation_env.MEMORY_SET
    if args.command == "new" and (support_set is None or memory_set is None):
        outcome.stop("new 开局要编成号：--support-set / --memory-set，或开局编成方案", kind="usage")
        return 2
    from hiro.runtime.segments import resume_difficulty, trace_name

    session = Session(
        TraceWriter(name=trace_name("hajime", args.command, args.trace))
    )  # 续跑接上一段（体力 / P / 属性 / step 打底）
    # 续跑不给难度：接上一段 trace 的（原来缺省 REGULAR，LEGEND / MASTER 续跑按 REGULAR 算）
    if args.difficulty is None:
        args.difficulty = (
            resume_difficulty(Path(session.trace.dir), MODES, DEFAULT_DIFFICULTY)
            if args.command == "resume"
            else DEFAULT_DIFFICULTY
        )
    mode = MODES[args.difficulty]
    if args.main_attr is None:
        args.main_attr = hajime_main_attr(args.idol, mode, formation_env.ACTIVE_PLAN)
    Core = hajime_core(mode)
    for k, v in {
        "session": session,
        "use_llm": not args.no_llm,
        "llm_spec": args.llm,
        "main_attr": args.main_attr,
        "exams_done": 0,
        "final_rank": args.final_rank,
    }.items():
        setattr(Core, k, v)
    core = Core(scenario="qualify", idol=args.idol)
    set_mode(session, mode)
    from hiro.devices import device_name
    from hiro.devices.dmm_components import (
        PendingVerificationBlockedError,
        assert_dmm_tasks_allowed,
        discover_dmm_game_dir,
        resolve_dmm_locale,
    )
    from hiro.devices.dmm_lifecycle import ManualInterventionRequired, prepare_gaku_task_device

    if device_name() in ("dmm", "dmm-gaku"):
        try:
            eff_locale = resolve_dmm_locale()
            assert_dmm_tasks_allowed(game_dir=discover_dmm_game_dir(), locale=eff_locale)
        except PendingVerificationBlockedError as e:
            logger.error("%s", e)
            print(str(e))
            return 3
    sampler = Sampler(classify, Path(args.out), nia=False)  # 存帧 + TOWER_EXAM 当 EXAM
    device = open_device()
    lease = None
    try:
        lease = prepare_gaku_task_device(device, owner_prefix="hajime")
    except (DeviceError, ManualInterventionRequired) as e:
        logger.error("设备出错，停机：%s: %s", type(e).__name__, e)
        print(f"设备出错，停机：{e}")
        return 3
    rt = Runtime(raw_device=device, classify=sampler, handlers=make_handlers(core), advance=play.advance, session=session,
                 landscape=LandscapeGuard(active=getattr(device, "name", "") == "maatools"), idle_stop_s=play.IDLE_STOP_S,
                 rescue=not args.no_llm)  # fmt: skip
    active.use(rt)
    logger.info("初：%s（%s），帧存到 %s", args.difficulty, mode, sampler.out)
    rt.device.on_tap = lambda x, y: sampler.save_tap(rt.screen.frame, x, y)
    raw_shot = rt.screen.shot

    def opening_shot():  # 开局阶段（rt.drive 不调 classify）：画面变了就存，页面名 opening
        f = raw_shot()
        sampler.save(f.img, PageHit("opening", "opening"))
        return f

    def start_new():
        rt.screen.shot = opening_shot
        finish.finish_produce_end(rt, go_home=True)
        new_produce(rt, args.difficulty, idol=args.idol, support_set=support_set, memory_set=memory_set, plan=formation_env.ACTIVE_PLAN,
                    rental_attr=args.main_attr, main_attr=args.main_attr, **opening.start_kw(args))  # fmt: skip

    def resume():
        rt.screen.shot = opening_shot
        finish.resume_produce(rt)

    def play_until():
        rt.screen.shot = raw_shot
        set_mode(session, mode)
        rt.run(until=lambda: getattr(rt, "finished", False))

    try:
        # 日切换（日本时间 5 点）：回首页后重新开局 / 续跑（同 H.I.F），不再整段 traceback 退出
        play.segment_with_date_changes(rt, session, new=start_new if args.command == "new" else None, resume=resume,
                                       play_until=play_until)  # fmt: skip
        return 0
    except (ResumeBlocked, DeviceError) as e:  # 停机交给人（设备没了 / 连续空帧也是），不带着 traceback 整个崩掉
        return outcome.stop_for(e)
    finally:
        active.use(None)
        device.close()
        if lease is not None:
            lease.release()


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="初（新主循环）")
    ap.add_argument("command", choices=["new", "resume"])
    ap.add_argument("--idol", required=True, help="偶像卡 skin id（同 run_hif）")
    ap.add_argument(
        "--difficulty", choices=sorted(MODES), default=None, help="new 缺省 regular；resume 缺省接上一段 trace 的难度"
    )
    ap.add_argument("--main-attr", default=None)
    ap.add_argument(
        "--boost",
        choices=("on", "off"),
        default=None,
        help="开局用不用双倍券（獲得量上昇アイテム）；不给 = off（缺省不用券）",
    )
    ap.add_argument(
        "--event",
        choices=("on", "off"),
        default=None,
        help="new 时剧本页「イベントモード」开关：on = 活动模式、off = 普通模式；不给 = 保持游戏现状",
    )
    ap.add_argument("--support-set", type=int, default=None)
    ap.add_argument("--memory-set", type=int, default=None)
    ap.add_argument("--no-llm", action="store_true")
    ap.add_argument(
        "--final-rank", type=int, default=None, help="期末要到第几名，没到就用再挑戦（免费 / チケット，规则同落选）"
    )
    ap.add_argument("--llm", default=os.environ.get("HIRO_LLM"))
    ap.add_argument("--trace", default=None)
    ap.add_argument("--out", default=str(DEFAULT_OUT), help="存帧目录")
    logging.basicConfig(level=logging.INFO, format="[%(asctime)s] [%(levelname)s] [%(name)s] %(message)s")
    return run(ap.parse_args(argv))


if __name__ == "__main__":
    raise SystemExit(outcome.main(main))
