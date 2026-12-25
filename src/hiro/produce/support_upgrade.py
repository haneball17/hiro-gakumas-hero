"""开局前把方案里的支援卡升到目标等级（N278 PR 5）：玩家在开局检查里选了「升级」后，开局任务的准备阶段
（hiro.runtime.prepare_start --upgrade）调这里。用户 12-10 定：目标 = 当前突破上限，只花 Pt；Pt 不够一张都不升、停下说明；
不自动降级、不换卡。

画面（12-10 Windows DMM 实机帧，见 hiro.vision.support_upgrade_screens）：
1. 编成菜单的支援卡页点第 1 格进「選択」列表（formation_menu.open_picker，只点格子）。
2. 列表里找到目标卡（formation_writer.locate_support）→ 长按打开详情页（读不到详情页就再按，有上限；再按前重截一张：
   已经是详情页（晚到了）或列表里找不到这张卡就停，不按旧坐标）。长按会把这张卡设成列表的选中项：全部做完一律点列表「キャンセル」离开，绝不点「決定」，编成不变。
3. 详情页右上角卡名对主数据卡名（长按可能按到旁边同稀有度、同等级、同上限的卡，等级和消耗都比不出来），对不上「≪」回列表、停下
   （点「≪」前都重截一张核对还是详情页）。
   读详情页「Lv a/上限」：a 已经是目标就跳过；a 在方案的现在等级和目标之间（玩家手动升过一点）就从 a 接着升，
   消耗按主数据 a → 目标重算（hiro.brain.support_upgrade.cost）；a 比方案的现在等级低、比目标高，或上限比目标低就停（库存过期）。
4. 点「Lv強化」升起面板（默认 +1）：先拿持有 Pt 比（第一张真要升的卡比全部卡的合计——这张按实际等级重算，后面的卡按方案；
   之后的卡比自己的消耗），不够就停（退出码 8）；
   再按「>>」（目标是当前上限）或「>」补够（每次点之前都要有新截图上的面板读数，点了以后读不到面板就停）；
   读「Lv a → Lv b」、持有 / 剩余 Pt。
   b 到不了目标、消耗（持有 − 剩余）和主数据 totalExp 差值不一样：点面板キャンセル、停下，不花 Pt。
5. 确认前再读面板，连着两张新截图的等级、消耗都还是核对过的那样才点面板「Lv強化」：没有结果页、没有二次确认，原地「1 → 2」动画约 4 秒后
   详情页显示新等级；回读等于目标才算升好，「≪」回列表。
6. 已到上限的卡（面板只有「MAX Lv N」）跳过。出现「ジュエル」字样的框一律点キャンセル、停下（升级只花 Pt）。

等待都按真实时间（clock）算截止，不按截图次数。所有设备操作走 formation_writer.Device，离线测试用假设备回放实机帧。
"""

from __future__ import annotations

import contextlib
import logging
from collections.abc import Callable
from dataclasses import dataclass
from time import monotonic
from typing import NoReturn

from hiro.brain import support_upgrade as cost_of
from hiro.produce.formation_writer import Device, FormationWriteError, find_support_tile, locate_support
from hiro.vision import support_upgrade_screens as su

logger = logging.getLogger(__name__)

PT_SHORT_EXIT = 8  # Pt 不够（一张都没升）
UPGRADE_FAIL_EXIT = 9  # 其他没升成的情况（库存过期、读不出、到不了目标…）
STALE = "库存过期，请重扫支援卡"
# 实机验过长按开详情页、升级的设备（hiro.devices.device_name）。11-23 Mac 上点卡会直接放进编成格、关掉列表：
# 长按要是被当成点击，编成菜单当前那套的第 1 格就被改了、改不回来。MuMu、Mac 实测过再加进来
UPGRADE_DEVICES = ("dmm",)

LONG_PRESS_MOVE_S, LONG_PRESS_HOLD_S = 0.2, 1.3  # 原地「滑动」0.2 s 再按住 1.3 s（实机 n215 hold 1.5 s 打开详情页）
LONG_PRESS_TRIES = 3  # 长按没打开详情页时最多按几次
OPEN_WAIT_S = 6.0  # 长按后 / 点「Lv強化」后最多等这么久页面出来
READ_WAIT_S = 6.0  # 详情页 / 面板读数读不全时最多再读这么久
PANEL_RETAP_S = 3.0  # 点「Lv強化」后这么久还是详情页（点击丢了）再点一次
ANIM_WAIT_S = 4.0  # 确认后原地动画（实机约 4 s）
AFTER_CONFIRM_S = 20.0  # 确认后最多等这么久详情页显示新等级
LIST_WAIT_S = 6.0  # 「≪」后等列表回来
POLL_S = 0.5
PLUS_GAP_S = 0.35  # 连按「>」的间隔
ADJUST_ROUNDS = 3  # 按「>>」/「>」调目标等级最多几轮
CONFIRM_STABLE = 2  # 确认前要连着这么多张新截图的面板读数和核对过的一样
LEAVE_STEPS = 6  # 收尾一层层退回（面板 → 详情页 → 列表 → 编成页）最多点几下


class UpgradeStop(RuntimeError):
    """没升成、要停下：message 给人看，code 是 prepare_start 的退出码；done 是停下前已经升好的卡（要记进方案和库存）。"""

    def __init__(self, message: str, code: int = UPGRADE_FAIL_EXIT):
        super().__init__(message)
        self.message = message
        self.code = code
        self.done: list[dict] = []


@dataclass
class Item:
    card_id: str
    target: int
    level_now: int
    pt: int | None  # 主数据 totalExp 差值（hiro.brain.support_upgrade.cost）；查不到 None
    name: str | None = None

    @property
    def label(self) -> str:
        return f"「{self.name}」" if self.name and self.name != self.card_id else self.card_id


def parse_spec(spec: str) -> list[tuple[str, int]]:
    """「s_card-3-0079:40,s_card-2-0002:50」→ [(卡, 目标等级)]；写错抛 ValueError。"""
    out = []
    for part in (p.strip() for p in str(spec).split(",")):
        if not part:
            continue
        cid, sep, lv = part.rpartition(":")
        if not sep or not cid or not lv.strip().isdigit() or not 1 <= int(lv) <= 60:
            raise ValueError(f"升级参数写错了：{part!r}（要写成 卡:目标等级）")
        out.append((cid.strip(), int(lv)))
    return out


def pt_short_message(need: int, have: int) -> str:
    return f"支援卡强化 Pt 不够：要 {need:,}，持有 {have:,}"


class _Flow:
    def __init__(self, dev: Device, *, read_list, read_detail, read_panel, read_title, clock: Callable[[], float]):
        self.dev = dev
        self.read_list = read_list
        self.read_detail = read_detail
        self.read_panel = read_panel
        self.read_title = read_title
        self.clock = clock
        self.list_open = False
        self.verified: dict | None = None  # 回读核对通过、还没回到列表的这张卡（回列表时停下也要算升好了）
        self.last: tuple = (None, [])  # poll 最后看到的一帧（截图, 文字）

    # ---------------------------------------------------------------- 看画面
    def look(self):
        img = self.dev.shoot()
        texts = self.dev.ocr(img) if self.dev.ocr is not None and img is not None else []
        return img, texts

    def poll(self, pred, timeout: float):
        """按真实时间等 pred(img, texts) 给出非 None；超时返回 None（最后一帧存进 self.last）。"""
        deadline = self.clock() + timeout
        while True:
            img, texts = self.look()
            self.last = (img, texts)
            if (v := pred(img, texts)) is not None:
                return v
            if self.clock() >= deadline:
                return None
            self.dev.sleep(POLL_S)

    def guard_jewel(self, texts) -> None:
        """画面上有「ジュエル」：点キャンセル（认得出的话）、停下。"""
        hit = su.jewel_prompt(texts)
        if hit is None:
            return
        if hit:
            self.dev.click(*hit)
            self.dev.sleep(1.0)
        raise UpgradeStop(
            "升级支援卡时出现了要花ジュエル的框（升级只该花 Pt），已点キャンセル，没有升级；请到游戏里看一下"
        )

    # ---------------------------------------------------------------- 详情页
    def open_detail(self, tile: dict, item: Item) -> dict:
        """长按列表里的卡打开详情页，读到 Lv a/上限 为止。打不开（重按 LONG_PRESS_TRIES 次）或读不出等级就停。"""
        for attempt in range(LONG_PRESS_TRIES):
            x, y = tile["center"]
            self.dev.swipe(x, y, x, y, LONG_PRESS_MOVE_S, LONG_PRESS_HOLD_S)
            if self.poll(lambda img, t: True if su.is_detail(t) else None, OPEN_WAIT_S):
                break
            # 再按前重截一张：详情页可能刚好在等待截止后才出来，按旧画面再按会落在详情页的按钮上（Lv強化 / 上限解放）
            img, texts = self.last = self.look()
            if su.is_detail(texts):
                self.dev.snap(img, f"upgrade-longpress-late-{item.card_id}")
                raise UpgradeStop(
                    f"长按{item.label}后详情页过了 {OPEN_WAIT_S:g} 秒才出来，为免按到详情页上的按钮没有再按，没有升级"
                )
            r = self.read_list(img) if img is not None else None
            if r is None:
                self.dev.snap(img, f"upgrade-longpress-lost-{item.card_id}")
                self.list_open = False  # 不知道停在哪：收尾时不盲点
                raise UpgradeStop(
                    f"长按{item.label}后画面既不是详情页也不是选择列表，没有升级；请到游戏里看一下编成有没有被改"
                )
            again = find_support_tile(r.get("cards") or [], item.card_id)
            if again is None:  # 列表还在滚 / 认错了：不按旧坐标再按（可能按到别的卡）
                self.dev.snap(img, f"upgrade-longpress-tile-lost-{item.card_id}")
                raise UpgradeStop(f"长按{item.label}没打开详情页，回到列表后这一屏找不到这张卡了，没有升级")
            tile = again
            logger.info("升级支援卡：长按%s没打开详情页，再按一次（第 %d 次）", item.label, attempt + 2)
        else:
            raise UpgradeStop(f"长按{item.label} {LONG_PRESS_TRIES} 次都没打开详情页，没有升级")
        d = self.poll(
            lambda img, t: r if (r := self.read_detail(img, t)) is not None and r.get("level") is not None else None,
            READ_WAIT_S,
        )
        if d is None:
            self.dev.snap(self.last[0], f"upgrade-detail-unread-{item.card_id}")
            raise UpgradeStop(f"{item.label}的详情页读不出等级，没有升级")
        seen: dict = {}

        def same_card(img, t):
            ok, seen["name"] = self.read_title(img, t, item.name or "")
            return True if ok and su.is_detail(t) else None

        if self.poll(same_card, READ_WAIT_S) is None:
            self.dev.snap(self.last[0], f"upgrade-detail-other-card-{item.card_id}")
            what = f"「{seen['name']}」" if seen.get("name") else "读不出卡名"
            why = f"长按打开的详情页是{what}，不是{item.label}（可能按到了旁边的卡），没有升级"
            self.back_to_list(why)
            raise UpgradeStop(why)
        return d

    def back_to_list(self, why: str = "") -> None:
        """详情页点「≪」回列表。点之前重截一张核对还是详情页，不是就不点、停下（why 写在说明前面）。"""
        img, texts = self.last = self.look()
        if not su.is_detail(texts):
            self.dev.snap(img, "upgrade-back-not-detail")
            lead = f"{why}；" if why else ""
            raise UpgradeStop(f"{lead}要点「≪」回列表时画面已经不是详情页，没有点；请到游戏里看一下")
        self.dev.click(*su.DETAIL_BACK)
        if self.poll(lambda img, t: self.read_list(img), LIST_WAIT_S) is None:
            raise UpgradeStop("从详情页点「≪」没回到选择列表；请到游戏里看一下")

    # ---------------------------------------------------------------- 面板
    def panel_read(self, ok=lambda p: True) -> dict | None:
        """读面板直到读数全（等级、持有、消耗）且 ok(读数)；读不全时返回这一次调用里读到的（可能不全），
        但只在这一轮最后一帧仍是面板时才返回——最后一帧已经不是面板（点击晚生效、面板随后收起）就返回 None，
        不拿这一轮早先的旧帧顶替（调用方拿到 None 就停，不在非面板画面上点面板按钮）。"""
        got: dict = {}

        def pred(img, t):
            self.guard_jewel(t)
            p = self.read_panel(img, t)
            if p is None:
                return None
            got["p"] = p
            full = p.get("capped") or None not in (p.get("from"), p.get("to"), p.get("held"), p.get("cost"))
            return p if full and ok(p) else None

        if (q := self.poll(pred, READ_WAIT_S)) is not None:
            return q
        return got.get("p") if su.is_panel(self.last[1]) else None

    def open_panel(self, item: Item) -> dict:
        self.dev.click(*su.DETAIL_UPGRADE)
        start, retapped = self.clock(), False

        def pred(img, t):
            nonlocal retapped
            self.guard_jewel(t)
            if su.is_panel(t):
                return True
            if not retapped and su.is_detail(t) and self.clock() - start >= PANEL_RETAP_S:
                retapped = True
                logger.info("升级支援卡：点「Lv強化」后还在详情页，再点一次")
                self.dev.click(*su.DETAIL_UPGRADE)
            return None

        if not self.poll(pred, OPEN_WAIT_S):
            self.dev.snap(self.last[0], f"upgrade-panel-not-open-{item.card_id}")
            raise UpgradeStop(f"{item.label}详情页点「Lv強化」没升起强化面板，没有升级")
        p = self.panel_read()
        if p is None:
            raise UpgradeStop(f"{item.label}的强化面板读不出来，没有升级")
        return p

    def cancel_panel(self) -> None:
        """点面板キャンセル前重截一张：不是面板就不点（那个位置在详情页 / 列表上可能是别的按钮），直接停下。"""
        _img, texts = self.last = self.look()
        if not su.is_panel(texts):
            raise UpgradeStop("强化面板已经不在了，没有点キャンセル，也没有升级", UPGRADE_FAIL_EXIT)
        self.dev.click(*su.PANEL_CANCEL)
        self.poll(lambda img, t: True if su.is_detail(t) else None, OPEN_WAIT_S)

    def stop_in_panel(self, message: str, code: int = UPGRADE_FAIL_EXIT) -> NoReturn:
        """面板开着时停下：先点面板キャンセル（不花 Pt），再抛 UpgradeStop。"""
        self.cancel_panel()
        raise UpgradeStop(message, code)

    def adjust(self, p: dict, item: Item, a: int, cap: int) -> dict:
        """按「>>」（目标是当前上限）或「>」把面板调到 Lv a → Lv 目标。每次点之前都要有这一轮新截图上的面板读数
        （p 来自 open_panel / 上一轮点击后的 panel_read），点击后读不到面板就停，不拿旧读数再点。"""
        for _ in range(ADJUST_ROUNDS):
            if p.get("from") is not None and p["from"] != a:
                self.stop_in_panel(f"{item.label}强化面板上是 Lv{p['from']}，详情页是 Lv{a}，对不上，没有升级")
            b = p.get("to")
            if b == item.target:
                return p
            if b is None or b > item.target or p.get("max"):
                break
            if item.target == cap:
                self.dev.click(*su.PANEL_MAX)
            else:
                for i in range(item.target - b):
                    if i:
                        self.dev.sleep(PLUS_GAP_S)
                    self.dev.click(*su.PANEL_PLUS)
            q = self.panel_read(ok=lambda q, b=b: q.get("to") != b)
            if q is None:
                lost = f"{item.label}点击后强化面板读不出来，没有升级"
                if su.is_panel(self.last[1]):
                    self.stop_in_panel(lost)
                self.dev.snap(self.last[0], f"upgrade-panel-lost-{item.card_id}")
                raise UpgradeStop(lost)  # 画面已经不是面板：不点面板キャンセル（那个位置在别的画面上可能是别的按钮）
            p = q
        self.stop_in_panel(
            f"{item.label}强化面板到不了 Lv{item.target}（停在 Lv{p.get('to')}），没有升级"
            "（Pt 可能不够，或者库存里的突破次数不对，请重扫支援卡）"
        )

    # ---------------------------------------------------------------- 一张卡
    def one(self, item: Item, rest_total: int | None) -> dict:
        """升一张卡。rest_total 不是 None 时（第一张要真正升级的卡）持有 Pt 要够「这张的消耗 + rest_total（后面的卡）」，
        这张的消耗按游戏里的实际等级算。"""
        tile, _controls = locate_support(self.dev, item.card_id, read_list=self.read_list, label=item.label)
        d = self.open_detail(tile, item)
        a, cap = int(d["level"]), int(d["cap"])
        if a == item.target:
            logger.info("升级支援卡：%s已经是 Lv%d，跳过", item.label, a)
            self.back_to_list()
            return {"support_card_id": item.card_id, "from": a, "to": a, "pt": 0, "skipped": "already"}
        if not item.level_now <= a < item.target:
            self.back_to_list()
            raise UpgradeStop(f"{STALE}：{item.label}方案里是 Lv{item.level_now}，游戏里是 Lv{a}，没有升级")
        if cap < item.target:
            self.back_to_list()
            raise UpgradeStop(
                f"{STALE}：{item.label}游戏里的等级上限是 Lv{cap}，升不到方案的 Lv{item.target}（要先上限解放），没有升级"
            )
        pt = item.pt
        if a != item.level_now:  # 玩家在游戏里手动升过一点：从实际等级接着升，消耗按主数据重算
            pt = cost_of.cost(item.card_id, a, item.target)
            if pt is None:
                self.back_to_list()
                raise UpgradeStop(
                    f"主数据查不到{item.label} Lv{a}→{item.target} 的升级消耗，没有升级（先更新游戏数据）"
                )
            logger.info(
                "升级支援卡：%s方案里是 Lv%d，游戏里已经是 Lv%d，从 Lv%d 接着升（%s Pt）",
                item.label, item.level_now, a, a, f"{pt:,}",
            )  # fmt: skip
        pt = int(pt or 0)
        p = self.open_panel(item)
        if p.get("capped"):
            logger.info("升级支援卡：%s已到当前上限（面板只有 MAX Lv%s），跳过", item.label, p.get("to"))
            self.cancel_panel()
            self.back_to_list()
            # 详情页说还没到上限、面板却说到了：读数自相矛盾，等级不记（to = None，方案和库存都不改）
            return {"support_card_id": item.card_id, "from": a, "to": None, "pt": 0, "skipped": "capped"}
        need = pt + rest_total if rest_total is not None else pt
        # 先在默认 +1 的面板上比持有 Pt：Pt 不够时「>>」可能只跳到买得起的等级、剩余可能读不出，等调完再比就成了「到不了」
        if (held := p.get("held")) is None:
            self.stop_in_panel(f"{item.label}强化面板上的持有 Pt 读不出来，没有升级")
        if held < need:
            self.stop_in_panel(pt_short_message(need, held), PT_SHORT_EXIT)
        p = self.adjust(p, item, a, cap)
        held, cost = p.get("held"), p.get("cost")
        if held is None or cost is None:
            self.stop_in_panel(f"{item.label}强化面板上的 Pt 读不出来，没有升级")
        if cost != pt:
            self.stop_in_panel(
                f"{item.label} Lv{a}→{item.target} 面板上要 {cost:,} Pt，主数据算的是 {pt:,} Pt，对不上，没有升级"
            )
        if held < need:
            self.stop_in_panel(pt_short_message(need, held), PT_SHORT_EXIT)

        def as_checked(q: dict) -> bool:
            return not q.get("capped") and (q.get("from"), q.get("to"), q.get("cost")) == (a, item.target, pt)

        # 确认前再读：连按「>」时晚到的点击会让面板在核对之后又变（确认的等级比核对过的高、花得多）。
        # 要连着两张新截图都是面板、读数都是核对过的那样才确认
        seen_q: dict = {}
        streak = {"n": 0}

        def stable(img, t):
            self.guard_jewel(t)
            r = self.read_panel(img, t)
            seen_q["q"] = r
            streak["n"] = streak["n"] + 1 if r is not None and su.is_panel(t) and as_checked(r) else 0
            return r if streak["n"] >= CONFIRM_STABLE else None

        q = self.poll(stable, READ_WAIT_S)
        if q is None:
            if not su.is_panel(self.last[1]):
                raise UpgradeStop(f"{item.label}确认前强化面板不见了，没有升级；请到游戏里看一下")
            r = seen_q.get("q") or {}
            if as_checked(r):
                self.stop_in_panel(
                    f"{item.label}确认前强化面板没有连着 {CONFIRM_STABLE} 次读到核对过的 Lv{a}→{item.target}、"
                    f"{pt:,} Pt，没有升级"
                )
            self.stop_in_panel(
                f"{item.label}确认前再读强化面板是 Lv{r.get('from')}→{r.get('to')}、消耗 {r.get('cost')}，"
                f"和核对过的 Lv{a}→{item.target}、{pt:,} Pt 不一样，没有升级"
            )
        logger.info(
            "升级支援卡：%s Lv%d → Lv%d，花 %s Pt（持有 %s）", item.label, a, item.target, f"{cost:,}", f"{held:,}"
        )
        self.dev.click(*su.PANEL_CONFIRM)
        self.dev.sleep(ANIM_WAIT_S)

        hits = {"n": 0}

        def upgraded(img, t):
            """详情页连着两次读到目标等级才算（动画那几帧头部已经是新等级，等动画放完、读数稳了再走）。"""
            self.guard_jewel(t)
            r = self.read_detail(img, t)
            hits["n"] = hits["n"] + 1 if r is not None and r.get("level") == item.target else 0
            return r if hits["n"] >= 2 else None

        if self.poll(upgraded, AFTER_CONFIRM_S) is None:
            self.dev.snap(self.last[0], f"upgrade-verify-fail-{item.card_id}")
            r = self.read_detail(*self.last) if self.last[0] is not None else None
            seen = f"Lv{r['level']}" if r and r.get("level") is not None else "读不出"
            raise UpgradeStop(
                f"点了「Lv強化」后{item.label}的详情页是 {seen}，不是 Lv{item.target}："
                "Pt 可能已经花了，请到游戏里看一下，再重扫支援卡"
            )
        logger.info("升级支援卡：%s已升到 Lv%d，回读核对通过", item.label, item.target)
        # 存一帧回读通过的详情页留底（N278 PR 6）：以后翻看升到 Lv20 / Lv40 时有没有事件解放提示框。只存帧，不点
        self.dev.snap(self.last[0], f"upgrade-ok-{item.card_id}")
        res = {"support_card_id": item.card_id, "from": a, "to": item.target, "pt": cost}
        self.verified = res  # 先记下：点「≪」回列表时停下，这张也已经升好（CodeRabbit #549）
        self.back_to_list()
        return res

    # ---------------------------------------------------------------- 收尾
    def leave(self) -> bool:
        """一层层退出：面板キャンセル → 详情页「≪」→ 列表キャンセル（绝不点決定）。退出了列表返回 True；
        认不出画面时不盲点，返回 False。"""
        if not self.list_open:
            return True
        for _ in range(LEAVE_STEPS):
            img, texts = self.look()
            hit = su.jewel_prompt(texts)
            if hit is not None:
                if not hit:
                    return False
                self.dev.click(*hit)
            elif su.is_panel(texts):
                self.dev.click(*su.PANEL_CANCEL)
            elif su.is_detail(texts):
                self.dev.click(*su.DETAIL_BACK)
            elif (r := self.read_list(img)) is not None:
                self.dev.click(*r["controls"]["cancel"])
                self.dev.sleep(1.0)
                if self.read_list(self.dev.shoot()) is None:
                    self.list_open = False
                    logger.info("升级支援卡：已点キャンセル离开选择列表（没点決定，编成不变）")
                    return True
                continue
            else:
                self.dev.snap(img, "upgrade-leave-unknown")
                return False
            self.dev.sleep(1.0)
        return False


def upgrade(
    dev: Device,
    items: list[Item],
    *,
    open_list: Callable[[], object],
    read_list,
    read_detail=su.read_detail,
    read_panel=su.read_panel,
    read_title=su.detail_title,
    clock: Callable[[], float] = monotonic,
) -> list[dict]:
    """按顺序把 items 升到目标等级。返回每张卡的结果 [{support_card_id, from, to, pt, skipped?}]。
    open_list()：进支援卡「選択」列表（不改编成）。停下抛 UpgradeStop（.done 是已经升好的卡，说明里也写出来）。"""
    if not items:
        return []
    if missing := [i.label for i in items if i.pt is None]:
        raise UpgradeStop(f"主数据查不到{'、'.join(missing)}的升级消耗，没有升级（先更新游戏数据）")
    if missing := [i.label for i in items if not i.name]:
        raise UpgradeStop(f"查不到{'、'.join(missing)}的卡名，没法核对长按打开的是哪张卡，没有升级（先更新游戏数据）")
    flow = _Flow(
        dev, read_list=read_list, read_detail=read_detail, read_panel=read_panel, read_title=read_title, clock=clock
    )
    done: list[dict] = []
    try:
        try:
            open_list()
        except FormationWriteError as e:
            raise UpgradeStop(f"升级支援卡：{e}，没有升级") from e
        flow.list_open = True
        checked = False
        for k, item in enumerate(items):
            rest = None if checked else sum(int(i.pt or 0) for i in items[k + 1 :])
            flow.verified = None
            try:
                res = flow.one(item, rest)
            except FormationWriteError as e:  # 列表里没找到卡（locate_support 已经点了キャンセル）、列表中途消失
                flow.list_open = False
                raise UpgradeStop(f"升级支援卡：{e}，没有升级{item.label}") from e
            flow.verified = None
            done.append(res)
            checked = checked or not res.get("skipped")
    except UpgradeStop as e:
        if flow.verified is not None:
            done.append(flow.verified)
        e.done = done
        labels = {i.card_id: i.label for i in items}
        if ups := [d for d in done if not d.get("skipped")]:
            got = [f"{labels.get(d['support_card_id'])}Lv{d['from']}→{d['to']}（{int(d['pt']):,} Pt）" for d in ups]
            e.message += f"（停下前已经升好：{'、'.join(got)}）"
        try:
            left = flow.leave()
        except Exception as e2:  # 收尾时设备又出错：新异常也带上 done（调用方先记进方案和库存，d23553b 12-10）
            with contextlib.suppress(AttributeError):
                e2.done = done  # pyright: ignore[reportAttributeAccessIssue]
            raise
        if not left:
            e.message += "（没能退出支援卡选择列表，没点決定；请到游戏里点キャンセル）"
        raise
    except Exception as e:
        # 设备断了、被接管等：照原样往上抛，但带上已经升好的卡（调用方先记进方案和库存，CodeRabbit #549）
        if flow.verified is not None:
            done.append(flow.verified)
        with contextlib.suppress(AttributeError):
            e.done = done  # pyright: ignore[reportAttributeAccessIssue]
        raise
    try:
        left = flow.leave()
    except Exception as e:  # 全部升好后退出列表时设备出错：带上 done 往上抛
        with contextlib.suppress(AttributeError):
            e.done = done  # pyright: ignore[reportAttributeAccessIssue]
        raise
    if not left:
        e = UpgradeStop("支援卡升好了，但没能退出支援卡选择列表（没点決定）；请到游戏里点キャンセル后重新开局")
        e.done = done
        raise e
    return done
