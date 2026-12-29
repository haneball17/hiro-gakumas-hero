"""TOPS 确认页右侧的初始物品和牌组。只读上半块，不混入下方的候选奖励。"""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path

from hiro import master
from hiro.vision import card_db, deck, items

import cv2
import numpy as np

CENTERS = (438, 507, 576, 646)
ROW_PITCH = 69


class UnreadableOpening(ValueError):
    """未能从画面还原开局条件，禁止凭预设开局。"""


def _art(img: np.ndarray) -> np.ndarray:
    # 费用、类别、强化标记与体力消耗盖住卡图四周，取没有角标的三个区域。
    a = cv2.resize(img, (24, 24), interpolation=cv2.INTER_AREA)
    return np.concatenate([a[2:8, 8:21].ravel(), a[8:17, 8:16].ravel(), a[17:21, 8:15].ravel()]).astype(np.float32)


@lru_cache(maxsize=1)
def _index(folder: Path) -> tuple[list[str], np.ndarray, np.ndarray]:
    keys, rows = [], []
    for path in sorted(folder.glob("*.png")):
        art = cv2.imdecode(np.fromfile(path, dtype=np.uint8), cv2.IMREAD_COLOR)
        if art is not None:
            keys.append(deck.base_asset(path.stem))
            rows.append(_art(art))
    if not rows:
        raise UnreadableOpening("技能卡图库为空，请在设置里更新游戏素材")
    matrix = np.stack(rows)
    return keys, matrix, (matrix * matrix).sum(axis=1)[:, None]


def _match(cells: list[np.ndarray]) -> list[str]:
    folder = card_db._card_dir()
    if not folder:
        raise UnreadableOpening("未安装技能卡图库，请先更新游戏素材")
    keys, matrix, sq = _index(Path(folder))
    # 取不同缩放和中心偏移的最近邻，先合并同一张卡的偶像变体，再比较次佳。
    patches = np.stack(
        [
            _art(cell[33 + dy - r : 33 + dy + r, 33 + dx - r : 33 + dx + r])
            for cell in cells
            for r in (27, 28, 29, 30)
            for dy in (-1, 0, 1)
            for dx in (-1, 0, 1)
        ]
    )
    distances = sq + (patches * patches).sum(axis=1) - 2 * (matrix @ patches.T)
    errors = np.sqrt(np.maximum(0, distances.reshape(len(keys), len(cells), -1).min(axis=2)) / matrix.shape[1])
    found = []
    for slot, scores in enumerate(errors.T, 1):
        order = scores.argsort()
        first = order[0]
        second = next((i for i in order if keys[i] != keys[first]), None)
        if second is None or scores[first] > 23 or scores[second] - scores[first] < 4:
            raise UnreadableOpening(f"无法辨认第 {slot} 张初始技能卡，请检查游戏画面或更新素材")
        found.append(keys[first])
    return found


def _upgrade(cell: np.ndarray) -> int:
    # 小图里的强化标记是红色竖笔、橙色横笔、黄色下半部。普通卡图也可能有红色。
    if deck._plus(cell) == 0:
        return 0
    r, g, b = cv2.split(cell[:, :, ::-1])
    red = (r > 220) & (g < 140) & (b < 170)
    gold = (r > 210) & (g > 155) & (b < 110)
    if red[25:31, 50:55].sum() >= 6 and gold[35:41, 50:55].sum() >= 5:
        return 1
    if deck._plus(cell) == 1:
        return 1
    raise UnreadableOpening("无法确认初始技能卡的强化状态")


def _empty(patch: np.ndarray) -> bool:
    return float(patch.std(axis=(0, 1)).max()) < 6


def read_items(img: np.ndarray) -> list[tuple[str, str]]:
    lib = items._library("pitem", 48)
    out = []
    for i, x in enumerate(CENTERS):
        y = 463
        if _empty(img[y - 25 : y + 25, x - 25 : x + 25]):
            continue
        if len(out) != i:
            raise UnreadableOpening("初始道具栏中有空缺，请等画面加载完毕")
        crops = [cv2.resize(img[y - r : y + r, x - r : x + r], (48, 48)) for r in (21, 22, 23, 24)]
        (score, key), (second, _) = max(lib.match_many(crops), key=lambda pair: pair[0][0])
        if score < items.MIN_SCORE or score - second < items.MIN_MARGIN:
            raise UnreadableOpening(f"无法辨认第 {i + 1} 个初始道具，请检查游戏素材")
        rows = master.rows("SELECT id,name FROM ProduceItem WHERE assetId = ?", key)
        plus = _upgrade(img[y - 33 : y + 33, x - 33 : x + 33])
        choices = [(str(r[0]), str(r[1])) for r in rows if str(r[1]).endswith("+") == bool(plus)]
        if len(choices) != 1:
            raise UnreadableOpening(f"第 {i + 1} 个道具存在多个版本，无法确认")
        out.append(choices[0])
    return out


def read_cards(img: np.ndarray, y: int) -> list[dict]:
    cells = []
    for i, x in enumerate(CENTERS):
        cell = img[y - 33 : y + 33, x - 33 : x + 33]
        if cell.shape[:2] != (66, 66):
            raise UnreadableOpening("初始卡牌区域不完整")
        if _empty(cell[6:-6, 6:-6]):
            continue
        if i != len(cells):
            raise UnreadableOpening("初始技能卡中有空缺，请等待加载")
        cells.append(cell)
    if not cells:
        raise UnreadableOpening("未读到初始技能卡")
    cards = []
    for asset, cell in zip(_match(cells), cells, strict=True):
        card = master.card_by_asset(asset)
        up = _upgrade(cell)
        if card is None or master.card(card._id, up) is None:
            raise UnreadableOpening("缺少初始技能卡的主数据，请先更新游戏数据")
        cards.append({"id": card._id, "name": card.name, "upgrade": up, "customizations": []})
    return cards


def read_opening(top: np.ndarray, bottom: np.ndarray, minimum: int) -> tuple[list[dict], list[tuple[str, str]]]:
    """拖到初始牌组末尾后，用首行重叠区域测位移，没滑动或中途换页均拒读。"""
    if top.shape != (1280, 720, 3) or bottom.shape != top.shape:
        raise UnreadableOpening("无法识别 TOPS 确认页尺寸")
    match = cv2.matchTemplate(bottom[400:610, 407:676], top[542:598, 407:676], cv2.TM_CCOEFF_NORMED)
    _, score, _, (_, off) = cv2.minMaxLoc(match)
    first_y = 400 + off + 28
    if score < 0.90 or first_y + ROW_PITCH + 30 > 629:
        raise UnreadableOpening("初始技能卡没有完整显示，无法确认滚动位置")
    cards = read_cards(top, 570)
    if len(cards) != 4:
        raise UnreadableOpening("初始技能卡首行不完整")
    y = first_y + ROW_PITCH
    while y + 30 <= 629:
        cards.extend(read_cards(bottom, y))
        y += ROW_PITCH
    if len(cards) < minimum:
        raise UnreadableOpening(f"仅识别出 {len(cards)} 张初始技能卡，至少需要 {minimum} 张")
    return cards, read_items(top)


def selected_idol(header: str) -> str | None:
    """同一曲名有多张偶像卡。姓名与曲名同时唯一匹配才可用。"""
    import unicodedata

    def clean(value: str) -> str:
        return "".join(unicodedata.normalize("NFKC", value).split())

    text = clean(header)
    matches = [
        cid
        for cid, title, name in master.rows(
            "SELECT i.id,i.name,c.lastName || c.firstName FROM IdolCard i JOIN Character c ON i.characterId=c.id"
        )
        if title and name and clean(title) in text and clean(name) in text
    ]
    return str(matches[0]) if len(matches) == 1 else None
