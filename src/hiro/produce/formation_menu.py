"""在编成菜单（アイドル → プロデュース編成）里按开局编成方案写回忆 / 支援卡，写完回读核对。

开局第 3 步的回忆选择页只露出约 3 行、底下一行被「プラン適正」和排序栏压住，排序也和菜单不一样，按库存行号找不准
（协调 11-17 初采样第 3 次：第 12 行之后对不上）。所以写回忆统一在菜单里做，开局第 2 / 3 步只核对（协调 11-17 定）。
支援卡也照这一套做一份。

流程：主页 → アイドル → プロデュース編成 →（模式不对）プロデュース切替 → 选模式 → 決定 → 切到「サポート編成 / メモリー編成」页签
→ 左右箭头翻到方案的编成号 → 和方案不一致的格子逐个点开、选、決定（formation_writer 的 fix_support / fix_memory，
回忆按库存行号用 memory_picker.iter_rows 精确数行）→ 回读整页核对。

只点这些：アイドル、プロデュース編成、プロデュース切替、模式横幅、切替框的決定 / キャンセル、两个页签、左右箭头、编成格、
选择页里的格子 / 決定 / キャンセル，以及改编成名（rename：编成名旁的铅笔 → 改名框 → 输入框 → 決定 / キャンセル，11-28 用户要）。
コピー / リセット / おまかせ 一律不碰。任何一步对不上就停（FormationWriteError；改名对不上只キャンセル、不停）。
所有设备操作可注入（shoot / click / swipe / sleep / ocr），离线测试用假设备。
"""

from __future__ import annotations

import contextlib
import logging
import re
import time
from collections.abc import Callable

from hiro.produce import download_wait as dw
from hiro.produce.formation_writer import Device, FormationWriteError, fix_memory, fix_plan, fix_support
from hiro.runtime.loop import TakeoverInterrupted
from hiro.runtime.nav import TOWER_BACK
from hiro.state.unlocks import LOCKED, OPEN, UNKNOWN, FeatureLocked
from hiro.vision.textnorm import contains, same  # OCR 容错匹配（用户 11-21）

import cv2
import numpy as np

logger = logging.getLogger(__name__)

MODES = ("hajime", "nia", "hif")
MODE_NAMES = {"hajime": "初", "nia": "N.I.A", "hif": "H.I.F"}
# 切替框里的三条横幅（720x1280，协调 11-17 实机帧 79_switch）：初 / N.I.A / H.I.F 从上到下
MODE_BANNERS = {"hajime": (360, 410), "nia": (360, 600), "hif": (360, 796)}
BANNER_HALF = 85  # 横幅上下各这么高（横幅约 160 像素高，12-03 实机帧）：锁住的说明字「…で解放」在横幅里
ARROWS = {"prev": (40, 635), "next": (680, 635)}  # 编成号左右箭头（同 support_screens.ARROWS["formation"]）
TAB_NAMES = {"support": "サポート編成（支援卡）", "memory": "メモリー編成（回忆）"}  # 报错里给人看的页签名
IDOL_TAB = (236, 1130)  # 主页底栏「アイドル」（OCR 找不到时用）
# 回忆页：下面 4 张插图（点开进选择页，左上、右上、左下、右下）；上面一排 4 个技能卡大图标（回读用，顺序同格子 01–04）
MEMORY_TILES = ((197, 730), (522, 730), (197, 861), (522, 861))
MEMORY_ICON_X, MEMORY_ICON_Y, MEMORY_ICON_SIZE = (75, 222, 370, 518), 345, 130
MEMORY_EMPTY_STD = 20.0  # 「未設定」空格的灰度标准差很小（同 memory_icons.EMPTY_STD）
MENU_MARGIN = 6.0  # 大图标认卡：第一名领先这么多也算认出（82 号帧 至高のエンターメ+ 分数 22.8 刚过线、领先 9.9）
MENU_SCORE_MAX = 30.0
SET_MAX_TAPS = 20
SET_NUMBER_LEFT = 70  # 「/20」左边裁多宽去补读编号（两位数「20」约 40 像素宽）
WAIT_TRIES, WAIT_GAP = 12, 0.5
HOME_TRIES = 6  # 开始时认主页 / 编成页：每次隔 1 秒，最多约 6 秒（过场）
FORCED_TITLE_MAX = 2  # N311：一次 open() 最多为日付変更 / データ更新 回标题几次
TO_TITLE_WORD, TO_TITLE_Y_MIN = "タイトルへ", 900  # 强制回标题框的按钮在下半屏
ARROW_RETRIES = 2  # 翻编号的箭头点了没反应时再点几次
SET_REREADS = 4  # 点一下箭头读到的号不是 ±1 时再读几帧


# ---------------------------------------------------------------- 读页面
def _texts(img, ocr) -> list[tuple[str, tuple]]:
    return [(t.replace(" ", ""), tuple(b)) for t, _c, b in ocr(img)]


def _find(texts, word: str, *, y_min: int = 0, y_max: int = 1280):
    return next(
        (b for t, b in texts if contains(t, word) and y_min <= b[1] <= y_max), None
    )  # 容错：「メモリー綿成」也认（11-21）


def _is_submenu_item(t: str) -> bool:
    """子菜单里的「プロデュース編成」（整个框就是这几个字，容错：11-21 DMM 读成「プロデュース綿成」）。"""
    return same(t, "プロデュース編成")


RETAP_AFTER = 3  # 点了以后这么多轮画面还没到下一步就补点
RETAP_MAX = 3


def _is_panel(t: str) -> bool:
    """面板按钮「プロデュース編成・スキルカード」。"""
    return contains(t, "プロデュース") and contains(t, "スキルカード")


def _center(b) -> tuple[int, int]:
    return (b[0] + b[2]) // 2, (b[1] + b[3]) // 2


def read_mode(texts) -> str | None:
    """左上角的模式标签：「定期公演『初』」/「Hatsuboshi IDOL FESTIVAL」/ N.I.A（「NEXT IDOL AUDITION」等）。"""
    for t, b in texts:
        if b[1] > 90 or b[0] > 320:
            continue
        u = t.upper().replace(" ", "")
        # 「Hatsuboshi IDOL FESTIVAL」OCR 会拆成几段 / 读走样（N133：Windows 读成「模式 None」）：认任一段
        if any(k in u for k in ("FESTIVAL", "FESTIV", "H.I.F", "HIF", "HATSUBOSHI")):
            return "hif"
        if "AUDITION" in u or "N.I.A" in u or "NIA" in u:
            return "nia"
        if "初" in t:
            return "hajime"
    return None


def _orange_ratio(img, b) -> float:
    x1, y1, x2, y2 = (int(v) for v in b)
    hsv = cv2.cvtColor(img[y1:y2, x1:x2], cv2.COLOR_BGR2HSV)
    return (
        float(((hsv[..., 0] >= 5) & (hsv[..., 0] <= 25) & (hsv[..., 1] >= 120) & (hsv[..., 2] >= 180)).mean())
        if hsv.size
        else 0.0
    )


# 编成页底部一排 20 个小圆点，当前编成号那个是橙色（12-05 实机帧量的：第 1 个中心 x≈81、第 20 个 x≈637）
DOTS_Y, DOTS_X0, DOTS_STEP, DOTS_N = (1035, 1062), 81, (637 - 81) / 19, 20


def _dot_number(img) -> int | None:
    """按底部圆点里橙色那个的位置读编成号（N217：RapidOCR 稳定把「7/20」读成「1/20」，圆点不靠 OCR）。
    认不出（没有橙点 / 橙点不在某个圆点上 / 圆点不够 20 个，比如被弹窗盖住）返回 None。"""
    if img is None or not hasattr(img, "shape") or img.shape[0] < DOTS_Y[1]:
        return None
    band = img[DOTS_Y[0] : DOTS_Y[1], 60:670]
    hsv = cv2.cvtColor(band, cv2.COLOR_BGR2HSV)
    orange = (hsv[..., 0] >= 5) & (hsv[..., 0] <= 25) & (hsv[..., 1] >= 120) & (hsv[..., 2] >= 180)
    cols = [x + 60 for x in range(orange.shape[1]) if orange[:, x].any()]
    if not cols or cols[-1] - cols[0] > 16:  # 没有橙点，或者橙色一大片（不是一个圆点）
        return None
    grey = (hsv[..., 1] >= 20) & (hsv[..., 2] >= 120) & ~orange
    dots, last = 0, -9
    for x in range(grey.shape[1]):
        if grey[:, x].any():
            if x - last > 2:
                dots += 1
            last = x
    if dots < DOTS_N - 3:  # 其余圆点要基本都在（灰点 19 个，容读漏几个）
        return None
    pos = (sum(cols) / len(cols) - DOTS_X0) / DOTS_STEP
    n = round(pos) + 1
    return n if 1 <= n <= DOTS_N and abs(pos - round(pos)) < 0.3 else None


DOT_POLLS, DOT_GAP = 16, 0.1  # 点箭头后看圆点：最多看几帧、每帧隔多久（连拍 12-09：圆点 70–350 ms 就跳到新号）
DOT_HOLD = 0.5  # 到号后圆点要稳住这么久才认（防晚到的第二次翻号；原来 OCR 等号变 + 读稳约 1.3 s 以上）
MENU_BAND = (1060, 1130)  # 编成页底部「サポート編成 / メモリー編成」页签那条带（翻号时不变）
MENU_BAND_DIFF = 8.0  # 两帧这条带平均像素差不超过这个算同一页


def _same_menu_page(a, b) -> bool:
    """两帧像同一个编成页：底部页签那条带几乎一样。不是图片（离线假截图）时不判，算一样（只靠圆点）。"""
    if not (hasattr(a, "shape") and hasattr(b, "shape")) or a.shape != b.shape or a.shape[0] < MENU_BAND[1]:
        return True
    y1, y2 = MENU_BAND
    return float(np.abs(a[y1:y2].astype(np.int16) - b[y1:y2].astype(np.int16)).mean()) <= MENU_BAND_DIFF


def _set_number(img, texts) -> int | None:
    """左侧「N/20」的 N。整帧 OCR 有时只读出「/20」、把编号漏掉（11-20 Windows MuMu：编成 9 读成「/20」，翻号停在 8 → 9），
    这时把「/20」左边连同它裁下来再读一次（ocr_boxes 按 2 倍读；不先手动放大：screen_texts 自己还会再放大 1.5 倍，
    RapidOCR 对放大倍数敏感，4 倍以上会多读出杂字，review #11）。
    N217（12-05）：先按底部圆点读（_dot_number），读不出再用 OCR；两边不一致时信圆点、记一条日志。"""
    dot = _dot_number(img)
    ocr = _ocr_set_number(img, texts)
    if dot is not None:
        if ocr is not None and ocr != dot:
            logger.info("编成号：OCR 读「%s」，底部圆点是 %d，按圆点", ocr, dot)
        return dot
    return ocr


def _ocr_set_number(img, texts) -> int | None:
    """左侧「N/20」的 N（整帧 OCR；只读到「/20」时裁图重读）。"""
    for t, b in texts:
        if b[0] < 250 and 900 <= b[1] <= 1000 and (m := re.search(r"(\d+)/20$", t)):
            return int(m.group(1))
    slash = next((b for t, b in texts if b[0] < 250 and 900 <= b[1] <= 1000 and t.replace(" ", "") == "/20"), None)
    if slash is None or img is None:
        return None
    x1, y1, x2, y2 = (int(v) for v in slash)
    crop = img[max(0, y1 - 15) : y2 + 15, max(0, x1 - SET_NUMBER_LEFT) : x2 + 10]
    from hiro.vision.ocr import ocr_boxes

    for t, _c, _b in ocr_boxes(crop, scale=2):
        if m := re.search(r"(\d+)/20$", t.replace(" ", "")):
            n = int(m.group(1))
            return n if 1 <= n <= 20 else None
    return None


def read_menu(img, texts) -> dict | None:
    """プロデュース編成 页 → {mode, tab: support|memory|None, number, buttons{switch, support_tab, memory_tab}}；不是这一页时 None。
    认页：底部两个页签 + 左侧「N/20」+「おまかせ」都在（选择页 / 切替框盖住时不算）。当前页签按文字橙色比例判。"""
    sup, mem = _find(texts, "サポート編成", y_min=1040), _find(texts, "メモリー編成", y_min=1040)
    num = _set_number(img, texts)
    if sup is None or mem is None or num is None or _find(texts, "おまかせ", y_min=900, y_max=1000) is None:
        return None
    if _find(texts, "決定", y_min=1100) is not None:
        return None  # 切替框 / 选择页盖在上面
    rs, rm = _orange_ratio(img, sup), _orange_ratio(img, mem)
    tab = "support" if rs > rm and rs > 0.05 else "memory" if rm > rs and rm > 0.05 else None
    switch = _find(texts, "プロデュース切替", y_max=90)
    return {"mode": read_mode(texts), "tab": tab, "number": num,
            "buttons": {"switch": _center(switch) if switch else None, "support_tab": _center(sup), "memory_tab": _center(mem)}}  # fmt: skip


def read_memory_icons(img) -> list[dict]:
    """回忆页上排 4 个技能卡大图标 → memory_icons.read_icon 的读数（加 slot、empty）。第一名领先 MENU_MARGIN 以上、分数不超过
    MENU_SCORE_MAX 也算认出（大图标比第 3 步的小图标清楚，退路认卡法的分数线按小图标定的，偏严）。"""
    from hiro.vision import memory_icons

    out = []
    for i, x in enumerate(MEMORY_ICON_X):
        y, s = MEMORY_ICON_Y, MEMORY_ICON_SIZE
        icon = img[y : y + s, x : x + s]
        if float(cv2.cvtColor(icon, cv2.COLOR_BGR2GRAY).std()) < MEMORY_EMPTY_STD:
            out.append({"slot": i, "card": None, "known": False, "empty": True})
            continue
        r = memory_icons.read_icon(icon)
        if (
            not r["known"]
            and r["card"]
            and r["margin"] is not None
            and r["margin"] >= MENU_MARGIN
            and r["score"] <= MENU_SCORE_MAX
        ):
            r["known"] = True
        if not r["known"] and r["card"] and slot_title_matches(img, i, r["card"]):
            # N158（12-02 Mac）：图标右上角压着「4」角标，最像的是对的卡但分数不够认出线。读格子上方印的卡名跟主数据对上就算认出
            logger.info("回忆第 %d 格：图标认不准（最像 %s），上方卡名对上，算认出", i + 1, r["card"])
            r = dict(r, known=True, by_title=True)
        out.append(dict(r, slot=i))
    return out


# 回忆页每格大图标上方印的卡名（两行，y 约 300–345）：横向按图标左缘往左 20、往右 150 裁
TITLE_Y = (290, 345)


def slot_title_matches(img, slot: int, key: str) -> bool:
    """回忆页第 slot 格上方印的卡名（OCR，两行拼起来、去「+」和空白）是不是卡键 key 的卡名（主数据 ProduceCard，任一强化档）。"""
    from hiro.state.catalog import catalog
    from hiro.vision.ocr import ocr

    if img is None or getattr(img, "ndim", 0) < 2 or slot >= len(MEMORY_ICON_X):
        return False
    try:
        names = {_plain(r["name"]) for r in catalog().rows("ProduceCard") if str(r.get("id", "")).endswith(key)}
    except Exception:  # noqa: BLE001  主数据读不了：不放行
        return False
    x = MEMORY_ICON_X[slot]
    crop = img[TITLE_Y[0] : TITLE_Y[1], max(0, x - 20) : x + 150]
    try:
        title = _plain("".join(t for t, _ in ocr(crop)))
    except Exception as e:  # noqa: BLE001  兜底的 OCR 出错：当这一格认不出，别让整个读数抛出去（扫描库存靠它切回原编成，CodeRabbit #309）
        logger.warning("回忆第 %d 格读卡名出错，当认不出：%s", slot + 1, e)
        return False
    return bool(title) and title in names


def _plain(s: str) -> str:
    """卡名比对用：NFKC 规整后去掉「+」和空白。SIMD 把「+」读成上标「⁺」（12-02 Mac 实机），NFKC 会把它变回「+」；
    Windows 的 OCR 把单独一行的「+」读成汉字「十」（N168：12-03 ['アイドル宣言', '十']），末尾的「十」也当「+」去掉
    （主数据里没有以「十」结尾的卡名；卡名中间的「十」不动）。"""
    import unicodedata

    return re.sub(r"十+$", "", re.sub(r"[+\s]", "", unicodedata.normalize("NFKC", s)))


def header_name(texts) -> str | None:
    """编成页顶上橙条里的编成名（「メモリー編成 9」「Hiro HIF Da」）；读不到 None。"""
    cands = [(t, b) for t, b in texts if NAME_Y[0] <= (b[1] + b[3]) / 2 <= NAME_Y[1] and 120 <= (b[0] + b[2]) / 2 <= 560
             and not re.fullmatch(r"[+\d.%]+", t)]  # fmt: skip
    if not cands:
        return None
    cands.sort(key=lambda tb: tb[1][0])
    return " ".join(t for t, _ in cands)


# ---------------------------------------------------------------- 改编成名
NAME_Y = (95, 160)  # 编成名那一行（720x1280：y≈125）
NAME_PENCIL = (590, 125)  # 编成名右边的铅笔（支援卡 / 回忆页同一处，11-28 DMM 截图）
NAME_FIELD = (360, 972)  # 改名框的输入框（读不到「N/14」计数时用）
FIELD_ABOVE_COUNTER = 47  # 输入框在「N/14」计数上方这么多
# 输入框里的字从 x≈196 起，14 个字也到不了 x≈470；框右端的铅笔图标在 x≈505–535，OCR 会把它读成「CI」之类
# （11-29 DMM：打进去的「Mao HIF Vo」读成「MaoHIFVo CI」，判成打错没保存）。左边起点在这之后的框不算打进去的字
FIELD_TEXT_RIGHT = 495
NAME_MAX = 14


def _dialog_open(texts) -> bool:
    return (
        _find(texts, "名変更") is not None
        and _find(texts, "キャンセル") is not None
        and _find(texts, "決定") is not None
    )


def _counter(texts):
    return next(((t, b) for t, b in texts if re.fullmatch(r"\d{1,2}/14", t)), None)


def rename(dev: Device, name: str, ours: tuple[str, ...] = ()) -> str:
    """把当前编成页的编成名改成 name（只能英文、数字、空格）。返回 "renamed" / "same"，没改成时返回原因（中文）：
    改名框打不开、打进去的字读回来不对时点キャンセル，不保存。不抛错（卡已经写好了，名字没改成不算失败）：
    中途出错也先关掉改名框、回到编成页（11-28 review：原来没找到「決定」/ 等编成页超时会让整个写编成停下）。
    若设备层抛出 InputFrozenError（输入结果不明已冻结），必须直接透传停机，不得吞掉或再点キャンセル。"""
    from hiro.devices.gaku_autotools import InputFrozenError

    try:
        return _rename(dev, name, ours)
    except (TakeoverInterrupted, InputFrozenError):
        raise
    except Exception as e:  # noqa: BLE001  改名是顺带的
        logger.warning("改编成名出错：%r", e)
        with contextlib.suppress(Exception):
            _close_rename_dialog(dev)
        return f"改名出错（{e}），编成名没改"


def _close_rename_dialog(dev: Device) -> None:
    """改名框还开着就点キャンセル（只点キャンセル，不点決定），等回到编成页。
    认改名框只要标题「名変更」和「キャンセル」：「決定」没读到也要能关（CodeRabbit #213）。"""
    texts = _texts(dev.shoot(), dev.ocr)
    if _find(texts, "名変更") is not None and (cancel := _find(texts, "キャンセル", y_min=1000)) is not None:
        dev.click(*_center(cancel))
        with contextlib.suppress(FormationWriteError):
            Menu(dev).wait_menu(why="改名框关掉")


def _rename(dev: Device, name: str, ours: tuple[str, ...] = ()) -> str:
    from hiro.brain.formation_names import check_name, overwritable, same_name, typed_matches

    if (why := check_name(name)) is not None:
        return why
    if dev.type_text is None or dev.backspace is None:
        return "这个设备还不能打字，编成名没改"
    menu = Menu(dev)
    img, texts, m = menu.look()
    if m is None:
        return "不在编成页，编成名没改"
    current = header_name(texts)
    if same_name(current, name):
        return "same"
    if current is None:
        return "没读到编成位现在的名字，怕冲掉你起的名字，编成名没改"
    if not overwritable(current, ours):
        return f"编成位已经有你起的名字「{current}」，不改"
    dev.click(*NAME_PENCIL)
    for _ in range(WAIT_TRIES):
        dev.sleep(WAIT_GAP)
        img = dev.shoot()
        texts = _texts(img, dev.ocr)
        if _dialog_open(texts):
            break
    else:
        dev.snap(img, "rename-no-dialog")
        _close_rename_dialog(dev)  # 框其实开了、只是「決定」没读到：先关掉，别留在编成页上（CodeRabbit #213）
        return "点了铅笔没弹出改名框，编成名没改"
    c = _counter(texts)
    field = (NAME_FIELD[0], int((c[1][1] + c[1][3]) / 2) - FIELD_ABOVE_COUNTER) if c else NAME_FIELD
    dev.click(*field)
    dev.sleep(0.6)
    dev.shoot()
    dev.backspace(NAME_MAX + 4)  # 原名点了会全选，保险起见删干净
    dev.sleep(0.3)
    dev.shoot()
    dev.type_text(name)
    dev.sleep(0.8)
    img = dev.shoot()
    texts = _texts(img, dev.ocr)
    c = _counter(texts)
    fy = int((c[1][1] + c[1][3]) / 2) - FIELD_ABOVE_COUNTER if c else NAME_FIELD[1]
    typed = " ".join(t for t, b in sorted(texts, key=lambda tb: tb[1][0])
                     if abs((b[1] + b[3]) / 2 - fy) < 25 and (b[0] + b[2]) / 2 >= 150 and b[0] < FIELD_TEXT_RIGHT)  # fmt: skip
    count_ok = c is not None and c[0] == f"{len(name)}/14"
    if not (count_ok and typed_matches(typed, name)):
        dev.snap(img, "rename-typed-wrong")
        _close_rename_dialog(dev)
        return f"打进去读到「{typed or '?'}」（{c[0] if c else '没读到字数'}），没保存"
    decide = _find(texts, "決定", y_min=1000)
    if decide is None:
        _close_rename_dialog(dev)
        return "改名框里没找到「決定」，编成名没改"
    dev.click(*_center(decide))
    img, _m = menu.wait_menu(why="改名后回到编成页")
    got = header_name(_texts(img, dev.ocr))
    if same_name(got, name):
        logger.info("编成名改成「%s」", name)
        return "renamed"
    dev.snap(img, "rename-after")
    return f"改完读到的编成名是「{got or '?'}」"


# ---------------------------------------------------------------- 导航
BACK_TRIES = 4  # 从别的画面退回首页 / 编成页最多点几次
BACK_WORDS = ("閉じる", "キャンセル", "戻る")  # 只点这些不改东西的按钮（按这个顺序找）
HOME_ICON = (85, 1211)  # 本战「開始確認」页左下角 ⌂（Common.ButtonHome 在实机帧上的中心）
START_CONFIRM_TRIES = 4  # 从本战开始确认页回首页（⌂ / ホーム移動確認 OK）最多点几次，另计、不占 BACK_TRIES
TOWER_TRIES = 4  # 从偶像之路结果页 / 名次页回首页（一覧に戻る → 层选择页左下 ⌂）最多点几次，另计
TOWER_LAYERS_WORD = "ステージ別ランキング"  # 偶像之路层选择页左下的按钮（底栏 ⌂ 是图标、OCR 读不到「ホーム」）


def _home_move_ok(texts) -> tuple[int, int] | None:
    """「ホーム移動確認」框（本战开始确认页点 ⌂ 后弹出）的 OK；读不到 OK 时点固定位置。不是这个框返回 None。
    OK 的找法同 runtime.finish（框里带「OK」、在下半屏）。"""
    from hiro.loop.resume_rules import HOME_MOVE_OK, is_home_move_confirm

    if not is_home_move_confirm([t for t, _ in texts]):
        return None
    ok = next((b for t, b in texts if "OK" in t.upper() and _center(b)[1] > 1000), None)
    return _center(ok) if ok is not None else HOME_MOVE_OK


def _tower_step(texts) -> tuple[int, int] | None:
    """N245（12-06 Windows 第 29 张 scan:formations）：上一局偶像之路停在「不合格」名次页（再挑戦 / 一覧に戻る），进编成菜单时
    只认 閉じる / キャンセル / 戻る / 底栏「ホーム」，退不回来。同 runtime.nav.goto_home：结果页 / 名次页点底部「一覧に戻る」回层选择页，
    层选择页点左下 ⌂（HOME_ICON，模板 Common.ButtonToolbarHome 在实机帧上也是这里）。绝不点「再挑戦」「挑戦する」。"""
    back = _find(texts, TOWER_BACK, y_min=1000)
    if back is not None:
        return _center(back)
    if _find(texts, TOWER_LAYERS_WORD, y_min=1000) is not None:
        return HOME_ICON
    return None


def forced_title_on(texts) -> bool:
    """画面上是日付変更 / データ更新 这类强制回标题的框（标题 + 下半屏的「タイトルへ」）。texts 是 _texts 的 [(字, 框)]。
    「タイトルへ」按钮在弹框下半部（实机 y≈1159）：首页公告里恰好提到「データ更新」不算（#551 review）。
    编成菜单入口（Menu._forced_title，N311）和回忆扫描中途（memory_scan，N74）共用。"""
    from hiro.loop.date_change import forced_title_dialog

    return (
        forced_title_dialog(t for t, _ in texts)
        and _find(texts, TO_TITLE_WORD, y_min=TO_TITLE_Y_MIN, y_max=100_000) is not None
    )


def _is_finals_start(texts) -> bool:
    """N282（12-08 DMM 3c27）：H.I.F 选拔打完游戏停在本战「開始確認」页，左下 ⌂ 是图标、OCR 读不到「ホーム」，原来退不回来。
    按页头「開始確認」+「選択中の選抜試験メモリー」认（按钮「H.I.F本戦へ」橙底白字常读不出，不靠它）。"""
    return _find(texts, "開始確認", y_max=120) is not None and _find(texts, "選抜試験メモリー") is not None


def _back_button(texts):
    """画面上能安全退回的按钮：閉じる / キャンセル / 戻る（整个框就是这几个字），没有就用底栏的ホーム。永远不返回「決定」。"""
    for word in BACK_WORDS:
        b = next((b for t, b in texts if same(t, word)), None)
        if b is not None:
            return b
    return _find(texts, "ホーム", y_min=1050)


class ModeLocked(FeatureLocked, FormationWriteError):
    """要切的模式这个账号还没解锁（切替框横幅上有「…で解放」）。是 FormationWriteError：原来接这类错的地方照旧接得住。"""


def read_switch_dialog(texts) -> dict | None:
    """切替框里每个模式开没开放：横幅范围内有「解放」字样 = locked（hint 是那行原文），没有 = open；不是切替框返回 None。
    只在还没点横幅时读：点了锁住的横幅会弹同样文字的提示，正好落在上一条横幅上（12-03 实机帧 35-tap-hif）。"""
    if _find(texts, "決定", y_min=1100) is None or _find(texts, "キャンセル", y_min=1100) is None:
        return None
    out = {}
    for mode, (_, y) in MODE_BANNERS.items():
        lines = [t.replace(" ", "") for t, b in texts if "解放" in t and abs((b[1] + b[3]) // 2 - y) <= BANNER_HALF]
        out[mode] = {"state": LOCKED, "hint": lines[0]} if lines else {"state": OPEN, "hint": None}
    return out


class Menu:
    """编成菜单的导航。dev：formation_writer.Device（要带 ocr：img → [(text, conf, (x1, y1, x2, y2))]）。"""

    def __init__(self, dev: Device):
        if dev.ocr is None:
            raise ValueError("Menu 需要 dev.ocr")
        self.dev = dev
        self.last_texts: list = []
        self._confirmed = None  # ensure_set 刚确认的 (读数, 那一帧的字)：下一次翻号前用底部圆点核对还在这号就不再读稳
        # 点箭头后按底部圆点快速确认到号（_dots_reached）：只给只读扫描（formation_survey）打开；写编成照旧 OCR 等号变 + 读稳
        # （复核 12-09：写错号会覆盖玩家的编成）
        self.fast_steps = False

    def look(self):
        img = self.dev.shoot()
        self._last_img = img  # ensure_set 缓存确认时存下这一帧底部页签那条带（_same_menu_page）
        texts = _texts(img, self.dev.ocr)
        if dw.is_loading(t for t, _ in texts):
            # N288（12-08 MuMu 新装）：第一次进菜单游戏还要下资源，整屏「データダウンロード中」；原来几秒后就「游戏不在首页」
            holder: dict = {}

            def read(im):
                holder["texts"] = _texts(im, self.dev.ocr)
                return [t for t, _ in holder["texts"]]

            if getattr(self, "_dl_budget", None) is None:
                self._dl_budget = dw.Budget()  # 这个菜单对象里所有等下载共用额度（#504 review）
            img, _ = dw.wait_out(self.dev.shoot, read, self.dev.sleep, img, [t for t, _ in texts], self._dl_budget)
            texts = holder.get("texts", texts)
        self.last_texts = texts  # 最近一帧的字（读编成位时顺带取编成名，不用再截一张）
        return img, texts, read_menu(img, texts)

    def wait_menu(self, ok: Callable[[dict], bool] = lambda m: True, why: str = "编成菜单"):
        texts: list = []
        for _ in range(WAIT_TRIES):
            img, texts, m = self.look()
            if m is not None and ok(m):
                return img, m
            self.dev.sleep(WAIT_GAP)
        self.dev.snap(img, f"menu-wait-fail-{why}")
        # #479：失败帧以前没存下来，查不清是 OCR 读空了还是画面换了。日志里留最后一帧读到的字（初星助手的事件里看得到）
        logger.info(
            "等不到%s：最后一帧 OCR %d 段：%s", why, len(texts), "、".join(t for t, _ in texts[:15]) or "（空）"
        )
        raise FormationWriteError(f"等不到{why}")

    def _forced_title(self, texts) -> bool:
        """画面上是日付変更 / データ更新 这类强制回标题的框时，走回首页那一层的恢复（nav.recover_forced_title：タイトルへ →
        TAP TO START → 登录奖励 → 首页），恢复了返回 True；不是这个框返回 False；恢复不了抛 FormationWriteError 说清原因。
        N311（12-10 MuMu 一键全收集 0462）：扫完偶像卡游戏推「データ更新」，扫支援卡进菜单时不认，6 秒后「游戏不在首页」。
        一次 open() 最多恢复 FORCED_TITLE_MAX 次，免得反复回标题打转。"""
        from hiro.produce.formation_writer import FormationWriteError
        from hiro.runtime import nav

        if not forced_title_on(texts):
            return False
        n = getattr(self, "_forced_titles", 0)
        if n >= FORCED_TITLE_MAX:
            raise FormationWriteError("游戏反复要求回标题（日付変更 / データ更新）：请在游戏里回到首页后再试")
        self._forced_titles = n + 1
        logger.warning("编成菜单：游戏弹了强制回标题的框（日付変更 / データ更新），回标题再进首页后接着开菜单")
        if not nav.recover_forced_title(self.dev.shoot, self.dev.click):
            raise FormationWriteError(
                "游戏弹了「日付変更 / データ更新」要回标题，回标题后没能回到首页（可能要下载数据或データ連携）：请在游戏里回到首页再试"
            )
        return True

    def open(self) -> dict:
        """停在 プロデュース編成 页就直接用；在主页就点 アイドル →「プロデュース編成・スキルカード」→ 子菜单「プロデュース編成」；
        别的页面停下。11-17 Mac 第一次实机：面板上的「プロデュース編成・スキルカード」(243,832) 也含「プロデュース編成」，
        原来点了它就去等编成页，没点弹出的子菜单里的「プロデュース編成」(198,579)。"""
        self._confirmed = None
        self._forced_titles = 0  # 每次 open() 重新计（#551 review：同一个菜单对象会反复 open）

        def at_home(texts) -> bool:
            return bool(_find(texts, "ホーム", y_min=1050) and _find(texts, "コンテスト", y_min=1050))

        # 上一个任务刚点了回主页、画面还在过场时只看一眼就停（11-25 DMM：扫完偶像卡紧接着写编成）：先等几秒
        img, texts, m = self.look()
        backs = start_taps = tower_taps = 0
        while backs < BACK_TRIES and start_taps < START_CONFIRM_TRIES:
            # N311：日付変更 / データ更新 框，回标题再进首页后接着开菜单。排在认编成页前面：
            # 框盖在编成页上时底下的字还读得到（#551 review）
            if self._forced_title(texts):
                img, texts, m = self.look()
                continue
            if m is not None:
                return m
            if (_find(texts, "ホーム", y_min=1050) and _find(texts, "コンテスト", y_min=1050)) or _find(
                texts, "プロデュース編成"
            ) is not None:
                break
            # N282：本战开始确认页点了 ⌂ 弹「ホーム移動確認」→ OK（只是回首页，本战之后仍可从「プロデュース > 本戦」开）。
            # 先认它：框里也有「閉じる」，交给下面的 _back_button 会关掉框、回到開始確認页打转。不占 BACK_TRIES，点完多等一会儿（DMM 回首页慢）
            if (ok := _home_move_ok(texts)) is not None:
                logger.info("编成菜单：ホーム移動確認，点 OK %s 回首页", ok)
                self.dev.click(*ok)
                start_taps += 1
                self.dev.sleep(WAIT_GAP * 4)
                img, texts, m = self.look()
                continue
            # G0b（11-26）：停在选择列表、弹窗这类画面时，先点不改东西的按钮退回来，不让玩家自己去点；永远不点「決定」。
            # 排在开始确认页前面：开始确认页上叠着「詳細」等弹窗时，背后的页头还读得到，要先关弹窗
            back = _back_button(texts)
            if back is not None:
                self.dev.click(*_center(back))
                backs += 1
                self.dev.sleep(WAIT_GAP)
                img, texts, m = self.look()
                continue
            if _is_finals_start(texts):
                logger.info("编成菜单：游戏停在本战开始确认页，点左下 ⌂ %s 回首页（不点「本戦へ」）", HOME_ICON)
                self.dev.click(*HOME_ICON)
                start_taps += 1
                self.dev.sleep(WAIT_GAP * 2)
                img, texts, m = self.look()
                continue
            if tower_taps < TOWER_TRIES and (xy := _tower_step(texts)) is not None:
                logger.info("编成菜单：游戏停在偶像之路的页面，点 %s 回首页（不点「再挑戦」）", xy)
                self.dev.click(*xy)
                tower_taps += 1
                self.dev.sleep(WAIT_GAP * 2)
                img, texts, m = self.look()
                continue
            break
        if m is not None:
            return m
        for i in range(HOME_TRIES):
            if i:
                img, texts, m = self.look()
            if self._forced_title(texts):  # N311：过场后才弹出来的也认
                img, texts, m = self.look()
            if m is not None and not self._forced_title(texts):
                return m
            if at_home(texts) or _find(texts, "プロデュース編成") is not None:
                break
            # CodeRabbit #494：点了 ⌂ 后截到过场空帧，上面的循环就退出了；确认框晚一拍出来时在这里点 OK（认不出的画面照旧不点）
            if start_taps < START_CONFIRM_TRIES and (ok := _home_move_ok(texts)) is not None:
                logger.info("编成菜单：ホーム移動確認（过场后才弹出），点 OK %s 回首页", ok)
                self.dev.click(*ok)
                start_taps += 1
            # 点了「一覧に戻る」后截到过场空帧、层选择页晚一拍才出来：在这里点它左下的 ⌂
            elif tower_taps < TOWER_TRIES and (xy := _tower_step(texts)) is not None:
                logger.info("编成菜单：偶像之路的页面（过场后才出来），点 %s 回首页", xy)
                self.dev.click(*xy)
                tower_taps += 1
            if i < HOME_TRIES - 1:
                self.dev.sleep(WAIT_GAP * 2)
        if not at_home(texts) and _find(texts, "プロデュース編成") is None:
            self.dev.snap(img, "menu-not-home")
            raise FormationWriteError("游戏不在首页，也没能自己退回首页：请先回到首页再试")
        # 点了几次：点了几轮画面没变就补点，最多 RETAP_MAX 次（11-24 DMM 机器负载高时第一下没生效）
        tapped_idol = tapped_panel = 0
        idol_wait = panel_wait = 0
        for _ in range(WAIT_TRIES * 2):
            if (m := read_menu(img, texts)) is not None:
                return m
            item = next((b for t, b in texts if _is_submenu_item(t)), None)  # 子菜单里的那一项（只有这几个字）
            panel = next((b for t, b in texts if _is_panel(t)), None)  # 面板按钮「…・スキルカード」
            if item is not None:
                self.dev.click(*_center(item))
                return self.wait_menu(why="プロデュース編成页")[1]
            if panel is not None and (not tapped_panel or (panel_wait >= RETAP_AFTER and tapped_panel < RETAP_MAX)):
                menu_nav = getattr(self.dev, "menu_navigator", None)
                if menu_nav is not None:
                    from hiro.devices.unity_menu import MENU_MIGRATION_RULES

                    menu_nav.click_rule(MENU_MIGRATION_RULES["formation.open"])
                    return self.wait_menu(why="プロデュース編成页")[1]
                self.dev.click(*_center(panel))  # 打开子菜单
                tapped_panel, panel_wait = tapped_panel + 1, 0
            elif panel is None and (not tapped_idol or (idol_wait >= RETAP_AFTER and tapped_idol < RETAP_MAX)):
                menu_nav = getattr(self.dev, "menu_navigator", None)
                if menu_nav is not None:
                    from hiro.devices.unity_menu import MENU_MIGRATION_RULES

                    menu_nav.click_rule(MENU_MIGRATION_RULES["home.nav.idol"])
                else:
                    idol = _find(texts, "アイドル", y_min=1050)
                    self.dev.click(*(_center(idol) if idol else IDOL_TAB))
                tapped_idol, idol_wait = tapped_idol + 1, 0
            else:
                panel_wait += panel is not None
                idol_wait += panel is None
            self.dev.sleep(WAIT_GAP)
            img, texts, m = self.look()
        self.dev.snap(img, "menu-no-produce-formation")
        raise FormationWriteError("点了アイドル，没进到「プロデュース編成」（面板按钮 / 子菜单都没认出）")

    def ensure_mode(self, mode: str) -> dict:
        """模式不对就 プロデュース切替 → 点横幅 → 決定，回到菜单后模式标签必须变成 mode。"""
        if mode not in MODES:
            raise ValueError(f"mode 要是 {MODES} 之一")
        self._confirmed = None  # 每个模式各记各的编成号
        _, m = self.wait_menu(why="プロデュース編成页")
        if m["mode"] == mode:
            return m
        if m["buttons"]["switch"] is None:
            raise FormationWriteError("没找到「プロデュース切替」")
        logger.info("编成菜单：模式 %s → %s", MODE_NAMES.get(m["mode"], m["mode"]), MODE_NAMES[mode])
        texts = self._open_switch(m)
        state = (read_switch_dialog(texts) or {}).get(mode) or {}
        if state.get("state") == LOCKED:  # 低等级账号（12-03）：横幅带锁，点了也选不上，切不过去只会等超时
            self._cancel_switch(texts)
            logger.info("编成菜单：%s 还没解锁（%s），不切", MODE_NAMES[mode], state.get("hint"))
            raise ModeLocked(f"modes.{mode}", state.get("hint"))
        decide = _find(texts, "決定", y_min=1100)
        self.dev.click(*MODE_BANNERS[mode])
        self.dev.sleep(0.8)
        self.dev.click(*_center(decide))
        got = self.wait_menu(lambda x: x["mode"] == mode, why=f"模式切到{MODE_NAMES[mode]}")[1]
        from hiro.state import unlocks

        unlocks.record(f"modes.{mode}", OPEN)  # 切成功就是开放的：档案误记 locked 时在这里改回来
        return got

    def _open_switch(self, m: dict) -> list:
        """点「プロデュース切替」，等切替框（「決定」「キャンセル」）出来，返回框里的字；出不来存帧报错。"""
        self.dev.click(*m["buttons"]["switch"])
        img, tapped, waited = None, 1, 0
        for _ in range(WAIT_TRIES * 2):
            self.dev.sleep(WAIT_GAP)
            img = self.dev.shoot()
            texts = _texts(img, self.dev.ocr)
            if _find(texts, "決定", y_min=1100) is not None and _find(texts, "キャンセル", y_min=1100) is not None:
                return texts
            # N133（12-01 Windows 十王星南）：点了「プロデュース切替」框没出来、页面还是编成菜单——第一下没生效（DMM 负载高时常见，
            # 同 open() 的补点）。还在菜单页就补点，最多 RETAP_MAX 次；原来等 6 秒就报错，重试一次就好了
            waited += 1
            again = read_menu(img, texts)
            if (
                again is not None
                and again["buttons"]["switch"] is not None
                and waited >= RETAP_AFTER
                and tapped < RETAP_MAX
            ):
                logger.info("编成菜单：点了プロデュース切替 %d 次切替框没出来，补点", tapped)
                self.dev.click(*again["buttons"]["switch"])
                tapped, waited = tapped + 1, 0
        self.dev.snap(img, "switch-dialog-missing")  # 原来不存帧：报错说的 calib 目录是空的
        raise FormationWriteError(f"点了プロデュース切替 {tapped} 次，没看到切替框")

    def close_leftover_dialog(self) -> None:
        """切模式出错后切替框可能还开着（认不出 / 等超时，#371 CodeRabbit）：底部看得到「決定」就点「キャンセル」关掉（只点キャンセル）。"""
        texts = _texts(self.dev.shoot(), self.dev.ocr)
        if _find(texts, "決定", y_min=1100) is not None:
            self._cancel_switch(texts)

    def _cancel_switch(self, texts) -> None:
        """切替框点「キャンセル」退回菜单（不点決定）。"""
        cancel = _find(texts, "キャンセル", y_min=1100)
        self.dev.click(*(_center(cancel) if cancel is not None else (218, 1161)))
        self.wait_menu(why="关掉切替框回到编成菜单")

    def read_unlocks(self) -> dict:
        """打开切替框看三个模式开没开放，看完点「キャンセル」（不点決定）。设计 4.1 / 8.1-6：
        没有切替按钮 = 只有当前模式开放；框出不来 = 全记 unknown（不算出错）。"""
        _, m = self.wait_menu(why="プロデュース編成页")
        unknown = {k: {"state": UNKNOWN, "hint": None} for k in MODES}
        if m["buttons"]["switch"] is None:
            return {**unknown, **({m["mode"]: {"state": OPEN, "hint": None}} if m.get("mode") in MODES else {})}
        try:
            texts = self._open_switch(m)
        except FormationWriteError as e:
            logger.info("开放情况：%s，先全当不知道", e)
            return unknown
        got = read_switch_dialog(texts) or unknown
        self._cancel_switch(texts)
        logger.info("开放情况：%s", "、".join(f"{MODE_NAMES[k]} {v['state']}" for k, v in got.items()))
        return got

    def ensure_tab(self, tab: str) -> dict:
        self._confirmed = None  # 每个页签各记各的编成号
        _, m = self.wait_menu(why="プロデュース編成页")
        if m["tab"] == tab:
            return m
        name = TAB_NAMES.get(tab, tab)
        for attempt in range(ARROW_RETRIES + 1):
            # DMM 后台点击偶尔丢一下（同翻编成号）：页签没切过去就再点（N52，G3 第 4 轮 11-26 Windows：只点一次，14 秒就停）
            menu_nav = getattr(self.dev, "menu_navigator", None)
            rule_id = f"formation.tab.{tab}"
            if menu_nav is not None:
                from hiro.devices.unity_menu import MENU_MIGRATION_RULES

                if rule_id in MENU_MIGRATION_RULES:
                    menu_nav.click_rule(MENU_MIGRATION_RULES[rule_id])
                else:
                    self.dev.click(*m["buttons"][f"{tab}_tab"])
            else:
                self.dev.click(*m["buttons"][f"{tab}_tab"])
            try:
                return self.wait_menu(lambda x: x["tab"] == tab, why=f"「{name}」页签")[1]
            except FormationWriteError:
                if attempt == ARROW_RETRIES:
                    raise FormationWriteError(
                        f"点了 {ARROW_RETRIES + 1} 次「{name}」页签都没切过去（游戏没反应或画面认不出）"
                    ) from None
        raise AssertionError("unreachable")

    def ensure_set(self, number: int) -> dict:
        """左右箭头翻到编成号 number（每点一下都核对编号变了，不靠首尾循环）。
        编号按两次一样的读数算（_stable_number）；未读稳或点一下编号不是 ±1 时不停下，按读数接着翻，
        但这样到的号要「往旁边翻一下再翻回来」核对一次才算（11-29 审查：只凭一帧 OCR，17 读成 18 会写进玩家的 17 号）。"""
        if not 1 <= number <= 20:
            raise ValueError("编成号要在 1–20")
        m, stable = self._cached_number() or self._stable_number()
        jumped = not stable
        for _ in range(SET_MAX_TAPS):
            cur = m["number"]
            if cur == number:
                if not jumped or self._bounce_ok(number):
                    self._confirmed = (m, self.last_texts, getattr(self, "_last_img", None))
                    return m
                raise FormationWriteError(
                    f"编成号读数不可信：翻到 {number} 号后往旁边翻一下再翻回来，读数对不上，停下不写"
                )
            step = 1 if number > cur else -1
            seen = getattr(self, "_last_img", None)
            self.dev.click(*ARROWS["next" if step > 0 else "prev"])
            if getattr(self, "fast_steps", False) and (got := self._dots_reached(cur + step, seen)) is not None:
                m, stable = got, True  # 圆点到号且稳住、同一页、认页对上（12-09 提速：每步 OCR ≥3 → 1）
                continue
            for attempt in range(ARROW_RETRIES + 1):
                if attempt:  # 第一下已经点过：照旧先等号变，等不到才再点（复核 12-09：别比原来更早补点）
                    self.dev.click(*ARROWS["next" if step > 0 else "prev"])
                # DMM 后台点击偶尔丢一下（11-21：12→18 都翻了，18 这一下没反应）：编号没变就再点，最多 ARROW_RETRIES 次
                try:
                    self.wait_menu(lambda x, cur=cur: x["number"] != cur, why=f"编成号从 {cur} 变")
                    break
                except FormationWriteError:
                    if attempt == ARROW_RETRIES:
                        raise
                    if self._stable_number()[0]["number"] != cur:
                        break
            m, stable = self._stable_number()
            if not stable or m["number"] != cur + step:
                logger.warning(
                    "点了一下箭头，编成号应该是 %d，读到 %s（%s）：按读数接着翻，到了再核对",
                    cur + step,
                    m["number"],
                    "稳态" if stable else "未读稳",
                )
                jumped = True
        raise FormationWriteError(f"点了 {SET_MAX_TAPS} 次箭头还没到编成 {number}")

    def _dots_reached(self, want: int, seen) -> dict | None:
        """点箭头后等底部圆点（像素）到 want 并稳住 DOT_HOLD 秒（连续每帧都是 want、底部页签带和点之前像同一页），
        再做一次 OCR 认页（read_menu 读数也是 want），认完再看一眼圆点还是 want：返回那次读数。
        稳住窗口防「一下点击被算成两次、第二次晚一会儿才生效」（复核 12-09：只看两帧约 0.2 s 会把 18 当到了、实际停在 19）。
        圆点读不出 / 没到 / 没稳住 / 认页对不上：返回 None，调用方照旧 OCR 等号变 + 读稳（读号本来就优先信圆点）。"""
        held = 0.0
        for _ in range(DOT_POLLS):
            self.dev.sleep(DOT_GAP)
            img = self.dev.shoot()
            if _dot_number(img) == want and (seen is None or _same_menu_page(seen, img)):
                if held >= DOT_HOLD:
                    _, _, m = self.look()
                    if m is None or m["number"] != want or _dot_number(self.dev.shoot()) != want:
                        return None
                    return m
                held += DOT_GAP
            else:
                held = 0.0
        return None

    def _cached_number(self) -> tuple[dict, bool] | None:
        """上一次 ensure_set 刚确认的号（之后没切模式 / 页签），底部圆点（像素，约 1 ms）读出来还是这一号就直接用，
        省掉开头连读两次整屏 OCR + 0.5 s（12-09 探索：每号 5 次 OCR 里这 2 次是重复确认）。圆点读不出（被弹窗盖住）
        或对不上（中间被翻过）：返回 None，照旧读稳。用一次就清掉，确认成功后 ensure_set 再记。"""
        cached, self._confirmed = getattr(self, "_confirmed", None), None
        if cached is None:
            return None
        m, texts, seen = cached
        img = self.dev.shoot()
        # 圆点号对得上，还要像同一页（底部页签那条带）：复核 12-09，914 张夹具里有 2 张非编成页圆点也读成了 15
        if _dot_number(img) != m["number"] or not _same_menu_page(seen, img):
            return None
        self.last_texts = texts
        return m, True

    def _stable_number(self) -> tuple[dict, bool]:
        """编成号连续两次读到一样才算稳（隔 WAIT_GAP）；SET_REREADS 次内读不稳时返回 (最后一帧, False)。"""
        _, m = self.wait_menu(why="プロデュース編成页")
        for _ in range(SET_REREADS):
            self.dev.sleep(WAIT_GAP)
            _, again = self.wait_menu(why="プロデュース編成页")
            if again["number"] == m["number"]:
                return again, True
            m = again
        return m, False

    def _bounce_ok(self, number: int) -> bool:
        """往旁边翻一下（稳态读到的应是 number ∓ 1），再翻回来（稳态读到的应是 number）：两次都稳态且对上才信 number。"""
        away, back = ("prev", "next") if number > 1 else ("next", "prev")
        side = number - 1 if away == "prev" else number + 1
        self.dev.click(*ARROWS[away])
        with contextlib.suppress(FormationWriteError):
            self.wait_menu(lambda x: x["number"] != number, why=f"编成号从 {number} 变")
        m_side, ok1 = self._stable_number()
        if not ok1 or m_side["number"] != side:
            return False
        self.dev.click(*ARROWS[back])
        with contextlib.suppress(FormationWriteError):
            self.wait_menu(lambda x: x["number"] != side, why=f"编成号从 {side} 变")
        m_back, ok2 = self._stable_number()
        return ok2 and m_back["number"] == number


# ---------------------------------------------------------------- 写入 + 回读
def _settle_icons(dev: Device, tries: int = 12, *, read_icons=None):
    """回忆大图标读数稳定才算（翻编号 / 決定 后有动画）：认出了卡的连续两次一样；一份都没认出的要多读几次
    （formation_writer.settle_reads，11-29 审查：两帧都认不出也算稳定，4 份回忆全部重写）。"""
    from hiro.produce.formation_writer import settle_reads

    read = read_memory_icons if read_icons is None else read_icons
    return settle_reads(lambda: read(dev.shoot()),
                        lambda reads: [r.get("card") if r.get("known") else None for r in reads],
                        tries=tries, gap=WAIT_GAP, sleep=dev.sleep) or []  # fmt: skip


def _confirm_by_title(dev: Device, plan: dict, reads: list[dict]) -> list[dict]:
    """写完回读：图标认不准、又不是空格的格子，拿格子上方印的卡名对方案要写的卡（slot_title_matches，精确比对卡名），
    对上了就算那张卡（N279 / CodeRabbit #450：卡面库缺图时 verify_slot 已按卡名放行，最后回读还按图标认会照样停机）。
    图标明确认成别的卡、空格不动。"""
    from hiro.vision.memory_icons import card_key

    keys = {card_key(c["card_id"]) for c in (plan.get("memory") or {}).get("chosen") or [] if c.get("card_id")}
    want = sorted(k for k in keys if k)
    pending = [i for i, r in enumerate(reads) if not r.get("known") and not r.get("empty")]
    if not want or not pending:
        return reads
    img = dev.shoot()
    out = list(reads)
    for i in pending:
        if (hit := next((k for k in want if slot_title_matches(img, i, k)), None)) is not None:
            out[i] = {**reads[i], "card": hit, "known": True, "by_title": True}
            logger.info("回忆第 %d 格写完回读：图标认不准，上方卡名是 %s，算写对", i + 1, hit)
    return out


def memory_diff(plan: dict, reads: list[dict]) -> list[tuple[int, str]]:
    """方案的回忆卡 vs 菜单上排大图标 → 要改的 [(格子, 卡键)]（formation_writer.fix_plan）。"""
    from hiro.vision.memory_icons import card_key

    want = [card_key(c["card_id"]) for c in (plan.get("memory") or {}).get("chosen") or [] if c.get("card_id")]
    current = [r["card"] if r.get("known") else None for r in reads]
    return fix_plan(current, want)


NOT_BLANK = "这个编成位已经有卡、又不是初星助手写的：没有覆盖，请换一个空着的编成位，或者告诉初星助手可以覆盖哪一号"


def _filled(kind: str, read) -> bool:
    """这一页有没有卡：和编成位调查（hiro.produce.formation_survey，自动准备挑空位用的就是它的 filled）同一个口径——
    支援卡认出了卡或读得到等级（认不出的卡也有等级）、回忆认出了卡或不是空格（#134 review：支援卡格没有 empty 字段）。"""
    from hiro.produce.formation_survey import memory_row, support_row

    return (support_row(read) if kind == "support" else memory_row(read))[0] > 0


def _cards(kind: str, read) -> list | None:
    """这一页每格是什么卡（回忆：认出的卡 ID / 空格 None；支援卡：卡 ID）；读不到返回 None。"""
    if read is None:
        return None
    if kind == "memory":
        return [r.get("card") if r.get("known") else ("?" if not r.get("empty") else None) for r in read]
    return [s.get("support_card_id") for s in read.get("slots") or []]


def _undo_if_unchanged(undo, before, read_after) -> None:
    """写编成中途失败：回读这一页和动手前一样（一格都没改成），就撤掉动手前记的「初星助手写过」（N63 review）。
    回读不了或已经变了：保留记录（写了一半的，重试时要能接着覆盖）。"""
    if undo is None:
        return
    try:
        after = read_after()
    except Exception as e:  # noqa: BLE001
        logger.warning("写编成失败后回读这一页没成功，保留「初星助手写过」的记录：%s", e)
        return
    if after is not None and after == before:
        undo()


def write_memory(
    dev: Device, plan: dict, make_picker, *, dry_run: bool = False, blank_only: bool = False, on_write=None
) -> list[dict]:
    """当前停在方案编成号的回忆页：和方案不一致的格子逐个改（fix_memory，格子用 MEMORY_TILES，认卡用上排大图标），
    写完整页回读，四格都要是方案的卡。dry_run 只报差异。blank_only：要改的时候这一页必须全空，否则停下不写（#134 review）。
    on_write()：真要动这一页之前调一次（记「这个编成号初星助手写过」，N63：写到一半停下，重试时别把自己写的当成玩家的）。"""
    reads = _confirm_by_title(dev, plan, _settle_icons(dev))  # 重开时已写对、卡面缺图的格子也认（不再选一次）
    moves = memory_diff(plan, reads)
    logger.info("回忆页现状 %s；要改 %s", [r.get("card") if r.get("known") else None for r in reads], moves)
    if blank_only and moves and not dry_run and _filled("memory", reads):
        raise FormationWriteError(f"回忆{NOT_BLANK}")
    if dry_run or not moves:
        done = []
    else:
        undo = on_write() if on_write is not None else None
        before = _cards("memory", reads)
        try:
            done = fix_memory(
                dev, plan, read_icons=lambda img: read_memory_icons(img), make_picker=make_picker, slots=MEMORY_TILES
            )
        except Exception:  # 写编成和设筛选（MemoryFilterError）的错都算：判断完照样往上抛
            _undo_if_unchanged(undo, before, lambda: _cards("memory", _settle_icons(dev)))
            raise
    if not dry_run:
        left = memory_diff(plan, _confirm_by_title(dev, plan, _settle_icons(dev)))
        if left:
            raise FormationWriteError(f"回忆写完回读还差 {left}")
        try:  # 只是核对、写日志：OCR / 截图出异常不能让已经回读通过的写编成算失败（#492 review）
            check_memory_totals(dev, plan)
        except Exception as e:  # noqa: BLE001
            logger.warning("回忆写完回读：参数合计核对出错，只核了卡：%s", e)
    return done if not dry_run else [{"slot": s, "to": k, "dry_run": True} for s, k in moves]


STAT_COLS = (("Vo", 165), ("Da", 310), ("Vi", 453), ("hp", 595))  # 编成页上排参数合计各列中心 x（720x1280）
STAT_VALUE_ROWS = (200, 246)  # 「+40」那一行
STAT_HALF_W = 55


def read_param_totals(img, texts) -> dict | None:
    """回忆 / 支援卡编成页上排的参数合计「ボーカル +40 / ダンス +15 / ビジュアル +35 / 体力 +0」→ {Vo, Da, Vi, hp}；读不全 None。
    整帧 OCR 常把数字读歪（RapidOCR：「+ス5」「ł0」，标签「ポーカル」），每列裁下来按 2 倍、3 倍各读一次，取第一个干净的「+N」。
    先要认得出标签那一行（ダンス、体力）才读。"""
    if (
        img is None
        or _find(texts, "ダンス", y_min=165, y_max=210) is None
        or _find(texts, "体力", y_min=165, y_max=210) is None
    ):
        return None
    from hiro.vision.ocr import ocr_boxes

    out = {}
    for key, cx in STAT_COLS:
        crop = img[STAT_VALUE_ROWS[0] : STAT_VALUE_ROWS[1], cx - STAT_HALF_W : cx + STAT_HALF_W]
        val = None
        for scale in (2, 3):
            hit = next(
                (t for t, _c, _b in ocr_boxes(crop, scale=scale) if re.fullmatch(r"[+＋]\d+", t.replace(" ", ""))), None
            )
            if hit is not None:
                val = int(re.sub(r"\D", "", hit))
                break
        if val is None:
            return None
        out[key] = val
    return out


def check_memory_totals(dev: Device, plan: dict) -> bool | None:
    """回忆写完后按属性再核一次（#471 后续，rc.3 C 第二轮）：回读只按卡 ID 认图标，同卡多份时确认不了放进去的是方案那一份。
    导入的方案（locate=content）每份带自己的属性：页面上排的参数合计应该等于方案四份之和。对上 True；对不上 False（只警告、
    不停下：「合计 = 四份之和」还没在实机上核过）；方案里没有每份自己的属性（扫描的属性带其余几格的偏移）或读不出合计 None，日志写明只核了卡。"""
    chosen = (plan.get("memory") or {}).get("chosen") or []
    stats: list[dict] = [
        c["stats"] for c in chosen if c.get("locate") == "content" and isinstance(c.get("stats"), dict)
    ]
    if len(chosen) != len(MEMORY_TILES) or len(stats) != len(chosen):
        logger.info("回忆写完回读：只核了卡（方案里没有每份回忆自己的属性，同卡多份时分不出放的是哪一份）")
        return None
    want = {k: sum(int(s.get(k) or 0) for s in stats) for k, _ in STAT_COLS}
    img = dev.shoot()
    got = read_param_totals(img, _texts(img, dev.ocr)) if dev.ocr is not None else None
    if got is None:
        logger.info("回忆写完回读：读不出参数合计，只核了卡")
        return None
    if got == want:
        logger.info("回忆写完回读：参数合计 %s 和方案四份之和对上（同卡多份也是方案那几份）", got)
        return True
    dev.snap(img, "memory-totals-mismatch")
    logger.warning(
        "回忆写完回读：参数合计对不上（页面 %s，方案四份之和 %s）：同卡多份时可能放成了另一份，请到游戏里看一下",
        got,
        want,
    )
    return False


def support_diff(plan: dict, page: dict) -> list[tuple[int, str]]:
    want = [o["support_card_id"] for o in (plan.get("support") or {}).get("own") or []]
    return fix_plan([s.get("support_card_id") for s in page["slots"]], want)


def write_support(
    dev: Device,
    plan: dict,
    *,
    read_formation,
    read_list,
    dry_run: bool = False,
    blank_only: bool = False,
    on_write=None,
) -> list[dict]:
    """当前停在方案编成号的支援卡页：fix_support（view=formation），写完回读 5 格都要是方案的卡（租借格不在菜单里）。
    blank_only、on_write 同 write_memory。"""
    from hiro.produce.formation_writer import _settled_step2

    page = _settled_step2(dev, read_formation, view="formation")
    if page is None:
        raise FormationWriteError("不在支援卡编成页")
    moves = support_diff(plan, page)
    logger.info("支援卡页现状 %s；要改 %s", [s.get("support_card_id") for s in page["slots"]], moves)
    if blank_only and moves and not dry_run and _filled("support", page):
        raise FormationWriteError(f"支援卡{NOT_BLANK}")
    if dry_run:
        return [{"slot": s, "to": k, "dry_run": True} for s, k in moves]
    done = []
    if moves:
        undo = on_write() if on_write is not None else None
        before = _cards("support", page)
        try:
            done = fix_support(dev, plan, read_formation=read_formation, read_list=read_list, view="formation")
        except Exception:  # 写编成和设筛选（MemoryFilterError）的错都算：判断完照样往上抛
            _undo_if_unchanged(
                undo, before, lambda: _cards("support", _settled_step2(dev, read_formation, view="formation"))
            )
            raise
    page = _settled_step2(dev, read_formation, view="formation")
    left = support_diff(plan, page) if page is not None else ["读不到"]
    if left:
        raise FormationWriteError(f"支援卡写完回读还差 {left}")
    return done


def run(dev: Device, plan: dict, mode: str, *, what: tuple[str, ...] = ("support", "memory"), make_picker=None,
        read_formation=None, read_list=None, dry_run: bool = False, blank_only: tuple[str, ...] = (),
        on_write=None, name: str | None = None, ours=None) -> dict:  # fmt: skip
    """进菜单、切模式，按 what 写支援卡 / 回忆（编成号用方案的 support.set / memory.set）。返回 {support: [...], memory: [...]}。
    blank_only：这几样只在编成位全空时才写（开局前自动准备：编成号是从之前的读数里挑的空位，写之前再看一眼，玩家后来填了就不覆盖）。
    on_write(kind, 编成号)：真要改某一样之前调（N63）。ours(kind, 编成号) → 登记里程序给这个号起过的名字（改名时认得是自己起的）。"""
    menu = Menu(dev)
    menu.open()
    menu.ensure_mode(mode)
    out = {}
    for kind in what:
        number = (plan.get(kind) or {}).get("set")
        if not number:
            raise FormationWriteError(f"方案里没有 {kind}.set（编成号）")
        menu.ensure_tab(kind)
        menu.ensure_set(int(number))
        hook = (lambda k=kind, n=int(number): on_write(k, n)) if on_write is not None else None
        if kind == "memory":
            out[kind] = write_memory(
                dev, plan, make_picker, dry_run=dry_run, blank_only=kind in blank_only, on_write=hook
            )
        else:
            out[kind] = write_support(dev, plan, read_formation=read_formation, read_list=read_list, dry_run=dry_run,
                                      blank_only=kind in blank_only, on_write=hook)  # fmt: skip
        logger.info("编成菜单：%s 编成 %s %s", kind, number, out[kind] or "不用改")
        if name and not dry_run:  # 卡写好、核对过了再改名；改名没成不算失败（out[<kind>_name] 写原因）
            out[f"{kind}_name"] = rename(dev, name, tuple(ours(kind, int(number))) if ours is not None else ())
            try:  # 读回来的名字只是给登记用的：读不成不影响已经写好的编成（CodeRabbit #213）
                _img, texts, _m = Menu(dev).look()
                out[f"{kind}_game_name"] = header_name(texts)
            except TakeoverInterrupted:
                raise
            except Exception as e:  # noqa: BLE001
                logger.warning("写完读编成名出错：%r", e)
                out[f"{kind}_game_name"] = None
    return out


__all__ = [
    "Menu",
    "header_name",
    "memory_diff",
    "read_memory_icons",
    "read_menu",
    "read_mode",
    "rename",
    "run",
    "support_diff",
    "write_memory",
    "write_support",
]


PICKER_TRIES = 4  # 点格子后最多看几次列表开没开（每次 1.5 秒，第一次和中途各点一次）


def open_picker(
    dev: Device,
    kind: str,
    *,
    ready: Callable[[object], bool],
    read_formation=None,
    use_set: Callable[[str | None], tuple[str, int] | None] | None = None,
) -> dict:
    """从首页（或编成菜单）进支援卡 / 回忆的选择列表，给库存扫描用（初星助手的「扫描」按钮）：进菜单 → 切到 kind 页 →
    点当前编成第 1 格。只点格子，不点「決定」；列表里由扫描自己读完点キャンセル。ready(截图) 判断列表开了没有。
    use_set(模式) 给了编成号时先翻到那个编成再点：回忆选择页顶栏 = 这份回忆 + 编成里其余 3 格（11-26 实机），
    从全空的编成进去读到的才是回忆本身的属性（设计 5.3）。返回 {mode, set: 进来时的编成号, used: 翻到的号或 None}，
    扫完由调用方切回 set。回忆页另带 empty：现场看 4 格都是空的（顶栏 = 回忆本身属性）。"""
    from hiro.produce.formation_writer import FormationWriteError, _settled_step2

    menu = Menu(dev)
    menu.open()
    m = menu.ensure_tab(kind)
    where = {"mode": m.get("mode"), "set": m.get("number"), "used": None, "used_mode": None}
    target = use_set(where["mode"]) if use_set else None
    if target is not None and tuple(target) != (where["mode"], where["set"]):
        t_mode, t_set = target
        try:
            if t_mode != where["mode"]:  # 当前模式没有空编成：切到有空编成的模式（扫完 back_to 切回）
                menu.ensure_mode(t_mode)
                menu.ensure_tab(kind)
            menu.ensure_set(t_set)
            where.update(used=t_set, used_mode=t_mode)
        except FormationWriteError as e:
            # 低等级账号设计 5.1：挑的空编成切不过去（模式没解锁 / 原因认不出）：不切了，从现在这个编成进（属性带偏移，ctx 会标出来）
            if isinstance(e, ModeLocked):
                from hiro.state import unlocks

                unlocks.record(e.feature, unlocks.LOCKED, e.hint)
            logger.info(
                "编成菜单：空编成 %s %s 号切不过去（%s），从当前编成进", MODE_NAMES.get(t_mode, t_mode), t_set, e
            )
            menu.close_leftover_dialog()
            now = menu.ensure_tab(kind)
            if (now.get("mode"), now.get("number")) != (
                where["mode"],
                where["set"],
            ):  # 切了一半：记下来，扫完 back_to 切回
                where.update(used=now.get("number"), used_mode=now.get("mode"))
    if kind == "memory":
        # 现场看 4 格是不是都空（终审 I4：快照可能过期）：都空时顶栏读到的才是回忆本身的属性
        # 只在调用方要进空编成（给了 use_set）时看：别的调用方用不上，也不该多截一张图
        # #478：读稳了再判（_settle_icons：全空要连续几帧一样）——刚翻过来卡面还在过场时整排看着是空的，
        # 现在还会去核对快照里不知道空不空的编成位，单帧误判成空会把带偏移的读数当成回忆本身的
        where["empty"] = use_set is not None and all(t.get("empty") for t in _settle_icons(dev) or [{}])
        slot = MEMORY_TILES[0]
    else:
        page = _settled_step2(dev, read_formation, view="formation")
        if page is None or not page.get("slots"):
            raise FormationWriteError("读不到支援卡编成页的格子")
        slot = tuple(page["slots"][0]["center"])
    for attempt in range(PICKER_TRIES):
        if attempt in (0, PICKER_TRIES // 2):
            dev.click(*slot)
        dev.sleep(1.5)
        if ready(dev.shoot()):
            logger.info("编成菜单：%s 选择列表已打开（点了第 1 格；编成 %s）", kind, where["used"] or where["set"])
            return where
    if where.get("used"):  # 为了空编成切过模式 / 编成号：打不开选择页就切回去再报错（#116 第二轮审查）
        try:
            back_to(dev, where)
        except Exception as e:  # noqa: BLE001
            logger.warning("选择页没打开，切回 %s 编成 %s 也失败：%s", where.get("mode"), where.get("set"), e)
    raise FormationWriteError(f"点{'回忆' if kind == 'memory' else '支援卡'}格没打开选择列表")


def back_to(dev: Device, where: dict) -> None:
    """扫完切回 open_picker 进来前的模式和编成号（选择页要已经关了，停在编成页）。"""
    menu = Menu(dev)
    if where.get("used_mode") and where.get("mode") and where["used_mode"] != where["mode"]:
        menu.ensure_mode(where["mode"])
    menu.ensure_tab("memory")
    menu.ensure_set(where["set"])


SNAP_MAX = 30  # tool_device 每个设备最多存几张排查帧（补读失败时每格存一张，别把任务目录写满）


def _calib_writer():
    """排查帧 → calib_root()/<时间>-编成菜单/NN-tag.jpg（初星助手的任务就是任务目录下的 calib/），第一次存时才建目录。
    #479：原来 tool_device 不接 calib，wait_menu 等失败时的 snap 什么都不写，编成补读失败离线查不了。"""
    from hiro.imgio import calib_root, imwrite

    folder = calib_root() / f"{time.strftime('%Y%m%d-%H%M%S')}-编成菜单"
    n = [0]

    def calib(img, tag: str) -> None:
        if n[0] >= SNAP_MAX:
            return
        n[0] += 1
        folder.mkdir(parents=True, exist_ok=True)
        # 用 imgio.imwrite：目录名带中文，cv2.imwrite 在 Windows 上会静默不写（同 tools/write_formation.py）
        imwrite(folder / f"{n[0]:02d}-{tag}.jpg", img, [cv2.IMWRITE_JPEG_QUALITY, 90])

    return calib


def tool_device(d) -> Device:
    """hiro.tool_device 的设备 → 编成菜单 / 写编成用的 Device（同 tools/write_formation.py）。"""
    from hiro.devices.active import sleep
    from hiro.produce.formation_writer import Device as WriterDevice
    from hiro.vision.ocr import screen_texts

    return WriterDevice(shoot=d.screenshot, click=d.tap, swipe=lambda x1, y1, x2, y2, dur=None, hold=None: d.swipe(x1, y1, x2, y2, duration=dur or 0.3, hold=hold or 0.0),
                        ocr=lambda img: [(t.text, 1.0, tuple(int(v) for v in t.rect)) for t in screen_texts(img)], sleep=sleep,
                        calib=_calib_writer(), type_text=getattr(d, "type_text", None), backspace=getattr(d, "backspace", None))  # fmt: skip
