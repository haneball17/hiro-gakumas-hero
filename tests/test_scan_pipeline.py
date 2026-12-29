import json
import time
from threading import Event
from types import SimpleNamespace

from hiro.produce import formation_menu as fm
from hiro.produce import formation_survey, idol_scan, scan_pipeline
from hiro.produce import memory_picker as mp
from hiro.produce.memory_scan_pipeline import MemoryReads

import numpy as np
import pytest


def test_scan_queue_starts_immediately_while_capture_continues():
    started, release = Event(), Event()

    def classify(number):
        started.set()
        assert release.wait(1)
        return number

    with scan_pipeline.ScanQueue(maxsize=4) as queue:
        first = queue.submit(classify, 1)
        try:
            assert started.wait(1)
            second = queue.submit(lambda n: n * 10, 2)
            assert not first.done() and not second.done()
        finally:
            release.set()
        assert [f.result(timeout=1) for f in (first, second)] == [1, 20]


def test_scan_queue_cancels_pending_work_on_exception():
    started = Event()
    ran = []

    with pytest.raises(RuntimeError, match="boom"), scan_pipeline.ScanQueue(maxsize=4) as queue:

        def slow(n):
            started.set()
            # 等到异常退出设置停止并清掉未开始任务后，再结束当前任务
            assert queue._stop.wait(1)
            ran.append(n)
            return n

        f1 = queue.submit(slow, 1)
        assert started.wait(1)
        f2 = queue.submit(lambda n: ran.append(n), 2)
        f3 = queue.submit(lambda n: ran.append(n), 3)
        raise RuntimeError("boom")

    assert f1.done()
    assert f2.cancelled() and f3.cancelled()
    assert ran == [1]


def test_formation_recalls_unread_and_empty_sets(monkeypatch):
    monkeypatch.setenv("HIRO_SCAN_PIPELINE", "1")
    moves = []
    cur = 0

    def move(_, number):
        nonlocal cur
        from hiro.produce.formation_writer import FormationWriteError

        if number == 4 and number in moves:
            raise FormationWriteError("复核时无法回到编成")
        cur = number
        moves.append(number)

    monkeypatch.setattr(fm.Menu, "__init__", lambda self, dev: setattr(self, "last_texts", []))
    monkeypatch.setattr(fm.Menu, "open", lambda self: None)
    monkeypatch.setattr(fm.Menu, "ensure_mode", lambda self, _: None)
    monkeypatch.setattr(fm.Menu, "ensure_tab", lambda self, _: None)
    monkeypatch.setattr(fm.Menu, "ensure_set", move)
    slot = {"support_card_id": "s_card", "level": 1}
    monkeypatch.setattr(
        "hiro.produce.formation_writer._settled_step2",
        lambda *_args, **_kwargs: {"number": cur, "slots": [] if cur == 3 else [slot]},
    )

    def read_formation(img):
        if img == 2:
            return None
        if img in (3, 4):
            return {"view": "formation", "number": img, "slots": []}  # 首帧是空编成位
        return {"view": "formation", "number": img, "slots": [slot]}

    dev = SimpleNamespace(shoot=lambda: cur, sleep=lambda _: None)
    result = formation_survey.survey(dev, "hif", kinds=("support",), sets=(1, 2, 3, 4), read_formation=read_formation)
    assert moves == [1, 2, 3, 4, 2, 3]
    assert not result["complete"] and [r["filled"] for r in result["sets"]] == [1, 1, 0, None]


def test_formation_recall_recovers_menu_after_wait_failure(monkeypatch):
    """#479（12-08 rc.3 Mac，job 2ee9）：补读一格「等不到プロデュース編成页」后，后面每格都再等 10 秒失败，
    初 / N.I.A 回忆 9–17 号全成 filled=None；下一个模式开头的 Menu.open()（点閉じる / キャンセル / 戻る 退回编成页）一下就好了。
    补读失败后先 Menu.open() 回编成页、重新切页签，再读下一格。"""
    from hiro.produce.formation_writer import FormationWriteError

    monkeypatch.setenv("HIRO_SCAN_PIPELINE", "1")
    state = {"cur": 0, "overlay": False, "first": True}
    calls = []

    def move(_, number):
        if state["overlay"]:
            raise FormationWriteError("等不到プロデュース編成页")
        if not state["first"] and number == 3 and "overlay-shown" not in calls:
            calls.append("overlay-shown")
            state["overlay"] = True  # 翻到 3 号时画面被盖住
            raise FormationWriteError("等不到プロデュース編成页")
        state["cur"] = number
        calls.append(("set", number))

    def open_menu(self):
        calls.append("open")
        state["overlay"] = False

    def tab(self, kind):
        if state["overlay"]:
            raise FormationWriteError("等不到プロデュース編成页")
        calls.append(("tab", kind))

    monkeypatch.setattr(fm.Menu, "__init__", lambda self, dev: setattr(self, "last_texts", []))
    monkeypatch.setattr(fm.Menu, "open", open_menu)
    monkeypatch.setattr(fm.Menu, "ensure_mode", lambda self, _: None)
    monkeypatch.setattr(fm.Menu, "ensure_tab", tab)
    monkeypatch.setattr(fm.Menu, "ensure_set", move)
    monkeypatch.setattr(fm, "_settle_icons", lambda dev, read_icons=None: [{"empty": True}] * 4)

    def shoot():
        return state["cur"]

    dev = SimpleNamespace(shoot=shoot, sleep=lambda _: None)
    # 首扫全空：每格都要补读。首扫完了才「盖住」：ensure_set 第二次翻到 1 号 = 补读开始
    seen = []

    def move_tracking(menu, number):
        seen.append(number)
        if seen.count(1) == 2:
            state["first"] = False
        return move(menu, number)

    monkeypatch.setattr(fm.Menu, "ensure_set", move_tracking)
    result = formation_survey.survey(
        dev, "nia", kinds=("memory",), sets=(1, 2, 3, 4, 5), read_icons=lambda img: [{"empty": True}] * 4
    )
    assert [r["filled"] for r in result["sets"]] == [0, 0, None, 0, 0]
    i = calls.index("overlay-shown")
    assert calls[i + 1] == "open" and calls[i + 2] == ("tab", "memory")  # 回编成页后重新切页签再读下一格
    assert calls.count("open") == 2  # 开头一次 + 失败后一次


def test_formation_scan_ab_waits_out_blank_animation(monkeypatch, record_property):
    def run(enabled):
        monkeypatch.setenv("HIRO_SCAN_PIPELINE", str(enabled))
        number = shots = 0

        def move(_menu, n):
            nonlocal number, shots
            number, shots = n, 0

        def shoot():
            nonlocal shots
            shots += 1
            return number, number == 1 and shots > 3

        def support(img):
            n, occupied = img
            return {"view": "formation", "number": n, "slots": [
                {"support_card_id": "s1" if occupied and i == 0 else None, "level": None} for i in range(5)
            ]}  # fmt: skip

        def memory(img):
            _n, occupied = img
            return [{"card": "m1", "known": True}] + [{"empty": True}] * 3 if occupied else [{"empty": True}] * 4

        dev = SimpleNamespace(shoot=shoot, sleep=lambda _: None)
        monkeypatch.setattr(fm.Menu, "ensure_set", move)
        monkeypatch.setattr(fm, "read_memory_icons", memory)
        start = time.perf_counter()
        inv = formation_survey.survey(dev, "hif", sets=(1, 2), read_formation=support)
        record_property(f"pipeline_{enabled}_seconds", time.perf_counter() - start)
        assert inv["complete"]
        return inv["sets"]

    monkeypatch.setattr(fm.Menu, "__init__", lambda self, dev: setattr(self, "last_texts", []))
    monkeypatch.setattr(fm.Menu, "open", lambda self: None)
    monkeypatch.setattr(fm.Menu, "ensure_mode", lambda self, _: None)
    monkeypatch.setattr(fm.Menu, "ensure_tab", lambda self, _: None)
    off, on = run(0), run(1)
    assert on == off
    assert [r["filled"] for r in on] == [1, 0, 1, 0]


def test_memory_reads_identifies_pages_in_any_order_and_recalls_by_slot(monkeypatch):
    page1_boxes = [
        ("1/2", 1.0, (340, 520, 380, 545)),
        ("開始時に獲得", 1.0, (120, 190, 260, 210)),
        ("テストカード", 1.0, (120, 230, 300, 250)),
        ("10", 1.0, (180, 60, 200, 80)),
        ("20", 1.0, (316, 60, 336, 80)),
        ("30", 1.0, (458, 60, 478, 80)),
        ("40", 1.0, (620, 60, 640, 80)),
    ]
    page2_boxes = [
        ("2/2", 1.0, (340, 520, 380, 545)),
        ("Vo+12", 1.0, (60, 200, 200, 220)),
    ]
    monkeypatch.setattr("hiro.vision.deck.card_from_name", lambda name: {"card_id": "c1", "name": name, "upgrade": 0})
    picker = SimpleNamespace(
        _detail_ocr=lambda img: page1_boxes if img == "p1" else page2_boxes,
        ocr=lambda _img: [],
    )
    reader = MemoryReads(picker)
    # 无论先拍到第 2 页还是第 1 页，后台都按 OCR 页码正确解析
    parsed = reader._read("p2", "p1")
    assert parsed["card"]["card_id"] == "c1"
    assert parsed["stats"] == {"Vo": 10, "Da": 20, "Vi": 30, "hp": 40}
    assert parsed["abilities"] == [{"text": "Vo+12", "disabled": False}]

    thumb = np.zeros((24, 48), dtype=np.float32)
    row = [{"col": 0, "thumb": thumb}, {"col": 1, "thumb": thumb}, {"col": 2, "thumb": thumb + 80}]
    selected = []
    accepted = {"card": {"card_id": "read"}, "stats": {"Vo": 12}, "abilities": [{"text": "Vo+12"}]}
    dev = SimpleNamespace(
        select_checked=lambda c: (selected.append(c["col"]) is None, None),
        read_selected=lambda: accepted,
    )
    recall_reader = MemoryReads(dev)
    recall_reader.pending = {i: ({"thumb": thumb}, {"slot": i}, None) for i in range(3)}
    rows = [{"slot": 0}, {"slot": 1, "suspect": "card_unread"}, {"slot": 2, "suspect": "card_unread"}]
    monkeypatch.setattr(mp, "iter_rows", lambda _: iter([(0, row)]))
    recall_reader.recall(rows)
    assert selected == [1]
    assert rows[1]["card"] == accepted["card"] and rows[2]["suspect"] == "card_unread"


def test_idol_scan_ab_collects_cards_and_exits(monkeypatch, record_property):
    images = [np.zeros((1280, 720, 3), dtype=np.uint8) for _ in range(2)]
    boxes = {
        id(img): [("SSR", (60, 40, 100, 70)), (f"【{title}】", (200, 25, 360, 50)),
                  (char, (200, 60, 320, 82)), ("センス", (600, 75, 690, 98))]
        for img, (char, title) in zip(images, (("篠澤広", "テスト"), ("花海咲季", "ステージ")))
    }  # fmt: skip

    def run(enabled):
        monkeypatch.setenv("HIRO_SCAN_PIPELINE", str(enabled))
        taps = []

        def shoot():
            return images[int(bool(taps) and taps[-1][0] != idol_scan.COL_X[0])]

        start = time.perf_counter()
        res = idol_scan.scan(shoot, lambda x, y: taps.append((x, y)), lambda *_: None,
                             lambda img: boxes[id(img)], sleep=lambda _: None,
                             max_screens=1, on_list=lambda _img: True)  # fmt: skip
        record_property(f"pipeline_{enabled}_seconds", time.perf_counter() - start)
        assert res["complete"] and taps[-1] == idol_scan.BACK
        return res["idols"]

    off, on = run(0), run(1)
    assert on == off and [c["character"] for c in on] == ["篠澤広", "花海咲季"]


def test_memory_scan_ab_drains_recalls_and_saves(monkeypatch, tmp_path, record_property):
    row = [{"col": i, "hash": f"h{i}", "thumb": np.full((24, 48), i * 50, dtype=np.float32)} for i in range(2)]
    monkeypatch.setattr(mp, "page_rows", lambda _img: [row])
    monkeypatch.setattr("hiro.vision.deck.card_from_name", lambda name: {"card_id": name, "name": name, "upgrade": 0})
    controls = [("キャンセル", 1, (200, 1135, 270, 1185)), ("決定", 1, (0, 0, 1, 1)), ("編成詳細", 1, (0, 0, 1, 1))]

    def ocr(img):
        slot, page = map(int, img[0, 0, :2])
        if img.shape[0] != mp.DETAIL_OCR_BOTTOM:
            return controls
        boxes = [(f"{page}/2", 1.0, (340, 520, 380, 545))]
        if page == 1:
            return boxes + [("開始時に獲得", 1.0, (120, 190, 260, 210)), (f"テスト{slot}", 1.0, (120, 230, 300, 250))]
        return boxes + [(f"Vo+{slot + 12}", 1.0, (60, 200, 200, 220))]

    frames = {}
    for slot in range(2):
        for page in (1, 2):
            img = np.zeros((1280, 720, 3), dtype=np.uint8)
            img[: mp.DETAIL_OCR_BOTTOM] = page * 80
            img[0, 0, :2] = (slot, page)
            frames[slot, page] = img

    def run(enabled):
        monkeypatch.setenv("HIRO_SCAN_PIPELINE", str(enabled))
        slot, page, recovered, closed = 0, 1, False, False
        selected = []

        def shoot():
            # 第二格第一次 OCR 仍显示第一格详情。同步路径等一拍重读，异步路径按槽位回访。
            return frames[slot if recovered else 0, page]

        def click(x, y):
            nonlocal page, closed
            if (x, y) in (mp.PAGE_NEXT, mp.PAGE_PREV):
                page = 2 if (x, y) == mp.PAGE_NEXT else 1
            else:
                assert (x, y) == (235, 1160)
                closed = True

        def sleep(seconds):
            nonlocal recovered
            if seconds == 1.0:
                recovered = True

        picker = mp.Picker(shoot, click, lambda *_: None, ocr=lambda img: [] if closed else ocr(img), sleep=sleep)

        def select(cell):
            nonlocal slot, recovered
            slot = cell["col"]
            if slot in selected:
                recovered = True
            selected.append(slot)
            picker._selected_img = shoot()
            return True, picker._selected_img

        picker.select_checked = select
        out = tmp_path / f"memory-{enabled}.json"
        start = time.perf_counter()
        inv = mp.scan(picker, out)
        record_property(f"pipeline_{enabled}_seconds", time.perf_counter() - start)
        assert inv["complete"] and inv["suspects"] == 0 and not inv["gaps"] and closed
        assert selected == ([0, 1, 1] if enabled else [0, 1])
        assert json.loads(out.read_text(encoding="utf-8")) == inv
        return inv["entries"]

    off, on = run(0), run(1)
    assert on == off
    assert [(e["slot"], e["card"]["card_id"], e.get("suspect")) for e in on] == [
        (0, "テスト0", None),
        (1, "テスト1", None),
    ]


def test_memory_reads_calibrates_and_tracks_page_across_slices(monkeypatch):
    p1, p2 = object(), object()
    p1_boxes = [
        ("1/2", 1.0, (340, 520, 380, 545)),
        ("開始時に獲得", 1.0, (120, 190, 260, 210)),
        ("テストカード", 1.0, (120, 230, 300, 250)),
    ]
    p2_boxes = [("2/2", 1.0, (340, 520, 380, 545)), ("Vo+12", 1.0, (60, 200, 200, 220))]
    monkeypatch.setattr("hiro.vision.deck.card_from_name", lambda name: {"card_id": "c1", "name": name, "upgrade": 0})
    monkeypatch.setattr(mp, "stats_with_fallback", lambda *_a, **_kw: {"Vo": 1, "Da": 2, "Vi": 3, "hp": 4})

    class FakePicker:
        def __init__(self, start_page: int):
            self.page = start_page
            self.clicks: list[tuple[int, int]] = []
            self._page = None  # 新片尚未写入 picker._page，测首格自校准

        def select_checked(self, _cell):
            return True, p1 if self.page == 1 else p2

        def ensure_open(self, img=None):
            return []

        def _detail_ocr(self, img):
            return p1_boxes if img is p1 else p2_boxes

        def ocr(self, _img):
            return [("キャンセル", 1, (0, 0, 1, 1)), ("決定", 1, (0, 0, 1, 1)), ("編成詳細", 1, (0, 0, 1, 1))]

        def click(self, x, y):
            self.clicks.append((x, y))
            if (x, y) == mp.PAGE_NEXT and self.page == 1:
                self.page = 2
            elif (x, y) == mp.PAGE_PREV and self.page == 2:
                self.page = 1

        def _wait_change(self, before, _roi):
            cur = p1 if self.page == 1 else p2
            return cur is not before, cur

    # 模拟上一片奇数格结束时 UI 停在第 2 页：首格自校准后直接点 PAGE_PREV（一次命中、不触发 3s 超时），且后续不反相
    picker = FakePicker(start_page=2)
    reader1 = MemoryReads(picker)
    reader1.queue.start()
    reader1.capture({"col": 0}, {"slot": 0})
    assert picker.clicks == [mp.PAGE_PREV]
    assert reader1._page == 1 and picker._page == 1

    # 如果被外部状态意外拨回第 2 页但 _page 误记为 1：alt_btn(PAGE_PREV) 命中后必须更新为 1（而非 3-1=2 导致死锁）
    picker.page = 2
    reader1._page = 1
    picker.clicks.clear()
    reader1.capture({"col": 1}, {"slot": 1})
    assert picker.clicks == [mp.PAGE_NEXT, mp.PAGE_PREV]
    assert reader1._page == 1 and picker._page == 1

    # 下一格应直接点 PAGE_NEXT（无需 alt_btn），并停在第 2 页；下一片新建 MemoryReads 直接继承 picker._page == 2
    picker.clicks.clear()
    reader1.capture({"col": 2}, {"slot": 2})
    assert picker.clicks == [mp.PAGE_NEXT]
    assert reader1._page == 2 and picker._page == 2
    assert len(reader1.records(drain=True)) == 3

    reader2 = MemoryReads(picker)
    picker.clicks.clear()
    reader2.queue.start()
    reader2.capture({"col": 0}, {"slot": 0})
    assert picker.clicks == [mp.PAGE_PREV]
    assert len(reader2.records(drain=True)) == 1


def test_select_checked_stops_waiting_once_target_cell_selected(monkeypatch):
    monkeypatch.setenv("HIRO_SCAN_PIPELINE", "1")
    from tests.test_memory_picker import _bracketed

    rect_a = [35, 585, 210, 120]
    rect_b = [255, 585, 210, 120]
    img_a = _bracketed(rect_a)
    img_b = _bracketed(rect_b)
    # 两帧 DETAIL_ROI 像素完全相同（roi_diff=0 <= 6），但橙框已从 rect_a 切到 rect_b
    frames = iter([img_a, img_b, img_b])
    sleeps = []
    taps = []
    p = mp.Picker(
        lambda: next(frames),
        lambda x, y: taps.append((x, y)),
        lambda *_: None,
        ocr=lambda _im: [("キャンセル", 1, (0, 0, 1, 1)), ("決定", 1, (0, 0, 1, 1)), ("編成詳細", 1, (0, 0, 1, 1))],
        clock=iter([0.0, 0.1, 0.2, 5.0, 5.1, 10.0]).__next__,
        sleep=sleeps.append,
    )
    changed, got = p.select_checked({"rect": rect_b, "center": [360, 645], "row": 0})
    assert changed is False and got is img_b and taps == [(360, 645)]
    # 橙框一确认就仅睡 0.35s 渐入后返回，不触发 0.8s 重试与二次 3s 超时
    assert sleeps == [0.35]


def test_memory_recall_skips_unconfirmed_selection(monkeypatch):
    from tests.test_memory_picker import _bracketed

    thumb = np.zeros((24, 48), dtype=np.float32)
    rect_target = [255, 585, 210, 120]
    rect_other = [35, 585, 210, 120]
    row = [{"col": 1, "thumb": thumb, "rect": rect_target}]
    read_calls = []
    dev = SimpleNamespace(
        select_checked=lambda _c: (False, _bracketed(rect_other)),
        read_selected=lambda: read_calls.append(1) or {"card": {"card_id": "wrong"}},
    )
    reader = MemoryReads(dev)
    reader.pending = {1: ({"thumb": thumb}, {"slot": 1}, None)}
    rows = [{"slot": 1, "suspect": "card_unread"}]
    monkeypatch.setattr(mp, "iter_rows", lambda _: iter([(0, row)]))
    reader.recall(rows)
    assert read_calls == []
    assert rows[0]["suspect"] == "card_unread"


def test_idol_scan_async_collects_completed_reads_before_list_lost(monkeypatch):
    monkeypatch.setenv("HIRO_SCAN_PIPELINE", "1")
    frame = np.zeros((1280, 720, 3), dtype=np.uint8)
    boxes = [
        ("SSR", (60, 40, 100, 70)),
        ("【テスト】", (200, 25, 360, 50)),
        ("篠澤広", (200, 60, 320, 82)),
        ("センス", (600, 75, 690, 98)),
    ]
    ocr_done = Event()

    def fake_ocr(_img):
        ocr_done.set()
        return boxes

    # 第 1 格进列表、点完校验通过后提交后台 OCR；第 2 格点击前等待第 1 格 OCR 跑完再模拟离开一览
    calls = 0

    def on_list(_img):
        nonlocal calls
        calls += 1
        if calls <= 2:
            return True
        assert ocr_done.wait(1)
        return False

    with pytest.raises(idol_scan.ListLost) as exc_info:
        idol_scan.scan(
            shoot=lambda: frame,
            tap=lambda *_a: None,
            swipe=lambda *_a: None,
            ocr=fake_ocr,
            sleep=lambda _s: None,
            max_screens=1,
            on_list=on_list,
        )
    assert len(exc_info.value.partial["idols"]) == 1
    assert exc_info.value.partial["idols"][0]["character"] == "篠澤広"


def test_memory_scan_preserves_completed_pipeline_entries_on_picker_closed(monkeypatch, tmp_path):
    monkeypatch.setenv("HIRO_SCAN_PIPELINE", "1")
    monkeypatch.setattr("hiro.vision.deck.card_from_name", lambda name: {"card_id": "c1", "name": name, "upgrade": 0})
    monkeypatch.setattr(mp, "stats_with_fallback", lambda *_a, **_kw: {"Vo": 1, "Da": 2, "Vi": 3, "hp": 4})

    frame = np.zeros((1280, 720, 3), dtype=np.uint8)
    row = [
        {
            "row": 0,
            "col": 0,
            "center": [140, 645],
            "rect": [35, 585, 210, 120],
            "hash": "h0",
            "thumb": np.zeros((24, 48)),
        },
        {
            "row": 0,
            "col": 1,
            "center": [360, 645],
            "rect": [255, 585, 210, 120],
            "hash": "h1",
            "thumb": np.zeros((24, 48)),
        },
    ]
    monkeypatch.setattr(mp, "page_rows", lambda _img: [row])

    p1_boxes = [
        ("1/2", 1.0, (340, 520, 380, 545)),
        ("開始時に獲得", 1.0, (120, 190, 260, 210)),
        ("テストカード", 1.0, (120, 230, 300, 250)),
    ]
    p2_boxes = [("2/2", 1.0, (340, 520, 380, 545)), ("Vo+12", 1.0, (60, 200, 200, 220))]

    class FakePicker:
        def __init__(self):
            self.calls = 0
            self.formation_may_have_changed = False
            self._page = 1
            self.first_done = Event()

        def clock(self):
            return 0.0

        def shoot(self):
            return frame

        def ocr(self, _img):
            return [("キャンセル", 1, (0, 0, 1, 1)), ("決定", 1, (0, 0, 1, 1)), ("編成詳細", 1, (0, 0, 1, 1))]

        def _detail_ocr(self, img):
            if img == "p2":
                self.first_done.set()
            return p1_boxes if img == "p1" else p2_boxes

        def snap(self, *_a):
            return None

        def click(self, *_a):
            return None

        def select_checked(self, _cell):
            self.calls += 1
            if self.calls == 2:
                assert self.first_done.wait(1)
                time.sleep(0.05)
                raise mp.PickerClosed("选择页关了")
            return True, "p1"

        def ensure_open(self, img=None):
            return []

        def _wait_change(self, _before, _roi):
            return True, "p2"

    monkeypatch.setattr(mp, "to_top", lambda p: frame)
    out = tmp_path / "inv.json"
    inv = mp.scan(FakePicker(), out)
    assert inv["formation_may_have_changed"] is True
    assert len(inv["entries"]) == 1
    assert inv["entries"][0]["slot"] == 0
    saved = json.loads(out.read_text(encoding="utf-8"))
    assert len(saved["entries"]) == 1


def test_memory_scan_skips_pipeline_when_native_memory_present(monkeypatch, tmp_path):
    monkeypatch.setenv("HIRO_SCAN_PIPELINE", "1")
    monkeypatch.setattr("hiro.vision.deck.card_from_name", lambda name: {"card_id": "c1", "name": name, "upgrade": 0})
    monkeypatch.setattr(mp, "stats_with_fallback", lambda *_a, **_kw: {"Vo": 1, "Da": 2, "Vi": 3, "hp": 4})

    class UnexpectedPipeline:
        def __init__(self, *_a, **_kw):
            raise AssertionError("native_memory 已就绪时不应启动异步 MemoryReads 流水线")

    monkeypatch.setattr("hiro.produce.memory_scan_pipeline.MemoryReads", UnexpectedPipeline)
    frame = np.zeros((1280, 720, 3), dtype=np.uint8)
    monkeypatch.setattr(mp, "to_top", lambda p: frame)
    monkeypatch.setattr(mp, "page_rows", lambda _img: [])
    monkeypatch.setattr(mp, "back_to_picker", lambda *_a: frame)
    monkeypatch.setattr(mp, "scroll_moved", lambda *_a: (False, frame))
    monkeypatch.setattr(mp, "_at_end", lambda *_a: None)

    class NativePicker:
        native_memory = object()

        def clock(self):
            return 0.0

        def shoot(self):
            return frame

        def ocr(self, _img):
            return [("キャンセル", 1, (0, 0, 1, 1)), ("決定", 1, (0, 0, 1, 1)), ("編成詳細", 1, (0, 0, 1, 1))]

        def snap(self, *_a):
            return None

        def swipe(self, *_a):
            return None

        def click(self, *_a):
            return None

    out = tmp_path / "native-inv.json"
    inv = mp.scan(NativePicker(), out, close=False)
    assert inv["entries"] == []
    assert "aborted" not in inv


def test_recall_picker_closed_preserves_repaired_entries(monkeypatch, tmp_path):
    monkeypatch.setenv("HIRO_SCAN_PIPELINE", "1")
    frame = np.zeros((1280, 720, 3), dtype=np.uint8)
    monkeypatch.setattr(mp, "to_top", lambda p: frame)
    monkeypatch.setattr(mp, "page_rows", lambda _img: [])
    monkeypatch.setattr(mp, "back_to_picker", lambda *_a: frame)
    monkeypatch.setattr(mp, "scroll_moved", lambda *_a: (False, frame))
    monkeypatch.setattr(mp, "_at_end", lambda _picker, inv, _img, _pages: inv.update(complete=True))

    drained = [
        {"slot": 0, "cell": [0, 0], "card": {}, "abilities": [], "suspect": "card_unread"},
        {"slot": 1, "cell": [0, 1], "card": {}, "abilities": [], "suspect": "card_unread"},
    ]
    stale = [dict(r) for r in drained]

    class FakeReads:
        def __init__(self, _picker):
            self.queue = SimpleNamespace(start=lambda: None, close=lambda **_kw: None)

        def records(self, *, drain=False):
            return [dict(r) for r in (drained if drain else stale)]

        def recall(self, entries):
            entries[0] = {
                "slot": 0,
                "cell": [0, 0],
                "card": {"card_id": "repaired-c0"},
                "abilities": ["a"],
            }
            raise mp.PickerClosed("补读第 2 格时误点决定")

    monkeypatch.setattr("hiro.produce.memory_scan_pipeline.MemoryReads", FakeReads)

    class RecallPicker:
        formation_may_have_changed = False

        def clock(self):
            return 0.0

        def shoot(self):
            return frame

        def ocr(self, _img):
            return [("キャンセル", 1, (0, 0, 1, 1)), ("決定", 1, (0, 0, 1, 1)), ("編成詳細", 1, (0, 0, 1, 1))]

        def snap(self, *_a):
            return None

        def ensure_open(self, img=None):
            return []

    out = tmp_path / "recall-inv.json"
    inv = mp.scan(RecallPicker(), out, close=False)
    assert inv["formation_may_have_changed"] is True
    assert inv["complete"] is False
    assert inv["entries"][0]["card"]["card_id"] == "repaired-c0"
    assert "suspect" not in inv["entries"][0]
    assert inv["entries"][1]["suspect"] == "card_unread"


def test_pipeline_verifies_picker_open_before_swiping_next_page(monkeypatch, tmp_path):
    monkeypatch.setenv("HIRO_SCAN_PIPELINE", "1")
    monkeypatch.setattr("hiro.vision.deck.card_from_name", lambda name: {"card_id": "c1", "name": name, "upgrade": 0})
    monkeypatch.setattr(mp, "stats_with_fallback", lambda *_a, **_kw: {"Vo": 1, "Da": 2, "Vi": 3, "hp": 4})

    frame = np.zeros((1280, 720, 3), dtype=np.uint8)
    row = [
        {
            "row": 0,
            "col": 0,
            "center": [140, 645],
            "rect": [35, 585, 210, 120],
            "hash": "h0",
            "thumb": np.zeros((24, 48)),
        }
    ]
    monkeypatch.setattr(mp, "page_rows", lambda _img: [row])
    p1_boxes = [
        ("1/2", 1.0, (340, 520, 380, 545)),
        ("開始時に獲得", 1.0, (120, 190, 260, 210)),
        ("テストカード", 1.0, (120, 230, 300, 250)),
    ]
    p2_boxes = [("2/2", 1.0, (340, 520, 380, 545)), ("Vo+12", 1.0, (60, 200, 200, 220))]
    swipes = []

    class SwipeGuardPicker:
        def __init__(self):
            self.formation_may_have_changed = False
            self._page = 1
            self.closed_after_capture = False

        def clock(self):
            return 0.0

        def shoot(self):
            return frame

        def ocr(self, _img):
            return [("キャンセル", 1, (0, 0, 1, 1)), ("決定", 1, (0, 0, 1, 1)), ("編成詳細", 1, (0, 0, 1, 1))]

        def _detail_ocr(self, img):
            return p1_boxes if img == "p1" else p2_boxes

        def snap(self, *_a):
            return None

        def click(self, *_a):
            return None

        def swipe(self, *a, **kw):
            swipes.append(a)

        def select_checked(self, _cell):
            return True, "p1"

        def ensure_open(self, img=None):
            if img is frame:
                raise mp.PickerClosed("队列阻塞期间选择页已关")
            return []

        def _wait_change(self, _before, _roi):
            self.closed_after_capture = True
            return True, "p2"

    monkeypatch.setattr(mp, "to_top", lambda p: frame)
    out = tmp_path / "swipe-guard.json"
    inv = mp.scan(SwipeGuardPicker(), out)
    assert swipes == []
    assert inv["formation_may_have_changed"] is True


def test_pipeline_on_by_default(monkeypatch):
    """12-08 用户定：截图和识别并行缺省开；HIRO_SCAN_PIPELINE=0 关（排查问题时用）。"""
    from hiro.produce import scan_pipeline

    monkeypatch.delenv("HIRO_SCAN_PIPELINE", raising=False)
    assert scan_pipeline.enabled()
    for off in ("0", "off", "false", " 0 "):
        monkeypatch.setenv("HIRO_SCAN_PIPELINE", off)
        assert not scan_pipeline.enabled(), off
    monkeypatch.setenv("HIRO_SCAN_PIPELINE", "1")
    assert scan_pipeline.enabled()


def test_memory_records_survive_cancelled_and_failed_reads():
    """#469 review（流水线缺省开后这条路是默认）：records() 原来直接 job.result()，某一格识别出错（或任务被取消）就整次回忆扫描抛出、
    读完的格子跟着丢。现在：取消的跳过，出错的那格当没读到（suspect=detail_capture_incomplete，留给补读）。"""
    from concurrent.futures import Future

    reads = MemoryReads.__new__(MemoryReads)
    reads.queue = SimpleNamespace(close=lambda **kw: None)
    ok, bad, cancelled = Future(), Future(), Future()
    ok.set_result({"card": {"card_id": "p_card-02-men-2_001"}})
    bad.set_exception(RuntimeError("ocr failed"))
    cancelled.cancel()
    reads.pending = {0: ({}, {"slot": 0}, ok), 1: ({}, {"slot": 1}, bad), 2: ({}, {"slot": 2}, cancelled)}
    for drain in (False, True):
        out = reads.records(drain=drain)
        assert [r["slot"] for r in out] == [0, 1]
        assert "suspect" not in out[0] and out[1]["suspect"] == "detail_capture_incomplete"


# ---------------------------------------------------------------- 编成位：空编成用像素确认（12-09 一键全收集提速）


def _formation_frame(name):
    import os
    from pathlib import Path

    import cv2

    p = Path(os.environ.get("HIRO_FIXTURES", Path(__file__).parent / "fixtures")) / "formation_menu" / name
    if not p.exists():
        pytest.skip(f"需要实机截图 formation_menu/{name}")
    return cv2.resize(cv2.imread(str(p)), (720, 1280))


def _patch_menu(monkeypatch, moves, cur):
    monkeypatch.setattr(fm.Menu, "__init__", lambda self, dev: setattr(self, "last_texts", []))
    monkeypatch.setattr(fm.Menu, "open", lambda self: None)
    monkeypatch.setattr(fm.Menu, "ensure_mode", lambda self, _: None)
    monkeypatch.setattr(fm.Menu, "ensure_tab", lambda self, _: None)

    def move(_, number):
        cur["n"] = number
        moves.append(number)

    monkeypatch.setattr(fm.Menu, "ensure_set", move)


@pytest.mark.fixtures
def test_empty_support_sets_confirmed_by_pixels_without_going_back(monkeypatch):
    """B2（12-08 Mac）：空支援卡编成约 17.5 s / 号——识别队列读出 0 格后要翻回去、连读 4 次整屏 OCR 才信。
    实机连拍（formation-burst，12-09）：翻号后约 0.6 s 内格子滑完，之后不再变；没有「先显示＋、过一会儿冒出卡」。
    现在翻到号后隔一下再截一帧，两帧 5 格都是「＋」、格区不动就当空编成，不再翻回去补读。"""
    monkeypatch.setenv("HIRO_SCAN_PIPELINE", "1")
    empty, full = _formation_frame("hajime-support13.jpg"), _formation_frame("hajime-support1.jpg")
    moves, cur = [], {"n": 0}
    _patch_menu(monkeypatch, moves, cur)
    settled = []
    monkeypatch.setattr("hiro.produce.formation_writer._settled_step2", lambda *a, **k: settled.append(cur["n"]))
    slot = {"support_card_id": "s_card", "level": 1}

    frames = {n: (empty if n in (2, 3) else full).copy() for n in (1, 2, 3, 4)}  # 每号一张：识别队列异步读，按画面认号

    def read_formation(img):
        n = next(k for k, v in frames.items() if v is img)
        return {"view": "formation", "number": n, "slots": [] if n in (2, 3) else [slot] * 5}

    dev = SimpleNamespace(shoot=lambda: frames[cur["n"] or 1], sleep=lambda _: None)  # 没翻号前停在 1 号
    out = formation_survey.survey(dev, "nia", kinds=("support",), sets=(1, 2, 3, 4), read_formation=read_formation)
    assert moves == [1, 2, 3, 4] and settled == []  # 没翻回去、没做稳定读
    assert out["complete"] and [r["filled"] for r in out["sets"]] == [5, 0, 0, 5]
    assert [r["cards"] for r in out["sets"]][1] == [None] * 5


@pytest.mark.fixtures
def test_empty_looking_frame_that_turns_into_cards_is_not_confirmed(monkeypatch):
    """第一帧 5 格都是「＋」，隔一下再截已经有卡（还在过场）：不当空编成，照旧送识别、读出几格算几格。"""
    monkeypatch.setenv("HIRO_SCAN_PIPELINE", "1")
    empty, full = _formation_frame("hajime-support13.jpg"), _formation_frame("hajime-support1.jpg")
    moves, cur = [], {"n": 0}
    _patch_menu(monkeypatch, moves, cur)
    on2 = {"n": 0}  # 翻到 2 号以后截了几张（不用全局截图计数：#509 每趟开头多截一帧读圆点，全局计数会错开）
    empties = []

    def shoot():
        if cur["n"] != 2:
            return full
        on2["n"] += 1
        if on2["n"] == 1:  # 2 号翻过去的第一帧还是空格
            empties.append(1)
            return empty
        return full

    slot = {"support_card_id": "s_card", "level": 1}

    def read_formation(img):
        return {"view": "formation", "number": cur["n"], "slots": [] if img is empty else [slot] * 5}

    dev = SimpleNamespace(shoot=shoot, sleep=lambda _: None)
    out = formation_survey.survey(dev, "nia", kinds=("support",), sets=(1, 2), read_formation=read_formation)
    assert empties == [1]  # 确实给了那张空帧（不然这条测试什么也没测）
    assert [r["filled"] for r in out["sets"]] == [5, 5]


@pytest.mark.fixtures
def test_empty_memory_sets_confirmed_by_pixels_without_going_back(monkeypatch):
    monkeypatch.setenv("HIRO_SCAN_PIPELINE", "1")
    frame = _formation_frame("nia-memory17-empty-dmm-20261208.jpg")
    moves, cur = [], {"n": 0}
    _patch_menu(monkeypatch, moves, cur)
    settled = []
    monkeypatch.setattr(fm, "_settle_icons", lambda *a, **k: settled.append(cur["n"]) or [])

    frames = {n: frame.copy() for n in (1, 2, 3)}  # 每号一张：识别队列异步读，按画面认号

    def icons(img):
        n = next(k for k, v in frames.items() if v is img)
        return [{"slot": i, "card": None, "known": False, "empty": True} for i in range(4)] if n != 1 else \
            [{"slot": i, "card": f"m{i}", "known": True, "empty": False} for i in range(4)]  # fmt: skip

    dev = SimpleNamespace(shoot=lambda: frames[cur["n"] or 1], sleep=lambda _: None)
    out = formation_survey.survey(dev, "nia", kinds=("memory",), sets=(1, 2, 3), read_icons=icons)
    assert sorted(moves) == [1, 2, 3] and settled == []  # 每号只到一次（帧上圆点停在 17 号：就近倒着读）
    assert out["complete"] and [r["filled"] for r in out["sets"]] == [4, 0, 0]


@pytest.mark.fixtures
@pytest.mark.parametrize(
    ("kind", "name"), [("support", "hajime-support13.jpg"), ("memory", "nia-memory17-empty-dmm-20261208.jpg")]
)
def test_empty_looking_frames_that_differ_are_not_confirmed(kind, name):
    """复核（12-09）：两帧都像空编成、但格区在变（过场 / 贴图晚到）：不确认。回忆原来核对的 y 范围写成了图标的 x（222–352），看不到图标。"""
    img = _formation_frame(name)
    y1, y2 = {"support": (640, 930), "memory": (345, 475)}[kind]  # 只动格子 / 大图标那一条（别的地方不变）
    moved = img.copy()
    moved[y1:y2] = np.roll(img[y1:y2], 6, axis=1)  # 格子横移 6 像素：仍像空的，但格区两帧差很大
    dev = SimpleNamespace(shoot=lambda: moved, sleep=lambda _: None)
    assert formation_survey._looks_empty(kind, moved, None) is not None
    assert formation_survey._confirmed_empty(dev, kind, img, None) is None


def test_black_frames_are_not_an_empty_memory_set():
    """复核（12-09）：Mac 锁屏时截图拿全黑帧顶上：回忆 4 个图标标准差都是 0，原来算全空，两帧 0.4 s 就确认成空编成。"""
    black = np.zeros((1280, 720, 3), np.uint8)
    dev = SimpleNamespace(shoot=lambda: black, sleep=lambda _: None)
    assert formation_survey._confirmed_empty(dev, "memory", black, None) is None
    white = np.full((1280, 720, 3), 255, np.uint8)
    assert formation_survey._looks_empty("memory", white, None) is None


@pytest.mark.fixtures
def test_memory_empty_check_is_pixels_only(monkeypatch):
    """复核（12-09）：判空只看 4 个图标灰度，不跑整套图标识别（有卡的号原来每号在主线程多识别一遍，约 0.14 s）。"""

    def boom(img):
        raise AssertionError("判空不该调识别")

    monkeypatch.setattr(fm, "read_memory_icons", boom)
    empty = _formation_frame("nia-memory17-empty-dmm-20261208.jpg")
    full = _formation_frame("hif-memory1.jpg")
    assert formation_survey._looks_empty("memory", empty, None) == [None] * 4
    assert formation_survey._looks_empty("memory", full, None) is None


# ---------------------------------------------------------------- 编成位：从当前停的号就近读（12-09 提速探索）


def _order_fixture(monkeypatch, start_frame_name):
    monkeypatch.setenv("HIRO_SCAN_PIPELINE", "1")
    start = _formation_frame(start_frame_name)
    moves, cur = [], {"n": None}
    _patch_menu(monkeypatch, moves, cur)
    made = {}

    def shoot():
        img = start.copy()  # 圆点停在 start 那一号（翻号只记 moves，不重画）
        made[id(img)] = cur["n"]
        return img

    slot = {"support_card_id": "s_card", "level": 1}

    def read_formation(img):
        return {"view": "formation", "number": made[id(img)], "slots": [slot] * 5}

    return SimpleNamespace(shoot=shoot, sleep=lambda _: None), moves, read_formation


@pytest.mark.fixtures
def test_formation_reads_downward_when_menu_rests_at_20(monkeypatch):
    """探索（12-09，Mac 9077 / 67ce / 2ebf）：游戏按「模式 × 页签」各记各的编成号，上次扫完都停在 20 号；
    下一次一键全收集每趟都从 20 翻回 1，每趟白翻 26–48 s、没有日志。现在停在后半段就 20 → 1 倒着读，输出照旧按号升序。"""
    dev, moves, read_formation = _order_fixture(monkeypatch, "hif-support20.jpg")
    out = formation_survey.survey(dev, "nia", kinds=("support",), sets=range(1, 21), read_formation=read_formation)
    assert moves[:20] == list(range(20, 0, -1))
    assert [r["set"] for r in out["sets"]] == list(range(1, 21))


@pytest.mark.fixtures
def test_formation_reads_upward_when_menu_rests_low(monkeypatch):
    dev, moves, read_formation = _order_fixture(monkeypatch, "hajime-support1.jpg")
    out = formation_survey.survey(dev, "nia", kinds=("support",), sets=range(1, 21), read_formation=read_formation)
    assert moves[:20] == list(range(1, 21))
    assert [r["set"] for r in out["sets"]] == list(range(1, 21))


# ---------------------------------------------------------------- 回忆逐格：上一格翻页后那帧直接当下一格的「点之前」（12-09 提速探索）


def _counting_picker(clock_box):
    shots = {"n": 0}
    img = np.zeros((1280, 720, 3), dtype=np.uint8)

    def shoot():
        shots["n"] += 1
        return img

    picker = mp.Picker(
        shoot, lambda *a: None, lambda *a: None, ocr=lambda im: [], clock=lambda: clock_box["t"], sleep=lambda s: None
    )
    picker.ensure_open = lambda boxes=None, img=None: []
    return picker, shots, img


def test_select_reuses_the_frame_left_by_the_previous_cell(monkeypatch):
    """探索（12-09）：回忆逐格每格至少 5 次截图（MuMu adb 每次约 214 ms），其中「点之前」那张就是上一格翻页后刚截的那帧，
    中间什么都没点。上一格留下的帧（同一屏、1.5 s 内）直接用，不再截。"""
    monkeypatch.setenv("HIRO_SCAN_PIPELINE", "1")
    clock = {"t": 0.0}
    picker, shots, img = _counting_picker(clock)
    monkeypatch.setattr(picker, "_wait_select", lambda before, cell, timeout=3.0: (True, True, img))
    picker.offer_frame(img)
    picker.select_checked({"center": (100, 700)})
    assert shots["n"] == 0  # 「点之前」没截


def test_offered_frame_is_dropped_after_scroll_or_when_stale(monkeypatch):
    monkeypatch.setenv("HIRO_SCAN_PIPELINE", "1")
    clock = {"t": 0.0}
    picker, shots, img = _counting_picker(clock)
    monkeypatch.setattr(picker, "_wait_select", lambda before, cell, timeout=3.0: (True, True, img))
    picker.offer_frame(img)
    picker.scroll(1)  # 滑过列表：上一格的帧作废
    n = shots["n"]
    picker.select_checked({"center": (100, 700)})
    assert shots["n"] == n + 1
    picker.offer_frame(img)
    clock["t"] += 2.0  # 放久了也作废
    n = shots["n"]
    picker.select_checked({"center": (100, 700)})
    assert shots["n"] == n + 1
    n = shots["n"]
    picker.select_checked({"center": (100, 700)})  # 用一次就清
    assert shots["n"] == n + 1


def test_capture_hands_its_last_frame_to_the_next_cell(monkeypatch):
    """复核（12-09）：交帧 / 取帧的接线（真 Picker + 真 MemoryReads.capture）：第 2 格「点之前」就是第 1 格翻完页的那帧；
    那帧里第 2 格已经是选中的就不点（再点已选中的格可能被当成「決定」）；中间滑过列表就重新截。"""
    monkeypatch.setenv("HIRO_SCAN_PIPELINE", "1")
    state = {"page": 1, "selected": None, "shots": 0}
    taps = []

    def frame():
        img = np.zeros((1280, 720, 3), dtype=np.uint8)
        x, y, w, h = mp.DETAIL_ROI
        col = {140: 1, 360: 2, 580: 3}.get(state["selected"], 0)
        img[y : y + h, x : x + w] = 40 + 60 * state["page"] + 20 * col  # 详情随选中格 / 页变
        return img

    def shoot():
        state["shots"] += 1
        return frame()

    def click(x, y):
        taps.append((x, y))
        if (x, y) == mp.PAGE_NEXT:
            state["page"] = 2
        elif (x, y) == mp.PAGE_PREV:
            state["page"] = 1
        else:
            state["selected"] = x

    picker = mp.Picker(shoot, click, lambda *a: None, ocr=lambda im: [], sleep=lambda s: None)
    picker.ensure_open = lambda boxes=None, img=None: []
    picker._detail_ocr = lambda img: [("1/2", 1.0, (340, 520, 380, 545))]
    seen_before = []
    real_wait = picker._wait_select

    def wait_select(before, cell, timeout=3.0):
        seen_before.append(before)
        return real_wait(before, cell, timeout=timeout)

    picker._wait_select = wait_select
    reads = MemoryReads(picker)
    monkeypatch.setattr(reads.queue, "submit", lambda fn, *a: None)
    offered = []
    real_offer = picker.offer_frame
    picker.offer_frame = lambda img: (offered.append(img), real_offer(img))[1]
    reads.capture({"center": (140, 700)}, {"slot": 0, "page": 0, "cell": [0, 0], "thumb": "a"})
    reads.capture({"center": (360, 700)}, {"slot": 1, "page": 0, "cell": [0, 1], "thumb": "b"})
    assert offered and seen_before[1] is offered[0]  # 第 2 格的基准就是第 1 格交出的帧

    # 交出的帧里第 3 格已经是选中的：不点
    monkeypatch.setattr(mp, "cell_selected", lambda img, cell: cell.get("center") == (580, 700))
    n = len(taps)
    picker.select_checked({"center": (580, 700), "rect": [475, 640, 210, 118]})
    assert len(taps) == n

    # 滑过列表：重新截
    monkeypatch.setattr(mp, "cell_selected", lambda img, cell: False)
    picker.offer_frame(frame())
    picker.scroll(1)
    shots = state["shots"]
    picker.select_checked({"center": (140, 840)})
    assert state["shots"] > shots
