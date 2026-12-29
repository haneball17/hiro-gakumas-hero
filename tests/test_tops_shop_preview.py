from hiro.brain.tops import score_setup_shop_card

import tops_samples


def test_shop_skip_is_not_declaration():
    state = tops_samples.from_formation_2()
    effects = "体力消費1 元気+8 スキルカード使用数追加+1 重複不可レッスン中1回 知チェンジ"
    for prefix in ("みずたまりスキップ+ ", ""):
        assert score_setup_shop_card(prefix + effects, state) == (0.0, "")
    preview = "アイドル宣言+ スキルカード使用数追加+1 スキルカードを2枚引く 消費体力減少1ターン"
    assert score_setup_shop_card(preview, state) == (325.0, "アイドル宣言+")
