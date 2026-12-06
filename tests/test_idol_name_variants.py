"""N132（12-01 Windows 账号 1 偶像卡库存）：4 张卡名 OCR 和主数据对不上、idol_card_id / 稀有度为空、开不了局：
「仮装狂騷曲」（主数据「騒」）、「ミラクルナナウ(∀°)!」（主数据「(ﾟ∀ﾟ)！」）。卡名比对时统一异体字、去标点符号；
还对不上就在同一偶像的卡里找足够像且唯一的一张。"""

from hiro.produce import idol_scan


class _Cat:
    def rows_merged(self, table):
        if table == "Character":
            return [
                {"id": "shro", "lastName": "篠澤", "firstName": "広"},
                {"id": "kcna", "lastName": "倉本", "firstName": "千奈"},
                {"id": "ssmk", "lastName": "紫雲", "firstName": "清夏"},
            ]
        return [
            {"id": "i_card-shro-3-002", "name": "仮装狂騒曲", "characterId": "shro", "rarity": "IdolCardRarity_Ssr"},
            {
                "id": "i_card-shro-3-014",
                "name": "ミラクルナナウ(ﾟ∀ﾟ)！",
                "characterId": "shro",
                "rarity": "IdolCardRarity_Ssr",
            },
            {"id": "i_card-shro-3-000", "name": "光景", "characterId": "shro", "rarity": "IdolCardRarity_Ssr"},
            {"id": "i_card-kcna-3-002", "name": "仮装狂騒曲", "characterId": "kcna", "rarity": "IdolCardRarity_Ssr"},
            {
                "id": "i_card-ssmk-3-014",
                "name": "ミラクルナナウ(ﾟ∀ﾟ)！",
                "characterId": "ssmk",
                "rarity": "IdolCardRarity_Ssr",
            },
            {
                "id": "i_card-ssmk-3-000",
                "name": "Tame-Lie-One-Step",
                "characterId": "ssmk",
                "rarity": "IdolCardRarity_Ssr",
            },
        ]


def _attach(monkeypatch, idols):
    from hiro.state import context

    monkeypatch.setattr(context, "catalog", lambda: _Cat())
    inv = {"idols": [dict(i) for i in idols]}
    idol_scan.attach_ids(inv)
    return [(i.get("idol_card_id"), i.get("rarity")) for i in inv["idols"]]


def test_real_misreads_from_windows_inventory(monkeypatch):
    got = _attach(monkeypatch, [
        {"character": "篠澤広", "title": "仮装狂騷曲"},
        {"character": "倉本千奈", "title": "仮装狂騷曲"},
        {"character": "篠澤広", "title": "ミラクルナナウ(∀°)!"},
        {"character": "紫雲清夏", "title": "ミラクルナナウ(∀°)!"},
    ])  # fmt: skip
    assert got == [("i_card-shro-3-002", "SSR"), ("i_card-kcna-3-002", "SSR"), ("i_card-shro-3-014", "SSR"),
                   ("i_card-ssmk-3-014", "SSR")]  # fmt: skip


def test_fuzzy_needs_same_idol_and_clear_winner(monkeypatch):
    # 别的偶像的卡名不拿来凑；读得太走样（不够像）留空，不猜
    got = _attach(monkeypatch, [{"character": "倉本千奈", "title": "ミラクルナナウ(∀°)!"},
                                {"character": "篠澤広", "title": "光"}])  # fmt: skip
    assert got == [(None, None), (None, None)]


def test_title_key_strips_symbols_keeps_long_dash():
    assert idol_scan._title_key("ミラクルナナウ(ﾟ∀ﾟ)！") == idol_scan._title_key("ミラクルナナウ(ﾟ∀ﾟ)!")
    assert "ー" in idol_scan._title_key("ーつ踏み出した先に")
    assert idol_scan._title_key("仮装狂騷曲") == idol_scan._title_key("仮装狂騒曲")


def test_title_key_drops_stray_combining_kana_marks():
    # 颜文字里孤立的半角浊点 / 半浊点（NFKC 合不到前一个假名上）不能留在键里
    assert idol_scan._title_key("ミラクルナナウ(ﾟ∀ﾟ)！") == idol_scan._title_key("ミラクルナナウ(∀°)!")
    assert idol_scan._title_key("ハ\u309aン") == idol_scan._title_key("パン")  # 能合成的照旧合成


def test_names_match_by_name_for_kaomoji_card(monkeypatch):
    from hiro.produce import idol_select
    from hiro.state import context

    monkeypatch.setattr(context, "catalog", lambda: _Cat())
    names = idol_select.card_names("i_card-shro-3-014")
    assert names is not None
    assert idol_select.names_match(["ミラクルナナウ(∀°)!", "篠澤広"], names)


def test_fuzzy_fallback_matches_misread_title(monkeypatch):
    """归一化后仍对不上（OCR 把「曲」读成「局」）：同一偶像里足够像、又明显领先的那张照样认出（CodeRabbit #298）。"""
    got = _attach(monkeypatch, [{"character": "篠澤広", "title": "仮装狂騒局"}])
    assert got == [("i_card-shro-3-002", "SSR")]


def test_fuzzy_rejects_tie_between_close_candidates():
    """两个候选都过了最低分、但同分（领先不到 FUZZY_MARGIN）：不猜（CodeRabbit #298）。"""
    assert idol_scan._fuzzy_title("あいうえおか", {"あいうえおき": "a", "あいうえおく": "b"}) is None
    assert idol_scan._fuzzy_title("あいうえおか", {"あいうえおき": "a", "まみむめもや": "b"}) == "a"
