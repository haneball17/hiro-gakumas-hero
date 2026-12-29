"""TOPS（初星プロデューサー等級試験，Refine）端到端自动主循环：读取实际编成，按设定局数自动挑战。

桌面任务走 hiro run start tops --max-runs 1，使用独立任务目录。
独立运行可用 python -m hiro.runtime.tops_play --scratch-dir <目录>。

硬性红线护栏：
1. 所有点击经过 GuardedDevice（禁ジュエル / 購入 / 課金 / 有償 / 破棄 / リタイア）。
2. 遇到「TOPSデータの破棄」弹窗立即抛 ResumeBlocked 停机并写入 STATE.md，绝不点開始。
3. 仅读取玩家选好的编成，绝不点おまかせ / リセット。
4. 通关 Section 10（取得 1 級）后自动保存结算截图、最终账本与复盘记录并正常结束。
"""

from __future__ import annotations

import argparse
import contextlib
import datetime
import json
import logging
import math
import re
import time
from pathlib import Path
from typing import Any

from hiro import outcome, progress
from hiro.brain import tops_hooks
from hiro.brain.tops import (
    JUNK_CARD_NAMES,
    LEAP_GRAVE_ID,
    NON_EXILE_POISON_NAMES,
    PARK_TO_CUSTOM_ID,
    SETUP_ENHANCE_PRIORITY,
    SETUP_SECOND_CUSTOM_TARGETS,
    TopsRunState,
    card_swap_value,
    choose_card_to_delete,
    choose_card_to_enhance,
    choose_free_customize_targets,
    choose_setup_customize_card,
    has_core_recyclable_scorer,
    is_protected_fallback_scorer,
    parse_breakthrough,
    resolve_swap_names,
    score_breakthrough,
    score_drink,
    score_reward_pair,
    score_setup_shop_card,
    setup_next_custom_cost,
    should_confirm_card_swap,
    should_reroll_breakthrough,
    split_card_name,
    target_exam_hp,
)
from hiro.devices.base import DeviceError
from hiro.loop.errors import ResumeBlocked
from hiro.runtime.loop import DONE, STAY, Outcome
from hiro.search.tops import TopsDeciders, TopsExamAdvisor, TopsExamStateSource
from hiro.state import tops_routes
from hiro.vision.tops import (
    SETUP_CUSTOM_BTN,
    SETUP_DELETE_BTN,
    SETUP_ENHANCE_BTN,
    SETUP_HEAL_OPEN_BTN,
    SETUP_HEAL_POPUP_RECOVER,
    exam_ended,
    lesson_ended,
    read_breakthrough_slot_detail,
    read_card_swap_confirm,
    read_card_swap_grids,
    read_reward_slot_detail,
    tops_classify,
)

import cv2

logger = logging.getLogger("hiro.runtime.tops_play")

END = Outcome("end", "TOPS 目标达成或达到设定局数上限")
CONTEST_TAB = (496, 1177)
ACT_WAIT_S = 3.5
IDLE_STOP_S = 90.0


def _now(rt) -> float:
    clock = getattr(rt, "clock", None)
    value = clock() if callable(clock) else time.monotonic()
    return float(value) if isinstance(value, (int, float)) else time.monotonic()


def _ts() -> str:
    return datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")


class TopsPlay:
    """TOPS 全流程页面处理器（page -> handler(rt, frame, hit) -> Outcome）。"""

    def __init__(
        self,
        core,
        *,
        scratch_dir: Path,
        max_runs: int = 12,
        target_grade: int = 1,
        desktop: bool = False,
        resume_from: Path | None = None,
        allow_retry: bool = True,
        route: str | None = None,
    ):
        self.core = core
        self.desktop = desktop
        self.allow_retry = allow_retry
        self.route = route
        self._selected_idol: str | None = None
        self._formation: int | None = None
        self._prep_wait: dict[str, float] = {}
        self._started = False
        self._last_progress = None
        self.scratch_dir = scratch_dir
        self.runs_dir = scratch_dir / "runs"
        self.runs_dir.mkdir(parents=True, exist_ok=True)
        self.state_path = scratch_dir / "tops_live_state.json"
        self.max_runs = max(1, int(max_runs))
        self.target_grade = int(target_grade)
        self.runs_done = 0
        self._counted_final_run: int | None = None
        self.finished = False
        self.achieved_grade: int | None = None
        self._s10_passed = False

        if desktop and self.state_path.exists():
            raise ResumeBlocked("TOPS 开局需要独立的新任务目录，请从开局页重新发起")
        if resume_from is not None:
            self.state = TopsRunState.load(resume_from)
            if not tops_routes.can_resume(vars(self.state)):
                raise ResumeBlocked("中断记录不完整或已经结算")
            self._started = True
        elif self.state_path.is_file():
            self.state = TopsRunState.load(self.state_path)
            logger.info(
                "读取已有 TOPS 实时账本：Run %d S%d（%s）", self.state.run_no, self.state.section, self.state_path
            )
        else:
            existing_runs = [
                int(m.group(1)) for p in self.runs_dir.glob("run*.md") if (m := re.search(r"run(\d+)\.md$", p.name))
            ]
            base_run = max(existing_runs, default=0)
            self.state = TopsRunState(run_no=base_run)

        if self._started:
            self.route = next((name for name, plan in tops_routes.ROUTES.items() if plan == self.state.plan), None)
            if not self.route:
                raise ResumeBlocked("中断记录中的 TOPS 路线未知")
        self.next_run_no = self.state.run_no + 1
        if resume_from is not None:
            self._bind_state(self.state)
        else:
            self._reset_run()

    def take_over(self, device) -> None:
        """接管前只读两帧。导入可观察的状态，不从其他任务拼接牌组。"""
        available = tops_routes.configured()
        route = self.route or (available[0] if len(available) == 1 else None)
        if not route or route not in available:
            raise ResumeBlocked("请确认当前局的考试路线")
        first = tops_classify(device.screenshot())
        time.sleep(0.4)
        current = tops_classify(device.screenshot())
        pages = {"TOPS_REWARD", "TOPS_LESSON_SELECT", "TOPS_SETUP", "TOPS_BREAKTHROUGH"}
        keys = ("section", "hp", "max_hp", "p_points", "tickets", "bonus_pct")
        if (
            first.name != current.name
            or current.name not in pages
            or not first.fields
            or not current.fields
            or first.fields.get("heal_popup")
            or current.fields.get("heal_popup")
            or any(first.fields.get(k) != current.fields.get(k) for k in keys)
            or any(type(current.fields.get(k)) is not int for k in keys[:3])
        ):
            raise ResumeBlocked("请关闭弹窗，停在 TOPS 奖励、选课、商店或突破页后再接管")
        state = TopsRunState(
            run_no=self.next_run_no,
            section=current.fields["section"],
            plan=tops_routes.ROUTES[route],
            screen_only=True,
            in_lesson_phase=current.name in {"TOPS_REWARD", "TOPS_LESSON_SELECT"},
        )
        state.sync_header(current.fields)
        if not tops_routes.can_resume(vars(state)):
            raise ResumeBlocked("无法确认当前关卡或体力，请检查游戏画面")
        self.route = route
        self._bind_state(state)
        self._started = True
        self._append_run_log(f"S{state.section} 从 {current.name} 接管，按可见手牌出牌")

    def _reset_run(self) -> None:
        """每局独立的搜索器、交易状态和防重复标记。连续开局只保留任务级进度。"""
        self.exam_source = TopsExamStateSource(self.state)
        self.exam_source.state_save_path = self.state_path
        self.exam_advisor = TopsExamAdvisor(self.state, self.exam_source)
        self.tops_deciders = TopsDeciders(
            getattr(self.core, "deciders", None), run_state=self.state, exam_source=self.exam_source
        )

        self._acted: tuple[str, float] | None = None
        self._bt_rerolls = 0
        self._reward_rerolls = 0
        self._setup_section_entered: int | None = None
        self._setup_enhance_exhausted = False
        self._setup_enhance_scrolled = False
        self._pending_enhance_card: str | None = None
        self._enhance_price: int | None = None
        self._setup_custom_exhausted = False
        self._setup_scrolled = False
        self._setup_tried_cards: set[int] = set()
        self._setup_failed_second_custom: set[str] = set()
        self._setup_bought_drink = False
        self._pending_bought_drink_text: str | None = None
        self._setup_checked_cards = False
        self._pending_bought_card_text: str | None = None
        self._pending_change_out_card: str | None = None
        self._change_scroll_ts = -99.0
        self._setup_pending_delete = False
        self._pending_delete_card: str | None = None
        self._custom_load_wait = 0
        self._enhance_load_wait = 0
        self._pending_custom_card: str | None = None
        self._pending_customized = False
        self._swap_skipped_section: int | None = None
        self._swapped_same_base: set[str] = set()
        self._pending_swap_pair: tuple[str, str, bool] | None = None
        self._pending_exam_retry = False
        self._pending_lesson_retry = False
        self._last_logged_exam: tuple[int, int, int | None] | None = None
        self._swap_entry_section = 0
        self._swap_advanced_from = 0
        self._setup_delete_tried_sec = 0
        self._unexpected_change_section = 0
        self._lesson_retry_guard_until = 0.0
        self._setup_settle_until = 0.0
        self._heal_balance_deadline = 0.0
        self._free_cust_page_phase = 0
        self._custom_menu_tries = 0
        self._s10_passed = bool(self.state.section_log.get("10", {}).get("passed"))

    def _bind_state(self, new_state: TopsRunState) -> None:
        if self.core is not None:
            from hiro.brain.state import profile_for

            profile = profile_for(new_state.idol_id)
            self.core.profile = self.core.brain.profile = self.core.deciders.profile = profile
            self.core.s.state.produce = dict(
                self.core.s.state.produce or {},
                mode="tops",
                max_stamina=new_state.max_hp,
                idol_card_id=new_state.idol_id,
            )
        self.state = new_state
        self._reset_run()
        self.state.save(self.state_path)

    def _just_acted(self, rt, page: str, wait_s: float = ACT_WAIT_S) -> bool:
        return self._acted is not None and self._acted[0] == page and _now(rt) - self._acted[1] < wait_s

    def _mark_acted(self, rt, page: str) -> None:
        self._acted = (page, _now(rt))

    # ---------------------------------------------------------------- 持久化日志（runs/runN.md & STATE.md）
    def _run_md_path(self) -> Path:
        return self.runs_dir / f"run{self.state.run_no}.md"

    def _append_run_log(self, line: str) -> None:
        p = self._run_md_path()
        if not p.is_file():
            header = (
                f"# Run {self.state.run_no} 实战记录（初星助手 `tops_play` 自动执行）\n\n"
                f"- 偶像卡：{self.state.idol_id}，回忆编成 {self.state.formation_no}\n"
                f"- 开始时间：{_ts()}\n\n"
            )
            p.write_text(header, encoding="utf-8")
        with p.open("a", encoding="utf-8") as fp:
            fp.write(f"- [{_ts()}] {line}\n")

    def _sync_state_md(self, status_note: str) -> None:
        """把当前 Run 关键进度写入 scratch_dir/STATE_AUTO.md 并更新 STATE.md 尾部自动状态块。"""
        st = self.state
        if st.screen_only:
            status_note += "（画面接管，仅记录接管后识别到的信息，牌组和加成可能不全）"
        summary = (
            f"## 初星助手 `tops_play` 自动推进实时状态（{_ts()}）\n\n"
            f"- 当前局：**Run {st.run_no}** / **Section {st.section}**\n"
            f"- 最新事件：{status_note}\n"
            f"- スコアボーナス：`Vo {st.bonus_pct[0]:.1f}% / Da {st.bonus_pct[1]:.1f}% / Vi {st.bonus_pct[2]:.1f}%`\n"
            f"- 体力：`{st.hp}/{st.max_hp}` | Pポイント：`{st.p_points}` | 再抽選チケット：`{st.tickets}`\n"
            f"- 突破路线：`{', '.join(st.breakthroughs) or '（尚未突破）'}`\n"
            f"- 持有 P 道具：`{', '.join(st.item_names)}`\n"
            f"- 当前牌组（{len(st.deck)} 张）："
            + "、".join(
                f"{c.get('name')}{'+' * int(c.get('upgrade', 0))}"
                + (
                    f"[{','.join(x['id'].rsplit('-', 1)[-1] for x in c.get('customizations') or [])}]"
                    if c.get("customizations")
                    else ""
                )
                for c in st.deck
            )
            + "\n"
        )
        (self.scratch_dir / "STATE_AUTO.md").write_text(summary, encoding="utf-8")
        state_md = self.scratch_dir / "STATE.md"
        marker = "\n<!-- TOPS_PLAY_LIVE_STATE -->\n"
        if state_md.is_file():
            orig = state_md.read_text(encoding="utf-8")
            base = orig.split(marker, 1)[0]
            state_md.write_text(f"{base}{marker}{summary}", encoding="utf-8")

    # ---------------------------------------------------------------- 入口与编成页
    def on_home(self, rt, f, hit):
        if self.finished:
            return END
        if self._just_acted(rt, "home"):
            return STAY
        logger.info("TOPS：首页 → 点「コンテスト」%s", CONTEST_TAB)
        rt.device.tap(*CONTEST_TAB)
        self._mark_acted(rt, "home")
        return DONE

    def on_contest(self, rt, f, hit):
        if self.finished:
            return END
        if self._just_acted(rt, "TOPS_CONTEST"):
            return STAY
        pos = hit.fields.get("tops_pos") or (467, 703)
        logger.info("TOPS：コンテスト页 → 点「TOPS」%s", pos)
        rt.device.tap(*pos)
        self._mark_acted(rt, "TOPS_CONTEST")
        return DONE

    def on_data_discard(self, rt, f, hit):
        shot = self.runs_dir / f"blocked_data_discard_{int(time.time())}.png"
        if getattr(f, "img", None) is not None:
            cv2.imwrite(str(shot), f.img)
        self._sync_state_md(f"触发硬红线：检测到「TOPSデータの破棄」弹窗（截图 {shot}），已立即停机未点開始")
        raise ResumeBlocked("遇到「TOPSデータの破棄」弹窗：按硬红线绝不丢弃他端存档，已停机保护现场")

    def on_resume(self, rt, f, hit):
        if self.desktop and not self._started:
            raise ResumeBlocked("已有 TOPS 对局，请选「继续上局」或在奖励、选课、商店或突破页选「接管当前局」")
        if self._just_acted(rt, "TOPS_RESUME"):
            return STAY
        pos = hit.fields.get("resume")
        if not pos:
            return STAY
        logger.info("TOPS：中断データ再開 → 点「再開する」%s", pos)
        rt.device.tap(*pos)
        self._mark_acted(rt, "TOPS_RESUME")
        return DONE

    def on_tops_top(self, rt, f, hit):
        if self.finished:
            return END
        # 首次加载要下载编成数据，按钮在加载时仍然可见。
        if self._just_acted(rt, "TOPS_TOP", 15.0):
            return STAY
        routes = hit.fields.get("routes")
        if not routes:
            return STAY
        available = [name for name in tops_routes.configured() if name in routes]
        if not self.route:
            if len(available) > 1:
                raise ResumeBlocked("检测到多条 TOPS 路线，请在开局页选择路线")
            self.route = available[0] if available else None
        if not self.route or self.route not in available:
            raise ResumeBlocked("没有匹配的 TOPS 路线，请核对游戏入口和考试配置")
        pos = routes[self.route]
        logger.info("TOPS 选择 %s 路线，入口 %s", self.route, pos)
        rt.device.tap(*pos)
        self._mark_acted(rt, "TOPS_TOP")
        return DONE

    def _loading_prep(self, rt, page: str) -> bool:
        # 过场可先读出偶像和体力，按钮要晚几帧才出现。等待期间不点击或滚动。
        now = _now(rt)
        return now - self._prep_wait.setdefault(page, now) < 4.0

    def on_prep_1(self, rt, f, hit):
        if hit.fields.get("empty_main"):
            if self._loading_prep(rt, "TOPS_PREP_1"):
                return STAY
            raise ResumeBlocked("尚未选择主回忆，请在游戏里选好主回忆和回忆编成，再从首页开始 TOPS")
        if self._just_acted(rt, "TOPS_PREP_1"):
            return STAY
        if not hit.fields.get("idol_id") or not hit.fields.get("next_pos"):
            return STAY
        plan = tops_routes.idol_plan(hit.fields["idol_id"])
        if not plan or (self.route and tops_routes.ROUTES[self.route] != plan):
            raise ResumeBlocked("偶像与挑战路线不匹配，请检查游戏中的选择")
        if not self.route:
            self.route = next((name for name in tops_routes.configured() if tops_routes.ROUTES[name] == plan), None)
            if not self.route:
                raise ResumeBlocked("没有该偶像对应的 TOPS 考试配置")
        self._prep_wait.clear()
        self._selected_idol = hit.fields["idol_id"]
        self._formation = None
        rt.device.tap(*hit.fields["next_pos"])
        self._mark_acted(rt, "TOPS_PREP_1")
        return DONE

    def on_prep_2(self, rt, f, hit):
        if self._just_acted(rt, "TOPS_PREP_2"):
            return STAY
        fno = hit.fields.get("formation_no")
        if not fno or not hit.fields.get("next_pos") or not hit.fields.get("idol_id"):
            if self._selected_idol and self._loading_prep(rt, "TOPS_PREP_2"):
                return STAY
            raise ResumeBlocked("未能读清回忆编成或偶像卡，请在游戏里检查后重新开始")
        if self._selected_idol != hit.fields["idol_id"]:
            raise ResumeBlocked("偶像卡与选择页不一致，请返回首页重新开始")
        self._formation = fno
        rt.device.tap(*hit.fields["next_pos"])
        self._mark_acted(rt, "TOPS_PREP_2")
        return DONE

    def _read_initial(self, rt, img, fields) -> TopsRunState:
        from hiro.bench_bridge import tops
        from hiro.vision.tops_opening import UnreadableOpening, read_opening

        if not self._selected_idol or not self._formation or self._selected_idol != fields.get("idol_id"):
            raise ResumeBlocked("无法核对本局偶像和编成，请返回首页重新开始")
        bonus = fields.get("bonus_pct")
        hp = fields.get("max_hp")
        if not hp or not bonus or len(bonus) != 3 or not fields.get("start_pos"):
            raise ResumeBlocked("开局确认页未读清体力、三项倍率或挑战按钮，请检查游戏画面")
        # 仅滚动上方初始牌组，不触碰追加奖励、编成详情或挑战按钮。
        if not self.route:
            raise ResumeBlocked("无法确认挑战路线")
        plan = tops_routes.ROUTES[self.route]
        minimum = int(tops.master().setting(plan)["minInitialProduceCardCount"])
        rt.device.swipe(544, 600, 544, 420, duration=0.42)
        rt.sleep(0.65)
        bottom = rt.device.screenshot()
        after = tops_classify(bottom)
        if (
            after.name != "TOPS_PREP_3"
            or not after.fields
            or any(fields.get(k) != after.fields.get(k) for k in ("idol_id", "bonus_pct", "max_hp"))
            or not after.fields.get("start_pos")
        ):
            raise ResumeBlocked("读取初始牌组时画面已变化，已停止开局")
        try:
            cards, items = read_opening(img, bottom, minimum)
        except UnreadableOpening as exc:
            raise ResumeBlocked(str(exc)) from exc
        return TopsRunState(
            run_no=self.next_run_no,
            plan=plan,
            section=1,
            bonus_pct=list(bonus),
            hp=hp,
            max_hp=hp,
            idol_id=self._selected_idol,
            formation_no=self._formation,
            deck=cards,
            items=[key for key, _ in items],
            item_names=[name for _, name in items],
        )

    def on_prep_3(self, rt, f, hit):
        if self.state.section > 1 and self.state_path.is_file():
            raise ResumeBlocked("上一局尚未结束，不覆盖已有进度")
        if self._just_acted(rt, "TOPS_PREP_3"):
            return STAY
        if self._started:
            raise ResumeBlocked("已点过挑战，未确认进入对局，请检查游戏画面")
        if (
            self._selected_idol
            and self._formation
            and not all(hit.fields.get(k) for k in ("start_pos", "idol_id", "bonus_pct", "max_hp"))
            and self._loading_prep(rt, "TOPS_PREP_3")
        ):
            return STAY
        fresh = self._read_initial(rt, getattr(f, "img", None), hit.fields)
        # 首次建图库可能耗时数秒。只点复核后的按钮，避免点击期间出现的其他弹窗。
        current = tops_classify(rt.device.screenshot())
        if (
            current.name != "TOPS_PREP_3"
            or not current.fields
            or not current.fields.get("start_pos")
            or any(current.fields.get(key) != hit.fields.get(key) for key in ("idol_id", "bonus_pct", "max_hp"))
        ):
            raise ResumeBlocked("挑战前画面发生变化，未开始新局")
        self._bind_state(fresh)
        self._started = True
        self._append_run_log(
            f"新局开战：Run {fresh.run_no}（Vo {fresh.bonus_pct[0]:.1f}% / Da {fresh.bonus_pct[1]:.1f}% / Vi {fresh.bonus_pct[2]:.1f}%，HP {fresh.hp}/{fresh.max_hp}）"
        )
        self._sync_state_md(f"开启 Run {fresh.run_no}（回忆编成 {fresh.formation_no}）")
        rt.device.tap(*current.fields["start_pos"])
        self._mark_acted(rt, "TOPS_PREP_3")
        return DONE

    # ---------------------------------------------------------------- 報酬受取 & 再抽選
    def on_reroll_confirm(self, rt, f, hit):
        if self._just_acted(rt, "TOPS_REROLL_CONFIRM", 1.5):
            return STAY
        if hit.fields.get("dont_show"):
            rt.device.tap(*hit.fields["dont_show"])
            rt.sleep(0.3)
        rt.device.tap(*(hit.fields.get("confirm") or (522, 1159)))
        self._mark_acted(rt, "TOPS_REROLL_CONFIRM")
        return DONE

    def _hook_page_changed(self, rt, hit, page: str) -> bool:
        # 外部策略可能在等模型或超时。切页后不使用旧的候选下标，连回退操作也等下一帧。
        if not tops_hooks.enabled(page, self.state):
            return False
        fresh = tops_classify(rt.device.screenshot())
        keys = ("section", "p_points", "tickets", "heal_popup", "remaining_cards", "enhance_price")
        return fresh.name != page or any(hit.fields.get(k) != (fresh.fields or {}).get(k) for k in keys)

    def on_reward(self, rt, f, hit):
        self.state.sync_header(hit.fields)
        slots = hit.fields["slots"]
        rerolls = hit.fields["rerolls"]
        details: list[dict[str, Any]] = []
        scores: list[float] = []
        # 切换进入第 2/3 轮報酬受取时先等动画稳定，防止槽位[0]详情尚未渲染完读出空串（0分）！
        rt.sleep(0.35)
        for idx, pos in enumerate(slots):
            rt.device.tap(*pos)
            rt.sleep(0.48)
            det = read_reward_slot_detail(rt.device.screenshot())
            for _retry in range(2):
                if det["raw"].strip():
                    break
                # 若槽位本已处于选中或面板刚淡入未刷出字，先切邻格再点回重读
                alt_pos = slots[(idx + 1) % len(slots)]
                rt.device.tap(*alt_pos)
                rt.sleep(0.25)
                rt.device.tap(*pos)
                rt.sleep(0.55)
                det = read_reward_slot_detail(rt.device.screenshot())
            sc = score_reward_pair(det, self.state)
            details.append(det)
            scores.append(sc)
            logger.info("TOPS S%d 報酬受取[%d]：%.0f 分 ← %s", self.state.section, idx, sc, det["raw"][:80])

        # 智能用券搜核心奖励（防攒 25~30 券死在 S4~S6）：
        # - 第 3 轮双 P 道具（两项均为 P 道具）：普通双金银道具即有 ~580 分，但若 S3+ 券足（≥14 张）且尚缺核心紫道具（TOPS辞典紫 / 月替りカレンダー紫 / 絵馬紫，命中时总分 ≥705），积极重抽最高 5 次（留足 12 券给突破）！
        # - 第 1/2 轮技能卡+饮料：若 S3+ 券极充裕（≥17 张）且尚缺可循环主炮『アドリブ』，把重抽线抬至 425 分（搜アドリブ / 高优卡+SSRラテ），最多重抽 3 次（留足 14 券）！
        from hiro.brain.tops import _is_master_pitem

        pitem_hits = sum(
            1
            for det in details
            for it in (det.get("items") or [])
            if _is_master_pitem((it.get("name") or "").strip()) is not None
        )
        is_pitem_round = pitem_hits >= 3
        lack_top_purple = not (
            self.state.has_item("TOPS辞典（紫）")
            and self.state.has_item("月替りカレンダー（紫）")
            and self.state.has_item("絵馬（紫）")
        )
        if is_pitem_round and self.state.section >= 3 and self.state.tickets > 12 and lack_top_purple:
            reroll_thresh = 705.0
            max_rw_rerolls = 5
            can_spend_ticket = True
        elif (
            not is_pitem_round
            and self.state.section >= 3
            and self.state.tickets > 15
            and not has_core_recyclable_scorer(self.state)
        ):
            reroll_thresh = 425.0
            max_rw_rerolls = 3
            can_spend_ticket = True
        else:
            reroll_thresh = 220.0 if self.state.tickets >= 16 else 165.0
            max_rw_rerolls = 2
            can_spend_ticket = self.state.tickets >= 6 or (self.state.section == 1 and self.state.tickets >= 1)

        picked = tops_hooks.pick_reward(self.state, details, scores)
        if self._hook_page_changed(rt, hit, "TOPS_REWARD"):
            return STAY
        if (
            picked is None
            and can_spend_ticket
            and max(scores) < reroll_thresh
            and self._reward_rerolls < max_rw_rerolls
            and rerolls
        ):
            worst = min(range(len(scores)), key=lambda i: scores[i])
            logger.info(
                "TOPS S%d 報酬受取(%s)搜核心重抽（最高 %.0f < %.0f，券 %d，第 %d/%d 次）→ 重抽槽位 %d",
                self.state.section,
                "P道具轮" if is_pitem_round else "卡+药轮",
                max(scores),
                reroll_thresh,
                self.state.tickets,
                self._reward_rerolls + 1,
                max_rw_rerolls,
                worst,
            )
            self._reward_rerolls += 1
            self.state.tickets = max(0, self.state.tickets - 1)
            rt.device.tap(*rerolls[worst])
            rt.sleep(0.6)
            return DONE

        self._reward_rerolls = 0
        best_idx = picked if picked is not None else max(range(len(scores)), key=lambda i: scores[i])
        chosen = details[best_idx]
        rt.device.tap(*slots[best_idx])
        rt.sleep(0.35)
        rt.device.tap(*hit.fields["accept"])

        # 记账：按主数据自动区分 P 道具 / 饮料 / 技能卡写入 TopsRunState
        picked_names: list[str] = []
        for it in chosen.get("items") or []:
            nm = (it.get("name") or "").strip()
            if not nm:
                continue
            picked_names.append(nm)
            self.state.add_reward_by_name(nm, desc=it.get("desc") or "")
        self.state.save(self.state_path)
        self._append_run_log(
            f"S{self.state.section} 報酬受取：选槽位 {best_idx + 1}（{' + '.join(picked_names) or chosen['raw'][:45]}）"
        )
        rt.sleep(0.6)
        return DONE

    # ---------------------------------------------------------------- レッスン
    def on_lesson_select(self, rt, f, hit):
        if self._just_acted(rt, "TOPS_LESSON_SELECT"):
            return STAY
        self.state.in_lesson_phase = True
        self.state.sync_header(hit.fields)
        attrs = [a for a in ("Vo", "Da", "Vi") if hit.fields.get(a.lower() + "_pos")]
        choice = tops_hooks.choose("TOPS_LESSON_SELECT", self.state, [{"keys": [a], "attr": a} for a in attrs])
        if self._hook_page_changed(rt, hit, "TOPS_LESSON_SELECT"):
            return STAY
        attr = attrs[choice] if choice is not None else "Vo"
        pos = hit.fields.get(attr.lower() + "_pos")
        if not pos:
            return STAY
        self.state.lesson_attr = attr
        self.state.save(self.state_path)
        self._sync_state_md(f"进入 S{self.state.section} {attr} レッスン")
        if not hit.fields.get(attr.lower() + "_select_btn"):
            rt.device.tap(*pos)
            rt.sleep(0.45)
        rt.device.tap(*pos)
        self._mark_acted(rt, "TOPS_LESSON_SELECT")
        return DONE

    def on_lesson(self, rt, f, hit):
        from hiro.devices.active import device
        from hiro.exec.exam import run_exam

        if not getattr(self, "_pending_lesson_retry", False):
            self._lesson_entry_hp = int(self.state.hp)
        else:
            if getattr(self, "_lesson_entry_hp", None) is not None:
                self.state.hp = int(self._lesson_entry_hp)
                self.state.save(self.state_path)
            self._pending_lesson_retry = False
        label = f"tops-s{self.state.section}-lesson"
        self.core.rec.log("exam_enter", image=device.screenshot(), exam=label)
        self.core.s.state.exam_session.label = label
        run_exam(
            self.core.brain,
            label,
            self.core.rec,
            lesson_ended,
            session=self.core.s,
            source=self.exam_source,
            advisor=self.exam_advisor,
            deciders=self.tops_deciders,
        )
        self.core.rec.log("exam_end", image=device.screenshot(), exam=label)
        return DONE

    def on_lesson_result(self, rt, f, hit):
        if self._just_acted(rt, "TOPS_LESSON_RESULT"):
            return STAY
        # 点完再挑戦チケット確認后的 6s 淡出过渡帧仍可能看到底层结算页，严禁误落入下方完成分支把 in_lesson_phase 改回 False！
        if _now(rt) < getattr(self, "_lesson_retry_guard_until", 0.0):
            return STAY
        perfect = bool(hit.fields.get("perfect"))
        cleared = bool(hit.fields.get("cleared"))
        retry_left = int(hit.fields.get("retry_left") or 0)
        if (
            self.allow_retry
            and not cleared
            and retry_left > 0
            and self.state.lesson_retry_left > 0
            and self.state.section >= 2
        ):
            logger.warning("TOPS S%d レッスン未 CLEAR 且有免费再挑戦 → 点「再挑戦」", self.state.section)
            self.state.lesson_retry_left = 0
            if getattr(self, "_lesson_entry_hp", None) is not None:
                self.state.hp = int(self._lesson_entry_hp)
            self.state.in_lesson_phase = True
            self.state.save(self.state_path)
            self._pending_lesson_retry = True
            self._lesson_retry_guard_until = _now(rt) + 10.0
            self._append_run_log(f"S{self.state.section} レッスン未 CLEAR → 使用免费再挑戦")
            rt.device.tap(*(hit.fields.get("retry_pos") or (128, 1132)))
            self._mark_acted(rt, "TOPS_LESSON_RESULT")
            return DONE

        self.state.apply_lesson_result(cleared=cleared, perfect=perfect)
        self.state.save(self.state_path)
        verdict = "PERFECT" if perfect else ("CLEAR" if cleared else "MISS")
        self._append_run_log(
            f"S{self.state.section} {self.state.lesson_attr} レッスン结束：**{verdict}**（出课 HP {self.state.hp}/{self.state.max_hp}）"
        )
        rt.device.tap(*(hit.fields.get("next_pos") or (379, 1133)))
        self._mark_acted(rt, "TOPS_LESSON_RESULT")
        return DONE

    # ---------------------------------------------------------------- セットアップ（100P+ 商店）
    @staticmethod
    def _verified_exchange_button(hit, expected: int, price: int):
        fields = hit.fields or {}
        if hit.name != "TOPS_SETUP" or fields.get("p_points") != expected or not 0 < price <= expected:
            return None
        return fields.get("exchange_btn")

    @staticmethod
    def _plain_leap_index(img, cards):
        # Run32 36598：绿色为回忆，额外蓝色徽章才是本局定制。两张必须同时可见。
        pair = [
            (i, c) for i, c in enumerate(cards) if c.get("name") == "飛躍" and c.get("card_id") == "p_card-01-act-2_033"
        ]
        if len(pair) != 2:
            return None
        plain = marked = None
        for i, c in pair:
            if c.get("dimmed") or c.get("customized") is not True:
                return None
            x, y, w, h = c["rect"]
            if w != 118 or h != 118:
                return None
            patch = img[y + 73 : y + 98, x + 34 : x + 84]
            if patch.shape[:2] != (25, 50):
                return None
            hue, sat, val = cv2.split(cv2.cvtColor(patch, cv2.COLOR_BGR2HSV))
            vivid = (sat >= 120) & (val >= 100)
            green = vivid & (hue >= 45) & (hue <= 85)
            blue = vivid & (hue >= 100) & (hue <= 130)
            if green[:, 13:37].sum() >= 260 and blue.sum() < 25 and green[:, :10].sum() < 25:
                plain = i
            elif green[:, :24].sum() >= 260 and blue[:, 25:].sum() >= 260:
                marked = i
        return plain if marked is not None else None

    def _plain_loop_leap(self):
        copies = [c for c in self.state.deck if c.get("name") == "飛躍"]
        if len(copies) != 2 or not all(
            c.get("upgrade") == 2 and LEAP_GRAVE_ID in (c.get("reward_memory_ids") or []) for c in copies
        ):
            return None
        plain = [c for c in copies if not c.get("customizations")]
        if len(plain) == 1 and any(
            str(x.get("id", "")).endswith("-001") for c in copies for x in c.get("customizations") or []
        ):
            return plain[0]
        return None

    def _budget_removal_target(self, points: int) -> str | None:
        if self.state.section >= 5 and points >= 100 and self._plain_loop_leap() is not None:
            return "飛躍"
        # Run30 S6：120P 时移除势头卡比补第二瓶榛果多过线51/128。
        if (
            self.state.section >= 5
            and 100 <= points < 150
            and self.state.drinks
            and any(
                c.get("name") == "勢い任せ"
                and not c.get("customizations")
                and not c.get("reward_memory_ids")
                and not c.get("upgrade")
                for c in self.state.deck
            )
        ):
            return "勢い任せ"
        return None

    def on_setup(self, rt, f, hit):
        # 定制或回血确认后淡出的底图仍显示扣点前余额。等页面稳定再同步，避免重复进入菜单。
        if self._just_acted(rt, "TOPS_SETUP_CUSTOMIZE_CONFIRM", 2.0) or _now(rt) < getattr(
            self, "_setup_settle_until", 0.0
        ):
            return STAY
        if _now(rt) < getattr(self, "_heal_balance_deadline", 0.0):
            balance = hit.fields.get("p_points")
            if balance is None or balance > self.state.p_points:
                return STAY
        self._heal_balance_deadline = 0.0
        self.state.sync_header(hit.fields)
        if self.state.in_lesson_phase:
            self.state.in_lesson_phase = False
            self.state.save(self.state_path)
        if self._setup_section_entered != self.state.section:
            self._setup_section_entered = self.state.section
            self._setup_enhance_exhausted = False
            self._setup_enhance_scrolled = False
            self._pending_enhance_card = None
            self._setup_custom_exhausted = False
            self._setup_scrolled = False
            self._setup_tried_cards.clear()
            self._setup_failed_second_custom.clear()
            self._setup_bought_drink = False
            self._pending_bought_drink_text = None
            self._setup_checked_cards = False
            self._pending_bought_card_text = None
            self._pending_change_out_card = None
            self._setup_pending_delete = False
            self._budget_target = None
            self._pending_delete_card = None

        if self._pending_bought_card_text:
            price = int(self._pending_bought_card_text.partition(":")[0])
            if (
                not self._pending_change_out_card
                or hit.fields.get("p_points") != getattr(self, "_shop_balance_before", -1) - price
            ):
                logger.warning("商店换卡未确认扣点，不写入卡组账本")
                self._pending_bought_card_text = None
                self._pending_change_out_card = None

        if (out_card := getattr(self, "_pending_change_out_card", None)) and self._pending_bought_card_text:
            pr_str, _, card_nm = self._pending_bought_card_text.partition(":")
            self.state.remove_card_by_name(out_card)
            if card_nm:
                self.state.add_card_by_name(card_nm)
                self._append_run_log(f"S{self.state.section} 商店换卡：**`{out_card}` → `{card_nm}`** (-{pr_str}P)")
                self._setup_enhance_exhausted = False
                self._setup_enhance_scrolled = False
                self._setup_custom_exhausted = False
                self._setup_scrolled = False
                self._setup_tried_cards.clear()
            self.state.save(self.state_path)
            self._pending_bought_card_text = None
            self._pending_change_out_card = None

        hp, max_hp, p = self.state.hp, self.state.max_hp, self.state.p_points
        need_hp = target_exam_hp(max_hp)
        enhance_names = {nm for nm, _ in SETUP_ENHANCE_PRIORITY}
        has_unup_core = any(int(c.get("upgrade") or 0) == 0 and c.get("name") in enhance_names for c in self.state.deck)

        # 1. 铁律第一优先级：体力补到 ≥80%（27/33，留+3缓冲至30/33）激活『あなたがくれた夢+』使用数+1！
        if hp < need_hp and p >= 5:
            if hit.fields.get("heal_popup"):
                logger.info(
                    "TOPS S%d セットアップ：体力 %d/%d < %d → 点「回復」", self.state.section, hp, max_hp, need_hp
                )
                rt.device.tap(*SETUP_HEAL_POPUP_RECOVER)
            else:
                logger.info(
                    "TOPS S%d セットアップ：体力 %d/%d < %d → 打开「増加/回復」",
                    self.state.section,
                    hp,
                    max_hp,
                    need_hp,
                )
                rt.device.tap(*SETUP_HEAL_OPEN_BTN)
            rt.sleep(0.5)
            return DONE

        if self.state.screen_only:
            return self._exit_setup(rt, hit)
        # 恢复优先。插件只能收窄后续消费范围，不能改变价格、余额或确认步骤。
        policies = ("default", "recover", "enhance", "customize")
        choice = tops_hooks.choose("TOPS_SETUP", self.state, [{"keys": [k], "policy": k} for k in policies])
        if self._hook_page_changed(rt, hit, "TOPS_SETUP"):
            return STAY
        policy = policies[choice] if choice is not None else "default"
        if policy == "recover":
            return self._exit_setup(rt, hit)

        # 1.5. 核心狙击：尚未持有 11/11 必带终局循环打分卡『アドリブ』（或余 P 充裕 >=115P 补 T0 除外展开卡）时，优先扫描货架 4 张技能卡！
        card_prices = hit.fields.get("card_prices") or []
        need_adlib = not self.state.has_card("アドリブ")
        if (
            policy == "default"
            and card_prices
            and not self._setup_checked_cards
            and ((need_adlib and p >= 40) or p >= 115)
        ):
            self._setup_checked_cards = True
            from hiro.vision.ocr import screen_texts

            best_cd: tuple[float, int, tuple[int, int], str] | None = None
            for pr, pos in card_prices:
                if pr > p:
                    continue
                rt.device.tap(*pos)
                rt.sleep(0.32)
                shot_c = rt.device.screenshot()
                pv_txt = " ".join(t.text.strip() for t in screen_texts(shot_c, (35, 165, 650, 325)))
                sc, card_nm = score_setup_shop_card(pv_txt, self.state)
                logger.info(
                    "TOPS S%d セットアップ技能卡探测 %s (%dP)：%.0f 分 (%s) ← %s",
                    self.state.section,
                    pos,
                    pr,
                    sc,
                    card_nm,
                    pv_txt[:55],
                )
                min_card_sc = 400.0 if (p - pr < 50) else 280.0
                if sc >= min_card_sc and card_nm and (best_cd is None or sc > best_cd[0]):
                    best_cd = (sc, pr, pos, card_nm)
            if best_cd is not None:
                sc, pr, pos, card_nm = best_cd
                rt.device.tap(*pos)
                rt.sleep(0.30)
                cur_hit = tops_classify(rt.device.screenshot())
                ex_btn = self._verified_exchange_button(cur_hit, p, pr)
                if not ex_btn:
                    logger.warning("兑换前准备页或余额变化，放弃本次兑换并重读")
                    return STAY
                self._shop_balance_before = p
                self._pending_bought_card_text = f"{pr}:{card_nm}"
                logger.info(
                    "TOPS S%d セットアップ：购入核心技能卡『%s』(%.0f 分, %dP) → 点「交換する」",
                    self.state.section,
                    card_nm,
                    sc,
                    pr,
                )
                rt.device.tap(*ex_btn)
                rt.sleep(0.5)
                return DONE

        # 强化费随局内进度变化，先留够一次 001 的费用。
        price = hit.fields.get("enhance_price")
        can_enhance = (
            price is not None
            and hit.fields.get("enhance_left") != 0
            and policy != "customize"
            and (has_unup_core or tops_hooks.enabled("TOPS_SETUP_ENHANCE", self.state))
            and not self._setup_enhance_exhausted
        )
        if price is not None and can_enhance and p >= price + 25:
            self._enhance_price = price
            logger.info("TOPS S%d 剩余 %dP，打开 %dP 强化并预留定制", self.state.section, p, price)
            rt.device.tap(*SETUP_ENHANCE_BTN)
            rt.sleep(0.6)
            return DONE

        # 2b. 第二优先级：25P 给已强化核心非 α 卡打 001（生成適応力α），或 75P 给アドリブ+打 007（回数+1）
        if policy != "enhance" and hit.fields.get("custom_left") != 0 and p >= 25 and not self._setup_custom_exhausted:
            logger.info(
                "TOPS S%d セットアップ：剩余 %dP、可定制 %s 枚 → 打开「カスタム」",
                self.state.section,
                p,
                hit.fields.get("custom_left"),
            )
            rt.device.tap(*SETUP_CUSTOM_BTN)
            rt.sleep(0.6)
            return DONE

        if price is not None and can_enhance and p >= price:
            self._enhance_price = price
            logger.info("TOPS S%d 定制后剩余 %dP，打开 %dP 强化", self.state.section, p, price)
            rt.device.tap(*SETUP_ENHANCE_BTN)
            rt.sleep(0.6)
            return DONE

        if policy != "default":
            return self._exit_setup(rt, hit)

        # 3. 第三优先级：100P 删不消失毒瘤卡（>=125P 即删）或普通废卡（>=150P）；严格排除受保底保护的唯一可循环打分载体！
        has_poison = any(
            c.get("name") in NON_EXILE_POISON_NAMES
            and not is_protected_fallback_scorer(str(c.get("name") or ""), self.state)
            and not c.get("customizations")
            for c in self.state.deck
        )
        has_junk = has_poison or any(
            c.get("name") in JUNK_CARD_NAMES
            and not is_protected_fallback_scorer(str(c.get("name") or ""), self.state)
            and not c.get("customizations")
            for c in self.state.deck
        )
        target = self._budget_removal_target(p) if not has_poison or p < 125 else None
        del_p_thresh = 100 if target else (125 if has_poison else 150)
        if (
            hit.fields.get("delete_left") != 0
            and p >= del_p_thresh
            and (has_junk or target is not None)
            and getattr(self, "_setup_delete_tried_sec", None) != self.state.section
        ):
            self._budget_target = target
            self._setup_delete_tried_sec = self.state.section
            self._setup_pending_delete = True
            logger.info("TOPS S%d セットアップ：剩余 %dP 充裕 → 100P 删不消失毒瘤/废卡", self.state.section, p)
            rt.device.tap(*SETUP_DELETE_BTN)
            rt.sleep(0.6)
            return DONE

        # 4. 第四优先级：饮料槽未满（<3 瓶）且余 P 充裕时购入货架上的高价值 SSR / α ラテ饮料
        drink_prices = hit.fields.get("drink_prices") or []
        reserve_p = 0 if self.state.section >= 9 else 25
        if len(self.state.drinks) < 3 and drink_prices and not self._setup_bought_drink:
            affordable = [(pr, pos) for pr, pos in drink_prices if pr <= p - reserve_p]
            self._setup_bought_drink = True  # 每节最多探测一次货架防循环
            if affordable:
                from hiro.vision.ocr import screen_texts

                best_dr: tuple[float, int, tuple[int, int], str] | None = None
                for pr, pos in affordable:
                    rt.device.tap(*pos)
                    rt.sleep(0.35)
                    shot_d = rt.device.screenshot()
                    pv_txt = " ".join(t.text.strip() for t in screen_texts(shot_d, (35, 175, 650, 315)))
                    sc = score_drink(pv_txt)
                    logger.info(
                        "TOPS S%d セットアップ饮料探测 %s (%dP)：%.0f 分 ← %s",
                        self.state.section,
                        pos,
                        pr,
                        sc,
                        pv_txt[:60],
                    )
                    min_drink_sc = 168.0 if len(self.state.drinks) <= 1 else 180.0
                    if sc >= min_drink_sc and (best_dr is None or sc > best_dr[0]):
                        best_dr = (sc, pr, pos, pv_txt)
                if best_dr is not None:
                    sc, pr, pos, pv_txt = best_dr
                    rt.device.tap(*pos)
                    rt.sleep(0.30)
                    cur_hit = tops_classify(rt.device.screenshot())
                    ex_btn = self._verified_exchange_button(cur_hit, p, pr)
                    if not ex_btn:
                        logger.warning("兑换前准备页或余额变化，放弃本次兑换并重读")
                        return STAY
                    self._pending_bought_drink_text = f"{pr}:{pv_txt}"
                    logger.info(
                        "TOPS S%d セットアップ：购入高分饮料 (%.0f 分, %dP) → 点「交換する」",
                        self.state.section,
                        sc,
                        pr,
                    )
                    rt.device.tap(*ex_btn)
                    rt.sleep(0.5)
                    return DONE

        return self._exit_setup(rt, hit)

    def on_setup_exit_confirm(self, rt, f, hit):
        pos = hit.fields.get("next_pos")
        if not pos or self._just_acted(rt, "TOPS_SETUP_EXIT_CONFIRM"):
            return STAY
        rt.device.tap(*pos)
        self._mark_acted(rt, "TOPS_SETUP_EXIT_CONFIRM")
        return DONE

    def _exit_setup(self, rt, hit):
        if not hit.fields.get("exit_btn") or hit.fields.get("heal_popup"):
            return STAY
        hp, max_hp, p = self.state.hp, self.state.max_hp, self.state.p_points
        self.state.in_lesson_phase = False
        self.state.save(self.state_path)
        self._append_run_log(f"S{self.state.section} セットアップ完成：进考 HP **{hp}/{max_hp}**，剩余 {p}P")
        self._sync_state_md(f"完成 S{self.state.section} セットアップ（HP {hp}/{max_hp}），准备試験")
        rt.device.tap(*hit.fields["exit_btn"])
        self._setup_settle_until = _now(rt) + 2.0
        rt.sleep(0.6)
        return DONE

    def on_setup_heal_confirm(self, rt, f, hit):
        hp = self.state.hp
        max_hp = hit.fields.get("target_max") or self.state.max_hp
        if not max_hp or (self.state.max_hp and max_hp != self.state.max_hp):
            return STAY
        cur_target = hit.fields.get("target_hp") or min(max_hp, hp + 2)
        p = self.state.p_points
        # 按当前偶像的体力上限计算，P 点宽裕时多留 2 点。
        want = min(max_hp, target_exam_hp(max_hp) + (2 if p >= 85 else 0))
        extra_clicks = max(0, math.ceil((want - cur_target) / 2))
        max_affordable_extra = max(0, (p // 5) - 1)
        clicks = min(extra_clicks, max_affordable_extra)
        for _ in range(clicks):
            rt.device.tap(*hit.fields["plus_btn"])
            rt.sleep(0.22)
        logger.info(
            "TOPS S%d 体力回復確認：当前目标 %d + %d 次(+2) → 点「回復する」", self.state.section, cur_target, clicks
        )
        rt.device.tap(*hit.fields["confirm"])
        self.state.hp = min(max_hp, cur_target + clicks * 2)
        self.state.p_points = max(0, p - (1 + clicks) * 5)
        # Run34 S3 39413：恢复后2秒体力已满，余额仍显示扣款前140P。
        self._setup_settle_until = _now(rt) + 2.0
        self._heal_balance_deadline = _now(rt) + 5.0
        logger.info(
            "TOPS S%d 恢复后预计 HP %d/%d、余额 %dP，等待页面稳定再同步",
            self.state.section,
            self.state.hp,
            max_hp,
            self.state.p_points,
        )
        self.state.save(self.state_path)
        rt.sleep(0.6)
        return DONE

    def on_setup_enhance(self, rt, f, hit):
        from hiro.vision import deck

        fields = hit.fields or {}
        rem_e = fields.get("remaining_cards")
        back_btn = fields.get("back") or (238, 1159)
        confirm_btn = fields.get("confirm") or (523, 1159)
        from hiro.vision.ocr import screen_texts
        from hiro.vision.tops import _enhance_price

        price = _enhance_price(screen_texts(f.img), grid=True)
        if rem_e == 0 or price is None or price != self._enhance_price or self.state.p_points < price:
            self._setup_enhance_exhausted = True
            rt.device.tap(*back_btn)
            rt.sleep(0.5)
            return DONE

        dlg = deck.read_card_dialog(f.img, deck.ENHANCE_GRID)
        if not (dlg.get("cards") or []):
            dlg = deck.read_card_dialog(f.img, deck.REMOVAL_GRID)
        cards = dlg.get("cards") or []
        if not cards and rem_e != 0 and self._enhance_load_wait < 3:
            self._enhance_load_wait += 1
            rt.sleep(0.45)
            return STAY
        self._enhance_load_wait = 0

        eligible: list[int] = []
        idx = choose_card_to_enhance(cards, self.state.deck, eligible=eligible)
        idx = tops_hooks.pick_card("TOPS_SETUP_ENHANCE", self.state, cards, eligible, idx)
        if self._hook_page_changed(rt, hit, "TOPS_SETUP_ENHANCE"):
            return STAY
        if idx is None or not (0 <= idx < len(cards)):
            if not self._setup_enhance_scrolled and len(cards) >= 6 and self.state.p_points >= price:
                logger.info("TOPS S%d 強化：首屏未见白板核心卡，上滑查看下半屏", self.state.section)
                self._setup_enhance_scrolled = True
                rt.device.swipe(360, 1020, 360, 700, duration=0.35)
                rt.sleep(0.55)
                return DONE
            self._setup_enhance_exhausted = True
            rt.device.tap(*back_btn)
            rt.sleep(0.5)
            return DONE

        chosen = cards[idx]
        self._pending_enhance_card = chosen.get("name") or chosen.get("card_id")
        logger.info(
            "TOPS S%d 強化：选中槽位 %d『%s』→ 点「強化」(%dP)",
            self.state.section,
            idx,
            self._pending_enhance_card,
            price,
        )
        rt.device.tap(*chosen["center"])
        rt.sleep(0.35)
        rt.device.tap(*confirm_btn)
        rt.sleep(0.5)
        return DONE

    def on_setup_customize(self, rt, f, hit):
        from hiro.vision import deck

        if hit.fields.get("remaining_cards") == 0 or self.state.p_points < 25:
            logger.info(
                "TOPS S%d カスタム：可定制あと %s 枚 / 剩余 %dP → 返回セットアップ",
                self.state.section,
                hit.fields.get("remaining_cards"),
                self.state.p_points,
            )
            self._setup_custom_exhausted = True
            rt.device.tap(*(hit.fields.get("back") or (240, 1159)))
            rt.sleep(0.5)
            return DONE

        dlg = deck.read_card_dialog(f.img, deck.REMOVAL_GRID)
        cards = dlg.get("cards") or []
        if not cards and hit.fields.get("remaining_cards") != 0 and self._custom_load_wait < 3:
            self._custom_load_wait += 1
            logger.debug("TOPS S%d カスタム：等待卡格贴图加载 (try=%d)", self.state.section, self._custom_load_wait)
            rt.sleep(0.45)
            return STAY
        self._custom_load_wait = 0
        eligible: list[int] = []
        idx = choose_setup_customize_card(
            cards,
            self._setup_tried_cards,
            p_points=self.state.p_points,
            deck_ledger=self.state.deck,
            allow_defer_for_scroll=not self._setup_scrolled,
            failed_second_custom_bases=self._setup_failed_second_custom,
            eligible=eligible,
        )
        idx = tops_hooks.pick_card("TOPS_SETUP_CUSTOMIZE", self.state, cards, eligible, idx)
        if self._hook_page_changed(rt, hit, "TOPS_SETUP_CUSTOMIZE"):
            return STAY
        if idx is None or not (0 <= idx < len(cards)):
            if (
                not self._setup_scrolled
                and hit.fields.get("remaining_cards") != 0
                and self.state.p_points >= 25
                and len(cards) >= 6
            ):
                logger.info("TOPS S%d カスタム：首屏无更优未定制卡，上滑查看牌组下半屏", self.state.section)
                self._setup_scrolled = True
                self._setup_tried_cards.clear()
                rt.device.swipe(360, 860, 360, 420, duration=0.35)
                rt.sleep(0.55)
                return DONE
            logger.info(
                "TOPS S%d カスタム：本屏已无适合当前 P 点（%dP）定制的非 α 卡 → 返回セットアップ",
                self.state.section,
                self.state.p_points,
            )
            self._setup_custom_exhausted = True
            rt.device.tap(*(hit.fields.get("back") or (240, 1159)))
            rt.sleep(0.5)
            return DONE
        self._setup_tried_cards.add(idx)
        chosen = cards[idx]
        self._pending_custom_card = chosen.get("name") or chosen.get("card_id")
        self._pending_customized = bool(chosen.get("customized"))
        self._custom_menu_tries = 0
        logger.info(
            "TOPS S%d カスタム：选中槽位 %d『%s』→ 点「カスタマイズ」",
            self.state.section,
            idx,
            self._pending_custom_card,
        )
        rt.device.tap(*chosen["center"])
        rt.sleep(0.35)
        rt.device.tap(*(hit.fields.get("confirm") or (521, 1159)))
        rt.sleep(0.5)
        return DONE

    def _resolve_setup_custom_goal(self) -> tuple[str, str, int]:
        """返回当前待定制卡应选的 (custom_id, 预览关键词, 精确P消耗)。没打过 001 一律先打 001；已有 001 则按 2nd 表打(75P/150P)。"""
        base, _ = split_card_name(self._pending_custom_card or "")
        # 同名卡可能只有一张打过 001。按选中卡格的标记匹配，避免沿用第一张的定制价格。
        matches = [dc for dc in self.state.deck if dc.get("name") == base]
        options = []
        for dc in matches:
            customs = dc.get("customizations") or []
            options.append(
                (
                    any(str(x.get("id", "")).endswith("-001") for x in customs),
                    sum(int(x.get("count") or 1) for x in customs),
                )
            )
        has_001, existing_cnt = next(
            (opt for opt in options if opt[0] == self._pending_customized),
            options[0] if options else (False, 0),
        )
        if has_001 and base in SETUP_SECOND_CUSTOM_TARGETS:
            cid, kw, _ = SETUP_SECOND_CUSTOM_TARGETS[base]
            return cid, kw, setup_next_custom_cost(max(1, existing_cnt))
        return "p_card_custom-refine_plan1-001", "山札", setup_next_custom_cost(existing_cnt)

    def on_setup_customize_menu(self, rt, f, hit):
        back_pos = hit.fields.get("back") or (238, 1159)
        tries = getattr(self, "_custom_menu_tries", 0)
        # 定制确认完成后游戏会返回同一张卡的カスタマイズメニュー（此时 _pending_custom_card 已置 None），应立即点「一覧に戻る」
        if not self._pending_custom_card or tries >= 2:
            self._pending_custom_card = None
            self._custom_menu_tries = 0
            logger.info(
                "TOPS S%d カスタマイズメニュー：当前卡已完成定制或无需再点 → 点「一覧に戻る」", self.state.section
            )
            rt.device.tap(*back_pos)
            rt.sleep(0.45)
            return DONE

        card_text = (hit.fields.get("card_text") or "").replace(" ", "")
        preview = (hit.fields.get("preview") or "").replace(" ", "")
        cols = hit.fields.get("cols") or ((140, 935), (358, 935), (578, 935))

        # 实机画面兜底：若卡面文字已含「適応力αを山札のランダムな位置に生成」，先同步进账本防止漏记
        if "山札のランダムな位置に生成" in card_text:
            base, _ = split_card_name(self._pending_custom_card)
            self._pending_customized = True
            if not any(
                dc.get("name") == base
                and any(str(x.get("id", "")).endswith("-001") for x in dc.get("customizations") or [])
                for dc in self.state.deck
            ):
                self.state.add_custom_to_card(self._pending_custom_card, "p_card_custom-refine_plan1-001")
                self.state.save(self.state_path)

        target_cid, want_kw, cost = self._resolve_setup_custom_goal()
        if cost > self.state.p_points or (target_cid.endswith("-001") and "山札のランダムな位置に生成" in card_text):
            logger.info(
                "TOPS S%d カスタマイズメニュー：『%s』目标 %s 需 %dP（当前 %dP）或已达上限 → 点「一覧に戻る」",
                self.state.section,
                self._pending_custom_card,
                target_cid.rsplit("-", 1)[-1],
                cost,
                self.state.p_points,
            )
            self._pending_custom_card = None
            self._custom_menu_tries = 0
            rt.device.tap(*back_pos)
            rt.sleep(0.45)
            return DONE

        picked_col = 0
        if not target_cid.endswith("-001"):
            matched = False
            for swipe_round in range(2):
                for c_idx, pos in enumerate(cols):
                    rt.device.tap(*pos)
                    rt.sleep(0.3)
                    sub = tops_classify(rt.device.screenshot())
                    pv = ((sub.fields or {}).get("preview") or "").replace(" ", "")
                    if want_kw in pv or (target_cid.endswith("-002") and ("集中+3" in pv or "元気" in pv)):
                        picked_col = c_idx
                        matched = True
                        break
                if matched:
                    break
                if swipe_round == 0:
                    logger.info(
                        "TOPS S%d カスタマイズメニュー：首屏3列未见『%s』，左滑定制栏扫描右侧列",
                        self.state.section,
                        want_kw,
                    )
                    rt.device.swipe(580, 935, 140, 935, duration=0.35)
                    rt.sleep(0.45)
            if not matched:
                base_fail, _ = split_card_name(self._pending_custom_card or "")
                if base_fail:
                    self._setup_failed_second_custom.add(base_fail)
                self._pending_custom_card = None
                self._custom_menu_tries = 0
                rt.device.tap(*back_pos)
                rt.sleep(0.45)
                return DONE
        elif "山札" not in preview and "適応力" not in preview:
            rt.device.tap(*cols[0])
            rt.sleep(0.35)

        self._custom_menu_tries = tries + 1
        logger.info(
            "TOPS S%d カスタマイズメニュー：为『%s』选列 %d (%s) → 点「実行する」",
            self.state.section,
            self._pending_custom_card,
            picked_col,
            target_cid.rsplit("-", 1)[-1],
        )
        rt.device.tap(*(hit.fields.get("execute") or (521, 1158)))
        rt.sleep(0.5)
        return DONE

    def on_setup_customize_confirm(self, rt, f, hit):
        if self._just_acted(rt, "TOPS_SETUP_CUSTOMIZE_CONFIRM", 1.5):
            return STAY
        rt.device.tap(*(hit.fields.get("confirm") or (521, 1158)))
        if self._pending_custom_card:
            cid, _kw, cost = self._resolve_setup_custom_goal()
            self.state.add_custom_to_card(self._pending_custom_card, cid)
            self.state.p_points = max(0, self.state.p_points - cost)
            self.state.save(self.state_path)
            self._append_run_log(
                f"S{self.state.section} カスタム：『{self._pending_custom_card}』附加 {cid.rsplit('-', 1)[-1]} (-{cost}P)"
            )
            self._pending_custom_card = None
            self._custom_menu_tries = 0
            self._setup_tried_cards.clear()
            self._setup_scrolled = False
        # handlers.track 在换页时清空 _acted，跨页保护需独立计时。
        self._setup_settle_until = _now(rt) + 2.0
        self._mark_acted(rt, "TOPS_SETUP_CUSTOMIZE_CONFIRM")
        return DONE

    def on_setup_action_confirm(self, rt, f, hit):
        if self._just_acted(rt, "TOPS_SETUP_ACTION_CONFIRM", 1.5):
            return STAY
        if not any(
            getattr(self, key, None)
            for key in (
                "_pending_enhance_card",
                "_pending_bought_drink_text",
                "_pending_bought_card_text",
                "_setup_pending_delete",
                "_pending_delete_card",
            )
        ):
            raise ResumeBlocked("准备页没有待确认操作，停止以免误触货架")
        required = getattr(self, "_budget_target", None)
        leap = self._plain_loop_leap() if required == "飛躍" else None
        if required:
            from hiro.vision.ocr import screen_texts

            if (
                not hit.fields.get("is_delete")
                or self._pending_delete_card != required
                or (required == "飛躍" and leap is None)
                or not any(
                    t.text.strip().replace("＋", "+") == ("飛躍++" if required == "飛躍" else required)
                    and 800 <= t.rect.center.y <= 870
                    for t in screen_texts(f.img)
                )
            ):
                raise ResumeBlocked("删卡确认框与预算指定目标不符")
            self._budget_target = None
        enh_card = self._pending_enhance_card
        if (enh_card or hit.fields.get("is_enhance")) and not (
            enh_card and hit.fields.get("is_enhance") and self._enhance_price
        ):
            raise ResumeBlocked("强化确认与选卡或价格不一致")
        rt.device.tap(*(hit.fields.get("confirm") or (523, 1159)))
        if enh_card and self._enhance_price is not None:
            base, _ = split_card_name(enh_card)
            for dc in self.state.deck:
                if dc.get("name") == base and int(dc.get("upgrade") or 0) == 0:
                    dc["upgrade"] = 1
                    break
            self.state.p_points = max(0, self.state.p_points - self._enhance_price)
            self.state.save(self.state_path)
            self._append_run_log(
                f"S{self.state.section} 強化：『{base}』→ **`{base}+`** (-{self._enhance_price}P，解锁定制)"
            )
            self._pending_enhance_card = None
            # 刚强化出 + 核心卡：重新开放カスタム以便剩余 >=25P 立即补打 001！
            self._setup_custom_exhausted = False
            self._setup_scrolled = False
            self._setup_tried_cards.clear()
            self._setup_enhance_scrolled = False
        elif self._pending_bought_drink_text:
            pr_str, _, pv = self._pending_bought_drink_text.partition(":")
            with contextlib.suppress(ValueError):
                self.state.p_points = max(0, self.state.p_points - int(pr_str))
            try:
                from hiro import master

                pv_clean = pv.replace(" ", "")
                for r in master.rows("SELECT id, name FROM ProduceDrink"):
                    if str(r[1]) and str(r[1]) in pv_clean:
                        if len(self.state.drinks) < 3:
                            self.state.drinks.append(str(r[0]))
                        self._append_run_log(f"S{self.state.section} 商店购入饮料：**`{r[1]}`** (-{pr_str}P)")
                        break
            except Exception:  # noqa: BLE001
                pass
            self.state.save(self.state_path)
            self._pending_bought_drink_text = None
        elif self._pending_bought_card_text:
            pr_str, _, card_nm = self._pending_bought_card_text.partition(":")
            with contextlib.suppress(ValueError):
                self.state.p_points = max(0, self.state.p_points - int(pr_str))
            out_card = getattr(self, "_pending_change_out_card", None)
            if out_card:
                self.state.remove_card_by_name(out_card)
            if card_nm:
                self.state.add_card_by_name(card_nm)
                if out_card:
                    self._append_run_log(f"S{self.state.section} 商店换卡：**`{out_card}` → `{card_nm}`** (-{pr_str}P)")
                else:
                    self._append_run_log(f"S{self.state.section} 商店购入核心卡：**`{card_nm}`** (-{pr_str}P)")
                # 购入新核心卡（如『アドリブ』）后重新开放本节強化与カスタム，余 P 充足时当场强化+打 001！
                self._setup_enhance_exhausted = False
                self._setup_enhance_scrolled = False
                self._setup_custom_exhausted = False
                self._setup_scrolled = False
                self._setup_tried_cards.clear()
            self.state.save(self.state_path)
            self._pending_bought_card_text = None
            self._pending_change_out_card = None
        elif self._setup_pending_delete or (hit.fields or {}).get("is_delete"):
            self.state.p_points = max(0, self.state.p_points - 100)
            if pending_delete := getattr(self, "_pending_delete_card", None):
                if leap is not None:
                    self.state.deck.remove(leap)
                else:
                    self.state.remove_card_by_name(pending_delete)
                self._append_run_log(f"S{self.state.section} 削除確認：移除『{self._pending_delete_card}』(-100P)")
                self._pending_delete_card = None
            self.state.save(self.state_path)
            self._setup_pending_delete = False
        # Run30 S5：删卡淡出时 33815 仍为150P，33816才更新到50P。
        self._setup_settle_until = _now(rt) + 2.0
        self._mark_acted(rt, "TOPS_SETUP_ACTION_CONFIRM")
        return DONE

    # ---------------------------------------------------------------- 試験 & 再挑戦
    def on_exam_briefing(self, rt, f, hit):
        if self._just_acted(rt, "TOPS_EXAM_BRIEFING", 1.5):
            return STAY
        self.state.in_lesson_phase = False
        self.state.save(self.state_path)
        rt.device.tap(*(hit.fields.get("tap") or (360, 900)))
        self._mark_acted(rt, "TOPS_EXAM_BRIEFING")
        return DONE

    def on_card_move_entry(self, rt, f, hit):
        """开场即弹出 EXAM_CARD_MOVE（如ミニホワイトボード / TOPS計画表）时，按当前阶段准确分流到 on_lesson 或 on_exam！"""
        if self.state.in_lesson_phase:
            return self.on_lesson(rt, f, hit)
        return self.on_exam(rt, f, hit)

    def on_splash(self, rt, f, hit):
        if self._just_acted(rt, "TOPS_SPLASH", 1.2):
            return STAY
        rt.device.tap(*(hit.fields.get("tap") or (360, 1050)))
        self._mark_acted(rt, "TOPS_SPLASH")
        return DONE

    def on_exam(self, rt, f, hit):
        if self.state.in_lesson_phase:
            logger.info(
                "TOPS S%d 当前处于レッスン阶段（in_lesson_phase=True），拦截 on_exam 重定向至 on_lesson",
                self.state.section,
            )
            return self.on_lesson(rt, f, hit)
        from hiro.bench_bridge import tops
        from hiro.devices.active import device
        from hiro.exec.exam import run_exam

        sec_no = max(1, min(10, int(self.state.section)))
        sec = tops.section(sec_no, plan=self.state.plan)
        if not getattr(self, "_pending_exam_retry", False):
            self._exam_entry_hp = int(self.state.hp)
            self._exam_entry_drinks = list(self.state.drinks)
        else:
            if getattr(self, "_exam_entry_hp", None) is not None:
                self.state.hp = int(self._exam_entry_hp)
            if getattr(self, "_exam_entry_drinks", None) is not None:
                self.state.drinks = list(self._exam_entry_drinks)
            self.state.save(self.state_path)
            self._pending_exam_retry = False
        label = f"tops-s{sec_no}-exam"
        self.core.rec.log("exam_enter", image=device.screenshot(), exam=label)
        self.core.s.state.exam_session.label = label
        run_exam(
            self.core.brain,
            label,
            self.core.rec,
            exam_ended,
            target_score=sec.npc_max + 1,
            session=self.core.s,
            source=self.exam_source,
            advisor=self.exam_advisor,
            deciders=self.tops_deciders,
        )
        self.core.rec.log("exam_end", image=device.screenshot(), exam=label)
        return DONE

    def on_exam_result(self, rt, f, hit):
        if self._just_acted(rt, "TOPS_EXAM_RESULT", 2.5):
            return STAY
        passed = bool(hit.fields.get("passed"))
        my_score = hit.fields.get("my_score")
        rival_score = hit.fields.get("rival_score")
        retry_left = int(hit.fields.get("retry_left") or 0)

        sig = (self.state.run_no, self.state.section, my_score)
        if self._last_logged_exam != sig:
            self._last_logged_exam = sig
            self.state.section_log[str(self.state.section)] = {
                "passed": passed,
                "my_score": my_score,
                "rival_score": rival_score,
            }
            self.state.save(self.state_path)
            self._append_run_log(
                f"S{self.state.section} 試験結果：**{'突破' if passed else '失敗'}**（我方 `{my_score:,}` vs 对手 `{rival_score:,}`）"
                if isinstance(my_score, int) and isinstance(rival_score, int)
                else f"S{self.state.section} 試験結果：**{'突破' if passed else '失敗'}**（我方 {my_score} vs 对手 {rival_score}）"
            )

        if passed:
            self._bt_rerolls = 0
            if self.state.section >= 10:
                self._s10_passed = True
                shot = self.runs_dir / f"run{self.state.run_no}_s10_pass.png"
                if getattr(f, "img", None) is not None:
                    cv2.imwrite(str(shot), f.img)
                logger.info(
                    "🎉 Run %d Section 10 試験突破！（我方 %s vs 对手 %s），截图已存 %s",
                    self.state.run_no,
                    my_score,
                    rival_score,
                    shot,
                )
                self._sync_state_md(f"🎉 Section 10 試験突破！我方 {my_score} vs 对手 {rival_score}，进入 1 級结算！")
            rt.device.tap(*(hit.fields.get("next_pos") or (380, 1133)))
            self._mark_acted(rt, "TOPS_EXAM_RESULT")
            return DONE

        # 未过关：有再挑战次数且（S2 及以后或已持有突破神器，或得分已达对手 40% 以上）时立即重打
        worth_retry = (
            self.state.section >= 2
            or bool(self.state.breakthroughs)
            or (
                isinstance(my_score, int)
                and isinstance(rival_score, int)
                and rival_score > 0
                and my_score >= rival_score * 0.40
            )
        )
        if self.allow_retry and retry_left > 0 and self.state.exam_retry_left > 0 and worth_retry:
            logger.warning(
                "TOPS Run %d S%d 試験惜败（%s vs %s）→ 进入再挑战确认，等待核对消耗",
                self.state.run_no,
                self.state.section,
                my_score,
                rival_score,
            )
            self.state.exam_retry_left = 0
            if getattr(self, "_exam_entry_hp", None) is not None:
                self.state.hp = int(self._exam_entry_hp)
            if getattr(self, "_exam_entry_drinks", None) is not None:
                self.state.drinks = list(self._exam_entry_drinks)
            self.state.save(self.state_path)
            self._pending_exam_retry = True
            self._append_run_log(
                f"S{self.state.section} 試験申请再挑战，消耗待确认（原分 {my_score} vs {rival_score}）"
            )
            rt.device.tap(*(hit.fields.get("retry_pos") or (128, 1132)))
            self._mark_acted(rt, "TOPS_EXAM_RESULT")
            return DONE

        self._pending_exam_retry = False
        rt.device.tap(*(hit.fields.get("next_pos") or (380, 1133)))
        self._mark_acted(rt, "TOPS_EXAM_RESULT")
        return DONE

    def on_retry_confirm(self, rt, f, hit):
        if self._just_acted(rt, "TOPS_RETRY_CONFIRM", 4.0):
            return STAY
        has_free = bool(hit.fields.get("has_free_retry")) and not bool(hit.fields.get("uses_jewel"))
        # 点击「次へ」也会出现这个弹窗。只有主动申请过的重试才允许继续，避免取消后循环消耗。
        retry = self.allow_retry and has_free and (self._pending_exam_retry or self._pending_lesson_retry)
        pos = hit.fields.get("retry_pos" if retry else "end_pos")
        if not pos:
            return STAY
        if not retry:
            self._pending_exam_retry = False
            self._pending_lesson_retry = False
        logger.info("TOPS S%d 再挑战确认：%s", self.state.section, "继续核对消耗" if retry else "结束本局")
        rt.device.tap(*pos)
        self._mark_acted(rt, "TOPS_RETRY_CONFIRM")
        return DONE

    def on_retry_ticket_confirm(self, rt, f, hit):
        if self._just_acted(rt, "TOPS_RETRY_TICKET_CONFIRM", 4.0):
            return STAY
        retry = (
            self.allow_retry
            and (self._pending_exam_retry or self._pending_lesson_retry)
            and not hit.fields.get("uses_jewel")
            and hit.fields.get("has_free_retry")
        )
        pos = hit.fields.get("confirm" if retry else "cancel")
        if not pos:
            return STAY
        self._pending_exam_retry = False
        self._pending_lesson_retry = False
        rt.device.tap(*pos)
        self._mark_acted(rt, "TOPS_RETRY_TICKET_CONFIRM")
        if retry:
            self._append_run_log(f"S{self.state.section} 确认使用再挑战券")
        return DONE

    # ---------------------------------------------------------------- 突破ボーナス & 删卡 / 免费多卡定制 / 换卡
    def on_breakthrough(self, rt, f, hit):
        self.state.sync_header(hit.fields)
        slots = hit.fields["slots"]
        rerolls = hit.fields["rerolls"]
        infos: list[dict[str, Any]] = []
        scores: list[float] = []
        rt.sleep(0.35)
        for idx, pos in enumerate(slots):
            rt.device.tap(*pos)
            rt.sleep(0.45)
            det = read_breakthrough_slot_detail(rt.device.screenshot())
            info = parse_breakthrough(det["text"])
            for _retry in range(2):
                if det["clean"] and info["code"] != "unknown":
                    break
                alt_pos = slots[(idx + 1) % len(slots)]
                rt.device.tap(*alt_pos)
                rt.sleep(0.28)
                rt.device.tap(*pos)
                rt.sleep(0.50)
                det = read_breakthrough_slot_detail(rt.device.screenshot())
                info = parse_breakthrough(det["text"])
            sc = score_breakthrough(info, self.state)
            infos.append({**info, "raw": det["text"]})
            scores.append(sc)
            logger.info(
                "TOPS S%d 突破ボーナス[%d]：%s (%s) → %.0f 分", self.state.section, idx, info["code"], info["label"], sc
            )

        picked = tops_hooks.pick_breakthrough(self.state, infos, scores)
        if self._hook_page_changed(rt, hit, "TOPS_BREAKTHROUGH"):
            return STAY
        reroll_idx = None if picked is not None else should_reroll_breakthrough(scores, self._bt_rerolls, self.state)
        if reroll_idx is not None:
            logger.info(
                "TOPS S%d 突破ボーナス：最高 %.0f 分未达神器线，剩余 %d 券 → 重抽槽位 %d（本页第 %d 次）",
                self.state.section,
                max(scores),
                self.state.tickets,
                reroll_idx,
                self._bt_rerolls + 1,
            )
            self._bt_rerolls += 1
            self.state.tickets = max(0, self.state.tickets - 1)
            self.state.save(self.state_path)
            rt.device.tap(*rerolls[reroll_idx])
            rt.sleep(0.6)
            return DONE

        best_idx = picked if picked is not None else max(range(len(scores)), key=lambda i: scores[i])
        chosen = infos[best_idx]
        rt.device.tap(*slots[best_idx])
        rt.sleep(0.35)
        rt.device.tap(*hit.fields["accept"])

        # 更新突破账本
        code = chosen["code"]
        self.state.breakthroughs.append(f"S{self.state.section}:{code}({chosen['label']})")
        if chosen.get("add_item"):
            self.state.add_item_by_name(chosen["add_item"])
        if chosen.get("add_card"):
            self.state.add_card_by_name(chosen["add_card"])
        if chosen.get("alpha_pack"):
            alpha_name = chosen["alpha_pack"]
            cid_cust = PARK_TO_CUSTOM_ID.get(code)
            cust_list = [{"id": cid_cust, "count": 1}] if cid_cust else []
            self.state.add_card_by_name(f"{alpha_name}+", customizations=cust_list)
            self.state.add_card_by_name(f"{alpha_name}+", customizations=cust_list)
        if chosen.get("free_custom"):
            self.state.pending_free_custom = chosen["free_custom"]
        if chosen.get("bonus_delta"):
            for i in range(3):
                self.state.bonus_pct[i] += float(chosen["bonus_delta"][i])
        if chosen.get("upgrade_all"):
            for c in self.state.deck:
                c["upgrade"] = max(1, int(c.get("upgrade", 0)))
        if chosen.get("p_delta"):
            self.state.p_points += int(chosen["p_delta"])
        if chosen.get("max_hp_delta"):
            d_hp = int(chosen["max_hp_delta"])
            self.state.max_hp += d_hp
            self.state.hp = self.state.max_hp
        self.state.save(self.state_path)
        self._append_run_log(
            f"S{self.state.section} 突破ボーナス：选 `{code}` **{chosen['label']}**（重抽 {self._bt_rerolls} 次，剩 {self.state.tickets} 券）"
        )
        self._bt_rerolls = 0
        rt.sleep(0.7)
        return DONE

    def on_card_removal(self, rt, f, hit):
        from hiro.vision import deck
        from hiro.vision.ocr import screen_texts

        dlg = deck.read_card_dialog(f.img, deck.REMOVAL_GRID)
        cards = dlg.get("cards") or []
        idx = choose_card_to_delete(cards, state=self.state)
        picked_base = (
            split_card_name(cards[idx].get("name") or "")[0] if (idx is not None and 0 <= idx < len(cards)) else ""
        )
        scrolled_recently = _now(rt) - getattr(self, "_removal_scroll_ts", -99.0) < 4.5
        required = getattr(self, "_budget_target", None) if self._setup_pending_delete else None
        if required:
            if required == "飛躍":
                idx = self._plain_leap_index(f.img, cards)
            else:
                idx = next(
                    (
                        i
                        for i, c in enumerate(cards)
                        if c.get("name") == required
                        and not c.get("dimmed")
                        and c.get("customized") is False
                        and not c.get("upgrade")
                    ),
                    None,
                )
            if idx is None:
                if not scrolled_recently and len(cards) >= 8:
                    self._removal_scroll_ts = _now(rt)
                    rt.device.swipe(360, 860, 360, 380, duration=0.35)
                    rt.sleep(0.55)
                    return DONE
                cancel = [
                    t.rect.center
                    for t in screen_texts(f.img)
                    if "キャンセル" in t.text and 145 <= t.rect.center.x <= 275 and 1110 <= t.rect.center.y <= 1200
                ]
                if len(cancel) != 1:
                    raise ResumeBlocked("未找到指定删除目标，取消按钮不明确")
                self._setup_pending_delete = False
                self._budget_target = None
                rt.device.tap(int(cancel[0].x), int(cancel[0].y))
                rt.sleep(0.6)
                return DONE
        deck_has_poison = not required and any(
            c.get("name") in NON_EXILE_POISON_NAMES
            and not is_protected_fallback_scorer(str(c.get("name") or ""), self.state)
            for c in self.state.deck
        )
        if (
            len(cards) >= 8
            and not scrolled_recently
            and (
                (deck_has_poison and picked_base not in NON_EXILE_POISON_NAMES)
                or (idx is None and any(c.get("name") in JUNK_CARD_NAMES for c in self.state.deck))
            )
        ):
            self._removal_scroll_ts = _now(rt)
            logger.info("TOPS S%d 削除：首屏未命中不消失毒瘤/废卡，上滑扫描下半屏", self.state.section)
            rt.device.swipe(360, 860, 360, 380, duration=0.35)
            rt.sleep(0.55)
            return DONE
        if idx is None and cards:
            # 突破套装强制删 1 张时，选排在最后且非夢+/アドリブ+的一张普通卡
            idx = next(
                (
                    i
                    for i in range(len(cards) - 1, -1, -1)
                    if split_card_name(cards[i].get("name") or "")[0] not in ("あなたがくれた夢", "アドリブ")
                ),
                0,
            )
        if idx is None:
            return STAY
        target = cards[idx]
        rt.device.tap(*target["center"])
        rt.sleep(0.4)
        cur = rt.device.screenshot()
        if required == "飛躍":
            # 同名牌必须同时核实选中格、详情和定制标记，不能按第一张同名卡删除。
            check = deck.read_card_dialog(cur, deck.REMOVAL_GRID)
            detail = check.get("detail") or {}
            selected = check.get("selected")
            if (
                selected != idx
                or detail.get("name") != required
                or detail.get("upgrade") != 2
                or check["cards"][selected].get("name") != required
                or self._plain_leap_index(cur, check["cards"]) != idx
            ):
                raise ResumeBlocked("无法核对未定制飞跃副本，未提交删除")
        texts = screen_texts(cur, (120, 1080, 500, 140))
        has_back = any(("もどる" in t.text or "キャンセル" in t.text) for t in texts)
        default_del_btn = (523, 1159) if (self._setup_pending_delete or has_back) else (360, 1159)
        # screen_texts(..., rect) 已自动换算为整帧坐标
        btn = next(
            ((int(t.rect.center.x), int(t.rect.center.y)) for t in texts if "削除" in t.text),
            default_del_btn,
        )
        rt.device.tap(*btn)
        if self._setup_pending_delete or has_back:
            # セットアップ 100P 删卡点「削除」后还会弹出 TOPS_SETUP_ACTION_CONFIRM 二次确认框，等确认后再扣 100P 并从账本移除
            self._pending_delete_card = target.get("name")
            self._setup_pending_delete = True
        elif target.get("name"):
            self.state.remove_card_by_name(target["name"])
            self.state.save(self.state_path)
            self._append_run_log(f"S{self.state.section} 削除：移除『{target['name']}』")
        rt.sleep(0.6)
        return DONE

    def on_free_customize_skip_confirm(self, rt, f, hit):
        if self._just_acted(rt, "TOPS_FREE_CUSTOMIZE_SKIP_CONFIRM", 1.5):
            return STAY
        fields = hit.fields or {}
        if self.state.pending_free_custom and not getattr(self, "_free_cust_tried_once", False):
            logger.info("TOPS S%d 無料カスタマイズ误触スキップ確認 → 点「対象選択画面に戻る」重选", self.state.section)
            rt.device.tap(*(fields.get("back_to_select") or (210, 1160)))
        else:
            logger.info(
                "TOPS S%d 無料カスタマイズ可选不足上限 → 点「選択せず次へ」（不提前推进节号）", self.state.section
            )
            self.state.pending_free_custom = None
            self._free_cust_tried_once = False
            self._free_cust_page_phase = 0
            rt.device.tap(*(fields.get("skip_next") or (523, 1158)))
        self._mark_acted(rt, "TOPS_FREE_CUSTOMIZE_SKIP_CONFIRM")
        return DONE

    def on_free_customize(self, rt, f, hit):
        from hiro.vision import deck

        code = self.state.pending_free_custom or "023"
        default_q = 3 if code in ("017", "018", "019", "020", "021", "022") else 2
        quota = int(hit.fields.get("quota") or default_q)
        picked = int(hit.fields.get("picked") or 0)
        if picked < quota:
            dlg = deck.read_card_dialog(f.img, deck.ENHANCE_GRID)
            if not (dlg.get("cards") or []):
                dlg = deck.read_card_dialog(f.img, deck.REMOVAL_GRID)
            cards = dlg.get("cards") or []
            visible_bases = {
                split_card_name(c.get("name") or "")[0] for c in cards if c.get("name") and not c.get("dimmed")
            }
            scrolled_recently = _now(rt) - getattr(self, "_free_cust_scroll_ts", -99.0) < 4.5
            page_phase = int(getattr(self, "_free_cust_page_phase", 0))
            # Run35 41135：动画首屏12格仅识别1格，直接滑动会错过飞跃。
            if (
                code == "018"
                and not picked
                and page_phase == 0
                and len(cards) >= 8
                and sum(bool(c.get("name")) for c in cards) * 2 < len(cards)
                and _now(rt) - getattr(self, "_free_cust_retry_ts", -99.0) > 8
            ):
                self._free_cust_retry_ts = _now(rt)
                rt.sleep(0.55)
                return STAY
            need_page2 = False
            if picked == 0 and len(cards) >= 8 and not scrolled_recently and page_phase == 0:
                if code == "018":
                    if self.state.has_card("あなたがくれた夢") and "あなたがくれた夢" not in visible_bases:
                        need_page2 = True
                    else:
                        want_top = [b for b in ("あなたがくれた夢", "アドリブ") if self.state.has_card(b)]
                        if want_top and not any(b in visible_bases for b in want_top):
                            need_page2 = True
                elif code == "024":
                    want_idol = [b for b in ("わたしだけの思い出", "正確無比な看板づくり") if self.state.has_card(b)]
                    if want_idol and not any(b in visible_bases for b in want_idol):
                        need_page2 = True
                elif code == "027":
                    sup_names = (
                        "ほぐれるひととき",
                        "勝たしてもらうで！",
                        "紅葉ランニング",
                        "夏夜に咲く思い出",
                        "ティーパーティ",
                        "勝利をつかめ！",
                        "練習再開！",
                        "光のステージ",
                        "なりきりデビル",
                    )
                    want_sup = [b for b in sup_names if self.state.has_card(b)]
                    if want_sup and not any(b in visible_bases for b in want_sup):
                        need_page2 = True
            if need_page2:
                self._free_cust_scroll_ts = _now(rt)
                self._free_cust_page_phase = 1
                logger.info(
                    "TOPS S%d 無料カスタマイズ(%s)：首屏未见核心目标卡，上滑扫描下半屏", self.state.section, code
                )
                rt.device.swipe(360, 1020, 360, 700, duration=0.35)
                rt.sleep(0.55)
                return DONE
            self._free_cust_tried_once = True
            targets = choose_free_customize_targets(cards, code, quota, self.state)
            if not targets and page_phase == 1:
                # 上滑后未读到可选卡（常见于仅 1~2 张可贴卡被滑出网格框），先滑回首屏重读，绝不直接弃用免费突破！
                self._free_cust_scroll_ts = _now(rt)
                self._free_cust_page_phase = 2
                logger.info("TOPS S%d 無料カスタマイズ(%s)：下半屏未读到可选卡，滑回首屏重读", self.state.section, code)
                rt.device.swipe(360, 700, 360, 1020, duration=0.35)
                rt.sleep(0.55)
                return DONE
            if not targets:
                rt.device.tap(*(hit.fields.get("cancel") or (238, 1159)))
                self.state.pending_free_custom = None
                self._free_cust_page_phase = 0
                return DONE
            logger.info(
                "TOPS S%d 免费定制 %s：上限%d，已选%d，本次拟选%s",
                self.state.section,
                code,
                quota,
                picked,
                [cards[i].get("name") for i in targets[picked:quota]],
            )
            for idx in targets[picked:quota]:
                pos = cards[idx]["center"]
                # 第一次点击预览，第二次同格点击确认勾选（0/2 → 1/2 → 2/2）
                rt.device.tap(*pos)
                rt.sleep(0.32)
                rt.device.tap(*pos)
                rt.sleep(0.38)
                nm = cards[idx].get("name")
                if nm and code in PARK_TO_CUSTOM_ID:
                    self.state.add_custom_to_card(nm, PARK_TO_CUSTOM_ID[code])
        cur = tops_classify(rt.device.screenshot())
        confirm_pos = (cur.fields or {}).get("confirm") or hit.fields.get("confirm") or (522, 1159)
        rt.device.tap(*confirm_pos)
        self.state.pending_free_custom = None
        self._free_cust_tried_once = False
        self._free_cust_page_phase = 0
        self.state.save(self.state_path)
        rt.sleep(0.7)
        return DONE

    def _advance_section_after_swap(self) -> None:
        base_sec = getattr(self, "_swap_entry_section", None) or self.state.section
        if getattr(self, "_swap_advanced_from", None) != base_sec:
            self._swap_advanced_from = base_sec
            self.state.section = min(10, int(base_sec) + 1)
            self.state.in_lesson_phase = True
            self.state.save(self.state_path)

    def on_card_swap_skip_confirm(self, rt, f, hit):
        if self._just_acted(rt, "TOPS_CARD_SWAP_SKIP_CONFIRM", 1.5):
            return STAY
        logger.info("TOPS S%d スキルカード入れ替え スキップ確認 → 点「決定」进入下一节", self.state.section)
        rt.device.tap(*(hit.fields.get("confirm") or (523, 1158)))
        self._advance_section_after_swap()
        self._mark_acted(rt, "TOPS_CARD_SWAP_SKIP_CONFIRM")
        return DONE

    def on_card_swap_confirm(self, rt, f, hit):
        if self._just_acted(rt, "TOPS_CARD_SWAP_CONFIRM", 2.0):
            return STAY
        info = dict(hit.fields)
        if not info.get("out_name") or not info.get("in_name"):
            rt.sleep(0.45)
            fresh_info = read_card_swap_confirm(rt.device.screenshot())
            for k in ("out_name", "out_desc", "in_name", "in_desc", "cancel", "confirm"):
                if fresh_info.get(k):
                    info[k] = fresh_info[k]
        info["out_name"], info["in_name"] = resolve_swap_names(info.get("out_name") or "", info.get("in_name") or "")
        pending = self._pending_swap_pair
        if pending is not None and not pending[2]:
            if not info.get("out_name"):
                info["out_name"] = pending[0]
            if not info.get("in_name"):
                info["in_name"] = pending[1]
        self._pending_swap_pair = None

        out_base, _ = split_card_name(info.get("out_name") or "")
        in_base, _ = split_card_name(info.get("in_name") or "")
        is_same_base = bool(out_base and out_base == in_base) or bool(pending and pending[2])

        expected_in = getattr(self, "_expected_swap_in_base", None)
        self._expected_swap_in_base = None
        if (
            not is_same_base
            and expected_in == "演出計画"
            and in_base
            and in_base != "演出計画"
            and getattr(self, "_swap_retry_coasted", 0) < 1
        ):
            self._swap_retry_coasted = 1
            self._swap_skipped_section = None
            logger.warning(
                "TOPS S%d スキルカード入れ替え確認：预期换入『演出計画』但惯性点中『%s』→ 点「キャンセル」重选已静止的『演出計画+』",
                self.state.section,
                info.get("in_name"),
            )
            rt.device.tap(*info["cancel"])
            self._mark_acted(rt, "TOPS_CARD_SWAP_CONFIRM")
            return DONE

        ok = should_confirm_card_swap(info, self.state)
        if ok:
            if is_same_base and out_base:
                self._swapped_same_base.add(out_base)
            logger.info(
                "TOPS S%d スキルカード入れ替え確認：『%s』→『%s』收益显著 → 点「決定」",
                self.state.section,
                info.get("out_name"),
                info.get("in_name"),
            )
            rt.device.tap(*info["confirm"])
            if info.get("out_name"):
                self.state.remove_card_by_name(info["out_name"])
            if info.get("in_name"):
                self.state.add_card_by_name(info["in_name"], desc=info.get("in_desc") or "")
            self._append_run_log(
                f"S{self.state.section} 考后换卡：`{info.get('out_name')}` → **`{info.get('in_name')}`**"
            )
            self._advance_section_after_swap()
            self._sync_state_md(f"完成考后换卡，进入 Section {self.state.section}")
        else:
            logger.info(
                "TOPS S%d スキルカード入れ替え確認：『%s』→『%s』不换 → 点「キャンセル」",
                self.state.section,
                info.get("out_name"),
                info.get("in_name"),
            )
            # 同名升阶探测未通过时不封死本节换卡，返回后继续将废卡换成サブ高价值卡！
            if not is_same_base:
                self._swap_skipped_section = getattr(self, "_swap_entry_section", None) or self.state.section
            rt.device.tap(*info["cancel"])
        self._mark_acted(rt, "TOPS_CARD_SWAP_CONFIRM")
        return DONE

    def on_card_swap(self, rt, f, hit):
        if self._just_acted(rt, "TOPS_CARD_SWAP", 2.0):
            return STAY
        if getattr(self, "_swap_entry_section", None) != self.state.section:
            self._swap_entry_section = self.state.section
            self._swap_sub_scroll_step = 0
            self._swap_owned_scrolled = False
            self._swap_sub_best_by_page: dict[int, tuple[float, str]] = {}
            self._probed_swap_slots: set[tuple[int, str, int, int, int]] = set()
            self._expected_swap_in_base: str | None = None
            self._swap_retry_coasted = 0
        cur_sec = self._swap_entry_section
        scroll_step = getattr(self, "_swap_sub_scroll_step", 0)
        probed_slots = getattr(self, "_probed_swap_slots", set())
        if hit.fields.get("duplicate_error") or self._swap_skipped_section == cur_sec:
            logger.info("TOPS S%d スキルカード入れ替え：スキップ进入下一节", cur_sec)
            rt.device.tap(*hit.fields["skip_btn"])
            self._mark_acted(rt, "TOPS_CARD_SWAP")
            return DONE

        grids = read_card_swap_grids(f.img)
        owned, sub = grids["owned"], grids["sub"]
        rec_owned = sum(1 for c in owned if c.get("name"))
        rec_sub = sum(1 for c in sub if c.get("name"))
        if (rec_owned < 2 or rec_sub < 2) and getattr(self, "_swap_load_wait", 0) < 4:
            self._swap_load_wait = getattr(self, "_swap_load_wait", 0) + 1
            logger.debug(
                "TOPS S%d スキルカード入れ替え：等待卡面贴图加载 (owned=%d, sub=%d, try=%d)",
                cur_sec,
                rec_owned,
                rec_sub,
                self._swap_load_wait,
            )
            rt.sleep(0.4)
            return STAY
        self._swap_load_wait = 0

        # 0) 最高优先同名高阶升阶（注意：118px 缩略图对 +++ 常返回 upgrade=0，必须直接点进確認框通过全文 OCR 识别真实 +++ 阶数！）
        owned_by_base: dict[str, dict] = {}
        for c in owned:
            nm = c.get("name")
            if nm:
                b, _ = split_card_name(nm)
                owned_by_base[b] = c

        # 0) 同名高阶升阶（如 魅惑の視線+ → +++）：仅在已拿齐サブ三大开荒核心（演出計画+、保底打分軽い足取り+++/アドリブ、わたしだけの思い出+）
        #    或左栏已无可替换的低分未定制卡(>175)后才执行，严禁在 S1/S2 挤占宝贵的新核心卡换入位！
        missing_essential_sub = (
            not self.state.has_card("演出計画")
            or (not has_core_recyclable_scorer(self.state) and not self.state.has_card("軽い足取り"))
            or not self.state.has_card("わたしだけの思い出")
        )
        has_replaceable_low_card = any(
            not d.get("customizations")
            and card_swap_value(
                f"{d.get('name', '')}{'+' * int(d.get('upgrade') or 0)}",
                customized=False,
                state=self.state,
            )
            <= 175.0
            for d in self.state.deck
            if d.get("name")
        )
        allow_same_base_upgrade = not (missing_essential_sub and has_replaceable_low_card)

        need_scroll_for_same_base = False
        for prio_sb in (
            ("魅惑の視線", "願いの力", "静かな意志", "わたしだけの思い出", "仕切り直し")
            if allow_same_base_upgrade
            else ()
        ):
            if prio_sb in self._swapped_same_base or prio_sb not in owned_by_base:
                continue
            deck_up = max(
                (
                    int(d.get("upgrade") or 0)
                    for d in self.state.deck
                    if split_card_name(d.get("name") or "")[0] == prio_sb
                ),
                default=0,
            )
            if deck_up >= 3:
                self._swapped_same_base.add(prio_sb)
                continue
            oc = owned_by_base[prio_sb]
            if oc.get("customized") and prio_sb != "魅惑の視線":
                continue
            sc = None
            for s in sub:
                if split_card_name(s.get("name") or "")[0] != prio_sb:
                    continue
                skey = (cur_sec, prio_sb, scroll_step, int(s["center"][0] // 40), int(s["center"][1] // 60))
                if skey not in probed_slots:
                    sc = s
                    probed_slots.add(skey)
                    self._probed_swap_slots = probed_slots
                    break
            if sc is not None:
                logger.info(
                    "TOPS S%d スキルカード入れ替え：探测同名高阶升阶『%s』(scroll=%d)",
                    self.state.section,
                    prio_sb,
                    scroll_step,
                )
                self._pending_swap_pair = (prio_sb, prio_sb, True)
                rt.device.tap(*oc["center"])
                rt.sleep(0.35)
                rt.device.tap(*sc["center"])
                rt.sleep(0.40)
                rt.device.tap(*hit.fields["swap_btn"])
                rt.sleep(0.45)
                self._mark_acted(rt, "TOPS_CARD_SWAP")
                return DONE
            if prio_sb == "静かな意志":
                need_scroll_for_same_base = True

        # 评估当前左栏最差未定制卡（若首屏全是高价值卡而账本里有沉底的不消失毒瘤卡/废卡，左栏上滑一次把它露出来！）
        worst_owned: tuple[float, dict] | None = None
        for c in owned:
            nm = c.get("name")
            if not nm or c.get("customized"):
                continue
            v = card_swap_value(
                f"{nm}{'+' * int(c.get('upgrade') or 0)}",
                customized=bool(c.get("customized")),
                state=self.state,
            )
            if worst_owned is None or v < worst_owned[0]:
                worst_owned = (v, c)

        ledger_has_low = any(
            not d.get("customizations")
            and not is_protected_fallback_scorer(str(d.get("name") or ""), self.state)
            and (d.get("name") in NON_EXILE_POISON_NAMES or d.get("name") in JUNK_CARD_NAMES)
            for d in self.state.deck
        )
        if (
            not need_scroll_for_same_base
            and (worst_owned is None or worst_owned[0] > 75.0)
            and ledger_has_low
            and not getattr(self, "_swap_owned_scrolled", False)
            and len(owned) >= 6
        ):
            self._swap_owned_scrolled = True
            logger.info("TOPS S%d スキルカード入れ替え：左半屏上滑搜沉底不消失卡/废卡", cur_sec)
            rt.device.swipe(185, 840, 185, 420, duration=0.55)
            rt.sleep(0.95)
            return DONE

        # 评估当前右栏可用高分『レッスン中1回』サブ卡（缺アドリブ/夢+[018]时放行第 1 张『軽い足取り』作保底循环打分载体！）
        need_fallback_karui = not self.state.has_card("アドリブ") and not self.state.has_card("軽い足取り")
        best_sub: tuple[float, dict] | None = None
        for c in sub:
            nm = c.get("name")
            if not nm:
                continue
            base, _ = split_card_name(nm)
            if not (need_fallback_karui and base == "軽い足取り") and (
                base in NON_EXILE_POISON_NAMES or base in JUNK_CARD_NAMES
            ):
                continue
            if self.state.has_card(base) and (
                worst_owned is None or split_card_name(worst_owned[1]["name"])[0] != base
            ):
                continue
            est_up = int(c["upgrade"]) if c.get("upgrade") is not None else 1
            v = card_swap_value(
                f"{nm}{'+' * est_up}",
                customized=bool(c.get("customized")),
                is_sub=True,
                state=self.state,
            )
            if best_sub is None or v > best_sub[0]:
                best_sub = (v, c)

        page_bests = getattr(self, "_swap_sub_best_by_page", {})
        if best_sub is not None and scroll_step in (0, 1, 2):
            page_bests[scroll_step] = (best_sub[0], split_card_name(best_sub[1]["name"])[0])
            self._swap_sub_best_by_page = page_bests

        # 完整遍历右半屏 3 页：第 2 页有 T0 核心『演出計画+』(354分)，第 3 页有『紅葉ランニング+』/『国民的アイドル++』/『軽い足取り+++』(保底)！
        if scroll_step == 0:
            want_deeper = (
                need_scroll_for_same_base
                or not self.state.has_card("演出計画")
                or need_fallback_karui
                or not self.state.has_card("紅葉ランニング")
                or not self.state.has_card("国民的アイドル")
                or best_sub is None
            )
            if want_deeper and worst_owned is not None:
                self._swap_sub_scroll_step = 1
                logger.info(
                    "TOPS S%d スキルカード入れ替え：右半屏上滑至第 2 页搜『演出計画+』等核心卡 (step 1/2)", cur_sec
                )
                rt.device.swipe(535, 840, 535, 430, duration=0.58)
                rt.sleep(1.0)
                return DONE
        elif scroll_step == 1:
            # 第 2 页若命中 T0『演出計画+』（354分，高于一切サブ卡与同名升阶！），无条件当场直接换入！
            if (
                worst_owned is not None
                and best_sub is not None
                and (
                    split_card_name(best_sub[1]["name"])[0] == "演出計画"
                    or (not need_scroll_for_same_base and best_sub[0] >= page_bests.get(0, (0.0, ""))[0] + 15.0)
                )
                and best_sub[0] >= worst_owned[0] + 40.0
            ):
                pass  # 直接落入下方执行换入『演出計画+』！
            else:
                self._swap_sub_scroll_step = 2
                logger.info(
                    "TOPS S%d スキルカード入れ替え：右半屏上滑至第 3 页搜『紅葉ランニング+』/『国民的アイドル++』(step 2/2)",
                    cur_sec,
                )
                rt.device.swipe(535, 840, 535, 430, duration=0.58)
                rt.sleep(1.0)
                return DONE
        elif scroll_step == 2:
            if "静かな意志" in owned_by_base:
                self._swapped_same_base.add("静かな意志")
            prev_best = max(page_bests.get(0, (0.0, ""))[0], page_bests.get(1, (0.0, ""))[0])
            if (
                worst_owned is not None
                and best_sub is not None
                and best_sub[0] >= prev_best - 2.0
                and best_sub[0] >= worst_owned[0] + 40.0
            ):
                pass  # 第 3 页就是全サブ最高分（如紅葉ランニング+/国民的アイドル++），当场直接换入！
            else:
                # 回滑起点必须在右半屏滚动容器内（y=480..980，不可从 y=360 标题栏外起滑！）；若第 2 页有未拿的演出計画+滑 1 下，否则连滑 3 下回第 1 页顶部！
                if page_bests.get(1, (0.0, ""))[1] == "演出計画":
                    self._swap_sub_scroll_step = 3
                    rt.device.swipe(535, 500, 535, 860, duration=0.52)
                    rt.sleep(0.95)
                    return DONE
                self._swap_sub_scroll_step = 3
                for _ in range(3):
                    rt.device.swipe(535, 480, 535, 980, duration=0.35)
                    rt.sleep(0.35)
                rt.sleep(0.45)
                return DONE

        if worst_owned is not None and best_sub is not None and best_sub[0] >= worst_owned[0] + 40.0:
            out_full = f"{worst_owned[1]['name']}{'+' * int(worst_owned[1].get('upgrade') or 0)}"
            in_full = f"{best_sub[1]['name']}{'+' * int(best_sub[1].get('upgrade') or 0)}"
            logger.info(
                "TOPS S%d スキルカード入れ替え：尝试将『%s』(%.0f) 换成『%s』(%.0f)",
                self.state.section,
                out_full,
                worst_owned[0],
                in_full,
                best_sub[0],
            )
            self._swap_skipped_section = self.state.section  # 同一节最多尝试一次废卡替换，若因重复报错回来直接スキップ
            self._expected_swap_in_base = split_card_name(best_sub[1]["name"])[0]
            self._pending_swap_pair = (out_full, in_full, False)
            rt.device.tap(*worst_owned[1]["center"])
            rt.sleep(0.35)
            rt.device.tap(*best_sub[1]["center"])
            rt.sleep(0.40)
            rt.device.tap(*hit.fields["swap_btn"])
            rt.sleep(0.45)
            self._mark_acted(rt, "TOPS_CARD_SWAP")
            return DONE

        logger.info("TOPS S%d スキルカード入れ替え：无需换卡 → 点「スキップ」", cur_sec)
        rt.device.tap(*hit.fields["skip_btn"])
        self._mark_acted(rt, "TOPS_CARD_SWAP")
        return DONE

    # ---------------------------------------------------------------- 商店换卡页（SKILL_CARD_CHANGE / 飲料溢出页 PDRINK_MAX）
    def on_skill_card_change(self, rt, f, hit):
        if self._just_acted(rt, "SKILL_CARD_CHANGE", 1.5):
            return STAY
        pending = getattr(self, "_pending_bought_card_text", None)
        if not pending:
            from hiro.vision.ocr import screen_texts

            if getattr(self, "_unexpected_change_section", None) == self.state.section:
                raise ResumeBlocked("同关再次误入换卡，停止重复取消")
            cancel = [
                t.rect.center
                for t in screen_texts(f.img)
                if "キャンセル" in t.text and 145 <= t.rect.center.x <= 275 and 1110 <= t.rect.center.y <= 1200
            ]
            if len(cancel) != 1:
                raise ResumeBlocked("换卡页未核实取消按钮")
            self._unexpected_change_section = self.state.section
            logger.info("TOPS：误入スキルカードチェンジ页 → 点「キャンセル」返回")
            rt.device.tap(int(cancel[0].x), int(cancel[0].y))
            self._mark_acted(rt, "SKILL_CARD_CHANGE")
            return DONE

        from hiro.vision import deck
        from hiro.vision.ocr import screen_texts

        pr_str, _, card_nm = pending.partition(":")
        dlg = deck.read_card_dialog(f.img, deck.REMOVAL_GRID)
        cards = dlg.get("cards") or []
        owned = {c.get("name") for c in self.state.deck}
        allowed = (set(JUNK_CARD_NAMES) | set(NON_EXILE_POISON_NAMES)) & owned
        eligible = [c for c in cards if split_card_name(c.get("name") or "")[0] in allowed]
        idx = choose_card_to_delete(eligible, state=self.state)
        scrolled_recently = _now(rt) - getattr(self, "_change_scroll_ts", -99.0) < 4.5
        if idx is None and len(cards) >= 8 and not scrolled_recently:
            self._change_scroll_ts = _now(rt)
            logger.info("TOPS S%d 商店换卡『%s』：首屏未命中可换出废卡，上滑扫描下半屏", self.state.section, card_nm)
            rt.device.swipe(360, 960, 360, 520, duration=0.35)
            rt.sleep(0.55)
            return DONE
        if idx is None:
            logger.info(
                "TOPS S%d 商店换卡『%s』：未找到可换出废卡（保护核心卡）→ 点「キャンセル」", self.state.section, card_nm
            )
            self._pending_bought_card_text = None
            self._pending_change_out_card = None
            rt.device.tap(212, 1159)
            self._mark_acted(rt, "SKILL_CARD_CHANGE")
            return DONE

        target = eligible[idx]
        out_name = target.get("name") or ""
        rt.device.tap(*target["center"])
        rt.sleep(0.35)
        cur = rt.device.screenshot()
        selected = deck.read_card_dialog(cur, deck.REMOVAL_GRID).get("selected_card") or {}
        if split_card_name(selected.get("name") or "")[0] != split_card_name(out_name)[0]:
            logger.warning("商店换卡选中项与计划不符，取消")
            self._pending_bought_card_text = None
            self._pending_change_out_card = None
            rt.device.tap(212, 1159)
            self._mark_acted(rt, "SKILL_CARD_CHANGE")
            return DONE
        texts = screen_texts(cur, (340, 1080, 380, 140))
        chg_btn = next(
            ((int(t.rect.center.x), int(t.rect.center.y)) for t in texts if "チェンジ" in t.text),
            (521, 1159),
        )
        self._pending_change_out_card = out_name
        logger.info(
            "TOPS S%d 商店换卡：选中『%s』换入『%s』(-%sP) → 点「チェンジ」",
            self.state.section,
            out_name,
            card_nm,
            pr_str,
        )
        rt.device.tap(*chg_btn)
        rt.sleep(0.45)
        self._mark_acted(rt, "SKILL_CARD_CHANGE")
        return DONE

    def on_pdrink_max(self, rt, f, hit):
        from hiro.produce import drink_swap
        from hiro.vision.items import read_pdrink_max
        from hiro.vision.ocr import screen_texts

        info = read_pdrink_max(f.img) or {}
        held = info.get("held") or []
        incoming = info.get("incoming") or {}
        inc_key = incoming.get("drink_id") or incoming.get("name") or ""
        inc_score = score_drink(inc_key) if inc_key else 145.0

        scored_held: list[tuple[float, int, str]] = []
        n_slots = len(held) if held else max(len(self.state.drinks), 3)
        for i in range(n_slots):
            h = held[i] if i < len(held) else {}
            d_key = h.get("drink_id") or h.get("name") or (self.state.drinks[i] if i < len(self.state.drinks) else "")
            scored_held.append((score_drink(d_key) if d_key else 130.0, i, d_key or f"slot{i}"))

        worst_sc, worst_idx, worst_nm = (
            min(scored_held, key=lambda x: (x[0], x[1])) if scored_held else (100.0, 0, "slot0")
        )
        logger.info(
            "TOPS 饮料所持上限（PDRINK_MAX）：新饮料『%s』(%.0f) vs 最弱持有[%d]『%s』(%.0f)",
            incoming.get("name") or inc_key or "unknown",
            inc_score,
            worst_idx,
            worst_nm,
            worst_sc,
        )
        if inc_key and scored_held and inc_score + 3.0 < worst_sc:
            cbs = drink_swap.checkboxes(f.img)
            texts_all = screen_texts(f.img, (40, 200, 640, 1040))
            hy = next((int(t.rect.center.y) for t in texts_all if "手持ち" in t.text), 500)
            new_checked = any(on for y, on in cbs if y < hy)
            keep_btn = next(
                (
                    (int(t.rect.center.x), int(t.rect.center.y))
                    for t in texts_all
                    if "残す" in t.text and t.rect.center.y > hy
                ),
                None,
            )
            if not new_checked and keep_btn is not None:
                logger.info(
                    "TOPS PDRINK_MAX：新饮料评分更低（%.0f < %.0f），保留原有 3 瓶点「残す」", inc_score, worst_sc
                )
                rt.device.tap(*keep_btn)
                rt.sleep(0.5)
                return DONE

        res = drink_swap.resolve_overflow(
            worst_idx,
            held=held or None,
            incoming=incoming or None,
            shoot=rt.device.screenshot,
            click=rt.device.tap,
            swipe=lambda x1, y1, x2, y2: rt.device.swipe(x1, y1, x2, y2, duration=0.5),
        )
        if res.ok:
            kept: list[str] = []
            for i in range(n_slots):
                if i == worst_idx:
                    continue
                did = (held[i].get("drink_id") if i < len(held) else None) or (
                    self.state.drinks[i] if i < len(self.state.drinks) else None
                )
                if did:
                    kept.append(str(did))
            if incoming.get("drink_id"):
                kept.append(str(incoming["drink_id"]))
            if kept:
                self.state.drinks = kept[:3]
                self.state.save(self.state_path)
        return DONE

    def on_pdrink_max_confirm(self, rt, f, hit):
        from hiro.vision.ocr import screen_texts

        texts = screen_texts(f.img, (200, 1050, 480, 180))
        btn = next(((int(t.rect.center.x), int(t.rect.center.y)) for t in texts if "決定" in t.text), (521, 1158))
        rt.device.tap(*btn)
        return DONE

    # ---------------------------------------------------------------- 最终等级结算页
    def on_final_result(self, rt, f, hit):
        if self._just_acted(rt, "TOPS_FINAL_RESULT", 3.0):
            return STAY
        grade = hit.fields.get("grade")
        total_score = hit.fields.get("total_score")
        if self._s10_passed:
            grade = 1
        elif grade is not None and (not 1 <= grade <= 10 or (grade == 1 and self.state.section < 10)):
            logger.warning("TOPS 结算等级与关卡不符，保留未识别状态")
            grade = None

        shot = self.runs_dir / f"run{self.state.run_no}_result_{grade or 'x'}kyu.png"
        if getattr(f, "img", None) is not None:
            cv2.imwrite(str(shot), f.img)

        # 结算动画期间可能重复判页。允许再次点下一步，但同一局只能计数一次。
        if self._counted_final_run != self.state.run_no:
            folder = self.core.s.trace.dir if self.core is not None else self.runs_dir
            record = {
                "run": self.state.run_no,
                "section": self.state.section,
                "grade": grade,
                "score": total_score,
                "idol_id": self.state.idol_id,
                "formation": self.state.formation_no,
                "plan": self.state.plan,
            }
            path = folder / f"tops-result-{self.state.run_no:04d}.json"
            try:
                tmp = path.with_suffix(".tmp")
                tmp.write_text(json.dumps(record, ensure_ascii=False), encoding="utf-8")
                tmp.replace(path)
            except OSError as e:
                outcome.degraded("TOPS 成绩记录", str(e))
            self.state.settled = True
            self.state.save(self.state_path)
            self._counted_final_run = self.state.run_no
            self.runs_done += 1
            self.next_run_no = self.state.run_no + 1
            level = f"{grade} 级" if grade else "等级未识别"
            result = f"第 {self.runs_done}/{self.max_runs} 局 · {level}"
            if total_score is not None:
                result += f" · {total_score:,} 分"
            progress.report(result, page="TOPS_FINAL_RESULT")
            self._append_run_log(
                f"本局最终结算：**{grade or '?'} 級**，合計 TOPS スコア：`{total_score}`（截图 `{shot}`）"
            )
            self._sync_state_md(
                f"Run {self.state.run_no} 结算：{grade or '?'} 級（合計 {total_score} Pt，截图 {shot}）"
            )

        is_true_victory = self._s10_passed or (
            self.state.section >= 10
            and grade is not None
            and grade <= self.target_grade
            and (total_score is None or int(total_score) >= 10_000_000)
        )
        if is_true_victory:
            self.achieved_grade = grade or 1
            victory_shot = self.runs_dir / "victory_1kyu_final.png"
            if getattr(f, "img", None) is not None:
                cv2.imwrite(str(victory_shot), f.img)
            self.state.save(self.runs_dir / "victory_1kyu_state.json")
            logger.info(
                "🏆 达成目标！Run %d 实机通关 TOPS 第 10 关取得 %s 級！（合計 %s Pt）",
                self.state.run_no,
                self.achieved_grade,
                total_score,
            )
            self.finished = True
            return END

        if self.runs_done >= self.max_runs:
            logger.info("已完成设定局数上限 %d 局（最近一局 %s 級），暂停等待检查", self.runs_done, grade)
            self.finished = True
            return END

        logger.info(
            "Run %d 止步 %s 級（合計 %s Pt）→ 点「次へ」自动开启 Run %d 继续挑战",
            self.state.run_no,
            grade,
            total_score,
            self.next_run_no,
        )
        self._selected_idol = None
        self._formation = None
        self._started = False
        # 重置 state_path 以免重启时误读上一局残局
        if self.state_path.is_file():
            self.state_path.unlink()
        rt.device.tap(*(hit.fields.get("next_pos") or (360, 1160)))
        self._mark_acted(rt, "TOPS_FINAL_RESULT")
        return DONE

    def _desktop_page(self, page: str) -> None:
        """桌面新任务不接管未知存档。仅在页面或关卡变化时更新进度。"""
        if self._started and page in {"TOPS_PREP_1", "TOPS_PREP_2"}:
            raise ResumeBlocked("当前是新局准备页，与中断记录不符，已暂停")
        if not self._started and page not in {
            "home",
            "TOPS_CONTEST",
            "TOPS_TOP",
            "TOPS_SPLASH",
            "TOPS_RESUME",
            "TOPS_DATA_DISCARD",
            "TOPS_PREP_1",
            "TOPS_PREP_2",
            "TOPS_PREP_3",
            "TOPS_FINAL_RESULT",
        }:
            raise ResumeBlocked(
                "检测到进行中的 TOPS 对局，请选「继续上局」或在奖励、选课、商店或突破页选「接管当前局」"
            )
        if page == "TOPS_FINAL_RESULT" and not self._started and not self.runs_done:
            raise ResumeBlocked("请先退出上局结算，再从首页开始 TOPS")
        if page != "TOPS_FINAL_RESULT":
            status = f"第 {self.runs_done + 1}/{self.max_runs} 局"
            if self._started:
                status += f" · 第 {self.state.section} 关"
                if self.state.screen_only:
                    status += " · 画面接管"
            if (page, status) != self._last_progress:
                progress.report(status, page=page)
                self._last_progress = (page, status)

    def handlers(self) -> dict[str, Any]:
        hs = {
            "home": self.on_home,
            "TOPS_CONTEST": self.on_contest,
            "TOPS_DATA_DISCARD": self.on_data_discard,
            "TOPS_RESUME": self.on_resume,
            "TOPS_TOP": self.on_tops_top,
            "TOPS_PREP_1": self.on_prep_1,
            "TOPS_PREP_2": self.on_prep_2,
            "TOPS_PREP_3": self.on_prep_3,
            "TOPS_REROLL_CONFIRM": self.on_reroll_confirm,
            "TOPS_CARD_SELECT_CONFIRM": self.on_reroll_confirm,
            "TOPS_REWARD": self.on_reward,
            "TOPS_LESSON_SELECT": self.on_lesson_select,
            "TOPS_LESSON": self.on_lesson,
            "TOPS_LESSON_RESULT": self.on_lesson_result,
            "TOPS_SETUP": self.on_setup,
            "TOPS_SETUP_EXIT_CONFIRM": self.on_setup_exit_confirm,
            "TOPS_SETUP_HEAL_CONFIRM": self.on_setup_heal_confirm,
            "TOPS_SETUP_ENHANCE": self.on_setup_enhance,
            "SKILL_CARD_ENHANCE": self.on_setup_enhance,
            "TOPS_SETUP_CUSTOMIZE": self.on_setup_customize,
            "TOPS_SETUP_CUSTOMIZE_MENU": self.on_setup_customize_menu,
            "TOPS_SETUP_CUSTOMIZE_CONFIRM": self.on_setup_customize_confirm,
            "TOPS_SETUP_ACTION_CONFIRM": self.on_setup_action_confirm,
            "TOPS_EXAM_BRIEFING": self.on_exam_briefing,
            "TOPS_SPLASH": self.on_splash,
            "TOPS_EXAM": self.on_exam,
            "EXAM_CARD_MOVE": self.on_card_move_entry,
            "TOPS_EXAM_RESULT": self.on_exam_result,
            "TOPS_RETRY_CONFIRM": self.on_retry_confirm,
            "TOPS_RETRY_TICKET_CONFIRM": self.on_retry_ticket_confirm,
            "TOPS_BREAKTHROUGH": self.on_breakthrough,
            "SKILL_CARD_REMOVAL": self.on_card_removal,
            "SKILL_CARD_CHANGE": self.on_skill_card_change,
            "SKILL_CARD_CHANGE_2": self.on_skill_card_change,
            "TOPS_FREE_CUSTOMIZE": self.on_free_customize,
            "TOPS_FREE_CUSTOMIZE_SKIP_CONFIRM": self.on_free_customize_skip_confirm,
            "TOPS_CARD_SWAP": self.on_card_swap,
            "TOPS_CARD_SWAP_CONFIRM": self.on_card_swap_confirm,
            "TOPS_CARD_SWAP_SKIP_CONFIRM": self.on_card_swap_skip_confirm,
            "PDRINK_MAX": self.on_pdrink_max,
            "PDRINK_MAX_CONFIRM": self.on_pdrink_max_confirm,
            "TOPS_FINAL_RESULT": self.on_final_result,
        }

        def track(page: str, fn):
            def h(rt, f, hit):
                if getattr(self, "desktop", False):
                    self._desktop_page(page)
                if self._acted is not None and self._acted[0] != page:
                    self._acted = None
                return fn(rt, f, hit)

            return h

        return {k: track(k, v) for k, v in hs.items()}


def _is_game_space_occluded() -> bool:
    """macOS 上其他应用（如 Moonlight）进入独立全屏桌面空间时，学マス主窗口 onscreen=False，Catalyst Metal/UIKit 暂停响应触摸。"""
    try:
        from hiro.devices.maatools import _game_windows

        wins = [w for w in _game_windows() if w.get("h", 0) >= 200]
        if wins and not any(w.get("onscreen") for w in wins):
            return True
    except Exception:  # noqa: BLE001
        pass
    return False


def _wrap_space_occlusion_guard(device, tp: TopsPlay) -> None:
    """当学マス所在桌面空间被其他全屏空间遮挡时原地静默等待，不抢用户焦点、不空耗重试次数；空间恢复后刷新分辨率并无缝继续。"""
    orig_tap = device.tap
    orig_swipe = device.swipe

    def _wait_visible() -> None:
        from hiro.devices.active import sleep
        from hiro.runtime.loop import TakeoverInterrupted

        if not _is_game_space_occluded():
            return
        logger.warning(
            "检测到学マス所在桌面空间未显示（其他全屏空间正在使用，onscreen=False），原地暂停等待切回桌面空间（不抢焦点）..."
        )
        tp._sync_state_md("等待桌面空间恢复可见（检测到全屏空间占用，onscreen=False，自动待机中）")
        waited = 0
        while _is_game_space_occluded():
            sleep(4.0)
            waited += 4
            if waited % 120 == 0:
                logger.info("仍在等待学マス所在桌面空间恢复可见（已等待 %ds）...", waited)
        sleep(0.8)
        tp._sync_state_md("桌面空间已恢复可见，重新识别画面")
        # 等待期间可能已跨日、切页或有人接手。旧画面算出的点击和拖动一律作废。
        raise TakeoverInterrupted()

    def guarded_tap(x: int, y: int) -> None:
        _wait_visible()
        return orig_tap(x, y)

    def guarded_swipe(x1: int, y1: int, x2: int, y2: int, **kw) -> None:
        _wait_visible()
        return orig_swipe(x1, y1, x2, y2, **kw)

    device.tap = guarded_tap
    device.swipe = guarded_swipe


def run(args) -> int:
    from hiro.cli.home import hiro_home
    from hiro.cli.jobs import tops_checkpoint, tops_device_key
    from hiro.contracts import TraceWriter
    from hiro.devices import active, device_name, open_device, prepare_task_device
    from hiro.loop.session import Session
    from hiro.produce.hif import HifCore
    from hiro.runtime import play
    from hiro.runtime.loop import Runtime

    session = Session(TraceWriter(name=args.trace or "tops-play", meta={"tops_device": tops_device_key(hiro_home())}))
    session.state.produce = dict(session.state.produce or {}, mode="tops")
    HifCore.session, HifCore.use_llm, HifCore.llm_spec = session, False, None
    core = HifCore(scenario="qualify", idol="")

    resume_from = None
    if args.resume_job:
        resume_from = tops_checkpoint(hiro_home(), skip=Path(args.scratch_dir).parent.name)
        if resume_from is None or resume_from.parent.parent.name != args.resume_job:
            return outcome.stop_for(ResumeBlocked("账号或 TOPS 中断记录发生变化，请重新确认"))
    tp = TopsPlay(
        core,
        scratch_dir=Path(args.scratch_dir),
        max_runs=args.max_runs,
        target_grade=args.target_grade,
        desktop=args.desktop,
        resume_from=resume_from,
        route=args.tops_route,
        allow_retry=not args.desktop or args.tops_retry,
    )
    device = open_device()
    from hiro.runtime import interrupts as _interrupts

    tops_interrupts = tuple(
        fn
        for fn in _interrupts.DEFAULT
        if getattr(fn, "__name__", "")
        not in ("retry_end_confirm", "customize_confirm", "reroll_confirm", "decision_confirm")
    )

    lease = None
    try:
        lease = prepare_task_device(device, owner_prefix="tops")
        if (err := play.fit_dmm_window(device, session)) is not None:
            return outcome.stop_for(ResumeBlocked(err))
        if device_name() == "maatools":
            _wrap_space_occlusion_guard(device, tp)
        if args.tops_takeover:
            try:
                tp.take_over(device)
            except ResumeBlocked:
                # 校验失败尚未点击。仅这种情况允许继续查找上一局的记录。
                (tp.scratch_dir / "takeover_rejected").touch()
                raise
        rt = Runtime(
            raw_device=device,
            classify=tops_classify,
            handlers=tp.handlers(),
            advance=play.advance,
            interrupts=tops_interrupts,
            session=session,
            dialog_words=("ジュエル", "有償", "課金"),
            idle_stop_s=IDLE_STOP_S,
            rescue=False,
        )
        active.use(rt)
        play.segment_with_date_changes(
            rt,
            session,
            new=None,
            resume=lambda: setattr(tp, "_acted", None),
            play_until=lambda: rt.run(until=lambda: tp.finished),
        )
        return 0
    except (ResumeBlocked, DeviceError) as e:
        tp._sync_state_md(f"运行暂停（{type(e).__name__}）：{e}")
        return outcome.stop_for(e)
    finally:
        active.use(None)
        try:
            device.close()
        finally:
            if lease is not None:
                lease.release()
        logger.info("tops_play 结束：已完成 %d 局，达成等级=%s", tp.runs_done, tp.achieved_grade)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="TOPS（初星プロデューサー等級試験）全自动通关主循环")
    from hiro.cli.home import hiro_home

    ap.add_argument("--scratch-dir", default=hiro_home() / "tops", help="运行日志与状态保存目录")
    ap.add_argument("--max-runs", type=int, help="单次启动最多连续挑战局数")
    ap.add_argument("--target-grade", type=int, default=1, help="目标等级（1 = 通关 Section 10 取得 1 級）")
    ap.add_argument("--trace", default=None)
    ap.add_argument("--no-seed-run5", action="store_true", help=argparse.SUPPRESS)  # 兼容旧启动脚本
    ap.add_argument("--desktop", action="store_true", help="桌面任务，核对编成")
    ap.add_argument("--tops-takeover", action="store_true", help="从当前画面接管")
    ap.add_argument("--resume-job", help="续打已确认的 TOPS 中断任务")
    ap.add_argument("--tops-route", choices=tuple(tops_routes.ROUTES), help="新局考试路线")
    ap.add_argument("--tops-retry", action="store_true", help="桌面任务允许再挑战")
    ap.add_argument("--no-llm", action="store_true", default=True)
    logging.basicConfig(level=logging.INFO, format="[%(asctime)s] [%(levelname)s] [%(name)s] %(message)s")
    args = ap.parse_args(argv)
    if args.tops_takeover and (not args.desktop or args.resume_job):
        ap.error("画面接管只用于独立桌面任务")
    if args.max_runs is None:
        args.max_runs = 1 if args.desktop else 12
    if args.desktop and not 1 <= args.max_runs <= 10:
        ap.error("桌面端 TOPS 最多挑战 1 至 10 局")
    return run(args)


if __name__ == "__main__":
    raise SystemExit(outcome.main(main))
