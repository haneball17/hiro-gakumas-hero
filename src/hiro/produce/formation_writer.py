# 部分逻辑基于 KAA（kotones-auto-assistant，GPL-3.0）
"""把编成位改成方案（hiro.brain.formation_plan）：支援卡、回忆，就地修正对不上的格子。

两个用处：开局第 2 步支援卡（HIRO_FORMATION_AUTOFIX=1 才启用，在 KAA 切到方案的编成号之后、点「次へ」之前）；
编成菜单（hiro.produce.formation_menu，tools/write_formation.py）里写支援卡和回忆。开局第 3 步不再写回忆、只核对
（协调 11-17：第 3 步选择页只露约 3 行、排序和菜单不同，按库存行号找不准）。不碰方案编成号以外的编成位。

规则：
- 只改必须改的格子：已经在编成里的方案卡不动；先换「认出来但不在方案里」的格子，再用认不出的格子。
- 每一步都核对：列表里找到目标、点中后才按「決定」；回到第 2 / 3 步后重读，那一格必须变成目标。任何一步不对就
  キャンセル、抛 FormationWriteError（kaa_patches 转成 FormationMismatch，不开局）。
- 回忆按方案里记录的库存位置（cell = [行, 列]，扫描时的排序）滚过去，点开读详情、和库存记录比对（memory_picker.entry_key），
  库存记的位置往后 SHIFT_FWD 格、往前 SHIFT_BACK 格内找不到就放弃，不盲选。
所有设备操作（shoot / click / swipe / ocr / sleep）可注入，离线测试用假设备。
"""

from __future__ import annotations

import json
import logging
import re
from collections.abc import Callable
from dataclasses import dataclass, field  # noqa: F401

from hiro.devices.active import sleep as _sleep

logger = logging.getLogger(__name__)


class FormationWriteError(RuntimeError):
    """编成修正中途出错（找不到卡 / 页面不对 / 改完核对不过）：已尽量退回原页面，不开局。"""


# ------------------------------------------------------------------ 修正计划（纯函数）


def fix_plan(current: list[str | None], want: list[str]) -> list[tuple[int, str]]:
    """当前各格（卡键；None = 认不出 / 空）+ 方案要的卡 → [(格子序号, 要放的卡)]，改动最少。
    已在编成里的方案卡不动；缺的卡先放进「认出来但不在方案里」的格子，再放进认不出的格子。格子不够时报错。"""
    missing = [w for w in want if w not in current]
    if not missing:
        return []
    wrong = [i for i, c in enumerate(current) if c is not None and c not in want]
    unknown = [i for i, c in enumerate(current) if c is None]
    slots = wrong + unknown
    if len(slots) < len(missing):
        raise FormationWriteError(f"编成格子不够放方案的卡：缺 {missing}，可换的格子 {slots}")
    return list(zip(slots, missing))


# ------------------------------------------------------------------ 设备注入


@dataclass
class Device:
    shoot: Callable
    click: Callable
    swipe: Callable
    ocr: Callable | None = None
    sleep: Callable = _sleep
    calib: Callable | None = None  # calib(img, tag)：存帧（实机排查用）
    type_text: Callable | None = None  # 打字（编成改名用；设备不支持时 None，改名跳过）
    backspace: Callable | None = None  # backspace(n)：删 n 个字

    def snap(self, img, tag: str) -> None:
        if self.calib is not None and img is not None:
            try:  # noqa: SIM105
                self.calib(img, tag)
            except Exception:  # noqa: BLE001  存帧失败不影响流程
                pass


def _wait(dev: Device, read, ok, tries: int = 12, delay: float = 0.4):
    """反复截图直到 ok(read(img))，返回 (img, 读数)；超时返回 (img, None)。"""
    img = None
    for _ in range(tries):
        img = dev.shoot()
        r = read(img)
        if r is not None and ok(r):
            return img, r
        dev.sleep(delay)
    return img, None


# ------------------------------------------------------------------ 支援卡（第 2 步）

LIST_SWIPE = (360, 960, 360, 685)  # 选择列表上滑约 2 行（同 tools.support_inventory，实机扫描验证过）
LIST_SWIPE_DURATION, LIST_SETTLE = 1.0, 1.2
LIST_MAX_SCREENS = 12
LIST_TOP_SWIPES = 6


def _list_to_top(dev: Device, read_list) -> dict:
    img, r = _wait(dev, read_list, lambda r: True, tries=6, delay=0.5)  # 列表刚打开时可能还在过场，等几张再判
    if r is None:
        dev.snap(img, "support-list-not-open")
        raise FormationWriteError("没打开支援卡选择列表")
    for _ in range(3):  # 回到第 1 页
        if (r.get("page") or 1) <= 1:
            break
        dev.click(*r["controls"]["prev"])
        dev.sleep(1.5)
        r = read_list(dev.shoot()) or r
    for _ in range(LIST_TOP_SWIPES):
        dev.swipe(LIST_SWIPE[0], LIST_SWIPE[3], LIST_SWIPE[2], LIST_SWIPE[1], LIST_SWIPE_DURATION)
    dev.sleep(0.8)
    return read_list(dev.shoot()) or r


def find_support_tile(cards: list[dict], target: str) -> dict | None:
    """一屏列表读数里找目标卡（完整显示、不被盖住的那张）。"""
    return next(
        (c for c in cards if c.get("support_card_id") == target and not c.get("partial") and c.get("center")), None
    )


def pick_support(dev: Device, target: str, *, read_list) -> None:
    """在已打开的支援卡选择列表里找到 target、点中、按「決定」。找不到就キャンセル并报错。"""
    r = _list_to_top(dev, read_list)
    controls = r["controls"]
    pages = r.get("pages") or 1
    for page in range(1, pages + 1):
        seen_screens, last = 0, None
        while seen_screens < LIST_MAX_SCREENS:
            img = dev.shoot()
            r = read_list(img)
            if r is None:
                raise FormationWriteError("支援卡选择列表中途消失")
            tile = find_support_tile(r["cards"], target)
            if tile is not None:
                dev.click(*tile["center"])
                dev.sleep(0.8)
                img2 = dev.shoot()
                r2 = read_list(img2)
                if r2 is None:
                    # 游戏点卡就直接放进编成格、关了列表（11-23 Mac 初）：不点 cancel / 決定，交给写完后的回读核对
                    dev.snap(img2, f"support-picked-closed-{target}")
                    return
                hit = find_support_tile(r2.get("cards") or [], target)
                if hit is None or not hit.get("selected"):
                    dev.snap(img2, f"support-pick-unconfirmed-{target}")
                    dev.click(*controls["cancel"])
                    raise FormationWriteError(f"点了 {target} 但列表里没显示为选中")
                dev.snap(img2, f"support-picked-{target}")
                dev.click(*controls["decide"])
                dev.sleep(1.5)
                return
            ids = [c.get("support_card_id") for c in r["cards"]]
            if ids == last:
                break  # 到底
            last = ids
            dev.swipe(*LIST_SWIPE, LIST_SWIPE_DURATION)
            dev.sleep(LIST_SETTLE)
            seen_screens += 1
        if page < pages:
            dev.click(*controls["next"])
            dev.sleep(1.8)
    dev.click(*controls["cancel"])
    dev.sleep(1.0)
    raise FormationWriteError(f"支援卡选择列表里没找到 {target}（库存里没有，或认不出）")


SETTLE_READS, SETTLE_GAP_S = 12, 0.5
BLANK_SAME_READS = 3  # 一张都没认出时，要再连续读到这么多次一样才当真（约 2 秒）


def settle_reads(read, cards, *, tries: int, gap: float, sleep, blank_same: int = BLANK_SAME_READS):
    """反复 read()，直到读数稳定：认出了卡的，连续两次一样就算；一张都没认出的（卡片还在动画里，或者真的是空编成），
    要连续 blank_same + 1 次一样才算（11-29 审查：两帧都认不出也算「稳定」，于是 5 张支援卡、4 份回忆全部重写，写编成 13 分钟）。
    cards(读数) → 每格的卡（认不出 None）；读数是 None（页面不对）不算。读不到稳定结果时返回最后一次（可能是 None）。"""
    prev, same, got = None, 0, None
    for i in range(tries):
        got = read()
        cur = cards(got) if got is not None else None
        if cur is not None:
            same = same + 1 if cur == prev else 0
            if same >= (1 if any(cur) else blank_same):
                return got
        prev = cur
        if i + 1 < tries:
            sleep(gap)
    return got


def _settled_step2(dev: Device, read_formation, view: str = "step2"):
    """第 2 步 5 格读数稳定才算数（刚从别的编成号翻过来时卡片还在动画里，第 1 格常读成认不出，
    11-16 Mac 实机：于是去列表里找一张已经在编成里的卡，找不到就不开局）。读不到稳定结果时用最后一次。"""

    def read():
        page = read_formation(dev.shoot())
        return page if page is not None and page.get("view") == view else None

    return settle_reads(read, lambda p: [s.get("support_card_id") for s in p["slots"]], tries=SETTLE_READS,
                        gap=SETTLE_GAP_S, sleep=dev.sleep)  # fmt: skip


VERIFY_REREADS = 6  # 每格決定后核对不上时再读几次（每次隔 SETTLE_GAP_S）
SLOT_OPEN_TRIES = 3  # 点支援卡格没打开选择列表时再点几次（DMM 后台点击偶尔丢，11-21）
SLOT_OPEN_TRANSIT_WAITS = 3  # 点完画面既不是列表也不是编成页（过场）时，不再点、再等几轮（每轮 6 张 × 0.5 s）


def _open_support_list(dev: Device, center, read_formation, read_list, view: str) -> None:
    """点支援卡格打开选择列表。没打开、而且画面还是编成页（点击丢了）才再点；
    画面两样都认不出是还在过场（Mac 11-24 16:15：改完第 1 格点第 2 格时列表出来得慢，原来直接往下走、报没打开列表），
    不再点、接着等；等够了还认不出，交给 pick_support 再判（读不到列表会报错停下）。"""
    for attempt in range(SLOT_OPEN_TRIES):
        dev.click(*center)
        for _ in range(1 + SLOT_OPEN_TRANSIT_WAITS):
            img, r = _wait(dev, read_list, lambda r: True, tries=6, delay=0.5)
            if r is not None:
                return
            page = read_formation(img)
            if page is not None:
                break
            logger.info("点支援卡格后画面还在过场，再等一会儿")
        else:
            return
        if page.get("view") != view:
            return  # 不在编成页了：交给 pick_support 再判
        logger.info("点支援卡格没打开选择列表，再点一次（第 %d 次）", attempt + 2)


def fix_support(dev: Device, plan: dict, *, read_formation, read_list, view: str = "step2") -> list[dict]:
    """第 2 步：读 5 格，和方案不一致的格子逐个点开、选方案的卡、決定，再核对。返回改动记录。
    view：read_formation 的页面类型，开局第 2 步是 step2，编成菜单（hiro.produce.formation_menu）是 formation。"""
    want = [o["support_card_id"] for o in (plan.get("support") or {}).get("own") or []]
    if not want:
        return []
    page = _settled_step2(dev, read_formation, view)
    if page is None:
        raise FormationWriteError("不在第 2 步支援卡页面" if view == "step2" else "不在支援卡编成页")
    current = [s.get("support_card_id") for s in page["slots"]]
    moves = fix_plan(current, want)
    done = []
    for slot, target in moves:
        tile = page["slots"][slot]
        logger.info(
            "编成修正：支援卡第 %d 格 %s → %s",
            slot + 1,
            tile.get("name") or tile.get("support_card_id") or "认不出",
            target,
        )
        _open_support_list(dev, tile["center"], read_formation, read_list, view)
        pick_support(dev, target, read_list=read_list)
        img, page2 = _wait(dev, read_formation, lambda p: p.get("view") == view)
        if page2 is None:
            raise FormationWriteError("決定后没回到第 2 步" if view == "step2" else "決定后没回到支援卡编成页")
        got = page2["slots"][slot].get("support_card_id")
        for _ in range(VERIFY_REREADS if got != target else 0):
            # 決定后卡片还在动画里，这一格读成认不出 / 旧卡：多读几次再判（11-29 审查：一读就报「改完是 X」，编成只写了一半）
            dev.sleep(SETTLE_GAP_S)
            img = dev.shoot()
            again = read_formation(img)
            if again is not None and again.get("view") == view:
                page2, got = again, again["slots"][slot].get("support_card_id")
                if got == target:
                    break
        if got != target:
            dev.snap(img, f"support-verify-fail-{slot}")
            raise FormationWriteError(f"支援卡第 {slot + 1} 格改完是 {got}，不是 {target}")
        page = page2
        done.append({"slot": slot, "from": current[slot], "to": target})
    return done


# ------------------------------------------------------------------ 回忆（第 3 步）

# 第 3 步四格回忆的插图（点开进回忆选择页）：720x1280，顺序 左上、右上、左下、右下（11-04 实机帧；技能卡小图标在其右侧）
STEP3_SLOTS = ((152, 770), (478, 770), (152, 901), (478, 901))
SEARCH_ROWS = 8  # 目标行上下各找几行（库存行号可能偏：扫描漏行 / 重扫后列表变了，11-16 账号 2 偏了十几行）
ABILITY_SIMILAR = (
    0.85  # 能力文字（OCR 原文）相似度达到这个就算同一份；卡 / 强化 / 时机一致但能力不像的，整窗口找完没有更好的才用
)
PICKER_OPEN_TRIES = 8  # 点回忆格后最多看几次选择页开没开（每次 1.5 秒，中途再点一次）；N144（12-01 Mac）：第 4 格 6 秒还没开就判失败，实际随后开了
PICKER_DECIDE = (497, 1157)


def memory_key(e: dict) -> str:
    from hiro.produce.memory_picker import entry_key

    return entry_key(e)


def _core(key: str):
    """内容键里稳定的部分：卡、强化、时机。属性不比：选择页顶部显示的是「当前编成 + 这份回忆」的总加成，随编成变
    （11-16 账号 2：扫描时和开局时读到的属性对不上）；能力文字是 OCR 原文，常差一两个字，另外按相似度比。"""
    try:
        return json.loads(key)[:3]
    except (TypeError, ValueError):
        return None


def _abilities_text(key: str) -> str:
    try:
        ab = json.loads(key)[7] or []
    except (TypeError, ValueError, IndexError):
        return ""
    return "".join(a.get("text", "") if isinstance(a, dict) else str(a) for a in ab)


def _core_match(got, want) -> bool:
    """卡、强化一致；入手时机两边都读到了才比（11-20 MuMu：重读时时机横幅没读出来是 None，仕切り直し 在库存那一格、能力文字 100% 一样，
    却因为时机 None ≠ mid 两遍都没认，槽位写不进去）。卡没读出来不算。"""
    if got is None or want is None or got[0] is None or got[0] != want[0] or got[1] != want[1]:
        return False
    return got[2] is None or want[2] is None or got[2] == want[2]


def _core_exact(got, want) -> bool:
    """卡、强化、入手时机三项都读到且一致：能力文字对不上时只认这种（时机没读到又能力不像的可能是另一份同卡回忆，CodeRabbit #211）。"""
    return got is not None and want is not None and None not in got[:3] and list(got[:3]) == list(want[:3])


_DIGIT_FIX = str.maketrans({"O": "0", "o": "0", "〇": "0", "I": "1", "l": "1", "|": "1"})


def _numbers(text: str) -> list[str]:
    """能力文字里的数字（同一张卡的几份回忆，能力文字常常只差几个数字：「+20」「40%」「2.1%」）。
    先把 OCR 常见的读错纠回来（「+2O」→「+20」），只纠数字旁边的，不动别的字。"""
    fixed = re.sub(r"(?<=[\d+.])[OoI〇l|]|[OoI〇l|](?=[\d%.])", lambda m: m.group().translate(_DIGIT_FIX), text)
    return re.findall(r"\d+(?:\.\d+)?", fixed)


def _similar(a: str, b: str) -> float:
    from difflib import SequenceMatcher

    return 1.0 if a == b else SequenceMatcher(None, a, b).ratio()


SHIFT_FWD = 30  # 往后找几个位置：列表按入手新到旧排，每多一份新回忆旧的整体往后挪一格（H.I.F 一局约 2 份）
SHIFT_BACK = 6  # 往前找几个位置：回忆用掉 / 分解后往前挪
# N169（12-03 Windows 回忆第 2 格 7 分钟）：读到卡 / 强化 / 时机三项一致的之后，最多再读这么多格找能力文字也对得上的，
# 找不到就走 near / 兜底（原来往后 30、往前 6、同列上下 8 行读一圈约 50 格，最后还是选回同一格）。
# 往后的格子先读：新回忆让旧的往后挪，一般挪 1–3 格
CORE_EXTRA_READS = 8


def pick_memory(picker, target: dict, *, decide=PICKER_DECIDE, hint: dict | None = None) -> None:
    """在已打开的回忆选择页里按库存位置找到 target（cell = [行, 列]、key = entry_key），核对后「決定」。
    从顶往下按精确行号走（滑动不按像素估算，扫描库存时也是这样数的）。列表是 3 列、按入手新到旧排：扫描后每多一份新回忆，
    旧回忆按「行 × 3 + 列」的位置整体往后挪一格（换列、换行），所以按位置找，不按同一列找（11-28 review：原来只找同一列，
    挪了 1、2 格就找不到）。顺序：库存记的那一格 → hint 里上一格找到时的偏移 → 往后 SHIFT_FWD 格 → 往前 SHIFT_BACK 格 → 同一列上下 SEARCH_ROWS 行。
    内容键完全一样、或卡 / 强化 / 时机一致且能力文字相似（≥ ABILITY_SIMILAR）才选；都没有时，选读到过的第一份卡 / 强化 / 时机一致的。
    hint：同一次写编成里几格共用（{"d": 偏移}），第一格找到后后面几格直接去对的位置，一般各读一格。"""
    from hiro.produce.memory_picker import COL_X, cell_selected, iter_rows

    ncol = len(COL_X)
    row, col = target["cell"]
    pos = row * ncol + col
    if target.get("slice"):  # 分片库存（D15）：行号是这一片的筛选 + 入手排序下的，先套上同样的筛选
        from hiro.produce import memory_filter

        memory_filter.apply_slice(picker, target["slice"])
    want_core, want_ab = _core(target["key"]), _abilities_text(target["key"])
    tried = 0
    seen: set[int] = set()  # 读过的位置
    core_at: list[tuple[int, float]] = []  # 读到过的卡 / 强化 / 时机三项都读到且一致的位置和能力文字相似度（兜底用）
    near: list[tuple[int, float]] = []  # 数字不完全一样的候选（读错一位数字，或同卡的另一份）
    # 方案出的时候库存里这张卡只有这一份（formation.py 的 vs_same_card）：数字读得不一样也只能是 OCR 读错，当场选，不往后找
    siblings = str(target.get("vs_same_card") or "库存里只有这一份").startswith("同卡另一份")
    at = {"i": -1}  # walk 正在读的位置（strong 记 near 用）

    reached = {"max": -1}  # 列表实际走到的最大位置（数行对不上时 iter_rows 提前结束，走不到目标）
    budget: dict = {"left": None}  # N169：读到三项一致的之后还能读几格（None：还没读到 / 已解除）

    def walk(accept, want: list[int]) -> bool:
        """从顶往下按精确行号走（memory_picker.iter_rows），只点开 want 里这些位置的格子读详情（滑动只对齐、不读详情）。"""
        nonlocal tried
        want_set = {i for i in want if i >= 0 and i not in seen}
        if not want_set:
            return False
        last = max(want_set)
        for g, r in iter_rows(picker):
            reached["max"] = max(reached["max"], g * ncol + ncol - 1)
            if g * ncol > last:
                return False
            for cell in sorted(r, key=lambda c: c["col"]):
                i = g * ncol + cell["col"]
                if i not in want_set or i in seen:
                    continue
                if budget["left"] == 0:
                    return False
                if budget["left"] is not None:
                    budget["left"] -= 1
                changed, shot = picker.select_checked(cell)
                if not changed and cell.get("rect") and not cell_selected(shot, cell):
                    # 点击丢了（DMM 后台点击偶尔丢）：详情栏还是上一格 / 打开时默认选中的那份，读了会当成这一格（11-29 审查）。
                    # 马上再点一次（select_checked 不会去点已经选中的格子）；还没选中就跳过，留给后面的轮次再试
                    picker.sleep(0.5)
                    changed, shot = picker.select_checked(cell)
                    if not changed and not cell_selected(shot, cell):
                        logger.info("回忆选择页：点位置 %d 的格子两次都没选中，这一格先跳过", i)
                        continue
                seen.add(i)
                got = memory_key(picker.read_selected())
                tried += 1
                if _core_exact(_core(got), want_core):
                    core_at.append((i, _similar(_abilities_text(got), want_ab)))
                    if budget["left"] is None:
                        budget["left"] = CORE_EXTRA_READS
                at["i"] = i
                if accept(got):
                    picker.click(*decide)
                    picker.sleep(1.5)
                    if hint is not None:
                        hint["d"] = i - pos
                    if i != pos:
                        logger.info("回忆选择页：方案的回忆从库存记的位置 %d 挪到了 %d（偏移 %+d）", pos, i, i - pos)
                    return True
        return False

    unique = bool(target.get("core_unique"))

    def strong(key: str) -> bool:
        # 同一张卡的几份回忆，能力文字只差几个数字、相似度都在 0.95 以上：数字也要一个不差（11-29 审查：原来分不开，可能选成另一份）。
        # 数字不一样的记进 near：往后找完都没有数字一样的，再从 near 里挑最像的（OCR 读错一位数字时不用把后面几十格都读一遍）
        if key == target["key"]:
            return True
        if unique and _core_exact(_core(key), want_core):
            # N157（12-02 Windows 7 分钟）：库存里卡 / 强化 / 时机三项一致的只有这一份，能力文字 OCR 差几个字也是它，
            # 不再往前后逐格点开比（原来读了约 45 格，最后兜底又选回同一格）
            return True
        ab = _abilities_text(key)
        if not (_core_match(_core(key), want_core) and (sim := _similar(ab, want_ab)) >= ABILITY_SIMILAR):
            return False
        if _numbers(ab) == _numbers(want_ab) or not siblings:
            return True
        near.append((at["i"], sim))
        return False

    def take_near() -> bool:
        if not near:
            return False
        best = max(near, key=lambda t: t[1])[0]
        near.clear()
        seen.discard(best)
        ok = walk(lambda key: _core_match(_core(key), want_core) and _similar(_abilities_text(key), want_ab) >= ABILITY_SIMILAR,
                  [best])  # fmt: skip
        if ok:
            logger.warning("回忆选择页：没有能力数字完全一样的，选了能力文字最像的一份（位置 %d）", best)
        return ok

    # 每读一格详情约 20 秒（11-20 MuMu 从窗口顶读起一个槽位要 4 分钟以上）：先读最可能的格子
    d = (hint or {}).get("d")
    order = [[pos]] + ([[pos + d]] if d else [])
    order.append(list(range(pos + 1, pos + SHIFT_FWD + 1)))
    for w in order:
        if walk(strong, w):
            return
        if budget["left"] == 0:
            break  # N169：读到三项一致的之后往后读的格数用完，不再往后找
    budget["left"] = None  # 往前几格、near / 兜底再走回去选那一格，不算在上限里
    if walk(
        strong, list(range(pos - SHIFT_BACK, pos))
    ):  # 往前 SHIFT_BACK 格照读（回忆用掉 / 分解后往前挪，真正那份可能在前面）
        return
    # 最后同一列上下 SEARCH_ROWS 行（扫描漏行时整行偏，11-16 账号 2 偏了十几行）；N169：已经读到三项一致的就不是整行偏，不扫
    if not core_at and walk(strong, [(row + k) * ncol + col for k in range(-SEARCH_ROWS, SEARCH_ROWS + 1)]):
        return
    if take_near():
        return
    if core_at:  # 兜底：读到过的第一份卡 / 强化 / 时机一致的（再走过去选它）
        first = max(core_at, key=lambda t: t[1])[0]  # 能力文字最像的那份（原来是读到的第一份）
        seen.discard(first)
        if walk(lambda key: _core_exact(_core(key), want_core), [first]):
            logger.warning(
                "回忆选择页：位置 %d 附近没有能力文字也对得上的，选了卡 / 强化 / 时机一致、能力文字最像的一份（位置 %d）",
                pos,
                first,
            )
            return
    _cancel(picker)
    if reached["max"] < pos - SHIFT_BACK and getattr(picker, "iter_end", None) == "bottom":
        # 列表真到底了还没到库存记的那一行：回忆比扫描时少了（用掉 / 分解），库存过期（rc.6 发版前审查：原来也报「行号对不上」，重试没用）
        raise FormationWriteError(
            f"回忆选择列表只有 {reached['max'] // ncol + 1} 行，比库存记的第 {row} 行短，没写成：回忆可能比上次扫描时少了，"
            "请重扫回忆后再开局"
        )
    if reached["max"] < pos - SHIFT_BACK:
        # G3（11-26）：列表在第 5 行就数乱了，原来也报「库存可能过期，请重扫」（回忆 10 分钟前刚扫完）
        raise FormationWriteError(
            f"回忆选择列表往下翻到第 {reached['max'] // ncol + 1} 行时行号对不上，没翻到要写的第 {row} 行，没写成；"
            "可以再试一次，或者在游戏里手动把这份回忆放进编成后再开局"
        )
    raise FormationWriteError(
        f"回忆选择页第 {row} 行第 {col + 1} 列往后 {SHIFT_FWD} 格、往前 {SHIFT_BACK} 格里没找到方案里的回忆（试了 {tried} 格），"
        "库存可能过期，请重扫"
    )


def fix_memory(dev: Device, plan: dict, *, read_icons, make_picker, slots=STEP3_SLOTS) -> list[dict]:
    """第 3 步：认四格回忆的卡，和方案不一致的格子逐个点开、按库存位置选那份回忆、決定，再认一次核对。
    slots：点开选择页的四个位置（编成菜单用 formation_menu.MEMORY_TILES）。"""
    from hiro.vision.memory_icons import card_key

    chosen = (plan.get("memory") or {}).get("chosen") or []
    targets = {card_key(c["card_id"]): c for c in chosen if c.get("card_id")}
    if not targets:
        return []
    missing_pos = [k for k, c in targets.items() if not c.get("cell") or not c.get("key")]
    img = dev.shoot()
    reads = read_icons(img)
    current = [r["card"] if r.get("known") else None for r in reads]
    moves = fix_plan(current, list(targets))
    if not moves:
        return []
    if any(k in missing_pos for _, k in moves):
        raise FormationWriteError("方案里的回忆没有库存位置（旧版方案），请重扫回忆库存后重新生成方案")
    done = []
    hint: dict = {}  # 几格共用：第一格找到时的位置偏移（扫描后多了几份新回忆，各格挪的格数一样）
    filter_state = None  # 套过分片筛选时，进第一个选择页前的排序（写完恢复，D15）
    closed = False  # 选择页意外关了（编成可能被改）：停下交给人，什么都不再点（#116 审查严重 2）
    try:
        for slot, key in moves:
            logger.info("编成修正：回忆第 %d 格 %s → %s", slot + 1, current[slot] or "认不出", key)
            picker = _open_slot(dev, make_picker, slots[slot])
            if targets[key].get("slice") and filter_state is None:
                from hiro.produce import memory_filter

                filter_state = memory_filter.read_state(picker)
            try:
                _fix_slot(dev, picker, targets[key], slot, key, current, read_icons, done, hint)
            except FormationWriteError as e:
                from hiro.produce.memory_picker import LeftPicker, PickerClosed

                # 选择页关了（编成可能被改）或进了详情页退不回（#255）：都不再去恢复筛选（会在不对的画面上点）
                closed = isinstance(e.__cause__, (PickerClosed, LeftPicker))
                raise
    finally:
        if filter_state is not None and not closed:
            _restore_filter(dev, make_picker, slots[0], filter_state, read_icons=read_icons)
    return done


CANCEL_TRIES = 3


def _cancel(picker) -> bool:
    """点キャンセル关选择页，没关就再点（最多 CANCEL_TRIES 次；11-29 审查：点丢了选择页还开着，回读读到选择页的图案报「还差」）。
    再点之前先截一帧看选择页还开着没有（关的动画慢时，第二下会落在编成页底部的页签上）。"""
    from hiro.produce.memory_picker import picker_open

    for attempt in range(CANCEL_TRIES):
        if attempt:
            if not hasattr(picker, "ocr"):  # 看不了画面（测试替身）：不盲点
                return False
            picker.sleep(1.0)
            if not picker_open(picker.ocr(picker.shoot())):
                return True
        if picker.cancel():
            return True
    logger.warning("回忆选择页点了 %d 次キャンセル还没关", CANCEL_TRIES)
    return False


def _on_menu(dev: Device, img) -> bool:
    """还停在编成菜单页（认得出「N/20」和页签）：只有这时才补点回忆格（formation_menu.read_menu）。"""
    ocr = getattr(dev, "ocr", None)  # 测试替身可能不带 ocr 字段
    if ocr is None:
        return False
    from hiro.produce.formation_menu import _texts, read_menu

    try:
        return read_menu(img, _texts(img, ocr)) is not None
    except Exception:  # noqa: BLE001
        return False


def _open_slot(dev: Device, make_picker, xy):
    """点回忆格打开选择页；页面打开有时慢（11-16 Mac 实机：1.5 秒后还没开 → 不开局）：多等、没开再点一次。
    再点之前要认得出还停在编成菜单页（11-29 审查：选择页其实开了、只是「編成詳細」读歪，第二下会落在列表格子上，
    点到已选中的格子就等于「決定」）；认不出就不点、接着等。"""
    from hiro.produce.memory_picker import picker_open

    picker = make_picker()
    for attempt in range(PICKER_OPEN_TRIES):
        if attempt == 0:
            dev.click(*xy)
        dev.sleep(1.5)
        img = picker.shoot()
        if picker_open(picker.ocr(img)):
            return picker
        if attempt == PICKER_OPEN_TRIES // 2 and _on_menu(dev, img):
            logger.info("点回忆格没打开选择页，还在编成页：再点一次")
            dev.click(*xy)
    raise FormationWriteError("点回忆格没打开回忆选择页")


def _restore_filter(dev: Device, make_picker, xy, state: dict, *, read_icons=None) -> None:
    """写完编成后再开一次选择页，把排序改回去、筛选重置，点キャンセル（游戏的排序筛选退出后会保留，11-26 实机）。
    弹窗还开着先关弹窗；选择页开着直接在上面恢复；都不在时要认得出编成页（回忆格有认出的卡）才点格子开选择页，
    认不出就不点（#116 审查严重 2：点格子会落在弹窗 / 格子区）。结果写进任务日志（对话里看得到）。失败不影响已经写好的编成。"""
    try:
        from hiro.produce import memory_filter
        from hiro.produce.memory_picker import picker_open

        picker = make_picker()
        memory_filter.close_popup(picker)
        if not picker_open(picker.ocr(picker.shoot())):
            reads = read_icons(dev.shoot()) if read_icons else []
            if not any(r.get("known") for r in reads):
                print("注意：写完编成后看不出停在编成页，没去恢复回忆列表的排序 / 筛选，请到游戏里看一下", flush=True)
                return
            picker = _open_slot(dev, make_picker, xy)
        report: dict = {}
        ok = memory_filter.restore(picker, state, report=report)
        if report.get("filter_reset"):
            print("提示：回忆列表的筛选已重置为默认（写编成前自己设过筛选的，要在游戏里重新设）", flush=True)
        if not ok:
            print("注意：回忆列表的排序 / 升降序可能被改了，请到游戏里看一下", flush=True)
        _cancel(picker)
    except Exception as e:  # noqa: BLE001  恢复失败不影响已经写好的编成
        print(f"注意：写完编成后恢复回忆列表的排序 / 筛选失败（{e}），请到游戏里看一下", flush=True)


def _fix_slot(dev: Device, picker, target: dict, slot: int, key: str, current: list, read_icons, done: list,
              hint: dict | None = None) -> None:  # fmt: skip
    """修一格：在已打开的选择页里找方案的回忆、決定，再认一次核对。"""
    from hiro.produce.memory_picker import LeftPicker, PickerClosed

    try:
        pick_memory(picker, target, hint=hint)
    except PickerClosed as e:  # 找的途中选择页关了（点成了「決定」）：这一格可能被换成了别的回忆，停下交给人
        raise FormationWriteError(
            f"回忆第 {slot + 1} 格：找方案里的回忆时选择页关了，这一格可能被换成了别的回忆：{e}"
        ) from e
    except LeftPicker as e:  # 滑动被当成长按进了回忆详情页、退不回（N123，#255）：没点过格子，这一格没被改
        raise FormationWriteError(
            f"回忆第 {slot + 1} 格：找方案里的回忆时进了回忆详情页、退不回选择页，没点过格子、这一格没被改；"
            "请回到游戏退回首页后重试"
        ) from e
    img, reads = None, []
    for _ in range(10):
        img = dev.shoot()
        reads = read_icons(img)
        if slot < len(reads) and reads[slot].get("known"):  # 等这一格认出（原来任一格认出就停）
            break
        dev.sleep(0.5)
    if (why := verify_slot(img, reads, slot, key)) is not None:
        dev.snap(img, f"memory-verify-fail-{slot}")
        raise FormationWriteError(why)
    done.append({"slot": slot, "from": current[slot], "to": key})


def verify_slot(img, reads: list, slot: int, key: str) -> str | None:  # noqa: ARG001  img 留给调用方存帧
    """改完一格后的核对：认出且是 key → None；其余返回停机原因。认不准（known=False）时写「改完认不准（最像 X）」，
    不再写成「认成 X，不是 X」（N158：12-02 Mac 两边卡号一样，看着像判断写反了）。图标被角标压住认不准的，
    编成菜单的读数（formation_menu.read_memory_icons）已经按格子上方的卡名补认过。"""
    got = reads[slot] if slot < len(reads) else {}
    card = got.get("card")
    if got.get("known") and card == key:
        return None
    if got.get("known"):
        return f"回忆第 {slot + 1} 格改完认成 {card}，不是 {key}"
    return f"回忆第 {slot + 1} 格改完认不准（最像 {card}），不能确认是 {key}"
