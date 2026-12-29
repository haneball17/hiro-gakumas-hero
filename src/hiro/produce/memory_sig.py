"""回忆签名（资料库扫描设计 5.2）：增量补扫时认出「资料库里已经有的回忆」。

签名 = 技能卡编号 + 强化等级 + 四项属性 + 所有能力里出现的数字（多重集）。
- 只用前三项时，11-26 那次扫描的 405 份里有 38 组撞车（同卡、同强化、同属性），所以要加能力。
- 能力文字的 OCR 噪声大：属性词、关键词本身会读坏（ポーカル / バーカル / ごジュアル、確率→唯率、集中→果甲、好調→対調、
  ダンス→ブンス），图标读成杂字，词序被打乱，两条能力有时被读成一行。两次扫描同一格的能力文字规整后只有 193 / 405 格一致；
  按关键词集合比也只有 285 / 405。数字基本都读对，所以只取数字，并且把所有能力的数字合成一个多重集（不管怎么切行）：
  11-25 / 11-26 两次扫描（各自扣掉编成上下文的常数偏移后）398 / 405 格签名一致，一次扫描内部没有撞车。
  剩下 7 格是多读 / 少读一个数字（图标「②」读成 2 之类）或强化等级读错：认「已有」时允许数字差 1 个（KnownSet）。
- 代价：只差属性词、数字一样的两条能力（「初期ビジュアル上昇+15」和「初期ボーカル上昇+15」）分不出来；同一份回忆靠卡、强化、属性区分，
  11-26 的 405 份里没有因此撞车的。
- 缩略图指纹跨次扫描不稳定（两次只有 1 / 405 格一致），不用。
属性要是回忆本身的（从全空的回忆编成进选择页读，见设计 5.3）；不同编成上下文读到的属性不能互相比。
"""

from __future__ import annotations

import json
import re
import unicodedata
from collections import Counter

_NUM = re.compile(r"\d+(?:\.\d+)?")
_STATS = ("Vo", "Da", "Vi", "hp")


def _text(ability) -> str:
    return ability.get("text") or "" if isinstance(ability, dict) else str(ability or "")


def ability_numbers(abilities) -> list[str]:
    """所有能力文字里的数字，排好序（多重集）。"""
    return sorted(
        (n for a in abilities or [] for n in _NUM.findall(unicodedata.normalize("NFKC", _text(a)))),
        key=lambda n: (float(n), n),
    )


def _head(entry: dict) -> list:
    card = entry.get("card") or {}
    stats = entry.get("stats") or {}
    return [card.get("card_id") or entry.get("card_text"), card.get("upgrade"), [stats.get(k) for k in _STATS]]


def signature(entry: dict) -> str:
    """一份回忆的签名（精确）：卡（读不出时用卡名原文）、强化、属性、能力数字。"""
    return json.dumps([*_head(entry), ability_numbers(entry.get("abilities"))], ensure_ascii=False)


_ZERO = (0, 0, 0, 0)
LOCK_VOTES = 2  # 估偏移：一个属性差向量有这么多格投（而且比第二名多）就锁定
MIXED_RATIO = 3  # fit：第二名也有 LOCK_VOTES 票、而且票数超过第一名的这么多分之一，算片里混着两种偏移，不估


class KnownSet:
    """资料库里已有的回忆。take(entry)：在还没被认领的已有回忆里找同一份，找到就认领（同样的回忆有几份就能认几次）。
    同一份 = 卡、强化一样，属性扣掉偏移后一样，能力数字的多重集最多差 1 个（OCR 多读 / 少读一个数字）。精确一样的优先。

    偏移（N315）：选择页顶栏的属性 = 回忆本身 + 这个模式当前选中的支援卡编成的平加成（编成页顶部那排 +Vo/+Da/+Vi，N312），
    回忆编成空着也有。选中的支援编成号一变，同一份回忆两次读到的属性就差一个常数向量；一次扫描里所有片是同一个向量
    （12-07～12-10 Windows 账号 1 六次扫描逐对回放，竞争向量最多 1 格投）。offset 不给时自己估：每格把「同卡同强化、能力数字最多差 1」
    的已有回忆和它的属性差当候选投票，某个向量有 LOCK_VOTES 格投、且比第二名多，就锁定；有一格精确对上（差 0）、0 票数不比别的少时
    直接锁定 0。没锁定前 take 都不认。fit(entries) 先拿一整批读数估好（入库时用）；fit 估不出（打平、或者第二名也有 LOCK_VOTES 票
    且超过第一名的 1/MIXED_RATIO——库里那片混着两种偏移，旧版续读拼出来的）就不估，之后 take 也不再自己投票。
    offset=False：只认精确一样的。"""

    def __init__(self, entries, offset: dict | bool | None = None):
        self._left: dict[str, list[tuple[tuple, Counter]]] = {}
        for e in entries:
            key, stats = _key_stats(_head(e))
            self._left.setdefault(key, []).append((stats, Counter(ability_numbers(e.get("abilities")))))
        if offset is False:
            self._off: tuple | None = _ZERO
        elif isinstance(offset, dict):
            self._off = tuple(int(offset.get(k) or 0) for k in _STATS)
        else:
            self._off = None
        self._votes: Counter = Counter()
        self._match: dict = {}  # 逐格投票时每个偏移的「格 ↔ 已有回忆」匹配（见 _vote）
        self._fitted = False

    @property
    def offset(self) -> dict | None:
        """这次读数 − 资料库读数（每项属性）；还没估出来是 None。"""
        return None if self._off is None else dict(zip(_STATS, self._off))

    def fit(self, entries) -> KnownSet:
        """用一整批读数估偏移（不认领）。已经有偏移的不变。"""
        if self._off is None:
            votes: Counter = Counter()
            match: dict = {}
            for e in entries:
                key, stats = _key_stats(_head(e))
                self._vote(votes, match, self._candidates(key, stats, Counter(ability_numbers(e.get("abilities")))))
            top = votes.most_common(2)
            mixed = len(top) == 2 and top[1][1] >= LOCK_VOTES and top[1][1] * MIXED_RATIO > top[0][1]
            self._off = None if mixed else _pick(votes)
            self._fitted = True
        return self

    def take(self, entry: dict) -> bool:
        key, stats = _key_stats(_head(entry))
        return self._take(key, stats, Counter(ability_numbers(entry.get("abilities"))))

    def take_signature(self, sig: str) -> bool:
        """同 take，按 signature() 的结果认（编成方案里只存了签名）。"""
        try:
            *head, nums = json.loads(sig)
            key, stats = _key_stats(head)
        except (TypeError, ValueError):
            return False
        return self._take(key, stats, Counter(nums))

    def _candidates(self, key: str, stats: tuple, nums: Counter) -> dict[tuple, list[tuple]]:
        """这格能投的偏移 → 经由哪几份已有回忆（按内容：卡、强化、属性、能力数字；能力数字最接近的排前面）。"""
        out: dict[tuple, list[tuple[int, tuple]]] = {}
        for s, n in self._left.get(key) or []:
            if (d := _diff(n, nums)) > 1:
                continue
            content = (key, s, tuple(sorted(n.items())))
            if s == stats:
                out.setdefault(_ZERO, []).append((d, content))
            elif None not in s and None not in stats:
                out.setdefault(tuple(a - b for a, b in zip(stats, s)), []).append((d, content))
        return {v: [c for _d, c in sorted(via, key=lambda x: x[0])] for v, via in out.items()}

    @staticmethod
    def _vote(votes: Counter, match: dict, cands: dict) -> None:
        """同样内容的已有回忆对同一个偏移只算一票（d23553b #579 审查及其对抗审查）：两份一模一样的新回忆经由库里同一份（或两份
        一模一样的）旧回忆投的向量只算 1 票，不然会压过真偏移。票数 = 这个偏移下「格 ↔ 已有回忆内容」二分图的最大匹配数
        （#582 审查：贪心先认最接近的，会因为读序让先来的格占掉后来的格唯一能经由的那份，少一票）；每来一格找一条增广路，
        找不到就试着把占着的格挪到它别的候选上。这个偏移见过的内容都已经配上了，就不会再有增广路，不用找。"""
        for d, via in cands.items():
            cells, owner, contents = match.setdefault(d, ([], {}, set()))
            cells.append(via)
            contents.update(via)
            if len(owner) < len(contents) and _augment(cells, owner, len(cells) - 1):
                votes[d] += 1

    def _take(self, key: str, stats: tuple, nums: Counter) -> bool:
        if self._off is None:
            if self._fitted:
                return False
            self._vote(self._votes, self._match, self._candidates(key, stats, nums))
            self._off = _pick(self._votes)
            if self._off is None:
                return False
        want = tuple(None if v is None else v - d for v, d in zip(stats, self._off))
        pool = [i for i, (s, _) in enumerate(self._left.get(key) or []) if s == want]
        if not pool:
            return False
        left = self._left[key]
        best = min(pool, key=lambda i: _diff(left[i][1], nums))
        if _diff(left[best][1], nums) > 1:
            return False
        left.pop(best)
        return True


def _augment(cells: list[list[tuple]], owner: dict, i: int) -> bool:
    """Kuhn 增广：给第 i 格找一份已有回忆内容（cells[i] 能经由的内容，按能力数字由近到远）；有空着的直接认，
    都被占着就让占着的格换一份，一路换下去。用显式栈不递归（同卡同属性的旧回忆连成长链时增广路可以很长，#582 对抗审查）。"""
    if (free := next((c for c in cells[i] if c not in owner), None)) is not None:
        owner[free] = i
        return True
    seen: set = set()
    stack, path = [(i, iter(cells[i]))], []  # path[k]：stack[k] 那格要接手的内容（现在归 stack[k + 1] 那格）
    while stack:
        cell, todo = stack[-1]
        for c in todo:
            if c in seen:
                continue
            seen.add(c)
            if (j := owner.get(c)) is None:
                owner[c] = cell
                for (k, _), taken in zip(stack, path):
                    owner[taken] = k
                return True
            path.append(c)
            stack.append((j, iter(cells[j])))
            break
        else:
            stack.pop()
            if path:
                path.pop()
    return False


def _key_stats(head) -> tuple[str, tuple]:
    card, upgrade, stats = head
    return json.dumps([card, upgrade], ensure_ascii=False), tuple(stats)


def _pick(votes: Counter) -> tuple | None:
    top = votes.most_common(2)
    if not top:
        return None
    if votes[_ZERO] and votes[_ZERO] >= top[0][1]:
        return _ZERO
    if top[0][1] >= LOCK_VOTES and (len(top) < 2 or top[0][1] > top[1][1]):
        return top[0][0]
    return None


def _diff(a: Counter, b: Counter) -> int:
    return sum(((a - b) + (b - a)).values())


_CUT = re.compile(r"…[^…【]*?(?:もっとみる|(?=【)|$)|もっとみる")  # 一处截断：「…」到「もっとみる」/ 下一条能力 / 行尾
TRUNC_HIDDEN = 2  # 画面上每处截断，后半截最多藏这么多个数字


def screen_distance(screen_abilities, numbers, *, slack: int = 1) -> tuple[int, int] | None:
    """回忆选择页读到的能力（OCR 原文）和库存记录的能力数字（numbers = ability_numbers(…)，导入的库存是主数据原文）像不像（#455）。
    画面上长能力只显示前半截（「…もっとみる」），后半截的数字看不到：每处截断最多 TRUNC_HIDDEN 个数字没读到不算差；
    「…」和「もっとみる」之间 OCR 读出的数字（图标读成「3CS」之类）不算；OCR 有时把两条能力并成一行，按截断处数。
    其余多读 / 少读的数字（图标读成数字之类）合计最多 slack 个。不像返回 None；像返回 (差几个, 少读几个)，越小越像。
    12-07 作者账号的对照（11-30 按片扫描 vs 游戏数据导出）回放结果见 docs/formation-plan.md「导入回忆库存」。"""
    texts = [unicodedata.normalize("NFKC", _text(a)).replace("...", "…") for a in screen_abilities or []]
    cut = sum(len(_CUT.findall(t)) for t in texts)
    shown = Counter(ability_numbers([_CUT.sub("…", t) for t in texts]))
    full = Counter(numbers or [])
    extra, missing = sum((shown - full).values()), sum((full - shown).values())
    cost = extra + max(0, missing - TRUNC_HIDDEN * cut)
    return None if cost > slack else (cost, missing)
