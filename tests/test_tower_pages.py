"""偶像之路页面（hiro.vision.tower + pages / classify 接入）：Mac 实机采样 12 张（11-14，协调）。"""

from pathlib import Path

import pytest

FIX = Path(__file__).parent / "fixtures" / "tower" / "pages"


def _hit(name):
    from hiro.vision.classify import classify

    import cv2

    path = FIX / name
    if not path.exists():
        pytest.skip(f"需要实机截图 tests/fixtures/tower/pages/{name}")
    h = classify(cv2.imread(str(path)))
    return h.name, {k: v for k, v in (h.fields or {}).items() if k != "_quick"}


def test_list_layers_info():
    name, f = _hit("03_list.png")
    assert name == "TOWER_LIST" and [(i["stage"], i["name"], i["progress"]) for i in f["idols"][:3]] == [
        (22, "花海咲季", "62/81"), (14, "月村手毬", "37/81"), (25, "藤田ことね", "75/81")]  # fmt: skip
    name, f = _hit("04_idol_layers.png")
    assert (
        name == "TOWER_LAYERS" and f["idol"] == "月村手毬" and f["stage"] == 15 and f["challenge"] and not f["locked"]
    )
    # 层号取居中放大那层的大数字（左栏「STAGE 15 報酬」滑动后不变）；星数是那层的三颗星；最前沿锁着时挑戦する是灰的
    for frame, stage, stars, locked in (("21_layers_after_clear.png", 15, 1, False), ("22_layers_scroll_down1.png", 13, 2, False),
                                        ("23_layers_scroll_down2.png", 10, 3, False), ("26_layers_frontier.png", 16, 0, True)):  # fmt: skip
        name, f = _hit(frame)
        assert (name, f["stage"], f["stars"], f["locked"]) == ("TOWER_LAYERS", stage, stars, locked), frame
    name, f = _hit("05_layer_info.png")
    assert name == "TOWER_LAYER_INFO" and [(c["star"], c["text"]) for c in f["conditions"]] == [
        (3, "1位でクリア"), (2, "2位以上でクリア"), (1, "3位以上でクリア")]  # fmt: skip


def test_formation_reads_loadout_fields():
    """编成页给 HIRO_TOWER_LOADOUT：回合数、三属性倍率千分比、体力上限（8a3a1e7 的 tower_context 读这个格式）。"""
    name, f = _hit("06_challenge.png")
    assert name == "TOWER_FORMATION"
    assert (f["layer"], f["turns"], f["score_bonus_permils"], f["max_stamina"]) == (15, 15, [23090, 11980, 2600], 46)
    assert f["challenge"] and f["omakase"]  # おまかせ 只记位置，处理器绝不点
    assert f["memory_ratings"] == [12075, 10773, 9978]  # 主 / サブ1 / サブ2 回忆评价值：编成签名用


def test_memory_select_result_retry_exam():
    assert _hit("07_memory_select.png")[0] == "TOWER_MEMORY_SELECT"
    name, f = _hit("09_result.png")
    assert (
        name == "TOWER_RESULT" and (f["cleared"], f["layer"], f["stars"]) == (True, 15, 1) and f["back"] and f["retry"]
    )
    name, f = _hit("10_retry_confirm.png")
    assert name == "TOWER_RETRY_CONFIRM" and f["cost"] is None and f["same"] and f["ok"]  # 没有消耗字样
    assert _hit("11_retry_started.png")[0] == "TOWER_EXAM"  # 先于 KAA 的 EXAM 模板


def test_formation_page2_reads_deck():
    """编成页第 2/2 页：亮着的卡进牌组（「重複」「制限」灰掉的跳过），右上角红「+」是强化；认不出的记 unread。"""
    name, f = _hit("38_formation_page2.png")
    assert name == "TOWER_FORMATION" and f["page"] == 2 and f["memory_ratings"] == [12075, 10773, 9978]
    d = f["deck"]
    assert [sum(c["dim"] for c in r) for r in d["rows"]] == [1, 3, 4]
    assert (
        "p_card-01-ido-2_017+1" in d["cards"]
        and "p_card-00-sup-3_027" in d["cards"]
        and len(d["cards"]) + d["unread"] == 10
    )
    assert (
        "p_card-01-act-2_032+1" in d["cards"] and d["unread"] == 0
    )  # スタンドプレー+：带等级 / 角标，卡格规则没把握，两票对一票认出


def test_ranking_page_after_exam():
    """考完的名次页（第一次实机 r1：判成 unknown，180 秒停机）：左上名次徽章、各行分数、「次へ」。"""
    name, f = _hit("40_after_r1_stop.png")
    assert name == "TOWER_RANKING" and f["my_rank"] == 3 and f["next"]
    assert [(r["rank"], r["name"]) for r in f["rows"][:3]] == [
        (1, "白草四音"),
        (2, "暁美みずき"),
        (3, "月村手毬"),
    ] and f["rows"][2]["score"] == 54009
    name, f = _hit("06_challenge.png")
    assert (f["idol_name"], f["idol_card_title"]) == ("月村手毬", "一匹狼")


def test_failed_ranking_page():
    """没过关的名次页（左上「不合格」）：没有「次へ」，再挑戦 / 一覧に戻る 在这一页；自己那行的 Pt 读成「P1」也要收。"""
    name, f = _hit("60_failed_ranking.png")
    assert name == "TOWER_RANKING" and f["failed"] and f["retry"] and f["back"] and f["next"] is None
    assert [(r["rank"], r["name"], r["score"]) for r in f["rows"][:5]] == [
        (1, "白草四音", 105438), (2, "暁美みずき", 76661), (3, "鳴海ひかり", 48593), (4, "月村手毬", 45231), (5, "高円寺レイ", 24508)]  # fmt: skip


def test_exam_over_on_ranking_not_in_exam():
    from hiro.runtime.tower_play import exam_over

    import cv2

    for name in ("60_failed_ranking.png", "40_after_r1_stop.png", "09_result.png"):
        if not (FIX / name).exists():
            pytest.skip("需要实机截图")
        assert exam_over(cv2.imread(str(FIX / name))), name
    assert not exam_over(cv2.imread(str(FIX / "11_retry_started.png")))  # 考试中


def test_perfect_result_page():
    """三星（1 位）的结果页标题是「PERFECT」不是「CLEAR」（Mac 手毬 14 层 11-15，原来判成 unknown 卡住）：照样是 TOWER_RESULT，星数 3。"""
    name, f = _hit("100_perfect_result.png")
    assert (
        name == "TOWER_RESULT" and (f["cleared"], f["layer"], f["stars"]) == (True, 14, 3) and f["back"] and f["retry"]
    )


def test_list_card_found_when_stage_sparkles():
    """g5b 11-17：手毬那张「STAGE 15」上有闪光动画，OCR 读成「STA」「¥15」，原来按 STAGE 定位整张卡漏掉 →「列表里没找到月村手毬」。
    现在按进度「x/81」定位：stage 读不到记 None，名字 / 进度 / 点击位置照样有。"""
    name, f = _hit("list-stage-sparkle-g5b.jpg")
    assert name == "TOWER_LIST"
    tm = next(i for i in f["idols"] if i["name"] == "月村手毬")
    assert tm["stage"] is None and tm["progress"] == "41/81" and 800 < tm["center"][1] < 950


def test_empty_formation_page_flagged():
    """N228（12-05 Mac 第一次进这条路线）：编成为空（Main / Sub 只有「+」、回合数是「?」）认成 TOWER_FORMATION + empty，
    处理器据此停下说明；「STAGE」「1」分成两个框时层号也要读出来。"""
    name, f = _hit("formation_empty_20261205.jpg")
    assert name == "TOWER_FORMATION" and f["empty"] is True and f["layer"] == 1 and f["challenge"]


def test_empty_formation_not_dialog_when_bar_reads_as_title(monkeypatch):
    """N228：实机帧上「審査基準」橙条被当成弹窗标题条（白字占比在门槛边上）→ 原来判 DIALOG、60 s 停机。偶像之路认得出就按偶像之路的页。"""
    import hiro.vision.pages as pages

    monkeypatch.setattr(pages, "_last", None)  # 同一帧的判页结果有缓存
    monkeypatch.setattr(
        pages, "read_dialog", lambda img: {"kind": "other", "title": "審査基準", "body": "", "danger": False, "y": 314}
    )
    name, f = _hit("formation_empty_20261205.jpg")
    assert name == "TOWER_FORMATION" and f["empty"] is True


def test_other_dialog_titles_still_dialog(monkeypatch):
    """只有标题是「審査基準」才让偶像之路判页接手；别的弹窗照旧是 DIALOG。"""
    import hiro.vision.pages as pages

    monkeypatch.setattr(pages, "_last", None)  # 同一帧的判页结果有缓存
    monkeypatch.setattr(
        pages, "read_dialog", lambda img: {"kind": "other", "title": "確認", "body": "", "danger": False, "y": 600}
    )
    assert _hit("formation_empty_20261205.jpg")[0] == "DIALOG"


def test_dialog_fallback_only_for_empty_formation(monkeypatch):
    """N228 兜底只接出战编成页：标题「審査基準」但偶像之路判页给的是别的页（结果页 / 名次页会写进度）时照旧是 DIALOG（CodeRabbit #399）。
    （12-08 起填好的编成页也接，见 test_filled_formation_not_dialog_real_frame）"""
    import hiro.vision.pages as pages
    import hiro.vision.tower as tower

    monkeypatch.setattr(pages, "_last", None)
    monkeypatch.setattr(
        pages, "read_dialog", lambda img: {"kind": "other", "title": "審査基準", "body": "", "danger": False, "y": 314}
    )
    monkeypatch.setattr(tower, "tower_page", lambda img, boxes: ("TOWER_RESULT", {"cleared": True}))
    assert _hit("formation_empty_20261205.jpg")[0] == "DIALOG"


def test_filled_formation_not_dialog_real_frame(monkeypatch):
    """12-08 Mac 偶像之路 66a1：编成已填好（Main / Sub 有回忆、10 ターン、倍率都在）的出战编成页，「審査基準」橙条同样被当成
    弹窗标题 → DIALOG；N228 只放过空编成页，这页没处理器、LLM 兜底判成「开始确认」stop，60 s 停机（早上 8fad 那次 LLM 点了挑戦する、
    loadout 读不到）。标题是「審査基準」、偶像之路判页给的是出战编成页（空的或填好的）都按编成页走。真跑 OCR / 弹窗判定。"""
    import hiro.vision.pages as pages

    monkeypatch.setattr(pages, "_last", None)
    name, f = _hit("formation-filled-dialog-mac-20261208.png")
    assert name == "TOWER_FORMATION" and not f.get("empty") and f.get("challenge") and f.get("turns") == 10


def test_formation_new_season_ocr_variants():
    """N270（12-07 Windows 偶像之路换赛季）：编成页顶部「応援/トラブル」Windows SIMD 读成「応援/トラプル」、rapidocr 读成「応援Iトラブル」，
    原来逐字比对认不出编成页，点完挑戦する后判 unknown 182 s 停机。「STAGE 26」中间带空格也要读出层号；大小写读歪（StAGe 28）不认，免得层号读错。"""
    from hiro.vision.tower import tower_page

    def boxes(support, stage):
        return [(support, (377, 11, 513, 39)), (stage, (16, 35, 148, 81)), ("16", (257, 25, 337, 83)),
                ("ターン", (257, 75, 333, 109)), ("審査基準", (217, 300, 303, 325)), ("挑戦する", (320, 1069, 439, 1108))]  # fmt: skip

    for support, stage, layer in (("応援/トラプル", "STAGE 26", 26), ("応援Iトラブル", "StAGe 28", None),
                                  ("応援/トラブル", "STAGE26", 26)):  # fmt: skip
        hit = tower_page(None, boxes(support, stage))
        assert hit is not None and hit[0] == "TOWER_FORMATION", support
        assert hit[1].get("layer") == layer and hit[1]["turns"] == 16 and hit[1]["challenge"]
    assert tower_page(None, boxes("応援団", "STAGE 26")) is None  # 只有「応援」不够


@pytest.mark.parametrize("name", ["27_formation_new_season_win.jpg", "28_formation_new_season_win_trace.jpg"])
def test_formation_new_season_real_frames(name):
    """N270 实机帧：新赛季（今シーズン / ランキング）出战编成页，倉本千奈第 26 层。"""
    got, f = _hit(name)
    assert got == "TOWER_FORMATION" and f.get("challenge") and f.get("turns") == 16
