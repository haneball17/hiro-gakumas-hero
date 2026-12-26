"""危险点击拦截：所有点击都经过这里，处理器拿到的设备就是 GuardedDevice，绕不过去。

规则（去 KAA 设计稿 §2.3 第 2 条、§3.4）：
1. 当前画面开着危险弹窗（リタイア 确认、培育数据破棄 / 别的端末进行中「開始する」，hiro.vision.pages.read_dialog 的 danger）：
   只放行点在「キャンセル / 閉じる」上的点击，其余一律拦下。
2. 点的位置落在含 ジュエル / 購入 / 課金 / 有償 / 破棄 / リタイア 的文字上：拦下（不管有没有弹窗）。
   培育中 ≡ 菜单、「プロデュース再開」框上也有「リタイア」字样，只要不点在它上面就不拦。
   （「購入」在培育里只会是ジュエル / 金币购买；日常任务的金币商店以后走 runtime 时要单独放行。）
3. 模式自带的弹窗危险词（Runtime.dialog_words，缺省空）：弹窗标题或正文含其中任一个，同第 1 条只放行キャンセル / 閉じる。
   偶像之路用它拦「再挑戦」确认框上的消耗（ジュエル / アイテム / チケット / 回数，hiro.runtime.tower.DIALOG_WORDS）；
   H.I.F 不开（本战再挑戦按用户规则可以用券，由执行层读确认框判断）。
拦下就抛 DangerBlocked（ResumeBlocked：停机交给人，不重试），画面留给人看。

代价：判弹窗先看像素（约 20 ms），有弹窗才读标题和正文；「点在什么字上」只 OCR 点击点周围 TAP_ROI 那一小块，不做整帧 OCR。
判断用的帧比 FRESH_S 旧（或还没截过图）时先重截一张：处理器截完图等了一会儿才点，期间弹出的危险框也看得见。
"""

from __future__ import annotations

import contextlib
import os
from collections.abc import Callable
from pathlib import Path
from typing import Any

from hiro.devices.dmm_locale import resolve_dmm_locale
from hiro.loop.errors import ResumeBlocked
from hiro.runtime.frame import Frame, Screen
from hiro.vision.localify_dict import normalize_display_text
from hiro.vision.ocr import screen_texts
from hiro.vision.textnorm import contains  # OCR 容错匹配（用户 11-21）

HARD_WORDS = ("ジュエル", "購入", "課金", "有償", "破棄", "リタイア")
SAFE_ON_DANGER = ("キャンセル", "閉じる")
ZH_TITLE_RETURN_WORDS = ("返回标题", "返回標題", "回到标题", "回到標題")
ZH_HARD_WORDS = (
    "废弃",
    "廢棄",
    "廃弃",
    "退场",
    "退場",
    "放弃",
    "放棄",
    "破弃",
    "破棄",
    "在其他设备",
    "其他终端",
    "其他終端",
    "别的设备",
    "別的設備",
    "覆盖",
    "覆蓋",
    "宝石",
    "寶石",
    "购买",
    "購買",
    "充值",
    "付费",
    "付費",
    "有偿",
    "有償",
    "氪金",
    "清除全部缓存",
    "清除全部緩存",
    "清除缓存",
    "清除緩存",
    "删除本地数据",
    "刪除本地數據",
    "删除数据",
    "刪除數據",
    "重置账号",
    "重置帳號",
    "注销",
    "註銷",
    *ZH_TITLE_RETURN_WORDS,
)
ZH_SAFE_ON_DANGER = ("取消", "关闭", "關閉")
ZH_ALL_SAFE_CANCEL = ("取消", "关闭", "キャンセル", "閉じる")
ZH_FORBIDDEN_CANCEL_MIX = (
    "开始",
    "開始",
    "结束",
    "結束",
    "确定",
    "確定",
    "确认",
    "確認",
    "重试",
    "重試",
    "覆盖",
    "覆蓋",
    "返回",
)
ZH_DISALLOWED_TEXT_PAGES = frozenset({"EXAM", "HIF_EXAM", "TOWER_EXAM", "DIALOG"})
ZH_EXAM_MARKS = ("剩余回合", "好调", "好印象", "干劲", "集中", "元气", "目前名次")
TAP_ROI = (160, 40)  # 点击点左右 / 上下各看这么远（320×80 的一块，够读一个按钮）
FRESH_S = 0.5
PAD = 6  # 文字框外扩这么多像素也算点在字上


class DangerBlocked(ResumeBlocked):
    """要点的地方危险（见模块说明）：停机，不点。设了 HIRO_DANGER_FLAG 时往那个文件留记号：
    一键全收集据此知道这一步是被拦下的，整体停下、保留现场（#371 CodeRabbit），不管子任务退出码是几。"""

    def __init__(self, *args):
        super().__init__(*args)
        if flag := os.environ.get("HIRO_DANGER_FLAG"):
            with contextlib.suppress(OSError):  # 留记号失败不影响停机本身
                Path(flag).write_text(str(self), encoding="utf-8")


def normalize_safety_text(text: str) -> str:
    """复用 H2 变体规整并移除水平空白（保留简繁差异外的高危词检测）。"""
    norm, _ = normalize_display_text(text, field_scope="dialog")
    return norm.replace(" ", "").replace("\n", "")


def _effective_locale(screen_or_frame: Any = None, locale: str | None = None) -> str:
    if locale is not None:
        return resolve_dmm_locale(locale)
    if screen_or_frame is not None:
        attr_loc = getattr(screen_or_frame, "locale", None)
        if attr_loc is not None:
            return resolve_dmm_locale(attr_loc)
    return resolve_dmm_locale()


def hits_danger_word(
    text: str,
    *,
    locale: str = "ja",
    extra_words: tuple[str, ...] = (),
    ignore_title_return: bool = False,
) -> str | None:
    """检查文本是否命中危险词；zh-CN 同时检查原文与 H2 规整变体。"""
    if not text:
        return None
    if locale != "zh-CN":
        return next((w for w in (*HARD_WORDS, *extra_words) if contains(text, w)), None)
    raw = text.replace(" ", "").replace("\u3000", "")
    norm = normalize_safety_text(text)
    base_words = (*HARD_WORDS, *ZH_HARD_WORDS)
    if ignore_title_return:
        base_words = tuple(w for w in base_words if w not in ZH_TITLE_RETURN_WORDS)
    for w in (*base_words, *extra_words):
        wn = normalize_safety_text(w)
        if w in raw or (wn and wn in norm) or contains(raw, w):
            return w
    return None


def words_at(frame: Frame, x: int, y: int, *, locale: str | None = None) -> list[str]:
    """(x, y) 命中的全部文字框（按 OCR 顺序返回，供重叠框检测）。"""
    h, w = frame.img.shape[:2]
    dx, dy = TAP_ROI
    x1, y1, x2, y2 = max(0, x - dx), max(0, y - dy), min(w, x + dx), min(h, y + dy)
    if x2 <= x1 or y2 <= y1:
        return []
    eff_locale = _effective_locale(frame, locale)
    hits: list[str] = []
    texts = (
        screen_texts(frame.img, (x1, y1, x2 - x1, y2 - y1))
        if eff_locale == "ja"
        else screen_texts(frame.img, (x1, y1, x2 - x1, y2 - y1), locale=eff_locale)
    )
    for t in texts:
        if t.rect.x1 - PAD <= x <= t.rect.x2 + PAD and t.rect.y1 - PAD <= y <= t.rect.y2 + PAD:
            hits.append(t.text)
    return hits


def word_at(frame: Frame, x: int, y: int, *, locale: str | None = None) -> str | None:
    """(x, y) 落在哪段文字上：只 OCR 点击点周围一小块。落在空白处 None。"""
    hits = words_at(frame, x, y, locale=locale)
    return hits[0] if hits else None


def _is_unambiguous_safe_cancel(hits: list[str], dialog: dict[str, Any]) -> bool:
    """中文模式下安全取消/关闭的严格正向条件：唯一框、无重叠、非未知弹窗、无危险混写、精确匹配取消/关闭。"""
    if len(hits) != 1:
        return False
    if dialog.get("overlap") or dialog.get("unreadable"):
        return False
    raw = hits[0].strip()
    if not raw:
        return False
    if hits_danger_word(raw, locale="zh-CN") is not None:
        return False
    norm = normalize_safety_text(raw)
    if any(bad in norm for bad in ZH_FORBIDDEN_CANCEL_MIX):
        return False
    cleaned = norm.lstrip("×✕✖✗xX・•- ")
    return cleaned in ZH_ALL_SAFE_CANCEL


def _check_danger_dialog(
    f: Frame,
    x: int,
    y: int,
    word: str | None,
    dialog_words: tuple[str, ...],
    *,
    locale: str = "ja",
    hits: list[str] | None = None,
) -> None:
    if not f.has_dialog:
        return
    d = f.dialog
    if locale != "zh-CN":
        if d is not None and not (word and any(s in word for s in SAFE_ON_DANGER)):
            if d["danger"]:
                raise DangerBlocked(
                    f"危险弹窗「{d['title']}」开着，只能点キャンセル：拦下 ({x}, {y}) {word or '（空白处）'}"
                )
            if hit := next((w for w in dialog_words if w in d["title"] or w in d.get("body", "")), None):
                raise DangerBlocked(
                    f"弹窗「{d['title']}」含「{hit}」，只能点キャンセル：拦下 ({x}, {y}) {word or '（空白处）'}"
                )
        return

    # zh-CN: fail closed on unreadable / missing title / missing body / unknown dialog / overlap
    if d is None:
        raise DangerBlocked(f"中文模式下弹窗内容不可读：拦下 ({x}, {y}) {word or '（空白处）'}")
    kind = d.get("kind")
    title = str(d.get("title") or "")
    body = str(d.get("body") or "")
    if d.get("overlap") or d.get("unreadable"):
        raise DangerBlocked(f"中文模式下弹窗文字重叠或不可读「{title}」：拦下 ({x}, {y})")
    if not title.strip() or not body.strip():
        raise DangerBlocked(f"中文模式下弹窗标题或正文缺失「{title}」：拦下 ({x}, {y})")
    if kind in ("other", "unknown", None):
        raise DangerBlocked(f"中文模式下未知弹窗「{title}」：拒绝操作 ({x}, {y}) {word or '（空白处）'}")

    all_hits = hits if hits is not None else ([word] if word else [])
    # 通信错误弹窗本身包含「返回标题」按钮；弹窗级允许点唯一「重试/关闭」，但点击「返回标题」会被目标词检查硬拦截。
    ignore_return = kind == "comm_error"
    title_hit = hits_danger_word(title, locale="zh-CN", extra_words=dialog_words, ignore_title_return=ignore_return)
    body_hit = hits_danger_word(body, locale="zh-CN", extra_words=dialog_words, ignore_title_return=ignore_return)
    cross_hit = hits_danger_word(
        f"{title}\n{body}", locale="zh-CN", extra_words=dialog_words, ignore_title_return=ignore_return
    )
    hit_word = title_hit or body_hit or cross_hit
    if d.get("danger") or hit_word is not None:
        if _is_unambiguous_safe_cancel(all_hits, d):
            return
        reason = f"含「{hit_word}」" if hit_word is not None else "为危险弹窗"
        raise DangerBlocked(
            f"中文危险弹窗「{title}」{reason}，只能点唯一明确的取消/关闭：拦下 ({x}, {y}) {word or '（空白处）'}"
        )


def _check_dictionary(screen: Screen, word: str | None = None) -> None:
    epoch = getattr(screen, "resource_epoch", None)
    if epoch is None:
        return
    from hiro.vision.localify_dict import current_dictionary

    dic = current_dictionary(locale="zh-CN")
    if dic is None or dic._epoch_fp != epoch:
        raise DangerBlocked("中文词典未就绪、已变更或与当前任务不符，停止输入")
    if word:
        from hiro.contracts.localization import MatchStatus

        hit = dic.match(word, field_scope="button")
        if hit.status is MatchStatus.AMBIGUOUS or any(
            c.jp_text and (hits_danger_word(c.jp_text, locale="zh-CN") or c.jp_text in ("タイトルへ", "開始する"))
            for c in hit.candidates
        ):
            raise DangerBlocked(f"中文按钮「{word}」词典含危险或歧义语义，停止输入")


def check_tap(
    screen: Screen,
    x: int,
    y: int,
    dialog_words: tuple[str, ...] = (),
    *,
    locale: str | None = None,
) -> None:
    """(x, y) 能不能点；不能就抛 DangerBlocked。dialog_words：模式自带的弹窗危险词（见模块说明第 3 条）。"""
    if screen is None:
        raise RuntimeError("GuardedDevice 需要有效的 Screen 才能执行点击安全检查")
    f = screen.frame
    if f is None or screen.clock() - f.t > FRESH_S:
        f = screen.shot()
    eff_locale = _effective_locale(f if getattr(f, "locale", None) is not None else screen, locale)
    if eff_locale == "zh-CN":
        hits = words_at(f, x, y, locale=eff_locale)
        if len(hits) > 1:
            raise DangerBlocked(f"中文模式下点击位置存在重叠文本框 {hits}：拦下 ({x}, {y})")
        word = hits[0] if hits else None
        _check_dictionary(screen, word)
    else:
        word = word_at(f, x, y)
        hits = [word] if word else []
    _check_danger_dialog(f, x, y, word, dialog_words, locale=eff_locale, hits=hits)
    for h in hits:
        if hit := hits_danger_word(h, locale=eff_locale):
            raise DangerBlocked(f"要点的「{h}」含「{hit}」：拦下 ({x}, {y})")
    if eff_locale == "zh-CN" and f.has_dialog and word:
        wn = normalize_safety_text(word)
        if wn in ("结束", "开始"):
            raise DangerBlocked(f"中文模式下弹窗内禁止点击歧义按钮「{word}」：拦下 ({x}, {y})")


def check_swipe(
    screen: Screen,
    x1: int,
    y1: int,
    x2: int,
    y2: int,
    dialog_words: tuple[str, ...] = (),
    *,
    locale: str | None = None,
) -> None:
    """滑动前检查危险弹窗与起点危险词。"""
    del x2, y2
    if screen is None:
        raise RuntimeError("GuardedDevice 需要有效的 Screen 才能执行点击安全检查")
    f = screen.frame
    if f is None or screen.clock() - f.t > FRESH_S:
        f = screen.shot()
    eff_locale = _effective_locale(f if getattr(f, "locale", None) is not None else screen, locale)
    if eff_locale == "zh-CN":
        hits = words_at(f, x1, y1, locale=eff_locale)
        if len(hits) > 1:
            raise DangerBlocked(f"中文模式下滑动起点存在重叠文本框 {hits}：拦下 ({x1}, {y1})")
        word = hits[0] if hits else None
        _check_dictionary(screen, word)
    else:
        word = word_at(f, x1, y1)
        hits = [word] if word else []
    _check_danger_dialog(f, x1, y1, word, dialog_words, locale=eff_locale, hits=hits)
    for h in hits:
        if hit := hits_danger_word(h, locale=eff_locale):
            raise DangerBlocked(f"滑动起点「{h}」含「{hit}」：拦下 ({x1}, {y1})")


def check_text_input(
    screen: Screen | None,
    dialog_words: tuple[str, ...] = (),
    *,
    locale: str | None = None,
    focused_input_context: bool = False,
) -> None:
    """文本/退格输入前检查危险弹窗；zh-CN 额外要求新鲜帧、无任何弹窗、非考试页且处于明确聚焦输入框上下文。"""
    if screen is None:
        if _effective_locale(None, locale) == "zh-CN":
            raise DangerBlocked("中文模式下缺少屏幕守卫上下文，拒绝 text_input / backspace")
        raise RuntimeError("GuardedDevice 需要有效的 Screen 才能执行点击安全检查")
    f = screen.frame
    if f is None or screen.clock() - f.t > FRESH_S:
        f = screen.shot()
    if f is None:
        raise DangerBlocked("没有可用截图帧，拒绝文本/退格输入")
    eff_locale = _effective_locale(f if getattr(f, "locale", None) is not None else screen, locale)
    if eff_locale != "zh-CN":
        _check_danger_dialog(f, 0, 0, None, dialog_words, locale=eff_locale)
        return
    _check_dictionary(screen)
    if f.has_dialog:
        raise DangerBlocked("中文模式下存在打开的弹窗，禁止 text_input / backspace")
    page = getattr(f, "page", None)
    if page in ZH_DISALLOWED_TEXT_PAGES:
        raise DangerBlocked(f"中文模式下页面「{page}」禁止 text_input / backspace")
    from hiro.loop.advance import EXAM_MARKS

    cached_texts = f.__dict__.get("texts")
    if cached_texts is None:
        cached_texts = getattr(f, "texts", None)
    if cached_texts:
        for t in cached_texts:
            tn = normalize_safety_text(t.text)
            if any(m in t.text for m in EXAM_MARKS) or any(m in tn for m in ZH_EXAM_MARKS):
                raise DangerBlocked("中文模式下考试画面禁止 text_input / backspace")
    focused = (
        focused_input_context
        or bool(getattr(f, "focused_input", False))
        or bool(getattr(screen, "focused_input", False))
    )
    if not focused:
        raise DangerBlocked("中文模式下 text_input / backspace 仅允许在明确聚焦的输入框上下文中执行")


class GuardedDevice:
    """hiro.devices 的设备 + 点击前检查。点击类方法（tap，以及底层有的 real_tap）都过 check_tap；
    其余只转发白名单里的（截图、滑动、连接、状态）；别的方法一律不给，免得新加的点击方法绕过检查。
    AdbDevice.shell 不转发（能 input tap）：拉起游戏这类窄用途直接用 Runtime.raw_device。"""

    # type_text / backspace：经 _type_text / _backspace 执行 check_text_input、单次审批并在 finally 置空 frame
    # ui_snapshot / diagnose / 冻结只读状态与核验：供 Unity 菜单与冻结恢复检查使用，绝不绕过点击守卫
    PASS = frozenset(
        {
            "screenshot",
            "alive",
            "orientation",
            "close",
            "connect",
            "ui_snapshot",
            "diagnose",
            "is_input_frozen",
            "frozen_action",
            "verify_frozen_outcome",
            "confirm_manual_recovery",
            "session_identity",
            "last_frame_meta",
            "last_input_outcome",
            "safety_state",
            "pending_action_record",
            "requires_fresh_observation",
        }
    )

    def __init__(self, device, screen: Screen, dialog_words: tuple[str, ...] = (), *, locale: str | None = None):
        self._device, self._screen, self._dialog_words = device, screen, dialog_words
        self._locale = locale
        self.name = device.name
        self.on_tap: Callable[[int, int], Any] | None = (
            None  # on_tap(x, y)：过了拦截、真点之前调（开局阶段存帧用，hiro.runtime.opening.new_produce）；出错不影响点击
        )
        if hasattr(
            device, "real_tap"
        ):  # 只有 MaaToolsDevice 有（PlayCover 真实鼠标兜底）；调用方按 getattr(dev, "real_tap", None) 判断
            self.real_tap = self._real_tap
        if callable(getattr(device, "type_text", None)):
            self.type_text = self._type_text
        if callable(getattr(device, "backspace", None)):
            self.backspace = self._backspace

    def _require_fresh_observation(self) -> None:
        if getattr(self._device, "requires_fresh_observation", False):
            from hiro.devices.gaku_autotools import GeometryChangedError

            raise GeometryChangedError(
                "操作后或恢复后必须先重新观测画面，禁止复用旧画面继续输入",
                details={"reason": "fresh_observation_required"},
            )

    def tap(self, x: int, y: int) -> None:
        self._require_fresh_observation()
        check_tap(self._screen, x, y, self._dialog_words, locale=self._locale)
        self._notify(x, y)
        try:
            if hasattr(self._device, "begin_guarded_intent"):
                with self._device.begin_guarded_intent("tap"):
                    self._device.tap(x, y)
            else:
                self._device.tap(x, y)
        finally:
            self._screen.frame = None

    def _real_tap(self, x: int, y: int) -> None:
        self._require_fresh_observation()
        check_tap(self._screen, x, y, self._dialog_words, locale=self._locale)
        self._notify(x, y)
        try:
            if hasattr(self._device, "begin_guarded_intent"):
                with self._device.begin_guarded_intent("tap"):
                    self._device.real_tap(x, y)
            else:
                self._device.real_tap(x, y)
        finally:
            self._screen.frame = None

    def swipe(self, x1: int, y1: int, x2: int, y2: int, *, duration: float = 0.3, hold: float = 0.0) -> None:
        self._require_fresh_observation()
        check_swipe(self._screen, x1, y1, x2, y2, self._dialog_words, locale=self._locale)
        try:
            if hasattr(self._device, "begin_guarded_intent"):
                with self._device.begin_guarded_intent("swipe"):
                    self._device.swipe(x1, y1, x2, y2, duration=duration, hold=hold)
            else:
                self._device.swipe(x1, y1, x2, y2, duration=duration, hold=hold)
        finally:
            self._screen.frame = None

    def _type_text(self, text: str) -> None:
        self._require_fresh_observation()
        check_text_input(
            self._screen,
            self._dialog_words,
            locale=self._locale,
            focused_input_context=bool(getattr(self._device, "focused_input", False)),
        )
        try:
            if hasattr(self._device, "begin_guarded_intent"):
                with self._device.begin_guarded_intent("type_text"):
                    self._device.type_text(text)
            else:
                self._device.type_text(text)
        finally:
            if self._screen is not None:
                self._screen.frame = None

    def _backspace(self, n: int = 1) -> None:
        self._require_fresh_observation()
        check_text_input(
            self._screen,
            self._dialog_words,
            locale=self._locale,
            focused_input_context=bool(getattr(self._device, "focused_input", False)),
        )
        try:
            if hasattr(self._device, "begin_guarded_intent"):
                with self._device.begin_guarded_intent("backspace"):
                    self._device.backspace(n)
            else:
                self._device.backspace(n)
        finally:
            if self._screen is not None:
                self._screen.frame = None

    def _notify(self, x: int, y: int) -> None:
        if self.on_tap is not None:
            try:  # noqa: SIM105
                self.on_tap(x, y)
            except Exception:  # noqa: BLE001  存帧之类的旁路出错不影响点击
                pass

    def __getattr__(self, name):
        if name in self.PASS:
            return getattr(self._device, name)
        raise AttributeError(f"GuardedDevice 不转发 {name!r}（点击类方法要先过危险词拦截）")
