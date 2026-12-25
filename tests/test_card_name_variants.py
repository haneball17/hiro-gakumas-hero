"""卡名里的异体 / 旧字形（识别效率 goal 12-08）：Mac 回忆扫描「アノマリー · 初」第 1 页 [0,1] 每次都是 card_unread——
OCR 把「潜在能力」读成「潛在能力」（U+6F5B 旧字形），主数据查不到；4 个字错 1 个、相似度 0.75 不够模糊匹配的 0.80。
流水线还为它每次补读一格约 17 秒，补完照样认不出。卡名统一走一份异体表（和偶像卡名 N132 那份合并）。"""

from hiro.vision.deck import _dash_key, card_from_name

import pytest


def test_dash_key_folds_known_variants():
    assert _dash_key("潛在能力") == _dash_key("潜在能力")
    assert _dash_key("仮装狂騷曲") == _dash_key("仮装狂騒曲")  # N132 偶像卡名那份也在这里
    # 12-10「姫崎莉波」读成「姬」（#538 角色名走 _FOLD）；卡名里的「姫」同样会读错，卡名这条路也统一（#538 review）
    assert _dash_key("騎士とおてんば姬") == _dash_key("騎士とおてんば姫")


def test_idol_title_key_folds_hime():
    from hiro.produce import idol_scan

    assert idol_scan._title_key("お姬様") == idol_scan._title_key("お姫様")


@pytest.mark.master
def test_memory_card_name_with_old_glyph_resolves():
    assert card_from_name("潛在能力") == {"card_id": "p_card-03-men-2_064", "name": "潜在能力", "upgrade": 0}
    assert card_from_name("潛在能力+")["upgrade"] == 1


@pytest.mark.master
def test_read_card_page_on_the_real_unread_record():
    """那一格详情 1/2 读到的原文（job 20261208-183118-a338 out.json 里 card_text）。"""
    from hiro.produce.memory_picker import read_card_page

    boxes = [("中間試験/1次オーディション後に獲得", 0.99, (20, 190, 500, 210)), ("潛在能力", 0.98, (20, 230, 300, 255))]
    assert read_card_page(boxes)["card"]["card_id"] == "p_card-03-men-2_064"


def test_idol_scan_uses_the_shared_table():
    from hiro.produce import idol_scan
    from hiro.vision import deck

    assert idol_scan._VARIANTS is deck.CHAR_VARIANTS


def test_zou_variant_in_drink_effect_prefix():
    """12-15 SIMD：pdrink_max 被视口切掉的最后一行只露出「パラメータ上昇量增加」，「増」读成简体「增」。
    前缀「パラメタ上昇量增加」9 字错 1 字，相似度 0.889 < PREFIX_MIN（0.9），候选为空。归一后照常给出两个候选。"""
    from hiro.vision import items
    from hiro.vision.textnorm import contains

    assert items._norm_effect("パラメータ上昇量增加") == items._norm_effect("パラメータ上昇量増加")
    assert contains("パラメータ上昇量增加", "上昇量増加")


@pytest.mark.master
def test_zou_variant_cut_row_candidates():
    from hiro.vision import items

    assert items._drinks_by_prefix("パラメータ上昇量增加") == items._drinks_by_prefix("パラメータ上昇量増加") != []
