"""获得演出名称栏卡名 OCR 错了不止一个字时按卡图认卡（N91，11-29 Mac N.I.A）：SIMD OCR 把「輝くキミへ+」读成「輝<キ三ヘ+」，
获得页（メモリー効果）认不出 → N.I.A 采样 15 秒后停下交人。四张回忆效果展示都要认成获得页。"""

from pathlib import Path

import cv2
import pytest

FIX = Path(__file__).with_name("fixtures") / "acquire"
KAGAYAKU = "p_card-02-act-3_050"  # 輝くキミへ


def _img(name):
    p = FIX / name
    if not p.exists():
        pytest.skip(f"没有 {name}")
    return cv2.imread(str(p))


def _bar(monkeypatch, text):
    """名称栏 OCR 打桩成实机 SIMD 的读数（RapidOCR 本来就读对，测不到这条退路）。"""
    from hiro.vision import deck

    monkeypatch.setattr(deck, "_acquire_bar_boxes", lambda *a, **k: [(text, 370)])


def test_misread_name_falls_back_to_card_art(monkeypatch):
    from hiro.vision.deck import read_acquire_popup

    img = _img("nia-memory-effect-kagayaku-simd-20261129.png")
    _bar(monkeypatch, "輝<キ三ヘ+")
    item = read_acquire_popup(img, art=False)
    assert item is not None
    assert (item["kind"], item["card_id"], item["upgrade"], item["memory_effect"]) == ("card", KAGAYAKU, 1, True)
    assert item["by_art"] is True and item["text"] == "輝<キ三ヘ+"


def test_quick_page_sees_acquire_with_misread_name(monkeypatch):
    from hiro.vision import quick

    img = _img("nia-memory-effect-kagayaku-simd-20261129.png")
    _bar(monkeypatch, "輝<キ三ヘ+")
    got = quick.quick_page(img)
    assert got is not None and got["page"] == "ACQUIRE" and got["fields"]["card_id"] == KAGAYAKU


def test_unrelated_text_without_memory_label_is_not_guessed(monkeypatch):
    """卡图认出了，但文字完全不像、画面上也没有「メモリー効果」标签：不猜。"""
    from hiro.vision import deck

    img = _img("nia-memory-effect-kagayaku-simd-20261129.png")
    _bar(monkeypatch, "ホットコーヒー")
    monkeypatch.setattr(deck, "memory_label", lambda im, *a: False)
    assert deck._item_from_art(img, "ホットコーヒー") is None


@pytest.mark.parametrize(
    "name",
    [
        "nia-memory-effect-kagayaku-simd-20261129.png",
        "nia-memory-effect-shikiri-20261129.png",
        "nia-memory-effect-minna-20261129.png",
        "nia-memory-effect-idol-20261129.png",
    ],
)
def test_memory_effect_frames_are_acquire_pages(name):
    """实机四张回忆效果展示（真实 OCR）：都认成获得页、memory_effect=True。"""
    from hiro.vision import quick

    got = quick.quick_page(_img(name))
    assert got is not None and got["page"] == "ACQUIRE" and got["fields"]["memory_effect"] is True
