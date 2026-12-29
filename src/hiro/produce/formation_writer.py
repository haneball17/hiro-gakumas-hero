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
- 导入的回忆（抓包 / 游戏数据，#455）没有格子位置（locate=content）：套上这一片的筛选，从按入手时间推算的起点开始按内容逐格找
  （pick_memory_by_content），整片找完没对上 / 分不清是哪一份就停，不盲选。
所有设备操作（shoot / click / swipe / ocr / sleep）可注入，离线测试用假设备。
"""

from __future__ import annotations

import json
import logging
import re
from collections.abc import Callable
from dataclasses import dataclass, field  # noqa: F401
from time import monotonic

from hiro.devices.active import sleep as _sleep

logger = logging.getLogger(__name__)
SEARCH_PROGRESS_S = 10.0
_CARD_CODE = re.compile(r"(?:[ps]_card-[A-Za-z0-9_-]+|(?:act|men|acc)-\d+_\d+)")


def _card_label(card: dict, fallback: str) -> str:
    name = card.get("name")
    if (
        isinstance(name, str)
        and name
        and name not in (card.get("support_card_id"), card.get("card_id"))
        and not _CARD_CODE.fullmatch(name)
    ):
        return f"「{name}」"
    return fallback


class FormationWriteError(RuntimeError):
    """编成修正中途出错（找不到卡 / 页面不对 / 改完核对不过）：已尽量退回原页面，不开局。"""


# ------------------------------------------------------------------ 修正计划（纯函数）


def fix_plan(current: list[str | None], want: list[str]) -> list[tuple[int, str]]:
    """当前各格（卡键；None = 认不出 / 空）+ 方案要的卡 → [(格子序号, 要放的卡)]，改动最少。
    已在编成里的方案卡不动；缺的卡先放进「认出来但不在方案里」的格子，再放进认不出的格子。格子不够时报错。
    按张数配对（N229，12-06 Mac：回忆编成里有两份「トークタイム」，方案只要一份——原来按「在不在」判，两格都算对上，
    缺 3 张只剩 2 个可换的格子，停机）：方案里每张卡只认领一个格子，同一张卡多出来的那格算「不在方案里」，可以换。"""
    remaining = list(want)
    kept: set[int] = set()
    for i, c in enumerate(current):
        if c is not None and c in remaining:
            remaining.remove(c)
            kept.add(i)
    missing = remaining
    if not missing:
        return []
    wrong = [i for i, c in enumerate(current) if c is not None and i not in kept]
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
# N291 重开（12-09 第 62 张，066c17a 实机）：DMM 上名义 1.0 s 的滑动每一步都要挪窗口，实际 2–3 s，起步太慢被游戏当成长按、
# 打开起点那张卡的详情页；0.3 s + 终点停 0.3 s 再松手（同 tool_device.LIST_HOLD_S）正常滚、不开详情页
LIST_SWIPE_DURATION, LIST_SWIPE_HOLD, LIST_SETTLE = 0.3, 0.3, 1.2
LIST_MAX_SCREENS = 20  # 每页最多往下滑几屏（0.3 s + hold 一下约 1.8 行，一页 20 来行；到底会提前停）
LIST_TOP_SWIPES = 20  # 回顶最多滑几下（滑到列表不动就停）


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
    # 一直往回滑到列表不动为止（N291 重开：0.3 s + hold 没有惯性，一下只滚约 1.8 行；原来固定 6 下回不到一页 20 来行的列表顶）
    prev = [c.get("support_card_id") for c in r.get("cards") or []]
    for _ in range(LIST_TOP_SWIPES):
        dev.swipe(LIST_SWIPE[0], LIST_SWIPE[3], LIST_SWIPE[2], LIST_SWIPE[1], LIST_SWIPE_DURATION, LIST_SWIPE_HOLD)
        dev.sleep(0.8)
        now = read_list(dev.shoot())
        if now is None:
            break
        ids = [c.get("support_card_id") for c in now.get("cards") or []]
        r = now
        if ids == prev:
            break
        prev = ids
    return read_list(dev.shoot()) or r


SUPPORT_DETAIL_BACK = (300, 1212)  # 支援卡详情页底部「⌂ ? ≪」那一条的「≪」（12-09 Windows DMM 实机帧）
LIST_DETAIL_RECOVER_MAX = 2  # 列表里滑动被当成长按、误开详情页：最多退回几次


def support_detail_open(dev: Device, img) -> bool:
    """画面是支援卡详情页（列表里长按一张卡打开的：「Lv強化」「上限解放」按钮 + サポートイベント / アビリティ）。"""
    if dev.ocr is None or img is None:
        return False
    texts = [t for t, *_ in dev.ocr(img)]

    def has(word: str) -> bool:
        return any(word in t for t in texts)

    return has("上限解放") and (has("強化") or has("サポートアビリティ") or has("サポートイベント"))


def find_support_tile(cards: list[dict], target: str) -> dict | None:
    """一屏列表读数里找目标卡（完整显示、不被盖住的那张）。"""
    return next(
        (c for c in cards if c.get("support_card_id") == target and not c.get("partial") and c.get("center")), None
    )


def _search_filter(dev: Device, target: str, *, read_list, attr: str | None, saved: dict | None = None) -> None:
    """开了支援卡筛选（HIRO_CARD_SEARCH_FILTER 含 support）时，找卡前先在列表的「ソート・フィルタ」里只留目标的类型
    （hiro.produce.card_search_filter）。没筛上照常往下找；弹窗状态不明停下（FormationWriteError）。
    saved：筛之前的类型勾选写到这里（见 card_search_filter.apply_support），fix_support 写完用它改回。"""
    from hiro.produce import card_search_filter

    if not card_search_filter.enabled("support"):
        return
    _, listed = _wait(dev, read_list, lambda r: bool(r.get("controls")), tries=6, delay=0.5)
    if listed is None:
        # 列表没认出来：不筛，交给 locate_support 照原来的判法（读不到列表会报错停下）
        card_search_filter.skip_support(target, "没确认支援卡选择列表")
        return
    try:
        card_search_filter.apply_support(dev, listed["controls"], target, attr, saved=saved)
    except card_search_filter.SearchFilterError as e:
        raise FormationWriteError(f"支援卡筛选时停下：{e}") from e


def pick_support(
    dev: Device,
    target: str,
    *,
    read_list,
    label: str = "目标支援卡",
    attr: str | None = None,
    filter_saved: dict | None = None,
) -> None:
    """在已打开的支援卡选择列表里找到 target、点中、按「決定」。找不到就キャンセル并报错。
    attr：方案里这张卡的属性（Vo / Da / Vi），开了支援卡筛选时主数据查不到类型才用。
    filter_saved：开了支援卡筛选时，筛之前的类型勾选写到这里（调用方写完负责改回，见 fix_support）。"""
    _search_filter(dev, target, read_list=read_list, attr=attr, saved=filter_saved)
    tile, controls = locate_support(dev, target, read_list=read_list, label=label)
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


def locate_support(dev: Device, target: str, *, read_list, label: str = "目标支援卡") -> tuple[dict, dict]:
    """在已打开的支援卡选择列表里从顶往下找 target（不点它）：返回 (这一屏里那张卡的读数, 列表按钮位置)。
    找不到就キャンセル并报错。写编成（pick_support）和开局前升级支援卡（hiro.produce.support_upgrade，N278）共用。"""
    r = _list_to_top(dev, read_list)
    controls = r["controls"]
    pages = r.get("pages") or 1
    recovers = 0
    for page in range(1, pages + 1):
        seen_screens, last = 0, None
        next_progress = monotonic()
        while seen_screens < LIST_MAX_SCREENS:
            if (now := monotonic()) >= next_progress:
                logger.info("支援卡选择：在第 %d/%d 页第 %d 屏寻找%s", page, pages, seen_screens + 1, label)
                next_progress = now + SEARCH_PROGRESS_S
            img = dev.shoot()
            r = read_list(img)
            if r is None and recovers < LIST_DETAIL_RECOVER_MAX and support_detail_open(dev, img):
                # N291（12-09 Windows 第 61 张）：游戏卡顿时列表里的滑动被当成长按，打开了另一张卡的详情页。点「≪」回列表接着找
                recovers += 1
                dev.snap(img, f"support-detail-longpress-{recovers}")
                logger.warning("支援卡列表：滑动被当成长按、打开了卡的详情页，点「≪」回列表（第 %d 次）", recovers)
                dev.click(*SUPPORT_DETAIL_BACK)
                img, r = _wait(dev, read_list, lambda r: True, tries=6, delay=0.5)
                last = None  # 那一下没滑动：回来多半还是原来这一屏，别当成「到底」，重滑
            if r is None:
                dev.snap(img, "support-list-gone")
                raise FormationWriteError("支援卡选择列表中途消失")
            tile = find_support_tile(r["cards"], target)
            if tile is not None:
                return tile, controls
            ids = [c.get("support_card_id") for c in r["cards"]]
            if ids == last:
                break  # 到底
            last = ids
            dev.swipe(*LIST_SWIPE, LIST_SWIPE_DURATION, LIST_SWIPE_HOLD)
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
    own = (plan.get("support") or {}).get("own") or []
    want = [o["support_card_id"] for o in own]
    if not want:
        return []
    page = _settled_step2(dev, read_formation, view)
    if page is None:
        raise FormationWriteError("不在第 2 步支援卡页面" if view == "step2" else "不在支援卡编成页")
    current = [s.get("support_card_id") for s in page["slots"]]
    moves = fix_plan(current, want)
    labels = {card["support_card_id"]: _card_label(card, "目标支援卡") for card in own}
    attrs = {card["support_card_id"]: card.get("attr") for card in own}
    done = []
    filter_saved: dict = {}
    try:
        page = _fix_support_slots(dev, page, moves, current, labels, attrs, done, filter_saved,
                                  read_formation=read_formation, read_list=read_list, view=view)  # fmt: skip
    except FormationWriteError:
        if filter_saved:
            from hiro.produce import card_search_filter

            card_search_filter.skip_restore("写编成中途停下")
        raise
    if filter_saved:
        _restore_search_filter(dev, page["slots"][moves[-1][0]]["center"], filter_saved,
                               read_formation=read_formation, read_list=read_list, view=view)  # fmt: skip
    return done


def _fix_support_slots(
    dev, page, moves, current, labels, attrs, done, filter_saved, *, read_formation, read_list, view
):
    """fix_support 的逐格写入：每格点开列表、选卡、決定、回读核对，记进 done。返回最后一次回读的编成页读数。"""
    for slot, target in moves:
        label = labels[target]
        logger.info("编成修正：支援卡第 %d 格正在换成%s", slot + 1, label)
        _open_support_list(dev, page["slots"][slot]["center"], read_formation, read_list, view)
        pick_support(dev, target, read_list=read_list, label=label, attr=attrs.get(target), filter_saved=filter_saved)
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
        logger.info("支援卡第 %d 格：已写入%s，回读核对通过", slot + 1, label)
    return page


def _restore_search_filter(dev: Device, center, before: dict, *, read_formation, read_list, view: str) -> None:
    """找卡时改过「選択」列表的类型筛选（游戏会记住，12-13 Mac 实机：キャンセル退出、回主页再进还在），写完再点开一格的列表
    改回筛之前，按列表的「キャンセル」退出（不改编成，同一天实机核对过）。没改回只记一笔、不停（编成已经写对了）；
    弹窗或画面状态不明停下（FormationWriteError）。"""
    from hiro.produce import card_search_filter

    _open_support_list(dev, center, read_formation, read_list, view)
    img, listed = _wait(dev, read_list, lambda r: bool(r.get("controls")), tries=6, delay=0.5)
    if listed is None:
        page = read_formation(img)
        if page is not None and page.get("view") == view:
            card_search_filter.skip_restore("点开支援卡格没打开选择列表")
            return
        dev.snap(img, "support-filter-restore-lost")
        raise FormationWriteError("改回支援卡筛选时既不在选择列表也不在编成页")
    try:
        card_search_filter.restore_support(dev, listed["controls"], before)
    except card_search_filter.SearchFilterError as e:
        raise FormationWriteError(f"改回支援卡筛选时停下：{e}") from e
    img, listed = _wait(dev, read_list, lambda r: bool((r.get("controls") or {}).get("cancel")), tries=6, delay=0.5)
    if listed is None:
        dev.snap(img, "support-filter-restore-no-list")
        raise FormationWriteError("改回支援卡筛选后没回到选择列表")
    dev.click(*listed["controls"]["cancel"])
    img, page = _wait(dev, read_formation, lambda p: p.get("view") == view)
    if page is None:
        dev.snap(img, "support-filter-restore-no-page")
        raise FormationWriteError("改回支援卡筛选后按キャンセル没回到编成页")


# ------------------------------------------------------------------ 回忆（第 3 步）

# 第 3 步四格回忆的插图（点开进回忆选择页）：720x1280，顺序 左上、右上、左下、右下（11-04 实机帧；技能卡小图标在其右侧）
STEP3_SLOTS = ((152, 770), (478, 770), (152, 901), (478, 901))
SEARCH_ROWS = 8  # 目标行上下各找几行（库存行号可能偏：扫描漏行 / 重扫后列表变了，11-16 偏了十几行）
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
    （11-16：扫描时和开局时读到的属性对不上）；能力文字是 OCR 原文，常差一两个字，另外按相似度比。"""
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


# 「H.I.F」及 OCR 读成「H.1.F」「H.l.F」、全角点等（N301 / #530 CodeRabbit）
_HIF = re.compile(r"H\s*[.．・]\s*[I1l|ｌＩ１]\s*[.．・]\s*F")


def _numbers(text: str) -> list[str]:
    """能力文字里的数字（同一张卡的几份回忆，能力文字常常只差几个数字：「+20」「40%」「2.1%」）。
    先把 OCR 常见的读错纠回来（「+2O」→「+20」），只纠数字旁边的，不动别的字。"""
    text = _HIF.sub("HIF", text)  # 先把 H.I.F 收成一个词：OCR 直接读成「H.1.F」时也不多出一个 '1'
    # 「.」只在前面是数字时算数字旁边（「2.I」→「2.1」），后面跟「.」也要再往后是数字（「I.4」→「1.4」）：
    # N301（12-09）原来「H.I.F」的 I 前后都是「.」，被纠成「H.1.F」、每个 H.I.F 多算一个 '1'
    fixed = re.sub(
        r"(?:(?<=[\d+])|(?<=\d\.))[OoI〇l|]|[OoI〇l|](?=\d|%|\.\d)", lambda m: m.group().translate(_DIGIT_FIX), text
    )
    return re.findall(r"\d+(?:\.\d+)?", fixed)


def _key_numbers(key: str):
    """内容键里能力数字的多重集（memory_sig.ability_numbers，和方案里 rivals 同一种算法）。"""
    from collections import Counter

    from hiro.produce.memory_sig import ability_numbers

    try:
        return Counter(ability_numbers(json.loads(key)[7]))
    except (TypeError, ValueError, IndexError):
        return None


def rival_gap(got_key: str, want_key: str, rivals) -> tuple[int, int | None] | None:
    """读到的这份和方案那份、和同片另几份（rivals）的能力数字差（多重集对称差）：(和方案, 和最近一份另几份 / 没有另几份 None)。
    数字读不出或 rivals 是 None（旧方案）返回 None。"""
    from collections import Counter

    from hiro.produce.memory_sig import _diff

    if rivals is None:
        return None
    got, want = _key_numbers(got_key), _key_numbers(want_key)
    if got is None or want is None:
        return None
    return _diff(got, want), min((_diff(got, Counter(r)) for r in rivals), default=None)


def closer_than_rivals(got_key: str, want_key: str, rivals) -> bool:
    """N284 / N285：读到的这份数字和方案那份不完全一样时，它是不是方案那份（OCR 多读 / 少读一个数字）。
    rivals = 方案记的同一片里卡 / 强化 / 时机一样的另几份的能力数字（formation._slice_rivals）：同片没有别的（空列表）就是它；
    有的话，和方案那份的多重集差 ≤ NEAR_MAX_DIFF（读错一个数字 = 少一个、多一个，算 2）、并且比和同片每一份都严格更近，才认：
    要被同片另一份冒充，它得读错两处以上。rivals 是 None（旧方案）返回 False。
    实机回忆库存里：约四分之一同片没有三项一样的；其余到最近一份的数字差大多 ≥ 2（差 0 / 1 的 6 份，严格更近挡得住）。"""
    gap = rival_gap(got_key, want_key, rivals)
    if gap is None:
        return False
    d, r = gap
    return r is None or (d <= NEAR_MAX_DIFF and d < r)


def rival_at_least_as_close(got_key: str, want_key: str, rivals) -> bool:
    """读到的这份和同片某一份另几份一样近或更近（#496 review）：按同片偏移也不能直接选——片里挪的格数不均匀
    （中间分解 / 用掉了一份、新回忆没插在最前面）时，pos + 偏移那格可能正好是相邻的同卡另一份。"""
    gap = rival_gap(got_key, want_key, rivals)
    return gap is not None and gap[1] is not None and gap[1] <= gap[0]


def _same_numbers(a: str, b: str) -> bool:
    """两段能力文字里的数字是不是同一组（不看顺序）。N285（12-08 Windows）：方案那份在挪了 2 格的位置上读到了，数字按出现顺序比
    对不上，当成「同卡另一份」往后读了一大圈再回来选它。能力详情 OCR 的行序不固定（两列 / 折行），按多重集合比；
    实机回忆库存里同片同卡 / 强化 / 时机的各对之间，按集合比和按顺序比分得开的一样多（都只有 1 对数字完全相同）。"""
    return sorted(_numbers(a)) == sorted(_numbers(b))


def _similar(a: str, b: str) -> float:
    from difflib import SequenceMatcher

    return 1.0 if a == b else SequenceMatcher(None, a, b).ratio()


SHIFT_FWD = 30  # 往后找几个位置：列表按入手新到旧排，每多一份新回忆旧的整体往后挪一格（H.I.F 一局约 2 份）
SHIFT_BACK = 6  # 往前找几个位置：回忆用掉 / 分解后往前挪
# N169（12-03 Windows 回忆第 2 格 7 分钟）：读到卡 / 强化 / 时机三项一致的之后，最多再读这么多格找能力文字也对得上的，
# 找不到就走 near / 兜底（原来往后 30、往前 6、同列上下 8 行读一圈约 50 格，最后还是选回同一格）。
# 往后的格子先读：新回忆让旧的往后挪，一般挪 1–3 格
CORE_EXTRA_READS = 8
NEAR_MAX_DIFF = 2  # N285：读到的能力数字和方案那份最多差几个（多重集对称差；读错一个数字算 2）还能认作同一份


def pick_memory(picker, target: dict, *, decide=PICKER_DECIDE, hint: dict | None = None) -> None:
    """在已打开的回忆选择页里按库存位置找到 target（cell = [行, 列]、key = entry_key），核对后「決定」。
    从顶往下按精确行号走（滑动不按像素估算，扫描库存时也是这样数的）。列表是 3 列、按入手新到旧排：扫描后每多一份新回忆，
    旧回忆按「行 × 3 + 列」的位置整体往后挪一格（换列、换行），所以按位置找，不按同一列找（11-28 review：原来只找同一列，
    挪了 1、2 格就找不到）。顺序：库存记的那一格 → hint 里上一格找到时的偏移 → 往后 SHIFT_FWD 格 → 往前 SHIFT_BACK 格 → 同一列上下 SEARCH_ROWS 行。
    内容键完全一样、或卡 / 强化 / 时机一致且能力文字相似（≥ ABILITY_SIMILAR）才选；都没有时，选读到过的第一份卡 / 强化 / 时机一致的。
    hint：同一次写编成里几格共用（{"d": 偏移, "slice": {片: 偏移}}），第一格找到后后面几格直接去对的位置，一般各读一格。
    N284：片和片挪的格数不一样，同一片按「slice」里确认过的偏移先读；那一格卡 / 强化 / 时机一致、能力文字像，数字对不上也选（整片一起挪）。"""
    if not target.get("cell") and target.get("locate") == "content":
        pick_memory_by_content(picker, target, decide=decide)  # 导入的回忆没有扫描位置：按内容找（#455）
        return
    from hiro.produce.memory_picker import COL_X, iter_rows

    ncol = len(COL_X)
    row, col = target["cell"]
    pos = row * ncol + col
    if target.get("slice"):  # 分片库存（D15）：行号是这一片的筛选 + 入手排序下的，先套上同样的筛选
        from hiro.produce import memory_filter

        logger.info("回忆选择：正在设置库存筛选和排序")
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

    def walk(phase: str, accept, want: list[int], *, sure: bool = True) -> bool:
        """从顶往下按精确行号走（memory_picker.iter_rows），只点开 want 里这些位置的格子读详情（滑动只对齐、不读详情）。"""
        nonlocal tried
        want_set = {i for i in want if i >= 0 and i not in seen}
        if not want_set:
            return False
        first, last = min(want_set), max(want_set)
        logger.info("回忆选择：%s，从列表顶部定位第 %d 行第 %d 列", phase, first // ncol + 1, first % ncol + 1)
        next_progress = monotonic() + SEARCH_PROGRESS_S
        checking = False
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
                if not checking or monotonic() >= next_progress:
                    logger.info("回忆选择：正在核对第 %d 行第 %d 列，已读 %d 份候选", g + 1, cell["col"] + 1, tried)
                    next_progress = monotonic() + SEARCH_PROGRESS_S
                    checking = True
                if not _select(picker, cell, i):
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
                        if slice_key and sure:
                            # N284：同一片的偏移，后面同片的格子先去这里；兜底选的（near / 卡一致）不算确认，不记
                            hint.setdefault("slice", {})[slice_key] = i - pos
                    if i != pos:
                        logger.info("回忆选择页：方案的回忆从库存记的位置 %d 挪到了 %d（偏移 %+d）", pos, i, i - pos)
                    return True
            if (now := monotonic()) >= next_progress:
                logger.info("回忆选择：已翻到第 %d 行，已读 %d 份候选", g + 1, tried)
                next_progress = now + SEARCH_PROGRESS_S
        return False

    unique = bool(target.get("core_unique"))
    slice_key = target.get("slice")
    slice_d = ((hint or {}).get("slice") or {}).get(slice_key) if slice_key else None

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
        if _same_numbers(ab, want_ab) or not siblings:
            return True
        if closer_than_rivals(key, target["key"], target.get("rivals")):
            logger.info("回忆选择页：位置 %d 能力数字和方案差一点（%s ≠ %s），同一片里没有更像的另一份（%d 份），选它",
                        at["i"], sorted(_numbers(ab)), sorted(_numbers(want_ab)), len(target.get("rivals") or []))  # fmt: skip
            return True
        if (
            slice_d is not None
            and at["i"] == pos + slice_d
            and not rival_at_least_as_close(key, target["key"], target.get("rivals"))
        ):
            # N284：同一片里前面的格子已经确认整片挪了 slice_d 格（新回忆插在最前面，整片一起挪），这一格就是方案那份挪过来的位置
            logger.info("回忆选择页：位置 %d 能力数字和方案不完全一样（%s ≠ %s），但正好是同一片已确认的偏移 %+d，选它",
                        at["i"], sorted(_numbers(ab)), sorted(_numbers(want_ab)), slice_d)  # fmt: skip
            return True
        logger.info("回忆选择页：位置 %d 卡 / 强化 / 时机一致、能力文字相似 %.2f，数字不一样：方案 %s，读到 %s（读到：%s）",
                    at["i"], sim, sorted(_numbers(want_ab)), sorted(_numbers(ab)), ab[:120])  # fmt: skip
        _snap_near(picker, pos, at["i"])
        near.append((at["i"], sim))
        return False

    def take_near() -> bool:
        if not near:
            return False
        best = max(near, key=lambda t: t[1])[0]
        near.clear()
        seen.discard(best)
        ok = walk("复查能力文字最像的候选", lambda key: _core_match(_core(key), want_core) and _similar(_abilities_text(key), want_ab) >= ABILITY_SIMILAR,
                  [best], sure=False)  # fmt: skip
        if ok:
            logger.warning("回忆选择页：没有能力数字完全一样的，选了能力文字最像的一份（位置 %d）", best)
        return ok

    # 每读一格详情约 20 秒（11-20 MuMu 从窗口顶读起一个槽位要 4 分钟以上）：先读最可能的格子
    # N284：同一片里已经找到过的偏移最可信（片和片之间挪的格数不一样：12-08 那局 nia 0、hajime +1、hif +2），先读那一格
    d = (hint or {}).get("d")
    order = []
    if slice_d:
        order.append(("按这一片已找到的偏移查找", [pos + slice_d]))
    order.append(("检查库存记录的位置", [pos]))
    if d and d != slice_d:
        order.append(("按上一次找到的偏移查找", [pos + d]))
    order.append(("向后查找附近候选", list(range(pos + 1, pos + SHIFT_FWD + 1))))
    for phase, positions in order:
        if walk(phase, strong, positions):
            return
        if budget["left"] == 0:
            break  # N169：读到三项一致的之后往后读的格数用完，不再往后找
    budget["left"] = None  # 往前几格、near / 兜底再走回去选那一格，不算在上限里
    if walk(
        "向前查找附近候选", strong, list(range(pos - SHIFT_BACK, pos))
    ):  # 往前 SHIFT_BACK 格照读（回忆用掉 / 分解后往前挪，真正那份可能在前面）
        return
    # 最后同一列上下 SEARCH_ROWS 行（扫描漏行时整行偏，11-16 偏了十几行）；N169：已经读到三项一致的就不是整行偏，不扫
    if not core_at and walk(
        "检查同列附近几行", strong, [(row + k) * ncol + col for k in range(-SEARCH_ROWS, SEARCH_ROWS + 1)]
    ):
        return
    if take_near():
        return
    if core_at:  # 兜底：读到过的第一份卡 / 强化 / 时机一致的（再走过去选它）
        first = max(core_at, key=lambda t: t[1])[0]  # 能力文字最像的那份（原来是读到的第一份）
        seen.discard(first)
        if walk("复查卡、强化和时机一致的候选", lambda key: _core_exact(_core(key), want_core), [first], sure=False):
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


def _snap_near(picker, pos: int, i: int) -> None:
    """数字对不上的候选：存一帧选择页（详情栏读数），N285 之后能看出是 OCR 读错还是真的另一份。"""
    snap = getattr(picker, "snap", None)
    if not callable(snap):
        return
    try:
        snap(picker.shoot(), f"near-pos{pos:03d}-at{i:03d}")
    except Exception:  # noqa: BLE001  存帧失败不影响写编成
        logger.debug("存近似候选帧失败", exc_info=True)


def _select(picker, cell: dict, i: int) -> bool:
    """点开一格（只点格子）。点击丢了（DMM 后台点击偶尔丢）：详情栏还是上一格 / 打开时默认选中的那份，读了会当成这一格（11-29 审查）。
    马上再点一次（select_checked 不会去点已经选中的格子）；还没选中返回 False，这一格先跳过、留给后面的轮次再试。"""
    from hiro.produce.memory_picker import cell_selected

    changed, shot = picker.select_checked(cell)
    if not changed and cell.get("rect") and not cell_selected(shot, cell):
        picker.sleep(0.5)
        changed, shot = picker.select_checked(cell)
        if not changed and not cell_selected(shot, cell):
            logger.info("回忆选择页：点位置 %d 的格子两次都没选中，这一格先跳过", i)
            return False
    return True


_STATS = ("Vo", "Da", "Vi", "hp")


def content_verdict(got: dict, target: dict) -> str:
    """选择页读到的一格（read_selected）是不是方案里这份导入的回忆（#455）：
    no = 不是；yes = 是（卡 / 强化 / 时机对上，能力数字比库存里同卡的其他几份都更像）；rival = 更像同卡另一份；
    tie = 和同卡另一份一样像（截断把不同的数字藏住了），要靠属性分。
    库存里这张卡只有这一份（没有 rivals）时，能力数字多读 / 少读容 2 个（OCR 把截断处读成「13く…3CS」）。"""
    from hiro.produce.memory_sig import screen_distance

    card = got.get("card") or {}
    if not _core_match([card.get("card_id"), card.get("upgrade"), got.get("timing")], _core(target["key"])):
        return "no"
    rivals = target.get("rivals") or []
    mine = screen_distance(got.get("abilities"), target.get("numbers"), slack=1 if rivals else 2)
    if mine is None:
        return "no"
    verdict = "yes"
    for r in rivals:
        d = screen_distance(got.get("abilities"), r.get("numbers"))
        if d is not None and d < mine:
            return "rival"
        if d == mine:
            verdict = "tie"
    return verdict


def resolve_tie(ties: list[tuple[int, dict | None]], target: dict) -> int | None:
    """几格都和同卡另一份一样像时按属性分：画面属性 = 编成其余几格的合计（同一次选择页里是常数偏移）+ 这一份。
    假设某格是这一份，偏移 = 它的画面属性 − 这一份的属性；其余几格扣掉偏移后都得是同卡另几份的属性。
    恰好一格说得通才返回它的位置；少于两格、属性没读全、说不通或几格都说得通都返回 None（不猜）。"""
    want = target.get("stats")
    if len(ties) < 2 or not isinstance(want, dict) or any(want.get(k) is None for k in _STATS):
        return None
    shown = [(i, d) for i, d in ties if isinstance(d, dict) and all(d.get(k) is not None for k in _STATS)]
    if len(shown) < len(ties):
        return None  # 有一格属性没读全：不猜
    others = [
        tuple(r["stats"].get(k) for k in _STATS) for r in target.get("rivals") or [] if isinstance(r.get("stats"), dict)
    ]
    ok = []
    for i, d in shown:
        off = [d[k] - want[k] for k in _STATS]
        rest = [tuple(e[k] - o for k, o in zip(_STATS, off)) for j, e in shown if j != i]
        if all(r in others for r in rest):
            ok.append(i)
    return ok[0] if len(ok) == 1 else None


def pick_memory_by_content(picker, target: dict, *, decide=PICKER_DECIDE) -> None:
    """导入的回忆（抓包 / 游戏数据，#455）没有扫描时记的格子位置：套上这一片的筛选（入手新到旧），按内容逐格找，
    对上（content_verdict 为 yes）才「決定」。先读按入手时间推算的那格（est），再往后 SHIFT_FWD 格（导入后多了新回忆）、
    往前 SHIFT_BACK 格，都没有就整片从头读一遍；没有入手时间直接整片读。和同卡另一份分不开的格子记下来，按属性分（resolve_tie）。
    找不到 / 分不清就キャンセル 停下说明，不选。选择页里只点格子和「決定」。"""
    from hiro.produce import memory_filter
    from hiro.produce.memory_picker import COL_X, iter_rows

    sl = target.get("slice")
    name = _card_label(target, "目标回忆")
    if not sl:
        _cancel(picker)
        raise FormationWriteError(
            f"{name}没有格子位置，也不知道它是哪个获得模式（初 / N.I.A / H.I.F）的，没法在选择页里找；"
            "请在导入数据里写上 produce（或 slice），或者扫一次回忆库存后重新生成方案"
        )
    logger.info("回忆选择页：按内容找%s，正在设置筛选和排序", name)
    memory_filter.apply_slice(picker, sl)
    ncol = len(COL_X)
    seen: set[int] = set()
    ties: list[tuple[int, dict | None]] = []

    def walk(want, *, accept_tie: bool = False) -> int | None:
        """从顶往下走（memory_picker.iter_rows），want 里（None = 全部）还没读过的格子逐个点开读详情。对上就「決定」、返回位置。"""
        last = None if want is None else max(want, default=-1)
        if last is not None and last < 0:
            return None
        next_progress = monotonic() + SEARCH_PROGRESS_S

        def maybe_log(row_no: int) -> None:
            nonlocal next_progress
            if (now := monotonic()) >= next_progress:
                logger.info("回忆选择页：按内容找%s，已翻到第 %d 行，已读 %d 格", name, row_no, len(seen))
                next_progress = now + SEARCH_PROGRESS_S

        for g, row in iter_rows(picker):
            if last is not None and g * ncol > last:
                return None
            for cell in sorted(row, key=lambda c: c["col"]):
                i = g * ncol + cell["col"]
                if i in seen or (want is not None and i not in want):
                    continue
                if not _select(picker, cell, i):
                    continue
                seen.add(i)
                got = picker.read_selected()
                v = content_verdict(got, target)
                if v == "yes" or (accept_tie and v == "tie"):
                    picker.click(*decide)
                    picker.sleep(1.5)
                    return i
                if v == "tie":
                    ties.append((i, got.get("stats")))
                maybe_log(g + 1)
            maybe_log(g + 1)
        return None

    raw_est = target.get("est")
    est = raw_est if isinstance(raw_est, int) and raw_est >= 0 else None
    # #471 后续：实机日志里看推算起点准不准（第几格从 1 数，和游戏里数格子一样）
    logger.info(
        "回忆选择页：按内容找%s：%s",
        name,
        f"推算起点第 {est + 1} 格" if est is not None else "没有入手时间、从头读",
    )

    def found(hit: int) -> None:
        if est is None:
            rel = "没有推算起点"
        elif hit == est:
            rel = "就是推算起点"
        else:
            rel = f"比推算起点往{'后' if hit > est else '前'} {abs(hit - est)} 格"
        logger.info("回忆选择页：%s在第 %d 格读中（读了 %d 格，%s）", name, hit + 1, len(seen), rel)

    passes: list = []
    if est is not None:
        passes = [{est}, set(range(est + 1, est + SHIFT_FWD + 1)), set(range(max(0, est - SHIFT_BACK), est))]
    passes.append(None)
    for want in passes:
        if (hit := walk(want)) is not None:
            found(hit)
            return
        if (pick := resolve_tie(ties, target)) is not None:
            seen.discard(pick)
            if walk({pick}, accept_tie=True) is not None:
                logger.info("回忆选择页：%s和同卡另一份能力数字分不开，按属性认出是位置 %d", name, pick)
                found(pick)
                return
            break
    logger.info("回忆选择页：按内容找%s没读中（读了 %d 格）", name, len(seen))
    _cancel(picker)
    if ties:
        raise FormationWriteError(
            f"回忆选择页（{sl}）里有 {len(ties)} 格和{name}的同卡另一份分不清（能力数字一样，属性也没法分），没写成；"
            "请在游戏里手动把这份回忆放进编成"
        )
    if getattr(picker, "iter_end", None) == "drift":
        raise FormationWriteError(
            f"回忆选择页（{sl}）往下翻时行号对不上，按内容找{name}没找完（读了 {len(seen)} 格），没写成；可以再试一次"
        )
    raise FormationWriteError(
        f"回忆选择页（{sl}）里按内容逐格找了 {len(seen)} 格，没找到{name}，没写成：回忆可能卖掉 / 强化过，"
        "或导入的数据和游戏里对不上；请重新导入或重扫回忆库存后重新生成方案"
    )


def fix_memory(dev: Device, plan: dict, *, read_icons, make_picker, slots=STEP3_SLOTS) -> list[dict]:
    """第 3 步：认四格回忆的卡，和方案不一致的格子逐个点开、按库存位置选那份回忆、決定，再认一次核对。
    slots：点开选择页的四个位置（编成菜单用 formation_menu.MEMORY_TILES）。"""
    from hiro.vision.memory_icons import card_key

    chosen = [
        (k, c)
        for c in (plan.get("memory") or {}).get("chosen") or []
        if c.get("card_id") and (k := card_key(c["card_id"]))
    ]
    if not chosen:
        return []
    want_keys = [k for k, _ in chosen]  # 按张数的完整卡键列表（同卡两份就是两条），与 formation_menu.memory_diff 同口径
    queues: dict[str, list[dict]] = {}  # 同卡的各份按方案顺序各占一条库存位置，每次换格弹出一条
    for k, c in chosen:
        queues.setdefault(k, []).append(c)
    img = dev.shoot()
    reads = read_icons(img)
    current = [r["card"] if r.get("known") else None for r in reads]
    plan_moves = fix_plan(current, want_keys)
    if not plan_moves:
        return []
    moves = [(slot, key, queues[key].pop(0)) for slot, key in plan_moves]
    if any(not t.get("key") or not (t.get("cell") or t.get("locate") == "content") for _, _, t in moves):
        raise FormationWriteError("方案里的回忆没有库存位置（旧版方案），请重扫回忆库存后重新生成方案")
    done = []
    hint: dict = {}  # 几格共用：第一格找到时的位置偏移（扫描后多了几份新回忆，各格挪的格数一样）
    filter_state = None  # 套过分片筛选时，进第一个选择页前的排序（写完恢复，D15）
    closed = False  # 选择页意外关了（编成可能被改）：停下交给人，什么都不再点（#116 审查严重 2）
    try:
        for slot, key, target in moves:
            logger.info("编成修正：回忆第 %d 格正在换成%s", slot + 1, _card_label(target, "目标回忆"))
            picker = _open_slot(dev, make_picker, slots[slot])
            if target.get("slice") and filter_state is None:
                from hiro.produce import memory_filter

                filter_state = memory_filter.read_state(picker)
            try:
                _fix_slot(dev, picker, target, slot, key, current, read_icons, done, hint)
            except FormationWriteError as e:
                from hiro.produce.memory_picker import LeftPicker, PickerClosed

                # 选择页关了（编成可能被改）或进了详情页退不回（#255）：都不再去恢复筛选（会在不对的画面上点）
                closed = isinstance(e.__cause__, (PickerClosed, LeftPicker))
                raise
    finally:
        if filter_state is not None and not closed:
            logger.info("回忆编成：正在恢复列表排序并重置筛选")
            _restore_filter(dev, make_picker, slots[0], filter_state, read_icons=read_icons)
    return done


CANCEL_TRIES = 3


def _cancel(picker) -> bool:
    """点キャンセル关选择页，没关就再点（最多 CANCEL_TRIES 次；11-29 审查：点丢了选择页还开着，回读读到选择页的图案报「还差」）。
    再点之前先截一帧看选择页还开着没有（关的动画慢时，第二下会落在编成页底部的页签上）。"""
    from hiro.produce.memory_picker import detail_open, picker_open

    for attempt in range(CANCEL_TRIES):
        if attempt:
            if not hasattr(picker, "ocr"):  # 看不了画面（测试替身）：不盲点
                return False
            picker.sleep(1.0)
            boxes = picker.ocr(picker.shoot())
            # N300：停在回忆详情页不算关了（picker.cancel 会先退回再点）
            if not picker_open(boxes) and not detail_open(boxes):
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
            img = dev.shoot()
            reads = read_icons(img) if read_icons else []
            # 认得出卡，或认得出是编成菜单页（#471 后续 rc.3 C：往空编成写、一格没写成时 4 格全空，原来就不恢复了）
            if not any(r.get("known") for r in reads) and not _on_menu(dev, img):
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
    logger.info("回忆第 %d 格：已确认选择，正在回读编成", slot + 1)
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
    logger.info("回忆第 %d 格：已写入%s，回读核对通过", slot + 1, _card_label(target, "目标回忆"))


def verify_slot(img, reads: list, slot: int, key: str) -> str | None:
    """改完一格后的核对：认出且是 key → None；其余返回停机原因。认不准（known=False）时写「改完认不准（最像 X）」，
    不再写成「认成 X，不是 X」（N158：12-02 Mac 两边卡号一样，看着像判断写反了）。图标被角标压住认不准的，
    编成菜单的读数（formation_menu.read_memory_icons）已经按格子上方的卡名补认过。
    图标认不准时再拿格子上方印的卡名对一次 **要写的** key（N279：12-07 Windows 卡面库缺 act-1_042「積み重ね」，图标最像的是
    act-1_022「準備運動」，read_memory_icons 拿卡名去对 act-1_022 自然对不上；其实上方印着「積み重ね+」，写对了）。
    图标明确认成别的卡（known=True 且不是 key）时不看卡名，照旧停。"""
    from hiro.produce.formation_menu import slot_title_matches

    got = reads[slot] if slot < len(reads) else {}
    card = got.get("card")
    if got.get("known") and card == key:
        return None
    if got.get("known"):
        return f"回忆第 {slot + 1} 格改完认成 {card}，不是 {key}"
    if not got.get("empty") and slot_title_matches(img, slot, key):
        logger.info("回忆第 %d 格：图标认不准，已按卡名核对", slot + 1)
        return None
    return f"回忆第 {slot + 1} 格改完认不准（最像 {card}），不能确认是 {key}"
