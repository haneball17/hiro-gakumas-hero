"""偶像之路跑一段（新主循环 hiro.runtime）：列表 → 层选择 → 编成 → 考试 → 结果 →（重试 / 下一层 / 停）。

第一次实机的范围（协调 11-14）：只打「当前最前沿」那一层；编成保持现状（决策要换编成就停下报告）；考试走 run_exam + bench 中转层；
结果页按 hiro.runtime.tower.TowerRun 的规则重试或往下走；打完 --layers 层就停（缺省 1）。

    PYTHONPATH=src python -m hiro.runtime.tower_play --idol-name 月村手毬 [--layers 1] [--no-llm] [--trace <名>]

规矩同 H.I.F：おまかせ 不点；再挑戦确认框有消耗字样（hiro.runtime.tower.DIALOG_WORDS）就停，同一批词也交 GuardedDevice 拦；
认不出 / 卡住按 Runtime 看门狗停机。编成页读到的回合数 / 倍率 / 体力 / 牌组写进 HIRO_TOWER_LOADOUT（gkms.exam_loadout.v1），
bench 中转层（8a3a1e7）按它给出牌算法出偶像之路的观测。

loadout 另存一份到 hiro.runtime.tower_cache（按 tower_id + 层）：「同じ編成で再挑戦」不经过编成页，从结果页 / 名次页 /
再挑戦确认页 / 考试中起跑时读这一份。每场考完从 trace 的手牌变化推出抽牌顺序，连同名次页的对手分数按编成签名存下
（只给偶像之路同编成重试用）。
"""

from __future__ import annotations

import argparse
import json
import logging
import os
from pathlib import Path
from types import SimpleNamespace

from hiro import outcome
from hiro.devices.base import DeviceError
from hiro.loop.errors import HandBack, ResumeBlocked
from hiro.runtime import nav, tower_cache
from hiro.runtime.loop import DONE, STAY, Outcome
from hiro.runtime.tower import DIALOG_WORDS, MAX_TRIES, TowerRun

logger = logging.getLogger(__name__)

TOWER_NO = "tower_001"  # 目前只有一座塔（主数据 Tower 表）；tower_id = tower_001-<偶像代号>
END = Outcome("end", "偶像之路打完设定的层数")  # 处理器返回它：Runtime.run 正常结束
PARTIAL_WAIT_S = 10.0  # 再挑戦确认框按钮没读全（弹出 / 淡出中）时最多等这么久再停
# 层选择页换层（g7 11-17：打完 17 层回到层选择页，居中的还是 17 层、已三星，原来直接停）。页面是竖排的，高层在上，
# 居中那层放大，滑完会吸附到某一层。每次滑一下、读居中层号，按实际挪了几层校准每层的滑动距离（闭环，不靠固定像素）。
NAV_X = 470  # 层节点那一列（左边 x<220 是信息栏）
NAV_UP_Y, NAV_DOWN_Y = 380, 900  # 看更高的层：手指从上往下拖；看更低的层：从下往上拖（起点都避开「挑戦する」y≈985）
NAV_PX0, NAV_PX_MIN, NAV_PX_MAX = 170.0, 80.0, 420.0  # 每层的滑动距离：初值和上下限（实机帧上层节点间距约 200 px）
NAV_SWIPE_MAX = 520
NAV_SWIPE_S, NAV_HOLD_S = 0.5, 0.3  # 慢滑 + 终点停住，不带惯性
NAV_SETTLE_S = 1.5  # 滑完等吸附
NAV_MAX_MOVES = 30
RESULT_REDO_S = 10.0  # 同一场考试的结果页过了这么久还在（点击没生效）：照上次的结论再点一次，不再计数
ACT_WAIT_S = 5.0  # 层选择页 / 过关名次页点过一次后，页面没换就等这么久再点（实机：挑戦する 2 秒点了 4 次、同一张名次页记了两次，协调 11-15）


def idol_code(name: str | None) -> str | None:
    """画面上的偶像名（「月村手毬」）→ 主数据 Character.id（ttmr）。"""
    from hiro import master

    if not name:
        return None
    key = name.replace(" ", "").replace("　", "")
    row = next(iter(master.rows("SELECT id FROM Character WHERE lastName || firstName = ?", key)), None)
    return row[0] if row else None


def _title_key(t: str) -> str:
    """卡名比较用：NFKC、去空白、小写，l / I / 1 和 O / 0 当成一样（OCR 常把 Howling 读成 HowIing）。"""
    import unicodedata

    k = unicodedata.normalize("NFKC", t or "").replace(" ", "").replace("\u3000", "").lower()
    return k.translate(str.maketrans({"i": "l", "1": "l", "|": "l", "0": "o"}))


TITLE_MATCH_MIN = 0.85  # 卡名相似度门槛（difflib）：低于它、或前两名差不到 0.05 就不认


def idol_card_id(title: str | None, code: str | None) -> str | None:
    """偶像卡名（「一匹狼」）+ 偶像代号（ttmr）→ IdolCard.id（i_card-ttmr-2-000）；查不到 None。
    N196（12-03 Windows）：「Howling over the World」读出来空格 / 字母差一点，一字不差的查法查不到：先精确，
    再按规整后的卡名比，最后在这个偶像的卡里按相似度找唯一最像的一张。"""
    from difflib import SequenceMatcher

    from hiro import master

    if not title or not code:
        return None
    row = next(
        iter(master.rows("SELECT id FROM IdolCard WHERE name = ? AND characterId = ?", title.strip(), code)), None
    )
    if row:
        return row[0]
    cands = list(master.rows("SELECT id, name FROM IdolCard WHERE characterId = ?", code))
    want = _title_key(title)
    exact = [cid for cid, name in cands if _title_key(name) == want]
    if len(exact) == 1:
        return exact[0]
    scored = sorted(((SequenceMatcher(None, want, _title_key(name)).ratio(), cid) for cid, name in cands), reverse=True)
    if scored and scored[0][0] >= TITLE_MATCH_MIN and (len(scored) == 1 or scored[0][0] - scored[1][0] >= 0.05):
        logger.info("偶像之路编成：卡名「%s」按相似度认成 %s（%.2f）", title, scored[0][1], scored[0][0])
        return scored[0][1]
    return None


def idol_card_from_deck(cards: list | None, code: str | None) -> str | None:
    """牌组里这个偶像的专属技能卡（主数据 ProduceCard.originIdolCardId）→ 偶像卡 id（N196 兜底）。
    没有、对不上偶像代号、或指向这个偶像的不止一张偶像卡（证据互相冲突）都返回 None。"""
    from hiro import master

    if not cards or not code:
        return None
    found: set[str] = set()
    for entry in cards:
        cid = str(entry).split("+", 1)[0]
        row = next(iter(master.rows("SELECT DISTINCT originIdolCardId FROM ProduceCard WHERE id = ?", cid)), None)
        if row and row[0] and f"-{code}-" in str(row[0]):
            found.add(str(row[0]))
    return found.pop() if len(found) == 1 else None


def resolve_idol_card(title: str | None, code: str | None, cards: list | None) -> tuple[str | None, str]:
    """编成页的偶像卡：卡名一字不差最可信；卡名只是相似（规整 / 相似度）时要和牌组专属卡对得上，对不上信专属卡
    （主数据关系比 OCR 相似度可靠）；只有一边就用那一边。返回 (偶像卡 id, 怎么认的)（CodeRabbit #346）。"""
    from hiro import master

    if title and code:
        row = next(
            iter(master.rows("SELECT id FROM IdolCard WHERE name = ? AND characterId = ?", title.strip(), code)), None
        )
        if row:
            return row[0], "卡名"
    fuzzy = idol_card_id(title, code)
    deck = idol_card_from_deck(cards, code)
    if fuzzy and deck and fuzzy != deck:
        return deck, f"卡名相似认成 {fuzzy}，牌组专属卡指向 {deck}，按专属卡"
    if fuzzy:
        return fuzzy, "卡名相似" + ("（牌组专属卡对得上）" if deck else "")
    if deck:
        return deck, "牌组专属卡"
    return None, "认不出"


def loadout(fields: dict, tower_id: str | None, layer: int | None) -> dict:
    """编成页字段 → HIRO_TOWER_LOADOUT（gkms.exam_loadout.v1；读不到的不写，8a3a1e7 11-14）。"""
    lo = {"produce_id": "tower", "tower_id": tower_id, "layer": layer, "turns": fields.get("turns"),
          "score_bonus_permils": fields.get("score_bonus_permils"), "max_stamina": fields.get("max_stamina"),
          "idol_card_id": fields.get("idol_card_id"),
          # 编成页三属性（进考试的参数）：没有层绑定时按它和倍率反推考试设置（N243，hiro.search.tower.complete_loadout）
          "stage_params": fields.get("params")}  # fmt: skip
    return {k: v for k, v in lo.items() if v is not None}


CONTEST_TAB = (496, 1177)  # 首页底栏「コンテスト」（OCR 读不到时的位置，实机帧）
LIST_SCROLL_MAX = 3  # 路线列表往下滑找偶像的次数上限（N170）
LIST_SWIPE = (360, 1050, 360, 560)  # 往下滑一屏左右（手指从下往上拖）
LIST_SWIPE_UP = (360, 560, 360, 1050)  # 往回滑一屏（N283：回到列表顶重找）
LIST_REWIND_SWIPES = LIST_SCROLL_MAX + 1  # 回到顶往回滑几次（比往下滑的次数多一次，保证到顶）
ROAD_BUTTON = (148, 925)  # コンテスト页左下圆形按钮「アイドル / への道」（两行字，OCR 认不成一个词；协调实机给的位置）
IDLE_STOP_S = 60.0  # 偶像之路：任何页面 60 秒没有任何操作就写日志停机（g5 11-17：停在首页 4 分钟静默空转）


def _name_key(name: str | None) -> str:
    return (name or "").replace(" ", "").replace("　", "")


def find_idol(idols: list[dict], want: str) -> dict | None:
    """路线列表里找偶像：去空格后完全一致优先，再按相似度（≥ 0.75，OCR 偶尔错一个字）。"""
    from difflib import SequenceMatcher

    key = _name_key(want)
    named = [i for i in idols if i.get("name")]
    if (hit := next((i for i in named if _name_key(i["name"]) == key), None)) is not None:
        return hit
    scored = sorted(
        ((SequenceMatcher(None, _name_key(i["name"]), key).ratio(), n) for n, i in enumerate(named)), reverse=True
    )
    if scored and scored[0][0] >= 0.75:
        return named[scored[0][1]]
    if len(key) >= 3:
        # N337（12-15 MuMu job 03a1）：列表滑到底，最下面一排的名字最后一个字被右下角浮动菜单按钮挡住，SIMD 读成「篠澤店」
        # （三个字错一个，相似度 0.67）。只差一个字（替换 / 少 / 多一个）、这一屏只有这一张时认；两张都只差一个字不猜
        near = [i for i in named if _edit_distance(_name_key(i["name"]), key) <= 1]
        if len(near) == 1:
            return near[0]
    return None


def _edit_distance(a: str, b: str) -> int:
    """编辑距离（替换 / 插入 / 删除各算 1）。"""
    prev = list(range(len(b) + 1))
    for i, ca in enumerate(a, 1):
        cur = [i]
        for j, cb in enumerate(b, 1):
            cur.append(min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + (ca != cb)))
        prev = cur
    return prev[-1]


def contest_page(texts) -> bool:
    """コンテスト页（判页会判成 commu）：中间偏下的大卡片写着「コンテスト」（y≈894），左边圆形按钮写着「アイドル / への道」。"""
    return any("コンテスト" in t.text and 840 <= t.rect.center.y <= 950 for t in texts) and any(
        "への道" in t.text or "ヘの道" in t.text or t.text.strip() == "アイドル"
        for t in texts
        if t.rect.center.y < 1000
    )


def _next_button(img) -> bool:
    """画面上有「次へ」按钮（Common.ButtonNext 模板，不做 OCR）。"""
    from hiro.vision.ui_templates import tpl

    try:
        return bool(tpl("Common.ButtonNext").exists(img))
    except Exception:  # noqa: BLE001  测试替身 / 坏帧：当没有
        return False


def tower_classify(img):
    """偶像之路用的判页：コンテスト页先认出来（共用判页会把它当 commu、去点 SKIP），其余交 hiro.vision.classify。"""
    from hiro.vision.classify import PageHit, classify

    hit = classify(img)
    if hit.name == "unknown" and _next_button(img):
        from hiro.vision.pages import _texts
        from hiro.vision.tower import tower_page

        # N336（12-15 MuMu job 33c8）：过关名次页「2位」徽章 SIMD 读不到「位」，共用判页认不出，60 s 停机；
        # 偶像之路里按左栏名次标签认（共用判页不放宽：初 / N.I.A 的考试结果页长得一样）。
        # 先用「次へ」按钮模板挡一下（偶像之路夹具 48 张只在过关名次页命中），别的 unknown 帧不多做一次整帧 OCR
        if (t := tower_page(img, _texts(img), in_tower=True)) is not None and t[0] == "TOWER_RANKING":
            return PageHit("TOWER_RANKING", "page_ocr", fields=t[1])
    if hit.name in ("commu", "unknown"):
        from hiro.vision.ocr import screen_texts

        if contest_page(screen_texts(img)):
            return PageHit("TOWER_CONTEST", "ocr")
    if (
        hit.name == "DIALOG"
        and (f := hit.fields or {}).get("kind") == "produce_resume"
        and ("への道" in (f.get("title") or "") or "ヘの道" in (f.get("title") or ""))
    ):
        # D4b（11-26 04:07 实机）：日切换打断了挑战中的那一层，再进偶像之路弹「アイドルへの道再開」（リタイア / キャンセル / 再開する）。
        # 只认「再開する」：通用弹窗交给 LLM 兜底时，见到リタイア / 破棄 不敢点，60s 停机
        from hiro.vision.ocr import screen_texts

        btn = next((t.rect for t in screen_texts(img) if t.text.strip() == "再開する" and t.rect.y1 > 1000), None)
        if btn is not None:
            return PageHit("TOWER_RESUME", "ocr", fields={"resume": ((btn.x1 + btn.x2) // 2, (btn.y1 + btn.y2) // 2)})
    return hit


def _now(rt) -> float:
    import time

    clock = getattr(rt, "clock", None)
    val = clock() if callable(clock) else time.monotonic()
    return float(val) if isinstance(val, (int, float)) else time.monotonic()


def exam_over(img) -> bool:
    """偶像之路考试结束了：左上「残りターン」不见了，并且画面是考完的名次页（过关 / 不合格）或 CLEAR 结果页。
    原来只认「次へ」模板，不合格名次页没有「次へ」，run_exam 一直不退出（Mac 稳定性测试 11-14）。"""
    from hiro.vision import hif
    from hiro.vision.pages import _texts
    from hiro.vision.tower import TURNS_MIN, tower_page

    if hif._match(img, "hif_exam_remaining_turns", (0, 0, 160, 45))[0] >= TURNS_MIN:
        return False  # 还在考试（先用模板，便宜）
    page = tower_page(img, _texts(img), in_tower=True)  # N336：过关名次页「位」徽章没读到也认
    return page is not None and page[0] in ("TOWER_RANKING", "TOWER_RESULT")


def my_row(ranking: dict, idol_name: str | None) -> dict | None:
    """名次页里自己那行：按名字认（名字去空格），名字没读到用徽章名次。"""
    rows = ranking.get("rows") or []
    name = (idol_name or "").replace(" ", "")
    mine = next((r for r in rows if name and r.get("name") == name), None)
    if mine is None and ranking.get("my_rank"):
        mine = next((r for r in rows if r.get("rank") == ranking["my_rank"]), None)
    return mine


def rivals(ranking: dict, idol_name: str | None) -> list[int]:
    """名次页 → 对手分数（名次从高到低，去掉自己那行；按名字认，名字没读到用徽章名次）。有一行分数没读到返回空（不猜）。"""
    rows = ranking.get("rows") or []
    mine = my_row(ranking, idol_name)
    if mine is None:
        return []
    others = [r.get("score") for r in rows if r is not mine]
    return others if others and all(isinstance(v, int) for v in others) else []


class TowerPlay:
    """偶像之路各页面的处理器（page → handler(rt, frame, hit) -> Outcome）。core：HifCore（考试、决策、Session 都用它的）。"""

    def __init__(self, core, run: TowerRun, *, idol_name: str, layers: int, loadout_path: Path):
        self.core, self.run, self.idol_name, self.layers, self.loadout_path = core, run, idol_name, layers, loadout_path
        self.layer: int | None = None
        self.page1: dict | None = None  # 编成页第 1 页的字段（回合 / 倍率 / 体力 / 三属性）
        self.deck: dict | None = None  # 编成页第 2 页的牌组（hiro.vision.tower.read_formation_deck）
        self.done_layers = 0
        self.finished = False
        self.loadout: dict | None = None  # 现在 HIRO_TOWER_LOADOUT 指的那份（编成页写的，或从缓存读的）
        self.exam_draws: dict | None = None  # 刚考完那场的抽牌（tower_cache.infer_draws），名次页补上对手分数后存盘
        self._acted: tuple[str, float] | None = (
            None  # (页面, 时刻)：这一页刚点过，页面换了之前不再点（ACT_WAIT_S 后还没换才再点）
        )
        self._partial_since: float | None = None  # 再挑戦确认框按钮没读全从什么时候开始
        self._nav_reset()
        self.exam_no = 0  # 本段打过几场考试：结果页按场次只记一次
        self._handed_back_layer = None  # 考试中途交回主循环（HandBack）时所在的层：回来重进同一层时不重复计场次
        # 同上：那一场开考时的 trace 序号，重进同一层沿用（抽牌记录要从开局手牌起算）
        self._handed_back_after_seq: int | None = None
        self._counted: tuple | None = (
            None  # (场次, 结论, 时刻)：这一场的结果已经记过（g9 11-17：再挑戦确认框淡出时结果页又被认出、又记一次）
        )
        self.result_handled = False  # 这一次的结果页已经处理过（点了再挑戦 / 一覧に戻る）：等页面换了再处理下一次（实机 r2：同一张结果页处理了两次）
        if run.tower_id is None and (code := idol_code(idol_name)):
            run.tower_id = f"{TOWER_NO}-{code}"  # 没经过编成页（从名次页 / 结果页续跑）也有路线
        if run.tower_id and tower_cache.load_progress(run):
            logger.info("偶像之路：读回今天的挑战次数 %s（%s）", run.tries, tower_cache.progress_path(run.tower_id))

    # ---------------------------------------------------------------- 页面
    def on_home(self, rt, f, hit):
        """首页：点底栏「コンテスト」进コンテスト页（偶像之路入口在那里）。"""
        if self.finished:
            return END
        if self._just_acted(rt, "home"):
            return STAY
        b = next((t for t in f.texts if t.text.strip() == "コンテスト" and t.rect.center.y > 1100), None)
        pos = tuple(b.rect.center) if b is not None else CONTEST_TAB
        logger.info("偶像之路：首页 → 点「コンテスト」%s", pos)
        rt.device.tap(*pos)
        self._mark_acted(rt, "home")
        return DONE

    def on_contest(self, rt, f, hit):
        """コンテスト页：点左下「アイドルへの道」进路线列表（第一次进会有剧情，交给推进点过去）。"""
        if self._just_acted(rt, "TOWER_CONTEST"):
            return STAY
        logger.info("偶像之路：コンテスト页 → 点「アイドルへの道」%s", ROAD_BUTTON)
        rt.device.tap(*ROAD_BUTTON)
        self._mark_acted(rt, "TOWER_CONTEST")
        return DONE

    def on_list(self, rt, f, hit):
        idols = hit.fields.get("idols") or []
        idol = find_idol(idols, self.idol_name)
        if idol is None:
            from hiro.tool_device import LIST_HOLD_S

            # N170（12-03 Mac 篠澤広）：路线列表一屏只露出前两排，后面的偶像要往下滑才看得到；原来第一屏没有就停
            n = getattr(self, "_list_scrolls", 0)
            rewinding = getattr(self, "_list_rewinding", 0)
            if rewinding:
                # N283（12-08 Mac 28df）：进列表时弹新内容公告，列表在公告下面被滑了两次，公告关掉时已经滑过第一行的目标。
                # 往下滑满还没有：先往回滑到顶，从头再找一遍（拖到终点停一下再松手，同往下滑）
                self._list_rewinding = rewinding - 1
                logger.info(
                    "偶像之路：回到列表顶重找「%s」（往回滑第 %d 次）",
                    self.idol_name,
                    LIST_REWIND_SWIPES - rewinding + 1,
                )
                rt.device.swipe(*LIST_SWIPE_UP, hold=LIST_HOLD_S)
                return DONE
            if n < LIST_SCROLL_MAX:
                self._list_scrolls = n + 1
                logger.info("偶像之路：列表这一屏没有「%s」，往下滑（第 %d 次）", self.idol_name, n + 1)
                rt.device.swipe(
                    *LIST_SWIPE, hold=LIST_HOLD_S
                )  # 拖到终点停一下再松手：不带惯性，下一拍截到的是停稳的列表
                # 滑动算一次操作（同 on_layers）：返回 STAY 会按「没有操作」计时，往下滑满 + 回到顶 + 再滑一遍要 10 拍，
                # 一拍 3–6 秒（Windows CPU 跑 OCR）会撞上 60 秒没操作停机（#495 review）
                return DONE
            if not getattr(self, "_list_rewound", False):
                self._list_rewound = True
                self._list_scrolls = 0
                self._list_rewinding = LIST_REWIND_SWIPES - 1
                logger.info("偶像之路：往下滑了 %d 次没找到「%s」，回到列表顶从头再找一遍", n, self.idol_name)
                rt.device.swipe(*LIST_SWIPE_UP, hold=LIST_HOLD_S)
                return DONE
            raise ResumeBlocked(
                f"偶像之路列表里没找到「{self.idol_name}」（往下滑了 {n} 次，回到顶又找了一遍，最后读到 {[i.get('name') for i in idols]}）"
            )
        self._list_reset()
        rt.device.tap(*idol["center"])
        return DONE

    def _list_reset(self) -> None:
        """路线列表找偶像的状态从头来：找到以后、日切换后重进列表（列表回到顶）都清掉（#495 review）。"""
        self._list_scrolls, self._list_rewinding, self._list_rewound = 0, 0, False

    def _just_acted(self, rt, page: str) -> bool:
        return self._acted is not None and self._acted[0] == page and _now(rt) - self._acted[1] < ACT_WAIT_S

    def _mark_acted(self, rt, page: str) -> None:
        self._acted = (page, _now(rt))

    def _nav_reset(self) -> None:
        self.nav = {
            "seen": {},
            "start": None,
            "px": getattr(self, "nav", {}).get("px", NAV_PX0),
            "pending": None,
            "at": None,
            "moves": 0,
            "nobtn": None,
        }

    def _playable(self, stage: int, stars: int, locked: bool) -> bool:
        run = self.run
        return (not locked and stars < 3 and stage not in run.gave_up_three and run.tries.get(stage, 0) < MAX_TRIES
                and (run.max_layer is None or stage <= run.max_layer))  # fmt: skip

    def _nav_target(self) -> int | None:
        """下一个要看的层：先往上找最前沿（起点以上、第一个锁着的层以下、还没看过的最低一层），上面没有了再往下找（还没看过的最高一层）。
        层是按顺序解锁的：看到锁着的层，再往上都是锁着的；超过 max_layer 也当锁着。"""
        nv = self.nav
        seen, start = nv["seen"], nv["start"]
        cap = min([n for n, (_, locked) in seen.items() if locked] + ([self.run.max_layer + 1] if self.run.max_layer is not None else []),
                  default=None)  # fmt: skip
        top = cap if cap is not None else max(seen) + 2
        up = next((n for n in range(start + 1, top) if n not in seen), None)
        if up is not None:
            return up
        return next((n for n in range(start - 1, 0, -1) if n not in seen), None)

    def on_layers(self, rt, f, hit):
        """层选择页：居中那层能打（没锁、没三星、今天还有次数、没放弃）就点挑戦する；不能打就滑到下一个要看的层（_nav_target），
        优先往上找最前沿，最前沿锁着 / 都三星了再往下找没三星的层；哪儿都没有就停下报告。"""
        if self.finished:
            return END
        if self._just_acted(rt, "TOWER_LAYERS"):
            return STAY  # 刚点过挑戦する，下一页还没出来
        nv = self.nav
        if nv["at"] is not None and _now(rt) - nv["at"] < NAV_SETTLE_S:
            return STAY  # 刚滑过：等吸附
        fields = hit.fields
        if fields.get("idol") and fields["idol"] != self.idol_name:
            raise ResumeBlocked(f"层选择页是「{fields['idol']}」，不是要打的「{self.idol_name}」")
        if fields.get("stage") is None:
            if not fields.get("locked"):
                return STAY  # 还没读全：等下一帧
            # 12-08 Mac 5a0a：滑一下挪了两层，居中是锁着的层，灰色层号读不出——原来一直等，60 s 停机。
            # 锁着的层都在最前沿上面：先等一帧（可能还在吸附），还是读不出就往下滑一层，回到读得出层号的层再按层号走
            if not nv.get("unread"):
                nv["unread"] = True
                return STAY
            if nv["moves"] >= NAV_MAX_MOVES:
                raise ResumeBlocked(f"层选择页滑了 {nv['moves']} 次，居中还是锁着、层号读不出的层，停下报告")
            dist = int(min(NAV_SWIPE_MAX, max(NAV_PX_MIN, nv["px"])))
            logger.info("偶像之路：居中的层锁着、层号读不出（在最前沿上面），往下滑一层（拖 %d px）", dist)
            rt.device.swipe(NAV_X, NAV_DOWN_Y, NAV_X, NAV_DOWN_Y - dist, duration=NAV_SWIPE_S, hold=NAV_HOLD_S)
            nv.update(pending=None, at=_now(rt), moves=nv["moves"] + 1, unread=False, from_unread=True)
            return DONE
        nv["unread"] = False
        if fields.get("challenge") is None and nv.get("nobtn") != fields["stage"]:
            nv["nobtn"] = fields[
                "stage"
            ]  # 没有「挑戦する」（最前沿以上的层，或者按钮还没出来）：再看一帧，还没有才当锁着
            return STAY
        stage, stars, locked = int(fields["stage"]), int(fields.get("stars") or 0), bool(fields.get("locked"))
        if nv["pending"] is not None:  # 上一次滑动挪了几层：校准每层的距离
            old, dist = nv["pending"]
            moved = abs(stage - old)
            nv["px"] = (
                min(NAV_PX_MAX, nv["px"] * 1.6)
                if moved == 0
                else min(NAV_PX_MAX, max(NAV_PX_MIN, (nv["px"] + dist / moved) / 2))
            )
            nv["pending"] = None
        if nv["start"] is None:
            nv["start"] = stage
        nv["seen"][stage] = (stars, locked)
        if nv.pop("from_unread", False):
            # 读不出的锁层不进 seen：_nav_target 会一直往上找、在两层间来回滑（review 12-08）。同一层被弹回两次，
            # 说明它上面一层就是锁着的（只弹回一次可能是一下滑过了头，不记），记成锁着，往下找
            bounce = nv.setdefault("bounce", {})
            bounce[stage] = bounce.get(stage, 0) + 1
            if bounce[stage] >= 2 and stage + 1 not in nv["seen"]:
                nv["seen"][stage + 1] = (0, True)
                logger.info("偶像之路：第 %s 层上面的层两次都是锁着、层号读不出，当它锁着，往下找", stage)
        if self._playable(stage, stars, locked):
            self.layer = stage
            logger.info("偶像之路：第 %s 层（%s 星），点挑戦する", stage, stars)
            rt.device.tap(*fields["challenge"])
            self._mark_acted(rt, "TOWER_LAYERS")
            self._nav_reset()
            return DONE
        target = self._nav_target()
        seen = {n: f"{st}星{'锁' if lk else ''}" for n, (st, lk) in sorted(nv["seen"].items())}
        if target is None:
            raise ResumeBlocked(
                f"层选择页上没有能打的层（看过 {seen}；三星 / 锁着 / 今天次数用完 / 放弃三星 / 超过上限），停下报告"
            )
        if nv["moves"] >= NAV_MAX_MOVES:
            raise ResumeBlocked(f"层选择页滑了 {nv['moves']} 次还没到第 {target} 层（看过 {seen}），停下报告")
        diff = target - stage
        dist = int(min(NAV_SWIPE_MAX, max(NAV_PX_MIN, nv["px"] * abs(diff))))
        y1 = NAV_UP_Y if diff > 0 else NAV_DOWN_Y
        y2 = y1 + dist if diff > 0 else y1 - dist
        why = "锁着" if locked else "三星" if stars >= 3 else "今天次数用完 / 放弃三星 / 超过上限"
        logger.info("偶像之路：居中第 %s 层%s，滑到第 %s 层（%+d 层，拖 %d px）", stage, why, target, diff, dist)
        rt.device.swipe(NAV_X, y1, NAV_X, y2, duration=NAV_SWIPE_S, hold=NAV_HOLD_S)
        nv.update(pending=(stage, dist), at=_now(rt), moves=nv["moves"] + 1)
        return DONE

    def on_layer_info(self, rt, f, hit):
        logger.info("偶像之路层详情：%s", hit.fields.get("conditions"))
        if hit.fields.get("close"):
            rt.device.tap(*hit.fields["close"])
        return DONE

    def on_formation(self, rt, f, hit):
        """编成页：第 1 页读回合 / 倍率 / 体力 / 三属性，翻到第 2 页读牌组（亮着的卡），合起来写 HIRO_TOWER_LOADOUT，
        交 TOWER_FORMATION 决策（只给当前编成），保持就点挑戦する。"""
        from dataclasses import replace

        fields = hit.fields
        if fields.get("empty"):
            # N228：这条路线没编过成（Main / Sub 回忆都空着）。第一次实机不替用户编成、おまかせ 也不点：停下写清楚怎么办
            layer = fields.get("layer") or self.layer
            raise ResumeBlocked(
                f"偶像之路{f'第 {layer} 层' if layer else ''}的编成是空的（Main / Sub 回忆都没放）：初星助手不替你编成，也不点おまかせ。"
                "请先在游戏里给这条路线编好回忆（点中间的「編成」，或点おまかせ让游戏自动编），再重新开始偶像之路"
            )
        if fields.get("page") == 2:
            self.deck = fields.get("deck")
            if self.page1 is None:  # 直接落在第 2 页（续跑）：先翻回第 1 页读倍率 / 体力
                return self._tap(rt, fields.get("prev_page"))
        else:
            self.page1 = fields
            if self.deck is None and fields.get("next_page"):
                return self._tap(rt, fields["next_page"])  # 翻到第 2 页读牌组
        p1 = self.page1 or {}
        self.layer = p1.get("layer") or self.layer
        tower_id = f"{TOWER_NO}-{code}" if (code := idol_code(self.idol_name)) else None
        self.run.tower_id = tower_id
        p1 = dict(p1)
        card, how = resolve_idol_card(p1.get("idol_card_title"), code, (self.deck or {}).get("cards"))
        if card is not None and how != "卡名":
            logger.info("偶像之路编成：卡名读成「%s」，%s → %s", p1.get("idol_card_title"), how, card)
        if card is None:
            logger.warning(
                "偶像之路编成：认不出偶像卡（卡名读成「%s」，偶像 %s，牌组里也没有专属卡），出牌搜索开不了局、会退回 uinet",  # 不算降级：真退回时开局失败那里记
                p1.get("idol_card_title"),
                self.idol_name,
            )
        p1 = {**p1, "idol_card_id": card}
        lo = loadout(p1, tower_id, self.layer)
        if self.deck and self.deck.get("cards"):
            lo["produce_cards"] = list(self.deck["cards"])  # 基本 2 张由中转层按偶像补（8a3a1e7 069d34c）
            if self.deck.get("unread"):
                logger.warning("偶像之路编成：牌组里有 %d 张亮着但认不出，没写进 produce_cards", self.deck["unread"])
        sig = tower_cache.signature(
            lo.get("idol_card_id"), fields.get("memory_ratings") or p1.get("memory_ratings"), p1.get("params")
        )
        if sig:
            lo["formation_signature"] = sig
        self._use_loadout(lo)
        if (cached := tower_cache.save_loadout(lo)) is not None:
            logger.info("偶像之路编成存到 %s（签名 %s）", cached, sig)
        current = {"index": 0, "current": True, "memory_id": None, "params": p1.get("params"), "max_stamina": p1.get("max_stamina"),
                   "deck": lo.get("produce_cards"), "items": [], "drinks": []}  # fmt: skip
        pf = {"tower_id": tower_id, "layer": self.layer, "sub_slots": 0, "candidates": [current], "idol_card_id": p1.get("idol_card_id"),
              "shown_bonus": p1.get("score_bonus_permils"), "shown_stamina": p1.get("max_stamina")}  # fmt: skip  # idol_card_id：编成评估用（3940a9 11-15）
        d = self.core.deciders.decide("TOWER_FORMATION", replace(self.core.s.state, page_fields=pf))
        args = d.action.args or {}
        logger.info("偶像之路编成决策 ← %s：%s", d.source, d.reason)
        if args.get("main") not in (0, None) or args.get("subs"):
            raise ResumeBlocked(f"编成决策要换编成（{args}）：第一次实机不换编成，停下报告。理由：{d.reason}")
        return self._tap(rt, fields.get("challenge"))  # 保持当前编成，直接挑戦する（おまかせ 不点）

    def _use_loadout(self, lo: dict) -> None:
        self.loadout = lo
        self.loadout_path.write_text(json.dumps(lo, ensure_ascii=False), encoding="utf-8")
        os.environ["HIRO_TOWER_LOADOUT"] = str(self.loadout_path)

    def ensure_loadout(self, layer: int | None = None) -> dict | None:
        """这一进程没经过编成页（同编成重试 / 从结果页、名次页、确认页、考试中起跑）：按 tower_id + 层读缓存的 loadout，
        设 HIRO_TOWER_LOADOUT。已经有同一层的就不动；层不知道时取这条路线最近写的一份（层号也从它补上）。"""
        layer = layer or self.layer
        if self.loadout is not None and (layer is None or self.loadout.get("layer") == layer):
            return self.loadout
        lo = tower_cache.load_loadout(self.run.tower_id, layer)
        if lo is None:
            logger.warning(
                "偶像之路：%s 第 %s 层没有缓存的编成，HIRO_TOWER_LOADOUT 不设（出牌只按画面读数）",
                self.run.tower_id,
                layer,
            )
            return None
        self._use_loadout(lo)
        self.layer = self.layer or lo.get("layer")
        logger.info("偶像之路：用缓存的编成（第 %s 层，签名 %s）", lo.get("layer"), lo.get("formation_signature"))
        return lo

    def _deck_ids(self) -> dict[str, set[int]] | None:
        """这一场牌组里的卡 id → 强化值（编成页读到的 + 偶像的 2 张基本卡）。牌组没读到、或基本卡查不到（会被当成生成卡跳过，
        顺序就错了）返回 None：分不出生成卡，这场抽牌不记。"""
        cards = (self.loadout or {}).get("produce_cards")
        if not cards:
            return None
        deck: dict[str, set[int]] = {}
        for c in cards:
            cid, _, up = str(c).split("/", 1)[0].partition("+")
            deck.setdefault(cid, set()).add(int(up or 0))
        try:
            from hiro.bench_bridge.tower import master

            loadout = self.loadout or {}
            basics = master().idol_initial_cards(loadout.get("idol_card_id") or "")
        except Exception as e:  # noqa: BLE001  没有主数据
            logger.warning("偶像之路：基本卡查不到（%s），这场抽牌不记", e)
            return None
        if not basics:
            logger.warning("偶像之路：%s 的基本卡查不到，这场抽牌不记", (self.loadout or {}).get("idol_card_id"))
            return None
        for cid in basics:
            deck.setdefault(cid, set()).add(0)
        return deck

    def record_draws(self, steps_jsonl: Path, label: str, after_seq: int) -> None:
        """刚考完的那场：从 trace 的手牌变化推抽牌顺序（只留有把握的前缀），等名次页补对手分数再存。"""
        lo = self.loadout or {}
        sig, layer = lo.get("formation_signature"), lo.get("layer") or self.layer
        if not sig or not layer or not self.run.tower_id:
            logger.warning("偶像之路：编成签名 / 层号不全（%s / %s），这场的抽牌不记", sig, layer)
            self.exam_draws = None
            return
        draws, skipped, why = tower_cache.infer_draws(
            tower_cache.exam_steps(steps_jsonl, label, after_seq), self._deck_ids()
        )
        logger.info(
            "偶像之路第 %s 层抽牌：记下 %d 张、跳过生成卡 %d 张%s",
            layer,
            len(draws),
            skipped,
            f"，停在：{why}" if why else "（全程）",
        )
        self.exam_draws = {
            "tower_id": self.run.tower_id,
            "layer": layer,
            "sig": sig,
            "draws": draws,
            "skipped": skipped,
        }
        self._save_draws([])  # 先存一份；名次页读到对手分数再覆盖

    def _save_draws(self, rivals: list[int]) -> None:
        d = self.exam_draws
        if not d:
            return
        path = tower_cache.save_draws(d["tower_id"], d["layer"], d["sig"], d["draws"], rivals, d["skipped"])
        logger.info("偶像之路抽牌记录 → %s", path)

    def _tap(self, rt, pos):
        if pos is None:
            return STAY  # 按钮还没读到：等下一帧
        rt.device.tap(*pos)
        return DONE

    def on_memory_select(self, rt, f, hit):
        raise ResumeBlocked("进了回忆选择页：第一次实机不换编成，停下（回忆选择页的操作等采样后再接）")

    def on_exam(self, rt, f, hit):
        """考试：同 HifCore.on_exam_entered，只是标签按层、不走 H.I.F 的再挑戦（重试由结果页按 TowerRun 规则定）。"""
        from hiro.devices.active import device
        from hiro.exec.exam import run_exam

        core = self.core
        resumed_seq = None
        if self._handed_back_layer is None or self._handed_back_layer != self.layer:
            self.exam_no += 1
        else:
            resumed_seq = self._handed_back_after_seq
        self._handed_back_layer = None
        self._handed_back_after_seq = None
        self.ensure_loadout()
        label = f"tower-{self.layer or 'x'}"
        core.rec.log("exam_enter", image=device.screenshot(), exam=label)
        core.s.state.exam_session.label = label
        # 交回后重进同一层：沿用第一次开考的序号，别拿现在的 seq（那时手牌已是中途的，会被当成开局手牌）
        after_seq = resumed_seq if resumed_seq is not None else core.s.trace.seq

        def ended(img) -> bool:
            return exam_over(img)

        try:
            run_exam(
                core.brain,
                label,
                core.rec,
                ended,
                session=core.s,
                advisor=core.advisor,
                deciders=getattr(core, "deciders", None),
            )
        except HandBack:
            self._handed_back_layer = self.layer
            self._handed_back_after_seq = after_seq
            raise
        core.rec.log("exam_end", image=device.screenshot(), exam=label)
        try:
            self.record_draws(Path(core.s.trace.dir) / "steps.jsonl", label, after_seq)
        except Exception:  # noqa: BLE001  记录失败不影响往下打
            logger.exception("偶像之路：抽牌记录失败")
        return DONE

    def _redo_result(self, rt, fields):
        """同一场考试的结果页又出现了（确认框淡出、下面的结果页又被认出来；或者点击没生效）：不再计数。
        刚处理过 / 刚点过再挑戦确认框就等；RESULT_REDO_S 后还在，照上次的结论再点一次（再挑戦 / 一覧に戻る）。"""
        if self._counted is None:
            return STAY
        counted_no, verdict, at = self._counted
        now = _now(rt)
        if self.result_handled or self._just_acted(rt, "TOWER_RETRY_CONFIRM") or now - at < RESULT_REDO_S:
            return STAY
        pos = fields.get("retry") if verdict == "retry" else fields.get("back")
        if pos is None:
            return STAY
        logger.info(
            "偶像之路：第 %s 层这一场的结果页 %.0fs 后还在，照上次的结论（%s）再点一次，不再计数",
            self.layer,
            now - at,
            verdict,
        )
        rt.device.tap(*pos)
        self.result_handled = True
        self._counted = (counted_no, verdict, now)
        return DONE

    def on_result(self, rt, f, hit):
        if self.result_handled:
            return STAY  # 刚点过再挑戦 / 一覧に戻る，确认框 / 下一页还没出来：不再算一次
        fields = hit.fields
        if self._counted is not None and self._counted[0] == self.exam_no:
            return self._redo_result(rt, fields)  # 这一场已经记过：按考试配对，不再计数
        layer = int(fields.get("layer") or self.layer or 0)
        self.layer = layer
        self.ensure_loadout(layer)  # 同编成再挑戦不经过编成页：下一场用这一层缓存的编成
        verdict = self.run.after_result(layer, bool(fields.get("cleared")), int(fields.get("stars") or 0))
        self._counted = (self.exam_no, verdict, _now(rt))
        tower_cache.save_progress(self.run)  # 跨进程记次数：重启后「每层最多 3 次」照样管
        logger.info(
            "偶像之路第 %s 层结果：过关=%s 星=%s → %s（%s）",
            layer,
            fields.get("cleared"),
            fields.get("stars"),
            verdict,
            self.run.summary(),
        )
        if verdict == "stop":
            raise ResumeBlocked(
                f"偶像之路第 {layer} 层 {self.run.tries.get(layer)} 次都没过关，停下报告（{self.run.summary()}）"
            )
        if verdict == "retry":
            if fields.get("retry") is None:
                raise ResumeBlocked("结果页没读到「再挑戦」，停下")
            rt.device.tap(*fields["retry"])
            self.result_handled = True
            return DONE
        self.done_layers += 1
        if self.done_layers >= self.layers:
            logger.info("偶像之路：打完 %d 层，停（%s）", self.done_layers, self.run.summary())
            self.finished = True
            return END  # 停在结果页，不点（一覧に戻る 交给下一段）
        if fields.get("back") is not None:
            rt.device.tap(*fields["back"])
            self.result_handled = True
        return DONE

    def on_ranking(self, rt, f, hit):
        """考完的名次页：记下名次和各人分数（TowerRun.rankings），点「次へ」到 CLEAR 结果页（重试规则在结果页按星数走）。
        没过关（左上「不合格」，4–6 位）时没有「次へ」也没有结果页：在这一页按 TowerRun 的规则定再挑戦 / 回列表。"""
        fields = hit.fields
        if fields.get("failed"):
            return self._on_failed_ranking(rt, f, fields)
        self.result_handled = False
        if self._just_acted(rt, "TOWER_RANKING"):
            return STAY  # 刚记过、点过次へ：同一张名次页不再记一次
        layer = int(self.layer or 0)
        my_rank = fields.get("my_rank")
        if my_rank is None and (mine := my_row(fields, self.idol_name)) is not None:
            my_rank = mine.get("rank")  # N336：徽章没读到，用按名字认出的那行的名次标签
        self.run.rankings.setdefault(layer, []).append({"my_rank": my_rank, "rows": fields.get("rows")})
        logger.info("偶像之路第 %s 层名次：第 %s 名（%s）", layer, my_rank, fields.get("rows"))
        self._observe_result(f, fields, my_rank, passed=True)
        if self.exam_draws is not None:
            self._save_draws(rivals(fields, self.idol_name))
            self.exam_draws = None
        out = self._tap(rt, fields.get("next"))
        if out is DONE:
            self._mark_acted(rt, "TOWER_RANKING")
        return out

    def _observe_result(self, f, fields: dict, my_rank, *, passed: bool) -> None:
        """名次页的结算分记进 trace（scene=TOWER_EXAM_RESULT，score 为自己那行的分数）。复盘页 / 成绩摘要按结算页取这场的最终分；
        名次页原来只记在 TowerRun 里，trace 里没有结算页，最终分退回考试最后一步的画面分（N306：比名次页少 5,478）。
        不用培育的 HIF_EXAM_RESULT：它回 HIF_EXAM 要防抖，下一层 / 再挑戦的头两帧会被并进上一场（d23553b #541 review）。
        字段已经是契约字段（ready=True）；页名不登记进 FIELD_CATALOG（那是插件市场的数据来源页面允许列表，插件不该给这一页供数）。"""
        mine = my_row({**fields, "my_rank": my_rank}, self.idol_name)
        if mine is None or mine.get("score") is None:
            return  # 自己那行没认出 / 分数没读到：不猜，复盘页照旧用最后一步的分
        if my_rank is not None and mine.get("rank") is not None and mine["rank"] != my_rank:
            logger.warning(
                "偶像之路名次页：按名字认出的自己那行是第 %s 名，徽章是第 %s 名，对不上，不记结算分",
                mine["rank"],
                my_rank,
            )
            return
        entries = [{"name": r.get("name"), "score": r.get("score"), "me": r is mine} for r in fields.get("rows") or []]
        try:
            self.core.s.observe(scene="TOWER_EXAM_RESULT", img=getattr(f, "img", None), save_frame=f is not None, ready=True,
                                fields={"score": mine["score"], "rank": mine.get("rank"), "passed": passed,
                                        "entries": entries})  # fmt: skip
        except Exception:  # noqa: BLE001  记录失败不影响往下打
            logger.exception("偶像之路：结算分记录失败")

    def _on_failed_ranking(self, rt, f, fields):
        if self.result_handled:
            return STAY  # 刚点过再挑戦 / 一覧に戻る：确认框 / 下一页还没出来，不再算一次
        if self._counted is not None and self._counted[0] == self.exam_no:
            return self._redo_result(rt, fields)  # 这一场已经记过（名次也记过）：不再记
        mine = my_row({"rows": fields.get("rows")}, self.idol_name)  # 不合格页没有名次徽章：只按名字认
        my_rank = mine["rank"] if mine else None
        self.run.rankings.setdefault(int(self.layer or 0), []).append(
            {"my_rank": my_rank, "rows": fields.get("rows"), "failed": True}
        )
        logger.info("偶像之路第 %s 层不合格：第 %s 名（%s）", self.layer, my_rank, fields.get("rows"))
        self._observe_result(f, fields, my_rank, passed=False)
        if self.exam_draws is not None:
            self._save_draws(rivals({**fields, "my_rank": my_rank}, self.idol_name))
            self.exam_draws = None
        res = {
            "cleared": False,
            "layer": self.layer,
            "stars": 0,
            "retry": fields.get("retry"),
            "back": fields.get("back"),
        }
        return self.on_result(rt, None, SimpleNamespace(fields=res))

    def on_retry_confirm(self, rt, f, hit):
        """再挑戦确认框：只用免费次数（框上有消耗字样就停）；点「同じ編成で再挑戦」再点「OK」。
        点过 OK 后框还在淡出、又被认成这一页：不再处理（g5c 11-17：淡出帧上按钮没读全，原来直接停机，游戏却已经开始第 2 次挑戦，
        一场考试没人打）。按钮没读全先等（框正在弹出 / 淡出），连续 PARTIAL_WAIT_S 秒都没读全才停。"""
        if self._just_acted(rt, "TOWER_RETRY_CONFIRM"):
            return STAY
        fields = hit.fields
        self.ensure_loadout()
        if fields.get("cost"):
            raise ResumeBlocked(f"再挑戦确认框上有消耗字样「{fields['cost']}」：不点，停下")
        if fields.get("same") is None or fields.get("ok") is None:
            now = _now(rt)
            if self._partial_since is None:
                self._partial_since = now
            if now - self._partial_since < PARTIAL_WAIT_S:
                return STAY
            raise ResumeBlocked(
                f"再挑戦确认框 {now - self._partial_since:.0f}s 都没读全（同じ編成で再挑戦 / OK），不点，停下"
            )
        self._partial_since = None
        rt.device.tap(*fields["same"])  # 同编成再打（换编成等回忆选择页接上后再做）
        rt.sleep(0.5)
        rt.device.tap(*fields["ok"])
        self._mark_acted(rt, "TOWER_RETRY_CONFIRM")
        logger.info("偶像之路：再挑戦（同じ編成で再挑戦 → OK）")
        return DONE

    def on_resume(self, rt, f, hit):
        """「アイドルへの道再開」：点「再開する」接着打挑战中的那一层（只点这个；リタイア 会破弃这一层，绝不点）。"""
        if self._just_acted(rt, "TOWER_RESUME"):
            return STAY
        rt.device.tap(*hit.fields["resume"])
        self._mark_acted(rt, "TOWER_RESUME")
        logger.info("偶像之路：挑战中的关卡再開（点「再開する」）")
        return DONE

    def on_exam_page(self, rt, f, hit):
        """KAA 模板判成 EXAM 的页：偶像之路流程里是考试页（N184：自己那列红底，全局判页只认青色认不出）就照常打，
        否则和没有处理器时一样交给推进。"""
        from hiro.vision.tower import is_tower_exam_in_run

        if is_tower_exam_in_run(f.img):
            logger.info("偶像之路：考试页（自己那列不是青色底，按白框认出）")
            return self.on_exam(rt, f, hit)
        return DONE if rt.advance(rt, f, hit) else STAY

    def handlers(self) -> dict:
        def reopen(fn):
            def h(rt, f, hit):
                self.result_handled = False  # 换到别的页面了：下一次结果页照常处理
                return fn(rt, f, hit)

            return h

        hs = {"home": self.on_home, "TOWER_CONTEST": self.on_contest, "TOWER_LIST": self.on_list, "TOWER_LAYERS": self.on_layers, "TOWER_LAYER_INFO": self.on_layer_info,
                "TOWER_FORMATION": self.on_formation, "TOWER_MEMORY_SELECT": self.on_memory_select, "TOWER_EXAM": self.on_exam, "EXAM": self.on_exam_page,
                "EXAM_CARD_MOVE": self.on_exam,  # 考试里的技能卡移动选卡页（N280）：交回后重进考试，由考试循环处理
                "TOWER_RANKING": self.on_ranking, "TOWER_RESULT": self.on_result, "TOWER_RETRY_CONFIRM": self.on_retry_confirm,
                "TOWER_RESUME": self.on_resume}  # fmt: skip

        def track(page, fn):
            def h(rt, f, hit):
                if self._acted is not None and self._acted[0] != page:
                    self._acted = None  # 换到别的页面了：刚点过的那一页下次照常处理
                if page not in ("TOWER_EXAM", "EXAM", "EXAM_CARD_MOVE"):
                    # 交回后没有直接重进考试（例如到了结果页、再挑戦）：之后那一场是新的一场，照常计场次
                    self._handed_back_layer = None
                    self._handed_back_after_seq = None
                return fn(rt, f, hit)

            return h

        # 结果页和名次页自己管 result_handled（不合格名次页上直接点再挑戦，同一张页还会被认出来）
        return {k: track(k, v if k in ("TOWER_RESULT", "TOWER_RANKING") else reopen(v)) for k, v in hs.items()}


# 画面上有这些字就是偶像之路自己的页（tower_page / contest_page 用的词），判页没认出来也不回首页
TOWER_WORDS = ("コンテスト", "への道", "ヘの道", "ステージ別", "審査基準", "編成中", "編成して", "同じ編成", "残りターン", "再挑戦", "一覧に戻る", "応援/トラブル")  # fmt: skip
START_RECHECK_S = 1.0  # 开局第一帧判成 unknown：隔这么久再看一帧，还是 unknown 才当成停在别的页


def _has_tower_words(f) -> bool:
    return any(
        w in (getattr(t, "text", "") or "").replace(" ", "")
        for t in (getattr(f, "texts", None) or [])
        for w in TOWER_WORDS
    )


def _foreign_page(f):
    """这一帧是不是「停在别的页」：判页是 unknown（LOADING / commu / DIALOG / 首页 / 偶像之路各页都不算，照常交给 rt.run），
    并且画面文字也看不出偶像之路的特征。返回判页结果，不是就返回 None。"""
    hit = tower_classify(f.img)
    return hit if hit.name == "unknown" and not _has_tower_words(f) else None


def ensure_start_page(rt) -> None:
    """开局准备（N193，12-03 Windows：游戏停在「メモリー一覧」，偶像之路判页认不出、没有处理器，181 秒停机）：
    只有判页是 unknown、画面文字也看不出偶像之路的特征、隔一会儿再看一帧还是这样，才回首页（同初 / H.I.F 开局准备）；
    别的情况（首页、偶像之路各页、LOADING、commu 入口剧情、弹窗、考试 / 结果页打到一半）一律不动，照常交给 rt.run。
    回不了首页就停下（ResumeBlocked），写明停在哪页、画面上有哪些字。"""
    f = rt.drive(lambda f: f, 10.0, "偶像之路开局：看当前画面")
    if _foreign_page(f) is None:
        return
    rt.sleep(START_RECHECK_S)  # 过渡帧（加载 / 转场）可能一时认不出：再看一帧确认
    f = rt.drive(lambda f: f, 10.0, "偶像之路开局：再看当前画面")
    if (hit := _foreign_page(f)) is None:
        return
    logger.info("偶像之路开局：当前页 %s 不是首页 / 偶像之路的页，先回首页", hit.name)
    try:
        nav.goto_home(rt)
    except ResumeBlocked as e:
        words = "、".join(t.text for t in (getattr(f, "texts", None) or [])[:6])
        raise ResumeBlocked(
            f"偶像之路开局：回不到首页（{e}），停在 {hit.name} 页（画面上有：{words or '读不到字'}）"
        ) from e


def play_segment(rt, session, tp, *, start=None) -> None:
    """打到设定的层数。日切换（日本时间 5 点「日付変更」，只有「タイトルへ」）：回首页后清掉这一层打到一半的状态，
    游戏日变了就按新的一天清掉每日次数（tries / best / cleared / gave_up_three，和 tower_cache 每日记录同一约定：
    换了游戏日，重启进程读回来的也是空的），从首页重新走进偶像之路接着打（同初 / N.I.A 的 play.segment_with_date_changes，
    一段最多 MAX_DATE_CHANGES 次）。已打完的层数（done_layers）保留。"""
    from hiro.runtime import play

    day = [tower_cache.game_day()]

    def resume():
        # 日切换打断的那一场作废：结果页、再挑戦确认框、刚点过的页面、抽牌记录都从头来
        tp.result_handled, tp._acted, tp._partial_since, tp.exam_draws = False, None, None, None
        tp._list_reset()  # 路线列表找偶像也从头来：回首页再进来，列表在顶上（#495 review）
        tp._nav_reset()  # 选层搜索从头来：回首页再进来，层选择页的位置变了，之前看过的层也要按新的一天重看（CodeRabbit #96）
        today = tower_cache.game_day()
        if today != day[0]:
            run = tp.run
            run.tries.clear()
            run.best.clear()
            run.cleared.clear()
            run.gave_up_three.clear()
            logger.info("偶像之路：游戏日从 %s 换到 %s，每日次数从头算", day[0], today)
            day[0] = today

    # start（开局准备 ensure_start_page）当成这一段的「开局」交给日切换外壳：开局准备时碰上日切换，照样回首页、在次数上限内重来
    # （CodeRabbit #343：原来在外壳外面调，日切换框直接抛出去、不走恢复）
    def begin():  # 开局准备前也先对一次游戏日：日切换后在次数上限内重来时，昨天的次数不带进今天（CodeRabbit #343）
        resume()
        if start is not None:
            start()

    play.segment_with_date_changes(
        rt, session, new=begin if start else None, resume=resume, play_until=lambda: rt.run(until=lambda: tp.finished)
    )


def run(args) -> int:
    """跑一段偶像之路。返回退出码：0 打完设定的层数，3 停机交给人。"""
    from hiro.contracts import TraceWriter
    from hiro.devices import active, open_device, prepare_task_device
    from hiro.loop.session import Session
    from hiro.produce.hif import HifCore
    from hiro.runtime import play
    from hiro.runtime.loop import Runtime

    session = Session(TraceWriter(name=args.trace))
    HifCore.session, HifCore.use_llm, HifCore.llm_spec = session, not args.no_llm, args.llm
    core = HifCore(scenario="qualify", idol=None)
    if getattr(args, "reset_progress", False) and (code := idol_code(args.idol_name)):
        tower_cache.reset_progress(f"{TOWER_NO}-{code}")
        logger.warning("偶像之路：清掉了 %s 今天的挑战次数记录", args.idol_name)
    tp = TowerPlay(core, TowerRun(tower_id=None, max_layer=None), idol_name=args.idol_name, layers=args.layers,
                   loadout_path=Path(session.trace.dir) / "tower-loadout.json")  # fmt: skip
    device = open_device()
    lease = prepare_task_device(device, owner_prefix="tower")
    rt = Runtime(raw_device=device, classify=tower_classify, handlers=tp.handlers(), advance=play.advance, session=session,
                 dialog_words=DIALOG_WORDS, idle_stop_s=IDLE_STOP_S, rescue=not args.no_llm)  # fmt: skip
    active.use(rt)
    try:
        play_segment(rt, session, tp, start=lambda: ensure_start_page(rt))
        return 0
    except (ResumeBlocked, DeviceError) as e:  # 停机交给人（设备没了 / 连续空帧也是），不带着 traceback 整个崩掉
        return outcome.stop_for(e)
    finally:
        active.use(None)
        device.close()
        if lease is not None:
            lease.release()
        logger.info("偶像之路这一段：%s", tp.run.summary())
        # N196 的「搜索开局失败任务结束时再列一遍」改由结果文件汇总（hiro.outcome.degraded → 任务结果）


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="偶像之路（新主循环）")
    ap.add_argument("--idol-name", required=True, help="要打的路线的偶像名（画面上的写法，如 月村手毬）")
    ap.add_argument("--layers", type=int, default=1, help="打完几层就停（缺省 1：第一次实机只打当前最前沿一层）")
    ap.add_argument("--no-llm", action="store_true")
    ap.add_argument("--llm", default=os.environ.get("HIRO_LLM"))
    ap.add_argument("--trace", default=None)
    ap.add_argument(
        "--reset-progress",
        action="store_true",
        help="清掉这条路线今天记下的每层挑战次数（tower_cache.progress_path）再开始",
    )
    logging.basicConfig(level=logging.INFO, format="[%(asctime)s] [%(levelname)s] [%(name)s] %(message)s")
    return run(ap.parse_args(argv))


if __name__ == "__main__":
    raise SystemExit(outcome.main(main))
