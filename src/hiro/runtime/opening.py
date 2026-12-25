"""开局和续跑（去 KAA 设计稿 §3.5，替代 KAA do_produce / prepare / goto_home 和 hiro.loop.resume.enter_produce）。

全部跑在 hiro.runtime.Runtime 上：每一步 rt.drive（每拍过暂停检查点和中断层、带超时），点击都过危险点击拦截。
模板走 hiro.vision.ui_templates（KAA 的同一批模板，tools/assets/ui_from_kaa.py 搬来）。不 import KAA / kotonebot。

规矩（同旧流程）：
- 破弃框（其他端末有进行中的培育）只点キャンセル，停机，是否破弃由用户决定；别端末「開始する」绝不点。
- 新开时看到「再開する」（本机有进行中的培育）停下，让使用者改用 resume。
- AP 不足只喝 APドリンク（hiro.loop.ap_refill；确认框有ジュエル就取消）。
- 「プロデュース開始」只在 new 流程里点（使用者放行开局后才会跑 new）。

new_produce：培育入口 → 翻到 H.I.F → 选拔 / 本战（AP）→ 编成第 1–4 步（选偶像 / 支援卡和租借 / 回忆 / 加成；本战核对选拔回忆）
→ プロデュース開始 → 跳过交流。选偶像、翻编成号、核对、租借、回忆选择都用 hiro.produce 里不依赖 KAA 的实现。
调用方：hiro.runtime.play（run_hif）。
"""

from __future__ import annotations

import logging
import re
from contextlib import nullcontext
from typing import Any

from hiro.loop.errors import ResumeBlocked
from hiro.runtime import nav
from hiro.runtime.loop import TakeoverInterrupted
from hiro.vision import textnorm
from hiro.vision.ocr import screen_texts
from hiro.vision.ui_templates import box, point

logger = logging.getLogger(__name__)

ENTER_TIMEOUT = 40.0
LOGO_TIMEOUT = 30.0
MODE_TIMEOUT = 40.0
START_RETAP_S = 2.5  # 点「プロデュース開始」后还在第 4 步：隔这么久再点
START_SKIP_S = 5.0  # 点开始后这么久内一直找「跳过交流」单选框 / 确认按钮（同 KAA）

# 剧本页从左到右的顺序。
SCENARIO_NAMES = {"Produce.LogoHajime": "初", "Produce.LogoNia": "N.I.A", "Produce.LogoHif": "H.I.F"}
SCENARIO_ORDER = tuple(SCENARIO_NAMES)
HIF_MODES = {"qualify": ("Produce.ButtonHifQualify", "选拔"), "main": ("Produce.ButtonHifMain", "本战")}
DISCARD = (
    "游戏提示「プロデュースデータの破棄」：其他端末有进行中的培育。已点「キャンセル」，不自动新开；是否破弃由用户决定"
)


def _ocr(img):
    return [(t.text, t.conf, tuple(t.rect)) for t in screen_texts(img)]


def _effective_opening_locale(rt=None, f=None, locale: str | None = None) -> str:
    from hiro.devices.dmm_locale import resolve_dmm_locale

    if locale is not None:
        return resolve_dmm_locale(locale)
    for obj in (f, getattr(rt, "screen", None)):
        attr_loc = getattr(obj, "locale", None) if obj is not None else None
        if attr_loc is not None:
            return resolve_dmm_locale(attr_loc)
    return resolve_dmm_locale()


def _is_discard_or_other_device_dialog(f, *, locale: str) -> bool:
    """识别破弃 / 退场 / 放弃 / 在其他设备进行中弹窗（zh-CN 同时检查标题、正文与跨框拼接）。"""
    if nav.find(f, "Produce.BreakProduceDialog.Title") is not None:
        return True
    if locale != "zh-CN" or not getattr(f, "has_dialog", False):
        return False
    d = getattr(f, "dialog", None) or {}
    if d.get("kind") in ("data_discard", "retire", "other_device"):
        return True
    from hiro.vision.localify_dict import normalize_display_text

    title = str(d.get("title") or "")
    body = str(d.get("body") or "")
    combined = normalize_display_text(f"{title}\n{body}", field_scope="dialog")[0].replace(" ", "")
    return any(w in combined for w in ("废弃", "破弃", "退场", "放弃", "在其他设备", "其他终端", "别的设备", "覆盖"))


def _unique_safe_cancel(f, *, locale: str):
    """仅返回唯一且无重叠、无危险混写的取消/关闭按钮；zh-CN 缺正文或双层/歧义框时返回 None。"""
    from hiro.runtime.guard import ZH_ALL_SAFE_CANCEL, ZH_FORBIDDEN_CANCEL_MIX, hits_danger_word, normalize_safety_text

    if locale != "zh-CN":
        return next((t for t in f.texts if "キャンセル" in t.text), None)
    d = getattr(f, "dialog", None) or {}
    if d.get("unreadable") or d.get("overlap"):
        return None
    if not str(d.get("title") or "").strip() or not str(d.get("body") or "").strip():
        return None
    hits = []
    for t in f.texts:
        raw = t.text.strip()
        if hits_danger_word(raw, locale="zh-CN") is not None:
            continue
        norm = normalize_safety_text(raw)
        if any(bad in norm for bad in ZH_FORBIDDEN_CANCEL_MIX):
            continue
        cleaned = norm.lstrip("×✕✖✗xX・•- ")
        if cleaned in ZH_ALL_SAFE_CANCEL:
            hits.append(t)
    if len(hits) != 1:
        return None
    chosen = hits[0]
    cx, cy = chosen.rect.center
    # 检查是否与其他文字框重叠
    for other in f.texts:
        if other is chosen:
            continue
        if other.rect.x1 - 6 <= cx <= other.rect.x2 + 6 and other.rect.y1 - 6 <= cy <= other.rect.y2 + 6:
            return None
    return chosen


def enter_produce(rt, *, new: bool, timeout: float = ENTER_TIMEOUT) -> str:
    """从首页点「プロデュース中」进培育入口。返回 "new"（到了剧本选择页）或 "resume"（本机有进行中的培育，「再開する」框）。
    new=True 时看到「再開する」就停（ResumeBlocked：应改用 resume）；破弃框只点キャンセル并停。"""
    nav.goto_home(rt)

    def step(f):
        eff_locale = _effective_opening_locale(rt, f)
        if _is_discard_or_other_device_dialog(f, locale=eff_locale):
            from hiro.devices.unity_menu import try_click_rule

            cancelled = False
            if eff_locale == "ja":
                try:
                    cancelled = try_click_rule(rt, "modal.cancel")
                except Exception:  # noqa: BLE001
                    cancelled = False
            if not cancelled and (c := _unique_safe_cancel(f, locale=eff_locale)) is not None:
                rt.device.tap(*c.rect.center)
                cancelled = True
            if eff_locale == "zh-CN" and callable(getattr(rt, "begin_handoff", None)):
                rt.begin_handoff("other_device_discard")
            raise ResumeBlocked(DISCARD)
        if any(nav.find(f, n) is not None for n in SCENARIO_ORDER):
            return "new"
        if nav.find(f, "Produce.ButtonResume") is not None:
            if new:
                raise ResumeBlocked("本机有进行中的培育（看到「再開する」），请用 resume 继续，而不是新开")
            return "resume"
        if nav.at_home(f):
            from hiro.devices.unity_menu import MissingTargetError, try_click_rule

            clicked = False
            try:
                clicked = try_click_rule(rt, "home.nav.produce")
            except MissingTargetError:
                clicked = False
            if not clicked:
                rt.device.tap(*box("Produce.BoxProduceOngoing").center)
        return None

    return rt.drive(step, timeout, "进培育入口")


FLIP_WAIT_S = 4.0  # 点了左右箭头后等画面换到别的剧本；这么久还是原来那个（或认不出）才再点


def select_scenario(rt, logo: str, timeout: float = LOGO_TIMEOUT) -> None:
    """剧本选择页翻到 logo：认出当前是哪个剧本，按顺序往前 / 往后点一下箭头，等画面换到别的剧本再决定下一下。
    原来每拍都点（N.I.A 采样第一次实机 11-17：翻页动画中认不出 logo 又连着点，来回翻，30 秒停在 H.I.F）。"""

    state: dict[str, Any] = {"at": None, "from": None}

    def step(f):
        cur = next((n for n in SCENARIO_ORDER if nav.find(f, n) is not None), None)
        if cur == logo:
            return True
        now = rt.clock()
        if state["at"] is not None and (cur is None or cur == state["from"]) and now - state["at"] < FLIP_WAIT_S:
            return None  # 刚点过：翻页动画还没完 / 画面还没换
        if cur is None:
            return None  # 认不出是哪个剧本（还没到剧本页 / 动画中）：不点
        name = "Produce.PointPrev" if SCENARIO_ORDER.index(cur) > SCENARIO_ORDER.index(logo) else "Produce.PointNext"
        logger.info("剧本页：正在从 %s 翻往 %s", SCENARIO_NAMES[cur], SCENARIO_NAMES[logo])
        rt.device.tap(*point(name))
        state["at"], state["from"] = now, cur
        return None

    rt.drive(step, timeout, f"翻到 {logo}", progress_text=f"翻到{SCENARIO_NAMES[logo]}剧本")


def select_hif(rt, timeout: float = LOGO_TIMEOUT) -> None:
    """剧本选择页翻到 H.I.F（select_scenario）。"""
    select_scenario(rt, "Produce.LogoHif", timeout)


IN_PRODUCE_PAGES = ("ACTION_SELECT", "STUDY", "OUTING", "CONSULT", "SELECT_CARD", "SELECT_DRINK", "SELECT_PITEM", "HIF_EXAM_BRIEFING",
                    "SPECIAL_GUIDANCE", "PRACTICE", "HIF_EXAM", "EXAM")  # fmt: skip  # 已经在培育里的页面：开局流程到此为止，交主循环


FINALS_START_BUTTON = "Produce.ButtonHifFinalsStart"  # 「H.I.F本戦へ」按钮字（从 DMM 实机帧切的；本战開始確認页 0.96+，其余 607 张帧 ≤ 0.46）


def _norm(s: str) -> str:
    return s.replace(" ", "").replace("ヘ", "へ").replace("戰", "戦")


def _finals_button(f):
    """「H.I.F本戦へ」按钮的位置 (x, y)：先找按钮模板，再找 OCR 读到的底部「本戦」字。没有返回 None。"""
    if (m := nav.find(f, FINALS_START_BUTTON)) is not None:
        return tuple(m.rect.center)
    b = next((t for t in f.texts if "本戦" in _norm(t.text) and t.rect.center.y > 1000), None)
    return tuple(b.rect.center) if b is not None else None


def _finals_start(f) -> bool:
    """本战「開始確認」页（选拔回忆概要 + 「H.I.F本戦へ」按钮）。按钮字我们的 OCR 常读不出（橙底白字：三张实机帧都没读到），
    RapidOCR 也读偏过（Windows 9580c0c 11-17：没认出 → 落到 Step1.ButtonNext 模板，把「H.I.F本戦へ」当次へ点了）：
    按钮模板命中就算；没命中时 OCR 要同时读到页头「開始確認」和底部「本戦」（ヘ / へ、戰 / 戦 都认）。"""
    if nav.find(f, FINALS_START_BUTTON) is not None:
        return True
    texts = [(_norm(t.text), t.rect.center.y) for t in f.texts]
    return any("本戦" in t and y > 1000 for t, y in texts) and any("開始確認" in t for t, y in texts)


def _in_produce(rt, f) -> bool:
    return rt.classify(f.img).name in IN_PRODUCE_PAGES


# ---------------------------------------------------------------- H.I.F 页 / 初・N.I.A 剧本页「イベントモード」开关
# 活动期间 H.I.F 页「選抜試験 / 本戦」上方多一个开关（用户 12-09 截图，720x1280）：「イベントモード」标签 (272,752,409,774)，
# 右边 ON 橙底白字「ON」(433,751,475,776)、OFF 深底白字「OFF」(447,752,498,776)。ON 时开关下多一行
# 「※プロデュースでのみ使用可能なメモリーが獲得できます」；没有活动模式回忆时「本戦」按钮是灰的（活动模式本战只能用活动模式的选拔回忆）。
# 初 / N.I.A 的剧本页活动期间也有这个开关（用户 12-14：三个模式都能打活动模式），位置、样式和 H.I.F 页一模一样
# （12-14 实机：三页都读到 ON、点 (453,762)），读法、截图位置兜底都共用；看起来三个模式是同一个开关状态。
EVENT_LABEL = "イベントモード"  # 按 textnorm.contains 容错比（7 个字允许读错 1 个）
EVENT_ON_NOTE = "プロデュースでのみ使用可能"  # 开关开着时下面多出的那行说明（「※プロデュースでのみ使用可能なメモリーが獲得できます」）
EVENT_STATE_DY = 20  # 状态字和标签同一行：中心 y 差不超过这么多
EVENT_STATE_DX = 160  # 状态字在标签右边这么远以内（ON 中心离标签右边 45、OFF 63）
EVENT_SWITCH_DX = (5, 110)  # 开关底色取样：标签右边这一段（x 偏移），上下各宽 4 像素
EVENT_SWITCH_FIXED = (415, 748, 520, 780)  # 标签没读出时按截图位置取样的开关底色
EVENT_TAP_FIXED = (468, 764)  # 标签没读出时点的位置（开关中间）
EVENT_TAP_DX = 60  # 读不出状态字时点标签右边这么远（开关中间）
EVENT_ORANGE_ON = 0.3  # 取样区橙色占比：截图 ON 0.61–0.66、OFF 0
EVENT_ORANGE_OFF = 0.05
EVENT_TIMEOUT = 20.0
EVENT_TAP_WAIT_S = 3.0  # 点了开关等它变过来（同双倍券勾：动画约 1 秒）；不到时间不重点，免得点回去
EVENT_TAPS = 2  # 最多点几次
EVENT_ABSENT_FRAMES = 3  # 这一页的模板（H.I.F 按钮 / 剧本 logo）在、连着这么多帧都没有开关 = 这一期没有活动模式
_EVENT_TAIL = re.compile(r"(OFF|OFE|OF|ON|OM)$")  # 标签和状态读成一段时结尾的状态字（已 fold、0 换成 O）
# 哪个模式的页：(日志里的名字, 在这一页的模板（任一命中）)
EVENT_PAGES = {
    "hif": ("H.I.F", ("Produce.ButtonHifQualify", "Produce.ButtonHifMain")),
    "hajime": ("初", ("Produce.LogoHajime",)),
    "nia": ("N.I.A", ("Produce.LogoNia",)),
}


def _event_orange(img, x1: int, y1: int, x2: int, y2: int) -> bool | None:
    """开关底色（取样区 x1–x2 × y1–y2）：橙 True / 不是橙 False / 说不准（切换动画中）None。"""
    import cv2

    roi = img[max(0, y1) : y2, max(0, x1) : x2]
    if roi.size == 0:
        return None
    h, s, v = cv2.split(cv2.cvtColor(roi, cv2.COLOR_BGR2HSV))
    frac = float(((h >= 5) & (h <= 25) & (s >= 120) & (v >= 150)).mean())
    return True if frac >= EVENT_ORANGE_ON else False if frac <= EVENT_ORANGE_OFF else None


def _event_word(s: str) -> bool | None:
    """「ON」/「OFF」（OCR 常把 O 读成 0）→ True / False；别的字 None。"""
    s = textnorm.fold(s).replace("0", "O")
    return False if s in ("OFF", "OF", "OFE") else True if s in ("ON", "OM") else None


def _on_event_page(f, scenario: str = "hif") -> bool:
    """在放活动模式开关的那一页：H.I.F 页「選抜試験 / 本戦」按钮、初 / N.I.A 剧本页的 logo 模板命中。"""
    return any(nav.find(f, n) is not None for n in EVENT_PAGES[scenario][1])


def read_event_switch(f, scenario: str = "hif") -> tuple[bool | None, tuple[int, int]] | None:
    """读活动模式开关（scenario：hif / hajime / nia 哪一页）：(开着没有, 点哪里)；画面上没有这个开关返回 None。
    状态按 OCR 读到的「ON / OFF」，再拿开关底色核对（ON 橙底），对不上算读不出（None）；字没读出时按底色。
    标签没读出、但这一页上截图位置的开关是橙底：当作开着（不能当「没有开关」：要普通模式时会照样开出活动模式）。"""
    texts = [(t.text.replace(" ", ""), t.rect) for t in f.texts]
    label = next(((s, r) for s, r in texts if textnorm.contains(s, EVENT_LABEL)), None)
    if label is None:
        # 只在开关那页上（这一页的模板命中）才按位置看底色：读取画面等整片橙黄的画面不算。
        if not (_on_event_page(f, scenario) and _event_orange(f.img, *EVENT_SWITCH_FIXED) is True):
            return None
        # 初 / N.I.A 剧本页没验证过活动期外那块是什么颜色（立绘、底色可能偏橙）：还要读到开着时才有的说明行才算开着；
        # 没读到算状态不明（不点，也不当没有开关：开关真开着时要普通模式会悄悄开出活动模式）
        if scenario == "hif" or any(textnorm.contains(s, EVENT_ON_NOTE) for s, _ in texts):
            return True, EVENT_TAP_FIXED
        return None, EVENT_TAP_FIXED
    s, lr = label
    word, tap = None, None
    folded = textnorm.fold(s).replace("0", "O")
    if (m := _EVENT_TAIL.search(folded)) and len(folded) - len(m.group(1)) >= len(EVENT_LABEL) - 1:
        # 标签和状态读成一段「イベントモードOFF」：分不出开关在框里哪一段，按截图位置取样、点（逻辑坐标下开关位置固定）
        orange = _event_orange(f.img, *EVENT_SWITCH_FIXED)
        word = _event_word(m.group(1))
        return (word if orange is word else None), EVENT_TAP_FIXED
    else:
        for t, r in texts:
            c = r.center
            near = abs(c.y - lr.center.y) <= EVENT_STATE_DY and lr.x2 - 5 <= c.x <= lr.x2 + EVENT_STATE_DX
            if near and (w := _event_word(t)) is not None:
                word, tap = w, (c.x, c.y)
                break
    orange = _event_orange(f.img, lr.x2 + EVENT_SWITCH_DX[0], lr.y1 - 4, lr.x2 + EVENT_SWITCH_DX[1], lr.y2 + 4)
    if tap is None:
        tap = (lr.x2 + EVENT_TAP_DX, lr.center.y)
    if word is None:
        return orange, tap
    return (word if orange is word else None), tap


def set_event_mode(rt, want: bool | None, *, scenario: str = "hif", timeout: float = EVENT_TIMEOUT) -> bool | None:
    """把活动模式开关切到 want（True 开 / False 关）。H.I.F 在点「選抜試験 / 本戦」之前、初 / N.I.A 在剧本页点难度之前调
    （scenario：hif / hajime / nia）。返回读到的开关状态，没有开关 None。
    want=None（没给 --event）：保持游戏现状，只读当前一帧记日志，不点。
    点开关后等它变过来（连着两帧读到）；点 EVENT_TAPS 次还没变、点了以后弹框（没见过，框里按钮不点；
    通信错误框照常由中断层点「リトライ」重发，之后接着读开关）、
    要开活动模式但这一期没有开关：停下写原因，不开局。"""
    name = EVENT_PAGES[scenario][0]
    if want is None:
        sw = read_event_switch(rt.screen.shot(), scenario)
        state = sw[0] if sw is not None else None
        logger.info(
            "%s 活动模式：没指定，保持游戏现状（%s）",
            name,
            {True: "开", False: "关", None: "没读出 / 没有开关"}[state],
        )
        return state
    word = "开" if want else "关"
    st = {"taps": 0, "tapped_at": None, "absent": 0, "same": 0, "unclear": False}

    def step(f):
        if f.has_dialog:
            if st["tapped_at"] is None:
                return None  # 开关那页上叠着框（公告等）：不点开关，等框没了再读（中断层会关认得的框）
            title = (f.dialog or {}).get("title") or "认不出标题"
            raise ResumeBlocked(f"点了活动模式开关后弹了框（{title}），框里的按钮没点，停下，没开局")
        sw = read_event_switch(f, scenario)
        if sw is None:
            st["unclear"] = False
            st["same"] = 0  # 连着两帧才算切好：中间夹一帧没读到开关就重新数
            st["absent"] = st["absent"] + 1 if _on_event_page(f, scenario) else 0
            if st["absent"] >= EVENT_ABSENT_FRAMES:
                if st["tapped_at"] is not None:
                    raise ResumeBlocked(f"点了活动模式开关后 {name} 页上的开关不见了，停下，没开局")
                return "absent"
            return None
        st["absent"] = 0
        state, (x, y) = sw
        # 只有「标签没读出、按位置兜底、状态不明」（剧本页只有橙底）才在超时原因里补那句；字和底色对不上不算
        st["unclear"] = state is None and not any(
            textnorm.contains(t.text.replace(" ", ""), EVENT_LABEL) for t in f.texts
        )
        if state is None:
            st["same"] = 0
            return None  # 切换动画中 / 字和底色对不上：下一拍再看（连着两帧要重新数）
        if state is want:
            st["same"] += 1
            return state if st["tapped_at"] is None or st["same"] >= 2 else None
        st["same"] = 0
        if st["tapped_at"] is not None and rt.clock() - st["tapped_at"] < EVENT_TAP_WAIT_S:
            return None
        if st["taps"] >= EVENT_TAPS:
            raise ResumeBlocked(
                f"活动模式开关点了 {st['taps']} 次还是{'关' if want else '开'}着，切不到{word}，停下，没开局"
            )
        logger.info("%s 活动模式：现在%s，点开关切到%s", name, "开" if state else "关", word)
        rt.device.tap(x, y)
        st["taps"] += 1
        st["tapped_at"] = rt.clock()
        return None

    try:
        r = rt.drive(step, timeout, f"活动模式切到{word}", progress_text=f"切换活动模式（{word}）")
    except ResumeBlocked as e:
        if "没完成" in str(e):  # 只补超时
            tapped = (
                st["tapped_at"] is not None
            )  # 点过开关：游戏里的开关可能已经切了（停机不会撤回），不能写「没点」（#652 审查）
            if st["unclear"]:
                did = "点过开关后读不清现在开着没有，没再点；开关可能已经切了" if tapped else "分不清开着没有，没点"
                e.args = (f"{e}；{name} 页上开关那块是橙色但没读到开关字样，{did}，停下，没开局",)
            elif tapped:
                e.args = (f"{e}；点过活动模式开关，游戏里开关可能已经切了，停下，没开局",)
        raise
    if r == "absent":
        if want:
            raise ResumeBlocked(
                f"{name} 页上没读到活动模式开关（不在活动期间，或认不出），开不了活动模式，停下，没开局"
            )
        logger.info("%s 活动模式：页上没有开关（不在活动期间），按普通模式开局", name)
        return None
    logger.info("%s 活动模式：已%s", name, word)
    return r


def choose_mode(rt, mode: str, *, extra_ap: int | None = None, timeout: float = MODE_TIMEOUT):
    """点 H.I.F 的选拔 / 本战，直到进了第 1 步（编成页）。AP 不足时喝 APドリンク 再点（只打选拔时本战还要 20 AP，一起补）。
    本战：选拔后保留的本战没有编成页，点了「本戦」直接到「開始確認」页（也算进了）；画面已经是培育里的页面（本战已经开始了）
    返回 "started"，开局到此为止（Mac 11-17：原来接着等「本战第 1 步」，20 秒超时停机）。"""
    from hiro.loop import ap_refill

    name, mode_label = HIF_MODES[mode]
    extra = (0 if mode == "main" else 20) if extra_ap is None else extra_ap
    refilled = {"done": False}

    def step(f):
        if nav.find(f, "Produce.Step1.ButtonNext") is not None or nav.find(f, "Produce.TextStepIndicator1") is not None:
            return True
        if mode == "main" and _finals_start(f):
            return True
        if mode == "main" and _in_produce(rt, f):
            return "started"
        if nav.find(f, "Produce.TextAPInsufficient") is not None:
            if refilled["done"]:
                raise ResumeBlocked("喝过 APドリンク 后仍然 AP 不足，停下")
            r = ap_refill.refill(lambda: rt.screen.shot().img, rt.device.tap, _ocr, extra_ap=extra, sleep=rt.sleep, clock=rt.clock,
                                 log=logger.warning)  # fmt: skip
            if not r["ok"]:
                raise ResumeBlocked(f"AP 不足，APドリンク 没补上：{r['error']}")
            refilled["done"] = True
            return None
        if (m := nav.find(f, name)) is not None:
            logger.info("正在进入 H.I.F %s", mode_label)
            nav.tap_match(rt, m)
        return None

    return rt.drive(step, timeout, f"进 H.I.F {mode}", progress_text=f"进入 H.I.F {mode_label}")


def start(rt, timeout: float = 20.0) -> None:
    """第 4 步点「プロデュース開始」，之后 START_SKIP_S 秒内点「コミュをスキップ」单选框和确认按钮（同 KAA）。"""

    # 点了要看到离开第 4 步（开始按钮不在了：弹出设置框 / 跳过交流 / 进培育）才算点上。z6（11-19 10:51 DMM）：第 3 步刚切到第 4 步就点，
    # 被切换动画吞了，原来点了就当成功交给主循环，PRODUCE_START_CONFIRM 没处理器 180s 停机。还在第 4 步就隔 START_RETAP_S 再点
    state = {"last": None}

    def press(f):
        m = nav.find(f, "Produce.Step4.ButtonProduceStart")
        if m is None:
            return True if state["last"] is not None else None
        if state["last"] is None or rt.clock() - state["last"] >= START_RETAP_S:
            nav.tap_match(rt, m)
            state["last"] = rt.clock()
        return None

    rt.drive(press, timeout, "点プロデュース開始", progress_text="开始培育")
    t0 = rt.clock()
    while rt.clock() - t0 < START_SKIP_S:
        f, done = rt.tick()
        if (
            done is None and nav.find(f, "Produce.Step4.ButtonProduceStart") is None
        ):  # 第 4 步页还在时不点（「決定」会误命中开始按钮一带）
            for name in ("Produce.RadioTextSkipCommu", "Common.ButtonConfirmNoIcon"):
                if (m := nav.find(f, name)) is not None:
                    nav.tap_match(rt, m)
        rt.sleep(0.3)


# ---------------------------------------------------------------- 第 1 步：选偶像（同 KAA prepare.step1 / _select_idol）
IDOL_THRESHOLD = 20  # 同 KAA match_idol
STEP_TIMEOUT = 20.0
IDOL_TRIES = 5


def idol_selected(f, skin_id: str) -> bool:
    """第 1 步左上「已选偶像」框里是不是 skin_id（偶像卡图库，hiro.vision.idols）；skin_id 带不带 skin- 都行。"""
    from hiro.produce.idol_select import card_key, has_image, selected_by_name, selected_name_contradicts
    from hiro.vision import idols

    def boxes():
        return [(t.text, tuple(int(v) for v in t.rect)) for t in (getattr(f, "texts", None) or [])]

    def by_name() -> bool:  # 读右上「[卡名] / 角色名」
        return selected_by_name(boxes(), skin_id)

    if not has_image(skin_id):  # 图库没这张卡（新卡，11-28 【標】有村麻央）
        return by_name()
    x1, y1, x2, y2 = box("Produce.BoxSelectedIdol")
    hit = idols.query(f.img[y1:y2, x1:x2], threshold=IDOL_THRESHOLD)
    if hit is not None and card_key(hit[0]) == card_key(skin_id):
        # N233（12-06 Mac N.I.A PRO【初心】葛城リーリヤ）：轮播入场时「已选偶像」框按图误认成目标（距离 11.8 / 14.6，阈值 20），
        # 右上明明读得到「[雨上がりのアイリス] 花海咲季」，就点了次へ，用错的偶像开局。名字读得到、而且明确是别的卡时不认
        return not selected_name_contradicts(boxes(), skin_id)
    # 图库有图、但游戏里的卡面对不上（N134，12-01 Windows）：一览里按名字点选上之后这里也要认得出，否则选满 IDOL_TRIES 次照样停
    return by_name()


def _close_dialog(rt, f) -> bool:
    """普通提示框（Another 偶像可选等）：点 ✕ 或「キャンセル / 閉じる」。"""
    if (m := nav.find(f, "Common.ButtonIconClose")) is not None:
        nav.tap_match(rt, m)
        return True
    if (t := next((t for t in f.texts if any(w in t.text for w in ("キャンセル", "閉じる"))), None)) is not None:
        rt.device.tap(*t.rect.center)
        return True
    return False


def select_idol(rt, skin_id: str, *, by_name: bool = False) -> None:
    """打开偶像一览 → 翻页找到 skin_id → 点它 → 确认，回到第 1 步。by_name：直接点开读名字找（上一次按图选错了，N141）。
    开了偶像筛选（HIRO_CARD_SEARCH_FILTER 含 idol）时第一次先按头像筛一下（hiro.produce.card_search_filter）：
    筛完第 1 步选中的就是目标卡就不开一览；否则照常走一览（这时一览已按角色筛过）。重试（by_name）不再筛。"""
    from hiro.produce import card_search_filter, idol_select

    if not by_name and card_search_filter.enabled("idol"):
        try:
            if card_search_filter.apply_idol(rt, skin_id) and idol_selected(rt.screen.shot(), skin_id):
                return
        except card_search_filter.SearchFilterError as e:
            raise ResumeBlocked(f"选偶像时用头像筛选停下：{e}") from e

    def open_list(f):
        if nav.find(f, "Produce.IdolOverview.ButtonConfirm") is not None:
            return True
        if nav.find(f, "Common.ButtonConfirmNoIcon") is None:
            if (m := nav.find(f, "Produce.ButtonPIdolOverview")) is not None:
                nav.tap_match(rt, m)
        elif nav.find(f, "Produce.TextAnotherIdolAvailableDialog") is not None:
            _close_dialog(rt, f)  # 有新的アナザー偶像可选的提示
        return None

    rt.drive(open_list, STEP_TIMEOUT, "打开偶像一览")
    pos = idol_select.locate(skin_id, shoot=lambda: rt.screen.shot().img, sleep=rt.sleep,
                             swipe=lambda x1, y1, x2, y2, d: rt.device.swipe(x1, y1, x2, y2, duration=d),
                             tap=rt.device.tap,
                             ocr=lambda: [(t.text, tuple(int(v) for v in t.rect)) for t in rt.screen.shot().texts],
                             by_name=by_name, learned=idol_select.load_learned())  # fmt: skip
    if pos is None:
        why = "" if idol_select.has_image(skin_id) else "（这张卡偶像卡图库里没有图，按名字也没认出）"
        raise ResumeBlocked(f"偶像一览里找不到 {skin_id}{why}")

    # 卡位只点一次：z6（11-19 10:37 DMM 3.6.0）点了「決定」后一览淡出几帧里「決定」还认得出，原来每帧都再点一次卡位中心 (104,898)，
    # 那时已回到第 1 步，正好点在底部轮播的 月村手毬 上，选成了她。之后只在一览本体还在时隔一会儿补点「決定」
    state = {"picked": False, "last": 0.0}

    def confirm(f):
        if nav.find(f, "Produce.TextStepIndicator1") is not None:
            return True
        if (m := nav.find(f, "Common.ButtonConfirmNoIcon")) is None:
            return None
        if not state["picked"]:
            rt.device.tap(*pos.center)
            rt.sleep(0.3)
            nav.tap_match(rt, m)
            state["picked"], state["last"] = True, rt.clock()
        elif (
            nav.find(f, "Produce.IdolOverview.ButtonConfirm") is not None
            and rt.clock() - state["last"] >= CONFIRM_RETAP_S
        ):
            nav.tap_match(rt, m)  # 一览还在：「決定」没点上，只补点「決定」
            state["last"] = rt.clock()
        return None

    rt.drive(confirm, STEP_TIMEOUT, "确认偶像")


FINALS_SELECTED_WAIT_S = 5.0  # 本战第 1 步核对选中的偶像最多看这么久（不对就停机，宁可多等）
FINALS_SELECTED_EVERY_S = 0.5
CONFIRM_RETAP_S = 2.0  # 偶像一览点过「決定」后一览还在时，隔这么久才补点「決定」
SELECTED_RECHECKS = 2  # 第 1 步判「已选偶像」不是目标时再看几帧（轮播入场动画中读不准）
SELECTED_RECHECK_WAIT = 0.6


def _selected_settled(rt, f, skin_id: str) -> bool:
    """第 1 步刚出现、底部轮播还在动时「已选偶像」框读不准（z4 / z5 / z6 都先判成「选中的不是」去开一览）：
    不是目标时隔 SELECTED_RECHECK_WAIT 再看几帧，有一帧对上就算已选好。"""
    if idol_selected(f, skin_id):
        return True
    for _ in range(SELECTED_RECHECKS):
        rt.sleep(SELECTED_RECHECK_WAIT)
        if idol_selected(rt.screen.shot(), skin_id):
            return True
    return False


STEP1_LOCKED_S = 4.0  # 第 1 步「次へ」持续灰这么久：偶像卡在这个模式里锁着（过渡中短暂发灰不算）
# 两次看到「次へ灰」之间隔了这么久（中间那几拍被中断层接走、没调到第 1 步）就从头计时：不把中断前后的两次灰连成「持续灰」
STEP1_LOCKED_GAP_S = 2.5


def step1_next_disabled(img) -> bool:
    """第 1 步「次へ」是灰的：选中的偶像卡在这个模式里锁着（卡上有锁图标，H.I.F 等要满足出场条件）。认不出按钮按没灰处理。"""
    from hiro.vision.ui_templates import primary_button_enabled, tpl

    m = tpl("Produce.Step1.ButtonNext").find(img)
    return m is not None and primary_button_enabled(img, m) is False


def _selected_label(f) -> str:
    """第 1 步右上读到的「[卡名] 角色名」（停机说明用）。"""
    top = [t.text for t in (getattr(f, "texts", None) or []) if t.rect.center[1] < 200 and t.rect.center[0] > 300]
    # 单字是图标（「口」）；一个都没读到多半是弹窗挡住了（这段核对不经过中断层）
    names = [t for t in top if len(t) > 1 and ("[" in t or "【" in t or len(t) <= 6)]
    return " ".join(names) or UNREADABLE


# 本战第 1 步底部轮播（只显示活动对象偶像，12-16 用户实机图 1125×2000 换算到 720×1280）：选中的那张放大、固定在左数第 2 格
# （x≈234），点它右边 / 左边那张就选中那张，轮播跟着挪。点的是卡面上半（下半是回忆缩略图）
FINALS_CAROUSEL_NEXT = (380, 860)
FINALS_CAROUSEL_PREV = (86, 860)
FINALS_CAROUSEL_MAX = 12  # 一个方向最多点这么多下
FINALS_CAROUSEL_END_SAME = 3  # 点了这么多下右上名字都没变 = 到头了（读不出名字的帧不算；后台点击偶尔丢一两下）
FINALS_CAROUSEL_SETTLE_S = 1.0
FINALS_CONFIRM_WAIT_S = 0.8  # 轮播里对上目标后隔这么久再核一帧（滑动中途的帧可能按图误认）
FINALS_DIALOG_TRIES = 3  # 第 1 步的提示框最多关这么多次，还在就停
UNREADABLE = "读不出（可能被弹窗挡住）"


def _on_step1(f) -> bool:
    """还在第 1 步：步骤指示器模板，认不出时用 OCR 左上「1.アイドル選択」兜底（DMM 小窗口模板分数偏低）。"""
    if nav.find(f, "Produce.TextStepIndicator1") is not None:
        return True
    return any(
        t.text.replace(" ", "").startswith("1.アイドル") and t.rect.center[1] < 110
        for t in (getattr(f, "texts", None) or [])
    )


def _finals_picked(rt, skin_id: str) -> bool:
    """轮播里看到目标后隔一会儿再核一帧（防滑动中途按图误认，12-08 那类用错回忆开本战）。"""
    rt.sleep(FINALS_CONFIRM_WAIT_S)
    return idol_selected(rt.screen.shot(), skin_id)


def _finals_next_locked(rt) -> bool:
    """换完偶像「次へ」持续灰 STEP1_LOCKED_S 秒（同选拔第 1 步，过渡中短暂发灰不算）：这张卡在本战里用不了（没有它的选拔回忆 / 卡锁着）。"""
    t0 = rt.clock()
    while step1_next_disabled(rt.screen.shot().img):
        if rt.clock() - t0 >= STEP1_LOCKED_S:
            return True
        rt.sleep(FINALS_SELECTED_EVERY_S)
    return False


def pick_finals_idol(rt, f, skin_id: str) -> None:
    """本战第 1 步（f 是这页的帧）：选中的不是 skin_id 就在底部轮播里找——先往右点到头，再往左点到头，每点一下核对右上选中的偶像。
    只换偶像，不碰回忆（用户 12-16：选拔回忆用游戏给这个偶像默认的那份，要换就自己在游戏里选好再让助手开局）。
    不去「一覧」：本战一览的按钮图标和选拔不一样（模板认不出），布局也没有实机帧（12-08 审查）。找不到就停。"""
    # 轮播入场时右上名字还没换过来：先多看一会儿，有一帧对上就算选中
    t0 = rt.clock()
    while not idol_selected(f, skin_id):
        if rt.clock() - t0 >= FINALS_SELECTED_WAIT_S:
            break
        rt.sleep(FINALS_SELECTED_EVERY_S)
        f = rt.screen.shot()
    else:
        return
    first = _selected_label(f)
    logger.info("本战第 1 步：选中的是 %s，不是 %s，在底部轮播里找", first, skin_id)
    dialogs = 0
    for pos, side in ((FINALS_CAROUSEL_NEXT, "右"), (FINALS_CAROUSEL_PREV, "左")):
        last, same = _selected_label(f), 0
        for _ in range(FINALS_CAROUSEL_MAX):
            if nav.find(f, "Produce.TextAnotherIdolAvailableDialog") is not None or (
                nav.find(f, "Common.ButtonIconClose") is not None
                and nav.find(f, "Common.ButtonConfirmNoIcon") is not None
            ):
                dialogs += 1
                if dialogs > FINALS_DIALOG_TRIES:
                    raise ResumeBlocked(
                        f"本战第 1 步有个提示框关了 {FINALS_DIALOG_TRIES} 次还在，不开局，请手动关掉再开始"
                    )
                _close_dialog(rt, f)  # 第 1 步的提示框（有新的アナザー偶像可选等）：关掉再点轮播
                rt.sleep(FINALS_CAROUSEL_SETTLE_S)
                f = rt.screen.shot()
                continue
            if not _on_step1(f):
                raise ResumeBlocked(f"本战第 1 步在轮播里找 {skin_id} 时画面离开了第 1 步（可能弹了框），不开局")
            rt.device.tap(*pos)
            rt.sleep(FINALS_CAROUSEL_SETTLE_S)
            f = rt.screen.shot()
            if _selected_settled(rt, f, skin_id) and _finals_picked(rt, skin_id):
                logger.info("本战第 1 步：轮播往%s点到了 %s（回忆用游戏默认的）", side, skin_id)
                if _finals_next_locked(rt):
                    raise ResumeBlocked(
                        f"本战第 1 步换到 {skin_id} 后「次へ」是灰的：这张卡在本战里用不了（没有它的选拔回忆，或卡锁着），不开局"
                    )
                return
            got = _selected_label(f)
            if got != UNREADABLE:  # 读不出名字的帧不算「没变」
                same = same + 1 if got == last else 0
                last = got
            if same >= FINALS_CAROUSEL_END_SAME:
                break
    raise ResumeBlocked(
        f"本战第 1 步底部轮播（只显示活动对象偶像）里没找到 {skin_id}（一开始选中的是：{first}；也可能是点击没生效）。"
        "请在游戏里本战第 1 步手动选好这张卡（游戏会记住，之后默认就是它）再开始"
    )


def pick_idol(rt, f, skin_id: str) -> None:
    """第 1 步（f 是第 1 步的帧）：选中的不是 skin_id 就去偶像一览选，最多 IDOL_TRIES 次，还不对抛 ResumeBlocked。
    本战用 pick_finals_idol。"""
    for n in range(IDOL_TRIES):
        if _selected_settled(rt, f, skin_id):
            return
        logger.info("第 1 步：选中的不是 %s，去偶像一览选", skin_id)
        # 第 2 次起按名字找：按图选过一次还不对，多半是一览里认错了卡（N141：把佑芽当成清夏，连选 5 次都错）
        select_idol(rt, skin_id, by_name=n >= 1)
        f = rt.screen.shot()
    raise ResumeBlocked(f"选了 {IDOL_TRIES} 次，第 1 步选中的仍不是 {skin_id}")


def step1(rt, skin_id: str, *, scope: str | None = None) -> None:
    """第 1 步：目标偶像没选上就去一览里选（最多 IDOL_TRIES 次），然后点「次へ」到第 2 步。"""
    f = rt.drive(
        lambda f: f if nav.find(f, "Produce.TextStepIndicator1") is not None else None, STEP_TIMEOUT, "等第 1 步"
    )
    pick_idol(rt, f, skin_id)

    def next_step(f):
        if (
            nav.find(f, "Produce.TextStepIndicator2") is not None
            or nav.find(f, "Produce.TextStepIndicator4Or2") is not None
        ):
            if scope:  # N197：能进第 2 步说明卡没锁（玩家解锁了），旧记录作废
                from hiro.state import idol_locks

                idol_locks.clear(skin_id, scope)
            return True
        if _is_idol_switch(f):
            if (b := _idol_switch_keep(f)) is None:
                # N210（12-04 Windows 第 24 张）：认出弹框时框还在滑入、底部按钮还没出来，当场判就停了。等 IDOL_SWITCH_WAIT_S 再判
                first = switch.setdefault("since", rt.clock())
                if rt.clock() - first < IDOL_SWITCH_WAIT_S:
                    return None
                raise ResumeBlocked("第 1 步弹「プロデュースアイドル変更」，没找到「切り替えない」按钮，不开局")
            switch.clear()
            logger.info("第 1 步：弹「プロデュースアイドル変更」，点「切り替えない」保留选中的偶像卡")
            dim.clear()  # 弹窗前后的灰不连起来算
            rt.device.tap(*b.rect.center)
            return None
        if nav.find(f, "Produce.TextStepIndicator1") is not None and step1_next_disabled(f.img):
            # N188（12-03 Mac【学園生活】秦谷美鈴 H.I.F 选拔）：卡锁着「次へ」是灰的，原来一直点到 20 秒超时、报「点次へ没完成」
            now = rt.clock()
            if now - dim.get("last", -1e9) > STEP1_LOCKED_GAP_S:
                dim["since"] = now
            dim["last"] = now
            if now - dim["since"] >= STEP1_LOCKED_S:
                if scope:  # N197：记下来，下次同卡同模式在写编成前就停
                    from hiro.state import idol_locks

                    idol_locks.record(skin_id, scope)
                raise ResumeBlocked(
                    f"第 1 步「次へ」是灰的：{skin_id} 在这个模式里锁着（偶像卡上有锁图标，要满足出场条件才能选），换一张偶像卡"
                )
            return None
        dim.clear()
        _tap_step1_next(rt, f)
        return None

    dim: dict = {}
    switch: dict = {}  # 「プロデュースアイドル変更」第一次认出（按钮还没出来）的时刻
    rt.drive(next_step, STEP_TIMEOUT, "第 1 步点次へ", progress_text="偶像确认后进入支援卡编成")


# 第 1 步点「次へ」后可能弹：「新しく切り替え可能なプロデュースアイドルを入手しています。切り替えますか？」
# （拿到同一偶像的另一版卡后第一次培育她时，Mac 11-24 18:27 藤田ことね）。开局方案是按选中的这张卡出的，一律点「切り替えない」。
IDOL_SWITCH_TITLE = "プロデュースアイドル変更"
IDOL_SWITCH_WAIT_S = 4.0  # 认出这个弹框后，底部按钮（滑入动画）最多等这么久再判「没找到切り替えない」
IDOL_SWITCH_ASK = "切り替えますか"  # 正文「新しく切り替え可能な…切り替えますか？」


def _is_idol_switch(f) -> bool:
    """是「プロデュースアイドル変更」弹窗：标题含「アイドル変更」或正文含「切り替えますか」。N112（11-29 Windows DMM，SIMD）：
    画面稳了那一帧标题读成「プロテュースアイドル変更」（デ→テ），原来要求标题原样包含整串，20 秒没点「切り替えない」就停机。"""
    if not f.has_dialog:
        return False
    d = f.dialog or {}
    return "アイドル変更" in (d.get("title") or "") or IDOL_SWITCH_ASK in (d.get("body") or "")


def _idol_switch_keep(f):
    """「プロデュースアイドル変更」弹窗底部的「切り替えない」按钮文字（OCR 会带前面的 ✕ 图标）；找不到 None。
    「切り替える」不含「ない」，不会误选。"""
    return next((t for t in f.texts if "切り替えない" in t.text and t.rect.center.y > 1080), None)


# ---------------------------------------------------------------- 第 2 步：支援卡编成 + 租借（同 kaa_patches._rent_step2）
class _RentalDevice:
    """formation_writer / memory_picker 要的设备形状（screenshot / click / swipe(…, duration)），转到 runtime 的设备上。"""

    def __init__(self, rt):
        self.rt = rt

    def screenshot(self):
        return self.rt.screen.shot().img

    def click(self, x, y):
        self.rt.device.tap(x, y)

    def swipe(self, x1, y1, x2, y2, duration=None, hold=None):
        # hold：formation_writer 的支援卡列表滑动要终点停一下再松手（N291 重开，#527）；不收这个参数开局自动编成会 TypeError
        self.rt.device.swipe(
            x1, y1, x2, y2, duration=0.3 if duration is None else duration, hold=0.0 if hold is None else hold
        )


def _next_enabled(f, name: str):
    from hiro.vision.ui_templates import find_enabled

    return find_enabled(name, f.img)


def _rental_blocked_reason(set_no: int, plan: dict | None, rental_attr: str | None, main_attr: str | None) -> str:
    from hiro.produce import rental

    info = rental.last_failure() or {}
    if info.get("reason") == "refind_failed":
        return f"支援卡编成 {set_no} 的租借格未选中目标卡，未消耗体力已停下，可重试"
    if info.get("reason") == "decide_failed":
        return f"支援卡编成 {set_no} 的租借卡点了「決定」列表一直没关，没租上，未消耗体力已停下，可重试"
    if info.get("reason") == "mismatch":
        return (
            f"支援卡编成 {set_no} 连续 {info.get('tries') or 3} 张租借卡都和培育方案不一致（プラン不一致），"
            "未消耗体力已停下，可重试"
        )
    target = ((plan or {}).get("support") or {}).get("rental") or {}
    name = _rental_target_name(target)
    want = f"「{name}」" if name else target.get("attr") or rental_attr or main_attr or "合适属性"
    tried = int(info.get("refreshes") or 0)
    if tried > 0:
        return (
            f"刷新租借列表 {tried} 次后仍未找到可用支援卡（目标：{want}），未消耗体力已停下。"
            "是否先去游戏里关注带目标支援卡的好友后再重试？"
        )
    return (
        f"租借列表中未找到可用支援卡（目标：{want}），未消耗体力已停下。是否先去游戏里关注带目标支援卡的好友后再重试？"
    )


def _rental_target_name(target: dict) -> str | None:
    """方案里的租借目标卡名：按卡号查中文名（N104：方案里记的是日文原名，界面其余地方都用中文卡名），查不到用方案里的名字。"""
    from hiro.cli import reason_text

    cid = target.get("support_card_id")
    return (reason_text.card_name(str(cid)) if cid else None) or target.get("name") or None


def step2(
    rt, *, set_no: int | None, plan: dict | None = None, rental_attr: str | None = None, main_attr: str | None = None
) -> None:
    """第 2 步：翻到支援卡编成 set_no → 按方案自动改（HIRO_FORMATION_AUTOFIX=1）→ 核对 → 租借格空着就挑一张租借 → 次へ。
    编成号翻不到 / 核对不过 / 挑不到租借 都停（FormationMismatch / ResumeBlocked），不交给おまかせ。"""
    from hiro.produce import formation_steps, prep_steps
    from hiro.produce.formation_writer import Device as WriterDevice

    rt.drive(
        lambda f: True if nav.find(f, "Produce.TextStepIndicator2") is not None else None, STEP_TIMEOUT, "等第 2 步"
    )
    if set_no is None:
        raise ResumeBlocked("没有支援卡编成号（HIRO_SUPPORT_SET / 开局编成方案），不开局")
    if not prep_steps.select_set(
        set_no, shoot=lambda: rt.screen.shot().img, tap=rt.device.tap, sleep=rt.sleep, clock=rt.clock
    ):
        raise ResumeBlocked(f"支援卡编成翻不到 {set_no} 号")
    dev = _RentalDevice(rt)
    formation_steps.autofix_support(
        WriterDevice(shoot=dev.screenshot, click=dev.click, swipe=dev.swipe, sleep=rt.sleep), plan
    )
    formation_steps.check_support(
        rt.screen.shot().img, plan, set_no, shoot=lambda: rt.screen.shot().img, sleep=rt.sleep
    )
    if _next_enabled(rt.screen.shot(), "Produce.Step2.ButtonNext") is None:  # noqa: SIM102
        # 租借（hiro.produce.rental）走「当前设备」门面 hiro.devices.active（平台模块 feat_matto_handlers）：run_hif 在新主循环里
        # active.use(rt) 后它点的就是带拦截的 rt.device
        if not formation_steps.rental_pick(plan, rental_attr, main_attr):
            reason = _rental_blocked_reason(set_no, plan, rental_attr, main_attr)
            _home_after_rental_failure(rt)
            raise ResumeBlocked(reason)

    def next_step(f):
        if nav.find(f, "Produce.TextStepIndicator3") is not None:
            return True
        if nav.find(f, "Produce.TextRentAvailable") is not None and _rent_tip_is_memory(f):
            # N207：第 2 步点次へ后页面换得慢（Windows 9 秒），过了 STEP1_RETAP_S 又点一下，落在第 3 步的次へ上，
            # 弹出回忆的「レンタル可能（レンタルメモリーを編成せず…）」→ 已经到第 3 步：点キャンセル关掉，回忆核对交给 step3。
            # 框里读不到「メモリー」（比如是支援卡的租借提示）就不当成已翻页，照原来等第 3 步指示器
            if (b := _dialog_cancel(f)) is not None:
                logger.info("第 2 步：次へ 多点了一下，第 3 步弹了「レンタル可能」，点キャンセル %s", b)
                rt.device.tap(*b)
                return True
            return None
        if (m := _next_enabled(f, "Produce.Step2.ButtonNext")) is not None:
            _tap_next_once(rt, f, "Produce.TextStepIndicator2", m, 2)
        return None

    rt.drive(next_step, STEP_TIMEOUT, "第 2 步点次へ", progress_text="支援卡确认后进入回忆编成")


def _home_after_rental_failure(rt) -> None:
    """租借没租上（还没消耗体力）停下前先回首页（N103，G3r3：原来游戏留在「2.サポート選択」，用户要自己退出去关注好友再重试）。
    重试本来就从首页开局。回首页没成（卡住 / 接手）只记一行，照样按租借的原因停：那句才是要用户做的事。"""
    try:
        nav.goto_home(rt)
    except (ResumeBlocked, TakeoverInterrupted) as e:
        logger.warning("租借没租上，回首页没完成（%s）：游戏可能还停在第 2 步", e)


def _rent_tip_is_memory(f) -> bool:
    """「レンタル可能」框说的是回忆（「メモリーレンタル回数」「レンタルメモリーを編成せず」），不是支援卡。"""
    return any("メモリー" in t.text for t in f.texts if 800 < t.rect.center.y < 1100)


def _dialog_cancel(f) -> tuple[int, int] | None:
    """确认框底部「キャンセル」的位置（OCR 字，同第 3 步「メモリー編成確認」的取法）。"""
    b = next((t for t in f.texts if "キャンセル" in t.text and t.rect.center.y > 1080), None)
    return None if b is None else (int(b.rect.center.x), int(b.rect.center.y))


# ---------------------------------------------------------------- 第 3 步：回忆编成（同 KAA prepare.step3 + kaa_patches._snap_step3）
MEMORY_UNSET_TITLE = "メモリー編成確認"  # 第 3 步点次へ 时有空的回忆格：「未編成の枠があります このまま編成を完了してもよろしいですか？」


def step3(rt, *, set_no: int | None, plan: dict | None = None) -> None:
    """第 3 步：翻到回忆编成 set_no → 核对编成号和回忆卡（只核对，不写；回忆在编成菜单里写，hiro.produce.formation_menu）
    → 次へ（中途「有可用租借次数」提示点确认），到第 4 步。"""
    from hiro.produce import formation_steps, prep_steps

    rt.drive(
        lambda f: True if nav.find(f, "Produce.TextStepIndicator3") is not None else None, STEP_TIMEOUT, "等第 3 步"
    )
    if set_no is None:
        raise ResumeBlocked("没有回忆编成号（HIRO_MEMORY_SET / 开局编成方案），不开局")
    if not prep_steps.select_set(
        set_no, shoot=lambda: rt.screen.shot().img, tap=rt.device.tap, sleep=rt.sleep, clock=rt.clock
    ):
        raise ResumeBlocked(f"回忆编成翻不到 {set_no} 号")
    formation_steps.check_memory_set(
        rt.screen.shot().img, plan, set_no, shoot=lambda: rt.screen.shot().img, sleep=rt.sleep
    )

    want = len(((plan or {}).get("memory") or {}).get("chosen") or [])

    def next_step(f):
        if nav.find(f, "Produce.TextStepIndicator4Or2") is not None:
            return True
        if f.has_dialog and MEMORY_UNSET_TITLE in ((f.dialog or {}).get("title") or ""):
            # 「メモリー編成確認」：有回忆格空着。方案本来就不到 4 份（空格是有意的）才点「完了する」；
            # 方案要 4 份（或没有方案）却空着：点キャンセル，停下（11-16：原来没处理，卡在这个框）
            if 0 < want < 4:
                if (
                    b := next((t for t in f.texts if "完了する" in t.text and t.rect.center.y > 1080), None)
                ) is not None:
                    rt.device.tap(*b.rect.center)
                return None
            if (b := next((t for t in f.texts if "キャンセル" in t.text and t.rect.center.y > 1080), None)) is not None:
                rt.device.tap(*b.rect.center)
            raise ResumeBlocked(
                f"第 3 步回忆格有空的（方案要 {want or '?'} 份），游戏问「このまま編成を完了」：点了キャンセル，不开局"
            )
        if nav.find(f, "Produce.TextRentAvailable") is not None:
            if (m := nav.find(f, "Produce.RentAvailableConfirmButton")) is not None:
                nav.tap_match(rt, m)
        elif (m := nav.find(f, "Produce.Step3.ButtonNext")) is not None:
            _tap_next_once(rt, f, "Produce.TextStepIndicator3", m, 3)
        return None

    rt.drive(next_step, STEP_TIMEOUT, "第 3 步点次へ", progress_text="回忆确认后进入开局确认")


# ---------------------------------------------------------------- 第 4 步：加成 / 本战开局前的选拔回忆
CHECKBOX_WAIT_S = 3.0  # 点完等勾变过来；12-04 实机帧：点完约 1.2 秒还没变、还带点击波纹
CHECKBOX_POLL_S = 0.3
CHECKBOX_TAPS = 2  # 等满没变就在原位再点一次；还不变就停机（N331：加成道具是消耗品，不能带着勾开局）
USE_READ_SHOTS = 3  # 加成栏上一个「使」字都没读到（OCR 漏读）时最多截几帧重读
BOOST_PANEL_TIMEOUT = 8.0  # 第 4 步指示器出来后，等下方「衣装 / 獲得量上昇アイテム」栏淡入完（实机约 1 秒）
BOOST_PANEL_LABELS = ("衣装", "獲得量", "アイテム")  # 加成栏上的三个标签，OCR 读到其中两个算这栏画出来了（N341）
BOOST_PANEL_FRAMES = 2  # 连续这么多帧都读得到才算画完：淡入到一半也可能读出两个标签（90c9da8 审 N341）


def _boost_panel_ready(f) -> bool:
    """第 4 步下方「衣装 / 獲得量上昇アイテム」栏这一帧画出来了：整帧 OCR 读得到 BOOST_PANEL_LABELS 里至少两个
    （选拔 / 本战开始确认页都有）。N331（12-14 实机 49dc）：第 4 步指示器先出来，这栏约 1 秒后才淡入；淡入帧上 OCR
    一个字都读不到，勾的模板却会以 0.6–0.68 命中到别处、读成「勾着」，点了也不生效。
    N341（12-15 实机 aaa0，Windows simd OCR）：栏早画完了，左下「衣装」半透明标签叠在偶像白裙子上读不出来，
    原来要「衣装」「アイテム」都读到，等满 8 秒停机；改成三个里读到两个。"""
    words = [t.text for t in f.texts]
    return sum(any(k in w for w in words) for k in BOOST_PANEL_LABELS) >= 2


def _on_use_row(f, m) -> bool:
    """模板命中的右边紧挨着「使う」（同一行、x 差 0–70；实机勾中心在「使う」左边约 36 px）= 真是那个勾。
    道具没库存时那格没有勾，模板会命中到上方别处（49dc 实机 0.76，比「使う」那行高 31 px）。"""
    c = m.rect.center
    return any("使" in t.text and abs(t.rect.center.y - c.y) <= 15 and 0 < t.rect.center.x - c.x < 70 for t in f.texts)


def _set_checkbox(rt, name: str, want: bool | None) -> None:
    """按设置勾 / 不勾。点完在原位置等它变过来（不再按模板重找：勾上后模板分只有 0.62–0.69，
    叠上点击波纹会掉到 0.6 以下；等满 3 秒才重点：晚一步生效时马上补第二下会把它点回去）。
    等满还没变：第 4 步指示器不见了 = 弹了框（道具详情 / 道具不够等）→ 停机，不往下点开始（框上可能有「確認」）；
    还在第 4 步 = 点击丢了 → 原位再点一次，还不变就停机（N331：原来只记 warning、带着勾开局，用掉了加成道具）。"""
    from hiro.vision.ui_templates import checkbox_checked

    if want is None:
        return  # 没指定：画面上勾成什么样就是什么样
    label = name.rsplit(".", 1)[-1]
    word = "勾上" if want else "不勾"
    f = rt.screen.shot()
    # 两格道具下面都有「使う」（没库存变灰的那格也有）：一个「使」字都读不到 = 这帧 OCR 漏读，判断不了勾在不在那行。
    # 不能当没库存放过（勾着、要不勾时会带着勾开局），重截几帧还读不到就停机（d23553b 审 #592）
    for _ in range(USE_READ_SHOTS - 1):
        if any("使" in t.text for t in f.texts):
            break
        rt.sleep(CHECKBOX_POLL_S)
        f = rt.screen.shot()
    else:
        if not any("使" in t.text for t in f.texts):
            raise ResumeBlocked(f"开局加成 {label}：加成栏上读不到「使う」，判断不了勾着没有，停下，没点开始")
    if (m := nav.find(f, name, threshold=0.6)) is None or not _on_use_row(f, m):
        # 加成栏已经画完、读得到「使う」：没有勾 / 命中不在「使う」那行 = 这项道具没库存
        # （49dc 实机：ノート数用完后那格变灰、没有勾），没东西可用掉
        logger.warning("开局加成 %s：画面上没找到这个勾（多半是没库存），没法设成%s", label, word)
        return
    if (state := checkbox_checked(f.img, m)) is None:
        logger.warning("开局加成 %s：读不出勾没勾，不点", label)
        return
    if state == want:
        logger.info("开局加成 %s：已经是%s", label, word)
        return
    after = state
    for n in range(CHECKBOX_TAPS):
        if n:
            logger.warning("开局加成 %s：点了 %.0f 秒没变成%s，原位再点一次", label, CHECKBOX_WAIT_S, word)
        nav.tap_match(rt, m)
        for _ in range(round(CHECKBOX_WAIT_S / CHECKBOX_POLL_S)):
            rt.sleep(CHECKBOX_POLL_S)
            f = rt.screen.shot()
            # 只在还在第 4 步时才算变过来：弹的框盖住勾时那块颜色也会变（不勾 → 误读成功）
            on_step4 = nav.find(f, "Produce.TextStepIndicator4Or2") is not None
            if (after := checkbox_checked(f.img, m)) == want and on_step4:
                logger.info("开局加成 %s：%s → %s", label, "勾上" if state else "不勾", word)
                return
        if nav.find(f, "Produce.TextStepIndicator4Or2") is None:
            raise ResumeBlocked(
                f"开局加成 {label}：点了以后离开了开始确认页（可能弹了道具详情 / 道具不够的框），停下，没点开始"
            )
    raise ResumeBlocked(
        f"开局加成 {label}：点了 {CHECKBOX_TAPS} 次都没变成{word}（现在：{after}），停下，没点开始"
        "（加成道具是消耗品，请手动设好勾再继续）"
    )


def event_kw(event: str | None) -> bool | None:
    """--event on / off → set_event_mode 的 want（True / False）；没给 None（保持游戏现状）。"""
    return {"on": True, "off": False}.get(event or "")


def start_kw(args) -> dict:
    """初 / N.I.A 新开时 new_produce 的 event + 双倍券参数（从命令行 args 的 --event / --boost 来）。"""
    return {"event": event_kw(getattr(args, "event", None)), **boost_kw(getattr(args, "boost", None))}


def boost_kw(boost: str | None) -> dict:
    """--boost on / off →「獲得量上昇アイテム」两项（ノート数 / 支援強化Pt，玩家叫「双倍券」）的勾法；
    不给 = 空（走 prepare / step4 的缺省：两项都不勾，取消画面上事先勾着的，缺省不消耗券，12-06 用户定）。
    12-04 千奈本战：原来两项写死「不勾」，玩家想用券也勾不上，所以加了这个选项。"""
    if boost is None:
        return {}
    on = boost == "on"
    return {"note_boost": on, "pt_boost": on}


def step4(rt, *, note_boost: bool = False, pt_boost: bool = False) -> None:
    """第 4 步（本战是「2.開始確認」）：按设置勾 / 不勾两个加成（同 KAA step4）；缺省都不勾。"""
    rt.drive(
        lambda f: True if nav.find(f, "Produce.TextStepIndicator4Or2") is not None else None, STEP_TIMEOUT, "等第 4 步"
    )
    # 加成栏没画完前不读勾、不点（N331）；一直没画出来 = 不知道勾着没有，超时停机，不点开始
    streak = 0

    def panel_drawn(f):
        nonlocal streak
        streak = streak + 1 if _boost_panel_ready(f) else 0
        return True if streak >= BOOST_PANEL_FRAMES else None

    rt.drive(panel_drawn, BOOST_PANEL_TIMEOUT, "等第 4 步加成栏画完")
    _set_checkbox(rt, "Produce.Step4.CheckboxNoteBoost", note_boost)
    _set_checkbox(rt, "Produce.Step4.CheckboxPtBoost", pt_boost)


def check_main_memory(rt, expect: tuple[str, ...]) -> None:
    """本战开局前：开始确认页上必须是指定的那份选拔回忆（属性数字）；不是就去回忆列表选，选完再核，还不对抛 MemoryMismatch。"""
    if not expect:
        return
    from hiro.produce import memory_select

    shoot = lambda: rt.screen.shot().img  # noqa: E731
    missing = memory_select.memory_missing_on_page(expect, shoot=shoot, sleep=rt.sleep)
    if missing:
        memory_select.select_memory(expect, shoot=shoot, click=rt.device.tap, sleep=rt.sleep,
                                    swipe=lambda x1, y1, x2, y2, d=0.3: rt.device.swipe(x1, y1, x2, y2, duration=d))  # fmt: skip
        missing = memory_select.memory_missing_on_page(
            expect, shoot=shoot, sleep=rt.sleep
        )  # 已选中的那份不在「変更」列表里，关掉列表后再核
    if missing:
        raise memory_select.MemoryMismatch(f"选拔回忆不符：页面上找不到 {missing}")
    logger.info("本战开局：选拔回忆核对通过（%s）", "/".join(expect))


# ---------------------------------------------------------------- 串起来
def prepare(rt, mode: str, *, idol: str, support_set: int | None = None, memory_set: int | None = None, plan: dict | None = None,
            rental_attr: str | None = None, main_attr: str | None = None, expect_memory: tuple[str, ...] = (),
            note_boost: bool | None = None, pt_boost: bool | None = None, scope: str | None = None) -> bool:  # fmt: skip
    """编成第 1–4 步。选拔：选偶像 → 支援卡 + 租借 → 回忆 → 加成；本战：第 1 步核对选中的偶像（决定用哪份选拔回忆，不对就在底部轮播里换，回忆用游戏默认的）→ 次へ到「2.開始確認」→ 核对选拔回忆 → 加成
    （同 KAA prepare / prepare_hif_main）。返回 True：本战已经开始了（开始确认页点了「H.I.F本戦へ」，或者本来就在培育里），
    调用方不用再点プロデュース開始。"""

    def to_confirm(f):
        if _finals_start(f):
            return "finals_start"
        if nav.find(f, "Produce.TextStepIndicator4Or2") is not None:
            return "step4"
        if _in_produce(rt, f):
            return "started"
        _tap_step1_next(rt, f)  # 只在认出第 1 步页时点；认不出的页等，不点底部大按钮
        return None

    def finals_step1(f):
        """本战：到了第 1 步 → 帧（去选偶像）；已经过了第 1 步（开始确认页 / 已在培育里）→ True（不选，交给 to_confirm）。"""
        if _finals_start(f) or nav.find(f, "Produce.TextStepIndicator4Or2") is not None or _in_produce(rt, f):
            return True
        return f if nav.find(f, "Produce.TextStepIndicator1") is not None else None

    first_step = 1
    in_step = getattr(rt, "step_scope", nullcontext)
    while True:
        try:
            with in_step():
                if mode == "qualify":
                    if first_step <= 1:
                        step1(rt, idol, scope=scope)
                    if first_step <= 2:
                        step2(rt, set_no=support_set, plan=plan, rental_attr=rental_attr, main_attr=main_attr)
                    if first_step <= 3:
                        step3(rt, set_no=memory_set, plan=plan)
                else:
                    if first_step <= 1 and idol:
                        # 本战第 1 步也是「1.アイドル選択」：选中的偶像决定用哪份选拔回忆（右上「選抜試験メモリー」，游戏取这张卡的），
                        # 游戏默认选着上次用的偶像。12-08：界面选了広，原来直接点次へ，用千奈的回忆开了本战。核对选中的是它才点次へ，
                        # 不是就在底部轮播里换（12-16），回忆不动
                        f1 = rt.drive(finals_step1, STEP_TIMEOUT, "等本战第 1 步", progress_text="核对本战选中的偶像")
                        if f1 is not True:
                            pick_finals_idol(rt, f1, idol)
                    r = rt.drive(to_confirm, STEP_TIMEOUT, "本战第 1 步点次へ", progress_text="进入本战开局确认")
                    if r == "started":
                        logger.warning("本战已经开始了（没经过开始确认页的选拔回忆核对）：交给主循环")
                        return True
                    check_main_memory(rt, expect_memory)
                    if r == "finals_start":
                        if note_boost is not None or pt_boost is not None:
                            # 选拔后保留的本战（「H.I.F本戦へ」页）：加成栏和「2.開始確認」同一处，12-18 实机两局（7acb / f68f）
                            # 离线核对过：两个勾 (544,1022) / (632,1022)，「使う」同一行，第 4 步指示器模板也命中，勾没勾读得对。
                            # 没给 --boost 时照旧不动画面上的勾
                            step4(rt, note_boost=bool(note_boost), pt_boost=bool(pt_boost))
                        return _press_finals_start(rt)
                step4(rt, note_boost=bool(note_boost), pt_boost=bool(pt_boost))  # None（没给 --boost）= 不勾
                return False
        except TakeoverInterrupted:
            f = rt.screen.shot()
            if mode != "qualify" and _finals_start(f):
                continue
            for first_step, suffix in enumerate(("1", "2", "3", "4Or2"), 1):
                if (mode == "qualify" or first_step in (1, 4)) and nav.find(f, f"Produce.TextStepIndicator{suffix}"):
                    break
            else:
                if _in_produce(rt, f):
                    if mode != "qualify":
                        return True
                    raise ResumeBlocked("接管后培育已开始，请改用 resume 继续") from None
                raise ResumeBlocked("接管后不在开局编成或开始确认页，无法继续开局") from None


def _is_ap_insufficient(f) -> bool:
    if nav.find(f, "Produce.TextAPInsufficient") is not None:
        return True
    return any("AP不足" in t.text.replace(" ", "") or "不足しています" in t.text.replace(" ", "") for t in f.texts)


def _press_finals_start(rt) -> bool:
    """「開始確認」页核对过选拔回忆后点「H.I.F本戦へ」（按钮模板，退路 OCR 字），等离开这一页。
    若因 AP 不足弹出「AP不足」弹窗，先喝 APドリンク 补足（extra_ap=0）再点「H.I.F本戦へ」。返回 True（本战已开始）。"""
    from hiro.loop import ap_refill

    refilled = {"done": False}

    def press(f):
        if _is_ap_insufficient(f):
            if refilled["done"]:
                raise ResumeBlocked("喝过 APドリンク 后仍然 AP 不足，停下")
            r = ap_refill.refill(lambda: rt.screen.shot().img, rt.device.tap, _ocr, extra_ap=0, sleep=rt.sleep,
                                 clock=rt.clock, log=logger.warning)  # fmt: skip
            if not r["ok"]:
                raise ResumeBlocked(f"AP 不足，APドリンク 没补上：{r['error']}")
            refilled["done"] = True
            return None
        if not _finals_start(f):
            return True  # 离开开始确认页了（之后的设置框 / 教程 / 选行动由中断层和主循环接）
        if (pos := _finals_button(f)) is not None:
            logger.info("本战开局：点「H.I.F本戦へ」%s", pos)
            rt.device.tap(*pos)
            rt.sleep(1.5)
        return None

    rt.drive(press, STEP_TIMEOUT, "点 H.I.F本戦へ", progress_text="开始 H.I.F 本战")
    _confirm_assist_start(rt)
    return True


ASSIST_START_TEXT = "アシストモードでプロデュース開始"  # アシストモード开局确认框的正文（按 textnorm.contains 容错）
ASSIST_WAIT_S = 10.0  # 点「H.I.F本戦へ」后这么久内看有没有弹这个框（12-18 实机：点完 1–4 秒弹出）
ASSIST_TAPS = 3  # 点了这么多次「決定」框还在：停机，不一直点
ASSIST_RETAP_S = 2.5  # 点完「決定」等这么久再看（框淡出时正文还读得到，太快会在淡出的框上补点，同 START_RETAP_S）


def _assist_start_dialog(f) -> tuple[int, int] | None:
    """アシストモード开局确认框（「アシストモードでプロデュース開始します よろしいですか?」+ キャンセル / 決定，12-18 实机 f68f）：
    返回「決定」位置；不是这个框 None。只按框里的正文认，别的确认框（用道具之类）不在这里点。"""
    if not any(textnorm.contains(_norm(t.text), ASSIST_START_TEXT) for t in f.texts):
        return None
    for name in ("Common.ButtonConfirm", "Common.ButtonConfirmNoIcon"):
        if (m := nav.find(f, name)) is not None:
            return (m.rect.center.x, m.rect.center.y)
    b = next((t for t in f.texts if _norm(t.text) == "決定"), None)
    return (b.rect.center.x, b.rect.center.y) if b is not None else None


def _confirm_assist_start(rt) -> None:
    """点「H.I.F本戦へ」后弹アシストモード开局确认框就点「決定」（玩家在游戏设置里开着アシストモード，每次开局都弹；
    12-18 实机：原来没人点，主循环交给 LLM 兜底说停，框一直挂着要用户手点）。进了培育 / 等满 ASSIST_WAIT_S 秒就交主循环。"""
    t0, taps = rt.clock(), 0
    while rt.clock() - t0 < ASSIST_WAIT_S:
        f, done = rt.tick()
        if done is None:
            if (pos := _assist_start_dialog(f)) is not None:
                if taps >= ASSIST_TAPS:
                    raise ResumeBlocked(f"アシストモード开局确认框：点了 {taps} 次「決定」还在，停下")
                logger.info("本战开局：アシストモード开局确认框，点「決定」%s", pos)
                rt.device.tap(*pos)
                taps += 1
                rt.sleep(ASSIST_RETAP_S)
                continue
            if _in_produce(rt, f):
                return
        rt.sleep(0.3)


STEP1_RETAP_S = 5.0  # 点过第 1 步「次へ」后这么久内不再点（等页面换掉，同 KAA prepare_hif_main 点完等 5 秒）


def _tap_next_once(rt, f, indicator: str, m, step: int) -> bool:
    """第 2 / 3 步的「次へ」：同 _tap_step1_next，认出本步的步骤指示器才点，点过 STEP1_RETAP_S 秒内不再点。
    11-28 DMM：第 2 步点了次へ，下一帧是切到第 3 步的过渡（指示器还没换、次へ还在原处）又点了一下，落在第 3 步的次へ上：
    回忆没换到编成 18、没租借就弹「レンタル可能（レンタルメモリーを編成せず次へ進みますか）」，卡 20 秒停下。
    第 3 步同理会点到第 4 步同一位置的「プロデュース開始」。"""
    if nav.find(f, indicator) is None:
        return False
    now = rt.clock()
    taps = getattr(rt, "_next_tap_at", None)
    if taps is None:
        taps = rt._next_tap_at = {}
    if (last := taps.get(step)) is not None and now - last < STEP1_RETAP_S:
        return False
    logger.info("第 %d 步：点次へ %s", step, tuple(m.rect.center))
    nav.tap_match(rt, m)
    taps[step] = now
    return True


def _tap_step1_next(rt, f) -> bool:
    """第 1 步的「次へ」：只有认出第 1 步页（步骤指示器 TextStepIndicator1）才点 Step1.ButtonNext。
    这个模板是底部大橙按钮，本战開始確認页的「H.I.F本戦へ」也能命中（Windows 9580c0c 11-17：開始確認页没认出，
    把「H.I.F本戦へ」当次へ点了，选拔回忆核对没跑）；同 KAA prepare_hif_main 只在 TextStepIndicator1 时点。
    点过以后 STEP1_RETAP_S 秒内不再点：页面切换慢时下一拍还是第 1 步，再点一下落到「2.開始確認」同一位置的
    「プロデュース開始」上，本战直接开始、选拔回忆没核对（Mac p15-main 11-17，开局点击帧 3 / 4）。"""
    if nav.find(f, "Produce.TextStepIndicator1") is None:
        return False
    if (m := nav.find(f, "Produce.Step1.ButtonNext")) is None:
        return False
    now = rt.clock()
    last = getattr(rt, "_step1_tap_at", None)
    if last is not None and now - last < STEP1_RETAP_S:
        return False
    logger.info("第 1 步：点 Step1.ButtonNext %s", tuple(m.rect.center))
    nav.tap_match(rt, m)
    rt._step1_tap_at = now
    return True


def on_finals_step1(f) -> bool:
    """画面是从首页进本战的第 1 步「1.アイドル選択」：步骤指示器 1 + 右上「選抜試験メモリー」（选拔的第 1 步没有）。"""
    if nav.find(f, "Produce.TextStepIndicator1") is None:
        return False
    return any("選抜試験メモリ" in t.text.replace(" ", "") for t in (getattr(f, "texts", None) or []))


FINALS_PAGE_WAIT_S = 6.0  # --chained：选拔结算刚点完，开始页可能还在淡入（成就提示条盖着页头等）：多看一会儿


class NotOnFinalsPage(ResumeBlocked):
    """--chained 的本战：画面不在本战开始页（选拔没过等）。不是故障：play.run 写成结果、正常退出。"""


def _settled_on_finals_page(rt, f):
    """等到本战开始页 / 本战第 1 步就返回那一帧；FINALS_PAGE_WAIT_S 内没等到返回 None。"""
    t0 = rt.clock()
    while not on_finals_page(f):
        if rt.clock() - t0 >= FINALS_PAGE_WAIT_S:
            return None
        rt.sleep(0.5)
        f = rt.screen.shot()
    return f


def on_finals_page(f) -> bool:
    """本战开局已经走到一半的页（第 1 步 / 开始确认页）：开局从这里接着走，不回首页（用户 12-16：玩家先在游戏里选好回忆再让助手开局）。"""
    return on_start_confirm(f) or on_finals_step1(f)


def on_start_confirm(f) -> bool:
    """画面是本战的开始确认页：「H.I.F本戦へ」那种（选拔后保留的本战，_finals_start），或者从首页进本战的「2.開始確認」
    （步骤指示器 + 页头读到「2.開始確認」；选拔的「4.開始確認」不算）。"""
    import re

    if _finals_start(f):
        return True
    if nav.find(f, "Produce.TextStepIndicator4Or2") is None:
        return False
    return any(re.match(r"^2\.?開始確認", t.text.replace(" ", "")) and t.rect.center.y < 90 for t in f.texts)


def _snap_taps(rt):
    """开局阶段每次点击前存一帧（点之前看到的画面）到 trace，备注点了哪里（Windows 9580c0c 11-17：开局误点了，trace frames 是空的）。"""
    session = getattr(rt, "session", None)
    if session is None:
        return None

    def on_tap(x, y):
        f = rt.screen.frame
        if f is None or f.img is None:
            return
        shot = session.trace.save_frame(session.trace.next_seq(), f.img)
        session.note(f"开局点击 ({x}, {y})（帧 {shot}）")

    return on_tap


def new_produce(rt, mode: str, *, event: bool | None = None, **prep) -> None:
    """新开一局（使用者放行开局后才跑）：培育入口 → H.I.F →（按 event 切イベントモード）→ 选拔 / 本战（AP）→ 编成第 1–4 步
    → プロデュース開始 → 跳过交流。event：True 活动模式 / False 普通模式 / None 保持游戏现状（--event 没给）。
    本战：开始确认页核对选拔回忆后点「H.I.F本戦へ」；已经在培育里就直接交给主循环。开局阶段每次点击都存一帧（_snap_taps）。"""
    dev = rt.device
    prev = getattr(dev, "on_tap", None)
    if hasattr(dev, "on_tap"):
        dev.on_tap = _snap_taps(rt)
    try:
        _new_produce(rt, mode, event=event, **prep)
    finally:
        if hasattr(dev, "on_tap"):
            dev.on_tap = prev


def _new_produce(rt, mode: str, *, event: bool | None = None, require_finals_page: bool = False, **prep) -> None:
    f0 = rt.screen.shot()
    # 选拔任务带 --then-main 接着开的本战（--chained）：结算没停在本战开始页（选拔没过 / 结算没点完）就不从首页另开本战
    if require_finals_page and (mode != "main" or (f0 := _settled_on_finals_page(rt, f0)) is None):
        raise NotOnFinalsPage(
            "选拔打完后画面不在本战开始页（选拔没过，或结算没点到「H.I.F本戦へ」那页），没有接着开本战"
        )
    if mode == "main" and on_finals_page(f0):
        # 已经停在本战开始确认页（选拔结束后 / 上一段停在这里）或本战第 1 步（玩家在游戏里选好了回忆，12-16）：
        # 从这页接着走，不回首页重走一遍
        where = "第 1 步" if on_finals_step1(f0) else "开始确认页"
        logger.info("本战开局：已经在%s，从这里接着走", where)
        if event is not None:
            logger.info("本战开局：已经在%s，不经过 H.I.F 页，--event 不生效（活动模式跟着画面上这一局）", where)
        if prepare(rt, mode, scope="hif", **prep):
            return
        start(rt)
        return
    if enter_produce(rt, new=True) != "new":
        raise ResumeBlocked("没进到剧本选择页")
    select_hif(rt)
    event_on = set_event_mode(rt, event)
    try:
        chosen = choose_mode(rt, mode)
    except ResumeBlocked as e:
        if mode == "main" and event_on and "没完成" in str(e):  # 只补超时：AP / 危险点击等别的停下原因照原样
            e.args = (
                f"{e}；活动模式开着：可能是本战按钮是灰的（没有活动模式下打出的选拔回忆，活动模式本战只能用它），"
                "先打活动模式的选拔，或改用普通模式",
            )
        raise
    if chosen == "started":
        logger.warning("点了「本戦」后画面已经是培育里的页面（本战已经开始，没经过开始确认页）：交给主循环")
        return
    if prepare(rt, mode, scope="hif", **prep):
        return
    start(rt)
