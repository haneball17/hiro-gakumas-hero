# 部分逻辑基于 KAA（kotones-auto-assistant，GPL-3.0）
"""考试执行器：替代 KAA 的 do_cards。截图 → 等画面稳定 → 读局面（ExamStateSource 插件）→ 出招（ExamAdvisor 插件）→ 点击 → 核对画面变了。

只放「和局面从哪来、怎么决策无关」的执行部分：帧（HUD / 手牌 / 饮料定位）、等稳（轻量签名 + 舞台空白推进）、弹窗处理（危险弹窗只点
キャンセル、开局设置框按用户设置）、出牌（第一下没被接收补点、SELECT 确认）、喝饮料（演出中没响应重点）、过时帧检查、执行后等变化、
回合自动结束核对（D34）、防空转（同一画面反复点、同一局面同一动作）。

局面与决策走插件（hiro.plugins）：
- ExamStateSource.read(frame, memory) → (BattleState | None, 原因)；默认实现（hiro.defaults.exam_state）= 画面识别 + 记账。
  存档读取 / 模拟器续推是私有实现，不在本仓库。
- ExamAdvisor.decide(state, memory, previews, legal) → Decision（契约）；默认实现（hiro.defaults.advisor）= 社区规则 + LLM。
"""

import json
import logging
import os
import time
from collections.abc import Callable
from contextlib import contextmanager
from dataclasses import replace
from pathlib import Path
from typing import Any, cast

from hiro import master, outcome
from hiro.brain.battle import BattleBrain
from hiro.brain.cards import card_view, drink_view
from hiro.brain.rules import Decision
from hiro.brain.state import BattleState, ExamMemory
from hiro.contracts import Action, ExecutionResult
from hiro.contracts import Decision as DecisionContract
from hiro.devices.active import Loop, device, page_name, sleep
from hiro.devices.active import clock as active_clock
from hiro.exec import schedule_probe
from hiro.loop.errors import HandBack, ResumeBlocked
from hiro.perception.lesson import _read_int
from hiro.produce import ops
from hiro.progress import report as report_progress
from hiro.recorder import Recorder
from hiro.vision.hif import EXAM_CACHE, hand_cards
from hiro.vision.ocr import Box, Text, find_text, screen_texts
from hiro.vision.textnorm import contains  # OCR 容错匹配（用户 11-21）
from hiro.vision.ui_templates import box, tap, tpl

logger = logging.getLogger(__name__)

SKIP_BUTTON = Box(621, 739, 706, 824)  # 与 KAA do_cards 相同的跳过回合位置（720x1280）
STABLE_GAP = 0.4  # 两次读取间隔；两次一致才算稳定
CHANGE_TIMEOUT = 8.0  # 执行后等画面变化的最长时间
LIVE_WAIT_S = 2.0  # 存档暂时对不上（文件正在写、存档落后画面不止一步）时最多等这么久，之后走截图兜底
# 立即走截图、不等的情况：存档停在卡牌结算中（同一回合内不会重写）、存档手牌比画面差 1 张（刚出完牌还没写）
NO_WAIT = ("save_playing", "hand_count_1", "sim_error", "hand_cards", "save_stale")
CHANGE_POLL = 0.2  # 等变化时的轮询间隔（每轮一张截图 + 一次 HUD 读取）
DIALOG_SETTLE = 2.0  # 处理弹窗后等画面稳定的上限
STABLE_WAIT_S = 6.0  # 画面一直不稳定时最多等这么久，之后用单帧出决策（第十八局 12 次等满 10s，见 _stable_frame）
EXAM_STALL_LIMIT = 5  # 本局第几次考试没有进展就停机（每次交回主循环重新判页、能接着打就接着打）
EXAM_GAP_S = 300.0  # 考试循环两拍之间隔这么久 = 进程 / 系统被卡住（N225；同 runtime.loop.EXEC_GAP_S，比单次 LLM / 慢截图长）：不算没进展
EXAM_STALL_REPEAT = 2  # 同一场考试连续几次没有进展（交回重进之后一个动作也没生效、残りターン 也没变）就直接停机
EXAM_STALL_S = 180.0  # 考试里这么久没有进展（没有一个动作生效、残りターン 也没变）就退出 run_exam，交回主循环（主循环有自己的看门狗）。
# 偶像之路不合格名次页认不出「结束」时 run_exam 空转 5 分钟没日志（Mac 稳定性测试 11-14）；不看画面变不变：名次页背景是动的
SLOW_DIALOG_AFTER = 5.0  # 画面不像考试帧超过这么久（回合切换动画约 2–3s 不算），弹窗检查才退回整帧 OCR（横屏 LIVE 开始提示等没有标题条的页面）
# 画面离开考试（12-04 千奈选拔①：考试里开着「所持スキルカード」一览，考试循环自己的弹窗清单里没有它）：画面不像考试帧超过 LEFT_EXAM_AFTER 秒后，
# 每 LEFT_EXAM_EVERY 秒问一次主循环的判页；连续 LEFT_EXAM_CONFIRM 次判成同一个考试外的页面就不再自己等（以前等满 EXAM_STALL_S 才交回）：
# 考试结果类页面按考试结束（交给收尾），其他页面交回主循环（HandBack）处理，回到考试画面后重进、读回本场记忆
LEFT_EXAM_AFTER = 4.0
LEFT_EXAM_EVERY = 1.5
LEFT_EXAM_CONFIRM = 2
# 只认明确在考试外的培育流程页。主判页在考试帧上会误判：本地 3000 张考试决策帧里 PRACTICE 377、commu 28、DIALOG 19、
# TOWER_RANKING 3、ACQUIRE 2、SELECT_CARD 1（离线评估 12-05），这些一律不算离开。
# 删卡 / 强化页（SKILL_CARD_REMOVAL / ENHANCE）不算：考试里卡效果 / 饮料弹的选卡页和它们同一个布局（N280，12-07 初星黒酢的「移動」页
# 被判成删卡页交回主循环，按删卡规则选了一张），考试结束也不会直接跳到这两页
LEFT_EXAM_PAGES = frozenset({
    "ACTION_SELECT", "home", "PRODUCE_END", "CONSULT", "HIF_ROUND_INTERVAL", "ALLOWANCE", "STUDY", "OUTING",
    "SELECT_PITEM", "SELECT_DRINK", "DECK_LIST",
})  # fmt: skip
EXAM_END_PAGES = frozenset({"HIF_EXAM_RESULT", "HIF_FINALS_RANKING"})  # 考试已经结束、ended 没认出来


def _hud_int(img, box, kaa_box) -> int | None:
    """H.I.F 考试 HUD 数字：用识别层的读数（hiro.vision.hif，与 read_hif_exam 同一读法，约 10ms）；读不到再退回 KAA。
    实机（2026-10-31 选拔①）KAA 的 _read_int 在同一帧读出剩余回合 0、体力 None，识别层读出 10、33。"""
    from hiro.vision import hif

    try:
        v = hif._digits(img, box)
    except Exception:  # 识别异常不能打断考试
        v = None
    return v if v is not None else _read_int(img, kaa_box)


_DRINK_CACHE = None  # 饮料栏区域缓存（考试中饮料栏很少变，命中时约 1ms）


def _drinks(img) -> list[tuple[master.Drink, tuple]]:
    """饮料栏 → [(master.Drink, (x, y, w, h))]，从左到右。用识别层的素材包原版图标（hiro.vision.items.read_drink_slots，带区域缓存）；
    认不出的格不给（这一步就不用那瓶）。原来没把握且一瓶没认出时退回 KAA 的饮料匹配，但 KAA 认不出 H.I.F 饮料（实机 2026-10-31），
    73 张实机考试帧里这条退路一次都没触发过，去 KAA 时删掉。"""
    global _DRINK_CACHE
    from hiro.vision.items import DRINK_SIZE, read_drink_slots
    from hiro.vision.region_cache import RegionCache

    if _DRINK_CACHE is None:
        _DRINK_CACHE = RegionCache()
    out = []
    try:
        slots = read_drink_slots(img, cache=_DRINK_CACHE)
        for d in slots:
            if d["state"] != "drink":
                continue
            drink = master.drink_by_asset(d["asset"])
            if drink is None:
                continue
            cx, cy = d["center"]
            out.append((drink, (cx - DRINK_SIZE // 2, cy - DRINK_SIZE // 2, DRINK_SIZE, DRINK_SIZE)))
    except Exception:  # 识别异常不能打断考试
        out = []
    return out


def drink_slot_rect(slot: int) -> tuple | None:
    """饮料栏第 slot 格（从左数）的固定位置，识别不到图标时按存档顺序点这里。"""
    from hiro.vision.items import DRINK_CENTERS, DRINK_SIZE

    if not 0 <= slot < len(DRINK_CENTERS):
        return None
    cx, cy = DRINK_CENTERS[slot]
    return (cx - DRINK_SIZE // 2, cy - DRINK_SIZE // 2, DRINK_SIZE, DRINK_SIZE)


class Frame:
    """一帧考试画面的读取结果。剩余回合 / 体力 / 元气用识别层的 HUD 读数；手牌、饮料的位置用 KAA 定位（点击按它）。"""

    def __init__(self, img):
        from hiro.vision import hif

        self.img = img
        self.t = time.monotonic()  # 这帧截图的时刻（度量截图→点击）
        self.wall_t = time.time()  # 同一时刻的本机时间（数据来源插件比时间用，hiro.defaults.exam_bridge）
        self.remaining = _hud_int(img, hif.BOX_TURNS, box("InProduce.InLesson.BoxRemainingTurns"))
        self.hp = _hud_int(img, hif.BOX_HP, box("InProduce.InLesson.BoxHp"))
        self.genki = _hud_int(img, hif.BOX_GENKI, box("InProduce.InLesson.BoxGenki"))
        self.cards = hand_cards(img, cache=EXAM_CACHE)  # 位置 / 能不能打 / 卡面认出的卡（hiro.vision.hif.hand_cards）
        self.drinks: list[tuple[master.Drink, tuple]] = _drinks(img)
        self._hand: list[dict] | bool | None = False  # 识别层手牌，按需读（见 hand）

    @property
    def hand(self) -> list[dict] | None:
        """识别层手牌（hiro.vision.hif.read_hand：卡面 + 卡名栏核对，带强化次数与预计得分徽章），与 KAA 定位同一组卡名首字母框，
        槽位一一对应。只在决策时读（带区域缓存）；与 KAA 张数不一致（动画中）或读取异常时为 None。"""
        if self._hand is False:
            try:
                from hiro.vision.hif import EXAM_CACHE, read_hand

                hand, _ = read_hand(self.img, cache=EXAM_CACHE)
                self._hand = hand if len(hand) == len(self.cards) else None
            except Exception:  # 识别异常不能打断考试：退回 KAA
                self._hand = None
        return self._hand

    def hand_views(self) -> list:
        """手牌 CardView：识别层可用时用它（强化次数、徽章），否则用 KAA（只有基础版）。"""
        if self.hand is not None:
            from hiro.vision.observe import battle_observation

            return battle_observation({"hand": self.hand})["hand"]
        return [
            card_view(i, c.card if c else None, available=bool(c and c.available)) for i, c in enumerate(self.cards)
        ]

    @property
    def signature(self) -> tuple:
        hand = tuple((c.card.name if c and c.card else None, c.available if c else None) for c in self.cards)
        return (self.remaining, self.hp, self.genki, hand, tuple(d.name if d else None for d, _ in self.drinks))


# ---------------------------------------------------------------- 分段计时
# 每步（上一步执行完 → 这一步执行完）各段耗时累加到 PHASES，写 trace 时取出清零（timings_ms 里 phase_* 各项）。
PHASES: dict[str, float] = {}


@contextmanager
def _phase(name: str):
    t = time.monotonic()
    try:
        yield
    finally:
        PHASES[name] = PHASES.get(name, 0.0) + (time.monotonic() - t) * 1000


# 读帧 → 点击之间的阶段（一步「截图→点击」由这些组成）。重新决策（决策帧过时）/ 等存档重来时，这一轮的耗时挪进 redo，
# 不和最终那一轮的同名阶段相加（第二十四局：累加后好几步「截图→点击 − 各阶段」是负数，分不清预演和读帧）
DECIDE_PHASES = ("save_read", "settle_playing", "live_game", "reconcile", "preview", "badges", "track_state", "screen_rebuild",
                 "screen_read", "observe", "tap_check")  # fmt: skip


def _move_to_redo(extra_ms: float = 0.0) -> None:
    """这一轮决策作废（continue）：本轮的读帧 / 预演 / 核对耗时记进 PHASES["redo"]，次数记进 redo_n。"""
    PHASES["redo"] = PHASES.get("redo", 0.0) + extra_ms + sum(PHASES.pop(k, 0.0) for k in DECIDE_PHASES)
    PHASES["redo_n"] = PHASES.get("redo_n", 0.0) + 1


def _take_phases() -> dict[str, float]:
    out = {f"phase_{k}": round(v, 1) for k, v in PHASES.items()}
    PHASES.clear()
    return out


# ---------------------------------------------------------------- 局部 OCR（不做整帧 OCR）
# 实测（第十六局本战帧，离线）：kotonebot 整帧 OCR 2.8–5.2s；Vision 整帧 0.5–0.9s；手牌下方条带 0.05–0.2s；弹窗区 0.2–0.5s。
SELECT_BAND = (1040, 1200)  # 手牌下方「SELECT」标签（实测 y≈1120）
DIALOG_BAND_BOTTOM = 1240  # 弹窗按钮行实测 y≈1160（定制页「実行する」y≈1081）


def _roi_texts(img, y1: int, y2: int) -> list[Text]:
    """img[y1:y2] 整行宽的 OCR（hiro.vision.ocr.screen_texts），返回整帧坐标。img 为 None（测试替身）或识别异常时返回空。"""
    if img is None:
        return []
    try:
        return screen_texts(img, (0, y1, img.shape[1], y2 - y1))
    except Exception:  # 识别异常不能打断考试
        logger.warning("局部 OCR 出错（y %d–%d）", y1, y2, exc_info=True)
        return []


def _selects(img) -> list[Text]:
    """手牌下方的「SELECT」标签（只识别条带）。"""
    return _select_markers(img, _roi_texts(img, *SELECT_BAND))


def _select_markers(img, boxes: list[Text]) -> list[Text]:
    """SIMD 偶尔把卡名和 SELECT 合框。只用复核过的按钮位置。"""
    hits = [t for t in boxes if _is_select(t.text)]
    if hits or not boxes or img is None:
        return hits
    from hiro.vision.ocr import engine, ocr_line

    if engine() != "simd":
        return hits
    import cv2

    for t in boxes:
        if (
            not t.text.strip().upper().replace(" ", "").endswith("SELECT")
            or t.rect.w < 105
            or not 1080 < t.rect.center.y < 1140
        ):
            continue
        right, y = int(t.rect.x2), int(t.rect.center.y)
        x1, x2, y1, y2 = max(0, right - 94), min(img.shape[1], right + 5), y - 10, y + 25
        crop = img[y1:y2, x1:x2]
        if not crop.size:
            continue
        orange = cv2.inRange(cv2.cvtColor(crop, cv2.COLOR_BGR2HSV), (14, 130, 178), (30, 255, 255))
        if cv2.countNonZero(orange) <= 200:
            continue
        try:
            crop_text = ocr_line(crop)
        except Exception:  # noqa: BLE001  识别出错（辅助进程重启后仍失败）不能打断出牌：这个候选当作读不出
            logger.warning("局部 OCR 出错（SELECT 候选 y %d–%d）", y1, y2, exc_info=True)
            continue
        if _is_select(crop_text):
            hits.append(Text("SELECT", Box(x1, y1, x2, y2)))
    return hits


def _dialog_top(img) -> int | None:
    """有橙色标题条的弹窗 → 标题条上沿 y；没有 → None（像素判据约 20ms，与识别层 read_dialog 同一判据）。
    第十六、十五、十七局考试帧 181 张零误报；7 种弹窗样例（ターン終了 / 使用確認 / ドリンク詳細 / 相談終了 / カスタマイズ / リタイア / 排序）全部命中。"""
    if img is None:
        return None
    try:
        from hiro.vision.pages import dialog_header

        band = dialog_header(img)
    except Exception:
        logger.warning("弹窗标题条判据出错", exc_info=True)
        return None
    return None if band is None else band[0]


_last_dialog_ocr = 0.0
DIALOG_OCR_EVERY = 3.0  # 整帧 OCR 较慢，弹窗兜底检查按时间节流


def _button_text(t: str, text: str) -> bool:
    return ops.button_text(t, text)  # 第二十五局「くはい」：见 hiro.produce.ops.button_text


def _ocr_button(text: str, *, min_y: int, boxes=None) -> list[int] | None:
    """在 OCR 结果（默认现截一帧整帧 OCR）里找按钮文字，找到就点，返回点击位置。"""
    boxes = screen_texts(device.screenshot()) if boxes is None else boxes
    hit = next((t for t in boxes if _button_text(t.text, text) and t.rect.center.y >= min_y), None)
    if hit is None:
        return None
    x, y = int(hit.rect.center.x), int(hit.rect.center.y)
    device.click(x, y)
    return [x, y]


# H.I.F 考试中 KAA 模板认不出的确认框：(标题关键字, 要点的按钮, 按钮最小 y)。都是确认已经做出的决策。
HIF_DIALOGS = (
    ("使用確認", "決定", 1000),  # Pドリンク使用確認：效果对象不存在，仍执行
    ("ターン終了", "はい", 1000),  # 还有可打的牌时跳过回合
    ("ドリンク詳細", "使う", 500),  # 点饮料后的详情框
    ("相談終了確認", "決定", 1000),  # 相談还能买时点「終了」的确认（决策器已决定离开）
    ("横画面で開始", "TAP TO START", 800),  # 选拔赛三场全过后的 LIVE（横屏）开始提示
    ("ボイス再生確認", "決定", 1000),  # 本战开局的语音设置：先交 skip_settings 按用户设置选，读不出才按默认项点
    ("早送り設定", "決定", 1000),  # 本战开局的剧情快进设置：同上
    ("スキップ設定", "決定", 1000),  # 本战开局的演出跳过设置：同上
    ("カスタマイズ確認", "実行する", 1000),  # 定制页已选中一项（决策器已选），按「実行する」
    ("カスタマイズを実行", "決定", 1000),  # 定制的二次确认弹窗「以下のPアイテムにカスタマイズを実行します」
)
DANGER_WORDS = (
    "リタイア",
    "破棄",
)  # 危险弹窗（リタイア / データ破棄）：绝不点确认，只点キャンセル（识别 DIALOG.danger 同一判据）


SELECT_RECHECK_S = 0.8  # SELECT 重点前等画面稳定再核对一次


def _is_select(text: str) -> bool:
    """卡下方的「SELECT」标签。OCR 常读歪：「SELEC1」（main13 R2）、「SELECTCm!」（q15，后面粘了别的字），只认 SELEC 开头的短词。"""
    t = text.strip().upper().replace(" ", "")
    return t.startswith("SELEC") and len(t) <= 10


def _confirm_dialog(boxes, texts) -> bool:
    """按 OCR 结果处理确认框：危险弹窗只点キャンセル；HIF_DIALOGS 里的点对应按钮。返回是否点了。"""
    if any(contains(t, w) for t in texts for w in DANGER_WORDS):
        pos = _ocr_button("キャンセル", min_y=600, boxes=boxes)
        if pos:
            logger.warning("危险弹窗（リタイア / 破棄）→ 只点キャンセル %s", pos)
            sleep(1.0)
            return True
        return False
    # 开局的一次性设置框（演出スキップ設定 / コミュ早送り設定 / ボイス再生確認）：按用户设置选好再点「決定」，不用默认项
    # （第二十五局：重新登录后弹出，以前这里对三者都直接点「決定」，コミュ早送り 留在「早送りしない」）
    from hiro.loop import skip_settings

    if skip_settings.is_skip_settings(texts):
        from hiro.produce.ops import ocr_boxes

        # 调用方给的可能只是弹窗区的局部 OCR（_exam_dialogs），开关在整个弹窗里：重新整帧 OCR 一次
        img = device.screenshot()
        r = (
            skip_settings.handle(
                ocr_boxes(img), shoot=device.screenshot, ocr=ocr_boxes, click=lambda x, y: device.click(x, y)
            )
            if img is not None
            else None
        )
        if r is not None and r["ok"]:
            return True
    # 顺序要紧：确认框叠在详情框上面，先处理上层
    for title, button, min_y in HIF_DIALOGS:
        if any(title in t for t in texts):
            if title == "横画面で開始" and _watch_live():
                return True
            pos = _ocr_button(button, min_y=min_y, boxes=boxes)
            if pos:
                logger.info("H.I.F「%s」→ %s %s", title, button, pos)
                sleep(1.0)
                return True
    return False


def _watch_live() -> bool:
    """HIRO_LIVE=watch：「横画面で開始 / TAP TO START」不替人点，交给 live_mode.watch_wait 停下等人
    （你点开始 = 返回；删等人文件 = 这场不看：返回 False，照常点开始，之后演出由 live_mode 跳过）。"""
    from hiro.runtime import live_mode

    if live_mode.mode() != "watch":
        return False

    def items():
        img = device.screenshot()
        h, w = (img.shape[:2]) if img is not None else (1280, 720)
        return w, h, [(t.text, (int(t.rect.center.x), int(t.rect.center.y))) for t in screen_texts(img)]

    d = live_mode.driver()
    if d.watched and d.last is not None and d.clock() - d.last <= live_mode.NEW_LIVE_GAP_S:
        return True  # 这场已经等过人、你说要看：提示框闪一下又读到也不再通知 / 写等人文件
    d._reset(
        d.clock()
    )  # 新的一场：上一场留下的「这场不看」等不能带过来（--then-main 时选拔、本战两场 LIVE 在一个服务里接连跑）
    if live_mode.watch_wait(items=items) == "user":
        d.watched = True  # 同一场 LIVE 不再在曲目页 / 没曲目页时重复等人、通知
        d.last = d.clock()
        return True
    d.skip_this, d.last = True, d.clock()  # 这场不看：接下来的横屏帧（30 秒内）照这个跳过
    return False


RETAP_MAX = 2  # 同一位置 RETAP_WINDOW_S 内最多再点几次
RETAP_WINDOW_S = 30.0
_RETAP: dict = {"pos": None, "n": 0, "t0": 0.0}
WAIT_INFO: dict = {
    "select": False
}  # 最近一次 _wait_change 里处理过停在选中态的 SELECT（补点 / 取消选中）：局面不一定变了
UNPLAYABLE: dict = {"hit": False}  # 再点上限触发：主循环把本次动作本回合禁用


def _select_retap(sel: Text) -> bool:
    """卡停在选中态（卡下方「SELECT」）但没打出 → 再点一次这张卡。
    上一帧的 SELECT 可能是卡已打出、手牌重排前的残影（q11 选拔③ seq 39：再点落在重排后的 イメトレ 上，多打一张）。
    等一下重新截图，SELECT 还在原位（±30px）才点。"""
    sx, sy = int(sel.rect.center.x), int(sel.rect.center.y)
    sleep(SELECT_RECHECK_S)
    img = device.screenshot()
    again = next(
        (t for t in _selects(img) if abs(t.rect.center.x - sx) <= 30 and abs(t.rect.center.y - sy) <= 30), None
    )
    if again is None:
        logger.info("H.I.F SELECT 已消失或移位（卡已打出 / 手牌重排），不再点")
        return False
    now = time.monotonic()
    if (
        _RETAP["pos"] is not None
        and abs(_RETAP["pos"][0] - sx) <= 30
        and abs(_RETAP["pos"][1] - sy) <= 30
        and now - _RETAP["t0"] <= RETAP_WINDOW_S
    ):
        _RETAP["n"] += 1
    else:
        _RETAP.update(pos=(sx, sy), n=1, t0=now)
    if _RETAP["n"] > RETAP_MAX:
        # 同一张卡反复停在选中态：多半是「使用可能になる条件を満たしていません」（第二十一局选拔① T1 デイドリーミング+，再点 12 分钟）。
        # 点舞台取消选中，交给主循环把这个动作本回合禁用，不当作已打出
        logger.warning(
            "H.I.F 同一张卡连续 %d 次停在选中态（使用条件不满足？）→ 取消选中，本回合禁用该动作", _RETAP["n"]
        )
        device.click(*DESELECT_TAP)
        _RETAP.update(pos=None, n=0, t0=0.0)
        UNPLAYABLE["hit"] = True
        WAIT_INFO["select"] = True
        sleep(0.8)
        return True
    x, y = sx, sy - 110
    logger.info("H.I.F 卡牌停在选中态（SELECT）→ 再点一次 (%d, %d)", x, y)
    device.click(x, y)
    WAIT_INFO["select"] = True
    sleep(1.0)
    return True


def _exam_dialogs(img, *, slow: bool = False, select: bool = True) -> bool:
    """考试中的 H.I.F 弹窗与 SELECT 兜底，只做局部识别：
    1. 画面有橙色标题条（像素判据，约 20ms）才 OCR 弹窗区（标题条到按钮行），按 HIF_DIALOGS / 危险词处理；
    2. 没有弹窗时 OCR 手牌下方条带（约 0.15s）找停在选中态的卡（SELECT），重新核对后再点；
    select=False 时跳过第 2 步（刚出完牌：卡还在选中态 / 飞出动画里，SELECT 是残影）；
    3. slow=True（画面不像考试帧，例如横屏 LIVE 开始提示、定制页这类没有标题条的页面）时，按节流做一次整帧 OCR 兜底。"""
    top = _dialog_top(img)
    if top is not None:
        boxes = _roi_texts(img, max(0, top - 10), DIALOG_BAND_BOTTOM)
        texts = [t.text for t in boxes]
        if _confirm_dialog(boxes, texts):
            return True
        logger.debug("有标题条的弹窗没有匹配项：%s", texts[:8])
        return False
    sel = None
    if select:
        sels = _selects(img)
        _STRIP["img"], _STRIP["sel"] = id(img), sels  # 动画点击（_anim_tap）复用同一张图的条带结果
        sel = next(iter(sels), None)
    if sel is not None:
        return _select_retap(sel)
    if slow:  # 整帧 Vision（约 0.5s；kotonebot 整帧 2–5s，第十八局长尾里 dialogs 一步 7s+）
        return _hif_drink_dialogs(boxes=_roi_texts(img, 0, img.shape[0]) if img is not None else None)
    return False


_STRIP: dict = {"img": None, "sel": []}  # 最近一次条带识别：(图的 id, SELECT 列表)

# ---------------------------------------------------------------- 动画点击推进
# 用户确认（2026-11-02）：考试里的出牌 / 回合开始结束结算 / 饮料 / P 道具触发动画都能点屏幕跳过。
# 动作生效后到下一帧稳定之间，每 ANIM_TAP_EVERY 秒点一次舞台空白处。位置与 DESELECT_TAP 相同（点了最多取消选中，main13 R2 实测），
# 第十五到十七局考试帧上核对过：不在手牌（y≥640）、饮料栏、SKIP（621,739）、左侧状态栏、右侧牌库图标、顶部名次条上。
ANIM_TAP = (360, 330)  # 与 DESELECT_TAP 同一点（舞台空白处）
ANIM_TAP_EVERY = 0.4
_anim = {"last": 0.0, "taps": 0}


SETTLE_FAST_MAX = 4.0  # 等动画结束的上限；超时交回 _stable_frame
SETTLE_SIG_GAP = 0.15  # 两次读数之间等多久（轻量签名本身约 25ms）


def _settle_fast(img, *, on_tick=None, clock=time.monotonic):
    """动作生效后等动画结束，返回稳定的那一帧（Frame）或 None（超时 / 出弹窗 / 读不到，交回 _stable_frame）。
    连续读帧（HUD + 手牌 + 饮料签名，与 _stable_frame 同一判据，HUD 一边读成 None 也算一致），两次一致就直接用第二帧决策，
    不再另做一轮两帧核对；每读一帧之前按 _anim_tap 的规则点一下舞台推进。
    第十九局（eeb60b2）按像素判「静」：可打出的卡在发光，151 步次次等满（settle_timeout 229 次）、上限缩到 1.2s 后再做两帧核对，
    settle 中位仍 5.2s。on_tick：每轮回调（预演提前算读存档）。"""
    start, prev, calm, calm_t = clock(), None, 0, None
    while clock() - start < SETTLE_FAST_MAX:
        if img is None or _dialog_top(img) is not None:
            return None
        _count("settle_iters")
        with _phase("settle_tap"):  # 点舞台推进（含 SELECT 条带 OCR）
            _anim_tap(img)
        if on_tick is not None:
            with _phase("settle_kick"):  # 预演提前算：读存档，存档变了就还原局面、起后台预演
                on_tick()
        # 轻量签名（HUD 三个数 + 手牌字母角标位置，约 25ms；完整 Frame 要 0.15–0.45s，含 KAA 卡名匹配）：
        # 第二十局（负载约 30）一次 Frame 约 0.4s，settle_fast 中位 3.2s 里大半是读帧。连续 SETTLE_CALM 次一致再读一次完整 Frame 交决策
        with _phase("settle_lite"):
            sig = _lite_sig(img)
        now = clock()
        if sig is None:
            _count("settle_sig_none")
            calm, prev, calm_t = 0, None, None
        else:
            same = prev is not None and _lite_same(prev, sig)
            if prev is not None and not same:
                _count(
                    "settle_sig_hud" if sig[1] == prev[1] else "settle_sig_hand"
                )  # 画面还在变：HUD 数字变 / 手牌位置变
            calm = calm + 1 if same else 0
            calm_t = (calm_t if same and calm_t is not None else now) if prev is not None else now
            prev = sig
            # HIRO_SETTLE_CALM_S（默认关）：两次一致的读数相隔达到这么久也算稳（负载高时一轮 0.6–0.9s，3 次读数要 2–3s）
            timed = SETTLE_CALM_S > 0 and calm >= 1 and now - calm_t >= SETTLE_CALM_S
            # HIRO_SETTLE_MIN_S（默认关）：一致的读数还要持续这么久才算稳。截图很快的后端（DMM PrintWindow 约 0.19s，MuMu adb 约 1.3s）
            # 3 次读数不到 1 秒，会落在两段动画之间的停顿里：回合还没切完就决策，点之前发现回合变了（dmm1m-r3 190 次决策 23 次过时、
            # 重决策平均 12.5s；MuMu 第十八 / 二十一局 0–1 次）
            settled = calm >= SETTLE_CALM and (SETTLE_MIN_S <= 0 or now - calm_t >= SETTLE_MIN_S)
            if settled or timed:
                f = Frame(img)
                if _usable_fast(f):
                    return f
                calm, calm_t = 0, None
        sleep(SETTLE_SIG_GAP)
        with _phase("settle_shot"):
            img = device.screenshot()
    _count("settle_timeout")
    return None


SETTLE_CALM = 2  # 轻量签名连续几次一致（3 次读数）才读完整 Frame
# 开关（默认关 = 0，由总控 / 用户打开）：两次一致读数相隔 ≥ 这么多秒也算稳。第二十四局截图中位 229ms（第二十一局 63ms），
# 稳帧检测一轮 0.6–0.9s，37% 的步等满 SETTLE_FAST_MAX 4s 再退回 _stable_frame（约 2.3s）
SETTLE_CALM_S = float(os.environ.get("HIRO_SETTLE_CALM_S") or 0)
# 开关（默认关 = 0）：稳帧还要求一致读数持续 ≥ 这么多秒（见 _settle_fast）。DMM 版建议 1.5（≈ MuMu 三次读数自然跨过的时长的一半）
SETTLE_MIN_S = float(os.environ.get("HIRO_SETTLE_MIN_S") or 0)
STALE_MAX = 3


def _tops_sleep_transition(exam, state, img) -> bool:
    # Run29 32435：飞跃动画保留粉色数字，不能凭底部仅剩眠气就执行下一步。
    if not str(exam).startswith("tops-") or len(state.hand) != 1:
        return False
    if getattr(state.hand[0], "card_id", None) != "p_card-00-acc-0_002":
        return False
    from hiro.vision.hand_slots import raised_card

    return raised_card(img) is not None


def _tops_effect_transition(exam, state, img) -> bool:
    # 37197、35957：TOPS 效果动画也有粉色分数，抬牌位于手牌正上方。
    if not str(exam).startswith("tops-") or len(state.hand) < 2:
        return False
    from hiro.vision.hand_slots import raised_card

    pos = raised_card(img)
    return pos is not None and abs(pos[0] - 360) <= 12 and 796 <= pos[1] <= 824


def _stale_before_tap(frame) -> str | None:
    """点击前重新截图，与决策帧比剩余回合和手牌位置（_lite_sig，约 25ms）。不一致返回原因，一致或判断不了返回 None。
    决策帧或点击前的画面里刚打出的牌还停在中间（hand_slots.played_card_floating）：那是出牌 / 回合切换的过渡帧，也算过时
    （偶像之路 Mac 15 层 11-14：100 个决策帧里 24 个是这样，回合正在结束时又点了一次）。"""
    from hiro.vision.hand_slots import played_card_floating

    try:
        a = _lite_sig(frame.img)
        if a is None:
            return None  # 决策帧本身读不出（截图兜底等）：不拦
        if played_card_floating(frame.img):
            return "刚打出的牌还停在画面中间（过渡帧）"
        img = device.screenshot()
        if played_card_floating(img):
            return "点击前刚打出的牌还停在画面中间（过渡帧）"
        b = _lite_sig(img)
    except Exception:
        return None
    if b is None:
        return "点击前读不到剩余回合 / 手牌（动画或结算中）"
    if a[0][0] != b[0][0]:
        return f"剩余回合 {a[0][0]}→{b[0][0]}"
    if a[1] != b[1]:
        return f"手牌位置变了（{len(a[1])}→{len(b[1])} 张）"
    return None


def _guard_repeated_decision(session, memory, d, exam) -> None:
    """通用防空转（hiro.loop.repeat_guard）：同一局面同一动作连续 REPEAT_MAX 次（Session.record 计数）→ 本回合禁用它；
    被禁的是跳过回合（没有别的可做）就停机报警。第二十三局 R2：饮料栏已空、存档还当有饮料，drink:0 反复 175 次、40 分钟。"""
    from hiro.loop.repeat_guard import REPEAT_MAX, RepeatedNoEffect

    if session is None or getattr(session, "repeat_streak", 0) < REPEAT_MAX:
        return
    session.guard.reset_streak()
    if d.kind == "skip":
        raise RepeatedNoEffect(f"[{exam}] 跳过回合连续 {REPEAT_MAX} 次局面不变，停机报警")
    memory.block(d.action)
    logger.warning("[%s] %s 在同一局面下连续 %d 次没效果，本回合禁用", exam, d.action, REPEAT_MAX)


_DLG: dict = {"thumb": None, "token": 0}


def _guard_dialog_loop(img, session, memory, last_action, exam) -> None:
    """通用防空转：考试循环弹窗阶段每轮都点了东西又回来、手牌 / HUD 不变（_lite_sig 相同）、上一个动作也没变 → 连续 REPEAT_MAX 轮
    就点舞台空白取消选中、本回合禁用上一个动作。第二十一局选拔①：卡停在选中态再点 404 次、17.8 分钟，期间没有一个决策步。
    HUD 被弹窗挡住（_lite_sig 读不到）时不计数：那是真弹窗，交给弹窗处理和空转看门狗。"""
    from hiro.loop.repeat_guard import REPEAT_MAX, SCREEN_DIFF, _thumb, action_key

    import numpy as np

    if session is None or last_action is None or getattr(session, "guard", None) is None:
        return
    lite = _lite_sig(img)
    if lite is None:
        return
    # 整帧也要和上一轮一样（回合开始连着几个效果弹窗时手牌 / HUD 不变但画面不同，不能算重复）
    th = _thumb(img)
    if _DLG["thumb"] is None or float(np.abs(th - _DLG["thumb"]).mean()) >= SCREEN_DIFF:
        _DLG["token"] += 1
    _DLG["thumb"] = th
    if session.guard.attempt("HIF_EXAM:dialogs", f"{lite!r}#{_DLG['token']}", action_key(last_action)) < REPEAT_MAX:
        return
    session.guard.reset_streak()
    device.click(*DESELECT_TAP)
    memory.block(last_action)
    msg = (
        f"重复无效动作：[{exam}] 弹窗阶段同一画面连续 {REPEAT_MAX} 轮（上一个动作 {last_action}），取消选中、本回合禁用"
    )
    logger.warning(msg)
    session.recover("tap_no_effect", msg)
    session.note("blunder:repeat_no_effect " + msg)


_DIRECT_R2_STATE = {"active": False}


def _lite_sig(img):
    """(剩余回合, 体力, 元気, 手牌字母角标位置)；剩余回合读不到或没有手牌时 None（动画 / 结算中）。
    DMM R2 直读激活时，视觉剩余回合读不到不挡住手牌位置与签名比对。"""
    from hiro.vision import hif
    from hiro.vision.hand_slots import card_letters

    try:
        hud = tuple(
            _hud_int(img, hb, box(f"InProduce.InLesson.{kb}"))
            for hb, kb in ((hif.BOX_TURNS, "BoxRemainingTurns"), (hif.BOX_HP, "BoxHp"), (hif.BOX_GENKI, "BoxGenki"))
        )
        letters = tuple(sorted((int(r.x1) // 8, int(r.y1) // 8) for r in card_letters(img)))
    except Exception:
        return None
    if not letters:
        return None
    if hud[0] is None:
        if not _DIRECT_R2_STATE["active"]:
            return None
        hud = (-1, hud[1], hud[2])
    return hud, letters


def _lite_same(a, b) -> bool:
    """手牌位置一致、剩余回合一致；体力 / 元気 一边读成 None（加分特效压暗）也算一致。"""
    (ha, la), (hb, lb) = a, b
    turns_ok = ha[0] == hb[0] or (_DIRECT_R2_STATE["active"] and (ha[0] == -1 or hb[0] == -1))
    return la == lb and turns_ok and all(x == y or x is None or y is None for x, y in zip(ha[1:], hb[1:]))


def _usable_fast(f) -> bool:
    """同 _usable，但手牌为空时不做「0枚」OCR（约 1s）：等静阶段手牌为空就当作还没稳。"""
    return (f.remaining is not None or _DIRECT_R2_STATE["active"]) and bool(f.cards)


def _anim_tap(img) -> bool:
    """动画中点舞台空白处推进。不点：有弹窗标题条（交给弹窗处理）、手牌下方有 SELECT（卡停在选中态，点了会取消选中）、距上次不到 ANIM_TAP_EVERY。"""
    now = time.monotonic()
    if now - _anim["last"] < ANIM_TAP_EVERY or img is None:
        return False
    if _dialog_top(img) is not None:
        return False
    sels = _STRIP["sel"] if _STRIP["img"] == id(img) else _selects(img)
    if sels:
        return False
    device.click(*ANIM_TAP)
    _anim["last"] = now
    _anim["taps"] += 1
    return True


def _hif_drink_dialogs(*, force: bool = False, boxes=None) -> bool:
    """整帧 OCR 版弹窗处理（主循环 controller 的兜底、考试中画面不像考试帧时用），按 DIALOG_OCR_EVERY 节流：
    「Pドリンク使用確認」（效果对象不存在，问是否仍执行）→ 点「決定」，与已做的决策一致；只剩「Pドリンク詳細」→ 点「使う」；
    卡停在选中态（SELECT）→ 重新核对后再点。"""
    global _last_dialog_ocr
    if boxes is None:  # boxes：调用方本轮已有的整帧 OCR（主循环 controller 共用），给了就不节流、不再 OCR
        now = time.monotonic()
        if not force and now - _last_dialog_ocr < DIALOG_OCR_EVERY:
            return False
        _last_dialog_ocr = now
        boxes = screen_texts(device.screenshot())
    texts = [t.text for t in boxes]
    if any(contains(t, w) for t in texts for w in DANGER_WORDS):
        return _confirm_dialog(boxes, texts)
    sel = next((t for t in boxes if _is_select(t.text) and t.rect.center.y > 1000), None)
    if sel is not None and not any("ドリンク" in t or "確認" in t or "ターン終了" in t for t in texts):
        return _select_retap(sel)
    return _confirm_dialog(boxes, texts)


MOVE_CLOSED_S = 3.0  # 技能卡移动对话框消失后再看这么久，确认真关了
# 最多处理这么久（实机 10 局 26 次真框，每次约 12s，含关后确认 MOVE_CLOSED_S）。12-04 千奈选拔①：「所持スキルカード」一览被当成这个框，
# 没有上限地双击卡、点不存在的 ✔，13 分钟没有日志；到了就放手，交回考试循环（再不行有 EXAM_STALL_S / 执行层看门狗）
MOVE_MAX_S = 20.0
_RUN: dict = {"session": None, "saved": set(), "deciders": None, "brain": None, "move_src": None}
# 当前这场考试的会话；saved：这场已经存过帧的诊断（每种存一帧）；deciders：培育决策器（技能卡移动页交给 card_move）；
# move_src：上一个执行的动作（卡 / 饮料）的选卡移动效果 {"what", "dest", "count"}，移动页按它定目的地


def _save_once(what: str, img) -> None:
    """这场考试第一次见到某种画面时存一帧进 trace（技能卡移动真框、考试里开着的牌组一览：trace 里一帧都没有，没法核对）。"""
    s = _RUN["session"]
    if s is None or what in _RUN["saved"] or img is None:
        return
    _RUN["saved"].add(what)
    try:
        shot = s.trace.save_frame(s.trace.next_seq(), img)
        s.note(f"考试中{what}（帧 {shot}）")
    except Exception:  # noqa: BLE001  存帧失败不影响
        logger.debug("存帧失败：%s", what, exc_info=True)


def _skill_card_move() -> bool:
    """技能卡移动对话框（照 KAA handle_skill_card_move 移植）：全屏找卡名首字母框（A、M、T 依次），对话框还在就双击
    最后一个、点 ✔，直到对话框消失 MOVE_CLOSED_S 秒，最多 MOVE_MAX_S 秒。没找到卡返回 False；处理完（或到上限放手）和 KAA 一样
    返回 None（调用方照旧往下查别的弹窗）。
    注意：选哪张是盲选（沿用 KAA，取找到的最后一张），出牌决策没有接管这个对话框。"""

    def letters(img):
        return [m for name in ("InProduce.A", "InProduce.M", "InProduce.T") for m in tpl(name).find_all(img)]

    first = device.screenshot()
    cards = letters(first)
    if not cards:
        logger.info("技能卡移动：没找到卡")
        return False
    _save_once("技能卡移动框", first)
    start, closed_at, taps = time.monotonic(), None, 0
    for _ in Loop():
        if time.monotonic() - start >= MOVE_MAX_S:
            logger.warning("技能卡移动：%.0fs 对话框还在（双击了 %d 次），放手交回考试循环", MOVE_MAX_S, taps)
            break
        img = device.screenshot()
        if not tpl("InProduce.IconTitleSkillCardMove").exists(img):
            closed_at = closed_at if closed_at is not None else time.monotonic()
            if time.monotonic() - closed_at >= MOVE_CLOSED_S:
                logger.info("技能卡移动：对话框已关闭")
                break
            continue
        closed_at = None
        if not cards:
            cards = letters(img)
            if not cards:
                continue  # KAA 这里会对空列表 pop 抛异常；这里等下一帧
        card = cards.pop()
        taps += 1
        logger.info("技能卡移动：双击 (%d,%d)，点 ✔", *card.center)
        device.double_click(*card.center)
        sleep(1)
        tap("Common.IconButtonCheck", device.screenshot(), device.click)
    return None


def _handle_dialogs(img=None, *, slow: bool = False, select: bool = True) -> bool:
    """处理出牌过程中会弹出的对话框（读最近一次截图 img）。返回是否处理了什么。
    处理后等弹窗区域变化 / 画面稳定再返回，不固定睡 2s。"""
    img = img if img is not None else device.screenshot()
    if _comm_error_dialog(img):
        # 12-08 Mac 偶像之路：考试最后一回合弹「通信エラー / 別の端末でログイン…」，考试循环不认识，原来等 EXAM_STALL_S（180 s）
        # 才交回主循环；现在立刻交回，由中断层（hiro.runtime.interrupts.comm）重试 / 停机写明原因
        raise HandBack("考试里弹了「通信エラー」：交回主循环处理", kind="comm_error", category="dialog")
    if _forced_title_dialog(img):
        # N342（12-15 Windows N.I.A MASTER）：最后一回合游戏推送数据更新，弹「データ更新 / タイトルへ」，考试循环原来也要等 180 s
        # 才交回；日期切换 / 数据更新只能回标题，立刻交回，由中断层（hiro.runtime.interrupts）点タイトルへ 回首页续跑。
        # 单独一类（forced_title），不占「考试没有进展」（exam_stall）的停机次数
        raise HandBack(
            "考试里弹了日期切换 / 数据更新框：交回主循环回首页续跑", kind="forced_title", category="date_change"
        )
    if _close_skill_detail(img, effects=slow):
        return True
    if _deck_list_open(img):
        return True
    if _card_move_page(img):
        return True
    if tpl("InProduce.IconTitleSkillCardMove").exists(img):
        # 移动框模板命中、但上面 _card_move_page 没认出（标题 / 按钮的「移動」漏读）：重读一次；还认不出就停下交给人。
        # 原来接 KAA 的 _skill_card_move——双击找到的最后一张、点 ✔，盲选不经决策，和「推不出就停、不乱选」相反（CodeRabbit #473）
        if _card_move_page(device.screenshot()):
            return True
        raise ResumeBlocked("考试里出现了技能卡移动框，但没读到「移動」、认不出是哪种移动：停下交给人，不盲选")
    if _exam_dialogs(img, slow=slow, select=select):
        return True
    if tpl("InProduce.DialogSkillCardUseConfirm.Title").exists(img):
        btn = tpl("InProduce.DialogSkillCardUseConfirm.ButtonConfirm").find(img)
        if btn:
            before = device.screenshot()
            device.click(*btn.center)
            ops.wait_change(before, roi=btn.rect.xywh, timeout=DIALOG_SETTLE, use_signature=False)
            return True
    return False


CARD_MOVE_TAP_TRIES = 3  # 点候选卡后没出选中框再点几次
CARD_MOVE_CLOSE_S = 6.0  # 点「移動」后等这一页消失
CARD_MOVE_DESTS = (
    "lost",
    "grave",
    "hold",
    "hand",
    "deck_top",
)  # ProduceDeciders.card_move 认的目的地（MOVE_OUT + MOVE_KEEP）


def move_source(state, d) -> dict | None:
    """刚执行的动作（出牌 / 饮料）带不带「选卡移动」效果：{"what", "dest", "count"}；没有 None。
    先看主数据效果 id（…-deck_grave-hand-select-1_1），读不到再看说明文字（「…を選択し、手札に移動」）。"""
    from hiro.vision import card_move

    kind, slot = getattr(d, "kind", None), getattr(d, "slot", None)
    ids: list = []
    text, what = None, None
    if kind == "drink":
        v = next((x for x in getattr(state, "drinks", ()) or () if getattr(x, "slot", None) == slot), None)
        if v is None:
            return None
        what, text = getattr(v, "name", None), getattr(v, "text", None)
        if getattr(v, "drink_id", None):
            try:
                row = next(
                    iter(master.rows("SELECT produceDrinkEffectIds FROM ProduceDrink WHERE id = ?", v.drink_id)), None
                )
                ids = json.loads(row[0] or "[]") if row is not None else []
            except Exception:  # noqa: BLE001  主数据读不到就看文字
                ids = []
    elif kind == "play":
        hand = getattr(state, "hand", ())
        v = hand[slot] if isinstance(slot, int) and 0 <= slot < len(hand) else None
        if v is None:
            return None
        what, text = getattr(v, "name", None), getattr(v, "text", None)
        cid = getattr(v, "card_id", None)
        c = master.card(cid, getattr(v, "upgrade", 0) or 0) if cid else None
        if c is not None:
            ids = [e.get("produceExamEffectId") for e in json.loads(c._play_effects or "[]") if isinstance(e, dict)]
    else:
        return None
    spec = card_move.spec_from_effects(ids) or card_move.spec_from_text(text)
    return None if spec is None else {"what": what, "dest": spec[0], "count": spec[1]}


def _card_move_deciders():
    d = _RUN.get("deciders")
    if d is None:
        from hiro.brain.deciders import ProduceDeciders

        brain = _RUN.get("brain")
        d = _RUN["deciders"] = ProduceDeciders(getattr(brain, "profile", None), None)
    return d


def _tops_alpha_pair_page(img) -> bool:
    from hiro.vision import card_move

    centers = card_move.tops_alpha_pair(img)
    if not centers:
        return False
    sleep(0.35)
    if card_move.tops_alpha_pair(device.screenshot()) != centers:
        raise ResumeBlocked("TOPS 双α选择页不稳定，停止")
    for before, center in enumerate(centers):
        for _ in range(2):
            device.click(*center)
            ops.wait_stable(timeout=DIALOG_SETTLE)
            cur = device.screenshot()
            if card_move.title(cur) != "選択" or card_move.footer_meta(cur)[1] != 2:
                raise ResumeBlocked("TOPS 双α选择页标题或配额变化，停止")
            count = card_move.footer_selected_count(cur)
            if count == before + 1:
                break
            if count != before:
                raise ResumeBlocked("TOPS 双α勾选数量异常，停止")
        else:
            raise ResumeBlocked("TOPS 双α未勾选，停止")
    cur = device.screenshot()
    if (
        card_move.title(cur) != "選択"
        or card_move.footer_meta(cur)[1] != 2
        or card_move.footer_selected_count(cur) != 2
    ):
        raise ResumeBlocked("TOPS 双α确认前未读到 2/2，停止")
    btn = find_text(cur, "決定", rect=Box(380, 1100, 660, 1210))
    if btn is None:
        raise ResumeBlocked("TOPS 双α未读到确定按钮，停止")
    device.click(int(btn.rect.center.x), int(btn.rect.center.y))
    ops.wait_stable(timeout=DIALOG_SETTLE)
    if card_move.title(device.screenshot()) == "選択":
        raise ResumeBlocked("TOPS 双α确认后仍在选择页，停止")
    logger.info("TOPS 双α选择页核验 2/2 并确认返回")
    _RUN["move_src"] = None
    return True


def _card_move_page(img) -> bool:
    """考试里的技能卡移动选卡页（N280：饮料 / 卡效果「…を選択し、手札に移動」，标题和按钮都是「移動」）：读候选，交给
    决策 card_move（EXAM_CARD_MOVE）选，点选中的卡、核对选中框，再点「移動」，等这一页消失。返回是否处理了。
    以前没认这一页：考试循环 13 秒在舞台空白处空点，然后判页把它当成删卡页交回主循环，按删卡规则选了一张（12-07 N.I.A）。
    决策给不出（候选没读出来）或点了不生效：停机交给人，不空点、不乱选。"""
    from hiro.contracts import GameState
    from hiro.vision import card_move
    from hiro.vision.deck import REMOVAL_GRID, read_card_dialog

    if img is not None and str(_RUN.get("exam", "")).startswith("tops-s") and _tops_alpha_pair_page(img):
        return True
    if img is None or not card_move.is_card_move(img):
        return False
    _save_once("技能卡移动选卡页", img)
    from hiro.produce.card_ops import read_loaded

    img, dlg = read_loaded(device.screenshot, REMOVAL_GRID, img=img)
    cards = dlg["cards"]
    used_geometry: str | None = None
    if not cards:
        # 仅剩 1 张候选时 _geometry() 无间距参考会误选 list 几何（COL_TOL=8 漏检）；回退 dialog 几何精准识别！
        d_dlg = read_card_dialog(img, REMOVAL_GRID, geometry="dialog")
        if d_dlg["cards"]:
            dlg = d_dlg
            cards = d_dlg["cards"]
            used_geometry = "dialog"
    for _retry in range(2):
        if cards:
            break
        sleep(0.35)
        img2 = device.screenshot()
        if img2 is None or not card_move.is_card_move(img2):
            logger.info("技能卡移动页已自动关闭（动画过渡帧），跳过本次处理")
            _RUN["move_src"] = None
            return False
        img, dlg = read_loaded(device.screenshot, REMOVAL_GRID, img=img2)
        cards = dlg["cards"]
        if not cards:
            d_dlg = read_card_dialog(img, REMOVAL_GRID, geometry="dialog")
            if d_dlg["cards"]:
                dlg = d_dlg
                cards = d_dlg["cards"]
                used_geometry = "dialog"
    if not cards:
        logger.warning("技能卡移动页连读 3 次仍为空（疑似淡入/淡出空帧），交回主循环重检")
        return False
    sel_idx, detail = dlg.get("selected"), dlg.get("detail")
    if sel_idx is not None and 0 <= sel_idx < len(cards) and detail and not cards[sel_idx].get("card_id"):
        cards[sel_idx] = {
            **cards[sel_idx],
            "card_id": detail.get("card_id"),
            "name": detail.get("name"),
            "upgrade": detail.get("upgrade"),
        }
    src = _RUN.get("move_src") or {}
    title_text = card_move.title(img)
    t_spec = card_move.spec_from_title(title_text)
    can_cancel, footer_quota = card_move.footer_meta(img)
    dest = src.get("dest")
    if dest not in CARD_MOVE_DESTS and t_spec is not None:
        dest = t_spec[0]
    count = src.get("count") or footer_quota or (t_spec[1] if t_spec is not None else 1)
    cands = [{"index": i, "card_id": c.get("card_id"), "upgrade": c.get("upgrade")} for i, c in enumerate(cards)]
    s = _RUN.get("session")
    base = getattr(s, "state", None) if s is not None else None
    pf = {"destination": dest, "count": count, "can_cancel": can_cancel, "title": title_text or card_move.MOVE,
          "candidates": cands, "source": src.get("what")}  # fmt: skip
    if pf["destination"] not in CARD_MOVE_DESTS:
        # 目的地推不出（触发它的不是刚执行的动作：P 道具 / 回合开始效果…，或主数据没有）：card_move 会按老办法选最后一张，
        # 这里不让它动手，停机交给人（#473 review）
        raise ResumeBlocked(
            f"考试里的技能卡移动页：不知道移到哪里（来源 {src.get('what') or '未知'}，标题 {title_text or '未读到'}），停下交给人，不乱选"
        )
    state = replace(base, page_fields=pf) if base is not None else GameState(page_fields=pf)
    d = _card_move_deciders().decide("EXAM_CARD_MOVE", state)
    picks = list((d.action.args or {}).get("pick_indexes") or [])  # WAIT 等没有 pick_indexes：选不出来
    logger.info("技能卡移动页（来源 %s → %s）：候选 %s；决策 %s：%s", src.get("what") or "未知", dest or "未识别",
                [f"{c.get('name') or c.get('card_id')}" for c in cards], d.source, d.reason)  # fmt: skip
    if s is not None:
        try:
            s.note(f"考试中技能卡移动：{d.reason}")
        except Exception:  # noqa: BLE001
            logger.debug("记备注失败", exc_info=True)
    if d.source == "rule" and not picks and can_cancel:
        fx1, fy1, fx2, fy2 = card_move.FOOTER_BAND
        c_btn = find_text(img, "キャンセル", rect=Box(fx1, fy1, fx2, fy2))
        cx, cy = (int(c_btn.rect.center.x), int(c_btn.rect.center.y)) if c_btn is not None else (238, 1159)
        device.click(cx, cy)
        t0 = time.monotonic()
        while time.monotonic() - t0 < CARD_MOVE_CLOSE_S:
            sleep(0.3)
            if not card_move.bubble(device.screenshot()):
                break
        _RUN["move_src"] = None
        ops.wait_stable(timeout=DIALOG_SETTLE)
        return True
    if d.source == "fallback" or not picks or any(not 0 <= i < len(cards) for i in picks):
        raise ResumeBlocked(f"考试里的技能卡移动页选不出来（{d.reason}）：停下交给人，不空点")
    for want_cnt, i in enumerate(picks, start=1):
        x, y, w, h = cards[i]["rect"]
        max_taps = (CARD_MOVE_TAP_TRIES + 1) if footer_quota is not None else CARD_MOVE_TAP_TRIES
        for _ in range(max_taps):
            device.click(x + w // 2, y + h // 2)
            ops.wait_stable(timeout=DIALOG_SETTLE)
            cur = device.screenshot()
            if footer_quota is not None:
                # 带 k/N 配额的多选移动页（如ミニホワイトボード 0/3）：首次点击仅预览（「再タップで選択」），第二次点击才真正勾选使 k 递增并点亮「移動」！
                sel_cnt = card_move.footer_selected_count(cur)
                if sel_cnt is not None and sel_cnt >= want_cnt:
                    break
            elif len(picks) > 1 or read_card_dialog(cur, REMOVAL_GRID, geometry=used_geometry)["selected"] == i:
                break
        else:
            raise ResumeBlocked(
                f"考试里的技能卡移动页：点了第 {i + 1} 张（{cards[i].get('name')}）{max_taps} 次没选中，停下交给人"
            )
    cur = device.screenshot()
    x1, y1, x2, y2 = card_move.BUTTON_BAND
    btn = find_text(cur, card_move.MOVE, rect=Box(x1, y1, x2, y2))
    if btn is None:
        raise ResumeBlocked("考试里的技能卡移动页：选好了卡，底部没读到「移動」按钮，停下交给人")
    device.click(int(btn.rect.center.x), int(btn.rect.center.y))
    t0 = time.monotonic()
    while time.monotonic() - t0 < CARD_MOVE_CLOSE_S:
        sleep(0.3)
        shot = device.screenshot()
        if not card_move.bubble(shot):
            # 选不满配额上限（如ミニホワイトボード 1/3）点「移動」后会弹出「スキルカード選択確認（上限まで選択せず実行しますか？）」
            sub_txt = card_move._band_text(shot, (120, 780, 620, 1200)).replace(" ", "")
            if "選択確認" in sub_txt or "上限まで選択せず" in sub_txt:
                ok_btn = find_text(shot, "決定", rect=Box(380, 1100, 660, 1210))
                cx, cy = (int(ok_btn.rect.center.x), int(ok_btn.rect.center.y)) if ok_btn is not None else (523, 1159)
                device.click(cx, cy)
                sleep(0.45)
            break
    else:
        raise ResumeBlocked(f"考试里的技能卡移动页：点「移動」后 {CARD_MOVE_CLOSE_S:.0f}s 还在，停下交给人")
    _RUN["move_src"] = None
    ops.wait_stable(timeout=DIALOG_SETTLE)
    return True


_TOP_DIALOG: list = [
    None,
    None,
]  # [上一次判过的那帧, 读到的弹窗 dict 或 None]：通信エラー / 日期切换两项检查共用一次读字


def _top_dialog(img) -> dict | None:
    """画面上最上层的弹窗（pages.read_dialog）。先用像素判有没有弹窗标题条（约 20 ms，正常出牌画面没有），有才读标题字；
    同一帧只读一次。不是截图（测试替身等）返回 None。"""
    from hiro.vision import pages

    if getattr(img, "shape", None) is None:
        return None
    if _TOP_DIALOG[0] is img:
        return _TOP_DIALOG[1]
    d = None if pages.dialog_header(img) is None else pages.read_dialog(img)
    _TOP_DIALOG[:] = [img, d]
    return d


def _comm_error_dialog(img) -> bool:
    """画面上开着「通信エラー」框（网络错误 / 被别的设备挤下线 / 令牌过期）。不给每一步多加 OCR（见 _top_dialog）。"""
    return (_top_dialog(img) or {}).get("kind") == "comm_error"


def _forced_title_dialog(img) -> bool:
    """画面上开着日期切换 / 数据更新框（标题「日付変更」「データ更新」，只有「タイトルへ」）：游戏要求回标题（N342）。"""
    from hiro.loop.date_change import is_forced_title

    return is_forced_title(_top_dialog(img))


DECK_LIST_CLOSE_BAND = Box(
    240, 1110, 500, 1210
)  # 牌组一览底部「閉じる」按钮那一带（12-04 实机 8 帧读到的中心约 (380,1158)）


def _skill_detail_close_point(img) -> tuple[int, int] | None:
    dialog = _top_dialog(img)
    if not dialog or dialog.get("danger", True) or dialog.get("title") != "スキルカード詳細":
        return None
    btn = find_text(img, lambda t: t == "閉じる", rect=DECK_LIST_CLOSE_BAND)
    if btn is None:
        return None
    x, y = int(btn.rect.center.x), int(btn.rect.center.y)
    if 330 <= x <= 410 and 1130 <= y <= 1190:
        return x, y
    return None


def _effects_close_point(img) -> tuple[int, int] | None:
    """Run29 S3 只读效果列表。先核对白底双对角线，再核对效果说明。"""
    if getattr(img, "shape", ()) != (1280, 720, 3) or _top_dialog(img):
        return None
    import numpy as np

    panel = img[730:778, 336:384]
    if (panel > 220).mean() < 0.70:
        return None
    cross = panel[8:40, 8:40]
    idx = np.arange(32)
    if (cross[idx, idx] < 175).mean() < 0.9 or (cross[idx, 31 - idx] < 175).mean() < 0.9:
        return None
    text = "".join(t.text for t in screen_texts(img) if t.rect.center.y < 710)
    if all(k in text for k in ("好調", "スコア上昇量", "ターン終了時", "再演")):
        return 360, 754
    return None


def _close_skill_detail(img, *, effects: bool = False) -> bool:
    detect = _skill_detail_close_point
    point = detect(img)
    if point is None and effects:
        detect = _effects_close_point
        point = detect(img)
    if point is None:
        return False
    sleep(0.2)
    fresh = detect(device.screenshot())
    if fresh is not None and max(abs(a - b) for a, b in zip(point, fresh)) <= 6:
        logger.info("考试只读详情双帧核验通过，关闭详情")
        device.click(*fresh)
        ops.wait_stable(timeout=DIALOG_SETTLE)
    # 第二帧变化时也丢弃旧图，防止后续处理器继续操作旧弹窗。
    return True


def _deck_list_open(img) -> bool:
    """考试里开着「所持スキルカード」一览（底栏牌组按钮 / DMM 点击被当成长按打开的？）：点「閉じる」，返回是否处理了。
    放在技能卡移动之前：一览标题左边的 ✦ 和技能卡移动框是同一个图标，那个模板会命中（12-04 千奈选拔①，实机 8 帧 0.83）。
    底部读到「閉じる」才点（「保留に移動」的选牌框还没见过真帧，万一标题一样，底部按钮不同就不当一览处理）。"""
    from hiro.vision import deck

    if img is None or not deck.is_deck_list(img, any_tab=True):
        return False
    btn = find_text(img, "閉じる", rect=DECK_LIST_CLOSE_BAND)
    _save_once("开着的牌组一览", img)
    if btn is None:
        logger.warning("考试里像是牌组一览，底部却没读到「閉じる」：不当一览处理")
        return False
    logger.warning("考试里开着「所持スキルカード」一览 → 点「閉じる」")
    device.click(int(btn.rect.center.x), int(btn.rect.center.y))
    ops.wait_stable(timeout=DIALOG_SETTLE)
    return True


def _usable(f: Frame) -> bool:
    return (f.remaining is not None or _DIRECT_R2_STATE["active"]) and (
        bool(f.cards) or find_text(f.img, "0枚", rect=box("InProduce.BoxNoSkillCard")) is not None
    )


SIG_FIELDS = ("remaining", "hp", "genki", "hand", "drinks")
HUD_FIELDS = {"remaining", "hp", "genki"}


def _sig_diff(a: Frame, b: Frame) -> list[str]:
    return [f for f, x, y in zip(SIG_FIELDS, a.signature, b.signature) if x != y]


def _count(name: str) -> None:
    """不稳定原因计数，随本步 timings_ms 写进 trace（phase_unstable_*，是次数不是毫秒）。"""
    PHASES[f"unstable_{name}"] = PHASES.get(f"unstable_{name}", 0.0) + 1


def _same_sig(a, b) -> bool:
    """两帧签名一致；手牌、饮料一致而 HUD 只是一边读成 None（加分特效压暗）也算，缺的数从 a 补进 b。"""
    if a.signature == b.signature:
        return True
    diff = _sig_diff(a, b)
    if set(diff) <= HUD_FIELDS and all(getattr(a, f) is None or getattr(b, f) is None for f in diff):
        for f in diff:
            if getattr(b, f) is None:
                setattr(b, f, getattr(a, f))
        _count("hud_none")
        return True
    return False


def _stable_frame(*, accept_unstable: bool = False, first=None) -> Frame | None:
    """两帧签名一致才算稳定。accept_unstable=True（等太久）时，第二帧能用就直接用。first：本轮已截的图（不再截第一张）。
    手牌、饮料都一致，只是 HUD 数字一边读成 None（加分特效压暗文字）也算稳定，缺的数取另一帧的。
    第十八局选拔 12 次「连续 10s 不稳定」（exam_unstable_frame），同时段两帧卡名、匹配距离完全一致：
    对不上的是 HUD 或饮料，具体哪项记进 trace（phase_unstable_<项>）。"""
    a = Frame(first if first is not None else device.screenshot())
    if not _usable(a):
        _count("unusable")
        return None
    sleep(STABLE_GAP)
    b = Frame(device.screenshot())
    if _same_sig(a, b):
        return b
    for f in _sig_diff(a, b):
        _count(f)
    if accept_unstable and _usable(b):
        return b
    return None


class _LeftExam:
    """考试循环里画面持续不像考试帧时，按 LEFT_EXAM_* 节流问主判页（hiro.devices.active.page_name），
    连续 LEFT_EXAM_CONFIRM 次判成同一个别的页面才算离开了考试（动画 / 过场一闪而过的帧不算）。"""

    def __init__(self):
        self.reset()

    def reset(self) -> None:
        self.t, self.page, self.n = -1e9, None, 0

    def check(self, img, unusable_s: float) -> str | None:
        """画面已经离开考试就返回主判页给的页名，否则 None。"""
        now = time.monotonic()
        if unusable_s < LEFT_EXAM_AFTER or now - self.t < LEFT_EXAM_EVERY:
            return None
        self.t = now
        try:
            page = page_name(img)
        except Exception:  # noqa: BLE001  判页出错不打断考试
            logger.debug("考试里问主判页出错", exc_info=True)
            page = None
        if page not in LEFT_EXAM_PAGES and page not in EXAM_END_PAGES:
            self.page, self.n = None, 0
            return None
        self.n = self.n + 1 if page == self.page else 1
        self.page = page
        return page if self.n >= LEFT_EXAM_CONFIRM else None


class BoundedWait:
    """有界等待：start() 后 expired() 在 limit 秒后为 True；reset() 清零。clock 可注入（测试）。"""

    def __init__(self, limit: float, clock=time.monotonic):
        self.limit, self.clock, self.since = limit, clock, None

    def start(self) -> None:
        if self.since is None:
            self.since = self.clock()

    def reset(self) -> None:
        self.since = None

    def expired(self) -> bool:
        return self.since is not None and self.clock() - self.since >= self.limit

    @property
    def waited(self) -> float:
        return 0.0 if self.since is None else self.clock() - self.since


DRINK_USE_TIMEOUT = 8.0  # 含一次重点（第二十五局：演出期间点饮料没响应）
DRINK_RETAP_AFTER = 2.5
DRINK_DIALOG_TOP = 1000  # 「Pドリンク詳細」弹窗底部按钮（キャンセル / 使う）实测 y≈1160


def _screen_calm(max_s: float = 3.0) -> bool:
    """等画面停在可操作的考试帧：没有弹窗标题条、两次轻量签名（剩余回合 / 体力 / 元気 / 手牌位置）一致，最多 max_s 秒。
    第二十五局：两次在出牌演出 / 「スキルカードサポート」横幅期间点饮料，游戏不响应，6 秒后被当成「使用条件不满足」本回合禁用。"""
    deadline, prev = time.monotonic() + max_s, None
    while time.monotonic() < deadline:
        img = device.screenshot()
        sig = _lite_sig(img) if img is not None and _dialog_top(img) is None else None
        if sig is not None and prev is not None and _lite_same(prev, sig):
            return True
        prev = sig
        sleep(0.3)
    return False


def _drink_detail(img) -> tuple[bool, object | None]:
    """（详情框是否出来了，「使う」按钮框或 None）。按钮读成「く使う」也算（_button_text）。"""
    btn = tpl("InProduce.ButtonUse").find(img)
    if btn:
        return True, btn
    boxes = _roi_texts(img, DRINK_DIALOG_TOP - 300, DIALOG_BAND_BOTTOM)
    hit = next((t for t in boxes if _button_text(t.text, "使う") and t.rect.center.y >= DRINK_DIALOG_TOP), None)
    shown = hit is not None or _dialog_top(img) is not None or any("ドリンク詳細" in t.text for t in boxes)
    return shown, hit


def _confirm_drink_use(retap=None) -> list[int] | None:
    """点饮料后的「Pドリンク詳細」弹窗点「使う」。KAA 的 ButtonUse 模板认不出 H.I.F 的按钮，退回按钮行局部 OCR。
    retap()：点了 DRINK_RETAP_AFTER 秒还没出详情框（演出期间点的，游戏没响应）→ 等画面停稳后再点一次饮料。
    做不成时 UNPLAYABLE 置位（主循环本回合禁用这个动作），UNPLAYABLE["why"] 区分：详情框出来了但没有「使う」= 使用条件不满足；
    两次都没打开详情框 = 点饮料没反应（不是使用条件）。注意：kotonebot 的 Loop(timeout=...) 不检查超时，这里自己按时间封顶。"""
    start = time.monotonic()
    deadline, retapped, seen = start + DRINK_USE_TIMEOUT, False, False
    while time.monotonic() < deadline:
        sleep(0.3)
        img = device.screenshot()
        shown, btn = _drink_detail(img)
        seen = seen or shown
        if btn is not None:
            x, y = int(btn.rect.center.x), int(btn.rect.center.y)  # btn：KAA 模板结果或 OCR 文字框
            device.click(x, y)
            _after_use()
            return [x, y]
        if not shown and not retapped and retap is not None and time.monotonic() - start >= DRINK_RETAP_AFTER:
            retapped = True
            logger.info("点饮料 %.1fs 没出详情框（演出中？）：等画面停稳再点一次", DRINK_RETAP_AFTER)
            if _screen_calm():
                retap()
    if seen:
        why = "详情框出来了但没有可点的「使う」（使用条件不满足）"
    else:
        # 第二十三局 R2：画面饮料栏已空，存档 / 记忆里还当 ブーストエキス 在，同一动作反复 163 次（40 分钟）
        why = "点饮料" + ("两次" if retapped else "") + "都没打开详情框（演出中没响应 / 饮料栏已空）"
    logger.warning("点饮料后 %.0fs 内没点到「使う」：%s", DRINK_USE_TIMEOUT, why)
    UNPLAYABLE["hit"], UNPLAYABLE["why"] = True, why  # 主循环本回合禁用这个动作，换别的
    return None


def _after_use() -> None:
    """「使う」之后可能再弹「Pドリンク使用確認」，最多看 1.5s（有标题条才 OCR）。"""
    deadline = time.monotonic() + 1.5
    while time.monotonic() < deadline:
        sleep(0.5)
        img = device.screenshot()
        top = _dialog_top(img)
        if top is not None:
            boxes = _roi_texts(img, max(0, top - 10), DIALOG_BAND_BOTTOM)
            if _confirm_dialog(boxes, [t.text for t in boxes]):
                return


PLAY_CONFIRM_TIMEOUT = 1.6  # 第一下之后最多等多久看 SELECT
PLAY_RESULT = {
    "confirmed": False
}  # 上一次 _play_card 是否看到 SELECT 并点了确认（D34 核对用：没确认的才可能「没打出去」）
PLAY_RETAPS = 1  # 没看到 SELECT 且手牌没变时再点几次（第二十六局：上一张牌还在结算时点击不被接收）
PLAY_POLL = 0.2
DESELECT_TAP = (360, 330)  # 舞台空白处：点了会取消手牌选中（main13 R2 实测）
DESELECT_WAIT = 0.6
SELECT_DX = 70  # 「SELECT」标签与卡中心的横向容差


def _play_card(x: int, y: int, img=None) -> list[list[int]]:
    """出牌：点一下，然后在 PLAY_CONFIRM_TIMEOUT 内每 PLAY_POLL 秒截图找这张卡下方的「SELECT」，找到就点第二下。
    一直没出现（第一下已打出，或标签出得慢）就不再点：卡若停在选中态，由 _exam_dialogs 的 SELECT 兜底（重新核对后再点）。
    img：决策用的那张截图，出牌前「另一张牌在选中态」的检查直接读它（不再截图）。SELECT 只识别手牌下方条带。
    - 以前 KAA double_click（两下间隔 0.4s）：第一下有时已打出、手牌重排，第二下落到相邻牌（审计「重复点」6 次）。
    - main13 R1（d0 版只等 0.35s 看一次）：标签还没出来就放弃，卡停在选中态十多次，第 4 回合反复决策 6 次。"""
    taps: list[list[int]] = []
    # 出牌前已有别的牌停在选中态（main13 R2 再挑戦 T3：止められない想い+ 选中，决策点 ゆめみごこち，
    # 两张牌来回切换选中 7 次没打出）：先点舞台空白处取消选中，再点目标
    with _phase("pre_check"):
        other = next(
            (
                t
                for t in _selects(img if img is not None else device.screenshot())
                if abs(t.rect.center.x - x) > SELECT_DX
            ),
            None,
        )
    if other is not None:
        logger.info("出牌前另一张牌停在选中态（SELECT x=%d）→ 点舞台空白处取消", int(other.rect.center.x))
        device.click(*DESELECT_TAP)
        taps.append(list(DESELECT_TAP))
        sleep(DESELECT_WAIT)
    before = _lite_sig(img) if img is not None else None
    PLAY_RESULT["confirmed"] = False
    with _phase("click_poll"):
        for attempt in range(1 + PLAY_RETAPS):
            device.click(x, y)
            taps.append([x, y])
            t0 = time.monotonic()
            seen: list[Text] = []
            markers: list[Text] = []
            now = None
            while time.monotonic() - t0 < PLAY_CONFIRM_TIMEOUT:
                sleep(PLAY_POLL)
                now = device.screenshot()
                band = _roi_texts(now, *SELECT_BAND)
                seen = band or seen
                markers = _select_markers(now, band)
                sel = next((t for t in markers if abs(t.rect.center.x - x) <= SELECT_DX), None)
                if sel is not None:
                    # 点下去 → 看到 SELECT 的时间（第三十局：第一下丢点 21 次、每次等满 1.6s 才补点；按这个分布再定能不能早点判「没收到」）
                    PHASES["play_select_ms"] = PHASES.get("play_select_ms", 0.0) + (time.monotonic() - t0) * 1000
                    _count(f"play_select_try{attempt + 1}")
                    device.click(x, y)
                    PLAY_RESULT["confirmed"] = True
                    return taps + [[x, y]]
            # 第二十六局：剪枝预演后决策快了，点击常落在上一张牌还在结算的 1.5–3.5s 里，游戏不收（34 次，以前空等 10s 再决策）。
            # 手牌没变（卡没打出去）、条带上也没有任何 SELECT（没选中别的）：马上再点一次
            if (
                attempt >= PLAY_RETAPS
                or before is None
                or now is None
                or markers
                or any(_is_select(t.text) for t in seen)
            ):
                break
            after = _lite_sig(now)
            if after is None or not _lite_same(before, after):
                break  # 手牌变了（第一下其实打出去了 / 动画中）：不再点，交给主循环
            logger.info(
                "出牌 (%d,%d)：%.1fs 内没看到 SELECT、手牌没变（点击没被接收？）→ 再点一次", x, y, PLAY_CONFIRM_TIMEOUT
            )
            _count("play_retap")
    # 诊断（main13 R2：常常 1.6s 内看不到 SELECT、靠兜底补点）：记下最后一次条带识别到的文字和位置（不再整帧 OCR）
    logger.info("出牌 (%d,%d)：%.1fs 内没看到 SELECT，手牌下方文字 %s", x, y, PLAY_CONFIRM_TIMEOUT,
                [(t.text, int(t.rect.center.x), int(t.rect.center.y)) for t in seen][:12])  # fmt: skip
    return taps


def _execute(d: Decision, frame: Frame) -> list[list[int]]:
    """执行并返回点击位置（720x1280 逻辑坐标）。"""
    if d.kind == "play":
        c = frame.cards[d.slot]
        return _play_card(int(c.rect.center.x), int(c.rect.center.y), frame.img)
    if d.kind == "drink":
        _, rect = frame.drinks[d.slot]
        x, y, w, h = rect
        r = Box(x, y, x + w, y + h)
        with _phase("drink_calm"):
            _screen_calm()  # 演出 / 横幅期间点饮料游戏不响应（第二十五局 R1、R2 各一次）：先等画面停稳
        device.click(*r.center)
        taps = [[int(r.center.x), int(r.center.y)]]

        def retap():
            device.click(*r.center)
            taps.append([int(r.center.x), int(r.center.y)])

        with _phase("drink_confirm"):
            use = _confirm_drink_use(retap)
        if use is not None:
            taps.append(use)
        return taps
    device.click(*SKIP_BUTTON.center)
    return [[int(SKIP_BUTTON.center.x), int(SKIP_BUTTON.center.y)]]


SELECT_GRACE = 1.5  # 执行后这么久内不做 SELECT 兜底（第十六局每步都在这里看到残影、多等 0.8s 复核）


def _wait_change(before: tuple) -> bool:
    """执行后轮询：每轮一张截图，先读 HUD / 手牌看动作是否生效，没变才查弹窗与 SELECT（都读这一张）。立即开始，不先睡；
    返回得早不会误读中间帧——主循环下一步还要 _stable_frame 两帧一致才决策。
    先看签名再查弹窗：出牌成功后手牌已变，不必再识别卡下方残留的 SELECT（第十六局每步都在这里多等 0.8s 复核残影）；
    弹出的确认框（ターン終了 / 使用確認）压暗画面、签名不变时照常处理，签名变了的由主循环下一轮处理。"""
    start = time.monotonic()
    deadline = start + CHANGE_TIMEOUT
    WAIT_INFO["select"] = False
    while time.monotonic() < deadline:
        img = device.screenshot()
        with _phase("wait_frame"):
            f = Frame(img)
        if f.remaining is None or f.signature != before:
            # 读不到 HUD（动画 / 结算中）也说明动作生效了
            return True
        with _phase("wait_dialogs"):
            # 出牌第二下之后卡还在选中态 / 飞出动画里，SELECT 是残影：SELECT_GRACE 内只查弹窗，之后还在才算卡住
            if _handle_dialogs(img, select=time.monotonic() - start >= SELECT_GRACE):
                return True
        sleep(CHANGE_POLL)
    return False


_LAST_EXEC = {"t": 0.0}  # 上一个考试动作执行完（等完画面变化）的时刻


ACTIONS_FIX_SETTLE = 3.0  # 离上一步不到这么久，行动数为 0 时先确认回合没在自动结束


TURN_END_CHECK_S = 3.0  # 只点了一下的出牌：点完最多等这么久读 HUD，核对回合有没有在没打出的情况下结束


def _turn_ending(frame) -> bool:
    """行动数为 0、画面还停在出牌界面：离上一步不到 ACTIONS_FIX_SETTLE 秒就等到那时再看一眼，剩余回合 / 手牌变了（或读不到）= 回合正在自动结束。"""
    since = time.monotonic() - _LAST_EXEC["t"]
    if since >= ACTIONS_FIX_SETTLE:
        return False
    try:
        a = _lite_sig(frame.img)
        sleep(ACTIONS_FIX_SETTLE - since)
        b = _lite_sig(device.screenshot())
    except Exception:  # noqa: BLE001
        return False
    return a is None or b is None or not _lite_same(a, b)


def _play_observable(card_id: str | None, upgrade: int | None) -> bool:
    """打出这张牌会不会动元気 / 体力（D34 拿它们没变当「没打出去」的证据）。0 消耗、不加元気的牌（眠気等）打出后两者都不变，
    用掉本回合最后一次出牌时回合自然结束，不能据此判没打出去（偶像之路 Mac 15 层 11-14：除外区的眠気一步步从 2 涨到 8）。
    主数据里查不到的牌按「会动」算（保持原判法）。"""
    from hiro import master

    c = master.card(card_id, upgrade or 0) if card_id else None
    if c is None:
        return True
    text = (c.produce_descriptions or "") + c.effect_display_text
    other_cost = bool(c.cost_value) and (c.cost_type or "").rsplit("_", 1)[-1] not in (
        "",
        "Unknown",
    )  # 消耗好印象 / やる気 等
    return bool(c.stamina or c.force_stamina or other_cost) or "元気" in text or "体力" in text


def _play_missed(frame, confirmed: bool, observable: bool = True) -> bool:
    """D34：没看到 SELECT、没点确认的出牌（只点了一下，或第一下没被接收补点了一下），点完读 HUD：
    剩余回合变少、元気 / 体力都没变 = 回合自动结束了，牌没打出去。confirmed：_play_card 看到 SELECT 并点了确认。
    observable=False（打这张牌本来就不动元気 / 体力，见 _play_observable）：没有证据，不判没打出去。"""
    if confirmed or not observable:
        return False
    try:
        a = _lite_sig(frame.img)
        if a is None:
            return False
        deadline, b = time.monotonic() + TURN_END_CHECK_S, None
        while time.monotonic() < deadline:
            b = _lite_sig(device.screenshot())
            if b is not None:
                break
            sleep(0.3)
    except Exception:  # noqa: BLE001
        return False
    if b is None:
        return False
    (rem_a, hp_a, genki_a), (rem_b, hp_b, genki_b) = a[0], b[0]
    return rem_a is not None and rem_b is not None and rem_b < rem_a and hp_a == hp_b and genki_a == genki_b


def _screen_hand_names(frame) -> list | None:
    """识别层手牌（live_slot_mismatch 记录用）：[[card_id, upgrade, name]…]；没有识别层手牌时退回 KAA 的卡。"""
    if getattr(frame, "hand", None) is not None:
        return [[c.get("card_id"), c.get("upgrade"), c.get("name")] for c in frame.hand]
    return [
        [c.card._id, None, c.card.name] if c is not None and c.card is not None else [None, None, None]
        for c in frame.cards or []
    ]


def _screen_slot(frame, state, d) -> int | None:
    """存档里的槽位 → 屏幕槽位。手牌顺序应一致，不一致时按卡 ID 找；饮料按饮料 ID 找。"""
    if d.kind == "play":
        want, up = state.hand[d.slot].card_id, state.hand[d.slot].upgrade
        if getattr(frame, "hand", None) is not None:
            # 识别层手牌（KAA 会把 紙吹雪 认成 ふれんどめもりーず 等，按它找会找不到或错位）
            ids = [(c.get("card_id"), c.get("upgrade")) for c in frame.hand]
        else:
            ids = [(c.card._id, None) if c is not None and c.card is not None else (None, None) for c in frame.cards]

        def same(i: int, strict: bool) -> bool:
            cid, u = ids[i]
            return cid == want and (not strict or u is None or up is None or u == up)

        if d.slot < len(ids) and same(d.slot, True):
            return d.slot
        found = next(
            (i for i in range(len(ids)) if same(i, True)), next((i for i in range(len(ids)) if same(i, False)), None)
        )
        if (
            found is None
            and getattr(frame, "hand", None) is not None
            and len(ids) == len(state.hand)
            and d.slot < len(ids)
        ):
            # 排除法（只用识别层手牌；KAA 兜底在动画中可能错位，不用）：张数一致、其余位置都和存档对得上，只有这一格认不出（main12 R2 T2/T3 エウレカ / えいえいおー 认不出被禁用，
            # 期望 19.9 万 → 11.8 万）：手牌顺序与存档一致，按存档槽位点
            # 只在那一格真的认不出（card_id None）时用；认得出但不是目标（续推抽错的牌）不能点（识屏 c573b72 提醒）
            others = [i for i in range(len(ids)) if i != d.slot]
            if ids[d.slot][0] is None and all(ids[i][0] == state.hand[i].card_id for i in others):
                return d.slot
        return found
    if d.kind == "drink":
        target = next((x for x in state.drinks if x.slot == d.slot), None)
        if target is None:
            return None
        want = target.drink_id
        found = next((i for i, (dr, _) in enumerate(frame.drinks) if dr is not None and dr.id == want), None)
        if found is not None:
            return found
        # 画面上没认出这瓶：存档的饮料顺序与饮料栏从左到右一致（本局 trace 14 步全部核实），按固定槽位点
        rect = drink_slot_rect(d.slot)
        if rect is None:
            return None
        frame.drinks.append((None, rect))
        return len(frame.drinks) - 1
    return None


def _frame_fields(frame: Frame, exam: str) -> dict:
    """一帧画面 → HIF_EXAM 的契约字段（与 hiro.vision.observe.battle_observation 同名）。"""
    return {
        "exam_label": exam,
        "remaining_turns": frame.remaining,
        "hp": frame.hp,
        "genki": frame.genki,
        "hand": [v.to_dict() for v in frame.hand_views()],
        "drinks": [drink_view(i, dr).to_dict() for i, (dr, _) in enumerate(frame.drinks)],
    }


def _save_fields(state: BattleState) -> dict:
    return {
        "remaining_turns": state.remaining_turns, "hp": state.hp, "genki": state.genki, "motivation": state.motivation,
        "impression": state.impression, "score": state.score,
        "hand": [c.to_dict() for c in state.hand], "drinks": [d.to_dict() for d in state.drinks],
    }  # fmt: skip


MEMORY_FILE = "exam_memory.json"
MEMORY_MAX_AGE_S = 3 * 3600


def save_exam_memory(trace_dir, memory: ExamMemory, *, finished: bool = False) -> None:
    """考试记忆落盘到 trace 目录：崩溃 / 重启续跑时读回本场的计划、历史、复制饮料目标、道具剩余次数。"""
    import json

    path = Path(trace_dir) / MEMORY_FILE
    data = {"label": memory.exam, "saved_at": time.time(), "finished": finished, "memory": memory.to_dict()}
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    tmp.replace(path)


def load_exam_memory(trace_dir, label: str) -> tuple[ExamMemory, Path] | None:
    """在当前 trace 目录和同一局的续跑目录（同名前缀 + -rN）里找本场考试未结束的记忆，取最近写入的一份。"""
    import json
    import re

    here = Path(trace_dir)
    base = re.sub(r"-r\d+$", "", here.name)
    dirs = {here, here.parent / base, *here.parent.glob(f"{base}-r*")}
    found = []
    for d in dirs:
        f = d / MEMORY_FILE
        if not f.is_file():
            continue
        try:
            data = json.loads(f.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if (
            data.get("label") != label
            or data.get("finished")
            or time.time() - data.get("saved_at", 0) > MEMORY_MAX_AGE_S
        ):
            continue
        found.append((data["saved_at"], d, data["memory"]))
    if not found:
        return None
    _, d, mem = max(found, key=lambda x: x[0])
    return ExamMemory.from_dict(mem), d


def _plugin(kind: str):
    from hiro import plugins

    return plugins.get(kind)


def mode_of_exam(label: str | None, produce_mode: str | None = None) -> str:
    """考试属于哪个模式（strategy.json 的 exam.<模式> 用）：偶像之路看标签；其余优先看培育 id 的模式族，再看标签前缀。"""
    lab = label or ""
    if lab.startswith("tower"):
        return "tower"
    if lab.startswith("tops"):
        return "tops"
    from hiro.state import modes

    fam = modes.family(produce_mode)
    if fam:
        return fam
    for m in ("hajime", "nia"):
        if lab.startswith(m):
            return m
    return "hif"


_advisor_warned: set[str] = set()


class GuardedAdvisor:
    """strategy.json 选的出招插件外面包一层（spec 4.4 / 4.7）：插件抛异常、返回的不是 Decision、动作不在合法动作里时，
    这一步交给原来的出招（fallback），并计入出错；校验通过才标上插件 id@版本。

    - 「已定」要等这一步真的在游戏里执行成功（run_exam 调 executed）才计：帧过时没点、画面对不上、牌没打出去、点了没变化的步骤
      都被作废，不算插件定的。
    - 开局回调（on_round_start）出错时，这一场剩下的步骤直接交给原来的出招，不再调它；下一场开局会再试一次。"""

    def __init__(
        self,
        plugin,
        fallback,
        label: str,
        point: str,
        *,
        plugin_id: str | None = None,
        mode: str | None = None,
        idol: str | None = None,
    ):
        self.plugin, self.fallback, self.label, self.point = plugin, fallback, label, point
        self.plugin_id, self.mode, self.idol = plugin_id, mode, idol
        self.broken: str | None = None  # 这一场开局回调出错的原因；None = 能用
        self._pending = False  # 最近一次 decide 是插件定的、还没确认执行

    def on_round_start(self, round_no, context) -> None:
        plugin_ctx = context
        pid = self.plugin_id or getattr(self.plugin, "id", None)
        if pid:
            from hiro import strategy as _strategy

            plugin_ctx = dict(context or {})
            eff_idol = self.idol or plugin_ctx.get("idol")
            plugin_ctx["options"] = _strategy.current().options_for(pid, mode=self.mode, idol=eff_idol)
            if (bind := getattr(self.plugin, "bind", None)) is not None:  # 外部插件代理：按偶像取超时、跳过没声明的模式
                bind(mode=self.mode, idol=eff_idol)
        self.broken = self._guard(lambda: self.plugin.on_round_start(round_no, plugin_ctx), "on_round_start")
        if self.fallback is not None:
            self.fallback.on_round_start(round_no, context)

    def on_round_end(self, result) -> None:
        self._guard(lambda: self.plugin.on_round_end(result), "on_round_end")
        if self.fallback is not None:
            self.fallback.on_round_end(result)

    def not_executed(self, action, why: str) -> None:
        self._pending = False  # 这一步作废了：不算插件已定
        for a in (self.plugin, self.fallback):
            if (hook := getattr(a, "not_executed", None)) is not None:
                self._guard(lambda hook=hook: hook(action, why), "not_executed")

    def executed(self, action) -> None:
        """这一步的动作在游戏里生效了（run_exam 调）：如果是插件定的，计一次「已定」，插件有 executed 钩子时告诉它。"""
        if not self._pending:
            return
        from hiro.plugin_record import RECORD

        self._pending = False
        RECORD.decided(self.point, self.label)
        if (hook := getattr(self.plugin, "executed", None)) is not None:
            self._guard(lambda: hook(action), "executed")

    def _decide(self, state, memory, previews, legal):
        """调插件的 decide；strategy.json 的 timeouts 给这个插件写了单步超时时按它限时（设计稿 8.2：原来考试路径不看 timeouts）。"""
        pid = self.plugin_id or getattr(self.plugin, "id", None)
        limit = None
        if pid:
            from hiro import strategy as _strategy

            limit = _strategy.current().explicit_timeout(pid, idol=self.idol)
        if limit is None or getattr(self.plugin, "enforces_timeout", False):  # 外部插件代理自己限时并杀进程
            return self.plugin.decide(state, memory, previews, legal)
        from hiro.brain.plugin_gate import call_with_timeout

        return call_with_timeout(lambda: self.plugin.decide(state, memory, previews, legal), limit, key=f"exam:{pid}")

    def _guard(self, fn, what: str) -> str | None:
        """调插件的钩子；出错时记一次错并返回原因，没出错返回 None。"""
        from hiro.plugin_record import RECORD

        try:
            fn()
        except Exception as e:  # noqa: BLE001  插件的钩子出错不影响考试
            why = f"出招插件 {self.label} {what} 出错：{type(e).__name__}: {e}"
            RECORD.error(self.point, self.label, why)
            return why
        return None

    def decide(self, state, memory, previews, legal):
        from hiro.contracts.decision import SOURCES
        from hiro.plugin_record import RECORD

        self._pending = False
        why = None
        d = None
        if self.broken is not None:
            why = "开局回调出错，这一场不再用它"
        else:
            try:
                d = self._decide(state, memory, previews, legal)
                if d is None:  # 插件这一步不管：交回原来的出招，不算出错
                    RECORD.deferred(self.point, self.label)
                    if self.fallback is None:
                        raise RuntimeError(f"出招插件 {self.label} 这一步不管，也没有原来的出招可交")
                    return self.fallback.decide(state, memory, previews, legal)
                if not isinstance(d, DecisionContract):
                    why = f"返回的不是契约 Decision（{type(d).__name__}）"
                elif not any(d.action == a for a in legal):
                    why = f"动作 {d.action.kind.value} {d.action.args} 不在合法动作里"
            except Exception as e:  # noqa: BLE001
                why = f"出错（{type(e).__name__}: {e}）"
        if why is None and isinstance(d, DecisionContract):
            if d.source not in SOURCES:
                d.source = "plugin"
            d.plugin = self.label
            self._pending = True
            return d
        if self.broken is None:  # 开局回调出错那一次已经记过了，后面每步不重复计
            RECORD.error(self.point, self.label, f"出招插件 {self.label} {why}")
            logger.warning("出招插件 %s %s，这一步交给原来的出招", self.label, why)
        if self.fallback is None:
            raise RuntimeError(f"出招插件 {self.label} {why}，也没有原来的出招可交")
        d = self.fallback.decide(state, memory, previews, legal)
        d.warnings.append(
            f"出招插件 {self.label} {self.broken if self.broken is not None else why}，这一步交给原来的出招"
        )
        return d


def pick_advisor(exam: str, produce_mode: str | None, *, given, idol: str | None = None):
    """strategy.json 给这个模式 / 偶像配了出招插件时用它；没配、没装、不能用时用 given（调用方传入的 / 原来的链）。"""
    from hiro import plugins, strategy
    from hiro.plugin_record import RECORD

    pid = strategy.current().exam_for(mode_of_exam(exam, produce_mode), idol=idol)
    if pid is None:
        return given
    adv = plugins.get_by_id("exam_advisor", pid)
    if adv is None:
        if pid not in _advisor_warned:
            _advisor_warned.add(pid)
            text = f"strategy.json 配了出招插件 {pid!r}，但它没装或不能用，考试用原来的出招"
            logger.warning(text)
            RECORD.warn(text)
        return given
    return adv


def r1_deck_to_note(exam: str, session, context: dict) -> list | None:
    """R1 结束时要记进 finals_context 的牌组（轮间模拟合成 R2 开局用）：本场已经记过牌组就不覆盖（返回 None）——
    私有存档插件开考时从存档记的、续跑读回的都比培育记账准；没记过才用培育记账的牌组（state.produce.deck）兜底。"""
    if exam != "r1" or session is None or context.get("deck"):
        return None
    rows = (getattr(session.state, "produce", None) or {}).get("deck") or []
    return [
        (c["card_id"], int(c.get("upgrade") or 0)) for c in rows if isinstance(c, dict) and c.get("card_id")
    ] or None


def _exam_family(label: str | None, session) -> str | None:
    """这场考试属于哪个模式家族（hif / hajime / nia / tower）：先看局面的 produce.mode，再看考试标签。"""
    from hiro.state.modes import family

    produce = (getattr(getattr(session, "state", None), "produce", None) or {}) if session is not None else {}
    if (f := family(produce.get("mode"))) is not None:
        return f
    lab = str(label or "").lower()
    if lab in ("r1", "r2") or lab.startswith("qualify"):
        return "hif"
    for f in ("hajime", "nia", "tower", "tops"):
        if lab.startswith(f):
            return f
    return None


def seed_max_hp(memory: ExamMemory, session, rec=None, profile=None) -> int | None:
    """开考时给本场考试记忆填最大体力：取培育页头部 OCR 读到的「体力 x/上限」（主循环状态 produce.max_stamina）。
    最大体力随偶像卡等级、开花、账号等级、支援卡等浮动，不写死；考试画面只显示当前体力，所以要在培育页读。
    记忆里已经有（续跑读回）就不覆盖；读不到时用构筑表里这个模式已知的值兜底（IdolProfile.known_max_hp，广 H.I.F 33，
    来源记 profile_known，协调 11-20：续跑 / 开考前没经过培育页 / DMM 页头没读出时，广的固有道具和本战配额模板全失效）；
    再没有就留 None（不猜），日志写明。"""
    if getattr(memory, "max_hp", None):
        return memory.max_hp
    if not hasattr(memory, "set_max_hp"):
        return None  # 不是 ExamMemory（插件自带的记忆）：不管
    produce = (getattr(getattr(session, "state", None), "produce", None) or {}) if session is not None else {}
    value = produce.get("max_stamina")
    if memory.set_max_hp(value, "produce_screen"):
        logger.info("[%s] 最大体力 %s（培育页读数）", memory.exam, memory.max_hp)
    elif (
        known := (getattr(profile, "known_max_hp", None) or {}).get(_exam_family(memory.exam, session))
    ) and memory.set_max_hp(known, "profile_known"):
        outcome.degraded(
            "体力上限读数",
            f"培育页没读出，按 {getattr(profile, 'name', '?')} 的已知值 {memory.max_hp}",
            fallback="构筑表",
            where=str(memory.exam),
        )
    else:
        logger.warning("[%s] 最大体力未读到（培育页没读出体力上限）：半血 / 道具判断按未知处理", memory.exam)
    if rec is not None:
        rec.log("exam_max_hp", exam=memory.exam, max_hp=memory.max_hp, source=memory.max_hp_source)
    return memory.max_hp


def _round_deck(session) -> list:
    """这一场考试的牌组 [(card_id, 强化次数)]：培育记账（R2 含轮间买的）；没有时用 R1 记下的（finals_context）。"""
    rows = []
    if session is not None:
        rows = (getattr(session.state, "produce", None) or {}).get("deck") or []
    deck = [(c["card_id"], int(c.get("upgrade") or 0)) for c in rows if isinstance(c, dict) and c.get("card_id")]
    if deck:
        return deck
    from hiro.state.finals_context import CONTEXT

    return [tuple(x[:2]) for x in CONTEXT.get("deck") or []]


SCHEDULE_PROBED: set[str] = set()  # 已经探测过审查日程的考试标签（再挑戦同一场不再点）


def _not_executed(advisor, action, why: str) -> None:
    """决策给出的动作没在游戏里生效（帧过时没点 / 牌没打出去 / 点了画面没变）：告诉出招插件（可选钩子 not_executed），
    搜索类算法据此把引擎退回出牌前（N.I.A MASTER 第一局 11-18：帧过时没点的 センブリソーダ 在引擎里喝了两次，对账引擎高估 4.56 倍）。"""
    hook = getattr(advisor, "not_executed", None)
    if hook is None:
        return
    try:
        hook(action, why)
    except Exception as e:  # noqa: BLE001  钩子出错不影响执行
        logger.info("出招插件 not_executed 出错：%s: %s", type(e).__name__, e)


def _hand_order_from_source(source) -> bool:
    """局面里的手牌顺序是不是局面来源自己给的（不是画面认出来的）：是就要按卡 id 对到屏幕位置，顺序不同也不会点错。
    考试转接层（ObservationExamStateSource）明说手牌是不是插件给的（hand_from_plugin）：只有体力 / 分数等数值来自存档级插件、
    手牌还是画面的，不能因为可信度报 save 就改成按卡 id 找位置（画面认出的卡 id 和执行器的不一致时，会把能打的牌当成「定位不到」禁用）。
    没有这个属性的局面来源（私有存档插件）照旧：可信度 save 就按卡 id 对位置。"""
    flag = getattr(source, "hand_from_plugin", None)
    return flag if isinstance(flag, bool) else source.confidence() == "save"


def _executed(advisor, action) -> None:
    """这一步的动作在游戏里生效了：告诉包着插件的出招（GuardedAdvisor.executed），由它计「插件已定」。"""
    hook = getattr(advisor, "executed", None)
    if hook is None:
        return
    try:
        hook(action)
    except Exception as e:  # noqa: BLE001  记账出错不影响执行
        logger.info("出招 executed 出错：%s: %s", type(e).__name__, e)


def run_exam(
    brain: BattleBrain,
    exam: str,
    rec: Recorder,
    ended: Callable[[object], bool],  # 传本轮截图
    *,
    target_score: int | None = None,
    session=None,
    source=None,
    advisor=None,
    round_no: int | None = None,
    wrap: Callable[[Any], Any] | None = None,
    deciders=None,
) -> ExamMemory:
    """一场考试的主循环。brain：记忆管理（new_memory / commit）与偶像档案；source / advisor：局面来源与出招（不给时取
    hiro.plugins 注册 / 默认的实现）。session 给出时每个决策点写一条 trace Step（观测 → 状态 → 决策 → 执行结果，带分阶段耗时）。"""
    source = source or _plugin("exam_state_source")
    advisor = advisor or _plugin("exam_advisor")
    # 2026-11-25 插件架构：strategy.json 可按模式换出招插件、配数据来源（没配时下面两行什么都不改）
    from hiro import plugins as _plugins
    from hiro import strategy as _strategy
    from hiro.runtime.loop import TakeoverInterrupted

    st = getattr(session, "state", None)
    produce = (st.produce if st is not None else None) or {}
    produce_mode = produce.get("mode")
    exam_mode = mode_of_exam(exam, produce_mode)
    exam_idol = (brain.profile.idol_id if (brain is not None and brain.profile) else None) or produce.get("idol")
    picked = (
        pick_advisor(exam, produce_mode, given=advisor, idol=exam_idol)
        if exam_idol is not None
        else pick_advisor(exam, produce_mode, given=advisor)
    )
    if picked is not advisor:  # 选了插件：出错 / 不合法时这一步交给原来的出招
        # cast 成 Any：和原来无类型的插件一样，不让具体类型改变下游老代码的类型推导
        pid = _strategy.current().exam_for(exam_mode, idol=exam_idol)
        advisor = cast(
            Any,
            GuardedAdvisor(
                picked,
                advisor,
                _plugins.label(picked),
                f"exam.{exam_mode}",
                plugin_id=pid,
                mode=exam_mode,
                idol=exam_idol,
            ),
        )
    if wrap is not None and advisor is not None:
        # 包在最后选定的出招外面（刷回忆的 BAD 停手要压过 strategy.json 选的插件，CodeRabbit #198）
        advisor = wrap(advisor)
    if source is not None and _strategy.current().sources:
        from hiro.defaults.exam_bridge import ObservationExamStateSource

        source = ObservationExamStateSource(source)
    # Windows DMM H.I.F 本战 R2 首批考试数值直读主来源包装（已内建 R2 直读的 ScreenExamStateSource 不重复包装）
    from hiro.defaults.exam_state import ScreenExamStateSource
    from hiro.devices.exam_direct import DmmR2ExamStateSource, HifR2DirectObserver, is_hif_r2

    if source is not None and not isinstance(source, (DmmR2ExamStateSource, ScreenExamStateSource)) and is_hif_r2(exam):
        r2_fetcher = getattr(device, "read_r2_exam_snapshot", None)
        if callable(r2_fetcher):
            from hiro.devices.exam_direct import DirectExamSnapshot

            sess_key = getattr(device, "session_key", "") or "dmm-session"
            exam_uid = f"{exam}:{id(session) if session is not None else id(rec)}"
            obs_r2 = HifR2DirectObserver(session_key=sess_key, exam_id=exam_uid, exam_label=exam)

            def _fetch_r2(dp: int) -> DirectExamSnapshot | None:
                got = r2_fetcher(exam_uid, dp)
                return got if isinstance(got, DirectExamSnapshot) else None

            source = DmmR2ExamStateSource(source, observer=obs_r2, fetch_snapshot=_fetch_r2)
    if source is None or advisor is None:
        raise RuntimeError("考试需要 ExamStateSource 与 ExamAdvisor 插件（hiro.plugins），一个都没拿到")
    memory = brain.new_memory(exam)
    restored = None
    _RUN.update(exam=exam, session=session, saved=set(), deciders=deciders, brain=brain, move_src=None)
    # 同一场考试连续没有进展的次数 [场次, 次数]：记在会话上（本局内跨交回 / 重进），有进展清零，换一场重计
    stall = getattr(session, "exam_stall", None)
    if not stall or stall[0] != exam:
        stall = [exam, 0]
        if session is not None:
            setattr(session, "exam_stall", stall)  # noqa: B010  Session 上没有声明这个字段
    left = _LeftExam()
    if session is not None:
        session.state.exam_session.label = exam
        if (got := load_exam_memory(session.trace.dir, exam)) is not None:
            memory, restored = got
            rec.log(
                "exam_memory_restored",
                exam=exam,
                source=str(restored),
                turn=memory.turn,
                last_remaining=memory.last_remaining,
            )
            session.note(f"读回本场考试记忆（{restored.name}）：T{memory.turn}")
    if restored is None:
        stall[1] = 0  # 没有没打完的记忆可读：新的一场（同名的再挑戦），不接着上一场的没进展次数
    seed_max_hp(memory, session, rec, brain.profile)
    begin_ctx = {
        "exam": exam,
        "profile": brain.profile,
        "target_score": target_score,
        "session": session,
        "brain": brain,
        "rec": rec,
    }
    if callable(getattr(device, "ui_snapshot", None)) or callable(getattr(device, "read_r2_exam_snapshot", None)):
        begin_ctx["direct_provider"] = device
    source.begin(begin_ctx)
    _DIRECT_R2_STATE["active"] = bool(
        is_hif_r2(exam)
        and (getattr(source, "_r2_observer", None) is not None or isinstance(source, DmmR2ExamStateSource))
    )
    advisor.on_round_start(round_no if round_no is not None else (2 if exam == "r2" else 1),
                           {"exam": exam, "idol": brain.profile.idol_id if brain.profile else None, "brain": brain, "max_hp": getattr(memory, "max_hp", None),
                            "deck": _round_deck(session), "session": session})  # fmt: skip
    rec.log(
        "exam_brain_start",
        exam=exam,
        profile=brain.profile.idol_id if brain.profile else None,
        source=source.confidence(),
    )
    failures = 0
    wait_state = BoundedWait(LIVE_WAIT_S)  # 局面来源暂时给不出（返回 None）时最多等这么久，之后换帧重读
    stable_wait = BoundedWait(STABLE_WAIT_S)
    PHASES.clear()
    animating = True  # 开场 / 动作生效后：到下一帧稳定决策之前都算动画，点舞台空白处推进
    stale_streak = 0
    _anim["taps"] = 0
    unusable_since = None
    t_cycle = time.monotonic()
    last_action = None
    UNPLAYABLE["hit"] = False
    result_info: dict = {}
    last_state = None
    progress_t, progress_remaining = active_clock(), None  # 活动时钟：录屏暂停期间不走
    beat_t = progress_t  # 上一拍开头的时刻
    try:
        for _ in Loop(interval=0.1):
            now = active_clock()
            if now - beat_t >= EXAM_GAP_S:
                # 卡住的那段不算进没进展的时间；补偿后不推到 now 之后（CodeRabbit #420）
                progress_t = min(progress_t + now - beat_t, now)
            beat_t = now
            if (idle := now - progress_t) >= EXAM_STALL_S:
                logger.error(
                    "[%s] 考试 %.0fs 没有进展（没有动作生效、残りターン 没变），退出考试循环交回主循环", exam, idle
                )
                rec.log(
                    "exam_stalled", exam=exam, idle_s=round(idle, 1), turn=memory.turn, remaining=progress_remaining
                )
                stall[1] += 1
                if stall[1] >= EXAM_STALL_REPEAT:
                    # 交回重进后还是一个动作都没生效：再交回也是空转（还会连点「跳过回合」），停机
                    raise ResumeBlocked(
                        f"[{exam}] 考试连续 {stall[1]} 次 {EXAM_STALL_S:.0f}s 没有进展（交回主循环重进也没用）"
                    )
                # 交回主循环重新判页（HandBack）：框被关掉、画面回到考试时考试处理器还能接着打（本场记忆存成没打完、场次沿用）；
                # 以前是正常返回，收尾后考试入口关门，回到考试画面只能等主循环停机。恢复记录由主循环记（Runtime._hand_back）
                raise HandBack(f"[{exam}] 考试 {idle:.0f}s 没有进展，退出考试循环交回主循环", kind="exam_stall",
                               limit=EXAM_STALL_LIMIT, category="unhandled")  # fmt: skip
            img = device.screenshot()
            with _phase("dialogs"):
                slow = unusable_since is not None and time.monotonic() - unusable_since >= SLOW_DIALOG_AFTER
                if _handle_dialogs(img, slow=slow):
                    _guard_dialog_loop(img, session, memory, last_action, exam)
                    left.reset()  # 中间处理过弹窗：之前问到的判页不算「连续」
                    continue
            with _phase("ended"):
                if ended(img):
                    break
            frame = None
            if animating and not slow:
                with _phase("settle_fast"):
                    frame = _settle_fast(img)
                if frame is None:
                    img = device.screenshot()
            stable_wait.start()
            if frame is None:
                with _phase("stable_frame"):
                    frame = _stable_frame(accept_unstable=stable_wait.expired(), first=img)
            if frame is not None and animating:
                animating = False
                PHASES["settle"] = PHASES.get("settle", 0.0) + (time.monotonic() - t_cycle) * 1000
            if frame is None:
                if unusable_since is None:
                    unusable_since = time.monotonic()
                elif (page := left.check(img, time.monotonic() - unusable_since)) is not None:
                    if page in EXAM_END_PAGES:
                        logger.warning("[%s] 画面已经是 %s（结束判断没认出来）：按考试结束，交给收尾", exam, page)
                        rec.log("exam_left", exam=exam, page=page, ended=True)
                        break
                    rec.log("exam_left", exam=exam, page=page, ended=False)
                    raise HandBack(
                        f"[{exam}] 考试里画面变成 {page}（不是考试帧 {time.monotonic() - unusable_since:.0f}s）：交回主循环处理",
                        kind="exam_left",
                        category="page_misjudged",
                    )
                continue
            unusable_since = None
            left.reset()
            if callable(getattr(source, "prepare_frame", None)):
                source.prepare_frame(frame)
            if frame.remaining is not None and frame.remaining != progress_remaining:
                if progress_remaining is not None:
                    stall[1] = 0  # 这一趟里剩余回合真的变了（重进后第一次读到不算）
                progress_t, progress_remaining = active_clock(), frame.remaining
            if UNPLAYABLE.pop("hit", False) and last_action is not None:
                memory.block(last_action)
                why = UNPLAYABLE.pop("why", None) or "使用条件不满足（一直停在选中态）"
                logger.warning("[%s] %s %s，本回合禁用", exam, last_action, why)
                if session is not None:
                    session.recover("tap_no_effect", f"{last_action} {why}，本回合禁用")
            if restored is not None:
                if (
                    frame.remaining is not None
                    and memory.last_remaining is not None
                    and frame.remaining > memory.last_remaining
                ):
                    rec.log(
                        "exam_memory_discarded",
                        exam=exam,
                        screen_remaining=frame.remaining,
                        memory_remaining=memory.last_remaining,
                    )
                    memory = brain.new_memory(exam)  # 画面剩余回合比记忆多：不是同一场（再挑戦 / 新开）
                    seed_max_hp(memory, session, rec, brain.profile)
                    stall[1] = 0
                restored = None
            if stable_wait.waited >= STABLE_WAIT_S and session is not None:
                session.note(f"画面 {stable_wait.waited:.0f}s 不稳定，用单帧出决策")
            stable_wait.reset()
            if (schedule_probe.enabled() and schedule_probe.should_probe(exam) and exam not in SCHEDULE_PROBED and memory.turn <= 1
                    and restored is None and frame.remaining is not None):  # fmt: skip
                # 审查日程探测（默认关）：每场考试第 1 回合出牌前点开一次，存帧、关掉、记耗时，回到考试画面后重新截图再决策
                SCHEDULE_PROBED.add(exam)
                from hiro.vision.schedule import read_schedule_panel

                report_progress("读取审查日程", page="HIF_EXAM")
                with _phase("schedule_probe"):
                    got = schedule_probe.probe(frame.img, exam=exam, shoot=device.screenshot, click=lambda x, y: device.click(x, y),
                                               ocr_boxes=ops.ocr_boxes, is_exam=schedule_probe.back_in_exam, log=rec.log,
                                               note=session.note if session is not None else None, read_panel=read_schedule_panel,
                                               swipe=lambda *a: device.swipe(*a), total_turns=frame.remaining)  # fmt: skip
                if (fixed := schedule_probe.exam_from_panel(exam, got.get("panel"))) is not None:
                    # 面板写着这是第几场选拔，和标签不符：以面板为准，局面来源 / 出招重新开这一场（第 1 回合，还没出牌）
                    logger.warning(
                        "[%s] 审查日程面板写的是 %s：改用 %s", exam, got["panel"].get("pass_text"), fixed
                    )  # 不算降级（换成更准的场次）
                    if session is not None:
                        session.note(f"场次以审查日程面板为准：{exam} → {fixed}（{got['panel'].get('pass_text')}）")
                        session.state.exam_session.label = fixed
                    rec.log("exam_label_fixed", exam=exam, fixed=fixed, pass_text=got["panel"].get("pass_text"))
                    SCHEDULE_PROBED.add(fixed)
                    exam = fixed
                    memory = brain.new_memory(exam)
                    seed_max_hp(memory, session, rec, brain.profile)
                    source.begin({"exam": exam, "profile": brain.profile, "target_score": target_score, "session": session,
                                  "brain": brain, "rec": rec})  # fmt: skip
                    advisor.on_round_start(round_no if round_no is not None else 1,
                                           {"exam": exam, "idol": brain.profile.idol_id if brain.profile else None, "brain": brain,
                                            "max_hp": getattr(memory, "max_hp", None), "deck": _round_deck(session), "session": session})  # fmt: skip
                schedule_probe.apply_panel(got.get("panel"), session, memory)
                animating = True
                continue
            # ---- 局面（插件）
            with _phase("state_read"):
                state, why = source.read(frame, memory)
            if state is None:
                # 来源暂时给不出（过场白光 hand_overlay、存档还没写到这一步…）：有界等待，换帧重读
                wait_state.start()
                _count(f"state_none_{(why or 'unknown')[:20]}")
                if not wait_state.expired():
                    _move_to_redo()
                    animating = True
                    continue
                rec.log(
                    "exam_state_unavailable",
                    exam=exam,
                    reason=why,
                    waited=round(wait_state.waited, 1),
                    remaining=frame.remaining,
                )
                if session is not None:
                    session.note(f"局面来源 {wait_state.waited:.1f}s 给不出局面（{why}），换帧重读")
                wait_state.reset()
                _move_to_redo()
                animating = True
                continue
            wait_state.reset()
            if str(exam).startswith("tops-") and stale_streak < STALE_MAX:
                from hiro.vision.hand_slots import played_card_floating

                if (
                    played_card_floating(frame.img)
                    or _tops_sleep_transition(exam, state, frame.img)
                    or _tops_effect_transition(exam, state, frame.img)
                ):
                    stale_streak += 1
                    _count("stale_frame")
                    logger.debug("[%s] 决策前跳过过渡帧（刚打出的牌仍停在画面中间），等待动画结束", exam)
                    sleep(0.28)
                    _move_to_redo()
                    animating = True
                    continue
            last_state = state
            obs = session.last if session is not None else None
            # ---- 决策（插件）
            remaining = frame.remaining
            report_progress(
                f"剩余 {remaining} 回合，正在计算出牌" if remaining is not None else "正在计算出牌", page="HIF_EXAM"
            )
            t_decide = time.monotonic()
            previews = source.previews(state)
            legal = [Action.from_legal(a) for a in state.legal_actions()]
            contract = advisor.decide(state, memory, previews, legal)
            d = contract.to_battle()
            r2_res = getattr(source, "last_r2_resolution", None) or getattr(source, "last_resolution", None)
            extra_r2 = (
                {"r2_source": r2_res.source, "r2_fallback_reason": r2_res.fallback_reason} if r2_res is not None else {}
            )
            rec.log(
                "battle_decision",
                image=frame.img,
                exam=exam,
                source=source.confidence(),
                contract=contract.to_dict(),
                **extra_r2,
            )
            logger.info("[%s T%s] %s ← %s：%s", exam, memory.turn, d.action, d.source, d.reason)
            todo = d
            if d.kind == "drink" or (d.kind == "play" and _hand_order_from_source(source)):
                # 局面槽位（存档顺序 / 饮料栏格位）→ 画面槽位：按卡 / 饮料 ID 映射
                slot = _screen_slot(frame, state, d)
                if slot is None:
                    what = (
                        next((x.name for x in state.drinks if x.slot == d.slot), d.action)
                        if d.kind == "drink"
                        else state.hand[d.slot].name
                    )
                    memory.block(d.action)
                    contract.warnings.append(f"{what} 在画面上定位不到，本回合不再选它")
                    _not_executed(advisor, d.action, f"{what} 在画面上定位不到")  # 这步没执行：出招插件撤回已记的动作
                    if session is not None:
                        session.recover("page_misjudged", f"局面与画面对不上：{d.action}（{what}），本回合禁用该动作")
                        session.record(obs, decision=contract)
                    _move_to_redo((time.monotonic() - t_decide) * 1000)
                    continue
                todo = Decision(f"{d.kind}:{slot}", d.reason, d.source, d.plan, d.line, d.warnings)
            with _phase("tap_check"):
                stale = _stale_before_tap(frame) if stale_streak < STALE_MAX else None
            if stale is not None:
                stale_streak += 1
                _count("stale_frame")  # 决策帧过时（报告 exam_settle.stale_frames）
                rec.log("exam_stale_frame", exam=exam, action=d.action, reason=stale, remaining=frame.remaining)
                logger.warning("[%s] 决策帧已过时（%s）：不点 %s，重新决策", exam, stale, d.action)
                _not_executed(advisor, d.action, f"决策帧已过时（{stale}）")
                if session is not None:
                    session.recover(
                        "page_misjudged", f"决策帧与点击前画面不一致（{stale}），{d.action} 不执行，重新决策"
                    )
                animating = True
                _move_to_redo((time.monotonic() - t_decide) * 1000)
                continue
            stale_streak = 0
            # ---- 执行
            t_tap = time.monotonic()
            with _phase("execute"):
                taps = _execute(todo, frame)
            last_action = d.action
            try:  # 这一步要是触发选卡移动，移动页按它定目的地（N280）；只是辅助信息，出错不打断考试
                _RUN["move_src"] = move_source(state, d)
            except Exception:  # noqa: BLE001
                logger.debug("读选卡移动效果出错", exc_info=True)
                _RUN["move_src"] = None
            with _phase("wait_change"):
                changed = _wait_change(frame.signature)
            missed = None
            if changed and todo.kind == "play":
                with _phase("play_verify"):
                    card = state.hand[d.slot] if d.kind == "play" and 0 <= d.slot < len(state.hand) else None
                    observable = (
                        _play_observable(getattr(card, "card_id", None), getattr(card, "upgrade", None))
                        if card
                        else True
                    )
                    if _play_missed(frame, PLAY_RESULT["confirmed"], observable):
                        missed = "回合自动结束了，牌没打出去（没看到 SELECT、没点确认；剩余回合减少、元気 / 体力没变）"
            t_done = time.monotonic()
            _LAST_EXEC["t"] = t_done
            result = ExecutionResult(action=Action.from_legal(todo.action), ok=changed and missed is None, taps=taps,
                                     waited_s=round(t_done - t_tap, 3), page_before="HIF_EXAM", page_after="HIF_EXAM", expected_transition=True,
                                     retries=failures, error=missed if missed is not None else None if changed else "画面未变化",
                                     seconds=round(t_done - t_tap, 3))  # fmt: skip
            if missed is not None:
                logger.warning("[%s] %s：%s，回到主循环重读", exam, d.action, missed)
                _not_executed(advisor, d.action, missed)
                rec.log("battle_play_missed_turn_end", exam=exam, action=d.action, remaining=frame.remaining)
                memory.plan = []
                if session is not None:
                    session.recover("tap_no_effect", f"{d.action} {missed}")
                    session.note(f"blunder:play_missed_turn_end D34 {d.action}")
            elif changed:
                if todo.kind != "play" or PLAY_RESULT["confirmed"]:
                    # 没看到 SELECT、没点确认的出牌：画面变了可能只是卡停在选中态（G1-F6），不算进展；真打出去了剩余回合会变
                    progress_t = active_clock()
                    stall[1] = 0
                brain.commit(state, memory, d)
                source.executed(Action.from_legal(d.action), result)
                if not WAIT_INFO["select"] and not UNPLAYABLE.get("hit"):
                    # 只是补点了停在选中态的 SELECT、或再点超限取消了选中（本回合禁用）：局面没变，不算插件的决定生效
                    _executed(advisor, d.action)
                failures = 0
                if session is not None:
                    save_exam_memory(session.trace.dir, memory)
            else:
                failures += 1
                memory.plan = []
                _not_executed(advisor, d.action, "执行后画面未变化")
                rec.log("battle_action_no_effect", exam=exam, action=d.action, failures=failures)
                if session is not None:
                    session.recover(
                        "tap_no_effect", f"{d.action} 执行后画面 {CHANGE_TIMEOUT:.0f}s 未变（第 {failures} 次）"
                    )
                if failures >= 3:
                    logger.warning("连续 %d 次动作无效，跳过回合", failures)
                    device.click(*SKIP_BUTTON.center)
                    if session is not None:
                        session.note("连续 3 次动作无效，强制跳过回合")
                    failures = 0
            if session is not None:
                session.record(obs, decision=contract, previews=previews or [], execution=result,
                               timings_ms={"shot_to_tap": (t_tap - frame.t) * 1000, "decide": (t_tap - t_decide) * 1000,
                                           "wait_change": (t_done - t_tap) * 1000, "cycle": (t_done - t_cycle) * 1000,
                                           "anim_taps": _anim["taps"], **_take_phases()})  # fmt: skip
                _guard_repeated_decision(session, memory, d, exam)
            PHASES.clear()
            _anim["taps"] = 0
            t_cycle = t_done
            animating = animating or changed
        result_info = {"exam": exam, "turns": memory.turn, "history": memory.history}
    except TakeoverInterrupted:
        # 保留已执行动作的历史；复制效果、P 道具次数等可能已被玩家用掉，交给新画面确认。
        memory.plan.clear()
        memory.expected_hand = None
        memory.blocked.clear()
        memory.repeat_pending, memory.repeat_target = False, None
        memory.actions_left = 1
        memory.item_charges_left = None
        memory.resync_turn = True
        raise
    finally:
        _DIRECT_R2_STATE["active"] = False
        rec.log("exam_brain_end", exam=exam, turns=memory.turn, history=memory.history)
        if last_state is not None:  # 本战 R1：剩下的饮料和三属性倍率记进 finals_context，轮间 / R2 决策用（只记 r1）
            from hiro.state.finals_context import CONTEXT, note_exam

            seen = getattr(memory, "attr_permil", None) or {}
            permil = {**{k: v for k, v in seen.items() if v}, **(CONTEXT.get("permil") or {})} if exam == "r1" else seen
            deck = r1_deck_to_note(exam, session, CONTEXT)
            note_exam(exam, deck=deck, drinks=[x.drink_id for x in last_state.drinks if getattr(x, "drink_id", None)], permil=permil,
                      max_hp=getattr(memory, "max_hp", None), trace_dir=session.trace.dir if session is not None else None)  # fmt: skip
        source.end(result_info or None)
        advisor.on_round_end(result_info or None)
        if session is not None:
            # 接管、卡住或交回主循环都不算打完；下次认出同场考试仍可读回记忆。
            save_exam_memory(session.trace.dir, memory, finished=bool(result_info))
    return memory
