"""N.I.A 采样模式（新主循环）：从プロデュース选 N.I.A PRO 开局，共用页走现有处理器 + 3940a9 的 hajime_nia 规则，
认不出 / 没有处理器的页存帧、停下交人，人手动处理后 resume 接着跑。边跑边存帧，N.I.A 的识别从这批帧长起来。

    PYTHONPATH=src python -m hiro.runtime.nia_sample new    --idol i_card-skin-shro-3-007 [--difficulty pro] [--main-attr Da]
    PYTHONPATH=src python -m hiro.runtime.nia_sample resume --idol i_card-skin-shro-3-007

- KAA 不支持 N.I.A（produce.py 四处直接抛 UnsupportedProduceScenarioError），所以只能走新主循环。
- 开局：培育入口 → 剧本页翻到 N.I.A（Produce.LogoNia）→ OCR 点「プロ / PRO」（或 --difficulty master）→ 第 1–4 步同 H.I.F 选拔
  （选偶像 / 支援卡 + 租借 / 回忆核对 / 加成，编成号按开局编成方案）→ プロデュース開始。
- 状态里写 produce.mode = produce-004（PRO）/ produce-005（MASTER），决策器按它走 hiro.brain.hajime_nia。
- 认不出的画面：不点（Runtime 原来会连点空白，N.I.A 的新页面上不安全），连续 UNKNOWN_STOP_S 秒还认不出就存帧停下；
  没有处理器、也不在「点一下就过」名单里的页同样处理。横屏 LIVE 不算。
- 考试：判成 HIF_EXAM / EXAM / TOWER_EXAM 都按考试打，标签 nia-mid1 / nia-mid2 / nia-final（按进了几场，8a3a1e7 的中转层认）。
- 存帧：画面变了（灰度缩略图平均差 ≥ FRAME_DIFF）或页面名变了就存一张 JPEG q95，frames.jsonl 记 {seq, t, file, page, source}。
退出码：0 打完，3 停下交人（ResumeBlocked / 设备错误），2 参数 / 编成号缺。
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import time
from pathlib import Path

from hiro import outcome
from hiro.loop.errors import ResumeBlocked
from hiro.runtime import nav, opening

import cv2
import numpy as np

logger = logging.getLogger(__name__)

MODES = {"pro": "produce-004", "master": "produce-005"}
DIFFICULTY_WORDS = {"pro": ("プロ", "PRO"), "master": ("マスター", "MASTER")}
DIFFICULTY_BAND = (700, 1000)  # 剧本页难度按钮的 y 范围（N.I.A 剧本页「プロ / マスター」约 y 876）
# 初的剧本页有两种：普通「初」（レギュラー / プロ / マスター）和「初 LEGEND」（只有レジェンド），左下的「初 ⇄」圆按钮切换。
# 11-22 DMM：上次停在 LEGEND，找不到「レギュラー」40 秒超时。要的难度按钮不在、画面是另一种时点这个按钮
HAJIME_SWITCH = (75, 755)
# 实机 OCR 把「レジェンド」读成「レジエンド」（下面一行「LEGEND」照常）
LEGEND_WORDS = ("レジェンド", "レジエンド", "LEGEND")
# 普通「初」页的难度按钮字样（子串比较：OCR 读成「レギユラー」这类时其他几个照样认得出）。「プロ」只比整词：「プロデュース」也含它
REGULAR_PAGE_WORDS = ("ギュラー", "ギユラー", "REGULAR", "マスター", "MASTER")
SWITCH_GAP_S = 3.0
# 「初 ⇄」点了这么多次还没看到要的那种初：多半点偏了（坐标按 720×1280 竖屏写的）或这一种还没解放，停下交人
SWITCH_MAX = 4
AP_COST = 20
UNKNOWN_STOP_S = 15.0
IDLE_GAP_S = 30.0  # advance 两次调用隔这么久就算中间有别的处理器干过活，认不出计时重来（N121）
FRAME_DIFF = 4.0
DEFAULT_OUT = Path(".temp") / "nia-mac" / "frames"  # 相对仓库根目录（已被 .gitignore 挡住）
STAGES = ("nia-mid1", "nia-mid2", "nia-final")


# ---------------------------------------------------------------- 开局
LOCKED_AFTER_TAPS = (
    6  # 同一难度点了这么多次（约 13 秒）还在剧本页：难度多半还锁着，停下（以前点满 40 秒超时，看不出原因）
)


def _unlock_hint(f) -> str | None:
    """剧本页上的解放条件说明（「初星課題40達成で解放」这类）；没有 None。"""
    return next((t.text.replace(" ", "") for t in f.texts if "解放" in t.text), None)


def _other_hajime_page(texts, words) -> bool:
    """初的剧本页，但显示的是另一种（要普通难度时画面是 LEGEND；要 LEGEND 时画面是レギュラー / プロ / マスター）。"""
    lo, hi = DIFFICULTY_BAND
    band = [t.text.replace(" ", "") for t in texts if lo <= t.rect.center.y <= hi]
    if not any("初" in t.text for t in texts):
        return False
    legend = any(w in t for t in band for w in LEGEND_WORDS)
    regular = any(w in t for t in band for w in REGULAR_PAGE_WORDS) or any(t in ("プロ", "PRO") for t in band)
    if any(w in LEGEND_WORDS for w in words):  # 要 LEGEND
        return regular and not legend
    return legend and not any(w in t for t in band for w in ("ギュラー", "ギユラー", "REGULAR"))


EVENT_RESETS = 2  # 点难度前发现开关又不对时最多再切几次（接管时被改了）


def choose_difficulty(
    rt,
    difficulty: str,
    timeout: float = opening.MODE_TIMEOUT,
    *,
    words: tuple[str, ...] | None = None,
    mode: str = "nia",
    event: bool | None = None,
    set_event: bool = False,
) -> None:
    """剧本页点难度按钮（OCR 找「プロ / PRO」），直到进了第 1 步。AP 不足只喝 APドリンク（同 opening.choose_mode）。
    words：按钮字样（初的「レギュラー / REGULAR」由 hiro.runtime.hajime 传），不给按 DIFFICULTY_WORDS。
    set_event：第一次认出要点的难度按钮时（已经在对的那一种初上：初 / 初 LEGEND 要先点「初 ⇄」切）、点它之前，
    按 event 切剧本页的「イベントモード」开关（opening.set_event_mode，event=None 只读不点）。必须在点「初 ⇄」换好页之后读开关，
    否则读到的是换页前那一页的。"""
    from hiro.loop import ap_refill
    from hiro.state import unlocks

    words = words or DIFFICULTY_WORDS[difficulty]
    state = {
        "refilled": False,
        "taps": 0,
        "hint": None,
        "switched": None,
        "switches": 0,
        "event_pending": set_event,
        "mismatch": 0,
    }

    feature = f"features.difficulty.{mode}.{difficulty}"

    def step(f):
        if nav.find(f, "Produce.TextStepIndicator1") is not None:
            if state["taps"]:
                unlocks.record(feature, unlocks.OPEN)  # 点了这一档进了第 1 步：开放的（档案误记 locked 时改回来）
            return True
        if nav.find(f, "Produce.TextAPInsufficient") is not None:
            state["mismatch"] = 0
            if state["refilled"]:
                raise ResumeBlocked("喝过 APドリンク 后仍然 AP 不足，停下")
            r = ap_refill.refill(lambda: rt.screen.shot().img, rt.device.tap, opening._ocr, extra_ap=0, sleep=rt.sleep, clock=rt.clock,
                                 log=logger.warning)  # fmt: skip
            if not r["ok"]:
                raise ResumeBlocked(f"AP 不足，APドリンク 没补上：{r['error']}")
            state["refilled"] = True
            return None
        if state["hint"] is None:
            state["hint"] = _unlock_hint(f)  # 点锁住的难度只闪一两秒「初星課題40達成で解放」：哪一帧截到就记下
        lo, hi = DIFFICULTY_BAND
        btn = next(
            (t for t in f.texts if lo <= t.rect.center.y <= hi and any(w == t.text.replace(" ", "") for w in words)),
            None,
        )
        if btn is None:
            # 「连着 2 帧对不上」要真的连着：没认出难度按钮的帧（过渡帧）打断计数（#652 CodeRabbit）
            state["mismatch"] = 0
        if btn is not None:
            if state["event_pending"]:
                return "event"  # 到了对的那一页：先出去切活动模式开关，回来再点难度
            # 切好之后、第一次点难度之前开关又不对了（手动接管时被改了，drive 接管回来重新截图接着走）：连着 2 帧对不上才回去再切。
            # 只在还没点过难度、画面上没弹框时看（点过之后的过渡帧 / AP 不足框会把开关那块压暗，单帧会误判）；读不清沿用刚才核对的结果
            recheck = set_event and event is not None and not state["taps"] and not getattr(f, "has_dialog", False)
            sw = opening.read_event_switch(f, mode) if recheck else None
            if sw is not None and sw[0] is not None and sw[0] is not event:
                state["mismatch"] += 1
                if state["mismatch"] >= 2:
                    state["mismatch"] = 0
                    logger.warning(
                        "剧本页难度：点之前开关又是%s的（接管时改过？），回去再切一次", "开" if sw[0] else "关"
                    )
                    return "event"
                return None
            state["mismatch"] = 0
            if state["taps"] >= LOCKED_AFTER_TAPS:
                # 11-25 初 プロ：按钮带锁，点了不进第 1 步。锁图标和按钮外圈都是白线，像素判据分不开，按点击次数停
                hint = state["hint"] or _unlock_hint(f)
                # N235（12-06 Mac N.I.A MASTER）：见到「解放」字样才记进账号开放档案，下次开局前（写编成之前）就停，
                # 不再白写 5 分钟编成。没见到字样多半只是点偏了，只停不记（记了也没有出口）
                if hint:
                    unlocks.record(feature, unlocks.LOCKED, hint)
                raise ResumeBlocked(
                    f"难度「{btn.text}」点了 {state['taps']} 次还在剧本页，多半还没解放"
                    + (f"：{hint}" if hint else "（按钮上有锁时看剧本页的解放条件）")
                )
            logger.info("剧本页难度：点「%s」%s", btn.text, tuple(btn.rect.center))
            rt.device.tap(*btn.rect.center)
            state["taps"] += 1
            rt.sleep(1.5)
        elif _other_hajime_page(f.texts, words) and (
            state["switched"] is None or rt.clock() - state["switched"] >= SWITCH_GAP_S
        ):
            if state["switches"] >= SWITCH_MAX:
                hint = state["hint"] or _unlock_hint(f)
                raise ResumeBlocked(
                    f"剧本页点了 {state['switches']} 次左下「初 ⇄」还没看到「{words[0]}」：多半点偏了，或者这一种还没解放"
                    + (f"：{hint}" if hint else "")
                )
            logger.info("剧本页难度：画面是另一种「初」（找「%s」），点左下「初 ⇄」切换", words[0])
            rt.device.tap(*HAJIME_SWITCH)
            state["switched"] = rt.clock()
            state["switches"] += 1
            rt.sleep(1.5)
        return None

    if rt.drive(step, timeout, f"进 {difficulty}", progress_text="选择培育难度") != "event":
        return
    for _ in range(EVENT_RESETS + 1):
        event_on = opening.set_event_mode(rt, event, scenario=mode)
        state["event_pending"] = False
        try:
            if rt.drive(step, timeout, f"进 {difficulty}", progress_text="选择培育难度") != "event":
                return
        except ResumeBlocked as e:
            if event_on and "没完成" in str(e):  # 只补超时：AP / 锁住等别的停下原因照原样
                e.args = (f"{e}；活动模式开着：活动模式下难度按钮可能换了位置或少了一档，可以改用普通模式试试",)
            raise
    raise ResumeBlocked(
        f"点难度之前读到活动模式开关和要的（{'开' if event else '关'}）不一样，重新核对了 {EVENT_RESETS + 1} 次还是这样"
        "（接管时被改了，或者开关读不稳），停下，没开局（游戏里开关可能已经切过）"
    )


def new_produce(rt, difficulty: str, *, event: bool | None = None, **prep) -> None:
    """培育入口 → N.I.A →（按 event 切剧本页イベントモード）→ 难度 → 第 1–4 步（同 H.I.F 选拔）→ プロデュース開始（使用者放行开局后才跑）。"""
    if opening.enter_produce(rt, new=True) != "new":
        raise ResumeBlocked("没进到剧本选择页")
    opening.select_scenario(rt, "Produce.LogoNia")
    choose_difficulty(
        rt, difficulty, event=event, set_event=True
    )  # 点难度之前切「イベントモード」（None = 保持游戏现状）
    opening.prepare(rt, "qualify", scope=f"nia:{difficulty}", **prep)
    opening.start(rt)


# ---------------------------------------------------------------- 续跑：接上选档记录
def inherit_next_exam(out: Path, trace: str | None) -> Path | None:
    """N237（12-06 Mac N.I.A PRO 花海咲季）：选档时把这一场的场次 / 档位写进存帧目录的 next-exam.json；桌面端「接着打」
    开的是新任务（新目录、trace 名带 -rN），读不到它，试镜开考时档位成了 None（「查不到试镜行」，审查基准 / 倍率只靠画面）。
    新目录里没有时，从同一局（trace 基名相同）最近一个任务的存帧目录移过来。存帧目录不是 <资料库>/jobs/<任务>/frames 时什么都不做。"""
    import re
    import shutil

    if out.name != "frames" or out.parent.parent.name != "jobs":
        return None
    dst = out / "next-exam.json"
    if dst.exists() or not trace:
        return None
    base = re.sub(r"-r\d+$", "", trace)
    found = []
    for p in out.parent.parent.glob("*/frames/next-exam.json"):
        if p.parent == out:
            continue
        job = p.parent.parent
        try:
            tr = (json.loads((job / "job.json").read_text(encoding="utf-8")).get("params") or {}).get(
                "trace"
            ) or job.name
        except (OSError, ValueError):
            tr = job.name
        if job.name == base or re.sub(r"-r\d+$", "", str(tr)) == base:
            found.append(p)
    if not found:
        return None
    src = max(found, key=lambda p: p.stat().st_mtime)
    shutil.move(src, dst)  # 移动：已消费的旧选档不会在之后的续跑里被带回
    for p in found:  # 同一局里更旧的记录也清掉，之后的续跑不会再拿到过期的选档（别的局的不动）
        if p != src:
            p.unlink(missing_ok=True)
    logger.info("续跑：从上一段 %s 接上选档记录 %s", src.parent.parent.name, dst.read_text(encoding="utf-8").strip())
    return src


# ---------------------------------------------------------------- 采样：存帧 + 判页改名 + 认不出就停
class Sampler:
    """包住 classify：存帧（画面或页面名变了）；TOWER_EXAM 当考试（N.I.A 试镜可能被偶像之路的考试判据认中），其余 TOWER_* 当认不出。"""

    def __init__(self, classify, out: Path, clock=time.monotonic, *, nia: bool = True):
        self.classify, self.out, self.clock, self.nia = (
            classify,
            Path(out),
            clock,
            nia,
        )  # nia=False：不整帧 OCR 找 N.I.A 特有页（初用）
        self.out.mkdir(parents=True, exist_ok=True)
        self.index = self.out / "frames.jsonl"
        self.seq = sum(1 for _ in self.index.open(encoding="utf-8")) if self.index.exists() else 0
        self.last_thumb, self.last_page = None, None
        self._brief_prev = None  # N236：上一帧「没有提示字的考前说明页」读到的倍率（连着两帧一样才认）
        self._brief_checked = False  # 本次 __call__ 是否走过 _briefing_hidden_tap（没走就清 _brief_prev）

    # 这些判法下再整帧 OCR 看是不是 N.I.A 特有页。TOWER_RANKING：N.I.A 试镜名次页（「合格 / 不合格」+ 1st–6th）被偶像之路的
    # 名次页判据认中（N221：日切换续跑后落回不合格页，转成 unknown 16 s 停），按 N.I.A 的试镜结果页（NIA_EXAM_RESULT）再认
    NIA_RECHECK = ("unknown", "DIALOG", "commu", "IDLE", "INITIAL_CHOICE", "TOWER_RANKING")

    def __call__(self, img):
        hit = self.classify(img)
        self._brief_checked = False
        if not self.nia and hit.name == "unknown" and img is not None and img.shape[0] > img.shape[1]:
            # 初：认不出时只查考前说明页（審査基準 + 合格条件 + 倍率）。广那几局靠「タップして次へ」模板当过场点过去；
            # ことね（初 PRO 11-19）亮色衣装压住了提示，模板 0.23，判 unknown 180 秒停机
            from hiro.vision.classify import PageHit
            from hiro.vision.nia import read_briefing
            from hiro.vision.ocr import screen_texts

            tx = screen_texts(img)
            if (brief := read_briefing(tx, img)) is not None or (
                brief := self._briefing_hidden_tap(tx, img)
            ) is not None:
                hit = PageHit("HIF_EXAM_BRIEFING", "briefing_ocr", "produce", brief)
        if self.nia and hit.name in self.NIA_RECHECK and img is not None and img.shape[0] > img.shape[1]:
            from hiro.vision.classify import PageHit
            from hiro.vision.nia import read_nia_page
            from hiro.vision.ocr import screen_texts

            # 営業场所的黄色卡片被当成弹窗标题条（DIALOG）、试镜选档被当成剧情（commu）、営業话题认不出（N.I.A 采样 11-17）
            tx = screen_texts(img)
            if (nia := read_nia_page(tx, img)) is not None:
                hit = PageHit(nia[0], "nia_ocr", "produce", nia[1])
            elif hit.name == "unknown" and (brief := self._briefing_hidden_tap(tx, img)) is not None:
                hit = PageHit("HIF_EXAM_BRIEFING", "briefing_ocr", "produce", brief)
        if not self._brief_checked:
            self._brief_prev = None  # 这一帧没走 _briefing_hidden_tap：中间隔了别的帧，只有紧邻两帧一样才算
        if hit.name == "TOWER_EXAM":
            import dataclasses

            hit = dataclasses.replace(hit, name="EXAM")
        elif hit.name.startswith("TOWER_"):
            from hiro.vision.classify import UNKNOWN

            hit = UNKNOWN
        self.save(img, hit)
        return hit

    def _briefing_hidden_tap(self, texts, img) -> dict | None:
        """N236：考前说明页「タップして次へ」读不到时，倍率读全、且和上一帧一样（演出结束、数字不跳了）才认，点固定位置。"""
        from hiro.vision.nia import read_briefing_loose

        self._brief_checked = True
        brief = read_briefing_loose(texts, img)
        key = tuple(sorted((brief.get("multiplier_pct") or {}).items())) if brief else None
        same = key is not None and key == self._brief_prev
        self._brief_prev = key
        if same:
            logger.info("考前说明页：「タップして次へ」读不到，倍率连着两帧一样 %s，按说明页处理", dict(key or ()))
        return brief if same else None

    def save_tap(self, frame, x: int, y: int) -> None:
        """每次点击前存一帧（点之前看到的画面），页面名记成 tap-x-y（开局阶段 rt.drive 不走 classify，原来一帧都没存）。"""
        from hiro.vision.classify import PageHit

        if frame is not None and frame.img is not None:
            self.save(frame.img, PageHit(f"tap-{x}-{y}", "tap"), force=True)

    def save(self, img, hit, force: bool = False) -> None:
        if img is None:
            return
        thumb = cv2.resize(cv2.cvtColor(img, cv2.COLOR_BGR2GRAY), (90, 160)).astype(np.float32)
        d = 255.0 if self.last_thumb is None else float(np.abs(thumb - self.last_thumb).mean())
        if not force and d < FRAME_DIFF and hit.name == self.last_page:
            return
        self.seq += 1
        name = f"{self.seq:05d}-{time.strftime('%H%M%S')}-{hit.name}.jpg"
        cv2.imwrite(str(self.out / name), img, [cv2.IMWRITE_JPEG_QUALITY, 95])
        from hiro import shots

        shots.written(self.out, self.out / name)  # 设置「不保存截图」时只留最近几张（驾驶舱实时画面读最新一张）
        with self.index.open("a", encoding="utf-8") as f:
            f.write(json.dumps({"seq": self.seq, "t": round(time.time(), 2), "file": name, "page": hit.name, "source": getattr(hit, "source", None),
                                "diff": round(d, 2)}, ensure_ascii=False) + "\n")  # fmt: skip
        self.last_thumb, self.last_page = thumb, hit.name


def make_advance(sampler: Sampler, stop_s: float = UNKNOWN_STOP_S):
    """采样用的 advance：认不出的画面不点，连续 stop_s 秒还认不出就存帧停下；没处理器、也点不过去的已知页同样计时。
    结算流程（回忆照片 / 突破证书）和其余已知页照旧交给 play.advance。"""
    from hiro.runtime import play

    state = {"since": None, "page": None, "quiet": 0, "unknown_since": None, "last": None}

    def advance(rt, frame, hit) -> bool:
        t = rt.clock()
        acted = getattr(rt, "_acted_at", None)
        if state["last"] is not None and (
            t - state["last"] > IDLE_GAP_S or (isinstance(acted, (int, float)) and acted > state["last"])
        ):
            # N121（11-30 Mac G2r2）：两次调用隔了很久 = 中间别的处理器（考试执行器等）在干活，画面早就变过；
            # 不重新计时的话，考试前一张过场开始的计时会把整场考试算进去，考试后第一张过场就「认不出 177s」停机。
            # N173（12-03 Windows）：特別指導处理器干了 24 秒（隔 26 秒，没到 IDLE_GAP_S），出来第一张效果条就「认不出 26s」停：
            # Runtime 记的最后一次操作晚于上次 advance 调用，也算中间有处理器干过活
            state["since"], state["quiet"], state["unknown_since"] = None, 0, None
        state["last"] = t
        landscape = frame.img is not None and frame.img.shape[1] > frame.img.shape[0]
        if hit.name != "unknown":
            state["quiet"], state["unknown_since"] = 0, None
        if hit.name == "unknown" and not landscape and _connecting(frame.img):
            state["since"] = None  # 右下「CONNECTING」：通信中，当加载等（N.I.A 试镜后 11-17：认不出，119 秒才停）
            return False
        if hit.name == "unknown" and not play._produce_finished(frame) and not landscape:
            did = _nia_bubble(rt, frame) or _event_art(rt, frame) or _quiet_tap(rt, frame, state)
        else:
            did = play.advance(rt, frame, hit)
        if did or landscape:
            state["since"] = None
            return did
        now = rt.clock()
        if state["since"] is None or state["page"] != hit.name:
            state["since"], state["page"] = now, hit.name
            return False
        if now - state["since"] >= stop_s:
            shot = _save_stop_frame(rt, sampler, frame, hit)
            raise ResumeBlocked(
                f"N.I.A 采样：{hit.name} 页 {now - state['since']:.0f}s 认不出 / 没有处理器，存帧 {shot}，停下交人"
            )
        return False

    return advance


QUIET_WAIT_S = 3.0  # 同一段认不出持续这么久才点（转场自己会走完的不点）
QUIET_TAP_MAX = 6  # 一段认不出最多点这么多下；还没变就照旧 stop_s 后停下交人
QUIET_BUTTON_Y = (1050, 1180)  # 底部按钮区：这里有字就不点


def _quiet_tap(rt, frame, state) -> bool:
    """没有任何界面元素的过场 / 剧情（あさり先生白板讲解、休む后偶像站着、「最終オーディションまで」过场…，协调 11-18：N.I.A 第二局
    这类判 unknown 停了 4 次，点空白就过去）：同一段认不出持续 QUIET_WAIT_S 秒、画面上没有按钮危险词（同主循环 advance.BLOCK_WORDS）、
    没有弹窗标题条、底部按钮区没有字，点左上 (12,12)。一段最多 QUIET_TAP_MAX 下。初 / H.I.F 的主循环本来就这样点认不出的画面。"""
    from hiro.loop import advance as adv
    from hiro.vision.pages import dialog_header

    now = rt.clock()
    if state["unknown_since"] is None:
        state["unknown_since"] = now
        return False
    if now - state["unknown_since"] < QUIET_WAIT_S or state["quiet"] >= QUIET_TAP_MAX or frame.img is None:
        return False
    texts = frame.texts
    if adv.blocked([t.text for t in texts]) is not None or dialog_header(frame.img) is not None:
        return False
    if any(QUIET_BUTTON_Y[0] <= t.rect.center.y <= QUIET_BUTTON_Y[1] for t in texts):
        return False
    state["quiet"] += 1
    state["unknown_since"] = now
    logger.info("N.I.A 采样：认不出、没有按钮的过场（第 %d 下），点 %s", state["quiet"], BUBBLE_TAP)
    rt.device.tap(*BUBBLE_TAP)
    return True


BUBBLE_TAP = (12, 12)
BUBBLE_WORDS = (
    "上昇した",
    "を強化しました",
    "をカスタマイズしまし",
    "を削除しまし",
    "を除去しまし",
    "獲得しました",
    "コピーしまし",  # N171：P 道具复制完「○○を1枚コピーしました」（12-03 Windows，原来交 LLM 兜底才点过去）
    "チェンジしまし",  # N220：技能卡被换掉「目線の基本をテレビ出演にチェンジしました」（12-04 Mac，画面有「チェンジ」禁点词，连点也不点）
)
# N220：换卡气泡页中间是新卡和「戻す」按钮，左上 (12,12) 没在实机上验过；实机点气泡本身进到「スキルカードチェンジ時」加成展示页
CHANGE_BUBBLE_TAP = (360, 1030)


def _connecting(img) -> bool:
    """右下角「CONNECTING」（游戏通信中）。普通页面加载时也会闪，所以只在认不出的画面上当加载用，不改通用判页。"""
    from hiro.vision.ui_templates import tpl

    return (
        img is not None
        and img.shape[:2] == (1280, 720)
        and tpl("Common.TextConnecting").find(img, threshold=0.9) is not None
    )


ART_BANDS = ((0, 380), (520, 820), (900, 1280))  # 上 / 中 / 下
ART_CYAN_MIN, ART_MID_MAX = 0.6, 0.6


def _cyan(img, y1: int, y2: int) -> float:
    hsv = cv2.cvtColor(img[y1:y2], cv2.COLOR_BGR2HSV)
    return float(((hsv[..., 0] >= 88) & (hsv[..., 0] <= 108) & (hsv[..., 1] >= 120) & (hsv[..., 2] >= 150)).mean())


def _event_art(rt, frame) -> bool:
    """支援卡事件的插画过场：满屏蓝绿底 + 白色几何线条，中间一张横幅插画，没有字（N.I.A 采样 11-17：差し入れ后判 unknown，15 秒停）。
    上下两段大半是蓝绿、中间不是（纯蓝绿是转场闪光 flash，快速判页已认、不点）→ 点 (12,12)。
    H.I.F 认不出的画面本来就连点空白过去，所以只在采样里加，不改通用判页。"""
    img = frame.img
    if img is None or img.shape[:2] != (1280, 720):
        return False
    top, mid, bottom = (_cyan(img, *b) for b in ART_BANDS)
    if top < ART_CYAN_MIN or bottom < ART_CYAN_MIN or mid >= ART_MID_MAX:
        return False
    logger.info("N.I.A 采样：支援事件插画过场（蓝绿 %.2f / %.2f / %.2f），点一下", top, mid, bottom)
    rt.device.tap(*BUBBLE_TAP)
    return True


def _nia_bubble(rt, frame) -> bool:
    """认不出的画面底部有白色消息气泡、写的是结算类的话（「Da.が147上昇した!」等，N.I.A 自主レッスン结算）：点一下就过。
    快速判页认气泡要右上「審査基準」（H.I.F 的 HUD），N.I.A 右上是投票数面板，认不出（11-17 N.I.A 采样停在这一页）。"""
    from hiro.vision.quick import bottom_bubble

    if frame.img is None:
        return False
    bubble = bottom_bubble(frame.img)
    if bubble is None:
        return False
    page, fields = bubble
    text = (fields or {}).get("text") or ""
    if page == "TRANSITION" and not any(w in text for w in BUBBLE_WORDS):
        return False
    logger.info("N.I.A 采样：底部气泡「%s」（%s），点一下", text or page, page)
    rt.device.tap(*(CHANGE_BUBBLE_TAP if "チェンジしまし" in text else BUBBLE_TAP))
    return True


def _save_stop_frame(rt, sampler: Sampler, frame, hit) -> str:
    path = sampler.out / f"stop-{time.strftime('%H%M%S')}-{hit.name}.jpg"
    try:
        cv2.imwrite(str(path), frame.img, [cv2.IMWRITE_JPEG_QUALITY, 95])
        if rt.session is not None:
            rt.session.note(f"N.I.A 采样停下：{hit.name}（帧 {path}）")
    except Exception:  # noqa: BLE001  存帧失败不影响停下
        pass
    return str(path)


def nia_core(scenario_mode: str):
    """HifCore 的 N.I.A 版：考试标签按进了几场给 nia-mid1 / nia-mid2 / nia-final；produce.mode 写成 N.I.A。"""
    from hiro.produce.hif import HifCore

    class NiaSampleCore(HifCore):
        nia_audition_number = (
            None  # 试镜选档页选的档（NiaPages 设）：标签带上「#audition-N」，8a3a1e7 的中转层按它查战斗配置
        )
        nia_stage = None  # 试镜选档页左上读到的场次（mid1 / mid2 / final）；读不到才按进了几场数
        next_exam_file: Path | None = None  # NiaPages 选档时写的文件（resume 后内存里的场次丢了，从这里读）

        _retry_label = None  # 再挑戦同一场：重进考试时沿用的标签（_arm_rerun 设、_battle_label 取用）
        # 这一场已经记过的结果页（label, 分, 名次, 不合格）：收尾循环和主循环不重复记 exam_result
        _last_result_key = None
        _result_tries = None  # (结果页 key, 次数)：主循环在同一张不合格页上没点上再挑戦的次数
        RESULT_RETRY_TRIES = 2  # 还能再挑戦、却连着这么多次没点上：停下交人（绝不点「次へ」→「プロデュース終了」）
        RESULT_NEXT = (382, 1134)  # 名次页「次へ」（读不到按钮位置时）

        def _battle_label(self, ctx) -> str:
            n = self.exam_count
            self.exam_count += 1
            type(self).exams_done = self.exam_count
            self._last_result_key = None  # 新的一次考试（含再挑戦）：结算页重新记
            if (again := getattr(self, "_retry_label", None)) is not None:
                # 再挑戦同一场：沿用这一场的完整标签（含 #audition-N，下游按档位取试镜基准；CodeRabbit #327）
                self._retry_label = None
                return again
            if self.nia_stage is None and self.next_exam_file is not None and self.next_exam_file.exists():
                import json

                try:
                    saved = json.loads(self.next_exam_file.read_text(encoding="utf-8"))
                    self.nia_stage, self.nia_audition_number = (
                        saved.get("stage"),
                        self.nia_audition_number or saved.get("audition_number"),
                    )
                    self.next_exam_file.unlink()
                except (OSError, ValueError) as e:
                    logger.warning("N.I.A：读下一场考试的场次失败：%s", e)
            # 续跑进了还没打完的考试、选档记录已被前一段消费掉（A→B→C 两次交接）：从 trace 恢复带档位的完整标签
            if (
                self.nia_stage is None
                and self.nia_audition_number is None
                and (cont := self._unfinished_exam_label_from_trace()) is not None
            ):
                logger.info("N.I.A：续跑进未结束的考试，沿用 trace 里的标签 %s", cont)
                return cont
            label = f"nia-{self.nia_stage}" if self.nia_stage else STAGES[min(n, len(STAGES) - 1)]
            self.nia_stage = None
            if self.nia_audition_number is not None:
                label = f"{label}#audition-{self.nia_audition_number}"
                self.nia_audition_number = None
            return label

        def retry_allowed(self) -> bool:
            return os.environ.get("HIRO_NIA_RETRY", "1").strip().lower() not in ("0", "false", "off")

        def _retry_if_failed(self, label: str, *, timeout: float = 10.0) -> bool:
            """试镜结算：H.I.F 版式的结算页交回 HifCore；N.I.A 的「合格 / 不合格」名次页（同初，1st / 2nd + Pt）按 hajime.exam_rank 读，
            记 HIF_EXAM_RESULT（my_score / rank / passed）。N176 / N175（12-03 Mac 倉本千奈 N.I.A PRO）：原来只认 H.I.F 版式，
            这页等 10 s 就走——结算分没进 trace（报告写成考试最后一步的分），再挑戦也没走到。
            不合格就再挑戦：先免费，免费用完用再挑戦チケット（用户 12-03 定，同 H.I.F）；HIRO_NIA_RETRY=0 关，关了就记一句。绝不花ジュエル。"""
            import hiro.produce.hif as hifmod
            import hiro.vision.hajime as hv
            from hiro.vision.hif import is_hif_result

            deadline = time.monotonic() + timeout
            while True:
                img = hifmod.device.screenshot()
                if is_hif_result(img):
                    # H.I.F 版式：父类等入场动画过去、稳定读到结果后调 _on_exam_result 记档位
                    return super()._retry_if_failed(label, timeout=timeout)
                res = hv.exam_rank(img)
                if res is not None or time.monotonic() >= deadline:
                    break
                hifmod.sleep(0.5)
            if res is None:
                return False
            sess, rec = self.s, self.rec
            assert sess is not None and rec is not None  # 跑局时都在（HifCore.__init__）
            passed = self._record_rank_result(label, img, res)
            if passed:
                return False
            retry = res.get("retry") or {}
            if not retry.get("left"):
                return False
            # 用户 12-03：N.I.A 不合格就再挑戦——先免费、免费用完用再挑戦チケット（下午改定，N199；同 H.I.F 11-01 的授权），
            # 绝不花ジュエル；HIRO_NIA_RETRY=0 关
            if not self.retry_allowed():
                sess.note(f"{label} 不合格（{res.get('score')} Pt），还能再挑戦，HIRO_NIA_RETRY=0，不用")
                return False
            from hiro.devices.dmm_locale import resolve_dmm_locale
            from hiro.produce.ops import button_text
            from hiro.vision.ocr import screen_texts

            eff_locale = resolve_dmm_locale()
            texts = screen_texts(img) if eff_locale == "ja" else screen_texts(img, locale=eff_locale)
            btn = next((t for t in texts if button_text(t.text, "再挑戦") and t.rect.center.y > 900), None)
            if btn is None:
                return False
            from hiro.runtime import retry_handoff

            handoff_on = retry_handoff.enabled()
            if self._handoff_retry(label):
                # HIRO_RETRY_HANDOFF=1：再挑戦交给人（同 H.I.F）；交回时还在考试里 = 人点了再挑戦，同一场重开
                if self._handoff_in_exam:
                    self._retry_label = label  # 场次已由 _handoff_retry 减回、标了 exam_restarted
                return self._handoff_in_exam
            if handoff_on:
                # 交给人后超时交回程序：画面可能早就变了（人打过一次、又是新结果），按交回时的画面重新确认还是免费再挑戦（CodeRabbit #327）
                img = hifmod.device.screenshot()
                now = hv.exam_rank(img)
                again = (now or {}).get("retry") or {}
                if now is None or not now.get("failed") or not again.get("left"):
                    return False
                texts = screen_texts(img) if eff_locale == "ja" else screen_texts(img, locale=eff_locale)
                btn = next((t for t in texts if button_text(t.text, "再挑戦") and t.rect.center.y > 900), None)
                if btn is None:
                    return False
            # 用户 12-03 下午改定（N199）：免费用完也用再挑戦チケット（同 H.I.F）；要花ジュエル的照旧在 _click_retry 里取消
            kind = (
                self._click_retry(label, btn, texts, require_cost=True)
                if eff_locale == "ja"
                else self._click_retry(label, btn, texts, require_cost=True, locale=eff_locale)
            )  # 读不出花免费还是券就不点确认
            if kind is None or not self._retry_took_effect(label):
                if kind is not None and self._retry_interrupted:
                    # N221：点了「決定」紧接着日切换：没生效、不记次数；这一场的标签记着（回到结果页再判断时用；万一其实重开了，
                    # 重进考试也沿用它），exam_restarted 让主循环见到考试页就进
                    self._arm_rerun(label)
                return False
            logger.info("%s 不合格（%s Pt），使用再挑戦（%s）", label, res.get("score"), kind)
            sess.note(f"{label} 不合格（{res.get('score')} Pt），使用再挑戦（{kind}）")
            self._arm_rerun(label)  # 重进同一场时沿用这个标签（_battle_label）
            rec.log("exam_retry", exam=label, retry_kind=kind)
            return True

        def _record_rank_result(self, label: str, img, res: dict) -> bool:
            """名次页读数记进 trace（exam_result + HIF_EXAM_RESULT 观测），返回合格与否。同一张结果页（label / 分 / 名次 / 不合格）
            只记一次：考试收尾循环记过、主循环又落到这页（N221）时不重复记（报告按 exam_result 取分）。"""
            passed = not res.get("failed") and res.get("rank") == 1
            key = (label, res.get("score"), res.get("rank"), bool(res.get("failed")))
            if key == self._last_result_key:
                return passed
            self._last_result_key = key
            sess, rec = self.s, self.rec
            assert sess is not None and rec is not None  # 跑局时都在（HifCore.__init__）
            rec.log("exam_result", image=img, exam=label, result={**res, "passed": passed})
            self._remember_tier_result(label, passed, res)
            fields = {
                "my_score": res.get("score"),
                "rank": res.get("rank"),
                "passed": passed,
                "retry": res.get("retry"),
            }
            sess.observe(scene="HIF_EXAM_RESULT", img=img, fields=fields)
            logger.info(
                "%s 结算：第 %s 名（%s Pt），%s",
                label,
                res.get("rank"),
                res.get("score"),
                "合格" if passed else "不合格",
            )
            return passed

        def _on_exam_result(self, label: str, res: dict) -> None:
            """H.I.F 版式结果页（父类 _retry_if_failed 等入场动画过去、读到结果之后）：passed 读得出才记进 nia_tiers；一直读不出就跳过。"""
            passed = res.get("passed")
            if passed is not None:
                self._remember_tier_result(label, bool(passed), res)

        def _exam_attempt_from_trace(self) -> int | None:
            """这一局第几次进入考试页（含再挑戦）：本局各 trace 段里连续 HIF_EXAM 页的段数，当前目录里已写的步骤也算。
            考试里每步都写 trace，结果页记档位时这一次考试的那一段已在里面；续跑新进程从 trace 数，结果和原进程一致
            （停在考试中途续跑，接着同一段不新增）。没有 trace / 读不了 / 一段也没有：None（nia_tiers 退回按分数名次去重）。"""
            n, last_page = 0, None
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
                            page = ((step.get("observation") or {}).get("page") or {}).get("name") or last_page
                            if page == "HIF_EXAM" and last_page != "HIF_EXAM":
                                n += 1
                            last_page = page
                except OSError:
                    continue
            return n or None

        def _remember_tier_result(self, label: str, passed: bool, res: dict | None = None) -> None:
            """按账号记这一场这一档的结果（hiro.state.nia_tiers，选档参考）；标签里没有档位（续跑丢了）就不记。
            带上分数 / 名次 / 第几次进考试（attempt），让同一次考试的结果页重复调用时只记一次、真实再挑戦各记一条。出任何错只写 warning，不打断结果页处理。"""
            import re

            try:
                from hiro.state import nia_tiers

                m = re.match(r"nia-(mid1|mid2|final)#audition-(\d+)", label or "")
                if m:
                    res = res or {}
                    nia_tiers.record(
                        scenario_mode,
                        m.group(1),
                        int(m.group(2)),
                        passed,
                        score=res.get("score"),
                        rank=res.get("rank"),
                        attempt=self._exam_attempt_from_trace(),
                    )
            except Exception:
                logger.warning("记 nia_tiers 档位结果失败（%s），跳过", label, exc_info=True)

        def _arm_rerun(self, label: str) -> None:
            """再挑戦同一场：重进考试时沿用 label（含 #audition-N），场次不加。重复调用只减一次场次。"""
            if self._retry_label is None:
                self.exam_count -= 1
                type(self).exams_done = self.exam_count
            self._retry_label = label
            self.exam_restarted = True

        def _disarm_rerun(self) -> str | None:
            """回到了结果页（没进考试）：撤掉上次记下的「同一场重进」，返回那一场的标签（场次加回去）。"""
            label = self._retry_label
            if label is not None:
                self.exam_count += 1
                type(self).exams_done = self.exam_count
            self._retry_label = None
            self.exam_restarted = False
            return label

        def _last_exam_label_from_trace(self) -> str | None:
            """本局各 trace 段里最后一场 N.I.A 考试的标签（状态 exam_session.label，进考试时写）。"""
            import re

            pat = re.compile(r'"label":\s*"(nia-[^"]+)"')
            last = None
            try:
                dirs = self._prior_trace_dirs()
            except Exception:  # noqa: BLE001  没有 trace（测试替身）
                return None
            for d in dirs:
                try:
                    with (d / "steps.jsonl").open(encoding="utf-8") as f:
                        for line in f:
                            if '"label"' in line:
                                for m in pat.finditer(line):
                                    last = m.group(1)
                except OSError:
                    continue
            return last

        def _unfinished_exam_label_from_trace(self) -> str | None:
            """本局各 trace 段最后停在考试页（HIF_EXAM）、且这一场带 #audition-N 的 N.I.A 考试：返回这一场的完整标签。
            exam_session.label 考完后不清空，新一场考试头几帧 trace 里还是上一场的旧标签（on_exam_entered 才写新的），
            所以按「连续 HIF_EXAM 页的一段」扫描：每段开始时记下进入前沿用的旧标签，这一段里只有和旧标签不同的 label（本场真正
            写入的）才算这段的标签；最后一段（trace 末尾仍在考试页）没有本段标签就返回 None。同一场再挑戦标签不变也是 None
            （退回不带档位的标签，宁缺勿错）。最后一步已经是结果页等别的页面、或标签不带档位：返回 None（不复用）。"""
            last_page, cur_label, stale, seg_label = None, None, None, None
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
                            page = ((step.get("observation") or {}).get("page") or {}).get("name") or last_page
                            if page == "HIF_EXAM" and last_page != "HIF_EXAM":
                                stale, seg_label = cur_label, None  # 新的一段考试页：进入前沿用的标签是旧的
                            last_page = page
                            es = (step.get("state") or {}).get("exam_session")
                            if es is not None and es.get("label"):
                                cur_label = es["label"]
                                if page == "HIF_EXAM" and cur_label != stale:
                                    seg_label = cur_label
                except OSError:
                    continue
            if (
                last_page == "HIF_EXAM"
                and seg_label
                and "#audition-" in str(seg_label)
                and str(seg_label).startswith("nia-")
            ):
                return str(seg_label)
            return None

        def _result_label(self) -> tuple[str, str]:
            """主循环落在试镜结果页时这是哪一场：(标签, 依据)。依次：①本进程里点了再挑戦、没确认重开时记下的这一场；②本进程上一场考试
            的标签（状态 exam_session.label）；③trace 里最后一场考试的标签（新进程续跑）；④选档时写的 next-exam.json；
            ⑤都没有：画面上只有名次，读不到场次，按已考场数推（不带档位）。"""
            if (armed := self._disarm_rerun()) is not None:
                return armed, "上次再挑戦没确认生效时记下的这一场"
            sess = getattr(self, "s", None)
            cur = getattr(getattr(getattr(sess, "state", None), "exam_session", None), "label", None)
            if cur and str(cur).startswith("nia-"):
                return str(cur), "本进程上一场考试的标签"
            if (lab := self._last_exam_label_from_trace()) is not None:
                return lab, "trace 里最后一场考试的标签"
            path = self.next_exam_file
            if path is not None and path.exists():
                try:
                    saved = json.loads(path.read_text(encoding="utf-8"))
                except (OSError, ValueError):
                    saved = {}
                if saved.get("stage"):
                    lab = f"nia-{saved['stage']}"
                    if saved.get("audition_number") is not None:
                        lab = f"{lab}#audition-{saved['audition_number']}"
                    return lab, f"选档时记下的 {path.name}"
            n = max(self.exam_count - 1, 0)
            return STAGES[min(n, len(STAGES) - 1)], f"画面读不到场次，按已考 {self.exam_count} 场推（不带档位）"

        def on_exam_result_page(self, rt, frame, hit):
            """主循环落在 N.I.A 试镜名次页（考试收尾循环之外：N221 日切换续跑后回到不合格页）：
            - 合格 → 点「次へ」（同收尾循环）；
            - 不合格 → 按画面上的「あと N回 / 本日あと1回無料」重新判断，按现有规则再挑戦（_retry_if_failed：免费 → 券，绝不花ジュエル，
              HIRO_NIA_RETRY=0 关），这就是对上一次再挑戦有没有生效的核对；被日切换打断 → 交中断层；
            - 再挑戦不了（关了 / 到上限 / 次数用完，#351 的 _end_produce_blocked 放行）→ 点「次へ」；
              还能再挑戦却没点上 → 不点「次へ」（后面就是「プロデュース終了」），再试，连着 RESULT_RETRY_TRIES 次还不行停下写明。"""
            from hiro.runtime.loop import DONE, STAY, stop

            f = dict(getattr(hit, "fields", None) or {})
            img = getattr(frame, "img", None)
            label, basis = self._result_label()
            if not f.get("failed") and f.get("rank") == 1:
                self._record_rank_result(label, img, f)
                logger.info("%s 合格结果页（主循环接手，标签依据：%s）：点「次へ」", label, basis)
                return self._tap_result_next(rt, f)
            key = (label, f.get("score"), f.get("rank"))
            logger.info("主循环落在 %s 的不合格结果页（第 %s 名，%s Pt，再挑戦 %s；标签依据：%s）：按结果页处理", label, f.get("rank"),
                        f.get("score"), f.get("retry"), basis)  # fmt: skip
            self._retry_interrupted = False
            if self._retry_if_failed(label, timeout=3.0):
                self._result_tries = None
                return DONE
            if self._retry_interrupted:
                return STAY  # 日切换 / 数据更新框：下一拍中断层回首页续跑
            why = self._end_produce_blocked(label, img)
            if why is None:
                if self.s is not None:
                    self.s.note(f"{label} 不合格，不再挑戦（关了 / 到上限 / 次数用完），点「次へ」")
                return self._tap_result_next(rt, f)
            n = self._result_tries[1] + 1 if self._result_tries and self._result_tries[0] == key else 1
            self._result_tries = (key, n)
            if n < self.RESULT_RETRY_TRIES:  # 第 RESULT_RETRY_TRIES 次没点上就停，不再多走一轮（CodeRabbit #382）
                logger.warning("%s 还能再挑戦但这次没点上（第 %d 次），下一拍再试", label, n)
                return STAY
            return stop(why)

        def _tap_result_next(self, rt, f: dict):
            from hiro.runtime.loop import DONE

            pos = f.get("next") or self.RESULT_NEXT
            rt.device.tap(int(pos[0]), int(pos[1]))
            return DONE

    NiaSampleCore.__name__ = NiaSampleCore.__qualname__ = "NiaSampleCore"
    return NiaSampleCore


def set_mode(session, mode: str) -> None:
    prod = dict(session.state.produce or {})
    prod["mode"] = mode
    session.state.produce = prod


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
    from hiro.vision.classify import classify

    guides.refresh_if_stale()  # 偶像卡攻略包：没有或超过 24 小时就下载，失败不阻塞（协调 11-20）
    sup_arg = getattr(args, "support_set", None)
    mem_arg = getattr(args, "memory_set", None)
    if sup_arg is not None or mem_arg is not None:
        formation_env.apply_formation_plan(args.idol, support_set=sup_arg, memory_set=mem_arg)
    else:
        formation_env.apply_formation_plan(args.idol)
    support_set = sup_arg if sup_arg is not None else formation_env.SUPPORT_SET
    memory_set = mem_arg if mem_arg is not None else formation_env.MEMORY_SET
    if args.command == "new" and (support_set is None or memory_set is None):
        outcome.stop("new 开局要编成号：--support-set / --memory-set，或开局编成方案", kind="usage")
        return 2
    from hiro.runtime.segments import resume_difficulty, trace_name

    session = Session(
        TraceWriter(name=trace_name("nia", args.command, args.trace))
    )  # 续跑接上一段（体力 / P / 属性 / step 打底）
    # 续跑不给难度：接上一段 trace 的（原来缺省 PRO，MASTER 续跑按 PRO 算）
    if args.difficulty is None:
        args.difficulty = (
            resume_difficulty(Path(session.trace.dir), MODES, "pro") if args.command == "resume" else "pro"
        )
    mode = MODES[args.difficulty]
    Core = nia_core(mode)
    for k, v in {
        "session": session,
        "use_llm": not args.no_llm,
        "llm_spec": args.llm,
        "main_attr": args.main_attr,
        "exams_done": 0,
    }.items():
        setattr(Core, k, v)
    core = Core(scenario="qualify", idol=args.idol)
    set_mode(session, mode)
    sampler = Sampler(classify, Path(args.out))
    from hiro.produce.nia import NiaPages

    if args.command == "resume":
        try:
            inherit_next_exam(Path(args.out), args.trace)
        except OSError as e:
            logger.warning("续跑：继承上一段选档记录失败（按原样续跑）：%s", e)
    Core.next_exam_file = Path(args.out) / "next-exam.json"
    nia_pages = NiaPages(core, persist=Core.next_exam_file)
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
    device = open_device()
    lease = None
    try:
        lease = prepare_gaku_task_device(device, owner_prefix="nia")
    except (DeviceError, ManualInterventionRequired) as e:
        logger.error("设备出错，停机：%s: %s", type(e).__name__, e)
        print(f"设备出错，停机：{e}")
        return 3
    rt = Runtime(raw_device=device, classify=sampler, handlers={**make_handlers(core), **nia_pages.handlers()}, advance=make_advance(sampler),
                 session=session, rescue=not args.no_llm,
                 landscape=LandscapeGuard(active=getattr(device, "name", "") == "maatools"), idle_stop_s=play.IDLE_STOP_S)  # fmt: skip
    active.use(rt)
    logger.info("N.I.A 采样：%s（%s），帧存到 %s", args.difficulty, mode, sampler.out)
    from hiro.vision.classify import PageHit

    rt.device.on_tap = lambda x, y: sampler.save_tap(rt.screen.frame, x, y)  # 每次点击都存一帧（开局、处理器、advance）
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
    ap = argparse.ArgumentParser(description="N.I.A 采样（新主循环）")
    ap.add_argument("command", choices=["new", "resume"])
    ap.add_argument("--idol", required=True, help="偶像卡 skin id（同 run_hif）")
    ap.add_argument(
        "--difficulty", choices=sorted(MODES), default=None, help="new 缺省 pro；resume 缺省接上一段 trace 的难度"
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
    ap.add_argument("--llm", default=os.environ.get("HIRO_LLM"))
    ap.add_argument("--trace", default=None)
    ap.add_argument("--out", default=str(DEFAULT_OUT), help="采样帧目录")
    logging.basicConfig(level=logging.INFO, format="[%(asctime)s] [%(levelname)s] [%(name)s] %(message)s")
    return run(ap.parse_args(argv))


if __name__ == "__main__":
    raise SystemExit(outcome.main(main))
