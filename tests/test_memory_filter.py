"""回忆选择页的「ソート・フィルタ」弹窗（设计 5.4 / D10；坐标和文字来自 11-26 实机，见 Task 3 findings §2）。"""

from hiro.produce import memory_filter as mf

import pytest

# 弹窗「フィルタ」页里的内容（绝对 y，随滚动整体上移）：标题和复选框。タグ 组里也有 センス / ロジック / アノマリー，不能点错。
# 语义（11-26 实机）：复选框灰勾 = 没选，橙色 = 选中；一组里一个都没选 = 不按这组筛
FILTER_ITEMS = [
    ("アイドル", 200), ("全解除", 202), ("プロデュース用スキルカード", 830), ("プラン", 890),
    ("共通", 953), ("センス", 953), ("ロジック", 1027), ("アノマリー", 1029), ("スキルカードタイプ", 1091),
    ("メモリーアビリティ", 1500), ("プロデュース", 2100), ("全解除P", 2100), ("定期公演『初』", 2167),
    ("NEXT IDOL AUDITION", 2168), ("FESTIVAL", 2254), ("保護済みメモリー", 2400), ("タグ", 3000),
    ("センス", 3300), ("ロジック", 3360), ("アノマリー", 3360),
]  # fmt: skip
X = {"共通": 124, "センス": 451, "ロジック": 147, "アノマリー": 473, "全解除": 475, "全解除P": 475,
     "定期公演『初』": 180, "NEXT IDOL AUDITION": 531, "FESTIVAL": 152}  # fmt: skip
CHECKABLE = {"共通", "センス", "ロジック", "アノマリー", "定期公演『初』", "NEXT IDOL AUDITION", "FESTIVAL"}


class FakePicker:
    def __init__(self, sort="プロデュースクリアランク"):
        self.sort, self.popup, self.tab, self.offset = sort, False, "filter", 0
        self.pending_sort = sort
        # 11-26 实机：重置后全是灰勾 = 都没选（不筛选）；点一下变橙 = 选中，只显示选中的
        self.checked = set()
        self.clicks = []

    def shoot(self):
        return _icon_frame(getattr(self, "dir", "desc"))  # 选择页的升降序按钮（缺省新的在前）

    def sleep(self, s):
        pass

    def _visible(self):
        out = []
        if not self.popup:
            return [
                (self.sort, (430, 1040, 540, 1064)),
                ("キャンセル", (160, 1150, 270, 1172)),
                ("決定", (490, 1150, 540, 1172)),
            ]
        out += [("ソート・フィルタ", (100, 100, 280, 126)), ("ソート", (180, 1020, 240, 1044)), ("フィルタ", (480, 1020, 550, 1044)),
                ("キャンセル", (160, 1150, 270, 1172)), ("決定", (490, 1150, 540, 1172))]  # fmt: skip
        if self.tab == "sort":
            out += [("プロデュースクリアランク", (120, 264, 300, 288)), ("入手", (410, 264, 445, 288)),
                    ("アイドル", (100, 338, 170, 362)), ("タグ", (410, 338, 445, 362))]  # fmt: skip
        else:
            out.append(("フィルタをリセット", (460, 940, 610, 962)))
            for t, y in FILTER_ITEMS:
                sy = y - self.offset
                if 150 <= sy <= 920:
                    x = X.get(t, 200)
                    out.append((t.rstrip("P"), (x - 40, sy - 12, x + 40, sy + 12)))
        return out

    def ocr(self, img):
        return [(t, 1.0, b) for t, b in self._visible()]

    def swipe(self, x1, y1, x2, y2):
        if self.popup and self.tab == "filter":
            self.offset = max(0, min(3000, self.offset + (y1 - y2)))

    def click(self, x, y):
        self.clicks.append((x, y))
        hit = next((t for t, (x1, y1, x2, y2) in self._visible() if x1 <= x <= x2 and y1 <= y <= y2), None)
        hit = hit.lstrip("•") if hit else hit
        if not self.popup:
            if hit == self.sort:
                self.popup = True
            return
        if hit == "決定":
            self.popup, self.sort = False, self.pending_sort
        elif hit == "キャンセル":
            self.popup = False
        elif hit in ("ソート", "フィルタ"):
            self.tab = "sort" if hit == "ソート" else "filter"
        elif self.tab == "sort" and hit in ("プロデュースクリアランク", "入手", "アイドル", "タグ"):
            self.pending_sort = hit
        elif hit == "フィルタをリセット":
            self.checked = set()
        elif hit == "全解除":
            sec = [it for it in FILTER_ITEMS if it[1] - self.offset > y - 20]  # 这一行往下同一组
            grp = {"プロデュース": ("定期公演『初』", "NEXT IDOL AUDITION", "FESTIVAL")}
            near = next((t for t, yy in FILTER_ITEMS if t == "プロデュース" and abs(yy - self.offset - y) < 20), None)
            if near:
                self.checked -= {(t, yy) for t, yy in FILTER_ITEMS if t in grp[near]}
            del sec
        elif hit in CHECKABLE:
            item = min((it for it in FILTER_ITEMS if it[0] == hit), key=lambda it: abs(it[1] - self.offset - y))
            self.checked ^= {item}


def checked_in(p, lo, hi):
    return sorted(t for t, y in p.checked if lo <= y <= hi)


def test_apply_slice_sets_sort_plan_and_produce():
    p = FakePicker()
    before = mf.read_state(p)
    assert before == {"sort": "プロデュースクリアランク", "dir": "desc"}
    mf.apply_slice(p, "sense:hif")
    assert p.sort == "入手" and not p.popup
    assert checked_in(p, 900, 1090) == ["センス"]
    assert checked_in(p, 2150, 2300) == ["FESTIVAL"]
    assert checked_in(p, 3200, 3400) == []  # タグ 组没动（没选 = 不筛选）


def test_apply_common_nia():
    p = FakePicker()
    mf.apply_slice(p, "common:nia")
    assert checked_in(p, 900, 1090) == ["共通"] and checked_in(p, 2150, 2300) == ["NEXT IDOL AUDITION"]


def test_restore_puts_sort_back_and_resets_filter():
    p = FakePicker(sort="アイドル")
    st = mf.read_state(p)
    mf.apply_slice(p, "logic:hajime")
    assert mf.restore(p, st)
    assert p.sort == "アイドル" and not p.popup
    assert p.checked == set()  # 重置 = 都没选


def test_missing_popup_raises_instead_of_clicking_blind(monkeypatch):
    p = FakePicker()
    monkeypatch.setattr(p, "click", lambda x, y: p.clicks.append((x, y)))  # 点了没反应：弹窗一直不出来
    with pytest.raises(mf.MemoryFilterError):
        mf.apply_slice(p, "sense:hif")
    assert len(p.clicks) <= mf.OPEN_TRIES


def test_confirm_refuses_when_popup_already_closed():
    """终审 I5：弹窗的「決定」和选择页的「決定」几乎同一位置；弹窗已经不在时点「決定」会把选中的回忆装进编成。先确认弹窗还开着。"""
    p = FakePicker()
    assert not p.popup
    with pytest.raises(mf.MemoryFilterError):
        mf._confirm(p)
    assert p.clicks == []


def test_close_popup_cancels_only_when_open():
    """终审 I6：恢复失败时弹窗可能还开着，退出选择页前先关弹窗（点弹窗的キャンセル），不然那一下キャンセル关的是弹窗。"""
    p = FakePicker()
    p.popup = True
    assert mf.close_popup(p) and not p.popup
    n = len(p.clicks)
    assert mf.close_popup(p) and len(p.clicks) == n  # 没开就不点


def test_real_device_labels_with_radio_dots_and_icon_noise():
    """11-26 实机：排序选项前带单选圆点（OCR「•入手」「• プロデュースクリアランク」），按钮上的排序名带图标杂字
    （「TE プロデュースク…」「7入手」）：都要认得出。"""
    assert mf._sort_of(mf.fold("TE プロデュースク…")) == "プロデュースクリアランク"
    assert mf._sort_of(mf.fold("7入手")) == "入手"
    assert mf._find([(mf.fold("•入手"), (410, 264, 445, 288))], "入手", y_max=600) is not None


def test_apply_slice_with_radio_dot_labels():
    p = FakePicker()
    orig = p._visible

    def dotted():
        return [("•" + t if t in ("入手", "プロデュースクリアランク", "アイドル", "タグ") and p.popup and p.tab == "sort" else t, b)
                for t, b in orig()]  # fmt: skip

    p._visible = dotted
    mf.apply_slice(p, "sense:hif")
    assert p.sort == "•入手".lstrip("•")


def _icon_frame(direction):
    """画一张带升降序按钮的帧：箭头竖线 + 箭头尖（↓ 尖在下 = 新的在前；↑ 尖在上 = 旧的在前）。11-26 实机图标就是这样。"""
    import numpy as np

    img = np.zeros((1280, 720, 3), np.uint8)
    x0, y0 = mf.DIR_ICON[0], mf.DIR_ICON[1]
    img[y0 + 6 : y0 + 36, x0 + 10 : x0 + 12] = 255  # 竖线
    tip = range(y0 + 30, y0 + 37) if direction == "desc" else range(y0 + 5, y0 + 12)
    for i, y in enumerate(tip):
        w = (len(tip) - i) if direction == "desc" else (i + 1)
        img[y, x0 + 11 - w : x0 + 12 + w] = 255
    return img


def test_sort_direction_from_icon():
    assert mf.sort_direction(_icon_frame("desc")) == "desc"
    assert mf.sort_direction(_icon_frame("asc")) == "asc"
    # G3（11-29 Windows DMM）：竖线粗（3 像素），上下亮像素只差 2 倍以内，按箭头尖的位置认
    for d in ("desc", "asc"):
        img = _icon_frame(d)
        x0, y0 = mf.DIR_ICON[0], mf.DIR_ICON[1]
        img[y0 + 6 : y0 + 36, x0 + 9 : x0 + 13] = 255
        g = img[y0 : mf.DIR_ICON[3], x0 : x0 + 22].min(axis=2) > 200
        h = g.shape[0] // 2
        top, bottom = int(g[:h].sum()), int(g[h:].sum())
        assert max(top, bottom) < 2 * min(top, bottom)  # 原来的规则认不出的那种
        assert mf.sort_direction(img) == d
    import numpy as np

    assert mf.sort_direction(np.zeros((1280, 720, 3), np.uint8)) is None


def test_sort_direction_ignores_stray_pixels_below_arrow():
    """12-20 实机（写编成 6ce2 / 12f1，Windows DMM）：图标是 ↓（新的在前），取样框最底下一行多了 2 个亮像素（按钮下方的白底），
    离箭头隔了 10 行。原来按「最上 ~ 最下亮行」算箭头长度，尖的位置被拉到中间（0.53），认不出，写编成停在「认不出排序方向」。
    每行亮像素照实机帧排：竖线 3、尖 5–8，箭头 rows 11–30，第 41 行 2 个。"""
    import numpy as np

    rows = {**dict.fromkeys(range(11, 25), 3), 25: 6, 26: 8, 27: 7, 28: 7, 29: 5, 30: 3, 41: 2}
    img = np.zeros((1280, 720, 3), np.uint8)
    x0, y0 = mf.DIR_ICON[0], mf.DIR_ICON[1]
    for dy, w in rows.items():
        img[y0 + dy, x0 + 11 - w // 2 : x0 + 11 - w // 2 + w] = 255
    assert mf.sort_direction(img) == "desc"
    flipped = img.copy()  # 上下翻过来（↑ + 杂点在最上面）= asc
    flipped[y0 : mf.DIR_ICON[3]] = img[y0 : mf.DIR_ICON[3]][::-1]
    assert mf.sort_direction(flipped) == "asc"


def test_apply_slice_flips_to_newest_first():
    """入手排序要新的在前（增量补扫靠它：反了会读到旧回忆就停）。方向不对就点一下按钮，再核对。"""
    p = FakePicker()
    p.dir = "asc"
    p.shoot = lambda: _icon_frame(p.dir)
    orig_click = p.click

    def click(x, y):
        if (x, y) == mf.DIR_BTN and not p.popup:
            p.dir = "desc" if p.dir == "asc" else "asc"
            p.clicks.append((x, y))
            return
        orig_click(x, y)

    p.click = click
    mf.apply_slice(p, "sense:hif")
    assert p.dir == "desc"


def test_unknown_direction_stops():
    import numpy as np

    p = FakePicker()
    p.shoot = lambda: np.zeros((1280, 720, 3), np.uint8)
    with pytest.raises(mf.MemoryFilterError):
        mf.apply_slice(p, "sense:hif")


def test_restore_puts_direction_back():
    """扫描时改成了新的在前；玩家原来是旧的在前，恢复时切回去。"""
    p = FakePicker()
    p.dir = "asc"
    orig_click = p.click

    def click(x, y):
        if (x, y) == mf.DIR_BTN and not p.popup:
            p.dir = "desc" if p.dir == "asc" else "asc"
            p.clicks.append((x, y))
            return
        orig_click(x, y)

    p.click = click
    st = mf.read_state(p)
    assert st["dir"] == "asc"
    mf.apply_slice(p, "sense:hif")
    assert p.dir == "desc"
    assert mf.restore(p, st) and p.dir == "asc"


def test_empty_slice_raises_empty_slice():
    """11-26 实机：这一片没有回忆时点「決定」，游戏提示「条件に当てはまるメモリーがありません」、弹窗不关。"""
    p = FakePicker()
    orig_click, orig_visible = p.click, p._visible

    def click(x, y):
        hit = next((t for t, (x1, y1, x2, y2) in p._visible() if x1 <= x <= x2 and y1 <= y <= y2), None)
        if hit == "決定" and p.popup:
            p.toast = True
            return
        orig_click(x, y)

    p.toast = False
    p.click = click
    p._visible = lambda: (
        orig_visible() + ([("条件に当てはまるメモリーがありません", (200, 600, 520, 625))] if p.toast else [])
    )
    with pytest.raises(mf.EmptySlice):
        mf.apply_slice(p, "common:hif")
    assert p.popup  # 弹窗还开着，下一片接着设


def test_restore_reports_false_when_original_state_unknown():
    """#116 审查重要 4：扫描前没认出排序 / 升降序，就没法确认恢复了：返回 False（调用方提示去游戏里看一下），不能谎报恢复成功。"""
    import numpy as np

    p = FakePicker()
    assert mf.restore(p, {"sort": None, "dir": "desc"}) is False
    p = FakePicker()
    assert mf.restore(p, {"sort": "プロデュースクリアランク", "dir": None}) is False
    p = FakePicker()
    assert mf.restore(p, {"sort": "プロデュースクリアランク", "dir": "desc"}) is True
    del np


class SelectedTabUnreadable(FakePicker):
    """G2 11-26（Mac rc.7，RapidOCR）：选中的页签是橙字白底，RapidOCR 认不出；「ソート」页上看得到「表示順」。"""

    def _visible(self):
        out = super()._visible()
        if self.popup:
            cur = "ソート" if self.tab == "sort" else "フィルタ"
            out = [(t, b) for t, b in out if t != cur]
            if self.tab == "sort":
                out.append(("表示順", (40, 190, 140, 214)))
        return out

    def click(self, x, y):
        # 页签按位置点（TABS）时认得出来
        if self.popup:
            for name, (tx, ty) in mf.TABS.items():
                if abs(x - tx) < 60 and abs(y - ty) < 20:
                    self.clicks.append((x, y))
                    self.tab = "sort" if name == "ソート" else "filter"
                    return
        super().click(x, y)


def test_selected_tab_unreadable_still_switches():
    p = SelectedTabUnreadable()
    p.tab = "sort"  # 弹窗打开时停在「ソート」页（实机）
    mf.apply_slice(p, "logic:nia")
    assert p.sort == "入手" and checked_in(p, 890, 1091) == ["ロジック"]


def _toast_picker(text, appear_after=0):
    """点「決定」后弹窗不关；appear_after 帧之后才出现提示 text（模拟提示条晚到 / 读错字）。"""
    p = FakePicker()
    orig_click, orig_visible = p.click, p._visible
    p.toast, p.looks, p.snaps = False, 0, []

    def click(x, y):
        hit = next((t for t, (x1, y1, x2, y2) in p._visible() if x1 <= x <= x2 and y1 <= y <= y2), None)
        if hit == "決定" and p.popup:
            p.toast = True
            return
        orig_click(x, y)

    def visible():
        out = orig_visible()
        if p.toast:
            p.looks += 1
            if p.looks > appear_after and text:
                out = out + [(text, (200, 600, 520, 625))]
        return out

    p.click, p._visible = click, visible
    p.snap = lambda img, tag: p.snaps.append(tag)
    return p


@pytest.mark.parametrize("misread", ["条件に当てはまゐ", "メモリーがありまぜん"])
def test_empty_slice_toast_misread_still_empty(monkeypatch, misread):
    """N53（G1 第 4 轮 11-26 Mac，RapidOCR）：两段提示各自读错一个字也认成空片，不当设筛选出错。
    每次只放一段、且只有错字版本（#181 review：不能让精确子串那一段兜住）。"""
    monkeypatch.setattr(mf, "CONFIRM_GAP", 0)
    assert all(w not in misread for w in mf.EMPTY_WORDS)
    with pytest.raises(mf.EmptySlice):
        mf.apply_slice(_toast_picker(misread), "common:hif")


def test_empty_slice_toast_arrives_late(monkeypatch):
    monkeypatch.setattr(mf, "CONFIRM_GAP", 0)
    with pytest.raises(mf.EmptySlice):
        mf.apply_slice(_toast_picker("条件に当てはまるメモリーがありません", appear_after=2), "common:hif")


def test_popup_stays_without_toast_snaps_frame(monkeypatch):
    monkeypatch.setattr(mf, "CONFIRM_GAP", 0)
    p = _toast_picker("")
    with pytest.raises(mf.MemoryFilterError, match="弹窗没关") as e:
        mf.apply_slice(p, "common:hif")
    assert not isinstance(e.value, mf.EmptySlice) and p.snaps == ["filter-confirm-popup-stays"]


def test_blank_screen_says_cannot_see_game_not_missing_section(monkeypatch):
    """N60（G1 第 5 轮 11-26）：锁屏时只有空帧（黑帧），每一帧都读不到字：报「读不到游戏画面」，不报「没找到『プラン』那一组」。"""
    monkeypatch.setattr(mf, "CONFIRM_GAP", 0)
    picker = FakePicker()
    picker.ocr = lambda img: []
    with pytest.raises(mf.MemoryFilterError) as e:
        mf._section(picker, "プラン", ("センス",), "スキルカードタイプ")
    assert "读不到游戏画面" in str(e.value) and "锁屏" in str(e.value)


def test_section_missing_with_text_keeps_old_message():
    picker = FakePicker()
    picker.ocr = lambda img: [("何か", 1.0, (100, 300, 200, 320))]
    with pytest.raises(mf.MemoryFilterError, match="没找到「プラン」那一组"):
        mf._section(picker, "プラン", ("センス",), "スキルカードタイプ")


def test_open_on_blank_screen_says_cannot_see_game():
    """#189 review：打开排序弹窗时每一帧都读不到字，同样报读不到游戏画面；有字但弹窗没出来照旧。"""
    picker = FakePicker()
    picker.ocr = lambda img: []
    with pytest.raises(mf.MemoryFilterError, match="读不到游戏画面"):
        mf._open(picker)
    picker.ocr = lambda img: [("何か", 1.0, (100, 300, 200, 320))]
    with pytest.raises(mf.MemoryFilterError, match="弹窗没出来"):
        mf._open(picker)


# ---------------------------------------------------------------- N62：排序方向一帧认不出就停（G1 第 5 轮 11-27 Mac rc.9，写第 3 格回忆）


def _dir_picker(frames_before_click, frames_after_click=None):
    """shoot 依次给 frames_before_click 里的方向（None = 认不出的帧），点一次升降序按钮后换成 frames_after_click。"""
    import numpy as np

    p = FakePicker()
    p.sort = "入手"
    seq = {"cur": list(frames_before_click), "after": list(frames_after_click or [])}
    p.dir_clicks, p.snaps = 0, []

    def shoot():
        d = seq["cur"].pop(0) if len(seq["cur"]) > 1 else seq["cur"][0]
        return _icon_frame(d) if d else np.zeros((1280, 720, 3), np.uint8)

    def click(x, y):
        if (x, y) == mf.DIR_BTN:
            p.dir_clicks += 1
            seq["cur"] = seq["after"].pop(0) if seq["after"] else seq["cur"]
            return
        FakePicker.click(p, x, y)

    p.shoot, p.click = shoot, click
    p.snap = lambda img, tag: p.snaps.append(tag)
    return p


def test_direction_one_unreadable_frame_is_looked_again():
    p = _dir_picker([None, "desc"])
    mf.ensure_newest_first(p)
    assert p.dir_clicks == 0


def test_direction_unreadable_off_picker_does_not_click_blind():
    """连排序按钮都读不到（不一定还在选择页）：不盲点升降序按钮的位置，直接停。"""
    p = _dir_picker([None])
    p.ocr = lambda img: []
    with pytest.raises(mf.MemoryFilterError):
        mf.ensure_newest_first(p)
    assert p.dir_clicks == 0


class _TogglePicker(FakePicker):
    """升降序按钮真会翻方向；点完前 lag 帧还显示点之前的方向（渲染慢）。blind：第一次点之前图标读不出（全黑）。
    never：图标一直读不出。"""

    def __init__(self, start, lag=0, *, blind=False, never=False):
        super().__init__(sort="入手")
        self.dir, self.lag, self.shown_old = start, lag, 0
        self.dir_clicks = 0
        self.old = start
        self.blind, self.never = blind, never
        self.snaps = []

    def snap(self, img, tag):
        self.snaps.append(tag)

    def shoot(self):
        import numpy as np

        if self.never or (self.blind and self.dir_clicks == 0):
            return np.zeros((1280, 720, 3), np.uint8)
        if self.shown_old > 0:
            self.shown_old -= 1
            return _icon_frame(self.old)
        return _icon_frame(self.dir)

    def click(self, x, y):
        if (x, y) == mf.DIR_BTN and not self.popup:
            self.dir_clicks += 1
            self.old, self.dir = self.dir, ("desc" if self.dir == "asc" else "asc")
            self.shown_old = self.lag
            return
        FakePicker.click(self, x, y)


def test_direction_asc_flips_once_to_desc():
    p = _TogglePicker("asc")
    mf.ensure_newest_first(p)
    assert p.dir == "desc" and p.dir_clicks == 1


@pytest.mark.parametrize("lag", [1, 2, 3])
def test_direction_slow_render_does_not_flip_back(lag):
    """N62 review / #190 CodeRabbit：点完头几帧还显示旧方向（asc）。旧帧不算，要读到变化且两帧一致，不能据此再点一下翻回 asc。"""
    p = _TogglePicker("asc", lag=lag)
    mf.ensure_newest_first(p)
    assert p.dir == "desc" and p.dir_clicks == 1


def test_direction_dropped_click_is_clicked_again():
    """点了按钮却一直没变（点击丢了）：看满几帧还是 asc，就再点一次。"""
    p = _TogglePicker("asc")
    real_click = p.click
    drops = [1]

    def click(x, y):
        if (x, y) == mf.DIR_BTN and drops:
            drops.pop()
            return
        real_click(x, y)

    p.click = click
    mf.ensure_newest_first(p)
    assert p.dir == "desc" and p.dir_clicks == 1


def test_direction_unknown_but_state_reads_desc_does_not_click(monkeypatch):
    """#190 CodeRabbit：几帧都认不出，但再读状态时读到 desc，就直接返回，不要盲点（会翻回 asc）。"""
    p = _TogglePicker("desc")
    real, calls = mf.sort_direction, []
    monkeypatch.setattr(
        mf, "sort_direction", lambda img: calls.append(1) or (None if len(calls) <= mf.DIR_LOOKS else real(img))
    )
    mf.ensure_newest_first(p)
    assert p.dir == "desc" and p.dir_clicks == 0


def test_restore_reads_direction_over_several_frames(monkeypatch):
    """恢复时第一帧认不出方向，也要多看几帧再决定要不要把方向改回玩家原来的。"""
    p = _TogglePicker("desc")
    real, calls = mf.sort_direction, []
    monkeypatch.setattr(mf, "sort_direction", lambda img: calls.append(1) or (None if len(calls) == 1 else real(img)))
    mf.restore(p, {"sort": "入手", "dir": "asc"})
    assert p.dir == "asc" and p.dir_clicks == 1


@pytest.mark.parametrize("start", ["asc", "desc"])
@pytest.mark.parametrize("lag", [0, 2, 3])
def test_direction_unknown_before_click_is_verified(start, lag):
    """#190 CodeRabbit：点之前方向读不出（还在选择页），点完头几帧可能还是旧画面：等画面稳定后再读，最后真的是 desc。
    start=desc、lag=2 就是 CodeRabbit 说的情况（点完两帧还显示旧的 desc，实际已经是 asc）。"""
    p = _TogglePicker(start, lag=lag, blind=True)
    mf.ensure_newest_first(p)
    assert p.dir == "desc"


def test_direction_never_readable_snaps_and_stops():
    """一直读不出：点一下还读不出就停（不一直盲点），存帧。"""
    p = _TogglePicker("asc", never=True)
    with pytest.raises(mf.MemoryFilterError, match="None → None"):
        mf.ensure_newest_first(p)
    assert p.dir_clicks == 1 and p.snaps == ["sort-direction-unknown"]


def test_section_tolerates_one_misread_char_and_missing_other_labels():
    """11-29 千奈写编成「滑了 10 次没找到『プラン』那一组」：标题读成「ブラン」、同组别的选项（共通）没读出来，
    只要要点的那一项在标题和下一组标题之间就行。下一组的标题也允许读错一个字。"""
    picker = FakePicker()
    picker.ocr = lambda img: [("ブラン", 1.0, (60, 300, 140, 330)), ("センス", 1.0, (100, 360, 200, 390)),
                              ("スキルカードタイフ", 1.0, (60, 600, 300, 630)), ("センス", 1.0, (100, 660, 200, 690))]  # fmt: skip
    _h, got = mf._section(picker, "プラン", ("センス",), "スキルカードタイプ")
    assert got["センス"][1] == 360  # 「タグ」组里的センス（标题下面那组之后）不算


def test_section_missing_saves_snapshot():
    picker = FakePicker()
    picker.snaps = []
    picker.snap = lambda img, tag: picker.snaps.append(tag)
    picker.ocr = lambda img: [("何か", 1.0, (100, 300, 200, 320))]
    with pytest.raises(mf.MemoryFilterError, match="没找到「プラン」那一组"):
        mf._section(picker, "プラン", ("センス",), "スキルカードタイプ")
    assert picker.snaps == ["filter-no-プラン"]


def test_section_recovers_when_starting_on_sort_tab():
    """今天 17:26 实机：点完重置进 _section 时弹窗切回了「ソート」页（有「表示順」），自动切回「フィルタ」并找到「プラン」和目标，不在ソート页空滑。"""
    p = SelectedTabUnreadable()
    p.popup, p.tab = True, "sort"
    swipes = []
    orig_swipe = p.swipe

    def swipe(x1, y1, x2, y2):
        swipes.append(p.tab)
        orig_swipe(x1, y1, x2, y2)

    p.swipe = swipe
    _h, got = mf._section(p, "プラン", ("センス",), "スキルカードタイプ")
    assert p.tab == "filter" and got["センス"][1] > 0
    assert "sort" not in swipes


def test_section_recovers_when_switched_to_sort_mid_scroll():
    """往下滑找「プロデュース」途中弹窗突然切回「ソート」页，切回「フィルタ」继续找并成功命中。"""
    p = SelectedTabUnreadable()
    p.popup, p.tab = True, "filter"
    swipes = []
    orig_swipe = p.swipe

    def swipe(x1, y1, x2, y2):
        orig_swipe(x1, y1, x2, y2)
        swipes.append(1)
        if len(swipes) == 2:
            p.tab = "sort"  # 第 2 次向下滑动后误切回ソート页

    p.swipe = swipe
    _h, got = mf._section(p, "プロデュース", ("FESTIVAL",), "保護済みメモリー")
    assert p.tab == "filter" and got["FESTIVAL"][1] > 0


def test_section_skips_scroll_top_in_first_round_and_falls_back_in_second():
    """第 1 轮在当前画面/下方能找到时不调用向上回顶（y1 < y2）；若已滑过头第 1 轮找不到，第 2 轮先回顶再找到。"""
    p = FakePicker()
    p.popup, p.tab, p.offset = True, "filter", 0
    up_swipes = []
    orig_swipe = p.swipe

    def swipe(x1, y1, x2, y2):
        if y1 < y2:
            up_swipes.append((y1, y2))
        orig_swipe(x1, y1, x2, y2)

    p.swipe = swipe
    _h, got = mf._section(p, "プラン", ("センス",), "スキルカードタイプ")
    assert got["センス"][1] > 0 and up_swipes == []  # 第 1 轮找到：0 次向上回顶
    _h2, got2 = mf._section(p, "プロデュース", ("FESTIVAL",), "保護済みメモリー")
    assert got2["FESTIVAL"][1] > 0 and up_swipes == []  # 紧接着找下面的プロデュース：同样 0 次向上回顶

    # 已滑过头到「プラン」下面：第 1 轮找不到，第 2 轮 _scroll_top 回顶后找到
    p.offset = 1500
    _h3, got3 = mf._section(p, "プラン", ("センス",), "スキルカードタイプ")
    assert got3["センス"][1] > 0 and 1 <= len(up_swipes) <= mf.TOP_SWIPES


def test_empty_slice_followed_by_next_slice_scrolls_back_to_top():
    """实机（12-03 Windows DMM）：sense:hif 命中空片后弹窗不关且停在「プロデュース」下方，紧接着扫 logic:hajime 时
    原来第 1 轮直接往下滑到底、第 2 轮只回滑 6×400px 回不到「プラン」上方导致报错。
    现在：弹窗本来就开着时先回顶，深列表 + 滑动衰减下也能顺利切到下一片。"""
    p = FakePicker()
    orig_click, orig_visible = p.click, p._visible
    p.toast, p.empty_mode = False, True
    down_swipes_after_empty = []

    def swipe(x1, y1, x2, y2):
        if not p.empty_mode and y1 > y2:
            down_swipes_after_empty.append((y1, y2))
        if p.popup and p.tab == "filter":
            # 模拟深列表（4500px）+ DMM 拖拽衰减（65% 有效距离）
            p.offset = max(0, min(4500, p.offset + int((y1 - y2) * 0.65)))

    def click(x, y):
        hit = next((t for t, (x1, y1, x2, y2) in p._visible() if x1 <= x <= x2 and y1 <= y <= y2), None)
        if hit == "決定" and p.popup and p.empty_mode:
            p.toast = True
            return
        orig_click(x, y)

    p.swipe, p.click = swipe, click
    p._visible = lambda: (
        orig_visible() + ([("条件に当てはまるメモリーがありません", (200, 600, 520, 625))] if p.toast else [])
    )
    with pytest.raises(mf.EmptySlice):
        mf.apply_slice(p, "sense:hif")
    assert p.popup and p.offset > 1000  # 空片后弹窗开着且已越过「プラン」（y=890）停在下半段

    # 下一片 logic:hajime：不该空滑 10 次到底，应先回顶后直接找到プラン和プロデュース
    p.empty_mode, p.toast = False, False
    mf.apply_slice(p, "logic:hajime")
    assert not p.popup
    assert checked_in(p, 890, 1091) == ["ロジック"]
    assert checked_in(p, 2150, 2300) == ["定期公演『初』"]
    assert len(down_swipes_after_empty) < mf.SCROLL_TRIES  # 没在第 1 轮白白往下滑满 10 次


def test_scroll_top_reaches_plan_from_deep_bottom_with_slop():
    """直接调用 _section 且起点已在「プラン」下方时，即便第 1 轮滑到 4500px 深底、每次滑距只有 65%，第 2 轮也能回顶找到。"""
    p = FakePicker()
    p.popup, p.tab, p.offset = True, "filter", 2200
    p.swipe = lambda x1, y1, x2, y2: setattr(p, "offset", max(0, min(4500, p.offset + int((y1 - y2) * 0.65))))
    _h, got = mf._section(p, "プラン", ("ロジック",), "スキルカードタイプ")
    assert got["ロジック"][1] > 0


@pytest.mark.parametrize(
    ("ocr_text", "want"),
    [
        ("口ジック", "ロジック"),
        ("ロジツク", "ロジック"),
        ("口ジツク", "ロジック"),
        ("ロシック", "ロジック"),
        ("✓口シック", "ロジック"),
        ("アノマリ一", "アノマリー"),
        ("ゼンス", "センス"),
    ],
)
def test_section_tolerates_option_ocr_misreads(ocr_text, want):
    """Windows RapidOCR 常把「ロジック」读成「口ジック / ロジツク / ロシック」等：在组标题与下一组之间允许形近字折叠与单字容错。"""
    p = FakePicker()
    p.ocr = lambda img: [
        ("プラン", 1.0, (60, 300, 140, 330)),
        ("共通", 1.0, (100, 360, 180, 390)),
        (ocr_text, 1.0, (100, 430, 220, 460)),
        ("スキルカードタイプ", 1.0, (60, 520, 300, 550)),
    ]
    _h, got = mf._section(p, "プラン", (want,), "スキルカードタイプ")
    assert got[want] == (100, 430, 220, 460)


def test_section_two_char_label_does_not_fuzzy_match_other_word():
    """2 字选项（「共通」）不做 1 字编辑距离模糊匹配，避免误点同组其它词。"""
    boxes = [(mf.fold("共同"), (100, 360, 180, 390))]
    assert mf._find_label(boxes, "共通", y_min=300, y_max=500) is None


def test_section_error_notes_missing_option_when_header_was_seen():
    """看到了「プラン」标题但组内选项认不出时，报错保留「没找到『プラン』那一组」并写明缺哪个选项。"""
    p = FakePicker()
    p.ocr = lambda img: [
        ("プラン", 1.0, (60, 300, 140, 330)),
        ("センス", 1.0, (100, 360, 180, 390)),
        ("スキルカードタイプ", 1.0, (60, 520, 300, 550)),
    ]
    with pytest.raises(mf.MemoryFilterError, match=r"没找到「プラン」那一组.*看到了标题但没认出选项：ロジック"):
        mf._section(p, "プラン", ("ロジック",), "スキルカードタイプ")


def test_tab_skips_when_already_active_and_retries_once_on_drop():
    """已经在目标页签时不点；点页签丢了一次时最多补点 1 次成功切过去。"""
    p = SelectedTabUnreadable()
    p.popup, p.tab = True, "filter"
    mf._tab(p, "フィルタ")
    assert p.clicks == []  # 已有「リセット」且无「表示順」：不重复点

    # 切到ソート丢一次点击：第 2 下切成功
    drops = [1]
    orig_click = p.click

    def flaky(x, y):
        if drops:
            drops.pop()
            p.clicks.append((x, y))
            return
        orig_click(x, y)

    p.click = flaky
    mf._tab(p, "ソート")
    assert p.tab == "sort" and len(p.clicks) == 2


class PickerGoneAfterReset(FakePicker):
    """点「フィルタをリセット」之后选择页关了，画面回到编成页（12-04 Mac：之后还在编成页上滑着找「プラン」）。"""

    def __init__(self):
        super().__init__()
        self.gone = False
        self.swipes_after_gone = 0

    def _visible(self):
        if self.gone:
            return [("メモリー編成1", (180, 98, 300, 122)), ("サポート編成", (60, 1068, 200, 1094)),
                    ("メモリー編成", (240, 1068, 390, 1094)), ("編成詳細", (520, 1068, 660, 1094))]  # fmt: skip
        return super()._visible()

    def swipe(self, x1, y1, x2, y2):
        if self.gone:
            self.swipes_after_gone += 1
        super().swipe(x1, y1, x2, y2)

    def click(self, x, y):
        if self.gone:
            self.clicks.append((x, y))
            return
        before = self.popup and self.tab == "filter"
        super().click(x, y)
        if before and any(t == "フィルタをリセット" and x1 <= x <= x2 and y1 <= y <= y2
                          for t, (x1, y1, x2, y2) in super()._visible()):  # fmt: skip
            self.gone = True


def test_picker_gone_stops_instead_of_searching_on_formation_page():
    """12-04：选择页关了、画面在编成页时，不在编成页上滑着找「プラン」（原来滑 10 次后报「没找到那一组」），直接 PickerGone。"""
    p = PickerGoneAfterReset()
    with pytest.raises(mf.PickerGone, match="选择页已经关了"):
        mf.apply_slice(p, "sense:hif")
    assert p.swipes_after_gone == 0


def test_open_on_formation_page_does_not_click_blind():
    """收尾恢复排序时画面已经是编成页：不按缺省位置点排序按钮（原来点了两次，落在编成页的页签 / 圆点附近）。"""
    p = PickerGoneAfterReset()
    p.gone = True
    with pytest.raises(mf.PickerGone):
        mf.restore(p, {"sort": "入手", "dir": "desc"})
    assert p.clicks == []


def test_formation_tabs_alone_on_picker_page_are_not_gone():
    """回忆选择页底部只有「編成詳細」，没有两个编成页签：不能误判（761 帧 OCR 缓存里只有编成页同时有两个页签）。"""
    picker = [
        ("編成詳細", (520, 1020, 660, 1044)),
        ("キャンセル", (160, 1135, 270, 1160)),
        ("決定", (490, 1135, 540, 1160)),
    ]
    assert not mf.on_formation_page([(mf.fold(t), b) for t, b in picker])


@pytest.mark.fixtures
def test_real_frame_formation_page_after_picker_closed():
    """12-04 Mac 那次报「滑了 10 次没找到『プラン』」时存下的帧：其实是编成页（メモリー編成 1/20）。"""
    from pathlib import Path

    from hiro.vision.ocr import ocr_boxes

    import cv2

    root = Path(__file__).parent / "fixtures"
    gone = cv2.imread(str(root / "memory" / "filter-gone-formation-page-1204.jpg"))
    picker = cv2.imread(str(root / "formation_menu" / "hif-memory-picker.jpg"))
    assert gone is not None and picker is not None

    def boxes(img):
        return [(mf.fold(t), tuple(int(v) for v in b)) for t, _, b in ocr_boxes(img)]

    assert mf.on_formation_page(boxes(gone))
    assert not mf.on_formation_page(boxes(picker))


# ---------------------------------------------------------------- 一键全收集提速（12-08）：后续片别重复设排序、别重复 OCR 同一画面


class _ReopenAtTop(FakePicker):
    """实机：弹窗重开时列表在顶部（apply_slice 只在上一片空片没关弹窗时回顶；B5 每片设筛选耗时第 1 片和后续片一样约 19.5 s）。
    记 OCR 次数、切到「ソート」页的次数、点过的排序项。"""

    def __init__(self, *a, **k):
        super().__init__(*a, **k)
        self.ocr_n, self.sort_tab_n, self.sort_taps = 0, 0, []

    def ocr(self, img):
        self.ocr_n += 1
        return super().ocr(img)

    def click(self, x, y):
        was_open, was_tab = self.popup, self.tab
        hit = next((t for t, (x1, y1, x2, y2) in self._visible() if x1 <= x <= x2 and y1 <= y <= y2), None)
        super().click(x, y)
        if self.popup and not was_open:
            self.offset = 0
        if self.tab == "sort" and was_tab != "sort":
            self.sort_tab_n += 1
        if was_open and was_tab == "sort" and hit in mf.SORTS:  # 弹窗开着、在「ソート」页点的排序项（不算点按钮开弹窗）
            self.sort_taps.append(hit)


def test_next_slice_skips_sort_tab_when_already_newest():
    """按钮上已经是「入手」（上一片设好的，退出弹窗也保留）：不再切「ソート」页、不再点「入手」，直接在「フィルタ」页重置 + 选这一片。"""
    p = _ReopenAtTop()
    mf.apply_slice(p, "sense:hajime")
    assert p.sort_tab_n == 1 and p.sort_taps == ["入手"]
    mf.apply_slice(p, "logic:nia")
    assert p.sort_tab_n == 1 and p.sort_taps == ["入手"]  # 第 2 片没再碰排序
    assert p.sort == "入手" and not p.popup
    assert checked_in(p, 900, 1090) == ["ロジック"] and checked_in(p, 2150, 2300) == ["NEXT IDOL AUDITION"]


def test_first_slice_still_sets_newest_when_pill_shows_other_sort():
    p = _ReopenAtTop(sort="アイドル")
    mf.apply_slice(p, "sense:hajime")
    assert p.sort_taps == ["入手"] and p.sort == "入手"


def test_next_slice_reuses_unchanged_frames():
    """设一片要的整屏 OCR：12-08 前每片 18 次（打开弹窗、切页签、点重置、点決定前后都各读一遍同一画面）。
    后续片：不碰排序 + 刚打开弹窗那帧直接用来核对页签和找「リセット」+ 核对弹窗还在的那帧直接用来找「決定」。"""
    p = _ReopenAtTop()
    mf.apply_slice(p, "sense:hajime")
    first = p.ocr_n
    p.ocr_n = 0
    mf.apply_slice(p, "sense:nia")
    assert first <= 18 - 1  # 第 1 片也省「決定」那次
    assert p.ocr_n <= 18 - 7


def test_confirm_rechecks_popup_when_decide_not_in_checked_frame():
    """复核（12-09）：核对时那帧弹窗还开着、但 OCR 漏了「決定」，回退重读的新帧里弹窗已经不在 → 原来直接点选择页的「決定」
    （终审 I5：会把选中的回忆装进编成）。现在新帧也要核对弹窗还在，不在就不点。"""
    p = FakePicker()
    p.popup = True
    orig = p._visible
    calls = {"n": 0}

    def visible():
        calls["n"] += 1
        if calls["n"] == 1:
            return [(t, b) for t, b in orig() if t != "決定"]  # 第 1 帧：弹窗在、「決定」漏认
        p.popup = False  # 之后弹窗已经关了
        return orig()

    p._visible = visible
    with pytest.raises(mf.MemoryFilterError):
        mf._confirm(p)
    assert p.clicks == []


def test_skip_sort_still_switches_to_filter_tab_when_popup_reopens_on_sort():
    """跳过设排序时弹窗重开停在「ソート」页：照旧点「フィルタ」页签，「リセット」从新帧找。"""
    p = _ReopenAtTop()
    mf.apply_slice(p, "sense:hajime")
    p.tab = "sort"
    mf.apply_slice(p, "logic:nia")
    assert p.sort_taps == ["入手"] and p.sort == "入手" and not p.popup
    assert checked_in(p, 900, 1090) == ["ロジック"] and checked_in(p, 2150, 2300) == ["NEXT IDOL AUDITION"]


def test_reused_open_frame_without_reset_falls_back_to_fresh_read():
    """刚打开弹窗那帧底部还没渲染出「リセット」：按位置核对页签后从新帧找「リセット」，结果照旧。"""
    p = _ReopenAtTop()
    mf.apply_slice(p, "sense:hajime")
    orig = p._visible
    state = {"first_open_frame": True}

    def visible():
        out = orig()
        if p.popup and state["first_open_frame"]:
            state["first_open_frame"] = False
            return [(t, b) for t, b in out if b[1] < 900]  # 只渲染出上半截
        return out

    p._visible = visible
    p.popup = False
    mf.apply_slice(p, "anomaly:nia")
    assert p.sort == "入手" and not p.popup
    assert checked_in(p, 900, 1090) == ["アノマリー"] and checked_in(p, 2150, 2300) == ["NEXT IDOL AUDITION"]


def test_first_slice_skips_sort_when_player_already_sorts_by_newest():
    p = _ReopenAtTop(sort="入手")
    mf.apply_slice(p, "sense:hajime")
    assert p.sort_tab_n == 0 and p.sort_taps == [] and p.sort == "入手"
    assert checked_in(p, 900, 1090) == ["センス"]


def _real_arrow(direction, white=()):
    """按 12-20 实机帧画的箭头：rows 11–30，竖线 3 像素宽，尖 5–8；asc 上下翻过来。white：再加的整行白（左 22 列）。"""
    import numpy as np

    rows = {**dict.fromkeys(range(11, 25), 3), 25: 6, 26: 8, 27: 7, 28: 7, 29: 5, 30: 3}
    if direction == "asc":
        rows = {41 - dy: w for dy, w in rows.items()}
    img = np.zeros((1280, 720, 3), np.uint8)
    x0, y0 = mf.DIR_ICON[0], mf.DIR_ICON[1]
    for dy, w in rows.items():
        img[y0 + dy, x0 + 11 - w // 2 : x0 + 11 - w // 2 + w] = 255
    for dy in white:
        img[y0 + dy, x0 : x0 + 22] = 255
    return img


@pytest.mark.parametrize("direction,white", [("asc", range(37, 42)), ("desc", range(5))])
def test_sort_direction_white_rows_outside_arrow_do_not_flip(direction, white):
    """审查：按钮再往上 / 下偏几个像素时，按钮圆角外的白底会成整行进取样框（左 22 列整行白）。
    上下半亮像素 2 倍的规则原来按整个取样框数，白行跟着投票：↑ 加尖另一头 5 行白读成 desc（不点、按旧的在前写编成），
    ↓ 反过来读成 asc。现在只数箭头那一段。"""
    assert mf.sort_direction(_real_arrow(direction, white)) == direction
