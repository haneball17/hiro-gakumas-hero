"""历史对局样例，仅用于回归测试。"""

from hiro.brain.tops import TopsRunState


def from_formation_2(run_no: int = 6) -> "TopsRunState":
    """篠澤広 [ガラクタロード] (主回忆 20388 + メモリー編成 2) 新开一局的初始账本。"""
    return TopsRunState(
        run_no=run_no,
        section=1,
        bonus_pct=[376.8, 281.3, 249.3],
        hp=33,
        max_hp=33,
        p_points=0,
        tickets=0,
        deck=[
            {"id": "p_card-01-ido-3_215", "name": "あなたがくれた夢", "upgrade": 1, "customizations": []},
            {"id": "p_card-00-sup-3_152", "name": "夏夜に咲く思い出", "upgrade": 0, "customizations": []},
            {"id": "p_card-01-act-1_074", "name": "ペース配分", "upgrade": 0, "customizations": []},
            {"id": "p_card-01-act-3_029", "name": "成就", "upgrade": 1, "customizations": []},
            {"id": "p_card-01-men-3_036", "name": "魅惑の視線", "upgrade": 1, "customizations": []},
            {"id": "p_card-01-men-3_034", "name": "天賦の才", "upgrade": 0, "customizations": []},
        ],
        items=["pitem_01-3-313-0", "pitem_00-3-059-0", "pitem_01-3-056-0"],
        item_names=["すべてを賭けた輝き", "とろけた時間", "オーバーパワーボール"],
        drinks=[],
        lesson_retry_left=1,
        exam_retry_left=1,
    )


def seed_run5_s2_swap() -> "TopsRunState":
    """当前实机断点：Run 5 第 2 节末「スキルカード入れ替え確認」（勢い任せ → 天真爛漫++）精确账本。"""
    return TopsRunState(
        run_no=5,
        section=2,
        bonus_pct=[577.0, 282.0, 250.0],
        hp=17,
        max_hp=33,
        p_points=50,
        tickets=21,
        deck=[
            {
                "id": "p_card-01-men-2_035",
                "name": "静かな意志",
                "upgrade": 1,
                "customizations": [
                    {"id": "p_card_custom-refine_plan1-001", "count": 1},
                    {"id": "p_card_custom-refine_plan1-027", "count": 1},
                ],
            },
            {
                "id": "p_card-00-sup-3_093",
                "name": "紅葉ランニング",
                "upgrade": 1,
                "customizations": [
                    {"id": "p_card_custom-refine_plan1-001", "count": 1},
                    {"id": "p_card_custom-refine_plan1-027", "count": 1},
                ],
            },
            {
                "id": "p_card-01-ido-3_215",
                "name": "あなたがくれた夢",
                "upgrade": 1,
                "customizations": [{"id": "p_card_custom-refine_plan1-001", "count": 1}],
            },
            {
                "id": "p_card-01-men-3_036",
                "name": "魅惑の視線",
                "upgrade": 1,
                "customizations": [{"id": "p_card_custom-refine_plan1-001", "count": 1}],
            },
            {
                "id": "p_card-01-men-2_038",
                "name": "願いの力",
                "upgrade": 3,
                "customizations": [{"id": "p_card_custom-refine_plan1-001", "count": 1}],
            },
            {
                "id": "p_card-00-sup-3_046",
                "name": "光のステージ",
                "upgrade": 1,
                "customizations": [{"id": "p_card_custom-refine_plan1-001", "count": 1}],
            },
            {"id": "p_card-01-act-1_020", "name": "ハイタッチ", "upgrade": 1, "customizations": []},
            {
                "id": "p_card-01-ref-2_123",
                "name": "洗練度α",
                "upgrade": 1,
                "customizations": [{"id": "p_card_custom-refine_plan1-045", "count": 1}],
            },
            {"id": "p_card-01-ref-1_098", "name": "応用力α", "upgrade": 0, "customizations": []},
            {"id": "p_card-00-sup-3_152", "name": "夏夜に咲く思い出", "upgrade": 0, "customizations": []},
            {"id": "p_card-01-men-3_034", "name": "天賦の才", "upgrade": 0, "customizations": []},
            {"id": "p_card-01-act-1_022", "name": "準備運動", "upgrade": 0, "customizations": []},
            {"id": "p_card-01-act-1_023", "name": "勢い任せ", "upgrade": 0, "customizations": []},
            {"id": "p_card-01-act-1_023", "name": "勢い任せ", "upgrade": 0, "customizations": []},
        ],
        items=[
            "pitem_01-3-313-0",
            "pitem_00-3-059-0",
            "pitem_01-3-056-0",
            "pitem_01-1-096-refine",
            "pitem_00-3-010-0",
            "pitem_01-1-094-refine",
            "pitem_00-3-014-0",
            "pitem_01-2-141-refine",
            "pitem_01-2-143-refine",
        ],
        item_names=[
            "すべてを賭けた輝き",
            "とろけた時間",
            "オーバーパワーボール",
            "お守り",
            "天川ラーメン巡り",
            "TOPS用ファイル",
            "スカウト遮り帽",
            "絵馬（紫）",
            "TOPS辞典（紫）",
        ],
        drinks=[],
        breakthroughs=["S1:079(洗練度α套装)", "S2:023(適応力α集中+3×2)"],
        lesson_retry_left=1,
        exam_retry_left=1,
    )
