# 部分逻辑基于 KAA（kotones-auto-assistant，GPL-3.0）的培育流程
"""数字小广的 HIF 培育策略。

新主循环（hiro.runtime）的处理器在每个页面调 HifCore；每个决策点按 observe → reduce → decide → act → verify 走一遍，
全部经契约对象记入 trace（hiro.loop.session.Session）：
- 考试出牌：hiro.exec.exam.run_exam，局面来自 ExamStateSource 插件、每一步由 ExamAdvisor 插件决定（hiro.plugins；
  默认 = 画面识别 + 状态机记账、社区规则 + LLM：规则 → 本回合计划 → LLM → 硬约束 → 兜底），饮料和跳过也由它决定。
- 选行动、选卡、选饮料、授業 / 外出、相談、轮间：hiro.brain.deciders.ProduceDeciders（决策会话维护；规则 → LLM → 社区兜底）。
  识别还没给的页面字段（相談货架、授業 / 外出选项、轮间可买项）缺失时决策器给保守动作并写 warnings。
  这里只做 observe → decide → 把契约 Action 翻译成点击 → verify。
原来套在 KAA 的 HifGrindStrategy 上（HiroHifStrategy），2026-11-25 去 KAA 第 3 批删了那层壳，只剩 HifCore。
"""

import logging
import re
import time
from dataclasses import replace
from pathlib import Path
from typing import Any

from hiro.brain.battle import BattleBrain
from hiro.brain.deciders import ProduceDeciders
from hiro.brain.llm import from_spec
from hiro.brain.state import profile_for
from hiro.contracts import Action, ActionKind, Candidate, Decision, ExecutionResult  # noqa: F401
from hiro.devices.active import Loop, device, sleep
from hiro.devices.active import clock as active_clock
from hiro.exec.exam import run_exam
from hiro.loop.errors import HandBack, ResumeBlocked
from hiro.loop.session import Session
from hiro.produce import ops
from hiro.produce.ops import button_text
from hiro.recorder import Recorder
from hiro.vision.hif import is_final_exam
from hiro.vision.ocr import find_text, screen_texts
from hiro.vision.textnorm import contains  # OCR 容错匹配（用户 11-21）
from hiro.vision.ui_templates import box, tap, tpl

logger = logging.getLogger(__name__)

ACTION_REQUIRED = ("stamina", "produce_point", "params", "options")
# 选行动页的关键读数：没有行动按钮、这几项又有缺的，多半不是真的选行动页（考试后演出 / 弹出，N201）
ACTION_KEY_FIELDS = ("stamina", "produce_point", "params")


def retry_button_greyed(img, rect) -> bool:
    """结算页「再挑戦」按钮是不是灰的（这一局的再挑戦次数用完，N308）。量文字框左 62 / 右 36 / 上 15 / 下 12 像素的按钮底板
    （720x1280 逻辑坐标；截图不是这个尺寸先缩放）：正常按钮是白底，近白像素约八成（实机 21 帧 0.77–0.83：初 / H.I.F / 本战 /
    偶像之路 / DMM）；灰按钮近白 0、亮度约 178（12-10 第 75 张）。只在近白 < 5% 且亮度 150–210 时判灰，判不准（读不到图、
    全暗的转场等）都当不灰，交给点了之后「没弹确认框 → 不算再挑戦」那条兜底。"""
    import cv2

    if img is None or rect is None:
        return False
    if img.shape[:2] != (1280, 720):
        img = cv2.resize(img, (720, 1280))
    x1, y1, x2, y2 = (int(v) for v in (rect.x1, rect.y1, rect.x2, rect.y2))
    roi = img[max(0, y1 - 15) : y2 + 12, max(0, x1 - 62) : x2 + 36]
    if roi.size == 0:
        return False
    hsv = cv2.cvtColor(roi, cv2.COLOR_BGR2HSV)
    white = float(((hsv[..., 2] > 235) & (hsv[..., 1] < 25)).mean())
    return white < 0.05 and 150 <= float(hsv[..., 2].mean()) <= 210


def _missing_key_fields(obs) -> list[str]:
    """选行动页这帧缺了哪些关键读数（N201）。"""
    fields = (getattr(obs, "fields", None) or {}) if obs is not None else {}
    return [k for k in ACTION_KEY_FIELDS if fields.get(k) is None]


TAP_RETRIES = 2
STOP_TAIL_WAIT = "已存帧，停下等你决定"  # 程序有意停下等人（不再挑戦）时的停机结尾；_stop 据此换日志说法
EXAM_END_LOOP_TIMEOUT = 90.0  # 考试结束后点「次へ」/ 结果页的总时长上限


def _drink_skip_done(boxes) -> bool:
    """勾「受け取らない」、点了底部按钮之后：出了「報酬スキップ」确认框，或画面上读得到字、「所持上限」红标没了，就算点成了。
    一个字都没读到（转场 / OCR 失败）不算证据，按没点成接着重试（#183 review）。"""
    texts = [t.text for t in boxes if t.text.strip()]
    if any("スキップ" in t for t in texts):
        return True
    return bool(texts) and not any("所持上限" in t for t in texts)


def drink_full_auto() -> bool:
    """开关 HIRO_DRINK_FULL_AUTO（用户 11-26 21:4x 定缺省开；=0 关，协调 11-17 原来缺省关）：选饮料页饮料已满时，
    LLM 给出的换 / 不换也照执行（原来只认 rule / sim，初 REGULAR 实机 LLM 和规则结论一样还是被当成「认不出」停机）；
    决策认不出（兜底）时默认跳过这瓶，不停机。换饮料策略按偶像流派定档、同档按社区顺序（#135）。"""
    import os

    return os.environ.get("HIRO_DRINK_FULL_AUTO", "1").strip() != "0"


def _page_name(page) -> str | None:
    return page.get("name") if isinstance(page, dict) else getattr(page, "name", None)


def _pending_only(state, name: str) -> bool:
    """name 页已经认出（pending_page）、还没在状态里稳定（state.page 仍是上一页）。"""
    return _page_name(getattr(state, "page", None)) != name and _page_name(getattr(state, "pending_page", None)) == name


def _confirm_on_top(img) -> bool:
    """「報酬スキップ」确认框盖在饮料溢出页上（标题模板，没命中再按弹窗标题 OCR）。"""
    from hiro.vision.pages import reward_skip_on_top

    return reward_skip_on_top(img)


def _forced_title(texts) -> str | None:
    """整帧文字里有游戏强制回标题的框（「日付変更」/「データ更新」+「タイトルへ」，同 hiro.loop.date_change 的判据）：返回「日切换」/
    「数据更新」，没有 None。只看文字（_retry_took_effect 的测试替身给的文字框没有坐标）。"""
    from hiro.loop import date_change as dc
    from hiro.vision.textnorm import contains_any

    words = [str(t.text).replace(" ", "").replace("　", "") for t in texts]
    # 容错比较：整帧 OCR 常把「タイトルへ」读成「タイトルヘ」（N221 实机帧）
    if not any(contains_any(s, dc.TO_TITLE) for s in words):
        return None
    if any(contains_any(s, dc.DATE_TITLES) for s in words):
        return "日切换"
    if any(contains_any(s, dc.DATA_UPDATE_TITLES) for s in words):
        return "数据更新"
    return None


def _dialog_on(img) -> bool:
    """画面上有橙黄标题条的弹窗盖着（像素判据 hiro.vision.pages.dialog_header）。不是截图（测试替身给 None）当没有。"""
    import numpy as np

    if not isinstance(img, np.ndarray) or img.ndim != 3:
        return False
    from hiro.vision.pages import dialog_header

    try:
        return dialog_header(img) is not None
    except Exception:  # noqa: BLE001  判不了就当没有（不挡原来的「按钮消失」判据）
        return False


def _tap_reward_skip_confirm(img) -> bool:
    """点「報酬スキップ」的「決定」：按钮模板，没命中再按 OCR 找按钮下半屏的「決定」字（小窗口下模板分数会掉）。返回是否点了。"""
    if tap("Common.ButtonConfirm", img, device.click):
        return True
    btn = find_text(img, lambda t: button_text(t, "決定"), rect=REWARD_SKIP_CONFIRM_AREA)
    if btn is None:
        return False
    device.click(*btn.rect.center)
    return True


EXAM_END_SETTLE = 2.0  # 考试结束后点「次へ」等按钮区变化的上限（原来固定睡 2s）


def _card_summary(card) -> dict | None:
    if card is None:
        return None
    return {"name": card.name, "id": card._id, "upgraded": bool(card.upgrade_count), "effect": card.effect_display_text}


REWARD_SKIP_CANCEL = (218, 1160)  # 「報酬スキップ」左下「キャンセル」（qualify6 帧 00412）
REWARD_SKIP_CONFIRM_AREA = (360, 1000, 360, 280)  # 「決定」在右下（x, y, w, h），和「キャンセル」左右对称


class UnhandledPage(ResumeBlocked):
    """我们没有接管的页面 / 钩子，或读不出、决策不合法：停下、存帧、报警（不重试，不交给 KAA 默认）。"""


class OcrUnavailable(UnhandledPage):
    """本进程的文字识别坏了（自检图都读不出，G1-F7）：停下；画面和逻辑没问题，重开进程续跑即可（调度层可据此自动重开一次）。"""


class PageLeft(Exception):
    """页内循环里发现画面已经离开这一页（Session.left_page）：退出循环，交回主循环。"""

    def __init__(self, page: str):
        super().__init__(page)
        self.page = page


def retry_tickets(boxes, *, locale: str | None = None) -> tuple[int, int] | None:
    """再挑戦确认框「所持 a → b / 持有 a → b」的 (a, b)；读不到 None。"""
    import re

    from hiro.devices.dmm_locale import resolve_dmm_locale

    eff = resolve_dmm_locale(locale)
    if eff == "zh-CN":
        from hiro.vision.localify_dict import normalize_display_text

        norm_items = [(normalize_display_text(t.text, field_scope="dialog")[0].replace(" ", ""), t) for t in boxes]
        row = next(
            (t for nt, t in norm_items if any(k in nt for k in ("持有", "拥有", "所持"))),
            None,
        )
    else:
        row = next((t for t in boxes if "所持" in t.text), None)
    if row is None:
        return None
    y = row.rect.center.y
    same = sorted((t for t in boxes if abs(t.rect.center.y - y) <= 20), key=lambda t: t.rect.center.x)
    nums = [int(n) for t in same for n in re.findall(r"\d+", t.text.replace(",", ""))]
    return (nums[-2], nums[-1]) if len(nums) >= 2 else None


def retry_cost(boxes, *, locale: str | None = None) -> str | None:
    """再挑戦确认框「所持 260 → 259」：张数减少 = 用了再挑戦チケット（"ticket"），不变 = 免费（"free"），读不到 None。
    第二十五局：只看「券」字，确认框写的是「再挑戦チケット」，用了一张券（260→259）却记成 free；免费那次框里也有「チケット」，
    所以按所持数前后判断。boxes：.text / .rect.center 的 OCR 结果（kotonebot ocr）。"""
    got = retry_tickets(boxes, locale=locale)
    if got is None:
        return None
    before, after = got
    if after == before - 1:
        return "ticket"
    if after == before:
        return "free"
    return None


def screen_retries_left(texts, *, locale: str | None = None) -> int | None:
    """结算页「再挑戦」按钮上方的「あと N回」→ N；zh-CN 同时支持「剩余N次 / 还可N次」。读不到 None。"""
    import re

    from hiro.devices.dmm_locale import resolve_dmm_locale

    eff = resolve_dmm_locale(locale)
    for t in texts or []:
        raw = getattr(t, "text", "") or ""
        m = re.search(r"あと\s*(\d)\s*回", raw)
        if m:
            return int(m.group(1))
        if eff == "zh-CN":
            from hiro.vision.localify_dict import normalize_display_text

            nt = normalize_display_text(raw, field_scope="dialog")[0].replace(" ", "")
            if m := re.search(r"(?:剩余|还剩|还可|可再挑战)\s*(\d)\s*次", nt):
                return int(m.group(1))
    return None


def finals_label_round(npc_round: int | None, turns: int | None) -> int | None:
    """开考时判本战第几轮。R1 9 回合、R2 12 回合：剩余回合 > 9 一定是 R2；
    否则用 NPC 目标分归的轮（识别层已按主数据区间核对、两位矛盾时给 None）；
    NPC 判不了而剩余回合正好 9：R2 开考是 12，只能是 R1 刚开考（Windows 第三局 R1 开考帧 NPC 读成 [599562, 303083]）。
    都判不了给 None，调用方退回 KAA。"""
    if turns is not None and turns > 9:
        return 2
    if npc_round in (1, 2):
        return npc_round
    return 1 if turns == 9 else None


def _acquire_overlay(img) -> dict | None:
    """画面上是不是盖着获得演出（名称栏认得出主数据里的卡 / 饮料 / P 道具）；不是截图数组时 None。
    名称栏按 720×1280 坐标读，设备截图是原始分辨率，先缩放。"""
    from hiro.vision.deck import read_acquire_popup
    from hiro.vision.ui_templates import normalize

    import numpy as np

    if not isinstance(img, np.ndarray):
        return None
    return read_acquire_popup(normalize(img), art=False)


def interval_hp_goal(deciders, max_hp: int) -> int:
    """轮间回体力一次按够的格数、离开前的体力检查用的目标。用户 2026-11-01：不用回满（広 有回血、エウレカ 在 HP ≤ 50% 才触发）→ 兜底刚过半血；
    决策（模拟、规则兜底、货架未识别）定了更高的目标（ProduceDeciders.interval_target_hp）时用它，两边同一口径
    （第十二局：决策 24、收尾 17；12-02 千奈本战：决策 40、执行 21 → 同一动作 3 次「重复无效动作」停机）。"""
    return max(max_hp // 2 + 1, min(max_hp, getattr(deciders, "interval_target_hp", None) or 0))


def handoff_screen(img, outcome: bool = False) -> str:
    """再挑戦交给人时看画面（retry_handoff.wait 的 look）：exam（考试中）/ passed、failed（带再挑戦的结算页，outcome=True 时读玩家行
    突破 / 敗退）/ result（结算页但没读或没读出突破 / 敗退，或本战排名页）/ other。过线的结算页也有「再挑戦」按钮，只看按钮会把过线
    当成没过（12-02 千奈 qualify-2）。读突破 / 敗退要整页 OCR（SIMD 约 1.3 s，RapidOCR 10–20 s），只在你打过之后读。"""
    from hiro.vision.hif import is_hif_exam, is_hif_result, read_hif_result

    if is_hif_exam(img):
        return "exam"
    if not any(button_text(t.text, "再挑戦") and t.rect.center.y > 900 for t in screen_texts(img)):
        return "other"
    passed = read_hif_result(img).get("passed") if outcome and is_hif_result(img) else None
    return "result" if passed is None else ("passed" if passed else "failed")


class HifCore:
    """H.I.F 培育的决策和执行（不依赖 KAA）：每个页面的 observe → decide → act → record。
    新主循环（hiro.runtime）的处理器调这里（hiro.produce.handlers）。
    共享状态放在类属性上（run_hif 用 setattr 注入、跨实例保留），方法里一律通过 type(self) 读写。"""

    recorder: Recorder | None = None
    session: Session | None = None  # run_hif 注入；None 时自动建一个（trace 仍会写）
    use_llm: bool = True  # run_hif 的 --no-llm 会关掉，只用规则与兜底
    exams_done: int = 0  # 已完成的选拔 / 本战考试场数（进程内跨重启保留）
    lessons_done: int = 0
    main_attr: str | None = None  # run_hif 的 --main-attr：Vo / Da / Vi；支援卡编成识别到位前靠它指定
    llm_spec: str | None = None  # run_hif 的 --llm：claude:sonnet / openai:<model>，None 读 HIRO_LLM

    def __init__(self, *, scenario: str, idol: str | None) -> None:
        """scenario：qualify（选拔）/ main（本战）；idol：偶像卡 skin id。"""
        rec = type(self).recorder
        if rec is None:
            rec = Recorder()
            type(self).recorder = rec
        sess = type(self).session
        if sess is None:
            from hiro.contracts import TraceWriter

            sess = Session(TraceWriter())
            type(self).session = sess
        self.rec: Recorder = rec
        self.s: Session = sess
        logger.info("Decision log: %s；trace: %s", self.rec.dir, self.s.trace.dir)
        self.scenario = scenario
        self.profile = profile_for(idol)
        llm = from_spec(self.llm_spec) if self.use_llm else None
        self.brain = BattleBrain(self.profile, llm)
        # 特別指導：执行器有了（游戏执行-04），但定制页 cards 识别还没有，进去也只能直接结束 → 暂不进候选（选行动按候选顺序兜底）
        self.deciders = ProduceDeciders(
            self.profile,
            llm,
            main_attr=self.main_attr,
            unavailable_options=self.UNAVAILABLE_OPTIONS,
            change_controlled=True,
        )  # 决策会话的培育决策器；换卡已由 on_skill_card_change 按决策执行（GameState → Decision）
        # 续跑：从同一局之前的 trace 段（<基名>、<基名>-rN）恢复本局已拿到的卡，决策器据此判断必拿卡是否已齐（牌组识别接入前的兜底）
        from hiro.formation_env import MEMORY_CARDS

        restored_cards = self._picked_cards_from_trace()
        self.deciders.picked_musts |= set(MEMORY_CARDS) | restored_cards  # 回忆带的卡算已有
        self.deciders.farm_picked = self._farm_picked_from_trace()  # 刷回忆删卡正向名单：之前各段里选卡确认领到的
        self._load_finals_context()
        self._seed_produce_from_trace()
        self._seed_idol_item()
        # 同一进程内崩溃重启（run_hif 的 _supervised_resume）时沿用已完成的场次；跨进程续跑用 run_hif --exams-done，
        # 没给时从之前的 trace 段数（dmmt2：续跑后第 2 场记成 qualify-1）
        seeded_exams = 0
        if not type(self).exams_done and self.scenario == "qualify":
            type(self).exams_done = seeded_exams = self._exams_done_from_trace()
        self._arm_resume_check(restored_cards, seeded_exams)
        self.exam_count = type(self).exams_done
        self.lesson_count = type(self).lessons_done
        self.advisor = self._exam_advisor(llm)
        self.rec.log("strategy_init", idol=idol, profile=self.profile.idol_id if self.profile else None,
                     llm=f"{llm.name}:{llm.model}" if llm else None)  # fmt: skip

    def _exam_advisor(self, llm):
        """考试出招插件。缺省 / 环境变量指定的实现是 BenchAdvisor 一系（缺省 SearchAdvisor：Rust 搜索，搜不了退回 bench 中转层；
        BenchAdvisor：bench 算法出牌，出错退回规则；关掉 bench 时是规则 + 同一个 LLM，--llm / --no-llm）时，带上 profile 和 llm 建；
        注册 / 入口点 / 别的实现原样用插件（返回 None，run_exam 自己取插件）。11-14 以前这里缺省时直接建 BenchAdvisor，
        把插件表里的缺省 SearchAdvisor 绕过去了（协调：H.I.F 实机全是「bench：uinet」）。"""
        from hiro import plugins
        from hiro.bench_bridge.advisor import BenchAdvisor

        src = plugins.source("exam_advisor")
        kind, _, spec = src.partition(":")
        if kind not in ("default", "env"):
            return None
        try:
            cls = plugins._load(spec)
        except Exception:  # noqa: BLE001  写错 / 缺依赖：交给 run_exam 取插件时报
            return None
        if not (isinstance(cls, type) and issubclass(cls, BenchAdvisor)):
            return None
        adv = cls(self.profile, llm)
        if llm is None:  # --no-llm：只用规则（RuleLLMAdvisor 收到 None 会去读 HIRO_LLM）
            adv.rules.brain = BattleBrain(self.profile, None)
        return adv

    # ---------------------------------------------------------------- 选行动
    @staticmethod
    def _match_button(action: Action, buttons: list):
        """契约 ProduceNext(option, attr, sp) → 当前画面上能点的行动按钮（精确匹配优先；SP 与普通不混判）。"""
        if action.kind is not ActionKind.PRODUCE_NEXT:
            return None
        want = (action.args.get("option"), action.args.get("attr"), action.args.get("sp"))
        for b in buttons:
            if (b.option, b.attr) == want[:2] and (b.option != "training" or bool(b.sp) == bool(want[2])):
                return b
        for b in buttons:  # SP 判断与识别不一致时退一步：同课程同属性
            if (b.option, b.attr) == want[:2]:
                return b
        return None

    ACTION_WAIT_RETRIES = 3
    # 判成选行动页、画面上却一个行动按钮都没有时，最多回主循环重判这么久（秒）才停机
    NO_ACTION_PAGE_MAX_S = 60.0
    # 两次进入之间隔了这么久（秒）说明中间走过别的页（演出已结束），计时重新开始
    NO_ACTION_GAP_S = 30.0  # 两次进入隔这么久才算中间走了别的页、重新计时。一轮要先 Wait 重读 3 次（各跑一次 OCR，Windows 整屏约 2 s），5 s 太短会让同一段演出每轮都重置、60 s 上限失效
    _no_action_since: float | None = None
    _no_action_last: float | None = None

    def _no_action_page_wait(self) -> bool:
        """N201：判成选行动页，但画面上一个行动按钮都没有、关键读数也缺（12-03 Windows 第 23 张：中间考试后「試験クリア」演出、支援效果弹出，
        審査基準 + 右下 P手帳 都在，被判成选行动页；重读 3 次仍 Wait 就停机了，游戏过一会儿自己走到了 Pアイテム 选择框）。
        这不是真的选行动页：记 page_misjudged、回主循环重判，返回 True。从第一次遇到算起超过 NO_ACTION_PAGE_MAX_S 返回 False（照旧停机）。
        计时在读到真的决策、或主循环处理了别的页面时清零（reset_no_action_wait，hiro.produce.handlers），一段演出一段算。
        有按钮却决策 Wait 的（第十九局读数被拦那种）、没按钮但读数齐全的（按钮没认出来，要补逻辑）不走这里，照旧停。"""
        now = active_clock()  # 录屏暂停期间不走：暂停再恢复不会把暂停的时长算进 60 秒（#352 review）
        if self._no_action_since is None or (
            self._no_action_last is not None and now - self._no_action_last > self.NO_ACTION_GAP_S
        ):
            self._no_action_since = now
        self._no_action_last = now
        waited = now - self._no_action_since
        if waited > self.NO_ACTION_PAGE_MAX_S:
            return False
        if self.s is not None:
            self.s.recover(
                "page_misjudged",
                f"判成选行动页但画面上没有行动按钮（已等 {waited:.0f} 秒），多半是演出 / 弹出，回主循环重判",
            )
        sleep(1.0)
        return True

    def reset_no_action_wait(self) -> None:
        """离开「没有行动按钮的选行动页」：计时清零（主循环处理别的页面时调）。"""
        self._no_action_since = None
        self._no_action_last = None

    def _with_page_buttons(self, buttons: list) -> list:
        """模板认出的行动按钮 + 选行动页读数里有位置、但模板没认出的选项（N.I.A「自主レッスン」等，11-17 N.I.A 采样：
        决策 training/Da 在画面上没有对应的模板按钮就停了）。同一 (选项, 属性) 已有模板按钮的不补。"""
        from hiro.vision.action_buttons import ActionButton
        from hiro.vision.ocr import Box

        have = {(b.option, b.attr) for b in buttons}
        extra = []
        for o in (self.s.state.page_fields or {}).get("options") or []:
            c = o.get("center")
            if not c or not o.get("option") or (o["option"], o.get("attr")) in have:
                continue
            x, y = int(c[0]), int(c[1])
            extra.append(ActionButton(o["option"], o.get("attr"), o.get("sp"), Box(x - 40, y - 40, x + 40, y + 40), ""))
            have.add((o["option"], o.get("attr")))
        return [*buttons, *extra]

    def on_action_select(self, ctx=None):
        """选行动：识别可点的行动按钮（hiro.vision.action_buttons，替换 KAA fetch_available_actions）→ 决策 → 提交
        （hiro.produce.action_select.action_commit）。决策和全部候选都对不上按钮时：KAA 主循环仍交给 KAA，新主循环停机。"""
        from hiro.produce.action_select import action_commit
        from hiro.vision.action_buttons import available_actions

        t0 = time.monotonic()
        self._maybe_probe_schedule()
        obs = self.s.observe_complete("ACTION_SELECT", ACTION_REQUIRED)
        # 先等选行动页读完整（淡入结束、能点了）再开牌组一览（第二十局开局：页面刚出来就点，一览很晚才弹）
        self._maybe_review_deck()
        buttons = self._with_page_buttons(available_actions(device.screenshot()))
        d = self.deciders.decide("ACTION_SELECT", self.s.state)
        for _ in range(self.ACTION_WAIT_RETRIES):
            # 决策器异常 / 读数被拦（第十九局本战第 1 天 Da 2296 读成 3296 被不变量拦下 → 决策器缺属性抛异常 → Wait）：
            # 重新截图观测再决策，不把 Wait 交给 KAA（它会按 v0 规则自己选，第十九局因此盲进了 Vi 授業）
            if d.action.kind is not ActionKind.WAIT:
                break
            sleep(self.SELECT_RETRY_WAIT)
            device.screenshot()
            obs = self.s.observe_complete("ACTION_SELECT", ACTION_REQUIRED)
            buttons = self._with_page_buttons(available_actions(device.screenshot()))
            d = self.deciders.decide("ACTION_SELECT", self.s.state)
        if d.action.kind is ActionKind.WAIT:
            from hiro.vision.ocr import ocr_health

            fields = (self.s.state.page_fields if self.s is not None else None) or {}
            if not fields.get("options") and (bad := ocr_health()):
                # G1-F7：画面上明明有按钮，但本进程文字识别坏了（选项 / 体力 / P 点都靠 OCR，属性数值走字体比对照样读得出）。
                # 重读不会好（同一进程每次都读空），重开进程续跑可恢复：报成单独的原因，不当「没有可选的行动」
                self._stop("ACTION_SELECT", f"文字识别失效（{bad}），选项读不出；重开进程续跑", obs=obs, decision=d,
                           exc=OcrUnavailable)  # fmt: skip
            if not buttons and _missing_key_fields(obs) and self._no_action_page_wait():
                from hiro.runtime.loop import STAY

                return STAY  # 没做事：不算「有操作」，主循环的空闲看门狗照常计时（#352 review）
            self._stop(
                "ACTION_SELECT",
                f"选行动重读 {self.ACTION_WAIT_RETRIES} 次决策仍是 Wait（{d.reason}），不交给 KAA 盲选",
                obs=obs,
                decision=d,
            )
        self._no_action_since = None  # 读到了真的决策：「没有行动按钮」的计时清零
        if d.action.kind is ActionKind.PRODUCE_NEXT and d.action.args.get("option") == "special_guidance":
            # 特別指導：KAA 没有这个行动，由我们的执行器进出（hiro.produce.special_guidance）
            self.s.record(obs, decision=d, timings_ms={"total": (time.monotonic() - t0) * 1000})
            if self._special_guidance(obs):
                return
            d = self.deciders.decide("ACTION_SELECT", self.s.state)  # 进不去：再决策一次，下面按候选走
            d = replace(d, warnings=[*d.warnings, "特別指導 没进去，改用候选"])
        choice = self._match_button(d.action, buttons)
        if choice is None and d.action.kind is ActionKind.PRODUCE_NEXT:
            # 首选执行不了（画面上没有这个按钮）：按决策器的候选顺序找第一个能执行的，不交给 KAA 的 v0 规则（它会回退成休息）
            alt = next(((c.action, a) for c in d.candidates if c.action != d.action
                        and (a := self._match_button(c.action, buttons)) is not None), None)  # fmt: skip
            self.s.recover("page_misjudged", f"选行动：{d.action} 不在画面上的可用行动里")
            if alt is not None:
                d.warnings.append(f"首选 {d.action} 无法执行（可用 {[b.label for b in buttons]}），改用候选 {alt[0]}")
                choice = alt[1]
            else:
                d.warnings.append(f"决策 {d.action} 与全部候选在可用行动 {[b.label for b in buttons]} 里都找不到")
        self.last_action_choice = (
            choice  # 初：练习课标签按选了哪个课程（属性 / SP / 追い込み）给（hiro.runtime.hajime）
        )
        self.last_action_options = list((self.s.state.page_fields or {}).get("options") or [])
        self.last_exam_next = (self.s.state.page_fields or {}).get("exam_next") or getattr(self, "last_exam_next", None)
        self.rec.log(
            "action_select",
            image=self.s.img,
            available=[b.label for b in buttons],
            choice=choice.label if choice else None,
            source=d.source,
            reason=d.reason,
        )
        logger.info("选行动 %s ← %s：%s", choice.label if choice else None, d.source, d.reason)
        if choice is None:
            if ctx is None:  # 新主循环：不交给 KAA 盲选（用户规则 3c）
                self._stop("ACTION_SELECT", f"决策 {d.action} 和全部候选在画面上都没有对应按钮", obs=obs, decision=d)
            self.s.record(obs, decision=d, timings_ms={"total": (time.monotonic() - t0) * 1000})
            return super().on_action_select(ctx)
        taps = [[int(choice.rect.center.x), int(choice.rect.center.y)]]
        result = self._act(lambda: action_commit(choice), d.action, page_before="ACTION_SELECT", taps=taps)
        self.s.record(obs, decision=d, execution=result, timings_ms={"total": (time.monotonic() - t0) * 1000})
        if (self.s.state.produce or {}).get("declined_options"):  # 这一周已经选了别的行动：「别再选」用完了
            self.s.state.produce = {k: v for k, v in self.s.state.produce.items() if k != "declined_options"}

    _schedule_probed = False  # 日程列表探针每个进程只跑一次

    def _maybe_probe_schedule(self) -> None:
        """开关见 schedule_probe.enabled()（HIRO_SCHEDULE_PROBE；没设时 GKMS 插件接管选行动就开）：初 / N.I.A 第一次到选行动页时点开日程列表读整局日程（hiro.produce.schedule_probe），
        写进 produce.schedule；局面里已经有了（续跑打底）就不再读。"""
        from hiro.produce import schedule_probe
        from hiro.state.modes import HAJIME, NIA, family

        prod = self.s.state.produce or {}
        if type(self)._schedule_probed or not schedule_probe.enabled() or family(prod.get("mode")) not in (HAJIME, NIA):
            return
        type(self)._schedule_probed = True
        if prod.get("schedule"):
            return  # 续跑：上一段 trace 读过（produce 打底带过来了），沿用
        try:
            got = schedule_probe.probe(Path(self.s.trace.dir) / "schedule-probe", shoot=device.screenshot, click=device.click, swipe=device.swipe,
                                       sleep=sleep, note=self.s.note)  # fmt: skip
            schedule_probe.apply(got.get("schedule"), self.s)
        except ResumeBlocked:
            raise
        except Exception as e:  # noqa: BLE001  采样失败不影响这一局
            logger.warning("日程列表探针出错：%s", e)

    MAX_CUSTOMIZE_STEPS = 4

    def on_special_guidance(self, ctx=None):
        """新主循环看到 特別指導 定制选卡页（已经在里面：定制中途的获得演出点过回来、或续跑）：接着按决策定制 / 结束。"""
        self._special_guidance(None, entered=True)

    def _special_guidance(self, obs, *, entered: bool = False) -> bool:
        """进入特別指導 → 每步观测定制页 → 决策 special_guidance（CustomizeCard / CustomizeEnd）→ 执行 → 离开。返回是否进去过。"""
        from hiro.produce import special_guidance as sg

        res = sg.enter(dict(self.s.state.page_fields)) if not entered else None
        if res is not None and not res.ok:
            self.s.recover("tap_no_effect", f"特別指導 没进去：{res.error}")
            logger.warning("特別指導 没进去：%s", res.error)
            return False
        for _ in range(self.MAX_CUSTOMIZE_STEPS):
            t0 = time.monotonic()
            # 进入后有「移動中」转场（q11：转场帧上读卡，判「可定制的卡未识别」直接结束，之后退不出来空转 3 分钟）：等到卡格读出来再决策
            o = None
            for _w in range(12):
                o = self.s.observe(scene="SPECIAL_GUIDANCE")
                if self.s.state.page_fields.get("cards"):
                    break
                # 续跑 / 定制后停在菜单页或提示上（q12-r1：菜单页读不到卡格，决策判「卡未识别」直接结束，少做一次定制）：先退回一览
                if not sg._to_grid(sg._runner(None, None, None, time.monotonic, sleep, None, True), tries=3):
                    sleep(1.0)
            if o is not None and (gone := self.s.left_page("SPECIAL_GUIDANCE", o, ("cards",))) is not None:
                logger.warning("特別指導：画面已经是 %s，退出定制循环", gone)
                return True
            d = self.deciders.decide("SPECIAL_GUIDANCE", self.s.state)
            logger.info("特別指導 %s ← %s：%s", d.action, d.source, d.reason)
            if d.action.kind is not ActionKind.CUSTOMIZE_CARD:
                self.s.record(o, decision=d, timings_ms={"total": (time.monotonic() - t0) * 1000})
                break
            a = d.action.args
            card_index = a.get("card_index", a.get("index"))
            item_index = a.get("item_index", 0)
            # 一张卡一次特別指導只能实行一次（之后回不来升级），多级目标在菜单里一次做完（第十五局 えいえいおー 只做了 1 级）
            r = sg.customize(
                int(card_index),
                int(item_index),
                levels=int(a.get("levels") or 1),
                cards=self.s.state.page_fields.get("cards"),
            )
            self.s.record(o, decision=d, execution=r, timings_ms={"total": (time.monotonic() - t0) * 1000})
            if not r.ok:
                self.s.recover("tap_no_effect", f"特別指導 定制失败：{r.error}")
                if r.page_after != "SPECIAL_GUIDANCE":
                    return True  # 执行器已退出
                break
        out = sg.leave()
        if not out.ok:
            self._stop("SPECIAL_GUIDANCE", f"特別指導 退不出来：{out.error}")
        return True

    def _act(self, commit, action: Action, *, page_before: str, taps: list[list[int]], expect: set[str] | None = None,
             trust_commit: bool = True) -> ExecutionResult:  # fmt: skip
        """执行 + 校验 + 点击未生效重试。commit 由 KAA 上下文完成（它查坐标、过确认框，多数会等按钮消失才返回）。

        - trust_commit：commit 正常返回就算生效（只适用于会等按钮消失才返回的 KAA commit：选行动、相談、轮间）。
          页面名可能不变（H.I.F 公開レッスン结果叠在选行动页上，签名仍判 ACTION_SELECT），这时只记说明不重试。
          授業 / 外出的 commit 只双击一次不等结果，必须 trust_commit=False。
        - 重试时 commit 抛异常（例如 KAA「Action … is not available now」= 画面已经变了）视为上一次已生效，停止重试，不让整局崩溃。
        """
        result = None
        for attempt in range(TAP_RETRIES + 1):
            returned = False
            try:
                commit()
                returned = True
            except TimeoutError as e:  # KAA wait_disappear 超时：按钮还在
                self.s.note(f"commit 超时：{e}")
            except (ValueError, RuntimeError) as e:
                if attempt == 0:
                    raise
                self.s.note(f"第 {attempt + 1} 次 commit 失败（{e}），视为上一次已生效")
                return replace(result, ok=True, error=f"重试时 {e}", retries=attempt) if result else result
            result = self.s.verify(
                action,
                page_before=page_before,
                taps=taps,
                expect=expect,
                retries=attempt,
                left_ok=returned and trust_commit,
            )
            if result.ok:
                return result
            if returned and trust_commit:
                self.s.note(
                    f"{action}：KAA commit 已返回但页面名仍是 {page_before}（结果画面叠在原页面上），按已生效处理"
                )
                return replace(result, ok=True, expected_transition=None, error=None)
            self.s.recover("tap_no_effect", f"{action} 第 {attempt + 1} 次执行后页面仍是 {page_before}")
            device.screenshot()
        return result

    # ---------------------------------------------------------------- 三选一
    def _settings_dialog(self, where: str) -> bool:
        """流程中途弹的首次设置框（hiro.loop.skip_settings：演出スキップ / 早送り / ボイス / 獲得ガイド）：按既定设置选好、点決定。
        处理了返回 True。整帧 OCR 一次（约 0.3s），只在点击没生效的退路上调。"""
        from hiro.loop import skip_settings

        r = skip_settings.handle(ops.ocr_boxes(device.screenshot()), shoot=device.screenshot, ocr=ops.ocr_boxes,
                                 click=lambda x, y: device.click(x, y), sleep=sleep)  # fmt: skip
        if r is None:
            return False
        self.s.note(f"{where} 中途弹了设置框「{r['kind']}」：{'已点決定' if r['ok'] else '没点成決定'}")
        return bool(r["ok"])

    def _confirm_acquire(self, tries: int = 3) -> int:
        """KAA 的 commit 只在找到灰色「受け取る」时才点；选中后按钮变橙色就退出，画面停在三选一（KAA 判 IDLE）。
        这里补点亮着的「受け取る」（ops.confirm_acquire，等按钮区变化而不是固定睡），返回点击次数。"""
        clicks = ops.confirm_acquire(tries)
        if clicks:
            self.s.recover("tap_no_effect", f"逐步提交后「受け取る」未按下，补点 {clicks} 次")
        return clicks

    def _pick_index(self, d: Decision, n: int, fallback: int) -> int:
        """决策 → 要点的候选序号。ExcludeCard / Reroll 还没有 KAA 操作支持：退到候选里第一个「拿」的动作。"""
        if d.action.kind is ActionKind.ACTIVATE_EFFECT and d.action.args.get("pick_indexes"):
            i = int(d.action.args["pick_indexes"][0])
            if 0 <= i < n:
                return i
        alt = next((int(c.action.args["pick_indexes"][0]) for c in d.candidates
                    if c.action.kind is ActionKind.ACTIVATE_EFFECT and c.action.args.get("pick_indexes")), fallback)  # fmt: skip
        if alt != fallback:
            d.warnings.append(f"{d.action} 暂不支持执行，改拿决策候选里的第 {alt} 项")
        return alt if 0 <= alt < n else fallback

    MAX_REROLLS_PER_PAGE = (
        5  # 只防死循环（决策层另有「刷新后候选没变就停」）；确定强化页决策会把整局的刷新用光（实机 4 次），不能比它小
    )
    exclude_failures = 0  # カード除去 连续失败次数（进程内）；≥2 后本局不再尝试，直接再抽選
    _rerolls_this_page = 0
    REROLL_BUTTON = (611, 1096)  # 720x1280，三选一右下「再抽選」（实机帧实测）

    def _reroll_confirm(self, d: Decision, timeout: float = 4.0) -> bool:
        """点了「再抽選」之后可能弹的确认框（第一次刷新弹「スキルカード再抽選確認」，「次回以降表示しない」默认勾着，不动它）：
        点「再抽選する」。按钮左边的「→」会和字连在一起读成「→ 再抽選する」，比对前去掉符号和空格（Mac 原来认不出，协调 11-14）。
        框上有ジュエル等消耗字样就点キャンセル，返回 False（不算刷新）。没弹框返回 True。
        判断和中断层 hiro.runtime.interrupts.reroll_confirm 共用 ops.reroll_confirm_action。"""
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            sleep(0.8)
            act = ops.reroll_confirm_action(screen_texts(device.screenshot()))
            if act is None:
                continue
            kind, hit, cost = act
            if kind == "cost":
                cancel = hit
                if cancel is None:
                    raise ResumeBlocked(f"再抽選确认框上有消耗字样「{cost}」，又没读到キャンセル：不点，停下")
                device.click(*cancel.rect.center)
                d.warnings.append(f"再抽選确认框上有消耗字样「{cost}」：点了キャンセル，不刷新")
                self.s.note(f"再抽選确认框上有消耗字样「{cost}」，点キャンセル")
                return False
            device.click(*hit.rect.center)
            return True
        return True

    def _reroll(self, obs, d: Decision, t0: float) -> bool:
        """三选一点「再抽選」（KAA 没有这个操作）。按钮用整帧 OCR 找（底部右侧），可能的确认框按文字点。返回是否已刷新。"""
        left = self.s.state.page_fields.get("rerolls_left")
        if left == 0:
            d.warnings.append("刷新次数已用完（识别为 0），改为拿卡")
            return False
        img = device.screenshot()
        btn = next(
            (
                t
                for t in screen_texts(img)
                if ("抽選" in t.text or "再抽" in t.text) and t.rect.center.y > 900 and t.rect.center.x > 360
            ),
            None,
        )
        if btn is not None:
            pos = (int(btn.rect.center.x), int(btn.rect.center.y))
        elif left:  # OCR 常读不出这个按钮：识别到还有次数时按实测位置点（与左侧「カード除去」(133,1096) 对称）
            pos = self.REROLL_BUTTON
        else:
            d.warnings.append("没找到「再抽選」按钮且刷新次数未识别，改为拿卡")
            return False
        device.click(*pos)
        if not self._reroll_confirm(d):
            return False
        sleep(1.5)
        self._rerolls_this_page += 1
        logger.info("选卡 再抽選（本页第 %d 次）← %s：%s", self._rerolls_this_page, d.source, d.reason)
        result = ExecutionResult(action=d.action, ok=True, taps=[list(pos)], waited_s=0.0,
                                 page_before="SELECT_CARD", page_after="SELECT_CARD", expected_transition=True, retries=0, error=None,
                                 seconds=round(time.monotonic() - t0, 3))  # fmt: skip
        self.s.record(obs, decision=d, execution=result, timings_ms={"total": (time.monotonic() - t0) * 1000})
        return True

    SHORT_READ_RETRIES = 3  # 选卡页候选没读全、决策序号越界时，重新观测几次再停
    _short_reads = 0
    RESIDUAL_PICK_S = 30.0  # 拿卡后这么久内又出现候选完全相同的选卡页：当获得后的残留画面
    RESIDUAL_TAP = (12, 12)  # 同主循环过渡页点的空白处
    SELECT_RETRIES = 4  # 三选一候选为空时重读几次（每次等 SELECT_RETRY_WAIT 秒，约 2–3 秒）
    SELECT_RETRY_WAIT = 0.5
    CONFIRM_CLOSE_TRIES = 12  # 「報酬スキップ」点キャンセル 后等它关掉几拍（一半时补点一次）
    PDRINK_SETTLE_TRIES = 5  # 饮料溢出页还没在状态里稳定时重新观测几次再决策
    PDRINK_CONFIRM_WAIT_TRIES = 6  # 点过「残す」后重入：等「報酬スキップ」确认几拍
    PDRINK_DECIDE_RETRIES = 2  # 饮料溢出页决策没给出 DiscardDrink（异常兜底成 Wait）时重新观测再决策几次

    def on_select_card(self, ctx=None):
        """三选一选卡：候选位置 / 卡 / おすすめ 用 hiro.vision.card_select（替换 KAA CardSelectContext），提交用 card_ops.card_select_commit。"""
        from hiro.produce.card_ops import card_select_commit
        from hiro.vision.card_select import recommended_index, select_card_options
        from hiro.vision.extract import extract

        t0 = time.monotonic()
        img = device.screenshot()
        acquired = _acquire_overlay(img)
        if acquired is not None:
            # 拿完卡的获得演出（放大的卡 + 名称栏）盖住三张候选、底下「受け取る」还在，被判成又一次选卡：候选认不出，
            # 决策只能 Wait → 停机（11-25 初レギュラー 楽観的）。点空白等演出过去，交回主循环
            if self.s is not None:
                self.s.recover(
                    "page_misjudged", f"选卡页上叠着获得演出（{acquired.get('name')}），点空白等它过去，不再选"
                )
            device.click(*self.RESIDUAL_TAP)
            sleep(1.0)
            return
        options = select_card_options(img)
        for _ in range(3):  # 弹窗入场动画中可能一张都找不到（IDLE 补判进来时尤其常见）
            if options:
                break
            sleep(1)
            img = device.screenshot()
            options = select_card_options(img)
        if not options:
            self.s.recover("missing_fields", "三选一页没找到候选卡，回主循环重新观测")
            logger.warning("三选一页没找到候选卡，跳过本次，等下一轮")
            return
        rec_index = recommended_index(img, options)
        recommend = options[rec_index] if rec_index is not None else None
        raw, _ = extract("SELECT_CARD", img)

        def known(r) -> int:  # extract 给的是 options（candidates 是换算后的观测字段，以前查错了键，每次都白等 4 轮）
            opts = (r or {}).get("options") or []
            return sum(1 for o in opts if o.get("card_id")) if opts else -1

        best = (known(raw), raw, img)
        for _ in range(self.SELECT_RETRIES):
            # 淡入帧候选为空，或有候选没认出（DMM 选拔第 7 天三张都没认出，跟了游戏推荐）：等一下重读，取认出最多的那次
            if best[0] >= len(best[1].get("options") or []) > 0:
                break
            sleep(self.SELECT_RETRY_WAIT)
            frame = device.screenshot()
            options = select_card_options(frame) or options
            again, _ = extract("SELECT_CARD", frame)
            if known(again) > best[0]:
                best = (known(again), again, frame)
        _, raw, img = best
        raw = dict(raw or {})
        ids = tuple(o.get("card_id") for o in raw.get("options") or [])
        last = getattr(self, "_last_pick", None)
        # 认出的候选都是刚才那页里的（有认不出的卡也算；淡出帧只读到一两张也算）：同样是残留
        # （11-28 DMM 初 LEGEND：第 1 张卡认不出，原来要求全认出才比，拿完 立ち位置チェック+ 后又「选」了一次，越界停机）
        known_ids = {x for x in ids if x}
        residual = (
            last is not None
            and bool(known_ids)
            and len(ids) <= len(last[0])
            and known_ids <= {x for x in last[0] if x}
            and time.monotonic() - last[1] < self.RESIDUAL_PICK_S
        )
        if residual and last is not None:
            # 刚拿过卡、候选（按 card_id，不看强化）完全相同：是获得后叠在原选卡页上的动画（「スター性獲得」等），不是又一次选卡
            # （mainz3 r3 04:20：又「选」了一次，账本多记一张 イメトレ+）。不选，点空白处等它过去
            self.s.recover(
                "page_misjudged",
                f"选卡页候选与 {time.monotonic() - last[1]:.0f}s 前刚拿过的那页相同，当获得后的残留画面，不再选",
            )
            device.click(*self.RESIDUAL_TAP)
            sleep(1.0)
            return
        raw["recommended"] = rec_index
        obs = self.s.observe(scene="SELECT_CARD", img=img, fields=raw)
        for _ in range(
            4
        ):  # 页面切换防抖中字段没进 state（同 on_select_drink）：再观测几次让页面落定（不合法跳转要 DEBOUNCE=3 帧）
            # extract 的键是 options（candidates 是换算后的观测字段）：原来查 candidates 永远为空、一次都不重观测。
            # H.I.F 前一页到选卡是合法跳转，一次就落定，看不出来；N.I.A 営業话题 → 营業奖励选卡要防抖，决策器读到空候选停了（11-17）
            if self.s.state.page_fields.get("candidates") or not (raw.get("options") or raw.get("candidates")):
                break
            obs = self.s.observe(scene="SELECT_CARD", img=img, fields=raw)
        d = self.deciders.decide("SELECT_CARD", self.s.state, n_options=len(options))
        self._note_fallback("SELECT_CARD", d)
        if d.action.kind is ActionKind.REROLL and self._rerolls_this_page < self.MAX_REROLLS_PER_PAGE:  # noqa: SIM102
            if self._reroll(obs, d, t0):
                return  # 候选换了：主循环重新 observe → 再决策
        if d.action.kind is ActionKind.REROLL:
            # 没刷成（每页上限 / 执行失败）：按刷新已用完重新决策（可能改用禁用），不退到候选里第一个「拿」的动作
            # （DMM 选拔第 6 天：决策要用最后 1 次刷新，执行侧每页上限先到，拿了不要的 本番前夜+，禁用还剩 3 次没用）
            st = replace(self.s.state, page_fields={**self.s.state.page_fields, "rerolls_left": 0})
            d2 = self.deciders.decide("SELECT_CARD", st, n_options=len(options))
            logger.info(
                "选卡：刷新没做成（本页已刷 %d 次），按刷新用完重新决策 → %s", self._rerolls_this_page, d2.action
            )
            d = replace(
                d2,
                warnings=[*d2.warnings, f"刷新没做成（本页已刷 {self._rerolls_this_page} 次），按刷新已用完重新决策"],
            )
        if d.action.kind is ActionKind.EXCLUDE_CARD and type(self).exclude_failures >= 2:
            d = replace(d, warnings=[*d.warnings, "カード除去 本局已连续失败，改用再抽選"])
            if self._rerolls_this_page < self.MAX_REROLLS_PER_PAGE and self._reroll(
                obs, replace(d, action=Action(ActionKind.REROLL)), t0
            ):
                return
        elif d.action.kind is ActionKind.EXCLUDE_CARD and self.s.state.page_fields.get("excludes_left") != 0:
            from hiro.produce.card_exclude import exclude_card

            k = int(d.action.args.get("pick_index", 0))
            res = exclude_card(k, candidates=[(int(o.rect.center.x), int(o.rect.center.y)) for o in options])
            logger.info(
                "选卡 カード除去 第 %d 张 ← %s：%s（%s）", k, d.source, d.reason, "成功" if res.ok else res.error
            )
            self.s.record(obs, decision=d, execution=res, timings_ms={"total": (time.monotonic() - t0) * 1000})
            if res.ok:
                type(self).exclude_failures = 0
                return  # 候选变了：主循环重新 observe → 再决策
            type(self).exclude_failures += 1
            # 除去不成：决策本意是不要这些候选，改用再抽選（还有次数时），不退成拿一张不想要的卡
            if self._rerolls_this_page < self.MAX_REROLLS_PER_PAGE and self._reroll(
                obs, replace(d, action=Action(ActionKind.REROLL)), t0
            ):
                return
            d = replace(d, warnings=[*d.warnings, f"カード除去失败（{res.error}），改为拿卡"])
        i = self._pick_index(d, len(options), -1)
        if not 0 <= i < len(options) and len(options) < 3 and self._short_reads < self.SHORT_READ_RETRIES:
            # 候选没读全（淡入 / 淡出帧）、决策的序号越界：回主循环重新观测，不停机也不拿别的（几次都这样才停）
            self._short_reads += 1
            assert self.s is not None
            self.s.recover(
                "missing_fields",
                f"选卡页只读到 {len(options)} 张候选、决策序号越界，重新观测（第 {self._short_reads} 次）",
            )
            sleep(1.0)
            return
        if not 0 <= i < len(options):
            cur_img = device.screenshot()
            if cur_img is not None:
                from hiro.vision.classify import classify

                cur_page = classify(cur_img).name
                if cur_page != "SELECT_CARD":
                    self._short_reads = 0
                    assert self.s is not None
                    self.s.recover("page_misjudged", f"选卡候选未识别，复核当前页已是 {cur_page}，交回主循环")
                    return
            # 决策和社区兜底都没给出可拿的卡：停下，不拿第 0 张（用户规则 3c）
            self._stop("SELECT_CARD", f"决策没给出可拿的候选（{d.action}，来源 {d.source}）", obs=obs, decision=d)
        self._short_reads = 0
        self._rerolls_this_page = 0
        choice = options[i]
        self.rec.log("select_card", image=img, options=[_card_summary(o.card) for o in options], recommended=_card_summary(recommend.card) if recommend else None,
                     choice=_card_summary(choice.card), source=d.source, reason=d.reason)  # fmt: skip
        logger.info("选卡 %s ← %s：%s", choice.card.name if choice.card else "?", d.source, d.reason)

        # 领取确认真的生效了没有（None = commit 没跑；_act 对会返回的 commit 一律按已生效处理，记账不能只看 result.ok）
        got_card: list[bool | None] = [None]

        def commit():
            # 先走快速提交（点卡 → 等「受け取る」亮 → 点 → 等消失）。亮不起来时先看是不是弹了首次设置框（獲得ガイド表示設定：
            # 新账号第一次拿卡，框挡住按钮，原来在逐步提交和重试里空等约 2.5 分钟，协调 11-14），处理完再快速提交一次；还不行才逐步提交 + 补点
            center = (int(choice.rect.center.x), int(choice.rect.center.y))
            if ops.fast_acquire(center) or (self._settings_dialog("SELECT_CARD") and ops.fast_acquire(center)):
                got_card[0] = True
                return
            got_card[0] = card_select_commit(choice.rect)  # 慢速路径：「受け取る」一直是灰的就没领成（CodeRabbit #198）
            self._confirm_acquire()

        result = self._act(commit, Action.activate_effect(i), page_before="SELECT_CARD",
                           taps=[[int(choice.rect.center.x), int(choice.rect.center.y)]])  # fmt: skip
        if result.ok and got_card[0] is False:
            # 慢速提交「受け取る」一直是灰的：页面校验过了也不算领到。trace 里这一步记成没生效，续跑时 _picked_cards_from_trace /
            # 记账不再把这张当已有（CodeRabbit #198）
            result = replace(result, ok=False, error="「受け取る」一直是灰的，没领到卡")
        if result.ok:
            self._last_pick = (ids, time.monotonic())
            if got_card[0] and (cid := getattr(choice.card, "_id", None)) is not None:
                # 记下这局拿过的卡（牌组读不到时，刷回忆第 7 周靠它判断要不要去相談删卡，11-27）。
                # 只在领取确认真的生效时记：没领成也记的话，会为一张没拿到的卡去相談（CodeRabbit #198）
                self.deciders.picked_musts.add(str(cid))
                if (fp := getattr(self.deciders, "farm_picked", None)) is not None:
                    fp[str(cid)] += 1  # 刷回忆删卡的正向名单（CodeRabbit #198）
        self.s.record(obs, decision=d, execution=result, timings_ms={"total": (time.monotonic() - t0) * 1000})

    LEGEND_PICK_READS = 3  # 「SELECT 獲得」候选没认全时重读几次
    LEGEND_PICK_WAIT = 5.0  # 点「獲得」后等页面换掉的上限（秒）

    def on_legend_card_pick(self, ctx=None):
        """初 LEGEND 中間後的「SELECT 獲得」：几张卡（11-28 实机 5 张 SSR「完全無欠」「天下無双」…）里选一张拿。
        卡格和选中核对同相談删卡弹窗（hiro.vision.deck.read_card_dialog）；选哪张交给选卡决策器（同三选一，只能拿、不能刷新 / 禁用）。
        候选没认全重读；决策没给出能拿的、点了以后选中的不是那张、「獲得」没找到：都停下交给人，不选第一个（用户规则 3c）。"""
        from hiro.vision.deck import read_card_dialog
        from hiro.vision.ocr import screen_texts

        s = self.s
        assert s is not None
        t0 = time.monotonic()
        img = device.screenshot()
        dlg = read_card_dialog(img)
        for _ in range(self.LEGEND_PICK_READS):
            if dlg["cards"] and all(c.get("card_id") for c in dlg["cards"]):
                break
            sleep(1.0)
            img = device.screenshot()
            dlg = read_card_dialog(img)
        cards = dlg["cards"]
        if not cards:
            s.recover("missing_fields", "「SELECT 獲得」没读到卡格，回主循环重新观测")
            return
        raw = {"options": [{"slot": i, "card_id": c.get("card_id"), "upgrade": c.get("upgrade") or 0} for i, c in enumerate(cards)],
               "recommended": None, "rerolls_left": 0, "excludes_left": 0}  # fmt: skip
        obs = s.observe(scene="SELECT_CARD", img=img, fields=raw)
        for _ in range(4):  # 同 on_select_card：等候选进 state（页面防抖）
            if s.state.page_fields.get("candidates"):
                break
            obs = s.observe(scene="SELECT_CARD", img=img, fields=raw)
        d = self.deciders.decide("SELECT_CARD", s.state, n_options=len(cards))
        self._note_fallback("SELECT_CARD", d)
        i = self._pick_index(d, len(cards), -1)
        if not 0 <= i < len(cards) or not cards[i].get("card_id"):
            self._stop(
                "LEGEND_CARD_PICK",
                f"「SELECT 獲得」决策没给出能拿的卡（{d.action}，来源 {d.source}）",
                obs=obs,
                decision=d,
            )
        want = cards[i]
        x, y, w, h = want["rect"]
        logger.info("「SELECT 獲得」选 %s ← %s：%s（候选 %s）", want.get("name"), d.source, d.reason,
                    "、".join(str(c.get("name")) for c in cards))  # fmt: skip
        ok, got = False, {}
        for _ in range(2):  # 点卡 → 核对选中的就是这张（详情栏 / 角框）
            device.click(x + w // 2, y + h // 2)
            sleep(1.0)
            img = device.screenshot()
            got = read_card_dialog(img).get("selected_card") or {}
            if got.get("card_id") == want["card_id"]:
                ok = True
                break
        if not ok:
            self._stop(
                "LEGEND_CARD_PICK",
                f"「SELECT 獲得」点了 {want.get('name')}，选中的读成 {got.get('name')}，不拿",
                obs=obs,
                decision=d,
            )
        btn = next((t for t in screen_texts(img) if t.text.strip().endswith("獲得") and t.rect.center.y > 1100), None)
        if btn is None:
            self._stop("LEGEND_CARD_PICK", "「SELECT 獲得」底部没找到「獲得」按钮", obs=obs, decision=d)
        bx, by = int(btn.rect.center.x), int(btn.rect.center.y)
        device.click(bx, by)
        end, left = time.monotonic() + self.LEGEND_PICK_WAIT, False
        while time.monotonic() < end:  # 等页面换掉（获得演出等交给主循环）
            sleep(0.5)
            after = device.screenshot()
            # 选中卡读不到不一定是离开了（详情栏和卡格对不上也是 None）：还要底部「獲得」按钮也不在了才算领到（CodeRabbit #211）
            if read_card_dialog(after).get("selected_card") is None and not any(
                t.text.strip().endswith("獲得") and t.rect.center.y > 1100 for t in screen_texts(after)
            ):
                left = True
                break
        res = ExecutionResult(Action.activate_effect(i), ok=left, taps=[[x + w // 2, y + h // 2], [bx, by]],
                              waited_s=round(time.monotonic() - t0, 2), page_before="LEGEND_CARD_PICK")  # fmt: skip
        if left:  # 和三选一一样记下这局拿到的卡（刷回忆删卡的正向名单；没领成不记）（CodeRabbit #211）
            self.deciders.picked_musts.add(str(want["card_id"]))
            if (fp := getattr(self.deciders, "farm_picked", None)) is not None:
                fp[str(want["card_id"])] += 1
        assert self.rec is not None
        self.rec.log("legend_card_pick", image=img, options=[c.get("name") for c in cards], choice=want.get("name"),
                     source=d.source, reason=d.reason)  # fmt: skip
        s.record(obs, decision=d, execution=res, timings_ms={"total": (time.monotonic() - t0) * 1000})

    COPY_WAIT = 5.0  # 点「コピー」后等页面换掉的上限（秒）

    @staticmethod
    def _no_dup(card_id: str) -> bool:
        """主数据 ProduceCard.noDeckDuplication（卡面「重複不可」）：这种卡选中后「コピー」键是灰的，不能复制（N171 实机）。读不了按可复制。"""
        try:
            from hiro.state.catalog import catalog

            return any(
                bool(r.get("noDeckDuplication")) for r in catalog().rows("ProduceCard") if r.get("id") == card_id
            )
        except Exception:  # noqa: BLE001  主数据读不了：不排除
            return False

    def on_skill_card_copy(self, ctx=None):
        """N.I.A P 道具（ポーチ）试镜结束时「スキルカードを選択してコピー」（N171，12-03 Windows 第 13 张）：从牌组里选一张复制一份。
        卡格 / 选中核对同删卡弹窗（read_card_dialog，删卡版式）；「重複不可」的卡复制不了，先排除；剩下的交给选卡决策器（同三选一，
        复制 = 再拿一张这张卡）。点「コピー」后直接 toast「○○を1枚コピーしました」，没有确认框。
        没有能复制的卡、决策没给出、选中的不是那张、「コピー」键没找到：停下交给人，不乱点。"""
        from hiro.vision.deck import read_card_dialog
        from hiro.vision.ocr import screen_texts

        s = self.s
        assert s is not None
        t0 = time.monotonic()
        img = device.screenshot()
        dlg = read_card_dialog(img)
        for _ in range(self.LEGEND_PICK_READS):
            if dlg["cards"] and all(c.get("card_id") for c in dlg["cards"]):
                break
            sleep(1.0)
            img = device.screenshot()
            dlg = read_card_dialog(img)
        cards = [c for c in dlg["cards"] if c.get("card_id") and not self._no_dup(str(c["card_id"]))]
        if not cards:
            self._stop(
                "SKILL_CARD_COPY", f"「コピー」页没有能复制的卡（读到 {len(dlg['cards'])} 格，重複不可的都排除了）"
            )
        raw = {"options": [{"slot": i, "card_id": c.get("card_id"), "upgrade": c.get("upgrade") or 0} for i, c in enumerate(cards)],
               "recommended": None, "rerolls_left": 0, "excludes_left": 0}  # fmt: skip
        obs = s.observe(scene="SELECT_CARD", img=img, fields=raw)
        for _ in range(4):  # 同 on_select_card：等候选进 state（页面防抖）
            if s.state.page_fields.get("candidates"):
                break
            obs = s.observe(scene="SELECT_CARD", img=img, fields=raw)
        d = self.deciders.decide("SELECT_CARD", s.state, n_options=len(cards))
        self._note_fallback("SELECT_CARD", d)
        i = self._pick_index(d, len(cards), -1)
        if not 0 <= i < len(cards):
            self._stop(
                "SKILL_CARD_COPY", f"「コピー」决策没给出要复制的卡（{d.action}，来源 {d.source}）", obs=obs, decision=d
            )
        want = cards[i]
        x, y, w, h = want["rect"]
        logger.info("「コピー」复制 %s ← %s：%s（可复制 %s）", want.get("name"), d.source, d.reason,
                    "、".join(str(c.get("name")) for c in cards))  # fmt: skip
        ok, got = False, {}
        for _ in range(2):  # 点卡 → 核对选中的就是这张（详情栏 / 角框）
            device.click(x + w // 2, y + h // 2)
            sleep(1.0)
            img = device.screenshot()
            got = read_card_dialog(img).get("selected_card") or {}
            if got.get("card_id") == want["card_id"]:
                ok = True
                break
        if not ok:
            self._stop(
                "SKILL_CARD_COPY",
                f"「コピー」点了 {want.get('name')}，选中的读成 {got.get('name')}，不复制",
                obs=obs,
                decision=d,
            )
        btn = next((t for t in screen_texts(img) if t.text.strip().endswith("コピー") and t.rect.center.y > 1100), None)
        if btn is None:
            self._stop("SKILL_CARD_COPY", "「コピー」页底部没找到「コピー」键", obs=obs, decision=d)
        bx, by = int(btn.rect.center.x), int(btn.rect.center.y)
        device.click(bx, by)
        end, left = time.monotonic() + self.COPY_WAIT, False
        while time.monotonic() < end:  # 等页面换掉（复制演出 / toast 交给主循环）
            sleep(0.5)
            after = device.screenshot()
            if read_card_dialog(after).get("selected_card") is None and not any(
                t.text.strip().endswith("コピー") and t.rect.center.y > 1100 for t in screen_texts(after)
            ):
                left = True
                break
        res = ExecutionResult(Action.activate_effect(i), ok=left, taps=[[x + w // 2, y + h // 2], [bx, by]],
                              waited_s=round(time.monotonic() - t0, 2), page_before="SKILL_CARD_COPY")  # fmt: skip
        assert self.rec is not None
        self.rec.log("skill_card_copy", image=img, options=[c.get("name") for c in cards], choice=want.get("name"),
                     source=d.source, reason=d.reason)  # fmt: skip
        s.record(obs, decision=d, execution=res, timings_ms={"total": (time.monotonic() - t0) * 1000})

    def _stage(self) -> str:
        mode = "qualify" if self.scenario == "qualify" else "main"
        return f"{mode}，已完成 {self.exam_count} 场考试"

    POUCH_NAME = {"red": "ポーチ（赤）", "green": "ポーチ（緑）", "yellow": "ポーチ（黄）"}  # noqa: RUF012

    POUCH_KANJI = {"red": "赤", "green": "緑", "yellow": "黄"}  # noqa: RUF012

    def _custom_options(self, img, options: list[dict]) -> list[dict]:
        """定制三选一（两段：毛绒 / 装饰）：hiro.vision.pitem_custom 按画面认候选，名称拼成「ロボ（黄）」「花ロボ（黄）」供决策器解析。"""
        from hiro.vision.pitem_custom import custom_names

        pouch = self.s.state.page_fields.get("pouch_color") or next(
            (o.get("color") for o in options if o.get("color")), "yellow"
        )
        names = custom_names(img, self.POUCH_KANJI.get(pouch, "黄"))
        # custom：定制页的候选，名字没认出时决策器不按背包颜色当成「背包」打分（三格都没认出时原来按「背包 黄」0.9 选第 1 个）
        out = [
            {**(options[i] if i < len(options) else {}), "slot": i, "name": name, "custom": True}
            for i, name in enumerate(names)
        ]
        logger.info("定制候选：%s", names)
        return out

    PITEM_READS = 3  # 决策给 Wait / 不合法时重读的上限
    PITEM_CUSTOM_WAIT = 6.0  # 定制页进场动画：等三个候选出来的上限（秒）

    @staticmethod
    def _is_custom_pitem_title(text: str) -> bool:
        """与 pages.py 的 PITEM_CUSTOMIZE 判定对齐（去空格，容忍「後」丢失或插空格，排除「カスタムPアイテム」过场）。"""
        s = text.replace(" ", "").replace("　", "")
        return "カスタム" in s and ("選択して" in s or "カスタム後を選択" in s)

    def _pitem_frame(self, force_custom: bool = False):
        """P 道具三选一的观测帧 → (img, texts, custom)。定制页先等三个候选格都出来：刚进场时格里只有蓝色背景，
        会被认成三个「ロボ」（DMM 11-14 own2 seq 170，决策只好兜底）。等不到就用最后一帧，交给识别给 None、决策给 Wait。"""
        from hiro.vision.pitem_custom import candidates_present

        deadline = time.monotonic() + self.PITEM_CUSTOM_WAIT
        while True:
            img = device.screenshot()
            texts = [t.text for t in screen_texts(img)]
            custom = force_custom or any(self._is_custom_pitem_title(t) for t in texts)
            if not custom or all(candidates_present(img)) or time.monotonic() >= deadline:
                return img, texts, custom
            sleep(0.5)

    def on_select_pitem(self, ctx, *, custom: bool = False):
        """H.I.F P 道具三选一：识别 pitems（颜色）→ 决策器（社区：黄 > 緑 > 赤）→ card_ops.pitem_commit 点包 + 受け取る。
        决策给 Wait（候选没认出 / 还没出来）或不合法时重读，最多 PITEM_READS 次，还不行停下（不选第一个，用户规则 3c）。"""
        from hiro.vision.extract import extract

        t0 = time.monotonic()
        for read in range(1, self.PITEM_READS + 1):
            img, _texts, is_custom = self._pitem_frame(force_custom=custom)
            raw, _ = extract("SELECT_PITEM", img)
            raw = dict(raw or {})
            # 识别给颜色、决策器按名称解析：选拔①后的背包按颜色补名称，选拔②③后的定制由 hiro.vision.pitem_custom 认候选
            if is_custom:
                raw["options"] = self._custom_options(img, raw.get("options") or [])
            else:
                raw["options"] = [
                    {**it, "name": it.get("name") or self.POUCH_NAME.get(it.get("color"))}
                    for it in raw.get("options") or []
                ]
            obs = self.s.observe(scene="SELECT_PITEM", img=img, fields=raw)
            for _ in range(
                2
            ):  # 页面切换还在防抖时字段没进 state（D39 第三十三局 seq 229，同 SELECT_CARD / SELECT_DRINK）：再观测让页面落定
                if self.s.state.page.name == "SELECT_PITEM" and self.s.state.page_fields.get("pitems"):
                    break
                obs = self.s.observe(scene="SELECT_PITEM", img=img, fields=raw)
            n = len(raw.get("options") or []) or 3
            d = self.deciders.decide("SELECT_PITEM", self.s.state, n_options=n)
            i = int(d.action.args["pick_indexes"][0]) if d.action.args.get("pick_indexes") else -1
            if d.action.kind is not ActionKind.WAIT and 0 <= i < n:
                break
            logger.info("P 道具：决策给 %s（%s，第 %d 次读），重读", d.action.kind.value, d.reason, read)
            sleep(1.0)
        else:
            self._stop(
                "SELECT_PITEM",
                f"重读 {self.PITEM_READS} 次决策仍没给出合法的 P 道具（{d.action}，来源 {d.source}：{d.reason}）",
                obs=obs,
                decision=d,
            )
        self._note_fallback("SELECT_PITEM", d)
        logger.info("P 道具 第 %d 个 ← %s：%s", i, d.source, d.reason)
        from hiro.produce.card_ops import pitem_commit

        result = self._act(
            lambda: pitem_commit(None, i), Action.activate_effect(i), page_before="SELECT_PITEM", taps=[]
        )  # 同 KAA 打过补丁的 ctx.commit
        self.s.record(obs, decision=d, execution=result, timings_ms={"total": (time.monotonic() - t0) * 1000})

    DRINK_FULL_SOURCES = ("rule", "sim")
    DRINK_SKIP_TRIES = 2  # 勾「受け取らない」→ 点按钮后画面没变，再来几次

    def _drink_full_skip(self) -> bool:
        """饮料已满（「Pドリンク所持上限」，「受け取る」不可点）：勾「受け取らない」再按按钮。返回是否走了这条路。"""
        boxes = screen_texts(device.screenshot())
        if not any("所持上限" in t.text for t in boxes):
            return False
        t0 = time.monotonic()
        obs = self.s.observe(scene="SELECT_DRINK")
        # 用户规则（2026-11-01）：饮料满不能默认放弃新饮料，要走换饮料决策。新饮料不比持有的强 → 决策不收（勾受け取らない）；
        # 新饮料更好 → 需要先在底栏丢一瓶再领取，这一步还没有执行器 → 停下；持有 / 新饮料认不出 → 停下
        from dataclasses import replace as dc_replace

        from hiro.brain import drinks as dk

        pf = self.s.state.page_fields
        cands = [c for c in pf.get("candidates") or [] if c.get("drink_id")]
        held = pf.get("held")  # 识别 0f58dc4：底栏已有饮料 [{index, drink_id, name, center}]
        produce = self.s.state.produce or {}
        # 用户 2026-11-02：按「换进来之后的持有组合」挑候选（hiro.brain.drinks），不再用单瓶静态排名
        # 初 / N.I.A 按偶像流派（D12）；替身决策器没有 _drink_flow 就不按流派
        buff = None
        flow_of = getattr(self.deciders, "_drink_flow", None)
        if callable(flow_of) and self.s is not None:
            flow = flow_of(self.deciders.produce_state(self.s.state))
            buff = flow.get("buff") if isinstance(flow, dict) else None
        best = dk.best_incoming(
            cands,
            held,
            dk.stage_of(produce.get("mode")),
            produce.get("drink_capacity") or max(3, len(held or [])),
            **({"buff": buff} if buff else {}),
        )
        d = self.deciders.decide(
            "PDRINK_MAX",
            dc_replace(self.s.state, page_fields={"incoming": best, "held": held}) if best else self.s.state,
        )
        auto = drink_full_auto()
        sources = (*self.DRINK_FULL_SOURCES, "llm") if auto else self.DRINK_FULL_SOURCES
        if d.source not in sources:
            # 规则 / 模拟偏离（> 2 SE，第二十一局 06:01 source=sim 被当成「认不出」停机）都是有效决策；兜底 / LLM 才说明认不出
            if d.source == "llm":
                # G1-F8（11-26）：规则拿不准、LLM 给了换 / 不换，原来也写「认不出」，小白看不懂为什么停
                why = (f"饮料已满（所持上限），规则拿不准换不换，LLM 的意见是「{d.reason}」；"
                       "现在只照规则 / 模拟的换饮料决定执行（HIRO_DRINK_FULL_AUTO 被设成了 0），请手动选一下")  # fmt: skip
            else:
                why = f"饮料已满（所持上限），持有或新饮料认不出，不能判断换不换：{d.reason}"
            if not auto:
                self._stop("SELECT_DRINK", why, obs=obs, decision=d)
            # 开关 HIRO_DRINK_FULL_AUTO=1（协调 11-17，初 REGULAR 实机停在这里）：认不出就默认不收这瓶（跳一瓶饮料损失很小），不停机
            self.s.note(f"{why}；HIRO_DRINK_FULL_AUTO：默认跳过这瓶")
            logger.warning("%s；默认跳过", why)
            d = Decision(Action(ActionKind.DISCARD_DRINK, {"discard": [], "receive": False}), f"饮料已满、认不出换不换，默认跳过（原决策 {d.source}：{d.reason}）",
                         "fallback", 0.3, warnings=["HIRO_DRINK_FULL_AUTO 默认跳过"], decider="drink_overflow")  # fmt: skip
        if d.action.args.get("receive") and d.action.args.get("discard"):
            # 先在底栏丢掉决策选的那瓶，再领取最好的候选（游戏执行 5cb96a4；读不出就一下都不点）
            from hiro.produce.drink_swap import discard_then_receive

            slot = best.get("slot", cands.index(best)) if best else None
            res = discard_then_receive(int(d.action.args["discard"][0]), int(slot), held=held)
            logger.info("选饮料：已满，丢第 %s 瓶、领取 %s ← %s（%s）", d.action.args["discard"][0], best.get("name"), d.reason,
                        "成功" if res.ok else res.error)  # fmt: skip
            self.s.record(obs, decision=d, execution=res, timings_ms={"total": (time.monotonic() - t0) * 1000})
            if not res.ok:
                self._stop("SELECT_DRINK", f"饮料已满、决策要换，但「先丢再领」没完成：{res.error}", decision=d)
            return True
        # #183 review：勾选框 / 底部按钮都点到、而且画面变了（「所持上限」没了，或出了「報酬スキップ」确认）才算跳过成功；
        # 缺省开以后这条路更常走到，点空了还记成功、设 _skip_incoming_drink，会把后面的确认放行错。没变就再来一次，还不行就停下说清楚
        missing, ticked = "", False
        for _ in range(self.DRINK_SKIP_TRIES):
            # 勾选框只点一次：重试时再点会把已经勾上的取消掉（#183 review），重试只补点底部按钮
            box = None if ticked else next((t for t in boxes if "受け取らない" in t.text), None)
            if box is not None:
                device.click(*box.rect.center)
                ticked = True
                sleep(0.8)
            btn = next(
                (
                    t
                    for t in screen_texts(device.screenshot())
                    if t.text.strip() in ("受け取る", "決定", "受け取らない") and t.rect.center.y > 1050
                ),
                None,
            )
            if btn is not None:
                device.click(*btn.rect.center)
            sleep(1.5)
            boxes = screen_texts(device.screenshot())
            if _drink_skip_done(boxes):
                break
            missing = (
                "、".join(
                    x for x, hit in (("「受け取らない」勾选框", ticked or None), ("底部按钮", btn)) if hit is None
                )
                or "画面没变"
            )
        else:
            why = f"饮料已满，想勾「受け取らない」跳过这瓶，但没成功（{missing}），请手动选一下"
            result = ExecutionResult(action=d.action, ok=False, taps=[], waited_s=0.0, page_before="SELECT_DRINK", page_after=None,
                                     expected_transition=True, retries=self.DRINK_SKIP_TRIES - 1, error=why,
                                     seconds=round(time.monotonic() - t0, 3))  # fmt: skip
            assert self.s is not None  # for-else 里类型收窄丢了（上面已经用过 self.s）
            self.s.record(obs, decision=d, execution=result)
            self._stop("SELECT_DRINK", why, obs=obs, decision=d)
            return True
        result = ExecutionResult(action=d.action, ok=True, taps=[], waited_s=0.0, page_before="SELECT_DRINK", page_after=None,
                                 expected_transition=True, retries=0, error=None, seconds=round(time.monotonic() - t0, 3))  # fmt: skip
        self.s.record(obs, decision=d, execution=result)
        self._skip_incoming_drink = True  # 随后的「報酬スキップ」确认是这一步的结果，由 on_pdrink_max_confirm 放行
        logger.info("选饮料：已满，勾「受け取らない」跳过")
        return True

    UNAVAILABLE_OPTIONS = ()  # 特別指導 已接入（识别 26675e4 + 执行 c9ede96，hif._special_guidance）

    def _load_finals_context(self) -> None:
        """续跑：从同一局之前的 trace 段读回本战 R1 记下的牌组 / 饮料 / 倍率（hiro.state.finals_context.CONTEXT），轮间决策用。"""
        import re  # noqa: F401

        from hiro.state.finals_context import CONTEXT_FILE, load_context

        for d in self._prior_trace_dirs():
            if (d / CONTEXT_FILE).exists():
                load_context(d)
                logger.info("续跑：读回本战上下文 %s", d / CONTEXT_FILE)

    def _r1_done_in_trace(self) -> bool:
        """本局（当前和之前的 trace 段）已经出现过本战 R1 的轮次结果页（HIF_FINALS_RANKING kind=round_result）。"""
        try:
            dirs = self._prior_trace_dirs()
        except Exception:  # noqa: BLE001  没有 trace（测试替身）就当没打过
            return False
        for d in dirs:
            f = d / "steps.jsonl"
            if not f.exists():
                continue
            for line in f.open(encoding="utf-8"):
                if '"kind": "round_result"' in line and "HIF_FINALS_RANKING" in line:
                    return True
        return False

    def _prior_trace_dirs(self) -> list[Path]:
        """同一局之前的 trace 段，再加上当前目录里已有的步骤（hiro.runtime.segments.prior_trace_dirs）。
        续跑核对出不是同一局（_resume_watch）之后只剩当前目录。这个判定记在 Session 上（resume_broken）：同一进程崩溃重启重建 Core
        时沿用同一个 Session，新 Core 初始化的各项读回也就不再接旧段（d23553b 审 #583）。"""
        from hiro.runtime.segments import prior_trace_dirs

        assert self.s is not None  # 续跑打底在 Core 建好、session 设好之后才调
        cur = Path(self.s.trace.dir)
        dirs = prior_trace_dirs(cur)
        return [d for d in dirs if d == cur] if getattr(self.s, "resume_broken", False) else dirs

    # N324（d23553b 审 #581 时提）：续打接链放宽到 14 天后，「上一段在别处打完、同一偶像又开了新局再点续打」会把旧局的牌组账本 /
    # 拿过的卡 / 考完场数 / 本战上下文接到新局上。读回照旧先生效（续跑进相談 / 课程中途，选行动页之前就要用，D43 等），
    # 从画面读到 produce.step 时和上一段最后记下的比：明显更早（留余量、连续两次）就不是同一局，读回的东西整体撤掉、记日志（只撤一次）。
    # 只比 step：它单调不减，初 / N.I.A 由页头「第几场考试 + 剩几周」换算、H.I.F 由「選抜試験N + 剩几天」换算，已考场数已经含在里面。
    # 一直读不到 step 照旧生效。核对之前按旧账本做过的决策撤不回来（这个场景本来少见）。
    def _resume_reference_step(self) -> int | None:
        """之前 trace 段（不含当前目录）最后记下的 produce.step；没有 None。"""
        import json

        assert self.s is not None
        cur = Path(self.s.trace.dir)
        last = None
        for d in self._prior_trace_dirs():
            if d == cur:
                continue
            try:
                with (d / "steps.jsonl").open(encoding="utf-8") as f:
                    for line in f:
                        if '"step"' not in line:
                            continue
                        try:
                            step = json.loads(line)
                        except ValueError:
                            continue
                        v = ((step.get("state_after") or step.get("state") or {}).get("produce") or {}).get("step")
                        if isinstance(v, int):
                            last = v
            except OSError:
                continue
        return last

    def _arm_resume_check(self, restored_cards: set[str], seeded_exams: int) -> None:
        """记下这次从上一段读回了什么，挂上核对回调；上一段没有记下 step（新开局 / 没有上一段）就不用核对。
        同一进程崩溃重启会重建 Core、沿用同一个 Session：先摘掉旧 Core 还没触发的回调，免得它撤这一个 Core 的状态；
        之前已经判定不是同一局（Session.resume_broken）就不再核对，这次初始化本来也只读了当前目录。"""
        assert self.s is not None
        self.s.listeners[:] = [f for f in self.s.listeners if getattr(f, "__name__", None) != "_resume_watch"]
        self._resume_ref_step = None if self.s.resume_broken else self._resume_reference_step()
        if self._resume_ref_step is None:
            return
        self._resume_restored = {"cards": set(restored_cards), "exams": seeded_exams}
        self._resume_seen_seq, self._resume_low_reads = None, 0
        self.s.listeners.append(self._resume_watch)

    # 误撤（同一局的账本被撤掉 → 又是 N323 的空账本）比漏撤代价大（d23553b 审 #583）：读数只低一周不算对不上（OCR 把剩几周 /
    # 剩几天读低一格、或上一段末尾那条读高一格）；对不上要连续这么多次画面读数（不同的观测）都低才撤，一次接得上就算同一局
    RESUME_STEP_SLACK = 1
    RESUME_LOW_READS = 2

    def _resume_watch(self, state) -> None:
        """Session 回调：从画面读到 produce.step（来源不是 infer 打底、每次观测只算一次）时核对。
        接得上（不早于上一段 − RESUME_STEP_SLACK）就结束；连续 RESUME_LOW_READS 次都早于才撤回。判定后摘掉自己。"""
        assert self.s is not None
        src = state.sources.get("produce.step")
        step = (state.produce or {}).get("step")
        if not isinstance(step, int) or src is None or src.origin == "infer" or src.seq == self._resume_seen_seq:
            return
        self._resume_seen_seq = src.seq
        ref = self._resume_ref_step
        assert ref is not None  # 只有 ref 不是 None 才挂这个回调（_arm_resume_check）
        if step >= ref - self.RESUME_STEP_SLACK:
            self.s.listeners.remove(self._resume_watch)
            logger.info("续跑：局面接得上上一段（现在第 %d 周，上一段停在第 %d 周）", step, ref)
            return
        self._resume_low_reads += 1
        if self._resume_low_reads < self.RESUME_LOW_READS:
            logger.info("续跑：画面读到第 %d 周，比上一段的第 %d 周早，再读一次确认", step, ref)
            return
        self.s.listeners.remove(self._resume_watch)
        self._drop_resume_restore(step, ref)

    def _drop_resume_restore(self, step: int, ref: int) -> None:
        """不是同一局：撤掉初始化时从上一段读回的东西；之后 _prior_trace_dirs 只给当前目录（课程读数 / exam_next 等懒读的也跟着不接）。"""
        from hiro.formation_env import MEMORY_CARDS
        from hiro.state.finals_context import CONTEXT

        assert self.s is not None
        self.s.resume_broken = True
        got = getattr(self, "_resume_restored", {})
        self.deciders.picked_musts -= got.get("cards", set()) - set(MEMORY_CARDS)
        self.deciders.picked_musts |= self._picked_cards_from_trace()  # 这一段自己拿到的（当前目录）
        self.deciders.farm_picked = self._farm_picked_from_trace()
        CONTEXT.clear()
        self._load_finals_context()
        if n := got.get("exams"):
            self.exam_count = max(0, self.exam_count - n)
            type(self).exams_done = self.exam_count
        st = self.s.state
        # mode 不撤：初 / N.I.A 由 set_mode 按本次参数写（只改值不改来源，来源可能还是打底的 infer），页头换算 step 要用
        seeded = [k for k, src in st.sources.items()
                  if k.startswith("produce.") and k != "produce.mode" and src.origin == "infer" and src.seq == -1]  # fmt: skip
        if seeded:
            produce = {k: v for k, v in (st.produce or {}).items() if f"produce.{k}" not in seeded}
            sources = {k: v for k, v in st.sources.items() if k not in seeded}
            self.s.state = replace(st, produce=produce, sources=sources)
        self._seed_idol_item()  # 打底的 P 道具撤掉后账本空了：补放偶像固有道具（初始化时账本非空，没放）
        msg = (f"续打接上的是上一局的记录（上一段停在第 {ref} 周），和当前局面（第 {step} 周）对不上，已撤回："
               "牌组账本、拿过的卡、考完场数、本战上下文、课程读数不再沿用上一段")  # fmt: skip
        logger.warning(msg)
        self.s.note(msg)

    def _exams_done_from_trace(self) -> int:
        """之前 trace 段里已经考完的选拔场数：出现过的最大 qualify-N；停机时还在那场考试里（最后一步是 HIF_EXAM 且标签是它）就算没考完。"""
        import json
        import re

        top, last_label, last_page = 0, None, None
        for d in self._prior_trace_dirs():
            try:
                with (d / "steps.jsonl").open(encoding="utf-8") as f:
                    for line in f:
                        try:
                            step = json.loads(line)
                        except ValueError:
                            continue
                        label = ((step.get("state") or {}).get("exam_session") or {}).get("label") or ""
                        if m := re.fullmatch(r"qualify-(\d)", label):
                            top = max(top, int(m.group(1)))
                        last_label = label or last_label
                        last_page = ((step.get("observation") or {}).get("page") or {}).get("name") or last_page
            except OSError:
                continue
        if top and last_page == "HIF_EXAM" and last_label == f"qualify-{top}":
            top -= 1  # 停在第 top 场考试中途：续跑会重新进这一场
        if top:
            logger.info("续跑：之前的 trace 段已考完 %d 场选拔", top)
        return top

    def _seed_idol_item(self) -> None:
        """P 道具账本是空的（新开局，或上一段 trace 也没记）：先放偶像固有道具（主数据 IdolCard.beforeProduceItemId，同 bench 中转层
        Enchants.idol_items）。固有道具开局就有、不弹获得演出，原来账本里一直没有（8a3a1e7 11-18：初 PRO 编成里没有 選びとった熱）。"""
        idol = getattr(self.profile, "idol_id", None)
        prod = self.s.state.produce or {}
        if not idol or prod.get("items"):
            return
        try:
            from hiro.state.modes import master

            item = master().one("IdolCard", idol).get("beforeProduceItemId")
        except Exception:  # noqa: BLE001  没有主数据 / 偶像卡查不到
            return
        if not item:
            return
        from hiro.contracts import Source

        self.s.state.produce = {**prod, "items": [item]}
        self.s.state.sources["produce.items"] = Source("infer", 0)
        logger.info("P 道具账本：放入偶像固有道具 %s", item)

    def _seed_produce_from_trace(self) -> None:
        """续跑：画面还没读到 P / 体力 / 模式（续跑停在相談等不读头部的页面）时，用之前 trace 段最后一个有 produce 的状态打底
        （D43：第三十三局本战续跑进相談，state.produce 全空，决策只能不买）。来源记 infer（优先级最低），画面一读到就覆盖。"""
        import json

        from hiro.contracts import Source

        last, last_seq = None, 0
        for d in self._prior_trace_dirs():
            try:
                with (d / "steps.jsonl").open(encoding="utf-8") as f:
                    for line in f:
                        try:
                            step = json.loads(line)
                        except ValueError:
                            continue
                        st = step.get("state_after") or step.get("state") or {}
                        if st.get("produce"):
                            last, last_seq = st, int(step.get("seq") or 0)
            except OSError:
                continue
        if last is None:
            return
        cur = self.s.state
        produce = {**last["produce"], **{k: v for k, v in (cur.produce or {}).items() if v is not None}}
        # 来源帧号记 -1（低于新段所有帧）：不带 --trace 续跑时新段帧号从 1 数起，沿用上一段的帧号（如 200）会让
        # _consult_visit 的「本帧读到」判断（来源帧号 >= state.seq）把恢复的旧 P 当本帧新读数（CodeRabbit #410）
        sources = {**{f"produce.{k}": Source("infer", -1) for k in last["produce"]}, **cur.sources}
        mode = cur.mode if cur.mode != "unknown" else last.get("mode", cur.mode)
        self.s.state = replace(cur, produce=produce, sources=sources, mode=mode)
        p = last["produce"]
        self.s.note(f"续跑：用之前 trace 的最后状态打底（seq {last_seq}：P {p.get('produce_point')}、体力 {p.get('stamina')}/{p.get('max_stamina')}），"
                    "画面读到就覆盖")  # fmt: skip
        logger.info("续跑：produce 用之前 trace 的最后状态打底（seq %d）", last_seq)

    def _deck_size(self) -> int | None:
        """状态机记账的牌组张数（选卡对话框多屏拼接核对用，识屏 0d1136c：拼出张数与它差 >2 就 complete=False、取消不交决策）；
        牌组没记账时 None（不核对）。"""
        deck = (self.s.state.produce or {}).get("deck") or []
        return len(deck) or None

    def _picked_cards_from_trace(self) -> set[str]:
        """同一局之前各 trace 段（<基名>、<基名>-rN）按事件记账得到的现有卡（hiro.loop.ledger：拿卡 / 买卡 / 换入 + 回忆，减去换出 / 删除）。"""
        import re  # noqa: F401

        from hiro.formation_env import MEMORY_CARDS
        from hiro.loop.ledger import owned_cards, steps_of

        dirs = self._prior_trace_dirs()
        if not dirs:
            return set()
        owned = owned_cards(steps_of(dirs), MEMORY_CARDS)
        logger.info("续跑：从之前的 trace 记账恢复现有卡 %d 种", len(owned))
        return set(owned)

    def _farm_picked_from_trace(self):
        """同一局之前各 trace 段里三选一领取成功的卡（减去删掉的）：刷回忆删卡的正向名单（hiro.loop.ledger.picked_cards）。"""
        from collections import Counter

        from hiro.loop.ledger import picked_cards, steps_of

        try:
            dirs = self._prior_trace_dirs()
        except Exception:  # noqa: BLE001  没有 trace（测试替身）
            return Counter()
        return picked_cards(steps_of(dirs)) if dirs else Counter()

    PDRINK_RETRIES = 3  # 饮料溢出页决策给不出（Wait）时重读几次
    PDRINK_RETRY_WAIT = 0.5

    def on_pdrink_max(self, ctx=None):
        """饮料满（课程 / 考试奖励溢出页）：决策器（新饮料优于最差一瓶才换）→ drink_swap.resolve_overflow；决策不换时 drink_swap.skip_incoming（留旧、跳过新，替代 KAA 默认）。
        替换执行失败不落到 KAA 默认（D41）：只在看得到的已有饮料里重新决策一次，还不行停下。"""
        from hiro.produce import drink_swap
        from hiro.produce.drink_swap import resolve_overflow

        t0 = time.monotonic()
        # 「報酬スキップ」确认框已经盖在上面（上一拍点过「残す」/「離れる」，过渡帧又被判成 PDRINK_MAX）：交给确认处理，不重新决策
        # （DMM qualifyverify4 11-17：重入后观测写死 scene=PDRINK_MAX，重新决策成「换」，点被确认框挡住的勾选框，2 次没生效停机）
        if _confirm_on_top(device.screenshot()):
            logger.info("饮料溢出：「報酬スキップ」确认已经盖在上面，交给确认处理")
            return self.on_pdrink_max_confirm(ctx)
        just_skipped = getattr(self, "_skip_incoming_drink", False)
        if just_skipped:
            # 刚决定不要新饮料、点过「残す」：等确认框，不重新决策（决策已经执行了）
            cur_img = None
            for _ in range(self.PDRINK_CONFIRM_WAIT_TRIES):
                sleep(self.SELECT_RETRY_WAIT)
                cur_img = device.screenshot()
                if _confirm_on_top(cur_img):
                    logger.info("饮料溢出：刚点过「残す」，「報酬スキップ」确认弹出，交给确认处理")
                    return self.on_pdrink_max_confirm(ctx)
            self._skip_incoming_drink = False
            if not drink_swap.overflow_page(device.screenshot())[0]:
                # 12-02 千奈 H.I.F 18:42：持有全勾、新饮料没勾时点「残す」不弹确认、直接关；框滑出去那一帧又判成 PDRINK_MAX 重入。
                # 页面已经不在了 = 跳过生效了，不重新决策（以前接着找「離れる」3 次没找到就停机）
                logger.info("饮料溢出：刚点过「残す」，没弹「報酬スキップ」确认、溢出页已经关了，当作已跳过")
                return None
            # 确认框一直没出来、溢出页还在：「残す」多半没点到，按画面重新决策
        obs = self.s.observe(scene="PDRINK_MAX")
        # 溢出页刚出现、还没在状态里稳定时（state.page 仍是上一页，page_fields 是上一页的），决策器读不到持有 / 新饮料，
        # 会兜底「不换」点「残す」放弃新饮料（qualifyverify4：上一页是主动查看牌组的 DECK_LIST）。先等它稳定
        for _ in range(self.PDRINK_SETTLE_TRIES):
            if not _pending_only(self.s.state, "PDRINK_MAX"):
                break
            sleep(self.SELECT_RETRY_WAIT)
            device.screenshot()
            obs = self.s.observe(scene="PDRINK_MAX")
        d = self.deciders.decide("PDRINK_MAX", self.s.state)
        for _ in range(self.PDRINK_DECIDE_RETRIES):
            # 只有明确的 DiscardDrink（换 / 不换）才往下走。决策器异常会兜底成 Wait（第十八局 20:23:29：None 崩溃 → Wait → 落到 KAA 默认
            # 点 Leave，新饮料被跳过）：重新观测、重新决策，仍不行就停机，不交给 KAA
            if d.action.kind is ActionKind.DISCARD_DRINK:
                break
            logger.warning("饮料溢出：决策给 %s（%s），重新观测后再决策", d.action, d.reason)
            sleep(self.SELECT_RETRY_WAIT)
            device.screenshot()
            obs = self.s.observe(scene="PDRINK_MAX")
            d = self.deciders.decide("PDRINK_MAX", self.s.state)
        if d.action.kind is not ActionKind.DISCARD_DRINK:
            self._stop(
                "PDRINK_MAX",
                f"决策重试 {self.PDRINK_DECIDE_RETRIES} 次仍没给出换 / 不换（{d.action}，{d.reason}）",
                obs=obs,
                decision=d,
            )
        for attempt in range(self.PDRINK_SWAP_RETRIES + 1):
            discard = d.action.args.get("discard") or []
            if not d.action.args.get("receive"):
                break  # 决策是不要新饮料：走下面的跳过（「離れる」）
            # 收新饮料：可能不丢任何已有的（栏里本来有空格，2 瓶新来只留 1 瓶：discard=[]、receive_indexes=[j]）
            pf = self.s.state.page_fields
            recv = d.action.args.get("receive_indexes")
            res = resolve_overflow(
                [int(i) for i in discard],
                receive_indexes=recv,
                action=d.action,
                held=pf.get("held"),
                incoming=pf.get("incoming"),
            )
            logger.info("饮料溢出：丢第 %s 瓶、收新饮料 %s ← %s：%s（%s）", discard, recv if recv is not None else "最下面那瓶", d.source, d.reason,
                        "成功" if res.ok else res.error)  # fmt: skip
            self.s.record(obs, decision=d, execution=res, timings_ms={"total": (time.monotonic() - t0) * 1000})
            if res.ok:
                return
            # D41 第三十三局 18:18：要丢的那瓶在列表视口外（最后一行被切掉），执行失败后落到 KAA 默认「残す」= 丢掉新饮料（特製ハツボシエキス）。
            # 改为：视口外的已有饮料标成点不到（决策不会丢它），重新观测、重新决策一次；还不行就停下，不交给 KAA
            if attempt >= self.PDRINK_SWAP_RETRIES:
                self._stop(
                    "PDRINK_MAX",
                    f"饮料替换 {attempt + 1} 次都没完成（{res.error}），不落到 KAA 默认（会丢新饮料）",
                    obs=obs,
                    decision=d,
                )
            self.s.recover("tap_no_effect", f"饮料替换没完成（{res.error}），只在画面上看得到的已有饮料里重新决策")
            sleep(self.SELECT_RETRY_WAIT)
            device.screenshot()
            obs = self.s.observe(scene="PDRINK_MAX")
            self._mark_offscreen_held(drink_swap.LAST_ROWS.get("owned"))
            d = self.deciders.decide("PDRINK_MAX", self.s.state)
            if d.action.kind is not ActionKind.DISCARD_DRINK:
                self._stop(
                    "PDRINK_MAX", f"替换失败后重新决策没给出换 / 不换（{d.action}，{d.reason}）", obs=obs, decision=d
                )
        else:  # pragma: no cover  循环里成功 return、失败 _stop
            return
        self.s.record(obs, decision=d, timings_ms={"total": (time.monotonic() - t0) * 1000})
        # 决策是不要新饮料：点 KAA 的跳过，随后的「報酬スキップ」确认由 on_pdrink_max_confirm 放行
        self._skip_incoming_drink = True
        for _ in range(self.PDRINK_SKIP_TRIES):
            if drink_swap.skip_incoming():
                return
            cur_img = device.screenshot()
            if _confirm_on_top(cur_img):
                logger.info("饮料溢出：「報酬スキップ」确认已弹出，交给确认处理")
                return self.on_pdrink_max_confirm(ctx)
            if not drink_swap.on_overflow_page(cur_img):
                self._skip_incoming_drink = False
                logger.info("饮料溢出：已离开 PDRINK_MAX 页面，点「離れる」/「残す」已生效，交回主循环")
                return
            sleep(self.SELECT_RETRY_WAIT)
        if just_skipped and not drink_swap.overflow_page(device.screenshot())[0]:
            # 进来前刚点过「残す」，现在找不到按钮是因为溢出页已经不在了（框滑出去那帧又判成 PDRINK_MAX）：交回主循环重新判页。
            # 没点过时找不到页面照旧停机（Mac h9 11-15：页面认不出，不能当成已跳过反复重入）
            logger.info("饮料溢出：刚点过「残す」，要再点时溢出页已经不在了，当作已跳过，交回主循环重新判页")
            self._skip_incoming_drink = False
            return
        self._stop(
            "PDRINK_MAX", f"决策不要新饮料，但 {self.PDRINK_SKIP_TRIES} 次都没点到「離れる」", obs=obs, decision=d
        )

    PDRINK_SWAP_RETRIES = 1  # 饮料替换执行失败后（只在看得到的已有饮料里）重新决策、再执行几次
    PDRINK_SKIP_TRIES = 3  # 不要新饮料时找「離れる」几次（对话框淡入 / 勾选后按钮才亮）

    def _mark_offscreen_held(self, visible_rows: int | None) -> None:
        """溢出页「手持ちのドリンク」只看到前 visible_rows 行（列表没滚、最后一行被视口切掉）：后面的已有饮料标 visible=False，
        决策（_drink_overflow）不会选它丢。"""
        if visible_rows is None:
            return
        pf = self.s.state.page_fields
        held = pf.get("held") or []
        if not any(h.get("index", i) >= visible_rows for i, h in enumerate(held)):
            return
        marked = [{**h, "visible": False} if h.get("index", i) >= visible_rows else h for i, h in enumerate(held)]
        self.s.state = replace(self.s.state, page_fields={**pf, "held": marked})
        self.s.note(f"PDRINK_MAX：已有饮料只看得到前 {visible_rows} 行，其余标为点不到")

    def on_select_drink(self, ctx=None):
        """选饮料三选一（差し入れ / 活動支給 等）：识别 → 决策 → 选第 i 瓶或不拿（card_ops.drink_select_*，替换 KAA DrinkSelectContext）。"""
        from hiro.produce.card_ops import DRINK_SELECT_BOXES, drink_select_can_skip, drink_select_commit

        if self._drink_full_skip():
            return
        if getattr(self, "_skip_incoming_drink", False) and _confirm_on_top(device.screenshot()):
            # N192（12-03 Mac 十王星南 初 MASTER）：刚决定不拿、点过「受け取らない」，「報酬スキップ」确认框盖上来，背景又判成选饮料页：
            # 交给确认处理，不重新决策（原来重新提交找不到「受け取らない」抛异常）。同 on_pdrink_max 的处理
            logger.info("选饮料：刚决定不拿，「報酬スキップ」确认已经盖在上面，交给确认处理")
            return self.on_pdrink_max_confirm(ctx)
        t0 = time.monotonic()
        can_skip = drink_select_can_skip(device.screenshot())
        obs = self.s.observe(scene="SELECT_DRINK")
        for _ in range(self.SELECT_RETRIES):
            # 弹窗淡入时读的帧候选为空（第十八局选拔第 1 天差し入れ：读到空 → 决策 Wait → 停机；同一画面稍后三瓶都认得出）：等一下重读。
            # 判断用决策实际读的 state.page_fields，不用 obs.fields：页面切换还在防抖时 obs 有候选但字段没进 state（第十八局本战 22:02）
            if self.s.state.page_fields.get("candidates"):
                break
            sleep(self.SELECT_RETRY_WAIT)
            can_skip = drink_select_can_skip(device.screenshot())
            obs = self.s.observe(scene="SELECT_DRINK")
        if not self.s.state.page_fields.get("candidates"):
            self.s.recover(
                "missing_fields", f"SELECT_DRINK 重读 {self.SELECT_RETRIES} 次候选仍为空（或页面防抖未结束）"
            )
        n = len(DRINK_SELECT_BOXES)
        overflow_before = getattr(self.deciders, "overflow_skip", None)
        d = self.deciders.decide("SELECT_DRINK", self.s.state, can_skip=can_skip, n_options=n)
        self._note_fallback("SELECT_DRINK", d)
        skip_before = getattr(self, "_skip_incoming_drink", False)
        if d.action.kind is ActionKind.ACTIVATE_EFFECT:
            i = min(int(d.action.args["pick_indexes"][0]), n - 1)
            drink, act = i, Action.activate_effect(i)
            self._skip_incoming_drink = False  # 决定拿：之前留下的「不拿」放行作废，随后的确认框不自动确认
        elif can_skip:
            drink, act = None, d.action
            self._skip_incoming_drink = True  # 决策不拿：随后的「報酬スキップ」确认是这一步的结果（main8 实机误停）
        else:  # 不能跳过、决策也没选：不默认拿第 1 瓶（用户规则 3c），停下
            self._stop("SELECT_DRINK", f"不能跳过，但决策没选饮料（{d.action}，来源 {d.source}）", obs=obs, decision=d)

        skip_missed = [False]  # 不拿但没找到「受け取らない」、什么都没点（N192 复审）

        def commit():
            if drink is not None:
                # 快速提交（点饮料 → 等「受け取る」亮 → 点 → 等消失），亮不起来才退回慢提交（同 KAA：固定 sleep 0.5 + 2s 再循环）
                x1, y1, x2, y2 = DRINK_SELECT_BOXES[drink]
                if ops.fast_acquire(((x1 + x2) // 2, (y1 + y2) // 2)):
                    self._confirm_acquire()  # 万一按钮还在（没关掉）再补点
                    return
            done = drink_select_commit(drink)
            if drink is None and done is False:
                skip_missed[0] = True
                return
            if drink is not None:
                self._confirm_acquire()

        result = self._act(commit, act, page_before="SELECT_DRINK", taps=[])
        if skip_missed[0]:
            # 没点到：记成没生效（trust_commit 会把「页面没变」当成已生效），交回主循环按画面重新判；不在这里重点勾选框。
            # 这次没提交「不拿」，不给之后的確認框放行：恢复成决策前的值（CodeRabbit #338）
            self._skip_incoming_drink = skip_before
            if hasattr(self.deciders, "overflow_skip"):
                self.deciders.overflow_skip = overflow_before  # 决策器那边这次写的「确认跳过」也撤回
            result = replace(result, ok=False, error="不拿，但画面上没找到「受け取らない」，没点；交回主循环重新识别")
        self.s.record(obs, decision=d, execution=result, timings_ms={"total": (time.monotonic() - t0) * 1000})

    # ---------------------------------------------------------------- 授業 / 外出 / 相談 / 轮间
    def _event_page(self, page: str, commit_index, n_options: int | None = None, page_kind: str | None = None):
        t0 = time.monotonic()
        obs = self.s.observe(scene=page)
        # 决策层据此决定没 LLM 时的兜底（N222 只管 INITIAL_CHOICE）
        if page_kind is not None and self.s is not None and self.s.state.page_fields is not None:
            self.s.state.page_fields["page_kind"] = page_kind
        btn_n = n_options
        choices = self.s.state.page_fields.get("choices") or []
        if n_options is not None and len(choices) > n_options:
            # 第二十五局本战授業：3 项里第 3 项「声の細かいチェック」被下方对话框挡住一半，按钮识别只认出 2 项（前 2 项照旧走按钮提交）；
            # 初外出（协调 11-17）：P 不够的两档是灰的（disabled），按钮识别只认出最下面那 1 项——按钮序号和选项序号对不上
            # （按钮 0 是第 3 项），这时一律按识别层的 center 点。选项数按识别层的 choices（点两下 = 选中再确认）
            n_options = len(choices)
            btn_commit = commit_index
            grey = any(c.get("disabled") for c in choices)

            def commit_index(i):  # pyright: ignore[reportRedeclaration]  # noqa: F811
                if i < btn_n and not grey:
                    return btn_commit(i)
                c = next((c for c in choices if c.get("index") == i and c.get("center")), None)
                if c is None:
                    return False
                x, y = c["center"]
                for _ in range(2):
                    device.click(int(x), int(y))
                    sleep(0.5)
                if page == "OUTING":
                    self._outing_ap_check()
                return True

            self.s.note(f"{page}：按钮识别认出 {btn_n} 项，识别层 {len(choices)} 项（有选项被挡住），按识别层")
        if page == "EVENT_CHOICE":
            assert self.s is not None  # 上面的嵌套函数让类型收窄丢了
            preview = self._preview_event_effects(choices)
            strikes = self._event_strikes(choices, preview)
            if preview == "left":
                self.s.note("EVENT_CHOICE：看效果时页面变了（点到已选中的那项 = 确认了），交给下一拍")
                return
            if preview == "abort":
                # 点过以后中途对不上（选中没生效 / 认不出选中项）：选中态可能已经变了，原来的双击提交会把已选中的那项确认掉，
                # 交给下一拍重新看画面（CodeRabbit #196 / #198）。连着两次对不上 = 选中态读不准，再点下去可能把没选的那项确认掉：停下交给人（自检）
                if strikes >= 2:
                    raise ResumeBlocked("事件选项：连着两次读不准哪项是选中态，停下交给人（再点可能确认到没选的那项）")
                self.s.note("EVENT_CHOICE：看效果中途对不上，交给下一拍重新看")
                return
            if preview is None and strikes > 0:
                # 上一拍点过、选中态可能变了，这一拍又认不出选中项：不走双击提交（第一下会确认掉已选中的那项），停下或再看一拍
                if strikes >= 2:
                    raise ResumeBlocked("事件选项：连着两次读不准哪项是选中态，停下交给人（再点可能确认到没选的那项）")
                self.s.note("EVENT_CHOICE：上一拍对不上、这一拍认不出选中项，交给下一拍重新看")
                return
            if preview is not None:

                def commit_index(i):  # noqa: F811
                    """看过效果以后提交：每次（含重试）第一下点之前都截图核对还是这一页（选项字都在）、读当前选中项，
                    不沿用旧的选中记录（CodeRabbit #198：上一下慢半拍才生效时，重试按旧记录点会直接确认）。
                    要的那项已经是选中态就直接点一下确认；明确是别的项选中时先点一下选中，再核对同一页 + 选中了，才点确认；
                    认不出哪项选中就一下都不点（点了可能确认掉不知道哪项），返回 False 等重读（CodeRabbit #198）。对不上返回 False。"""
                    c = next((c for c in choices if c.get("index") == i and c.get("center")), None)
                    if c is None:
                        return False
                    x, y = c["center"]
                    img = device.screenshot()
                    if not self._same_event(ops.ocr_boxes(img), choices):
                        return False  # 已经不是这一页（上一下其实确认了 / 进了别的事件）：不点旧坐标
                    sy = self._selected_y(img)
                    if sy is None:
                        return False  # 认不出选中项：不点，等重读
                    if abs(sy - int(y)) > self.SELECTED_DY:  # 明确是别的项选中：先点目标选中它
                        device.click(int(x), int(y))
                        sleep(0.6)
                        if not self._still_here(device.screenshot(), choices, y):
                            return False  # 选中没生效（或页面已经变了）：不点确认，交给重试 / 下一拍重新看
                    device.click(int(x), int(y))
                    sleep(2)
                    return True

                n_options = len(choices)
        d = self.deciders.decide(page, self.s.state, n_options=n_options)
        pf = self.s.state.page_fields or {}
        if (
            page == "EVENT_CHOICE"
            and d.action.kind is ActionKind.WAIT
            and pf.get("dialogue_only")
            and len(choices := pf.get("choices") or []) >= 2
        ):
            # 纯台词按钮（白底深色字、没有图标 / 代价，选哪个都没有效果；初开场二选一，协调 11-17）：决策器给不出就选最后一项
            last = choices[-1]["index"]
            d = Decision(Action.event_select(last), f"纯台词：{len(choices)} 项都没有效果，选第 {last + 1} 项「{choices[-1].get('text') or ''}」",
                         "rule", 0.6, warnings=[*d.warnings, f"决策器给的是 {d.action}（{d.reason}）"], decider="event_choice")  # fmt: skip
        self._note_fallback(page, d)
        i = int(d.action.args.get("select", -1)) if d.action.kind is ActionKind.EVENT_SELECT else -1
        if d.action.kind is not ActionKind.EVENT_SELECT or (n_options is not None and not 0 <= i < n_options):
            # 用户规则（3c）：兜底不选第 0 项。决策器自己会按社区模板兜底；到这里说明兜底也没给出合法选项 → 停下
            self._stop(
                page, f"决策没给出合法选项（{d.action}，共 {n_options} 项，来源 {d.source}）", obs=obs, decision=d
            )
        # commit 只双击一次、不等按钮消失（同 KAA Study/OutingContext.commit）；实机第 6 天双击只选中没确认，所以这里不信任 commit 返回，
        # 页面没变就再双击（第二次点在已选中的项上即确认）
        result = self._act(
            lambda: commit_index(i), Action.event_select(i), page_before=page, taps=[], trust_commit=False
        )
        self.s.record(obs, decision=d, execution=result, timings_ms={"total": (time.monotonic() - t0) * 1000})

    PREVIEW_WAIT_S = 0.8  # 点一下选项后等效果说明框出来
    PREVIEW_RECHECK_S = 0.5  # 再隔这么久看第二帧（确认后转场慢，第一帧选项可能还在）
    SELECTED_DY = 40  # 选中项的按钮中心和这项差多少 px 以内算同一项

    @staticmethod
    def _selected_y(img) -> int | None:
        """画面上选中态那项的按钮中心 y；认不出选中项（或不在选项页）返回 None。"""
        from hiro.vision.event import read_event_choice_page

        r = read_event_choice_page(img)
        s = r.get("selected")
        return next(
            (int(c["center"][1]) for c in r.get("choices") or [] if c.get("index") == s and c.get("center")), None
        )

    def _is_selected(self, img, y) -> bool:
        sy = self._selected_y(img)
        return sy is not None and abs(sy - int(y)) <= self.SELECTED_DY

    def _still_here(self, img, choices: list, y) -> bool:
        """还是产生 choices 的那一页、y 那项还是选中态：读得到这页的选项字（前 4 个字），且 y 处是选中态。"""
        return self._is_selected(img, y) and self._same_event(ops.ocr_boxes(img), choices)

    @staticmethod
    def _same_event(boxes, choices: list) -> bool:
        """画面还是产生 choices 的那个事件：这页每个选项的字（前 4 个字）都还读得到。只看选项按钮在不在、选中项纵坐标对不对拦不住
        「点完进了另一个也有选项、同一行也是选中态的事件」（CodeRabbit #198）。一个选项字都没有时认不出，算不是。"""
        texts = [t for t, _, _ in boxes]
        labels = [str(c.get("text") or "")[:4] for c in choices if c.get("text")]
        # 至少一半选项的字还在（向上取整、至少 1 项）：选中项上方的说明框可能盖住别的选项按钮，要求全在会一直判成「页面走了」；
        # 换成别的事件时选项字一个都对不上，照样拦得住
        hit = sum(any(lab in t for t in texts) for lab in labels)
        return bool(labels) and hit >= max(1, (len(labels) + 1) // 2)

    def _event_strikes(self, choices: list, preview) -> int:
        """事件选项看效果「对不上」（abort）连着几次：只算同一个事件（按选项文字认），换了事件 / 页面走了（left）/ 看成了就重新数
        （#196 review：上一个事件的一次 abort 加下一个事件第一次读不准，原来会凑成两次、整局停下）。"""
        key = tuple(str(c.get("text") or "") for c in choices)
        if preview == "left" or getattr(self, "_event_abort_key", None) != key:
            self._event_aborts = 0
        self._event_abort_key = key
        if preview == "abort" or (preview is None and getattr(self, "_event_aborts", 0) > 0):
            # 上一拍点过、对不上，这一拍又认不出选中项：也算一次（CodeRabbit #196：abort / None 交替时原来到不了 2）
            self._event_aborts = getattr(self, "_event_aborts", 0) + 1
        elif preview != "left":
            self._event_aborts = 0
        return self._event_aborts

    def _preview_event_effects(self, choices: list) -> int | str | None:
        """事件选项页：效果说明只在选中时出现（11-27 实机：二选一事件只看得到选中那项的效果，另一项读不到 → 规则选不了，
        没开 LLM 就停）。像玩家一样把每项单击一下（单击只选中、不确认），读它上方新出的说明写进 choices[i]["effect"]。
        单击已选中的项会确认它，所以：认不出哪项选中就不看；每次点之前重新截图核对这项不是选中态（是就不点、直接读）；
        点完看两帧确认页面没走（选项按钮和这项的字都不见了 = 误确认，返回 "left"）；点了没选中就不再往下点。
        返回看完后选中的是第几项；没点过就不看（纯台词 / 少于 2 项 / 都已有效果 / 认不出选中项）返回 None；
        点过以后中途对不上返回 "abort"（选中态可能已经变了，调用方不能再用原来的双击提交）。
        说明框没读到的项记 effect=None、effect_unread=True（效果未知，决策不当成没效果）。"""
        from hiro.vision.classify import option_regions
        from hiro.vision.event import effect_above, read_event_choice_page

        assert self.s is not None
        pf = self.s.state.page_fields or {}
        live = [c for c in choices if c.get("center") and not c.get("disabled")]
        if pf.get("dialogue_only") or len(live) < 2 or all(c.get("effect") for c in live):
            return None
        labels = [c.get("text") or "" for c in choices]
        sel = next((c["index"] for c in live if c.get("selected")), None)
        # N222（12-04 Mac「初」开局二选一，rc.1 没填 Key）：一项都没选中时原来当成「认不出选中项」不看，两项效果都未知 →
        # 决策交 LLM，没 Key 就停。识别层确认都没选中（none_selected）时单击只是选中：按顺序点开看
        none_sel = sel is None and bool(pf.get("none_selected"))
        if sel is None and not none_sel:
            # 没读到效果的项标成未读：效果未知，解析层判不完整，决策不按代价直接选（CodeRabbit #198）
            for c in live:
                if not c.get("effect"):
                    c["effect_unread"] = True
            self.s.note("EVENT_CHOICE：认不出哪项是选中态，不逐个看效果（单击选中项会直接确认）")
            return None
        order = live if none_sel else [c for c in live if c["index"] != sel] + [c for c in live if c["index"] == sel]

        def gone(img, lab) -> bool:
            boxes = ops.ocr_boxes(img)
            return not option_regions(img) and not (lab and any(lab[:4] in t for t, _, _ in boxes))

        clicked = False
        for c in order:
            x, y = c["center"]
            lab = labels[c["index"]]
            img = device.screenshot()
            boxes = ops.ocr_boxes(img)
            if not self._same_event(boxes, choices):
                # 预览下一项之前核对事件身份：这页的选项字不全在了 = 页面走了（进了别的事件），不读、不按旧坐标点（CodeRabbit #198）
                self.s.note("EVENT_CHOICE：看效果途中这页的选项字不全在了，当页面走了")
                return "left"
            if none_sel and not clicked and not read_event_choice_page(img).get("none_selected"):
                # 第一次点之前用当前帧重核「都没选中」（d23553b #389 审查）：判页那帧之后选中态可能变了，变了就不点
                self.s.note("EVENT_CHOICE：点之前重看，已经不是「都没选中」，不逐个看效果")
                for o in live:
                    if not o.get("effect"):
                        o["effect_unread"] = True
                return None
            if self._is_selected(img, y):
                pass  # 已经是选中态：不点（点了就确认），直接读它的说明
            else:
                if self._selected_y(img) is None and not (none_sel and not clicked):
                    self.s.note("EVENT_CHOICE：看效果途中认不出选中项，不再点")
                    return "abort" if clicked else None
                device.click(int(x), int(y))
                clicked = True
                sleep(self.PREVIEW_WAIT_S)
                img = device.screenshot()
                if gone(img, lab):
                    return "left"
                sleep(self.PREVIEW_RECHECK_S)
                img = device.screenshot()
                if gone(img, lab):
                    return "left"  # 转场慢：第二帧选项没了，页面已经往下走了
                if not self._is_selected(img, y):
                    self.s.note(f"EVENT_CHOICE：点了第 {c['index'] + 1} 项没变成选中态，不再往下点")
                    return "abort"
                boxes = ops.ocr_boxes(img)
                if not self._same_event(boxes, choices):
                    # 点完进了另一个也有选项、同一行也是选中态的事件：gone / _is_selected 拦不住，别把新事件的效果写进旧选项
                    self.s.note(f"EVENT_CHOICE：点了第 {c['index'] + 1} 项后这页的选项字不全在了，当页面走了")
                    return "left"
            # 没读到说明时记 None（未知），不记 ""：选项决策把 effect == "" 当成「确认没有效果」，两项都没读到会直接选第一项（CodeRabbit #196）
            ys = [int(o["center"][1]) for o in choices if o.get("center")]
            c["effect"] = effect_above(boxes, int(y), labels, ys) or None
            c["effect_unread"] = c["effect"] is None
            c["selected"] = True
            for o in choices:
                if o is not c:
                    o["selected"] = False
            sel = c["index"]
            self.s.note(
                f"EVENT_CHOICE：看第 {sel + 1} 项「{c.get('text') or ''}」的效果：{c['effect'] or '（没读到）'}"
            )
        pf["selected"] = sel
        return sel

    OPTION_WAIT_S = 2.0  # 选项按钮还没出来（入场动画）时最多等这么久

    def _event_options(self) -> list:
        """授業 / おでかけ 的选项按钮（hiro.vision.classify.option_regions，同 KAA CommuEventButtonUI）。KAA 一个都没找到时直接抛错
        崩到续跑；这里先等一会儿再读，还没有就给空（_event_page 再按识别层 choices 或停机）。"""
        from hiro.vision.classify import option_regions

        end = time.monotonic() + self.OPTION_WAIT_S
        while not (buttons := option_regions(device.screenshot())) and time.monotonic() < end:
            sleep(0.4)
        return buttons

    def _event_commit(self, i: int, *, outing: bool) -> None:
        """选第 i 项（同 KAA Study/OutingContext.commit：重新找按钮、双击、等 2 秒）。外出另外盯 3 秒「AP 已满」确认框，出了点确定。"""
        buttons = self._event_options()
        if not 0 <= i < len(buttons):
            raise ValueError(f"选项 {i} 不在 {len(buttons)} 个按钮里")
        device.double_click(*buttons[i].center)
        sleep(2)
        if outing:
            self._outing_ap_check()

    def _outing_ap_check(self) -> None:
        """外出选完后盯 3 秒「AP 已满」确认框，出了点确定。"""
        end = time.monotonic() + 3.0
        while time.monotonic() < end:
            img = device.screenshot()
            if tpl("InProduce.OutingApMaxOutDialog.Title").exists(img):
                logger.info("外出：AP 已满确认框，点确定")
                tap("InProduce.OutingApMaxOutDialog.ButtonConfirm", img, device.click)
            sleep(0.1)

    def on_study(self, ctx=None):
        self._event_page("STUDY", lambda i: self._event_commit(i, outing=False), len(self._event_options()))

    def on_outing(self, ctx=None):
        self._event_page("OUTING", lambda i: self._event_commit(i, outing=True), len(self._event_options()))

    def on_event_choice(self, ctx=None):
        """新主循环：事件选项页（判页 INITIAL_CHOICE：「審査基準」+ 两个以上选项按钮、没有授業 / 外出等标题，随机事件、开局二选一等）。
        按 EVENT_CHOICE 决策（hiro.brain.event_choice：按整局培育选，算法 → LLM → 兜底，选不出就停）；点法同授業（选中再确认）。
        KAA 判到就双击第一项；原来新主循环没处理器，撞上就 3 分钟停机。"""
        self._event_page("EVENT_CHOICE", lambda i: self._event_commit(i, outing=False), len(self._event_options()),
                         page_kind="INITIAL_CHOICE")  # fmt: skip

    def on_outing_stamina_max(self, ctx=None):
        """「確認：体力が最大なので回復効果は発動しません。次に進みますか？」（キャンセル / 選択する）：所选那项已经按决策选了，
        只是回复效果不生效，按 KAA 的做法点「選択する」继续，trace 记一笔。读不到按钮就停。原来新主循环没处理器（3 分钟停机）。"""
        texts = screen_texts(device.screenshot())
        btn = next((t for t in texts if button_text(t.text, "選択する") and t.rect.center.y > 1080), None)
        if btn is None:
            self._stop("OUTING_STAMINA_MAX", "体力已满确认框：没读到「選択する」，不点")
        self.s.note("体力已满：所选那项的回复效果不生效，按已做的决策继续（選択する）")
        device.click(*btn.rect.center)
        sleep(1.0)

    # ---------------------------------------------------------------- 主动查看牌组（state-events §6）
    _reviewed_at_exam: int | None = None
    # 牌组为空时读牌失败，下次到选行动页再试，同一考试段最多这么多次（协调 11-18 初 MASTER：续跑后点了两次牌组按钮都没反应，
    # 一览 20 秒后才弹出，读牌已放弃；原来失败也算「这一考试段读过」，之后几次选行动都没再读，牌组 0 张进课程，GNRPA 开局失败）
    EMPTY_REVIEW_TRIES = 3
    _empty_review_fails: tuple[int, int] | None = None  # (考试段, 失败次数)

    def _maybe_review_deck(self) -> None:
        """pending_review 含牌组、每场考试之间第一次到选行动页、或调试模式（同一考试段只看一次）时，打开牌组一览读全量，
        作为 DECK_REVIEW 事件写入。读不全只记 pending，不下结论；没关掉一览就停下。"""
        import os

        # 牌组为空（本战开局：本战牌组来自选拔，开局时 produce.deck 是空的；第十九局保护卡 / 必拿因此按空牌组算）：一定读一次。
        # 其余情况仍由 HIRO_DECK_REVIEW 开关（q7 实机 find_deck_button 误开行动记录，识屏已修，礼盒图标约 (558,1200)）
        prod = self.s.state.produce or {}
        empty = not prod.get("deck")
        due = self._reviewed_at_exam != self.exam_count
        flag = os.environ.get("HIRO_DECK_REVIEW")
        # 牌组待复核（跳过剧情后支援事件可能给了卡、删卡没对上等）：缺省也读，同一天只试一次（读不全不每帧重开一览）；HIRO_DECK_REVIEW=0 关掉
        # （DMM mainverify2 11-17：开局读过 19 张后支援事件给的「頭上に注意！」漏记，R1 搜索整场跟丢）
        pending = "produce.deck" in self.s.state.pending_review and flag != "0"
        pending = pending and getattr(self, "_pending_reviewed_at", None) != (self.exam_count, prod.get("step"))
        if not ((empty and due) or pending):  # noqa: SIM102
            if flag != "1" or not due:
                return
        if pending:
            self._pending_reviewed_at = (self.exam_count, prod.get("step"))
        from hiro.contracts import Event
        from hiro.produce.deck_review import review_deck

        def ocr_texts(img):
            return [(t.text, tuple(t.rect.center)) for t in screen_texts(img)]

        from hiro.produce import deck_review

        if deck_review.SAVE_DIR is None and ops.CALIB_DIR is not None:
            deck_review.SAVE_DIR = (
                ops.CALIB_DIR.parent / "deck-list"
            )  # 一览页帧留档（reports/live/deck-list，核对识别用）
        t0 = time.monotonic()
        r = review_deck(shoot=device.screenshot, click=device.click,
                        swipe=lambda x1, y1, x2, y2, d: device.swipe(x1, y1, x2, y2, d), ocr_texts=ocr_texts)  # fmt: skip
        self._reviewed_at_exam = self.exam_count
        guessed: list[int] = []
        if r["deck"] is None and r.get("page"):
            from hiro.vision.deck import fill_vague_upgrades

            # N156：只差强化标记看不清时按上次牌组 / 未强化补全，不整副放弃（整场没牌组时 GNRPA 开局失败、退回 uinet）
            filled = fill_vague_upgrades(r["page"], prod.get("deck"))
            if filled is not None:
                r["deck"], r["deck_size"] = filled["deck"], filled["deck_size"]
                guessed = filled["guessed"]
                r["page"] = {"deck": filled["deck"], "deck_size": filled["deck_size"]}
                r["problems"].append(
                    f"第 {[i + 1 for i in guessed]} 张强化标记看不清，按上一次牌组（没有就按未强化）记（guessed 下标 {guessed}），牌组照写"
                )
        if r["deck"] is None and empty and due:
            ex, n = (
                self._empty_review_fails
                if (self._empty_review_fails or (None, 0))[0] == self.exam_count
                else (self.exam_count, 0)
            )
            self._empty_review_fails = (ex, n + 1)
            if n + 1 < self.EMPTY_REVIEW_TRIES:
                self._reviewed_at_exam = None  # 牌组还是空的：下次到选行动页再读（进课程前要有牌组）
            r["problems"].append(
                f"牌组为空，第 {n + 1}/{self.EMPTY_REVIEW_TRIES} 次没读到"
                + (
                    "，下次选行动再读"
                    if n + 1 < self.EMPTY_REVIEW_TRIES
                    else "，这一考试段不再读，照常进课程（协调 11-18 定：不停机；牌组为空 GNRPA 开局失败会退回 uinet）"
                )
            )
        seq = self.s.trace.next_seq()
        if r["deck"] is not None:
            self.s.emit(Event(seq=seq, kind="DECK_REVIEW", origin="review", args={"deck": r["deck"], "deck_size": r["deck_size"], **({"guessed": guessed} if guessed else {})},
                              basis="observe_only", confirmed=True))  # fmt: skip
            # 观测 DECK_LIST：reduce 把 deck 整体写进 produce.deck（识屏 0146646 约定）
            self.s.observe(
                scene="DECK_LIST",
                area="produce",
                img=None,
                fields=dict(r.get("page") or {"deck": r["deck"], "deck_size": r["deck_size"]}),
            )
            logger.info("主动查看牌组：%d 张（%.1fs）", len(r["deck"]), time.monotonic() - t0)
            if r["problems"] and self.s is not None:
                self.s.note(f"主动查看牌组：{'；'.join(r['problems'])}")
        else:
            self.s.note(f"主动查看牌组没读全：{'；'.join(r['problems'])}")
            logger.warning("主动查看牌组没读全：%s", "；".join(r["problems"]))
        if r["opened"] and not r["closed"]:
            self._stop("DECK_LIST", "主动查看牌组后一览没关掉")

    # ---------------------------------------------------------------- 兜底总开关（用户规则 3f）
    def _stop(
        self,
        page: str,
        why: str,
        *,
        obs=None,
        decision: Decision | None = None,
        exc: type[UnhandledPage] = UnhandledPage,
        tail: str = "已存帧，停止运行，需要补逻辑",
    ):
        """没有接管 / 读不出 / 决策不合法：存帧、记 recover:unhandled、报警，停止运行。绝不交给 KAA 默认（弃赛刷奖励的 commit(0)）。"""
        if obs is None:
            obs = self.s.observe(scene=page, fields=False, save_frame=True)
        else:
            self.s.observe(scene=page, fields=False, save_frame=True)
        self.s.recover("unhandled", f"{page}：{why}")
        self.s.record(obs, decision=decision)
        if tail == STOP_TAIL_WAIT:  # 程序有意停下等人（不再挑戦）：不是缺逻辑；recover / 异常类别照旧，不改出错分类
            logger.error("停机等你决定：%s：%s。已存帧，停止运行", page, why)
        else:
            logger.error("未接管的页面 / 钩子：%s：%s。已存帧，停止运行", page, why)
        raise exc(f"{page}：{why}。{tail}")

    def _note_fallback(self, page: str, d: Decision) -> None:
        """决策器走了社区模板兜底（source=fallback）：记 recover:llm_invalid，理由取 warnings 第一条。"""
        if d.source == "fallback":
            self.s.recover("llm_invalid", f"{page}：{(d.warnings or [d.reason])[0]}")

    def on_practice_entered(self, ctx: Any) -> Any:
        self._stop("PRACTICE", "H.I.F 不应出现练习课程页（KAA 默认只打日志后交给它自己的出牌）")

    def on_practice_exited(self):
        pass  # 不会进 PRACTICE（进了已经停下）

    def on_allowance(self, ctx):
        """活動支給：领取后出现的选饮料 / 选卡由 on_select_drink / on_select_card 决策；这里只领取并记录。"""
        t0 = time.monotonic()
        obs = self.s.observe(scene="ALLOWANCE")
        act = Action(ActionKind.CONTINUE, {"allowance": "claim"})
        ctx.claim()
        result = self.s.verify(act, page_before="ALLOWANCE", taps=[], stay_ok=True)
        self.s.record(obs, execution=result, timings_ms={"total": (time.monotonic() - t0) * 1000})

    def on_pdrink_max_confirm(self, ctx):
        """「報酬スキップ」确认：只有本局最近一次 PDRINK_MAX 决策是「不要新饮料」时才确认，否则停下（不让 KAA 默认确认放弃奖励）。"""
        t0 = time.monotonic()
        obs = self.s.observe(scene="PDRINK_MAX_CONFIRM")
        d = self.deciders.decide("PDRINK_MAX_CONFIRM", self.s.state)
        # 决策器：上一次 PDRINK_MAX 决定不收新饮料才确认；饮料替换执行失败改为跳过（_skip_incoming_drink）也确认
        if not (d.action.args.get("confirm") or getattr(self, "_skip_incoming_drink", False)):
            # 没有「放弃新饮料」的决策记录（例如续跑：记录在上一个进程里）：点キャンセル 回到饮料页，由选饮料 / 饮料溢出重新决策；
            # 连续两次都没有记录才停下
            self._confirm_unknown = getattr(self, "_confirm_unknown", 0) + 1
            if self._confirm_unknown >= 2:
                self._stop(
                    "PDRINK_MAX_CONFIRM",
                    f"「報酬スキップ」确认连续出现且没有放弃新饮料的决策（{d.reason}）",
                    obs=obs,
                    decision=d,
                )
            if not _confirm_on_top(device.screenshot()):
                # 点固定坐标的キャンセル之前再看一眼：「報酬スキップ」框已经不在（判错了页 / 画面变了）就不点，免得点到别的按钮
                # （#256 CodeRabbit：OCR 认出的「報酬スキップ」也会走到这里）
                assert self.s is not None
                self.s.recover("dialog", "「報酬スキップ」确认框已经不在了，没点キャンセル")
                self.s.record(obs, decision=d, timings_ms={"total": (time.monotonic() - t0) * 1000})
                self._confirm_unknown = 0  # 这次是判错了页，不算「连续出现」
                return
            device.click(*REWARD_SKIP_CANCEL)
            # 等确认框关掉再返回：DMM 有时 4 秒后才响应，同一个确认框还开着就返回，主循环再看到它会算成「连续出现」停机
            # （qualifyverify4 续跑 14:58）。关掉之后真的又弹出来才算第二次
            for i in range(self.CONFIRM_CLOSE_TRIES):
                sleep(self.SELECT_RETRY_WAIT)
                if not _confirm_on_top(device.screenshot()):
                    break
                if i == self.CONFIRM_CLOSE_TRIES // 2:
                    device.click(*REWARD_SKIP_CANCEL)
            self.s.recover("dialog", "「報酬スキップ」确认没有对应决策：点キャンセル 回到饮料页重新决策")
            self.s.record(obs, decision=d, timings_ms={"total": (time.monotonic() - t0) * 1000})
            return
        self._confirm_unknown = 0
        act = d.action
        if not act.args.get("confirm"):
            # 决策器没记到但选饮料 / 饮料替换这一步决定了不拿（_skip_incoming_drink）：实际点的是「決定」，记录也写成确认
            # （N192：trace 里写着「取消返回」，画面其实确认了）
            act = Action(ActionKind.DIALOG, {"kind": "reward_skip", "confirm": True})
            d = replace(
                d, action=act, reason=f"这一步决定不拿新饮料（_skip_incoming_drink）：确认跳过；决策器原话：{d.reason}"
            )
        img = device.screenshot()  # 确认框标题连判两帧再点「確定」（同 KAA ProduceInterrupt._check_pdrink_max_confirm）
        if _confirm_on_top(img) and _confirm_on_top(img := device.screenshot()) and not _tap_reward_skip_confirm(img):
            logger.warning("「報酬スキップ」确认：没找到「決定」按钮（模板和 OCR 都没认出），这次没点")
        self._skip_incoming_drink = False
        result = self.s.verify(act, page_before="PDRINK_MAX_CONFIRM", taps=[])
        self.s.record(obs, decision=d, execution=result, timings_ms={"total": (time.monotonic() - t0) * 1000})

    def _card_event(self, page: str, ctx, executor_name: str):
        """强化 / 删卡事件（_card_event_step）；开始和结束时（含停机）都清删卡失败（_forget_remove_failures，N328）：
        不继承之前相談离开失败时留下的记录，也不把这次的带出去。"""
        self._forget_remove_failures()
        try:
            return self._card_event_step(page, ctx, executor_name)
        finally:
            self._forget_remove_failures()

    def _forget_remove_failures(self) -> None:
        """删卡失败（op_failed["remove"]）只在当次事件 / 当次相談内有效：同一次里重新决策时跳过那张，结束就清。
        N328（12-14 Windows 第 89 张）：チェンジ页判成删卡页（N330），眠気换不了记成「删不成」，6 分钟后相談删卡把它滤掉、125P 删了輝くキミへ。
        强化失败照旧记整局（q10：满级卡识别没读出「+」，每次都会失败）。"""
        type(self).op_failed.pop("remove", None)

    def _card_event_step(self, page: str, ctx, executor_name: str):
        """强化 / 删卡事件：观测卡格 → 决策 → 按 card_id 执行（游戏执行-06）→ 记录。决策器或执行器还没有、读不出、决策取消执行失败 → 停下。"""
        from hiro.brain import deciders as deciders_mod
        from hiro.produce import card_ops

        t0 = time.monotonic()
        if page not in deciders_mod.PAGES:
            self._stop(page, "决策器还没有这个页面（决策-08）")
        kind = "enhance" if page == "SKILL_CARD_ENHANCE" else "remove"
        failed = type(self).op_failed.setdefault(kind, set())

        def read():
            """观测卡格 → 一屏放不下时读整副 → 去掉本局做不成的卡 → 按画面有没有「キャンセル」填 cancelable（False = 必选，决策 512e3c3）。"""
            for _ in range(self.CHANGE_OBSERVE_TRIES):
                o = self.s.observe(scene=page)
                if self.s.state.page_fields.get("cards"):
                    break
                sleep(0.5)
            self._scan_change_deck(
                card_ops.CARD_OP_REGION[kind], page
            )  # 一屏放不下时读整副交给决策（执行按 card_id 翻屏找）
            pf = self.s.state.page_fields
            cards = [c for c in pf.get("cards") or [] if c.get("card_id") not in failed] if failed else pf.get("cards")
            # cancelable 以识别填的为准（识屏 e226c6b：底部按钮判据）；识别没给（None）时用这里看到的「キャンセル」补
            cancelable = pf.get("cancelable")
            if cancelable is None:
                cancelable = self._card_op_cancel() is not None
            self.s.state = replace(self.s.state, page_fields={**pf, "cards": cards, "cancelable": cancelable})
            return o, cancelable

        obs, cancelable = read()
        d = self.deciders.decide(page, self.s.state)
        for _ in range(self.CARD_WAIT_REREADS):
            if d.action.kind is not ActionKind.WAIT:
                break
            # 必选页（没有キャンセル）卡格没读到 / 认出的都不能强化：决策等重新识别（D42），重读再决策，不盲选
            self.s.record(obs, decision=d)
            sleep(self.CARD_WAIT_INTERVAL)
            obs, cancelable = read()
            d = self.deciders.decide(page, self.s.state)
        if d.action.kind is ActionKind.WAIT:
            self._stop(page, f"必选页重读 {self.CARD_WAIT_REREADS} 次决策仍在等待：{d.reason}", obs=obs, decision=d)
        card_id = d.action.args.get("card_id") or d.action.args.get("remove_card_id")
        if d.action.args.get("cancel") or not card_id:
            if not cancelable:  # 画面没有キャンセル（必选）而决策取消：停下，不盲选
                self._stop(page, f"决策没给出要操作的卡，画面也没有「キャンセル」：{d.reason}", obs=obs, decision=d)
            # D42 第三十三局本战：决策说没有值得操作的卡 → 点「キャンセル」退回（相談 / 上一页），不停机
            btn = self._card_op_cancel()
            if btn is not None:
                device.click(*btn)
            else:  # 识别说有、这一帧 OCR 没读到：按固定位置点（识屏：11 个样本都在 x≈165、y≈1148）
                device.click(*self.CARD_OP_CANCEL_XY)
            card_ops.confirm_skip_after_cancel(
                shoot=device.screenshot, click=lambda x, y: device.click(x, y)
            )  # 弹「スキップ確認」就点「選択せず次へ」（不点会回选卡页再来）
            result = self.s.verify(d.action, page_before=page, taps=[], retries=0)
            self.s.record(obs, decision=d, execution=result, timings_ms={"total": (time.monotonic() - t0) * 1000})
            logger.info("%s：%s → 点キャンセル 退回", page, d.reason)  # 不算降级：界面上退出这个框
            return
        execute = getattr(card_ops, executor_name, None)
        if execute is None:
            self._stop(page, f"执行器 {executor_name} 还没有（游戏执行-06）", obs=obs, decision=d)
        done = execute(ctx, card_id)
        result = self.s.verify(d.action, page_before=page, taps=[], retries=0)
        result = replace(result, ok=bool(done), error=None if done else f"{executor_name} 未完成")
        self.s.record(obs, decision=d, execution=result, timings_ms={"total": (time.monotonic() - t0) * 1000})
        if not done:
            failed.add(card_id)
            if len(failed) <= 2:
                scope = "本局" if kind == "enhance" else "这次"
                self.s.recover("tap_no_effect", f"{executor_name}({card_id}) 没完成，{scope}不再选它，重新决策")
                # 同一事件里重新决策：这次删 / 强化不成的卡仍跳过
                return self._card_event_step(page, ctx, executor_name)
            # 连续做不成（相談的強化 / 削除对话框，识别读不出「+」时会把满级卡逐张试一遍）：有「キャンセル」就退回，不停机
            cancel = next(
                (t for t in screen_texts(device.screenshot()) if "キャンセル" in t.text and t.rect.center.y > 1050),
                None,
            )
            if cancel is not None:
                device.click(*cancel.rect.center)
                card_ops.confirm_skip_after_cancel(shoot=device.screenshot, click=lambda x, y: device.click(x, y))
                self.s.recover(
                    "tap_no_effect",
                    f"{executor_name} 连续 {len(failed)} 张做不成，点キャンセル 退回（{sorted(failed)}）",
                )
                logger.warning(
                    "%s 连续做不成，点キャンセル 退回", executor_name
                )  # 不算降级：界面上退出这个框（随后停机）
                return
            self._stop(page, f"{executor_name}({card_id}) 没完成（读不出 / 选中不符）", decision=d)

    CARD_WAIT_REREADS = 3  # 必选强化 / 删卡页决策等待（卡格没读到）时重读几次
    CARD_WAIT_INTERVAL = 1.0

    CARD_OP_CANCEL_XY = (165, 1148)  # 强化 / 删卡对话框「キャンセル」的固定位置（720x1280）

    @staticmethod
    def _card_op_cancel():
        """强化 / 删卡对话框底部的「キャンセル」中心 (x, y)（y > 1050）；没有（礼物强化等必须选一张）或读不了返回 None。"""
        try:
            return next(
                (
                    t.rect.center
                    for t in screen_texts(device.screenshot())
                    if "キャンセル" in t.text and t.rect.center.y > 1050
                ),
                None,
            )
        except Exception as e:  # noqa: BLE001  OCR 出错当没看到
            logger.warning("找「キャンセル」时 OCR 出错：%r", e)
            return None

    def on_skill_card_removal(self, ctx):
        self._card_event("SKILL_CARD_REMOVAL", ctx, "remove_card")

    def on_skill_card_enhance(self, ctx):
        self._card_event("SKILL_CARD_ENHANCE", ctx, "enhance_card")

    # ---------------------------------------------------------------- 授業セレクトチェンジ 换卡
    CHANGE_OBSERVE_TRIES = 4

    def _stage1_x(self, pick: int) -> float | None:
        """决策的 pick_index 是识别 candidates 的序号，执行侧按这张的卡面中心 x 找角标，不按序号数列：
        识别多读一张时序号和列对不上（qualify6 r2：决策选 #3 せのびの魔法，执行去找第 3 列，超时空转）；
        候选 4 张时列位置和 3 张不同（12-09 job 2cf0）。识别没给中心时返回 None（按序号找列）。"""
        cands = self.s.state.page_fields.get("candidates") or []
        c = next((c for c in cands if c.get("index") == pick), None)
        return float(c["center"][0]) if c and c.get("center") else None

    CHANGE_EMPTY_REREADS = 3  # 换卡阶段 2 卡格读成空时再读几次（每次隔 1s）
    CHANGE_FORCED_MAX = 2  # 取消绕回后强制换出最多试几次（每次都没换成就停下，不无限绕圈）

    def _scan_change_deck(self, region=None, page: str = "换卡阶段 2") -> bool:
        """换卡阶段 2：牌组一屏放不下时往下滑读整副（card_ops.scan_dialog_deck，拼完滑回顶部），整副交给决策。
        决策 da6c8e5：第十八、十九局对话框只读到一屏 12 张（牌组 22 张），只能在可见的牌里选。返回是否用了多屏整副。
        拼接不可信时不替换（保留这一屏），在 page_fields 标 deck_complete=False / deck_screens，决策据此当「张数不可信」。"""
        from hiro.produce.card_ops import CHANGE2_CARD_AREA, change2_layout, scan_dialog_deck

        pf = self.s.state.page_fields
        if not pf.get("cards"):
            return False
        if region is None:
            # 外出等事件里的换卡卡格从 y≈398 起（change2_layout），授業セレクトチェンジ从 y≈640 起；判不了就按授業样式
            try:
                region = change2_layout(device.screenshot())["area"]
            except Exception:  # noqa: BLE001
                region = CHANGE2_CARD_AREA
        try:
            scan = scan_dialog_deck(region, expected=self._deck_size())
        except Exception as e:  # 扫描出错：用这一屏
            logger.warning("%s 整副扫描出错：%r", page, e)
            return False
        if scan["screens"] <= 1:
            self.s.state.page_fields = {**pf, "deck_complete": True, "deck_screens": 1}
            return False
        if scan["complete"]:
            self.s.state.page_fields = {
                **pf,
                "cards": scan["cards"],
                "deck_complete": True,
                "deck_screens": scan["screens"],
            }
            self.s.note(f"{page}：滑动读整副 {len(scan['cards'])} 张（{scan['screens']} 屏）")
            return True
        self.s.state.page_fields = {**pf, "deck_complete": False, "deck_screens": scan["screens"]}
        self.s.recover(
            "missing_fields", f"{page} 整副拼接不可信（{scan['problems']}），只用第一屏 {len(pf['cards'])} 张"
        )
        return False

    CHANGE1_DECIDE_RETRIES = 3  # 换卡阶段 1 拿不到换卡决策时再读几帧（等页面提交进状态），之后才退回第 0 张
    CHANGE1_DECIDE_WAIT = 0.4
    CHANGE1_STABLE_TRIES = 3  # 换卡阶段 1 候选两帧读数不一致时最多再读几帧

    def _change1_key(self) -> tuple:
        return tuple((c.get("card_id"), c.get("upgrade")) for c in self.s.state.page_fields.get("candidates") or [])

    def on_skill_card_change(self, ctx=None, *, stage: int | None = None):
        """换卡：阶段 1 按决策选换入候选（候选未识别时选第 0 张），阶段 2 按决策的 card_id 换出；决策取消时点キャンセル。
        执行在 card_ops.change_stage1 / change_stage2（核心卡保护、认不出就取消）。KAA 原版固定换第 0 张，第 4 局因此丢了 デイドリーミング。"""
        from hiro.produce.card_ops import change_stage1, change_stage2  # KAA 的 ctx.commit_stage1 / 2 也被补丁换成它们

        stage = (
            stage if stage is not None else ctx.stage
        )  # 新主循环按判页给（SKILL_CARD_CHANGE_1 / 2），KAA 主循环在 ctx 上
        cancel = False
        if stage == 1:
            t0 = time.monotonic()
            # 换卡页刚出现的第一帧：识别已经认出候选，但页面要连续两帧才提交进状态，状态里还是上一页（获得饮料 / 饮料已满）的字段，
            # 决策器读不到候选只能回 Wait，下面就会盲换第 0 张（Windows 第二局两次、Mac A5b 一次，2026-11-06）。再读几帧等状态提交。
            for attempt in range(1 + self.CHANGE1_DECIDE_RETRIES):
                obs = self.s.observe(scene="SKILL_CARD_CHANGE_1")
                d = self.deciders.decide("SKILL_CARD_CHANGE_1", self.s.state)
                if d.action.kind is ActionKind.CHANGE_CARD:
                    break
                if attempt < self.CHANGE1_DECIDE_RETRIES:
                    self.s.record(obs, decision=d, timings_ms={"total": (time.monotonic() - t0) * 1000})
                    sleep(self.CHANGE1_DECIDE_WAIT)
            # 候选要连续两帧读得一样才决策（mainz3 r3 04:21：第一帧把 気まぐれハート 读成 全身全霊，存下的帧重读是对的、
            # 执行时按卡面重读的名字也是 気まぐれハート；决策按错的读数选了第 0 张）。读数变了就按新读数重新决策
            key = self._change1_key()
            for _ in range(self.CHANGE1_STABLE_TRIES if d.action.kind is ActionKind.CHANGE_CARD and key else 0):
                sleep(self.CHANGE1_DECIDE_WAIT)
                obs2 = self.s.observe(scene="SKILL_CARD_CHANGE_1")
                key2 = self._change1_key()
                if key2 == key:
                    break
                d2 = self.deciders.decide("SKILL_CARD_CHANGE_1", self.s.state)
                if d2.action.kind is not ActionKind.CHANGE_CARD:
                    break  # 新一帧读不出候选：按上一帧的决策（没有更好的读数）
                d.warnings.append(
                    f"换卡候选两帧读得不一样（{[c for c, _ in key]} → {[c for c, _ in key2]}），按新读数重新决策"
                )
                self.s.record(obs, decision=d, timings_ms={"total": (time.monotonic() - t0) * 1000})
                obs, d, key = obs2, d2, key2
            args = d.action.args if d.action.kind is ActionKind.CHANGE_CARD else {}
            cancel = bool(args.get("cancel"))
            pick = int(args.get("pick_index") or 0)
            if d.action.kind is not ActionKind.CHANGE_CARD:
                d.warnings.append("候选未识别，换入第 0 张（阶段 2 仍按决策换出 / 取消）")
            ok = change_stage1(None, pick, x=self._stage1_x(pick))  # 自带轮询到阶段 2；不走 _act 的重复点击
            result = self.s.verify(d.action, page_before="SKILL_CARD_CHANGE_1", taps=[], retries=0)
            if ok is False:
                result = replace(result, ok=False, error="阶段 1 超时没进入阶段 2")
            self.s.record(obs, decision=d, execution=result, timings_ms={"total": (time.monotonic() - t0) * 1000})
        t0 = time.monotonic()
        from hiro.vision.scene import classify_current

        for _ in range(self.CHANGE_OBSERVE_TRIES):  # 阶段 2 卡格有入场动画：读不到卡格就再读一帧
            # 先核对画面确实是第 2 步（q6 r2 #33：阶段 1 超时后强制按第 2 步读，读到的是第 1 步画面，卡格为空）
            try:
                now = classify_current().scene
            except Exception:  # 没有设备（离线测试）等：无法核对，照常读
                now = "unknown"
            if now not in ("SKILL_CARD_CHANGE_2", "unknown"):
                sleep(0.5)
                continue
            obs = self.s.observe(scene="SKILL_CARD_CHANGE_2")
            if self.s.state.page_fields.get("cards"):
                break
            sleep(0.5)
        else:
            obs = self.s.observe(scene="SKILL_CARD_CHANGE_2", fields=False)
        if not self.s.state.page_fields.get("cards"):
            # 卡格读成空：可能是上一次点「チェンジ」后晚弹出来的确认框挡着（第二十局 03:21:58：读成 [] → 判不换 → 点了确认框的キャンセル，
            # 多花约 80 秒）。是我们自己的换卡确认框就点「決定」（换哪张上一次已按决策选好）；否则再重读几次，不直接取消
            from hiro.produce.card_ops import confirm_change_dialog

            try:
                late = confirm_change_dialog(device.screenshot())
            except Exception:  # 没有设备（离线测试）/ 判断出错：当作没有确认框
                late = False
            if late:
                self.s.recover("dialog", "换卡确认框晚弹出：点「決定」完成上一次的换卡")
                result = self.s.verify(Action(ActionKind.CHANGE_CARD, {"stage": 2, "confirm_late": True}), page_before="SKILL_CARD_CHANGE_2",
                                       taps=[], retries=0)  # fmt: skip
                self.s.record(
                    obs, execution=replace(result, ok=True), timings_ms={"total": (time.monotonic() - t0) * 1000}
                )
                return
            for _ in range(self.CHANGE_EMPTY_REREADS):
                sleep(1.0)
                obs = self.s.observe(scene="SKILL_CARD_CHANGE_2")
                if self.s.state.page_fields.get("cards"):
                    break
        scanned = self._scan_change_deck()
        d = self.deciders.decide("SKILL_CARD_CHANGE_2", self.s.state)
        args = d.action.args if d.action.kind is ActionKind.CHANGE_CARD else {"cancel": True}
        if cancel:
            d.warnings.append("阶段 1 决策已判定不换，阶段 2 取消")
        cancel = cancel or bool(args.get("cancel"))
        if cancel:
            # 阶段 1 没有取消键，阶段 2 取消后可能回到阶段 1（游戏执行-06 推断）：同一次换卡只取消 1 次；
            # 第 2 次改由执行侧换一张非保护卡（pick_change_target 跳过核心卡），还回来就停下，避免来回打转
            self._change_cancels = getattr(self, "_change_cancels", 0) + 1
            if self._change_cancels >= 2 + self.CHANGE_FORCED_MAX:
                # 强制换出也没换成（执行侧找不到 / 详情栏核对不上，点了キャンセル）又绕回来：再来一样，停下（mainz3 r1 转了 2 分钟）
                self._stop("SKILL_CARD_CHANGE_2", f"强制换出 {self.CHANGE_FORCED_MAX} 次都没换成，又回到换卡页（第 {self._change_cancels} 次）",
                           obs=obs, decision=d)  # fmt: skip
            if self._change_cancels >= 2:
                # 取消后又回到换卡页：游戏里阶段 1 没有取消键，取消只会绕回来（main8 实机死循环）。
                # 改按决策器 choose_card_to_change 换出价值最低的非保护卡（规则选出，不是执行侧盲选）；没有可换的才停下
                from hiro.brain.deciders import choose_card_to_change

                forced = choose_card_to_change(self.s.state.page_fields.get("cards") or [], None)
                if forced is None:
                    # 一屏卡格全是保护卡（mainz3 11-18：牌组 22 张，整副拼接不可信只留第一屏 12 张）：按牌组账本挑，执行按 card_id 翻屏找
                    # 局面齐全时用 ProduceState.deck（保护卡按确认张数）；不齐全时用账本原样（保护卡所有副本都不换，更保守）
                    ps = self.deciders.produce_state(self.s.state)
                    ledger = list(ps.deck) if ps is not None and ps.deck else [
                        c if isinstance(c, dict) else {"card_id": getattr(c, "card_id", None), "upgrade": getattr(c, "upgrade", 0)}
                        for c in (self.s.state.produce or {}).get("deck") or []]  # fmt: skip
                    forced = choose_card_to_change(ledger, None) if ledger else None
                    if forced is not None:
                        d.warnings.append(f"换卡页一屏都是保护卡，按牌组账本换出 {forced}")
                        args = {**args, "remove_index": None}
                if forced is None:
                    self._stop(
                        "SKILL_CARD_CHANGE_2",
                        f"取消换卡后又回到换卡页，且没有可换出的非保护卡（第 {self._change_cancels} 次）",
                        obs=obs,
                        decision=d,
                    )
                cancel, args = False, {**args, "remove_card_id": forced}
                d.warnings.append(f"取消会绕回换卡页：改换出价值最低的非保护卡 {forced}")
                self.s.recover("tap_no_effect", f"换卡不能取消（阶段 1 无取消键），按规则换出 {forced}")
        else:
            self._change_cancels = 0
        card_id = None if cancel else args.get("remove_card_id")
        # 找不到的卡只记这一次换卡（同一天的同一个换卡事件）：换成了 / 换了一天就清空（12-08 review：整局累计会把互不相干的换卡凑到停机线）
        step = (self.s.state.produce or {}).get("step") if self.s is not None else None
        if getattr(self, "_change_missing_key", object()) != step:
            self._change_missing_key, self._change_missing = step, {}
        missing = getattr(self, "_change_missing", None) or {}
        failed_ids = set(getattr(self, "_change_failed_ids", set()))
        skip_ids = set(missing) | failed_ids
        if card_id and card_id in skip_ids:
            # 12-08 Windows DMM H.I.F 94c3…8f17：账本把第二张 落ち着きの基本+ 读成了 気合十分！（卡面几乎一样），决策每次都换出它，
            # 执行侧翻屏、详情栏挨格核对都没有，取消绕回阶段 1，看门狗停机。核对过找不到/失败的卡不再换它，改换出换卡页上价值最低的非保护卡
            from hiro.brain.deciders import choose_cell_to_change

            if len(skip_ids) > self.CHANGE_FORCED_MAX:
                self._stop("SKILL_CARD_CHANGE_2", f"换卡页找不到决策要换的卡（{', '.join(sorted(skip_ids))}，详情栏核对过），牌组账本多半读错了",
                           obs=obs, decision=d)  # fmt: skip
            shown = self.s.state.page_fields.get("cards") if self.s is not None else None
            grid = [c for c in shown or [] if c.get("card_id") not in skip_ids]
            cell = choose_cell_to_change(grid)
            alt = cell.get("card_id") if cell else None
            if cell is None or alt is None:
                self._stop("SKILL_CARD_CHANGE_2", f"换卡页找不到决策要换的 {card_id}（详情栏核对过），换卡页上也没有别的可换出的非保护卡",
                           obs=obs, decision=d)  # fmt: skip
            d.warnings.append(
                f"决策要换的 {card_id} 上次在换卡页找不到（详情栏核对过，牌组账本多半读错），改换出 {alt}"
            )
            logger.warning("换卡阶段 2：决策要换的 %s 上次在换卡页找不到（详情栏核对过），改换出 %s", card_id, alt)
            # 换价值最低的那一格：同名多张时带上它的格子号 / 强化次数（不然执行侧点同名第一格，可能是强化过的）
            card_id, args = alt, {**args, "remove_card_id": alt, "remove_index": cell.get("index"),
                                  "remove_upgrade": cell.get("upgrade")}  # fmt: skip
        # 整副扫描过（多屏）时 remove_index 是牌组序号、不是这一屏的格子号：只按 card_id + 强化次数找（翻屏）
        changed = change_stage2(None, 0, card_id=card_id, cancel=cancel, remove_index=None if cancel or scanned else args.get("remove_index"),
                                    remove_upgrade=None if cancel else args.get("remove_upgrade"))  # 自带确认框处理；取消 / 不符时点キャンセル 返回 False  # fmt: skip
        if not changed and card_id and not cancel:
            from hiro.produce import card_ops

            if card_id == card_ops.LAST_MISSING:
                self._change_missing = {**missing, card_id: missing.get(card_id, 0) + 1}
        elif changed and not cancel:
            self._change_missing = {}
        if changed and not cancel:
            self._change_failed_ids = set()
            self._change_fail_count = 0
            # 记账按记录的动作出 CARD_CHANGE：强制换出时决策还是「取消」（mainz3 r3 04:16 换成了、账本没记），改成实际执行的换卡；
            # 换出卡的强化次数取执行侧实际点到的那张（决策 / 账本给不出时）
            from hiro.produce import card_ops

            done = card_ops.LAST_CHANGED or {}
            up = args.get("remove_upgrade")
            if up is None and done.get("card_id") == card_id:
                up = done.get("upgrade")
            act_args = {k: v for k, v in args.items() if k != "cancel"} | {
                "stage": 2,
                "remove_card_id": card_id,
                "remove_upgrade": up,
            }
            if d.action.kind is not ActionKind.CHANGE_CARD or d.action.args != act_args:
                d = replace(d, action=Action(ActionKind.CHANGE_CARD, act_args))
        elif not cancel and not changed:
            self._change_fail_count = getattr(self, "_change_fail_count", 0) + 1
            if card_id:
                if not hasattr(self, "_change_failed_ids"):
                    self._change_failed_ids = set()
                self._change_failed_ids.add(card_id)
            self.s.recover(
                "tap_no_effect", f"换卡目标 {card_id} 未完成，下次跳过该目标（第 {self._change_fail_count} 次）"
            )
        result = self.s.verify(d.action, page_before="SKILL_CARD_CHANGE_2", taps=[], retries=0)
        result = replace(
            result,
            ok=bool(changed) or cancel,
            error=None if changed or cancel else "换卡未完成（见 card_ops 日志与 stage2 帧）",
        )
        self.s.record(obs, decision=d, execution=result, timings_ms={"total": (time.monotonic() - t0) * 1000})

    def _end_page(self, page: str, commit):
        t0 = time.monotonic()
        obs = self.s.observe(scene=page)
        d = self.deciders.decide(page, self.s.state)
        if d.action.kind not in (ActionKind.SHOP_END, ActionKind.INTERVAL_END):
            d.warnings.append(f"{d.action} 还没有执行实现，本次仍直接离开")
        result = self._act(commit, d.action if d.action.kind in (ActionKind.SHOP_END, ActionKind.INTERVAL_END) else Action(ActionKind.SHOP_END),
                           page_before=page, taps=[])  # fmt: skip
        self.s.record(obs, decision=d, execution=result, timings_ms={"total": (time.monotonic() - t0) * 1000})

    MAX_SHOP_STEPS = 8

    CONSULT_P_REREADS = 2  # 相談页 P 点没进状态时重读几次

    def on_consult(self, ctx: Any):
        """相談（_consult_visit）；相談确实结束了（离开成功 / 已经是别的页）或出异常时清掉这次记下的删卡失败（N328）。
        离开失败（还在同一次相談里，主循环会再判到 CONSULT 进来）时保留：不然决策器又选刚删不成的那张，每轮重点同一张（CodeRabbit #587）。"""
        try:
            ended = self._consult_visit(ctx)
        except BaseException:
            self._forget_remove_failures()
            raise
        if ended:
            self._forget_remove_failures()

    def _consult_visit(self, ctx: Any) -> bool:
        """相談：每步 observe → 决策器（github-d9）→ execute_shop（github-8f）→ 重新 observe，直到 ShopEnd。
        同一天的相談里（重新进入也算）记住：买失败的格子（确认框商品不符算 2 次，其他失败每次 1 次，满 2 次标成已购、不再选）、
        用过 / 打不开的强化 / 删除服务。某一步失败不离开，重新观测后继续；连续失败 3 次才离开（q12 第 12 天：
        货架第 0 格识别错名，买失败后直接离开；再进来又去点已用过的「強化」两次）。"""
        from hiro.produce.shop import execute_shop

        key = (self.s.state.produce or {}).get("step")
        if getattr(self, "_consult_key", object()) != key:
            self._consult_key, self._consult_fails, self._consult_done = key, {}, set()
        fails, done_services = self._consult_fails, self._consult_done
        streak = 0
        for step in range(self.MAX_SHOP_STEPS):
            t0 = time.monotonic()
            obs = self.s.observe_complete("CONSULT", ("shelf",), tries=4, interval=0.8)
            if (gone := self.s.left_page("CONSULT", obs, ("shelf",))) is not None:
                logger.warning("相談：画面已经是 %s，退出相談循环（不按沿用的旧货架继续点）", gone)
                return True
            if not obs.fields.get("shelf"):  # 还在相談、货架没读出来（演出 / 弹窗盖着）：不拿旧货架决策，重新观测
                streak += 1
                logger.warning("相談 第 %d 步：货架没读出来，重新观测", step + 1)
                if streak >= 3:
                    break
                sleep(self.SELECT_RETRY_WAIT)
                continue
            for _ in range(
                self.CONSULT_P_REREADS
            ):  # 要用 P 判断买不买：读不到先重读（D43），还读不到由决策按「未识别」处理
                if (self.s.state.produce or {}).get("produce_point") is not None and not self._consult_p_stale():
                    break
                sleep(self.SELECT_RETRY_WAIT)
                obs = self.s.observe(scene="CONSULT")
            blocked = {i for i, n in fails.items() if n >= 2}
            if blocked:  # 买不成的格子标成已购，决策不会再选
                pf = self.s.state.page_fields
                self.s.state.page_fields = {**pf, "shelf": [dict(it, purchased=True) if it.get("index") in blocked else it
                                                            for it in pf.get("shelf") or []]}  # fmt: skip
            if done_services:
                pf = self.s.state.page_fields
                svcs = dict(pf.get("services") or {})
                for svc_name in done_services:
                    cur = dict(svcs.get(svc_name) or {})
                    cur["available"] = False
                    svcs[svc_name] = cur
                self.s.state.page_fields = {**pf, "services": svcs}
            d = self.deciders.decide("CONSULT", self.s.state)
            d = self._consult_open_dialog(d, done_services)
            action = d.action if step < self.MAX_SHOP_STEPS - 1 else Action(ActionKind.SHOP_END)
            logger.info("相談 第 %d 步 %s ← %s：%s", step + 1, action, d.source, d.reason)
            type(self).last_dialog_pick = None
            result = execute_shop(
                action,
                dict(self.s.state.page_fields),
                choose_card=self._choose_dialog_card,
                deck_size=self._deck_size(),
            )
            service = ("upgrade" if action.kind is ActionKind.SHOP_UPGRADE_CARD else action.args.get("service")) if action.kind in (
                ActionKind.SHOP_UPGRADE_CARD, ActionKind.SHOP_BUY) else None  # fmt: skip
            if result.ok and service and action is d.action:
                d = self._consult_actual_card(d, service)
            self.s.record(obs, decision=d, execution=result, timings_ms={"total": (time.monotonic() - t0) * 1000})
            if action.kind is ActionKind.SHOP_END:
                if result.ok:
                    return True
                break
            if result.ok:
                streak = 0
                if service:
                    done_services.add(service)
                if action.kind is ActionKind.REROLL:
                    fails.clear()  # 新货架：失败计数按格子号记的，作废
                continue
            streak += 1
            if (
                service
                and type(self).last_dialog_pick
                and type(self).last_dialog_pick[1]
                and "没打开选卡页" not in (result.error or "")
            ):
                kind, cid = type(self).last_dialog_pick[:2]
                type(self).op_failed.setdefault(kind, set()).add(cid)
                type(self).last_dialog_pick = None
                # 只这一张做不成：告诉决策器的相談记账，别把整个服务当成「没有可做的卡」而禁用（下一张还要接着删 / 强化）
                visit = getattr(self.deciders, "_consult_state", None)
                if isinstance(visit, dict) and isinstance(visit.get("last"), dict):
                    visit["last"]["card_failed"] = True
                self.s.recover(
                    "tap_no_effect",
                    f"相談 {action} 选的 {cid} 做不成（{result.error}），{'本局' if kind == 'enhance' else '这次相談'}不再选它，换下一张",
                )
            elif service:  # 打不开 / 已用过 / 取消选卡页：本次相談不再开这个服务
                done_services.add(service)
                visit = getattr(self.deciders, "_consult_state", None)
                if isinstance(visit, dict) and isinstance(visit.get("last"), dict):
                    visit["last"]["exec_failed"] = True  # 确认没执行成：决策器的相談记账直接不再开，不走「判不了两次」
                self.s.recover("tap_no_effect", f"相談 {action} 未成功：{result.error}，本次相談不再开「{service}」")
            elif (idx := action.args.get("index")) is not None:
                fails[idx] = fails.get(idx, 0) + (2 if "确认框里是" in (result.error or "") else 1)
                self.s.recover(
                    "tap_no_effect", f"相談 {action} 未成功：{result.error}（第 {idx} 格失败 {fails[idx]} 次）"
                )
            if streak >= 3:
                logger.warning("相談连续失败 %d 次，离开", streak)
                break
        end = execute_shop(Action(ActionKind.SHOP_END), dict(self.s.state.page_fields))
        if not end.ok:  # 不退回 KAA 的 ConsultContext.commit：它会先买第一格再离开
            self.s.recover("tap_no_effect", f"相談离开失败：{end.error}，交回主循环重新判断")
            logger.warning("相談离开失败（%s），交回主循环", end.error)
        return end.ok

    def _consult_actual_card(self, d: Decision, service: str) -> Decision:
        """強化 / 削除做成后，把对话框里实际选的卡写进记录的动作（args.card_id / upgrade）：删卡事件、trace 和记账都按实际那张。
        动作只带 card_index 时执行器不按它点，是在对话框里让决策重选的（DMM 第 12 天：决策写删 アイコンタクトの基本，
        对话框里删的是 眠気，状态账本却按 card_index 删了 アイコンタクトの基本）。"""
        pick = type(self).last_dialog_pick
        if not pick or not pick[1] or d.action.args.get("card_id"):
            return d
        _, cid, upgrade, name = (*pick, None, None)[:4]
        verb = "删" if service == "delete" else "强化"
        msg = f"相談{verb}实际是 {name or cid}（{cid}），决策写的是 {d.reason.split('。')[0]}"
        logger.info(msg)
        self.s.note(msg)
        v = getattr(self.deciders, "_consult_state", None)
        if isinstance(v, dict) and isinstance(v.get("last"), dict):
            v["last"]["label"] = f"{verb} {name or cid}"  # 下一步记账日志按实际那张
        args = {**d.action.args, "card_id": cid, "upgrade": upgrade}
        return replace(d, action=Action(d.action.kind, {k: x for k, x in args.items() if x is not None}))

    def _consult_p_stale(self) -> bool:
        """上一步做了删卡 / 强化 / 购买、这一帧却没读到 P（reduce 沿用旧值）：记账靠 P 差判成交，先重读，不拿旧 P 判做没做成。"""
        visit = getattr(self.deciders, "_consult_state", None)
        if not (isinstance(visit, dict) and visit.get("last")):
            return False
        sess = self.s
        if sess is None:
            return False
        src = sess.state.sources.get("produce.produce_point")
        return src is not None and src.seq < sess.state.seq

    def _consult_open_dialog(self, d: Decision, done: set) -> Decision:
        """牌组未识别时决策器不出强化 / 删卡（q9、q10 第 12 天 440P 没花）。选卡对话框里能读到整副牌组（识别 26675e4 + 执行 c9ede96），
        所以这时先打开对话框，由 enhance_card / remove_card 在对话框里选；决策不选会点キャンセル 退回。强化优先（第九局复盘：+24–30%）。"""
        if d.action.kind is not ActionKind.SHOP_END or not any("牌组未识别" in w for w in d.warnings):
            return d
        if "轮间留" in (d.reason or ""):
            return d  # 本战相談：决策要给轮间留 P 点，不强开对话框
        pf = self.s.state.page_fields
        services = pf.get("services") or {}
        p = (self.s.state.produce or {}).get("produce_point")
        for name in ("upgrade", "delete"):
            info = services.get(name) or {}
            price = info.get("price")
            if name in done or info.get("available") is False or (p is not None and price is not None and p < price):
                continue
            act = (
                Action(ActionKind.SHOP_UPGRADE_CARD, {})
                if name == "upgrade"
                else Action(ActionKind.SHOP_BUY, {"service": "delete"})
            )
            return replace(d, action=act,
                           reason=f"牌组未识别：打开「{'強化' if name == 'upgrade' else '削除'}」对话框，在对话框里读整副牌组再由决策选卡（{d.reason}）",
                           warnings=[*d.warnings, f"总控兜底：打开 {name} 对话框选卡"])  # fmt: skip
        return d

    # {"enhance"|"remove": {card_id}}：点了却做不成的卡。强化本局不再选（q10：届いて！+ 已满级，识别没读出「+」）；
    # 删卡只在当次事件 / 相談内跳过（_forget_remove_failures，N328）
    op_failed: dict = {}  # noqa: RUF012
    last_dialog_pick: tuple | None = None

    def _choose_dialog_card(self, kind: str, cards: list) -> str | None:
        """相談 / 轮间的強化 / 削除对话框：把整副卡格交给决策 enhance_card / remove_card，返回要点的 card_id（None = 不选，执行器点キャンセル）。"""
        page = "SKILL_CARD_ENHANCE" if kind == "enhance" else "SKILL_CARD_REMOVAL"
        failed = type(self).op_failed.setdefault(kind, set())
        cards = [c for c in cards if c.get("card_id") not in failed]
        state = replace(self.s.state, page_fields={**self.s.state.page_fields, "cards": cards})
        d = self.deciders.decide(page, state)
        cid = d.action.args.get("card_id")
        card = next((c for c in cards if c.get("card_id") == cid), {})
        type(self).last_dialog_pick = (kind, cid, card.get("upgrade"), card.get("name"))
        logger.info(
            "相談%s选卡 %s ← %s：%s",
            "强化" if kind == "enhance" else "删除",
            d.action.args.get("card_id"),
            d.source,
            d.reason,
        )
        return None if d.action.args.get("cancel") else d.action.args.get("card_id")

    MAX_INTERVAL_STEPS = 12

    def on_hif_round_interval(self, ctx=None):
        """轮间：observe → 决策器 interval → execute_interval，一步一步直到 IntervalEnd（hiro.produce.interval.interval_loop）。
        某一步失败不退出（重新观测后继续）；买过 / 买不了的格子标成已购；离开前先按画面回满体力（R2 不自动回血）。"""
        from hiro.produce.interval import interval_loop

        self._forget_remove_failures()  # 轮间是另一个场景：不继承相談离开失败时留下的删卡失败（N328）
        self.rec.log("round_interval", image=device.screenshot())
        cur = {}

        def observe() -> dict:
            t = time.monotonic()
            cur["obs"] = self.s.observe_complete("HIF_ROUND_INTERVAL", ("interval",), tries=4, interval=0.8)
            if (gone := self.s.left_page("HIF_ROUND_INTERVAL", cur["obs"], ("interval",))) is not None:
                raise PageLeft(gone)
            cur["t0"] = time.monotonic()
            cur["observe_ms"] = (cur["t0"] - t) * 1000
            return dict(self.s.state.page_fields)

        def decide(pf: dict):
            self.s.state.page_fields = pf  # 带上本轮间已买 / 买不了的标记
            t = time.monotonic()
            d = self.deciders.decide("HIF_ROUND_INTERVAL", self.s.state)
            cur["decide_ms"] = (time.monotonic() - t) * 1000
            cur["d"] = d
            logger.info("轮间 %s ← %s：%s", d.action, d.source, d.reason)
            return d

        def record(d, result):
            # 轮间每步耗时（协调 2026-11-02）：观测 / 决策（含模拟）/ 执行；收尾的回体力、结束（d 为 None）只有执行
            tm = {
                "total": (time.monotonic() - cur.get("t0", time.monotonic())) * 1000,
                "execute": (result.seconds or 0.0) * 1000,
            }
            if d is not None:
                tm.update(observe=cur.get("observe_ms", 0.0), decide=cur.get("decide_ms", 0.0))
            self.s.record(cur.get("obs") if d is not None else None, decision=d, execution=result, timings_ms=tm)
            if not result.ok:
                self.s.recover("tap_no_effect", f"轮间 {result.action} 未成功：{result.error}")

        target = lambda m: interval_hp_goal(self.deciders, m)  # noqa: E731
        from hiro.produce.interval import screen_status

        def status():  # 画面读不到时用观测状态补（q10 轮间收尾：OCR 把「21/33」读成「21/3ろ」，目标检查没生效）
            pr = self.s.state.produce or {}
            return screen_status(fallback=lambda: (pr.get("stamina"), pr.get("max_stamina"), pr.get("produce_point")))

        from functools import partial

        from hiro.produce.interval import execute_interval

        execute = partial(execute_interval, deck_size=self._deck_size())
        try:
            if interval_loop(
                observe,
                decide,
                record,
                execute=execute,
                max_steps=self.MAX_INTERVAL_STEPS,
                hp_target=target,
                status=status,
            ):
                return
        except PageLeft as e:  # 画面已经不是轮间：不再按沿用的旧字段买 / 回体力，交回主循环
            logger.warning("轮间：画面已经是 %s，退出轮间循环", e.page)
            return
        from hiro.produce.interval_exit import TIMEOUT, end_interval

        self.s.recover("tap_no_effect", "轮间执行器结束不了，点「終了」兜底")
        if not end_interval():  # 兜底：点「終了」和确认框直到离开轮间（替代 KAA HifRoundIntervalContext.end，带超时）
            self._stop("HIF_ROUND_INTERVAL", f"轮间 {TIMEOUT:.0f}s 内没结束")

    # ---------------------------------------------------------------- 考试
    def _battle_label(self, ctx: Any) -> str:
        """KAA 把 H.I.F 的公開レッスン也当 EXAM 场景；用我们的场景识别区分：HIF_EXAM 才是选拔 / 本战。"""
        from hiro.vision.scene import classify_current

        if self.scenario != "qualify" and self._r1_done_in_trace():
            # 本战 R1 结算过之后只剩 R2（中间只有轮间，没有レッスン）：不看场景直接是 r2。DMM dmm2（maindmm2-20261111-043916）：
            # 考试刚开始那一刻画面还在过场，classify_current 不是 HIF_EXAM，R2 四次挑战三次标成 lesson-N（不走 R2 预演 / 打法）
            self.exam_count += 1
            type(self).exams_done = self.exam_count
            return "r2"
        scene = classify_current().scene
        if scene != "HIF_EXAM":
            # 选拔也要等：11-24 mao4 选拔第 2 场进考试那一刻还在过场，判成 lesson-1（不探圆盘、场次错），
            # 再挑戦后计数往回减又成了 qualify-1。公開レッスン 等满 EXAM_SCENE_SETTLE_S 还不是 HIF_EXAM 才算课程
            scene = self._settle_exam_scene(scene)
        if scene == "HIF_EXAM" and self.scenario == "qualify":
            # 界面续跑 H.I.F 一律带 --mode qualify（不知道停在哪一段）：只开本战续跑时本战考试被标成 qualify-N、
            # 按选拔出牌（12-03 群反馈）。考试顶部是本战 3 人名次条（没有突破线）就切到本战
            # 只看名次条（is_finals_strip 不走 OCR / 主数据）：OCR 测试集 23 张选拔考试帧、25 张本战帧全判对
            try:
                from hiro.vision.hif import is_finals_strip

                finals = is_finals_strip(device.screenshot())
            except Exception:
                finals = False
            if finals:
                logger.warning("选拔模式下读到本战名次条：按本战处理（续跑时界面带的 --mode qualify 不对）")
                self.scenario = "main"
        if scene == "HIF_EXAM" and self.scenario != "qualify":
            try:
                from hiro.vision.hif import read_hif_exam

                f = read_hif_exam(device.screenshot())
            except Exception:
                f = {}
            self.exam_count += 1
            type(self).exams_done = self.exam_count
            if self._r1_done_in_trace():
                # R1 打完不会再考 R1：之后的考试一定是 R2（Windows 第十局 04:00 日切换后续跑进 R2 末回合，
                # NPC 读不到、剩余回合不是 9，退回 KAA 颜色判断成了 r1，再挑戦按 r1 计数又多点了一次）
                return "r2"
            rnd = finals_label_round(f.get("finals_round"), f.get("remaining_turns"))
            if rnd in (1, 2):
                return f"r{rnd}"
            return "r2" if is_final_exam(device.screenshot()) else "r1"
        if scene != "HIF_EXAM":
            self.lesson_count += 1
            type(self).lessons_done = self.lesson_count
            return f"lesson-{self.lesson_count}"
        self.exam_count += 1
        if self.scenario == "qualify":
            # 考试画面排名栏的突破线人数：64/128 → 选拔①、32/64 → ②、16/32 → ③。以画面为准（续跑时不必再手动给 --exams-done）
            from hiro.vision.hif import read_hif_exam

            try:
                participants = read_hif_exam(device.screenshot()).get("participants")
            except Exception:  # 读不到就沿用计数
                participants = None
            n = {128: 1, 64: 2, 32: 3}.get(participants)
            brief = getattr(self.s.state.exam_session, "brief_exam_no", None)
            if n is None and brief is not None and brief > self.exam_count:
                # DMM 上考试画面常读不到突破线人数；考前说明页（選抜試験N）读到的场次比计数大，说明计数落后了
                # （dmmt2 续跑后第 2 场记成 qualify-1，中转层给 UINet 的 exam.step 跟着错成第 1 场）。取大的，旧说明页不会把计数往回拉
                n = brief
            if n is not None and n != self.exam_count:
                logger.info("考试场次以画面为准：選抜試験%d（计数为 %d）", n, self.exam_count)
                self.exam_count = n
            if self.exam_count > 3:  # 选拔只有 3 场：多出来的是同一场的再挑戦没扣掉计数
                logger.warning("选拔场次计数 %d > 3，按第 3 场（再挑戦没扣计数）", self.exam_count)
                self.exam_count = 3
            type(self).exams_done = self.exam_count
            return f"qualify-{self.exam_count}"
        type(self).exams_done = self.exam_count
        return "r2" if is_final_exam(device.screenshot()) else "r1"

    EXAM_SCENE_SETTLE_S = 6.0  # 本战流程里考试开头认不出 HIF_EXAM 时，再看这么久才当成レッスン

    def _settle_exam_scene(self, scene: str, *, clock=time.monotonic, sleep=sleep) -> str:
        """考试刚开始的过场里 classify_current 认不出：本战流程再连看几秒，认出 HIF_EXAM 就用它（截图快的后端更容易撞上）。"""
        from hiro.vision.scene import classify_current

        deadline = clock() + self.EXAM_SCENE_SETTLE_S
        while scene != "HIF_EXAM" and clock() < deadline:
            sleep(0.5)
            scene = classify_current().scene
        return scene

    RETRY_CONFIRM = ("再挑戦する", "決定", "はい", "OK")

    def _on_exam_result(self, label: str, res: dict) -> None:
        """结算页读数稳定后（等过入场动画；passed 仍读不出就是 None）、点再挑戦 / 离页之前调一次。子类用来记这一场结果，默认什么都不做。"""

    def _retry_if_failed(self, label: str, *, timeout: float = 10.0) -> bool:
        """结算页玩家「敗退」时点「再挑戦」：免费 / 再挑戦券都用；确认框里出现ジュエル就取消（用户 2026-11-01 授权）。
        返回是否已发起再挑戦。"""
        from hiro.vision.hif import is_hif_exam, is_hif_result, read_hif_result

        deadline = time.monotonic() + timeout
        img = device.screenshot()
        while not is_hif_result(img):
            if time.monotonic() >= deadline:
                return False
            sleep(0.5)
            img = device.screenshot()
        # 结算名单有入场动画：玩家行的「突破 / 敗退」和分数要过一两秒才出来。读到 passed 为止（最多再等 8s）
        res = read_hif_result(img)
        settle = time.monotonic() + 8.0
        while res.get("passed") is None and time.monotonic() < settle:
            sleep(1.0)
            img = device.screenshot()
            res = read_hif_result(img)
        self.rec.log(
            "exam_result",
            image=img,
            exam=label,
            result={k: res.get(k) for k in ("score", "rank", "passed", "exam_no", "rank_line")},
        )
        self.s.observe(scene="HIF_EXAM_RESULT", img=img, fields=res)
        self._on_exam_result(label, res)
        if res.get("passed") is not False:
            return False
        from hiro.devices.dmm_locale import resolve_dmm_locale

        eff_locale = resolve_dmm_locale()
        texts = screen_texts(img) if eff_locale == "ja" else screen_texts(img, locale=eff_locale)
        btn = next((t for t in texts if button_text(t.text, "再挑戦") and t.rect.center.y > 900), None)
        if btn is None:
            self.s.note(f"{label} 敗退（{res.get('score')} Pt），没有再挑戦按钮，结束培育")
            logger.warning("%s 敗退，没有再挑戦按钮", label)
            return False
        if self._handoff_retry(label):
            # 人处理过了（亲手再挑戦打完 / 不打）：从当前画面接着收尾；交回时还在考试里（亲手打超时）= 考试重开了，主循环重新进考试
            return self._handoff_in_exam
        if self._handoff_ran:
            # 交回程序：按钮 / 次数用新画面的（「あと N回」可能少了一次）。还在不在结算页看「再挑戦」按钮（OCR，同 handoff_screen），
            # 不看标题模板（DMM 小窗口 0.61 贴着阈值，一帧抖掉就会放弃再挑戦点次へ = 选拔没过结束培育）
            self._handoff_ran = False
            left = in_exam = False  # 有没有一帧能正面确认已经离开结算页 / 已经进了考试
            for i in range(3):  # 一帧没认出（过渡帧 / 系统通知盖着）不算，隔 1 秒再看
                if i:
                    sleep(1.0)
                shot = device.screenshot()
                texts = screen_texts(shot) if eff_locale == "ja" else screen_texts(shot, locale=eff_locale)
                btn = next((t for t in texts if button_text(t.text, "再挑戦") and t.rect.center.y > 900), None)
                if btn is not None:
                    break
                # 离页要正面证据：进了考试（你点了再挑戦），或整屏读到了字（≥3 框，过渡 / 黑帧不算）却没有结算名单的「突破 / 敗退」。
                # 不看标题模板（DMM 小窗口 0.61 贴阈值，一帧抖掉就会当成离页）
                in_exam = in_exam or is_hif_exam(shot)
                left = (
                    left
                    or in_exam
                    or (len(texts) >= 3 and not any(w in t.text for t in texts for w in self.RESULT_WORDS))
                )
            if btn is None and not left:
                # 读不到按钮、又不能确认离开了结算页（通知盖着 / OCR 漏读）：返回 False 收尾会点次へ = 选拔没过结束培育，不可逆
                self._stop(
                    "HIF_EXAM_RESULT",
                    f"{label}：交回程序时连看 3 帧都读不到「再挑戦」按钮，又不能确认已经离开结算页：不点再挑戦也不点次へ，停下交给人。"
                    "请在游戏里自己点「再挑戦」或「次へ」、离开结算页后再续跑",
                )
                return False
            if btn is None and in_exam:
                # 交回那一刻你刚点了再挑戦、考试已经重开：同 _handoff_retry 的「交回时还在考试里」，主循环重新进考试接着打
                logger.info("%s 交回程序时已经在考试里（你点了再挑戦），接着打这一场", label)
                self.exam_restarted = True
                self.exam_count -= 1
                type(self).exams_done = self.exam_count
                return True
            if btn is None:
                logger.info("%s 交回程序时已经离开结算页（没有「再挑戦」按钮和结算名单），不再挑戦", label)
                return False
            if self._handoff_tried and not self._still_failed_after_play(label):
                return False
        kind = (
            self._click_retry(label, btn, texts)
            if eff_locale == "ja"
            else self._click_retry(label, btn, texts, locale=eff_locale)
        )
        if kind is None:
            return False
        if not self._retry_took_effect(label):
            return False  # 点了再挑戦但考试没重开（还停在结算页）：照没过线收尾，不留给主循环当认不出的页面
        logger.info("%s 敗退（%s Pt），使用再挑戦（%s）", label, res.get("score"), kind)
        self.s.note(f"{label} 敗退（{res.get('score')} Pt），使用再挑戦（{kind}）")
        # 再挑戦同一场考试：场次不加
        self.exam_restarted = True  # 主循环据此重新进入 on_exam_entered（HiroController._rearm_exam）
        self.exam_count -= 1
        type(self).exams_done = self.exam_count
        self.rec.log("exam_retry", exam=label, retry_kind=kind)
        return True

    def _handoff_retry(self, label: str) -> bool:
        """HIRO_RETRY_HANDOFF=1：没过线时把再挑戦交给人（hiro.runtime.retry_handoff）。返回 True = 人处理过了，程序不再挑戦；
        False = 开关没开 / 交回程序按规则决定。"""
        from hiro.runtime import retry_handoff

        self._handoff_ran = self._handoff_tried = False
        self._handoff_outcome = None
        if not retry_handoff.enabled():
            return False

        def look(outcome: bool = False) -> str:
            return handoff_screen(device.screenshot(), outcome)

        self._handoff_in_exam = False
        self._handoff_ran = True
        info: dict = {}
        got = retry_handoff.wait(label, look=look, info=info)
        self._handoff_tried, self._handoff_outcome = bool(info.get("tried")), info.get("outcome")
        if self.s is not None:
            self.s.note(f"{label} 没过线，再挑戦交给人：{'人处理过了' if got == 'user' else '交回程序'}")
        if got == "user":
            try:
                in_exam = look() == "exam"
            except Exception:  # noqa: BLE001
                in_exam = False
            self._handoff_in_exam = in_exam
            if in_exam:
                # 交回来时还在考试里（你点了再挑戦，没打完就交回）：这是同一场的再挑戦，场次不加
                # （11-24 mao3：被记成 qualify-4，中转层不搜、过线条件按错的场次）
                self.exam_restarted = True
                self.exam_count -= 1
                type(self).exams_done = self.exam_count
        return got == "user"

    RETRY_EFFECT_WAIT = 15.0  # 点了再挑戦之后最多等这么久看考试有没有重开

    def _retry_took_effect(self, label: str, *, wait: float | None = None) -> bool:
        """点了再挑戦、确认框也点了之后，看考试是不是真的重开了：「再挑戦」按钮消失（进了读取 / 考试画面）、也没有弹窗盖着，连续两帧就算；
        RETRY_EFFECT_WAIT 秒后结算页的「再挑戦」还在 = 没生效。生效了才记账（_retry_used：用了免费 / 券）。
        11-20 麻央：第 3 次「免费再挑戦」没生效，结算页一直在，主循环当成认不出的页面，LLM 兜底点了「次へ」，培育结束回到首页，
        程序却不知道，在首页一直点。
        N221（12-04 04:00 Mac）：点了「決定」紧接着弹「日付変更」框，盖住了结果页底部的「再挑戦」，按「按钮消失」算成生效、记了
        「使用再挑戦」，回来时其实还在同一张不合格页（次数没扣）。日切换 / 数据更新框 → 直接返回没生效（_retry_interrupted，
        主循环的中断层回首页续跑，回到结果页再按画面判断）；别的弹窗盖着 → 这一帧不算「消失」。"""
        self._retry_interrupted = False
        span = self.RETRY_EFFECT_WAIT if wait is None else wait
        deadline = time.monotonic() + span
        gone, covered, texts = 0, False, []
        while time.monotonic() < deadline:
            sleep(1.0)
            img = device.screenshot()
            texts = screen_texts(img)
            if (why := _forced_title(texts)) is not None:
                self._retry_interrupted = True
                self._retry_pending = None
                if self.s is not None:
                    self.s.note(f"{label} {why}打断，再挑戦没生效（不记次数，回到结果页按画面重新判断）")
                logger.warning("%s %s打断，再挑戦没生效", label, why)
                return False
            on_result = any(button_text(t.text, "再挑戦") and t.rect.center.y > 900 for t in texts)
            covered = not on_result and _dialog_on(img)
            gone = 0 if on_result or covered else gone + 1
            if gone >= 2:
                self._retry_used(label)
                return True
        if covered:
            # 弹窗一直盖着（不是日切换框）：不当成「决定不再挑戦」去点旧坐标上的「次へ」，交回主循环（同被打断，CodeRabbit #382）。
            # 盖着的是再挑戦確認框本身（「決定」没点上）→ 没用、不记；别的弹窗 → 看不出游戏扣没扣，保守按用了记（不超过玩家设的上限）
            self._retry_interrupted = True
            if any("再挑戦確認" in str(t.text) for t in texts):
                self._retry_pending = None
                why = "再挑戦確認框还开着（決定没点上），这次不算"
            else:
                self._retry_used(label)
                if (
                    self.s is not None
                ):  # _retries_so_far 数「使用再挑戦」：看不出扣没扣时算进本场上限（CodeRabbit #382）
                    self.s.note(f"{label} 使用再挑戦（未确认重开，按用了计入本场上限）")
                why = "弹窗一直盖着，看不出考试有没有重开，这次按用了记"
            if self.s is not None:
                self.s.note(f"{label} 点了再挑戦后{why}：交回主循环")
            logger.warning("%s 点了再挑戦后%s：交回主循环", label, why)
            return False
        self._retry_pending = None
        what = "结算页还在"
        if self.s is not None:
            self.s.note(f"{label} 点了再挑戦但考试没重开（{what}），按没过线收尾")
        logger.warning("%s 点了再挑戦但 %.0f 秒后%s：再挑戦没生效，按没过线收尾", label, span, what)
        return False

    def _retry_used(self, label: str) -> None:
        """再挑戦确认生效后记账（_click_retry 点了「決定」时只记「点了決定」）：retries_used、日志、trace note「用了免费 / 券」。"""
        pending = self._retry_pending
        self._retry_pending = None
        if pending is None:
            return
        _lab, kind, desc = pending
        type(self).retries_used[kind] = type(self).retries_used.get(kind, 0) + 1
        logger.info("%s 再挑戦用了%s", label, desc)
        if self.s is not None:
            self.s.note(f"{label} 再挑戦：用了{desc}")

    _handoff_in_exam = False  # 再挑戦交给人、交回时画面还在考试里（_handoff_retry 设）
    _handoff_ran = False  # 这一场走过再挑戦交接（_handoff_retry 设）：交回程序后按新画面取按钮
    _handoff_tried = False  # 交接里你亲手打过（结算页可能已经是你那次的结果）
    _handoff_outcome: str | None = None  # 等你时最后读到的结果（"passed" / "failed"）
    HANDOFF_REREAD = 4  # 你打过、交回程序时读结算结果最多几拍（1 秒一拍）

    def _still_failed_after_play(self, label: str) -> bool:
        """你亲手打过、又交回程序时，结算页是不是你那次也没过：读到敗退 → 再挑戦；连着两拍突破 → 不再挑戦。
        重读不出：以等待时最后读到的结果为准（_handoff_outcome）；那时也没读到就停机交给人——再挑戦可能对过线的考试多用一次次数 / 券，
        点次へ可能让没过线的选拔结束培育，两边都不可逆。"""
        from hiro.vision.hif import is_hif_result, read_hif_result

        passes = 0
        for i in range(self.HANDOFF_REREAD):
            if i:
                sleep(1.0)
            img = device.screenshot()
            passed = read_hif_result(img).get("passed") if is_hif_result(img) else None
            if passed is False:
                return True
            passes = passes + 1 if passed else 0
            if passes >= 2:
                logger.info("%s 交回程序时读到你打的那次过线了，不再挑戦", label)
                return False
        last = self._handoff_outcome
        if last is not None:
            logger.info(
                "%s 交回程序时读不出结算结果，按等你时最后读到的「%s」", label, "过线" if last == "passed" else "没过"
            )
            return last == "failed"
        self._stop(
            "HIF_EXAM_RESULT",
            f"{label}：你亲手打过、交回程序时读不出结算结果（等你时也没读到），不知道过没过线：不点再挑戦也不点次へ，停下交给人。请在游戏里自己点「再挑戦」或「次へ」、离开结算页后再续跑",
        )
        return False

    exam_restarted = False  # 刚点了再挑戦、同一场考试要重新进入（见 HiroController._rearm_exam）
    _retry_interrupted = False  # 上一次再挑戦被日切换 / 数据更新框打断（_retry_took_effect 设）：考试收尾直接交回主循环
    # (label, kind, 说明)：点了「決定」、还没确认生效的那次再挑戦（生效后 _retry_used 记账）
    _retry_pending: tuple | None = None
    # 考试中途交回主循环（HandBack：画面离开考试 / 执行层看门狗打断）时的场次：关掉框回到考试画面重进时沿用，不再按入场计数 +1
    # （选拔在 DMM 上常读不到突破线人数）。处理过考试 / 练习课以外的页就清掉（produce.handlers.forget_resume）；初练习课也借用它
    exam_resume_label: str | None = None
    _retry_comm_error = False  # 上一次点再挑戦遇到通信エラー（不算决定不再挑戦）
    _retry_declined: tuple | None = None  # 已决定不再挑戦的本战结算页（label, 总分, 本轮分）：同一页不再点开确认框
    # 为什么不再挑戦（停机说明用：12-03 千奈 R2 差距太大不打了，停机却写「程序没有点上再挑戦」）
    _retry_declined_why = ""
    _last_final_page: tuple | None = (
        None  # 最近一次 _finals_retry 看到的本战结算页（只有这张页上的决定算数，免得报出上一次的原因）
    )
    RESULT_WORDS = ("突破", "敗退")  # 结算名单每行 / 突破线横幅上的字：整屏没有这些 = 不在结算页
    RETRY_JEWEL = ("ジュエル",)
    RETRY_CONFIRM_WAIT = 15.0
    RETRY_CONFIRM_TAPS = 3
    retries_used: dict = {}  # {"free": n, "ticket": n}（进程内，复盘统计）  # noqa: RUF012

    MAX_RETRIES_PER_EXAM = 3  # 游戏规则：同一场考试最多再挑戦 3 次（画面「あと N回」按这个算已用次数）
    # 我们自己的上限另由 HIRO_RETRY_MAX 定（retry_cap，缺省同游戏 3 次）：打法 / 引擎没改时重复挑戦只花时间

    def retry_allowed(self) -> bool:
        """这个模式允许自动再挑戦（N.I.A 由 HIRO_NIA_RETRY 关）。H.I.F / 初：用户 11-01 授权免费 / 券随便用。"""
        return True

    def _end_produce_blocked(self, label: str, img) -> str | None:
        """N200（12-03 Mac 藤田ことね N.I.A MASTER）：考试收尾循环看到「再挑戦確認」框就点「プロデュース終了」（KAA 留下的），
        当时画面还有「あと1回」、用户也刚授权用券，这局就失败结束了。点之前确认：画面还能再挑戦、没到我们的上限、这个模式允许自动
        再挑戦 —— 那就是再挑戦没点上，不替用户结束培育，返回停下的原因；真没得挑（あと0回 / 到上限 / 关了）才放行。"""
        from hiro.vision.ocr import screen_texts

        if not self.retry_allowed() or self._retries_so_far(label) >= self.retry_cap():
            return None
        left = screen_retries_left(screen_texts(img))
        if left is None:  # 读不出剩余次数：再截一张读一次（框淡入 / 转场中间帧）
            left = screen_retries_left(screen_texts(device.screenshot()))
        if left == 0:
            return None
        if declined := self._declined_why(label):
            # 程序自己决定了不再挑戦（_finals_retry）：照实说，结束培育仍由用户点
            shown = f"画面还能再挑戦，あと {left} 回" if left is not None else "读不出画面上还剩几次再挑戦"
            return (
                f"{label} 没拿第 1（{shown}），程序已决定不再挑戦：{declined}。"
                "「プロデュース終了」会结束这局培育，不替你选：确定结束就自己点「プロデュース終了」，想再挑戦就点「再挑戦」后让我继续"
            )
        if left is None:
            # 读不出次数就不替用户结束（CodeRabbit #351：原来 left=None 会放行，局直接失败）
            return (
                f"{label} 不合格，读不出画面上还剩几次再挑戦；「プロデュース終了」会让这局失败，不替你选。"
                "要再挑戦就点「再挑戦」后让我继续，确定要结束就自己点「プロデュース終了」"
            )
        return (
            f"{label} 不合格，画面还能再挑戦（あと {left} 回），但程序没有点上再挑戦；"
            "「プロデュース終了」会让这局失败，不替你选。要再挑戦就点「再挑戦」后让我继续"
        )

    def retry_cap(self) -> int:
        """同一场考试最多再挑戦几次：HIRO_RETRY_MAX（0–3，缺省 3）。用户 11-20：失败后最多重试 1 次，别把次数用光。"""
        import os

        try:
            n = int(os.environ.get("HIRO_RETRY_MAX") or self.MAX_RETRIES_PER_EXAM)
        except ValueError:
            logger.warning(
                "HIRO_RETRY_MAX=%r 不是整数，按 %d", os.environ.get("HIRO_RETRY_MAX"), self.MAX_RETRIES_PER_EXAM
            )
            n = self.MAX_RETRIES_PER_EXAM
        return max(0, min(n, self.MAX_RETRIES_PER_EXAM))

    def _retries_so_far(self, label: str) -> int:
        """本局（同一 trace 基名的各段）已对 label 用过几次再挑戦：数 trace 里的「使用再挑戦」说明。"""
        import json as _json
        import re

        cur = Path(self.s.trace.dir)
        base = re.sub(r"-r\d+$", "", cur.name)
        n = sum(1 for x in self.s.notes if "使用再挑戦" in x and label in x)
        for d in cur.parent.glob(base + "*"):
            f = d / "steps.jsonl"
            if not f.exists() or not re.fullmatch(re.escape(base) + r"(-r\d+)?", d.name):
                continue
            for line in f.open(encoding="utf-8"):
                if "使用再挑戦" in line:
                    try:  # noqa: SIM105
                        n += sum(
                            1
                            for x in _json.loads(line).get("notes") or []
                            if "使用再挑戦" in x and (label in x or "本战" in x)
                        )
                    except ValueError:
                        pass
        return n

    def _click_retry(
        self,
        label: str,
        btn,
        texts,
        *,
        free_only: bool = False,
        require_cost: bool = False,
        locale: str | None = None,
    ) -> str | None:
        """点「再挑戦」并处理确认框（用户 2026-11-01 授权：免费 / 再挑戦券随便用，消耗ジュエル的绝不点）。
        返回 "free" / "ticket"，没有确认或要花ジュエル（已点キャンセル）时返回 None。
        free_only：只许免费——确认框读出要用再挑戦チケット就点キャンセル、返回 None。
        require_cost：确认框上必须读到免费 / 券（花什么）才点确认；一直读不出就点キャンセル、返回 None（N.I.A，CodeRabbit #351：
        读不出花费时照点确认，ジュエル字样也没读出来的话就可能花钻）。
        zh-CN 强制 require_cost=True，并校验剩余次数、区分「重试」与「再挑战」、拦截宝石/付费词。"""
        from hiro.devices.dmm_locale import resolve_dmm_locale

        eff = resolve_dmm_locale(locale)
        is_zh = eff == "zh-CN"
        if is_zh:
            require_cost = True
        self._retry_pending = None
        left = screen_retries_left(texts) if not is_zh else screen_retries_left(texts, locale=eff)
        # 画面上「あと N回」是游戏自己的剩余次数，比数 trace 记录可靠：Windows 第七局通信エラー（ERR_AM_IDTOKEN_FAIL）期间
        # 记了 3 条没真正开始的「免费再挑戦」，按记录数会以为 3 次用完
        # 游戏上限与我们的上限（3）一致才对得上：读出的 N 比上限大（读错或规则变了）就不信，退回数 trace 记录（协调 2026-11-08）
        if left is not None and left > self.MAX_RETRIES_PER_EXAM:
            logger.warning("%s 画面「あと %d回」超过上限 %d，按 trace 记录计数", label, left, self.MAX_RETRIES_PER_EXAM)
            left = None
        if is_zh and left is None:
            self.s.note(f"{label} 中文模式读不到剩余再挑战次数（防跨日/误算），不点再挑战")
            logger.warning("%s 中文模式读不到剩余再挑战次数，不点再挑战", label)
            return None
        cap = self.retry_cap()
        if cap < self.MAX_RETRIES_PER_EXAM:
            # 收紧了上限（HIRO_RETRY_MAX）：「あと N回」是当天全局共用的次数（每天重置，用户 11-21），不代表这一场用了几次，
            # 按本局 trace 记录数这一场的；画面剩 0 次就不点（再点只会弹ジュエル确认）
            # 11-21 麻央：当天别的局用掉 2 次，画面「あと1回」，按旧算法当成这一场已用 2 次，一次都没重试就结束了
            used = self._retries_so_far(label)
            if left == 0:
                if self.s is not None:
                    self.s.note(f"{label} 当天的再挑戦次数用完（画面あと0回），不再挑戦")
                logger.warning("%s 当天的再挑戦次数用完（画面「あと0回」），不再挑戦", label)
                return None
        else:
            used = self.MAX_RETRIES_PER_EXAM - left if left is not None else self._retries_so_far(label)
        if used >= cap:
            self.s.note(f"{label} 已再挑戦 {used} 次，到上限 {cap}，不再挑戦")
            logger.warning("%s 已再挑戦 %d 次（上限 %d），不再挑戦", label, used, cap)
            return None
        free_hint = any(("無料" in t.text or (is_zh and "免费" in t.text)) for t in texts)
        try:
            greyed = retry_button_greyed(device.screenshot(), btn.rect)
        except Exception:  # noqa: BLE001  判不了就当不灰：照常点，交给「没弹确认框 → 不算再挑戦」兜底
            greyed = False
        if greyed:
            # 按钮灰了（这一局的再挑戦次数用完，游戏按整局算）：点了也不会弹确认框，不点、不等 RETRY_CONFIRM_WAIT（N308）
            if self.s is not None:
                self.s.note(f"{label} 「再挑戦」按钮是灰的（这一局的次数用完）：不再挑戦")
            logger.warning("%s 「再挑戦」按钮是灰的（这一局的次数用完），不点、不再挑戦", label)
            return None
        device.click(*btn.rect.center)
        # 确认框可能晚弹（第二十局 04:06 日期切换后：6 秒窗口过了才弹，没点「決定」就当成已再挑戦，主循环 UNKNOWN 60 秒）
        end = time.monotonic() + self.RETRY_CONFIRM_WAIT
        kind = "free" if (free_hint and not is_zh) else None
        dialog_kind = None  # 确认框上读到的花费（require_cost 只认它；结果页的「無料」不算，CodeRabbit #351）
        clicks, last, tickets = 0, -1e9, None
        cancel_words = ("キャンセル", "取消") if is_zh else ("キャンセル",)
        confirm_words = self.RETRY_CONFIRM + (("再挑战", "确定", "决定") if is_zh else ())
        jewel_words = self.RETRY_JEWEL + (
            ("宝石", "寶石", "付费", "付費", "有偿", "有償", "购买", "購買", "充值", "氪金") if is_zh else ()
        )
        while time.monotonic() < end:
            sleep(0.8)
            shot = device.screenshot()
            boxes = screen_texts(shot) if not is_zh else screen_texts(shot, locale=eff)
            words = " ".join(t.text for t in boxes)
            words_norm = words
            if is_zh:
                from hiro.vision.localify_dict import normalize_display_text

                words_norm = normalize_display_text(words, field_scope="dialog")[0].replace(" ", "")
            if ("通信" in words and ("エラー" in words or "リトライ" in words)) or (
                is_zh and any(k in words_norm for k in ("通信错误", "网络错误", "网路错误"))
            ):
                # 点了再挑戦却弹出通信エラー（Windows 第七局 ERR_AM_IDTOKEN_FAIL）：这次没开始，不记账；弹窗交给 comm_error 处理
                self.s.note(f"{label} 点再挑戦后出现通信エラー：这次不算再挑戦")
                logger.warning("%s 点再挑戦后出现通信エラー，这次不算再挑戦", label)
                self._retry_comm_error = True  # 不是「决定不再挑戦」：恢复后同一页还要再判断
                return None
            if any(contains(words, j) or (is_zh and j in words_norm) for j in jewel_words):
                cancel = next((t for t in boxes if any(cw in t.text for cw in cancel_words)), None)
                if cancel is not None:
                    device.click(*cancel.rect.center)
                self.s.note(f"{label} 再挑戦要消耗ジュエル/宝石：已取消（用户规则：不用ジュエル/宝石）")
                logger.warning("%s 再挑戦要消耗ジュエル/宝石，已取消", label)
                return None
            if is_zh and "重试" in words_norm and "再挑战" not in words_norm and "再挑戦" not in words:
                # 严防把「重试」确认框误认成「再挑战」
                cancel = next((t for t in boxes if any(cw in t.text for cw in cancel_words)), None)
                if cancel is not None:
                    device.click(*cancel.rect.center)
                self.s.note(f"{label} 确认框出现「重试」而非明确「再挑战」，拒绝确认")
                logger.warning("%s 确认框出现「重试」而非明确「再挑战」，已取消", label)
                return None
            cost = retry_cost(boxes, locale=eff)
            has_free = ("無料" in words) or (is_zh and "免费" in words_norm)
            has_ticket_word = bool(("券" in words) or re.search(r"チ[ケヶ]ット", words))
            has_zh_ticket = is_zh and ("再挑战券" in words_norm or "再挑戦チケット" in words or has_ticket_word)
            if cost is not None:
                kind, tickets = cost, retry_tickets(boxes, locale=eff)
                dialog_kind = kind
            elif is_zh:
                if has_zh_ticket:
                    # 中文模式下出现券/再挑战券字样但无法通过前后持有量核实（即使同时出现「免费」也不放行），视为花费歧义拒绝确认
                    continue
                if has_free:
                    kind = "free"
                    dialog_kind = "free"
            elif has_ticket_word and "無料" not in words:
                kind = "ticket"
                dialog_kind = "ticket"
            elif has_free:
                kind = "free"
                dialog_kind = "free"
            if free_only and kind == "ticket":
                cancel = next((t for t in boxes if any(cw in t.text for cw in cancel_words)), None)
                if cancel is not None:
                    device.click(*cancel.rect.center)
                if self.s is not None:
                    self.s.note(f"{label} 再挑戦要用再挑戦チケット：已取消（只用免费次数）")
                logger.warning("%s 再挑戦要用再挑戦チケット，只用免费次数，已取消", label)
                return None
            hit = next(
                (t for t in boxes if any(button_text(t.text, w) for w in confirm_words) and t.rect.center.y > 600),
                None,
            )
            if hit is None:
                if clicks:
                    break  # 点过确认、确认框已经关了
                continue
            if require_cost and dialog_kind is None:
                continue  # 还没读出花什么：不点确认，接着读（到时限还读不出就取消）
            # 第二十五局 R2：确认框淡入时点了「決定」没响应，以前点一下就当完成，确认框挂 46s。还在就隔一会儿再点（最多 3 次）
            if clicks >= self.RETRY_CONFIRM_TAPS or time.monotonic() - last < 1.5:
                continue
            device.click(*hit.rect.center)
            clicks, last = clicks + 1, time.monotonic()
            if clicks > 1:
                logger.info("%s 再挑戦确认框点了「%s」还在，再点一次（第 %d 次）", label, hit.text.strip(), clicks)
        if require_cost and not clicks:
            # 一次「決定」都没点到（读不出花费，或读到了但没找到确认键）：不算再挑戦，取消（CodeRabbit #351：原来读到花费就返回
            # 成功，调用方只看结果页「再挑戦」按钮消失就记成已再挑戦）
            shot = device.screenshot()
            cancel_texts = screen_texts(shot) if not is_zh else screen_texts(shot, locale=eff)
            cancel = next(
                (t for t in cancel_texts if any(cw in t.text for cw in cancel_words)),
                None,
            )
            if cancel is not None:
                device.click(*cancel.rect.center)
            why = "读不出要用免费还是券" if dialog_kind is None else "没找到确认键"
            if self.s is not None:
                self.s.note(f"{label} 再挑戦确认框{why}：已取消、没再挑戦（不确定时不点，防花ジュエル）")
            logger.warning("%s 再挑戦确认框%s，已取消", label, why)
            return None
        if not clicks and any(
            button_text(t.text, "再挑戦") and t.rect.center.y > 900 for t in screen_texts(device.screenshot())
        ):
            # 等满 RETRY_CONFIRM_WAIT 确认框都没弹、还停在结算页（「再挑戦」按钮还在）：这次没再挑戦。按钮变灰（这一局的次数
            # 用完，游戏按整局算）时点了没反应。原来照样当成免费再挑戦，初不核对重开，停在不合格页 180s 停机（第 75 张 12-10）
            if self.s is not None:
                self.s.note(
                    f"{label} 点了「再挑戦」{self.RETRY_CONFIRM_WAIT:.0f}s 没弹确认框（按钮灰 / 次数用完）：没再挑戦"
                )
            logger.warning(
                "%s 点了「再挑戦」%.0fs 没弹确认框，还在结算页（按钮灰 / 次数用完）：没再挑戦",
                label,
                self.RETRY_CONFIRM_WAIT,
            )
            return None
        kind = kind or "free"
        # 记账（协调 2026-11-04）：这一次用的是免费还是券、券还剩几张，写进日志和 trace（复盘报告读 note）。
        # N221：这里只记「点了決定」，考试真的重开后（_retry_took_effect → _retry_used）才记「用了」：点完紧接着日切换，次数其实没扣
        what = {"free": "免费", "ticket": "再挑戦チケット"}[kind]
        left = f"，再挑戦チケット {tickets[0]} → {tickets[1]} 张" if tickets else "（所持张数没读到）"
        self._retry_pending = (label, kind, f"{what}{left}")
        logger.info("%s 再挑戦确认框点了「決定」（%s%s），等考试重开再记账", label, what, left)
        if self.s is not None:
            self.s.note(f"{label} 再挑戦：点了決定（{what}{left}），等考试重开再记账")
        return kind

    RANKING_REPEAT_MAX = 20  # 同一张本战名次页点了这么多次还在：不再点，交给看门狗（存帧报警）

    def on_finals_ranking(self, ctx=None):
        """新主循环：本战名次页（HIF_FINALS_RANKING：开考前「現在順位 / タップして次へ」、R1 后 round_result、R2 后 final）。
        同旧主循环 HiroController._record_finals_ranking / _advance_ranking：同一页（页种 + 轮次）只记一次（存帧进 trace）；
        final 页先按规则判断再挑戦（免费 / 券，ジュエル不点），不挑戦就点「次へ」，之后的结算由主循环（PRODUCE_END 等）收尾。
        Mac p13 11-17：新主循环没处理这一页，开考前名次页 180 秒停机。"""
        from hiro.vision.pages import classify_page

        img = device.screenshot()
        hit = classify_page(img)
        if not hit or hit[0] != "HIF_FINALS_RANKING":
            return
        f = hit[1]
        key = (f.get("kind"), f.get("finals_round"))  # OCR 会抖（40570 / 46570），按页种 + 轮次去重
        if key == getattr(self, "_last_ranking", None):
            self._ranking_repeats = getattr(self, "_ranking_repeats", 0) + 1
            if self._ranking_repeats > self.RANKING_REPEAT_MAX:
                return
        else:
            self._ranking_repeats, self._last_ranking = 0, key
            self.s.observe(scene="HIF_FINALS_RANKING", img=img, fields=f, save_frame=True)
            self.s.record()
            logger.info("本战排名页（%s）：第 %s 轮，我方第 %s 名，总分 %s，本轮 %s；全员 %s", f.get("kind"), f.get("finals_round"), f.get("rank"),
                        f.get("score") or f.get("my_score"), f.get("round_score"),
                        [(e.get("rank"), e.get("name"), e.get("score"), e.get("round_score")) for e in f.get("entries") or []])  # fmt: skip
        if f.get("kind") == "final":
            self._retry_interrupted = False
            try:
                if self._finals_retry(img, "r2"):
                    return  # 用了再挑戦：exam_restarted，主循环重进考试
            except Exception as e:  # noqa: BLE001  再挑戦判断失败也不能卡住：照常点「次へ」
                logger.warning("本战最终页再挑戦判断失败：%s", e)
            if self._retry_interrupted:
                return  # N221：再挑戦被日切换打断，弹窗还在：不在它下面点「次へ」，交中断层
        from hiro.devices.dmm_locale import resolve_dmm_locale

        eff_locale = resolve_dmm_locale()
        texts = screen_texts(img) if eff_locale == "ja" else screen_texts(img, locale=eff_locale)
        btn = next(
            (t for t in texts if button_text(t.text, "次へ") and t.rect.center.y > 900), None
        )  # R1 / R2 结果页「→次へ」
        if btn is not None:
            device.click(*btn.rect.center)
        elif (tip := next((t for t in texts if "タップして" in t.text), None)) is not None:
            device.click(*tip.rect.center)  # 开考前名次页「タップして次へ」（实机 (364,1187)）

    def _finals_retry(self, img, label: str) -> bool:
        """本战最终结果页（HIF_FINALS_RANKING final）敗退 / 没拿第 1，且有「再挑戦」时使用（免费 / 券；ジュエル不点）。"""
        from hiro.vision.pages import classify_page

        try:
            hit = classify_page(img)
        except Exception:
            return False
        if not hit or hit[0] != "HIF_FINALS_RANKING" or hit[1].get("kind") != "final":
            return False
        f = hit[1]
        page_key = (label, f.get("score"), f.get("round_score"))
        # 只在认出结算页时更新：点「次へ」后「再挑戦確認」框那一帧认成 DIALOG，要沿用刚才那张结算页上的决定（12-03 frames/00672）
        self._last_final_page = page_key
        if f.get("rank") == 1 or (
            f.get("outcome") and "敗退" not in str(f.get("outcome")) and f.get("passed") is not False
        ):
            return False
        if page_key == self._retry_declined:
            return False  # 这张结算页已经决定不再挑戦：别再点开确认框，让调用方点「次へ」收尾
        if self._handoff_retry(label):
            if self._handoff_in_exam:
                return True  # 交回时还在考试里：同一场重开了，主循环重新进考试
            self._decline_retry(page_key, "再挑戦交给你处理过，交回后程序不再自动挑戦")
            return False  # 人处理过了：从当前画面接着收尾
        if (gap := self._gap_to_first(f)) is not None and gap[1] > self._retry_gap_max():
            # 离第 1 太远：重打 R2 只是在原分数附近波动，追不上，还会把更好的一次覆盖掉、多花券（mainz4 11-18：差 23.4 万 = 本轮分 65%，
            # 四次 R2 本轮分 33–38 万；用户 11-18「差距很大就不要重打」）
            need, ratio = gap
            self.s.note(
                f"本战第 {f.get('rank')} 名，离第 1 差 {need:,}（本轮分的 {ratio:.0%}，超过 {self._retry_gap_max():.0%}），差距太大，不再挑戦"
            )
            logger.info("本战离第 1 差 %s（本轮分的 %.0f%%），差距太大，不再挑戦", f"{need:,}", ratio * 100)
            self._decline_retry(page_key, f"离第 1 差 {need:,}（本轮分的 {ratio:.0%}），差距太大")
            return False
        from hiro.devices.dmm_locale import resolve_dmm_locale

        eff_locale = resolve_dmm_locale()
        texts = screen_texts(img) if eff_locale == "ja" else screen_texts(img, locale=eff_locale)
        btn = next((t for t in texts if button_text(t.text, "再挑戦") and t.rect.center.y > 900), None)
        if btn is None:
            return False
        self._retry_comm_error = False
        kind = (
            self._click_retry(label, btn, texts)
            if eff_locale == "ja"
            else self._click_retry(label, btn, texts, locale=eff_locale)
        )
        if kind is not None and not self._retry_took_effect(label):
            if not self._retry_interrupted:  # 日切换打断（N221）不算决定不再挑戦：回来后同一页还要再判断
                # 点了没生效（点击丢了）是没做成、不是决定不打：停机说明照旧说「没有点上」、要补逻辑
                self._decline_retry(page_key, "点了再挑戦但没生效", decided=False)
            return False
        if kind is None:
            # 取消了再挑戦（要花ジュエル / 到上限）后，收尾循环不要每轮又点开确认框再取消（Windows 第七局空转 187s 停机，一直没点「次へ」）
            if not self._retry_comm_error:
                self._decline_retry(page_key, "再挑戦没用上（要花ジュエル / 次数到上限，见前面的说明）")
            return False
        logger.info("本战敗退（第 %s 名，总分 %s），使用再挑戦（%s）", f.get("rank"), f.get("score"), kind)
        self.s.note(f"本战敗退（第 {f.get('rank')} 名，总分 {f.get('score')}），使用再挑戦（{kind}）")
        self.rec.log("exam_retry", exam=label, retry_kind=kind, finals=True)
        self.exam_restarted = True  # 主循环据此重新进入 on_exam_entered（HiroController._rearm_exam）
        return True

    def _decline_retry(self, page_key: tuple, why: str, *, decided: bool = True) -> None:
        """记下这张本战结算页不再挑戦（收尾循环不再点开确认框），以及原因（_end_produce_blocked 停机时照实说）。
        decided=False：没做成（点了没生效），不是程序有意不打——不记原因，停机说明照旧「没有点上」。"""
        self._retry_declined, self._retry_declined_why = page_key, (why if decided else "")

    def _declined_why(self, label: str) -> str:
        """本场考试最近一次认出的结算页上程序决定不再挑戦的原因（之后「再挑戦確認」框那一帧不改它）；那张页上没做这个决定就返回空。"""
        page = self._last_final_page
        if page is None or page[0] != label or page != self._retry_declined:  # 没做成的（decided=False）原因是空
            return ""
        return self._retry_declined_why

    RETRY_GAP_MAX = 0.3  # 离第 1 的差距超过本轮分的这个比例就不重打（HIRO_RETRY_GAP_MAX 覆盖；用户 11-18 定默认开）

    def _retry_gap_max(self) -> float:
        import os

        try:
            return float(os.environ.get("HIRO_RETRY_GAP_MAX") or self.RETRY_GAP_MAX)
        except ValueError:
            return self.RETRY_GAP_MAX

    @staticmethod
    def _gap_to_first(f: dict) -> tuple[int, float] | None:
        """本战最终页：(离第 1 名差多少分, 差距 / 我方本轮分)；读不到第 1 名或本轮分时 None（按原规则处理）。"""
        mine, rnd = f.get("score") or f.get("my_score"), f.get("round_score")
        first = next((e.get("score") for e in f.get("entries") or [] if e.get("rank") == 1 and not e.get("me")), None)
        if not mine or not rnd or not first or first <= mine:
            return None
        return first - mine, (first - mine) / rnd

    def _record_round_result(self, img, label: str, seen: set) -> None:
        """本战 R1 / R2 打完后的「現在順位」弹窗（HIF_FINALS_RANKING kind=round_result / final）：读全员分数，存帧写进 trace。"""
        from hiro.vision.pages import classify_page

        try:
            hit = classify_page(img)
        except Exception:
            return
        if not hit or hit[0] != "HIF_FINALS_RANKING" or hit[1].get("kind") not in ("round_result", "final"):
            return
        f = hit[1]
        key = (f.get("kind"), f.get("finals_round"), f.get("score"), f.get("round_score"))
        if key in seen:
            return
        seen.add(key)
        obs = self.s.observe(scene="HIF_FINALS_RANKING", img=img, fields=f, save_frame=True)
        self.s.record(obs)
        self.rec.log(
            "finals_round_result",
            image=img,
            exam=label,
            page_kind=f.get("kind"),
            **{k: f.get(k) for k in ("finals_round", "rank", "score", "round_score", "entries")},
        )
        logger.info("本战轮次结果（%s）：第 %s 轮，我方第 %s 名，总分 %s，本轮得分 %s；全员 %s", f.get("kind"), f.get("finals_round"), f.get("rank"),
                    f.get("score"), f.get("round_score"), [(e.get("rank"), e.get("name"), e.get("score"), e.get("round_score")) for e in f.get("entries") or []])  # fmt: skip

    def on_exam_entered(self, ctx: Any):
        label, self.exam_resume_label = self.exam_resume_label or self._battle_label(ctx), None
        self._last_final_page = None  # 新的一场 / 再挑戦重开：上一张结算页的决定不算数
        self.rec.log("exam_enter", image=device.screenshot(), exam=label)
        self.s.state.exam_session.label = label

        def ended(img) -> bool:
            # 先看「次へ」按钮模板（约 60ms），有了才 OCR 顶栏（约 1s）：考试中每轮都要判，第十六局本战每轮都先 OCR 了一次
            return (
                tpl("Common.ButtonNext").exists(img)
                and find_text(device.screenshot(), "残りターン", rect=box("InProduce.BoxExamTop")) is None
            )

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
                deciders=getattr(self, "deciders", None),
            )
        except HandBack:
            # 考试没打完就交回主循环（画面离开考试 / 执行层看门狗）：本场记忆已存成没打完，重进时读回、沿用场次
            self.exam_resume_label = self._fix_exam_label(label)
            raise
        label = self._fix_exam_label(label)
        try:
            self._finish_exam(label)
        except HandBack:
            self.exam_resume_label = label  # 收尾中途被打断：回到考试画面（再挑戦）时沿用场次，不再按入场 +1
            raise

    def _fix_exam_label(self, label: str) -> str:
        """考试里按审查日程面板改了场次（hiro.exec.schedule_probe.exam_from_panel）：计数跟着改，返回改后的场次；没改返回原样。
        改过一次后场次已等于面板值，再调不会重复改（交回后重进的那一场）。"""
        fixed = getattr(self.s.state.exam_session, "label", None) if self.s is not None else None
        if fixed and fixed != label and re.fullmatch(r"qualify-[1-3]", str(fixed)):
            if label.startswith("lesson-"):
                self.lesson_count -= 1
                type(self).lessons_done = self.lesson_count
            self.exam_count = int(fixed.rsplit("-", 1)[1])
            type(self).exams_done = self.exam_count
            label = fixed
        return label

    def _finish_exam(self, label: str) -> None:
        """考试打完后的收尾：记结算、按规则再挑戦、点「次へ」走出结果页（最多 EXAM_END_LOOP_TIMEOUT 秒）。"""
        self.rec.log("exam_end", image=device.screenshot(), exam=label)

        self._retry_interrupted = False
        if self._retry_if_failed(label):
            return  # 已点「再挑戦」：考试重开，主循环会再次进入 on_exam_entered
        if self._retry_interrupted:
            # N221：再挑戦被日切换 / 数据更新框打断：不进收尾循环在弹窗下点「次へ」，交回主循环（中断层回首页续跑，回到结果页再判断）
            return

        recorded_ranking = set()
        deadline = time.monotonic() + EXAM_END_LOOP_TIMEOUT
        for _ in Loop():
            if (
                time.monotonic() > deadline
            ):  # kotonebot Loop 不检查 timeout：main13 R1 后在日期切换弹窗下点「次へ」空转 5 分钟
                logger.warning("%s 考试收尾 %.0fs 还没走完，交回主循环重新判断", label, EXAM_END_LOOP_TIMEOUT)
                break
            before = device.screenshot()
            if label in ("r1", "r2") and not recorded_ranking:
                # 本战结果弹窗还没记到：入场动画中途的帧认不出，紧接着就点了「次へ」（Windows 第二局第三次再挑戦用完后
                # 结算没读到）。先等画面停稳再认，弹窗已记过就不再等
                settled = ops.wait_stable(timeout=EXAM_END_SETTLE).img
                if settled is not None:  # numpy 数组不能直接 or
                    before = settled
            self._record_round_result(
                before, label, recorded_ranking
            )  # 本战每轮结果弹窗：点「次へ」前存帧、记分（用户指示）
            if self._finals_retry(before, label):
                return  # 本战已点再挑戦：考试重开，主循环会再次进入 on_exam_entered
            if self._retry_interrupted:
                return  # N221：再挑戦被日切换打断：交回主循环（中断层回首页续跑）
            if btn := tpl("Common.ButtonNext").find(before):
                device.click(*btn.center)
            elif btn := tpl("InProduce.TextRechallengeEndProduce").find(before):
                if why := self._end_produce_blocked(label, before):
                    # 程序有意不再挑戦时是在等人决定，不是缺逻辑
                    tail = STOP_TAIL_WAIT if self._declined_why(label) else "已存帧，停止运行，需要补逻辑"
                    self._stop("HIF_EXAM_RESULT", why, tail=tail)
                device.click(*btn.center)
                self.rec.log("exam_failed", exam=label)
                self.s.note(f"{label} 未过线，游戏提示重挑战 / 结束培育")
            else:
                break
            ops.wait_change(before, roi=btn.rect.xywh, timeout=EXAM_END_SETTLE, use_signature=False)
            ops.wait_stable(timeout=EXAM_END_SETTLE)  # 转场中间帧找不到「次へ」会提前退出循环，等画面停稳再判断
