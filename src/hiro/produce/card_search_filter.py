"""编成找卡前先用游戏内筛选缩小范围（HIRO_CARD_SEARCH_FILTER，缺省关）。

两处，各自一个开关（`idol` / `support`，逗号分隔；`1` / `all` = 都开；不设 / `0` = 都关）：

- 偶像（`hiro.runtime.opening.select_idol`，开局第 1 步）：打开第 1 步按钮行上的偶像头像下拉，按头像模板认出目标角色、点它，
  回到第 1 步核对按钮已显示筛选状态。之后照旧由宿主核对第 1 步选中的是不是目标卡，不是就走原来的偶像一览逐页找
  （一览这时已经按角色筛过，页数少）。
- 支援卡（`hiro.produce.formation_writer.pick_support`，只接自有支援卡编成；租借列表不接）：在「選択」列表点排序胶囊打开
  「ソート・フィルタ」，切到「フィルタ」页，核对「タイプ」组四个选项（文字 + 勾选框颜色），只留目标卡的类型、点「決定」。
  之后照旧由宿主逐屏找卡、点中、核对选中、「決定」、回读。
  游戏会记住这个筛选（12-13 Mac 实机：キャンセル退出、回主页再进还在；「アイドル → サポートカード」持卡列表不共用），
  所以第一次改勾选前记下原状态，`fix_support` 写完再点开一格列表用 `restore_support` 改回、キャンセル退出。

做法来自社区作者「侠客」定制版（0.1.3-rc.4）里的插件「编成时提前筛选」（companions/plugins/card-search-filter/game.py），
收成本体模块：不再加载插件代码，点击 / 截图 / 等待都走宿主传进来的运行时 / 编成设备。识别只认日文原版界面（汉化客户端不支持，
同 AGENTS.md「游戏界面必须是日文原版」）。

安全约束：
- 每一步都先认出画面再点；认不出就退回原流程（返回 False）。弹窗开着、状态不明时能取消就点「キャンセル」并核对弹窗关了，
  取消不了 / 关不掉就抛 SearchFilterError（调用方转成 ResumeBlocked / FormationWriteError 停下）。
- 不替宿主选卡：筛选只缩小范围，选中的是不是目标仍由宿主原有的核对决定。

头像模板：随仓库素材包 `assets/pack/ui/idol_filter/<角色 id>.png`（36×38，来历见 assets/pack/README.md）。
"""

from __future__ import annotations

import logging
import os
import re
import sqlite3
from collections.abc import Callable
from pathlib import Path
from typing import Any

import cv2
import numpy as np

logger = logging.getLogger(__name__)

ENV = "HIRO_CARD_SEARCH_FILTER"


def enabled(kind: str) -> bool:
    """这一处筛选开没开（HIRO_CARD_SEARCH_FILTER：`idol` / `support` 逗号分隔，`1` / `on` / `all` 都开；缺省关）。"""
    raw = (os.environ.get(ENV) or "").strip().lower()
    if raw in ("", "0", "off", "false", "no", "none"):
        return False
    if raw in ("1", "on", "true", "yes", "all"):
        return True
    return kind in {w.strip() for w in raw.split(",")}


class SearchFilterError(RuntimeError):
    """筛选弹窗状态不明，不能再点（调用方转成 ResumeBlocked / FormationWriteError 停下）。"""


IDOL_WHAT, IDOL_FALLBACK = "偶像头像筛选", "偶像一览逐页找"
SUPPORT_WHAT, SUPPORT_FALLBACK = "支援卡类型筛选", "整个列表逐屏找"


def _skip(what: str, fallback: str, where: str, target: str, why: str) -> bool:
    """这次没筛：日志写明原因，记一笔功能没用上（hiro.outcome），返回 False 交回原流程。"""
    from hiro import outcome

    logger.info("%s：%s 没筛（%s），交回原流程", what, target, why)
    outcome.degraded(what, why, fallback=fallback, where=where)
    return False


def _skip_idol(skin_id: str, why: str) -> bool:
    return _skip(IDOL_WHAT, IDOL_FALLBACK, "开局第 1 步", skin_id, why)


def skip_support(target: str, why: str) -> bool:
    return _skip(SUPPORT_WHAT, SUPPORT_FALLBACK, "支援卡编成", target, why)


def _fold(text: str) -> str:
    from hiro.vision.textnorm import fold

    # 勾选标记、中点（OCR 常把「・」读成「·」「•」或丢掉）不算字
    return fold(text).lstrip("✓√✔").translate(_DOTS)


_DOTS = str.maketrans("", "", "・·•･.")


def _label(frame, names, area):
    """frame.texts 里中心落在 area（x1, y1, x2, y2）内、规整后和 names 之一完全一样的那段文字；没有 None。"""
    left, top, right, bottom = area
    forms = {_fold(n) for n in names}
    for text in frame.texts:
        x, y = text.rect.center
        if left <= x <= right and top <= y <= bottom and _fold(text.text) in forms:
            return text
    return None


# ================================================================ 偶像：第 1 步的头像下拉

IDOL_ENTRY = (269, 746)  # 第 1 步按钮行左边的头像筛选入口（720x1280）
AVATAR_AREA = (270, 185, 666, 580)  # 头像下拉里头像格所在的区域 (x1, y1, x2, y2)
AVATAR_MIN = 0.74  # 灰度模板匹配分数门槛
AVATAR_MARGIN = 0.055  # 最优位置要比「另一个位置」（去掉最优位置周围半个模板）高出这么多，否则不点
POLL_TRIES, POLL_GAP = 4, 0.35


def avatar_dir() -> Path:
    from hiro.defaults.assets import repo_pack_dir

    pack = repo_pack_dir()
    pack = pack if pack is not None else Path(__file__).resolve().parents[3] / "assets" / "pack"
    return pack / "ui" / "idol_filter"


def character_of(skin_id: str) -> str | None:
    """偶像卡号（i_card-skin-shro-3-007 / i_card-shro-3-007 / shro-3-007）→ 角色 id（shro）；认不出 None。"""
    from hiro.produce.idol_select import card_key

    character = card_key(skin_id).split("-", 1)[0]
    return character if re.fullmatch(r"[a-z0-9]{4}", character) else None


def avatar_template(character: str):
    """角色头像模板（灰度）；素材包里没有 None。"""
    path = avatar_dir() / f"{character}.png"
    if not path.is_file():
        return None
    return cv2.imread(str(path), cv2.IMREAD_GRAYSCALE)


def avatar_position(img, face) -> tuple[int, int] | None:
    """头像下拉里 face 的中心（整帧坐标）。分数不够、或者另一个位置也差不多像（分不清是哪一格）时 None。"""
    left, top, right, bottom = AVATAR_AREA
    region = img[top:bottom, left:right]
    if region.ndim == 3:
        region = cv2.cvtColor(region, cv2.COLOR_BGR2GRAY)
    h, w = face.shape[:2]
    if region.shape[0] < h or region.shape[1] < w:
        return None
    scores = cv2.matchTemplate(region, face, cv2.TM_CCOEFF_NORMED)
    scores = np.nan_to_num(scores, nan=-1.0, posinf=-1.0, neginf=-1.0)  # 纯色区域方差为 0，分数是 NaN / inf
    _, score, _, (x, y) = cv2.minMaxLoc(scores)
    if score < AVATAR_MIN:
        return None
    others = scores.copy()
    others[max(0, y - h // 2) : y + h // 2 + 1, max(0, x - w // 2) : x + w // 2 + 1] = -1
    if score - float(others.max()) < AVATAR_MARGIN:
        return None
    return left + x + w // 2, top + y + h // 2


def _step1(f) -> bool:
    from hiro.runtime import nav

    return (
        nav.find(f, "Produce.TextStepIndicator1") is not None and nav.find(f, "Produce.ButtonPIdolOverview") is not None
    )


def avatar_menu(f) -> bool:
    """头像下拉开着：下拉底部「ALL」那一格的文字。"""
    return any(
        350 <= t.rect.center.x <= 545 and 625 <= t.rect.center.y <= 680 and re.search(r"\bALL$", t.text.strip(), re.I)
        for t in f.texts
    )


def idol_filter_entry(f) -> tuple[int, int] | None:
    """第 1 步按钮行认出来了（同一行的「特訓段階」或「プラン」按钮）才给头像入口的位置。入口本身可能是通用图标，
    也可能已经是某位偶像的小头像，不按它认；OCR 有时把图标和文字读成一段（「Y特訓段階」），按结尾 / 开头比。"""
    for t in f.texts:
        x, y = t.rect.center
        if not 723 <= y <= 773:
            continue
        token = _fold(t.text)
        if 454 <= x <= 612 and token.endswith("特訓段階"):
            return IDOL_ENTRY
        if 325 <= x <= 455 and token.startswith("プラン"):
            return IDOL_ENTRY
    return None


def idol_filter_applied(img) -> bool:
    """头像入口显示筛选状态（入口按钮上缘、左缘是橙色）。"""
    hsv = cv2.cvtColor(img[725:755, 230:310], cv2.COLOR_BGR2HSV)
    hue, sat, val = (hsv[:, :, i] for i in range(3))
    orange = (hue >= 4) & (hue <= 27) & (sat >= 150) & (val >= 190)
    return orange[:5, 18:58].mean() > 0.35 and orange[13:29, :5].mean() > 0.35


def _poll(rt, ok):
    """每隔 POLL_GAP 截一张，直到 ok(帧)；返回 (最后一帧, 对没对上)。"""
    for i in range(POLL_TRIES):
        rt.sleep(POLL_GAP)
        f = rt.screen.shot()
        hit = bool(ok(f))
        if hit or i == POLL_TRIES - 1:
            return f, hit
    raise AssertionError("POLL_TRIES 至少是 1")


def apply_idol(rt, skin_id: str) -> bool:
    """第 1 步按目标偶像的角色头像筛一下。筛上了返回 True（选中的是不是目标卡由调用方核对），没筛（条件不满足、
    认不出、点了没反应）返回 False，交回原来的偶像一览流程。下拉开着、关不掉 / 回不到第 1 步时抛 SearchFilterError。
    rt：hiro.runtime.loop.Runtime（screen.shot / device.tap / sleep）。"""
    character = character_of(skin_id)
    face = avatar_template(character) if character else None
    if face is None:
        return _skip_idol(skin_id, "素材包里没有这个角色的头像模板")
    f = rt.screen.shot()
    if not _step1(f) or f.has_dialog:
        return _skip_idol(skin_id, "不在第 1 步或有弹窗")
    if not avatar_menu(f):
        if (entry := idol_filter_entry(f)) is None:
            return _skip_idol(skin_id, "没认出第 1 步的按钮行（头像入口位置）")
        rt.device.tap(*entry)
        f, opened = _poll(rt, avatar_menu)
        if not opened:
            return _skip_idol(skin_id, "点了头像入口，没确认下拉弹出")
    pos = avatar_position(f.img, face)
    if pos is None:
        rt.device.tap(*IDOL_ENTRY)  # 再点一下入口收起下拉
        f, closed = _poll(rt, lambda f: not avatar_menu(f))
        if not closed:
            raise SearchFilterError("偶像头像下拉里没认出目标头像，下拉也没关上")
        return _skip_idol(skin_id, f"头像下拉里没认出 {character} 的头像（或分不清是哪一格），已收起下拉")
    rt.device.tap(*pos)
    f, done = _poll(rt, lambda f: not avatar_menu(f) and _step1(f) and idol_filter_applied(f.img))
    if done:
        logger.info("找偶像 %s：点了 %s 的头像 %s，入口显示筛选状态", skin_id, character, pos)
        return True
    if avatar_menu(f) or not _step1(f):
        raise SearchFilterError("点了偶像头像，没确认回到第 1 步")
    return _skip_idol(skin_id, "点了头像，入口没显示筛选状态")


# ================================================================ 支援卡：「選択」列表的「ソート・フィルタ」

TYPES = {
    "vocal": ("ボーカル",),
    "dance": ("ダンス",),
    "visual": ("ビジュアル",),
    "assist": ("アシスト",),
}
TYPE_ALIASES = {"vo": "vocal", "da": "dance", "vi": "visual"}
POPUP_TITLE = ("ソート・フィルタ",)
POPUP_TITLE_AREA = (25, 300, 400, 450)
CANCEL_AREA = (145, 1110, 310, 1210)
DECIDE_AREA = (440, 1110, 610, 1210)
TYPE_GROUP_AREA = (37, 600, 220, 657)  # 「タイプ」组标题
# 四个勾选框中心：左上 ボーカル、右上 ダンス、左下 ビジュアル、右下 アシスト
TYPE_COLS, TYPE_ROWS = (82, 398), (704, 778)
FILTER_TAB_AREA = (430, 996, 618, 1060)
FILTER_TAB = (515, 1028)  # 「フィルタ」页签（OCR 认不出选中态时按位置点）
POPUP_SWIPE = (350, 495, 350, 900)  # 弹窗里往下拖 = 内容回到顶部
SWIPE_DURATION, SWIPE_HOLD = 0.3, 0.3  # 同 formation_writer 的列表滑动（DMM 上慢滑会被当成长按）
ENTRY_BOX = (465, 1048, 585, 1092)  # 排序胶囊（显示当前排序名）应在的范围；右边窄按钮只切升降序，不点


def support_type(target: str, attr: str | None = None) -> str | None:
    """目标支援卡的类型（vocal / dance / visual / assist）：主数据 SupportCard.type 为准；没有主数据时用方案里的属性
    （Vo / Da / Vi；アシスト 卡方案里是 None）。两边都有却对不上、或都没有时 None（不筛）。"""
    from hiro.state.catalog import CatalogUnavailable

    from_master = None
    try:
        from hiro.state.context import catalog

        row = catalog().one("SupportCard", target)
        kind = str(row.get("type") or "").rsplit("_", 1)[-1].lower()
        from_master = kind if kind in TYPES else None
    except (KeyError, CatalogUnavailable, sqlite3.Error, OSError, ValueError, TypeError):
        pass
    from_plan = None
    if attr:
        a = str(attr).rsplit("_", 1)[-1].lower()
        a = TYPE_ALIASES.get(a, a)
        from_plan = a if a in TYPES else None
    if from_master and from_plan and from_master != from_plan:
        logger.warning("支援卡 %s：主数据类型 %s 和方案属性 %s 对不上，不筛", target, from_master, attr)
        return None
    return from_master or from_plan


def support_popup(f) -> bool:
    """「ソート・フィルタ」弹窗开着：标题 + 底部「キャンセル」。"""
    header = _label(f, POPUP_TITLE, POPUP_TITLE_AREA) is not None
    if not header and f.has_dialog:
        header = _fold((f.dialog or {}).get("title") or "") in {_fold(t) for t in POPUP_TITLE}
    return header and _label(f, ("キャンセル",), CANCEL_AREA) is not None


def checkbox(img, x: int, y: int) -> bool | None:
    """勾选框 (x, y) 附近 20x20：橙色 = 勾上，浅灰 = 没勾，都不像 None（不猜）。"""
    roi = cv2.cvtColor(img[y - 10 : y + 10, x - 10 : x + 10], cv2.COLOR_BGR2HSV)
    h, s, v = (roi[:, :, i] for i in range(3))
    if np.mean((h >= 4) & (h <= 30) & (s >= 140) & (v >= 170)) > 0.42:
        return True
    if np.mean((s < 47) & (v >= 139) & (v < 235)) > 0.38:
        return False
    return None


def support_options(f) -> dict | None:
    """「フィルタ」页「タイプ」组四个选项 {类型: (勾没勾, 勾选框中心)}；弹窗 / 组标题 / 任一选项的字或勾选框认不出就 None。"""
    if not support_popup(f) or _label(f, ("タイプ",), TYPE_GROUP_AREA) is None:
        return None
    options = {}
    for i, (kind, words) in enumerate(TYPES.items()):
        x, y = TYPE_COLS[i % 2], TYPE_ROWS[i // 2]
        if _label(f, words, (x + 36, y - 27, x + 202, y + 27)) is None:
            return None
        checked = checkbox(f.img, x, y)
        if checked is None:
            return None
        options[kind] = (checked, (x, y))
    return options


def active_support_tab(img) -> str | None:
    """弹窗底部哪个页签是选中的（橙色下划线）：sort / filter；看不出 None。"""
    hsv = cv2.cvtColor(img[1062:1066, 110:600], cv2.COLOR_BGR2HSV)
    hue, sat, val = (hsv[:, :, i] for i in range(3))
    orange = (hue >= 6) & (hue <= 27) & (sat >= 130) & (val >= 190)
    if orange[:, :175].mean() > 0.65 and orange[:, 310:].mean() < 0.2:
        return "sort"
    if orange[:, 310:].mean() > 0.65 and orange[:, :175].mean() < 0.2:
        return "filter"
    return None


def _to_frame(img):
    from hiro.runtime.frame import Frame

    if img is None:
        img = np.zeros((1280, 720, 3), np.uint8)  # 没截到图：当成什么都认不出的一帧，接着等
    elif img.shape[:2] != (1280, 720):
        img = cv2.resize(img, (720, 1280), interpolation=cv2.INTER_CUBIC)  # 同 support_screens._norm_list_img
    return Frame(img, 0.0)


def _read(dev, match, tries: int = POLL_TRIES):
    """每隔 POLL_GAP 截一张，直到 match(帧) 为真，返回 (帧, 结果)；都不是返回 (最后一帧, None)。
    第一张之前也等一下：刚点完画面还没动，免得拿点之前的画面当结果。"""
    for i in range(tries):
        dev.sleep(POLL_GAP)
        f = _to_frame(dev.shoot())
        result = match(f)
        if result or i == tries - 1:
            return f, (result or None)
    raise ValueError("tries 至少是 1")


RESTORE_WHAT, RESTORE_FALLBACK = "支援卡类型筛选改回", "游戏里留着上次的类型筛选"
TYPE_CLEAR_AREA = (420, 610, 545, 665)  # 「タイプ」组右上的「全解除」（四个都不勾 = 不筛，12-13 Mac 实机）


def skip_restore(why: str) -> bool:
    """筛选没改回：记一笔，不停（编成已经写对了，只是游戏里的「選択」列表下次打开还只显示这一类）。"""
    logger.warning(
        "支援卡类型筛选没改回（%s）：游戏里的「選択」列表会一直只显示上次筛的类型，需要手动在「ソート・フィルタ」里改回",
        why,
    )
    from hiro import outcome

    outcome.degraded(RESTORE_WHAT, why, fallback=RESTORE_FALLBACK, where="支援卡编成")
    return False


def _cancel(dev, f, why: str, skip: Callable[[str], bool]) -> bool:
    """点弹窗的「キャンセル」退回原流程（返回 skip(原因)）；认不出弹窗 / 取消钮、或点了弹窗不关就抛 SearchFilterError。"""
    cancel = _label(f, ("キャンセル",), CANCEL_AREA) if f is not None else None
    if f is None or not support_popup(f) or cancel is None:
        raise SearchFilterError(f"支援卡筛选弹窗认不出了，不再点（{why}）")
    logger.warning("支援卡筛选：%s，点キャンセル", why)
    dev.click(*cancel.rect.center)
    _, closed = _read(dev, lambda f: not support_popup(f))
    if not closed:
        raise SearchFilterError(f"支援卡筛选弹窗点了キャンセル没关（{why}）")
    return skip(f"{why}，已キャンセル")


def _open_options(dev, controls: dict, skip: Callable[[str], bool]) -> tuple[Any, dict] | None:
    """点排序胶囊打开「ソート・フィルタ」，切到「フィルタ」页，认出「タイプ」组。返回 (帧, 选项)；
    没打开 / 选项认不出时已经 skip(原因) 记了一笔（弹窗开着的已经点了キャンセル），返回 None；弹窗状态不明抛 SearchFilterError。"""
    entry = controls.get("filter")
    if entry is None:
        skip("列表读数里没有筛选入口")
        return None
    x, y = entry
    if not (ENTRY_BOX[0] <= x <= ENTRY_BOX[2] and ENTRY_BOX[1] <= y <= ENTRY_BOX[3]):
        skip(f"筛选入口位置 {entry} 不对")
        return None
    dev.click(x, y)
    f, popup = _read(dev, support_popup)
    if not popup:
        if any(_fold(POPUP_TITLE[0]) in _fold(t.text) for t in f.texts):
            # 看得到弹窗标题却认不全（没找到キャンセル）：弹窗可能开着，交回原流程会在弹窗上找卡，停下
            raise SearchFilterError("点了排序胶囊后「ソート・フィルタ」弹窗认不全，不再点")
        skip("点了排序胶囊，没确认「ソート・フィルタ」弹窗")
        return None

    options = support_options(f)
    if options is None and active_support_tab(f.img) != "filter":
        if (tab := _label(f, ("フィルタ",), FILTER_TAB_AREA)) is not None:
            dev.click(*tab.rect.center)
        elif active_support_tab(f.img) == "sort":
            dev.click(*FILTER_TAB)
        else:
            _cancel(dev, f, "认不出「フィルタ」页签", skip)
            return None
        f, options = _read(dev, support_options)
    if options is None and support_popup(f) and active_support_tab(f.img) == "filter":
        for _ in range(2):  # 弹窗记着上次滚到的位置：拖回顶部再找「タイプ」
            dev.swipe(*POPUP_SWIPE, SWIPE_DURATION, SWIPE_HOLD)
            f, options = _read(dev, support_options, tries=2)
            if options is not None or not support_popup(f):
                break
    if options is None:
        _cancel(dev, f, "没核对到「タイプ」组的四个选项", skip)
        return None
    return f, options


def _set_types(dev, f, options: dict, want: dict, skip: Callable[[str], bool], what: str) -> bool:
    """把「タイプ」组勾成 want（{类型: 勾没勾}），核对后点「決定」、核对弹窗关了。成了 True；核对不上点キャンセル返回 skip(原因)。
    want 四个都不勾（= 不筛）时先点组里的「全解除」；其余先勾该勾的、再去掉别的（中途不会一个都没勾）。"""

    def verified(f):
        now = support_options(f)
        return now is not None and all(checked == want[k] for k, (checked, _) in now.items())

    if not verified(f):
        clear = _label(f, ("全解除",), TYPE_CLEAR_AREA) if not any(want.values()) else None
        if clear is not None:
            dev.click(*clear.rect.center)
        else:
            for k in sorted(TYPES, key=lambda k: not want[k]):
                checked, point = options[k]
                if checked != want[k]:
                    dev.click(*point)
                    dev.sleep(0.22)
        f, ok = _read(dev, verified)
        if not ok:
            return _cancel(dev, f, f"勾完类型核对不上（{what}）", skip)
    if (confirm := _label(f, ("決定",), DECIDE_AREA)) is None:
        return _cancel(dev, f, "认不出「決定」", skip)
    dev.click(*confirm.rect.center)
    f, closed = _read(dev, lambda f: not support_popup(f))
    if not closed:
        return _cancel(dev, f, "点了「決定」弹窗没关", skip)
    return True


def apply_support(dev, controls: dict, target: str, attr: str | None = None, saved: dict | None = None) -> bool:
    """支援卡「選択」列表里只留 target 的类型。筛好、弹窗已关返回 True；没筛（类型不明、入口不对、弹窗没出来、
    选项认不出而点了キャンセル）返回 False，列表保持原样交回调用方；弹窗状态不明抛 SearchFilterError。
    dev：formation_writer.Device（shoot / click / swipe / sleep）；controls：列表读数里的按钮位置（support_screens.LIST_CONTROLS）。
    saved：游戏会记住这个筛选（12-13 Mac 实机：キャンセル退出、回主页再进还在），真改了勾选、且 saved 还是空的时，
    把改之前的「タイプ」组 {类型: 勾没勾} 写进去，调用方写完编成后用 restore_support 改回。"""
    kind = support_type(target, attr)
    if kind is None:
        return skip_support(target, "类型不明（主数据 / 方案都查不到）")
    opened = _open_options(dev, controls, lambda why: skip_support(target, why))
    if opened is None:
        return False
    f, options = opened
    before = {k: checked for k, (checked, _) in options.items()}
    want = {k: k == kind for k in TYPES}
    if not _set_types(dev, f, options, want, lambda why: skip_support(target, why), f"只留 {kind}"):
        return False
    if saved is not None and not saved and before != want:
        saved.update(before)
    logger.info("找支援卡 %s：已按类型 %s 筛选", target, kind)
    return True


def restore_support(dev, controls: dict, before: dict) -> bool:
    """把「選択」列表的「タイプ」组改回 before（apply_support 写进 saved 的）。改回、弹窗已关 True；
    没改回（入口不对、弹窗没出来、选项认不出而点了キャンセル）记一笔返回 False；弹窗状态不明抛 SearchFilterError。"""
    want = {k: bool(before.get(k)) for k in TYPES}
    opened = _open_options(dev, controls, skip_restore)
    if opened is None:
        return False
    f, options = opened
    if not _set_types(dev, f, options, want, skip_restore, "改回筛之前"):
        return False
    logger.info("支援卡类型筛选已改回筛之前：%s", ", ".join(k for k, v in want.items() if v) or "不筛")
    return True
