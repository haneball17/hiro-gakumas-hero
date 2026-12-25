"""续跑进培育、结算收尾回首页、活動支給（hiro.runtime.finish）：假设备 + 假帧（复用 test_opening 的 rig / frame）。"""

from hiro.runtime import UNKNOWN, finish
from hiro.vision.classify import PageHit
from hiro.vision.ocr import Box, Text

import pytest
from test_opening import HOME, frame, rig  # 同目录（pytest 把测试目录放进 sys.path）


def T(text, x, y):
    return Text(text, Box(x - 20, y - 10, x + 20, y + 10))


def test_resume_taps_resume_then_enters(monkeypatch):
    monkeypatch.setattr("hiro.vision.quick.quick_page", lambda img: None)
    dlg = frame({}, [T("プロデュース再開", 360, 500), T("キャンセル", 200, 1160), T("再開する", 500, 1160)])
    rt, _ = rig(monkeypatch, [frame(HOME)], on_tap=lambda taps: [dlg] if len(taps) == 1 else [frame({})])
    assert finish.resume_produce(rt) == "resumed"
    assert rt.raw_device.taps[0] == tuple(finish.box("Produce.BoxProduceOngoing").center) and rt.raw_device.taps[1] == (
        500,
        1160,
    )


def test_resume_already_in_produce(monkeypatch):
    monkeypatch.setattr("hiro.vision.quick.quick_page", lambda img: None)
    monkeypatch.setattr("hiro.vision.classify.classify_scene", lambda img: PageHit("ACTION_SELECT", "pixel"))
    rt, _ = rig(monkeypatch, [frame({})])
    assert finish.resume_produce(rt) == "already" and rt.raw_device.taps == []


def test_finish_stops_at_start_confirm_and_never_presses_start(monkeypatch):
    confirm = frame({}, [T("2.開始確認", 360, 100), T("本戦へ", 500, 1160)])
    rt, _ = rig(monkeypatch, [confirm])
    assert finish.finish_produce_end(rt) is True and rt.raw_device.taps == []
    rt, _ = rig(monkeypatch, [confirm], on_tap=lambda taps: [frame(HOME)])
    assert finish.finish_produce_end(rt, go_home=True) is True
    assert rt.raw_device.taps == [(85, 1185)]  # go_home：点左下首页图标，不点「本戦へ」


def test_finish_go_home_from_menu_page_uses_toolbar_home(monkeypatch):
    """メモリー編成 等菜单页：左下工具栏 ⌂（Common.ButtonToolbarHome）回首页，不再一直点 (12,12) 到 180 秒超时（Mac，11-14）。"""
    menu = frame({"Common.ButtonToolbarHome": (85, 1211)}, [T("メモリー編成1", 360, 125), T("サポート編成", 130, 1092)])
    rt, _ = rig(monkeypatch, [menu], on_tap=lambda taps: [frame(HOME)])
    assert finish.finish_produce_end(rt, go_home=True) is True and rt.raw_device.taps == [(85, 1211)]


def test_toolbar_home_template_on_real_menu_page():
    import os
    from pathlib import Path

    from hiro.vision.ui_templates import tpl

    import cv2

    path = (
        Path(os.environ.get("HIRO_FIXTURES", Path(__file__).parent / "fixtures"))
        / "pages"
        / "menu-memory-formation.png"
    )
    if not path.exists():
        pytest.skip("需要实机截图 pages/menu-memory-formation.png")
    m = tpl("Common.ButtonToolbarHome").find(cv2.imread(str(path)))
    assert m is not None and abs(m.rect.center.x - 85) < 15 and abs(m.rect.center.y - 1211) < 15


def test_finish_clicks_through_result_screens(monkeypatch):
    pages = [frame({}, [T("プロデュース完了", 360, 300), T("次へ", 360, 1160)]),
             frame({"InProduce.End.ButtonGenerate": (360, 1100)}),
             frame({}, [T("ログインボーナス", 360, 400)]), frame(HOME)]  # fmt: skip
    rt, _ = rig(monkeypatch, [pages[0]], on_tap=lambda taps: [pages[len(taps)]])
    assert finish.finish_produce_end(rt)
    assert rt.raw_device.taps == [(360, 1160), (360, 1100), (360, 1180)]  # 次へ、生成、领奖页点底部空白


def test_allowance_and_produce_end_handlers(monkeypatch):
    rt, _ = rig(monkeypatch, [frame({"InProduce.LootboxSliverLock": (360, 700)})])
    assert finish.on_allowance(rt, rt.screen.shot(), UNKNOWN).kind == "done"
    assert rt.raw_device.taps == [(360, 700), finish.BLANK_TAP]
    monkeypatch.setattr(finish, "finish_produce_end", lambda rt: True)
    assert finish.on_produce_end(rt, rt.screen.shot(), UNKNOWN) is finish.END


def test_run_stops_on_end(monkeypatch):
    rt, _ = rig(monkeypatch, [frame({})])
    rt.classify = lambda img: PageHit("PRODUCE_END", "template")
    rt.handlers = {"PRODUCE_END": lambda rt, f, hit: finish.END}
    assert rt.run(until=lambda: False) == 1


def test_resume_unknown_is_not_in_produce(monkeypatch):
    """认不出的画面不当成「已在培育内」（Mac 11-17：主页通知框判 unknown → 直接开主循环，182 秒停机）：
    认不出时不点，UNKNOWN_HOME_S 秒后按回首页的按钮点；到首页再点「プロデュース中」→「再開する」。"""
    monkeypatch.setattr("hiro.vision.quick.quick_page", lambda img: None)
    monkeypatch.setattr("hiro.vision.classify.classify_scene", lambda img: UNKNOWN)
    popup = frame({"Common.ButtonIconClose": (360, 1200)})
    dlg = frame({}, [T("プロデュース再開", 360, 500), T("再開する", 500, 1160)])
    seq = {1: [frame(HOME)], 2: [dlg], 3: [frame({})]}
    rt, _ = rig(monkeypatch, [popup], on_tap=lambda taps: seq.get(len(taps)))
    assert finish.resume_produce(rt) == "resumed"
    assert rt.raw_device.taps[0] == (360, 1200) and rt.raw_device.taps[1] == tuple(
        finish.box("Produce.BoxProduceOngoing").center
    )


def test_resume_stops_when_never_recognized(monkeypatch):
    """一直认不出、也没有回首页的按钮：到超时停机，不进主循环。"""
    monkeypatch.setattr("hiro.vision.quick.quick_page", lambda img: None)
    monkeypatch.setattr("hiro.vision.classify.classify_scene", lambda img: UNKNOWN)
    rt, _ = rig(monkeypatch, [frame({})])
    from hiro.loop.errors import ResumeBlocked

    with pytest.raises(ResumeBlocked, match="续跑进培育"):
        finish.resume_produce(rt, timeout=20)
    assert rt.raw_device.taps == []


def test_finish_go_home_from_tower_result(monkeypatch):
    """11-17 Mac：run_hif new 起跑时停在偶像之路第 19 层 PERFECT 结果页（再挑戦 / 一覧に戻る，没有首页按钮），
    结算收尾一直点空白，180 秒超时。现在点「一覧に戻る」回层选择页，再点那里左下的首页；绝不点「再挑戦」。"""
    result = frame({}, [T("PERFECT", 360, 240), T("再挑戦", 130, 1160), T("→ 一覧に戻る", 350, 1160)])
    layers = frame({"Common.ButtonToolbarHome": (85, 1211)}, [T("挑戦する", 446, 987)])
    rt, _ = rig(monkeypatch, [result], on_tap=lambda taps: [layers] if len(taps) == 1 else [frame(HOME)])
    assert finish.finish_produce_end(rt, go_home=True) is True
    assert rt.raw_device.taps == [(350, 1160), (85, 1211)]


def test_goto_home_from_tower_result(monkeypatch):
    from hiro.runtime import nav

    result = frame({}, [T("再挑戦", 130, 1160), T("→一覧に戻る", 351, 1160)])
    rt, _ = rig(
        monkeypatch,
        [result],
        on_tap=lambda taps: [frame({"Common.ButtonToolbarHome": (85, 1211)})] if len(taps) == 1 else [frame(HOME)],
    )
    nav.goto_home(rt)
    assert rt.raw_device.taps == [(351, 1160), (85, 1211)]


TOWER_BACK_BUTTON = (256, 1130, 464, 1190)  # 结果页「一覧に戻る」按钮（720x1280）


@pytest.mark.parametrize("name", ["09_result.png", "100_perfect_result.png", "60_failed_ranking.png"])
def test_tower_back_on_real_frames(name):
    import os
    from pathlib import Path

    from hiro.runtime import nav
    from hiro.runtime.frame import Frame

    import cv2

    path = Path(os.environ.get("HIRO_FIXTURES", Path(__file__).parent / "fixtures")) / "tower" / "pages" / name
    if not path.exists():
        pytest.skip(f"需要实机截图 tower/pages/{name}")
    b = nav.tower_back(Frame(cv2.resize(cv2.imread(str(path)), (720, 1280)), 0.0))
    # 点落在「一覧に戻る」按钮里就行（看图量的按钮范围，两端圆角往里收了一点；左边的「再挑戦」在 x < 210）。
    # 原来比 OCR 框中心 350±20：那是 Apple Vision 的框（含左边箭头），SIMD 只框文字、中心 379，点的仍是同一个按钮
    x1, y1, x2, y2 = TOWER_BACK_BUTTON
    assert b is not None and x1 <= b.rect.center.x <= x2 and y1 <= b.rect.center.y <= y2, b


def test_resume_already_on_nia_page(monkeypatch):
    """N.I.A 营業话题页上 resume（协调 11-17：40 秒「续跑进培育」没完成）：Runtime 的判页认出 NIA_* 页就算已在培育内。"""
    monkeypatch.setattr("hiro.vision.quick.quick_page", lambda img: None)
    monkeypatch.setattr("hiro.vision.classify.classify_scene", lambda img: UNKNOWN)
    rt, _ = rig(monkeypatch, [frame({})])
    rt.classify = lambda img: PageHit("NIA_SALES_EVENT", "nia_ocr")
    assert finish.resume_produce(rt) == "already" and rt.raw_device.taps == []


def test_resume_already_on_hajime_briefing(monkeypatch):
    """初的考前说明页上 resume（协调 11-20：40 秒超时）：采样器的 OCR 兜底认出 HIF_EXAM_BRIEFING 就算已在培育内。"""
    monkeypatch.setattr("hiro.vision.quick.quick_page", lambda img: None)
    monkeypatch.setattr("hiro.vision.classify.classify_scene", lambda img: UNKNOWN)
    rt, _ = rig(monkeypatch, [frame({})])
    rt.classify = lambda img: PageHit("HIF_EXAM_BRIEFING", "briefing_ocr", "produce", {})
    assert finish.resume_produce(rt) == "already" and rt.raw_device.taps == []


def test_resume_hajime_briefing_on_real_frame(monkeypatch, tmp_path):
    """实机帧（ことね 中間考试开场页，pages/hajime-briefing-fktn.png）：初的采样器（nia=False）认出考前说明页，resume 直接开始。"""
    import os
    from pathlib import Path

    from hiro.runtime.nia_sample import Sampler
    from hiro.vision.classify import classify

    import cv2

    path = (
        Path(os.environ.get("HIRO_FIXTURES", Path(__file__).parent / "fixtures")) / "pages" / "hajime-briefing-fktn.png"
    )
    if not path.exists():
        pytest.skip("需要实机截图 pages/hajime-briefing-fktn.png")
    img = cv2.imread(str(path))
    monkeypatch.setattr("hiro.vision.quick.quick_page", lambda img: None)
    rt, _ = rig(monkeypatch, [frame({}, img=img) if "img" in frame.__code__.co_varnames else frame({})])
    sampler = Sampler(classify, tmp_path, nia=False)
    rt.classify = lambda _img: sampler(img)
    assert finish.resume_produce(rt) == "already"


def test_resume_briefing_with_hidden_tap_hint(monkeypatch):
    """N231（12-06 Mac 手毬）：考前说明页「タップして次へ」被手挡住，采样器认不出；有「審査基準」+「合格条件」就算已在培育内。"""
    monkeypatch.setattr("hiro.vision.quick.quick_page", lambda img: None)
    monkeypatch.setattr("hiro.vision.classify.classify_scene", lambda img: UNKNOWN)
    rt, _ = rig(monkeypatch, [frame({}, [T("審査基準", 150, 715), T("合格条件", 450, 715), T("3位以上", 450, 760)])])
    rt.classify = lambda img: UNKNOWN
    assert finish.resume_produce(rt) == "already" and rt.raw_device.taps == []


def test_resume_briefing_titles_with_spaces(monkeypatch):
    """OCR 把标题读成带空格的「審査 基準」「合格 条件」：去空格后照样算考前说明页（CodeRabbit #402）。"""
    monkeypatch.setattr("hiro.vision.quick.quick_page", lambda img: None)
    monkeypatch.setattr("hiro.vision.classify.classify_scene", lambda img: UNKNOWN)
    rt, _ = rig(monkeypatch, [frame({}, [T("審査 基準", 150, 715), T("合格 条件", 450, 715), T("3位以上", 450, 760)])])
    rt.classify = lambda img: UNKNOWN
    assert finish.resume_produce(rt) == "already" and rt.raw_device.taps == []


def test_resume_briefing_needs_both_titles(monkeypatch):
    """只有「審査基準」（H.I.F HUD 等）不算：照旧按认不出处理。"""
    monkeypatch.setattr("hiro.vision.quick.quick_page", lambda img: None)
    monkeypatch.setattr("hiro.vision.classify.classify_scene", lambda img: UNKNOWN)
    rt, _ = rig(monkeypatch, [frame({}, [T("審査基準", 150, 715)])])
    rt.classify = lambda img: UNKNOWN
    from hiro.loop.errors import ResumeBlocked

    with pytest.raises(ResumeBlocked, match="续跑进培育"):
        finish.resume_produce(rt, timeout=20)


def test_resume_nia_page_on_real_frame(monkeypatch, tmp_path):
    """实机帧（营業话题，左上「営業」+ 三个话题）：采样的判页包装认出 NIA_SALES_EVENT，resume 直接开始。"""
    import os
    from pathlib import Path

    from hiro.runtime import nia_sample as ns
    from hiro.runtime.frame import Frame

    import cv2

    p = Path(os.environ.get("HIRO_FIXTURES", Path(__file__).parent / "fixtures")) / "pages" / "nia-sales-event-3.png"
    if not p.exists():
        pytest.skip("需要实机截图 pages/nia-sales-event-3.png")
    img = cv2.imread(str(p))
    monkeypatch.setattr("hiro.vision.quick.quick_page", lambda im: None)
    rt, _ = rig(monkeypatch, [frame({})])
    real = Frame(img, 0.0)
    rt.screen.shot = lambda: real
    from hiro.vision.classify import classify

    rt.classify = ns.Sampler(classify, tmp_path / "frames")
    assert finish.resume_produce(rt) == "already"


def test_resume_comm_error_taps_retry_never_to_title(monkeypatch):
    """11-19：续跑入口碰上 E209 通信エラー，判 unknown 9 秒后点了「X タイトルへ」上的 X，游戏回标题。
    现在先按通信错误处理：只点リトライ；认不出的画面上有「タイトルへ」时也不点关闭按钮。"""
    monkeypatch.setattr("hiro.vision.quick.quick_page", lambda img: None)
    monkeypatch.setattr("hiro.vision.classify.classify_scene", lambda img: UNKNOWN)
    err = frame({"Common.ButtonIconClose": (150, 1160)}, [T("通信エラー", 140, 902), T("通信環境の良い場所でリトライしてください", 299, 1019),
                                                          T("X タイトルへ", 212, 1160), T("くリトライ", 478, 1160)])  # fmt: skip
    rt, _ = rig(monkeypatch, [err], on_tap=lambda taps: [frame({})])
    from hiro.loop.errors import ResumeBlocked

    with pytest.raises(ResumeBlocked):
        finish.resume_produce(rt, timeout=20)
    assert rt.raw_device.taps and all(t == (478, 1160) for t in rt.raw_device.taps)


def test_resume_unknown_with_to_title_text_does_not_tap_close(monkeypatch):
    monkeypatch.setattr("hiro.vision.quick.quick_page", lambda img: None)
    monkeypatch.setattr("hiro.vision.classify.classify_scene", lambda img: UNKNOWN)
    odd = frame({"Common.ButtonIconClose": (150, 1160)}, [T("X タイトルへ", 212, 1160)])
    rt, _ = rig(monkeypatch, [odd])
    from hiro.loop.errors import ResumeBlocked

    with pytest.raises(ResumeBlocked):
        finish.resume_produce(rt, timeout=20)
    assert rt.raw_device.taps == []


def test_finish_taps_end_button_read_with_arrow(monkeypatch):
    """11-25 初结算总览页（最終試験 1位 / プロデュース評価 B）：按钮带箭头图标，OCR 读成「→完了する」，
    END_BUTTON_TEXTS 精确比对不上，一直点空白 180 秒超时停机。"""
    pages = [
        frame({}, [T("最終試験", 200, 1025), T("プロデュース評価", 525, 1025), T("→完了する", 360, 1160)]),
        frame(HOME),
    ]
    rt, _ = rig(monkeypatch, [pages[0]], on_tap=lambda taps: [pages[len(taps)]])
    assert finish.finish_produce_end(rt)
    assert rt.raw_device.taps == [(360, 1160)]


def test_finish_photo_confirm_overlay_taps_decide_not_next(monkeypatch):
    """T1：保存确认框覆盖在「メモリーにするフォト」页之上时，必须优先点「決定」并记录已保存，不能死循环点「次へ」。"""
    photo_page = frame({}, [T("メモリーにするフォトを選んでください", 360, 430), T("次へ", 360, 1160)])
    overlay_confirm = frame(
        {},
        [
            T("メモリーにするフォトを選んでください", 360, 430),
            T("次へ", 360, 1160),
            T("選択したフォトをメモリーとして保存しますか？", 360, 560),
            T("キャンセル", 200, 1160),
            T("決定", 520, 1160),
        ],
    )
    pages = [photo_page, overlay_confirm, frame(HOME)]
    rt, _ = rig(monkeypatch, [pages[0]], on_tap=lambda taps: [pages[len(taps)]])
    notes = []
    rt.session = type("S", (), {"note": lambda _self, msg: notes.append(msg)})()
    assert finish.finish_produce_end(rt) is True
    assert rt.raw_device.taps == [(360, 1160), (520, 1160)]
    assert any("決定" in n for n in notes)
    assert any("已确认保存" in n for n in notes)


def _credible_memory_result_frame(val=40):
    import numpy as np

    f = frame(
        {},
        [
            T("獲得可能スキルカード", 163, 685),
            T("中間試験/1次オーディション後に獲得", 485, 690),
            T("リズミカル", 270, 730),
            T("再生成", 130, 1160),
            T("次へ", 360, 1160),
        ],
    )
    f.img = np.full((1280, 720, 3), val, dtype=np.uint8)
    return f


@pytest.mark.synthetic
def test_finish_records_memory_generate_result_frame_and_notes(monkeypatch, tmp_path, caplog):
    """点击回忆「生成」后，跳过生成动画噪声，仅在观测到可信结果页时记录摘要并保存 memory_generated_result.jpg。"""
    import numpy as np

    gen_btn = frame({"InProduce.End.ButtonGenerate": (360, 1100)}, [T("MEMORY", 360, 200), T("生成", 360, 1100)])
    gen_btn.img = np.full((1280, 720, 3), 20, dtype=np.uint8)
    anim_noise = frame(
        {}, [T(w, 200 + i * 20, 400) for i, w in enumerate(("日", "國", "X", "中", "★", "口-", "G", "A", "風"))]
    )
    anim_noise.img = np.full((1280, 720, 3), 30, dtype=np.uint8)
    result_page = _credible_memory_result_frame(40)
    home_page = frame(HOME)
    home_page.img = np.full((1280, 720, 3), 60, dtype=np.uint8)

    pages = [gen_btn, anim_noise, result_page, home_page]
    rt, _ = rig(monkeypatch, [pages[0]], on_tap=lambda taps: [pages[len(taps)]])
    notes = []
    trace_obj = type("T", (), {"dir": tmp_path})()
    rt.session = type("S", (), {"note": lambda _self, msg: notes.append(msg), "trace": trace_obj})()

    with caplog.at_level("INFO"):
        assert finish.finish_produce_end(rt) is True

    out_path = tmp_path / "frames" / "memory_generated_result.jpg"
    assert out_path.is_file() and out_path.stat().st_size > 0
    assert rt.raw_device.taps == [(360, 1100), finish.BLANK_TAP, (360, 1160)]
    assert any("已点击回忆「生成」" in n for n in notes)
    assert any("观测到可信回忆生成结果页" in n and str(out_path) in n for n in notes)
    assert any("回忆生成结果已确认并存帧" in n and str(out_path) in n for n in notes)
    assert "日 / 國 / X" not in caplog.text


@pytest.mark.synthetic
@pytest.mark.parametrize(
    "noise_texts",
    [
        [
            T(w, 120 + i * 30, 500)
            for i, w in enumerate(("日", "國", "X", "中", "X", "A", "中", "★", "口-", "G", "A", "風"))
        ],
        [],
        [T("NOW LOADING", 360, 1100)],
        [T("次へ", 360, 1160)],
        [T("未知页面", 360, 400)],
        [T("獲得可能スキルカード", 163, 685), T("キャンセル", 200, 1000), T("再生成する", 500, 1000)],
        [T("メモリーにするフォトを選んでください", 360, 430), T("次へ", 360, 1160)],
    ],
)
def test_finish_rejects_animation_noise_and_non_result_pages(monkeypatch, tmp_path, caplog, noise_texts):
    """复现动画 OCR 碎字、空白、加载、泛用次へ、弹窗遮罩及照片页：均不得写入结果截图或成功日志，离开时标为未验证。"""
    import numpy as np

    gen_btn = frame({"InProduce.End.ButtonGenerate": (360, 1100)}, [T("生成", 360, 1100)])
    gen_btn.img = np.full((1280, 720, 3), 20, dtype=np.uint8)
    noise_page = frame({}, noise_texts)
    noise_page.img = np.full((1280, 720, 3), 30, dtype=np.uint8)
    home_page = frame(HOME)
    home_page.img = np.full((1280, 720, 3), 60, dtype=np.uint8)

    pages = [gen_btn, noise_page, home_page]
    rt, _ = rig(monkeypatch, [pages[0]], on_tap=lambda taps: [pages[len(taps)]])
    notes = []
    trace_obj = type("T", (), {"dir": tmp_path})()
    rt.session = type("S", (), {"note": lambda _self, msg: notes.append(msg), "trace": trace_obj})()

    with caplog.at_level("INFO"):
        assert finish.finish_produce_end(rt) is True

    assert not (tmp_path / "frames" / "memory_generated_result.jpg").exists()
    assert "观测到可信回忆生成结果页" not in caplog.text
    assert any("未观测到可信结果页（证据未验证）" in n for n in notes)


@pytest.mark.synthetic
def test_finish_records_memory_result_only_once_on_duplicate_frames(monkeypatch, tmp_path, caplog):
    """连续遇到重复的可信结果帧时，只记录一次、只写盘一次。"""
    from pathlib import Path

    import numpy as np

    gen_btn = frame({"InProduce.End.ButtonGenerate": (360, 1100)}, [T("生成", 360, 1100)])
    gen_btn.img = np.full((1280, 720, 3), 20, dtype=np.uint8)
    res1 = _credible_memory_result_frame(40)
    res2 = _credible_memory_result_frame(80)
    home_page = frame(HOME)
    home_page.img = np.full((1280, 720, 3), 60, dtype=np.uint8)

    write_calls = []
    orig_write = Path.write_bytes

    def spy_write(self, data):
        write_calls.append(self.name)
        return orig_write(self, data)

    monkeypatch.setattr(Path, "write_bytes", spy_write)

    pages = [gen_btn, res1, res2, home_page]
    rt, _ = rig(monkeypatch, [pages[0]], on_tap=lambda taps: [pages[len(taps)]])
    notes = []
    trace_obj = type("T", (), {"dir": tmp_path})()
    rt.session = type("S", (), {"note": lambda _self, msg: notes.append(msg), "trace": trace_obj})()

    with caplog.at_level("INFO"):
        assert finish.finish_produce_end(rt) is True

    assert write_calls == ["memory_generated_result.jpg"]
    assert sum("观测到可信回忆生成结果页" in n for n in notes) == 1
    assert caplog.text.count("观测到可信回忆生成结果页：") == 1


@pytest.mark.synthetic
def test_finish_without_credible_result_stops_at_start_confirm(monkeypatch, tmp_path):
    """点击生成后未见到结果页直接到达开始确认页：正常停下返回 True，不写截图，证据标为未验证。"""
    import numpy as np

    gen_btn = frame({"InProduce.End.ButtonGenerate": (360, 1100)}, [T("生成", 360, 1100)])
    gen_btn.img = np.full((1280, 720, 3), 20, dtype=np.uint8)
    confirm = frame({}, [T("2.開始確認", 360, 100), T("本戦へ", 500, 1160)])
    confirm.img = np.full((1280, 720, 3), 50, dtype=np.uint8)

    pages = [gen_btn, confirm]
    rt, _ = rig(monkeypatch, [pages[0]], on_tap=lambda taps: [pages[len(taps)]])
    notes = []
    trace_obj = type("T", (), {"dir": tmp_path})()
    rt.session = type("S", (), {"note": lambda _self, msg: notes.append(msg), "trace": trace_obj})()

    assert finish.finish_produce_end(rt) is True
    assert rt.raw_device.taps == [(360, 1100)]
    assert not (tmp_path / "frames" / "memory_generated_result.jpg").exists()
    assert any("未观测到可信结果页（证据未验证）" in n for n in notes)


@pytest.mark.synthetic
def test_finish_memory_result_write_failure_reports_unverified(monkeypatch, tmp_path, caplog):
    """观测到可信结果页但截图写入失败时：正常收尾，不报告落盘路径，状态标为截图未落盘/证据未完整验证。"""
    from pathlib import Path

    import numpy as np

    gen_btn = frame({"InProduce.End.ButtonGenerate": (360, 1100)}, [T("生成", 360, 1100)])
    gen_btn.img = np.full((1280, 720, 3), 20, dtype=np.uint8)
    result_page = _credible_memory_result_frame(40)
    home_page = frame(HOME)
    home_page.img = np.full((1280, 720, 3), 60, dtype=np.uint8)

    def fail_write(self, _data):
        raise OSError("disk full")

    monkeypatch.setattr(Path, "write_bytes", fail_write)

    pages = [gen_btn, result_page, home_page]
    rt, _ = rig(monkeypatch, [pages[0]], on_tap=lambda taps: [pages[len(taps)]])
    notes = []
    trace_obj = type("T", (), {"dir": tmp_path})()
    rt.session = type("S", (), {"note": lambda _self, msg: notes.append(msg), "trace": trace_obj})()

    with caplog.at_level("INFO"):
        assert finish.finish_produce_end(rt) is True

    out_path = tmp_path / "frames" / "memory_generated_result.jpg"
    assert not out_path.exists()
    assert str(out_path) not in caplog.text
    assert all(str(out_path) not in n for n in notes)
    assert any("截图未落盘（证据未完整验证）" in n for n in notes)
    assert any("回忆生成结果页已观测但截图未落盘（证据未完整验证）" in n for n in notes)


def test_finish_already_home_does_not_claim_settlement(monkeypatch, caplog):
    """N139（12-01 Windows 每局开局路上一句）：开局前「先确保在首页」时一上来就在首页，没有结算画面——
    不写「结算画面已点完」，也不把上一局的回忆当这局结果记一遍（刷回忆）。"""
    import logging

    farmed = []
    monkeypatch.setattr(finish, "_farm_result", lambda rt: farmed.append(1))
    rt, _ = rig(monkeypatch, [frame(HOME)])
    with caplog.at_level(logging.INFO, logger="hiro.runtime.finish"):
        assert finish.finish_produce_end(rt, go_home=True) is True
    assert rt.raw_device.taps == [] and farmed == []
    assert "没有结算画面要点" in caplog.text and "结算画面已点完" not in caplog.text
    # 真点过结算画面再回首页：照旧写「结算画面已点完」、记刷回忆结果
    end = frame({}, [T("次へ", 360, 1157)])
    rt, _ = rig(monkeypatch, [end], on_tap=lambda taps: [frame(HOME)])
    caplog.clear()
    with caplog.at_level(logging.INFO, logger="hiro.runtime.finish"):
        assert finish.finish_produce_end(rt) is True
    assert farmed == [1] and "结算画面已点完" in caplog.text


def test_finish_from_menu_page_home_is_not_a_settlement(monkeypatch, caplog):
    """N139 第二种（12-02 Windows 十王星南）：写完编成停在编成菜单，「先确保在首页」点工具栏 ⌂ 回来、第 2 帧才到首页——
    一路没点过结算画面，也不写「结算画面已点完」、不记刷回忆结果。"""
    import logging

    farmed = []
    monkeypatch.setattr(finish, "_farm_result", lambda rt: farmed.append(1))
    menu = frame(
        {"Common.ButtonToolbarHome": (85, 1211)}, [T("メモリー編成19", 360, 125), T("サポート編成", 130, 1092)]
    )
    rt, _ = rig(monkeypatch, [menu], on_tap=lambda taps: [frame(HOME)])
    with caplog.at_level(logging.INFO, logger="hiro.runtime.finish"):
        assert finish.finish_produce_end(rt, go_home=True) is True
    assert rt.raw_device.taps == [(85, 1211)] and farmed == []
    assert "结算画面已点完" not in caplog.text


def test_finish_photo_pick_stop_counts_as_settled(monkeypatch, caplog):
    """HIRO_PHOTO_PICK=stop：停在选照片页等人选，人在游戏里点过结算画面——回到首页照旧写「结算画面已点完」、记刷回忆结果。"""
    import logging

    from hiro.runtime import photo_pick

    monkeypatch.setenv("HIRO_PHOTO_PICK", "stop")
    monkeypatch.delenv("HIRO_LIVE", raising=False)
    monkeypatch.setattr(photo_pick, "_auto_until", [0.0])
    farmed = []
    monkeypatch.setattr(finish, "_farm_result", lambda rt: farmed.append(1))
    waited = []
    monkeypatch.setattr(photo_pick, "wait", lambda **kw: waited.append(1) or "user")
    page = frame({}, [T("メモリーにするフォトを選んで", 360, 300), T("次へ", 360, 1157)])
    rt, _ = rig(monkeypatch, [page], on_tap=lambda taps: [frame(HOME)])
    shots = []

    def shot():  # photo_pick.wait 被替身顶掉后，下一次取帧就是首页
        shots.append(1)
        return frame(HOME) if waited else page

    rt.screen.shot = shot
    with caplog.at_level(logging.INFO, logger="hiro.runtime.finish"):
        assert finish.finish_produce_end(rt, go_home=True) is True
    assert waited == [1] and rt.raw_device.taps == []
    assert farmed == [1] and "结算画面已点完" in caplog.text
