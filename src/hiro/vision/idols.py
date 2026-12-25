"""偶像卡图库（编成第 1 步选偶像）：和 KAA image_db 的 idols 库同一套做法，不依赖 KAA。

图：AssetSource.game_data("idol_cards")（KAA 公开数据的 idol_cards/，<skin id>_<n>.png）。描述子：HSV 三通道各 8 档的直方图，
画面均分 3×3 共 9 块分别算、各自 cv2.normalize 后拼接（同 KAA HistDescriptor(8)）；距离：卡方 0.5·Σ(a−b)²/(a+b)
（同 KAA 的 FlatIndex CHI2）。整库第一次用时现算（几百张，约 1 秒），之后缓存。
"""

from __future__ import annotations

from functools import cache
from pathlib import Path

import cv2
import numpy as np

BINS = 8
DIM = BINS**3 * 9  # 描述子长度：3×3 块 × 每块 8³ 档


def descriptor(img: np.ndarray) -> np.ndarray:
    hsv = cv2.cvtColor(img, cv2.COLOR_BGR2HSV)
    h, w = hsv.shape[:2]
    parts = []
    for i in range(3):
        for j in range(3):
            mask = np.zeros((h, w), np.uint8)
            mask[i * h // 3 : (i + 1) * h // 3, j * w // 3 : (j + 1) * w // 3] = 255
            hist = cv2.calcHist([hsv], [0, 1, 2], mask, [BINS] * 3, [0, 180, 0, 256, 0, 256])
            parts.append(cv2.normalize(hist, hist).flatten())
    return np.concatenate(parts).astype(np.float32)


def _idol_dir() -> Path | None:
    from hiro import plugins

    src = plugins.get("asset_source")
    return src.game_data("idol_cards") if src is not None and hasattr(src, "game_data") else None


@cache
def _db() -> tuple[tuple[str, ...], np.ndarray]:
    d = _idol_dir()
    files = sorted(d.glob("*.png")) if d is not None and d.is_dir() else []
    keys, vecs = [], []
    for f in files:
        img = cv2.imread(str(f))
        if img is not None:
            keys.append(f.name)
            vecs.append(descriptor(img))
    return tuple(keys), (np.stack(vecs) if vecs else np.zeros((0, BINS**3 * 9), np.float32))


# 图库之外再比的 (键, 描述子矩阵)：记下的一览缩略图（hiro.state.idol_thumbs，N304）
Extra = tuple[tuple[str, ...], np.ndarray]


def _distances(img: np.ndarray, extra: Extra | None) -> tuple[tuple[str, ...], np.ndarray]:
    """图库（+ extra）每张图和 img 的卡方距离。extra 单独算再拼，不把整个图库矩阵复制一遍（每页要查约 100 个窗口）。"""
    keys, mat = _db()
    q = descriptor(img)
    d = 0.5 * np.sum((mat - q) ** 2 / (mat + q + 1e-10), axis=1)
    if extra is not None and extra[0]:
        ek, em = extra
        keys = keys + tuple(ek)
        d = np.concatenate([d, 0.5 * np.sum((em - q) ** 2 / (em + q + 1e-10), axis=1)])
    return keys, d


def query(img: np.ndarray, threshold: float | None = None, extra: Extra | None = None) -> tuple[str, float] | None:
    """最像的一张：(文件名, 卡方距离)；库（含 extra）是空的或距离 ≥ threshold 时 None。"""
    keys, d = _distances(img, extra)
    if not keys:
        return None
    i = int(np.argmin(d))
    return None if threshold is not None and d[i] >= threshold else (keys[i], float(d[i]))


def _card(name: str) -> str:
    """图库文件名 → 卡（去掉 _<n>.png 的卡面序号：同一张卡的几张图算一张）。"""
    return name.rsplit("_", 1)[0]


def query_margin(img: np.ndarray, extra: Extra | None = None) -> tuple[str, float, float] | None:
    """最像的一张和它领先多少：(文件名, 卡方距离, 别的卡里最近的距离)；库（含 extra）是空的 None。
    哪张都不像的格（错位、被角标盖住）各卡距离挤在一起，最小的那张只领先零点几，靠这个和真命中区分（N253）。"""
    keys, d = _distances(img, extra)
    if not keys:
        return None
    i = int(np.argmin(d))
    best = _card(keys[i])
    others = [float(v) for k, v in zip(keys, d, strict=True) if _card(k) != best]
    return keys[i], float(d[i]), min(others, default=float("inf"))
