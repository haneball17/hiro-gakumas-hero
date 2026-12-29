"""编成找卡前的游戏内筛选（hiro.produce.card_search_filter，HIRO_CARD_SEARCH_FILTER）：只用合成图 + 假设备 / 假帧，不读截图。

覆盖：开关解析和 settings.json 映射、支援卡类型（主数据 / 方案属性）、勾选框颜色、头像模板匹配（含「另一个位置也差不多像就不点」）、
支援卡弹窗认不出时点キャンセル而不是乱点、取消不了就停、偶像头像筛选的几条路径，以及开关关着时两处调用点完全不碰筛选。"""

from __future__ import annotations

import json
from types import SimpleNamespace

from hiro.loop.errors import ResumeBlocked
from hiro.produce import card_search_filter as csf
from hiro.produce import formation_writer as fw
from hiro.vision.ocr import Box, Text

import cv2
import numpy as np
import pytest

pytestmark = [pytest.mark.synthetic, pytest.mark.play_free]

ORANGE = tuple(int(v) for v in cv2.cvtColor(np.uint8([[[15, 210, 245]]]), cv2.COLOR_HSV2BGR)[0, 0])
GREY = (200, 200, 200)


def text(s: str, cx: int, cy: int, w: int = 80, h: int = 30) -> Text:
    return Text(s, Box(cx - w // 2, cy - h // 2, cx + w // 2, cy + h // 2))


class FakeFrame:
    def __init__(self, img, texts, *, has_dialog=False, dialog=None):
        self.img, self.texts, self.has_dialog, self.dialog = img, list(texts), has_dialog, dialog


@pytest.fixture(autouse=True)
def _degraded(monkeypatch):
    """记下「没用上」，不写结果文件。"""
    seen = []
    monkeypatch.setattr("hiro.outcome.degraded", lambda what, why, **kw: seen.append((what, why)))
    return seen


# ---------------------------------------------------------------- 开关


def test_enabled_parsing(monkeypatch):
    cases = {
        None: (False, False), "": (False, False), "0": (False, False), "off": (False, False),
        "1": (True, True), "all": (True, True), "idol": (True, False), "support": (False, True),
        "idol,support": (True, True), " Support , ": (False, True), "bogus": (False, False),
    }  # fmt: skip
    for raw, want in cases.items():
        if raw is None:
            monkeypatch.delenv(csf.ENV, raising=False)
        else:
            monkeypatch.setenv(csf.ENV, raw)
        assert (csf.enabled("idol"), csf.enabled("support")) == want, raw


def test_settings_json_to_env(tmp_path):
    from hiro.cli import play_prefs

    def env(settings):
        (tmp_path / "settings.json").write_text(json.dumps(settings), encoding="utf-8")
        return play_prefs.env_from_settings(tmp_path)[csf.ENV]

    assert env({}) == "0"  # 缺省关
    assert env({"card_search_filter_idol": True}) == "idol"
    assert env({"card_search_filter_support": True}) == "support"
    assert env({"card_search_filter_idol": True, "card_search_filter_support": True}) == "idol,support"
    assert env({"card_search_filter_idol": False, "card_search_filter_support": "yes"}) == "0"


# ---------------------------------------------------------------- 支援卡类型


def _catalog(monkeypatch, rows: dict):
    class Cat:
        def one(self, table, key):
            assert table == "SupportCard"
            if key not in rows:
                raise KeyError(key)
            return rows[key]

    monkeypatch.setattr("hiro.state.context.catalog", lambda: Cat())


def test_support_type_master_and_plan_aliases(monkeypatch):
    _catalog(
        monkeypatch, {"s_card-1": {"type": "SupportCardType_Assist"}, "s_card-2": {"type": "SupportCardType_Dance"}}
    )
    assert csf.support_type("s_card-1") == "assist"  # アシスト卡方案里 attr 是 None：只靠主数据
    assert csf.support_type("s_card-1", None) == "assist"
    assert csf.support_type("s_card-2", "Da") == "dance"
    assert csf.support_type("s_card-2", "Vo") is None  # 主数据和方案对不上：不筛
    assert csf.support_type("s_card-x", "Vi") == "visual"  # 主数据里没有：按方案属性
    assert csf.support_type("s_card-x", "vocal") == "vocal"
    assert csf.support_type("s_card-x", "SupportCardType_Dance") == "dance"
    assert csf.support_type("s_card-x") is None
    assert csf.support_type("s_card-x", "Sp") is None  # 认不出的属性不猜


def test_support_type_without_master(monkeypatch):
    from hiro.state.catalog import CatalogUnavailable

    def gone():
        raise CatalogUnavailable("no db")

    monkeypatch.setattr("hiro.state.context.catalog", gone)
    assert csf.support_type("s_card-1", "Vo") == "vocal"
    assert csf.support_type("s_card-1") is None


# ---------------------------------------------------------------- 勾选框颜色


def test_checkbox_colors():
    img = np.full((100, 100, 3), 255, np.uint8)
    img[10:30, 10:30] = ORANGE
    img[10:30, 60:80] = GREY
    img[60:80, 10:30] = (200, 60, 30)  # 蓝：不像勾也不像空框
    img[60:80, 60:80] = (20, 20, 20)  # 黑
    assert csf.checkbox(img, 20, 20) is True
    assert csf.checkbox(img, 70, 20) is False
    assert csf.checkbox(img, 20, 70) is None
    assert csf.checkbox(img, 70, 70) is None


# ---------------------------------------------------------------- 头像模板匹配


def _face(seed: int) -> np.ndarray:
    rng = np.random.default_rng(seed)
    small = rng.integers(0, 256, (10, 9), dtype=np.uint8)
    return cv2.resize(small, (36, 38), interpolation=cv2.INTER_LINEAR)


def _canvas(seed: int = 99) -> np.ndarray:
    rng = np.random.default_rng(seed)
    return cv2.cvtColor(rng.integers(90, 160, (1280, 720), dtype=np.uint8), cv2.COLOR_GRAY2BGR)


def _put(img, face, x, y):
    img[y : y + face.shape[0], x : x + face.shape[1]] = cv2.cvtColor(face, cv2.COLOR_GRAY2BGR)


def test_avatar_position_finds_unique_face():
    img, face = _canvas(), _face(1)
    _put(img, face, 397, 317)
    _put(img, _face(2), 290, 211)  # 别的头像不干扰
    assert csf.avatar_position(img, face) == (397 + 18, 317 + 19)


def test_avatar_position_rejects_missing_and_ambiguous():
    face = _face(1)
    img = _canvas()
    _put(img, _face(2), 397, 317)
    assert csf.avatar_position(img, face) is None  # 不在下拉里：分数不够
    img = _canvas()
    _put(img, face, 290, 211)
    _put(img, face, 504, 424)  # 第二个位置一样像：分不清是哪一格，不点
    assert csf.avatar_position(img, face) is None
    img = _canvas()
    _put(img, face, 290, 211)
    assert csf.avatar_position(img[:, :, 0].copy(), face) == (290 + 18, 211 + 19)  # 灰度图也行
    blank = np.full((1280, 720, 3), 128, np.uint8)
    assert csf.avatar_position(blank, face) is None  # 纯色（分数 NaN）不当成命中


def test_pack_avatars_match_their_own_grid():
    """素材包 14 张头像按记录的裁剪位置拼回下拉，每个角色都认回自己那一格（模板之间互相分得开）。"""
    index = json.loads((csf.avatar_dir() / "index.json").read_text(encoding="utf-8"))["avatars"]
    assert len(index) == 14
    img = _canvas()
    for entry in index.values():
        x, y, w, h = entry["slice_rect"]
        tile = cv2.imread(str(csf.avatar_dir() / entry["file"]))
        assert tile.shape[:2] == (h, w) == (38, 36)
        img[y : y + h, x : x + w] = tile
    for character, entry in index.items():
        x, y, w, h = entry["slice_rect"]
        assert csf.avatar_position(img, csf.avatar_template(character)) == (x + w // 2, y + h // 2), character


def test_character_of():
    assert csf.character_of("i_card-skin-shro-3-007") == "shro"
    assert csf.character_of("i_card-hski-3-001") == "hski"
    assert csf.character_of("??") is None


# ---------------------------------------------------------------- 支援卡弹窗（假设备）

ENTRY = (524, 1071)
CHECKS = {"vocal": (82, 704), "dance": (398, 704), "visual": (82, 778), "assist": (398, 778)}
WORDS = {"vocal": "ボーカル", "dance": "ダンス", "visual": "ビジュアル", "assist": "アシスト"}
CANCEL, DECIDE, FILTER_TAB = (228, 1160), (525, 1160), (515, 1028)
TYPE_CLEAR = (481, 637)  # 「タイプ」组的「全解除」


class PopupGame:
    """「選択」列表 + 「ソート・フィルタ」弹窗。readable=False：弹窗里的「タイプ」组认不出（被挡住 / 版式变了）。"""

    def __init__(self, checked=(), *, tab="filter", readable=True, cancel_works=True, cancel_text=True):
        self.popup, self.tab = False, tab
        self.checked = {k: k in checked for k in CHECKS}
        self.readable, self.cancel_works, self.cancel_text = readable, cancel_works, cancel_text
        self.clicks, self.swipes, self.saved = [], [], None

    def shoot(self):
        img = np.full((1280, 720, 3), 255, np.uint8)
        if not self.popup:
            return FakeFrame(img, [text("決定", *DECIDE), text("1/2", 360, 533)])
        texts = [text("ソート・フィルタ", 200, 380, 200)]
        if self.cancel_text:
            texts.append(text("キャンセル", *CANCEL))
        texts += [text("決定", *DECIDE), text("ソート", 205, 1028), text("フィルタ", *FILTER_TAB)]
        band = slice(110, 285) if self.tab == "sort" else slice(420, 600)
        img[1060:1068, band] = ORANGE
        if self.tab == "filter" and self.readable:
            texts += [text("タイプ", 120, 628), text("全解除", *TYPE_CLEAR)]
            for k, (x, y) in CHECKS.items():
                texts.append(text(WORDS[k], x + 100, y))
                img[y - 12 : y + 12, x - 12 : x + 12] = ORANGE if self.checked[k] else GREY
        return FakeFrame(img, texts)

    def click(self, x, y):
        self.clicks.append((x, y))
        if not self.popup:
            if (x, y) == ENTRY:
                self.popup, self.saved = True, dict(self.checked)
            return
        if (x, y) == CANCEL:
            if self.cancel_works:
                self.popup, self.checked = False, self.saved
        elif (x, y) == DECIDE:
            self.popup = False
        elif (x, y) == FILTER_TAB:
            self.tab = "filter"
        elif self.tab == "filter" and (x, y) == TYPE_CLEAR:
            self.checked = dict.fromkeys(self.checked, False)
        elif self.tab == "filter":
            for k, p in CHECKS.items():
                if (x, y) == p:
                    self.checked[k] = not self.checked[k]

    def swipe(self, *a):
        self.swipes.append(a)

    def device(self):
        return fw.Device(shoot=self.shoot, click=self.click, swipe=self.swipe, sleep=lambda s: None)


@pytest.fixture
def popup(monkeypatch):
    monkeypatch.setattr(csf, "_to_frame", lambda f: f)
    monkeypatch.setattr(csf, "support_type", lambda target, attr=None: {"s_vo": "vocal", "s_as": "assist"}.get(target))


def test_apply_support_leaves_only_target_type(popup):
    g = PopupGame(checked=("dance", "visual"))
    assert csf.apply_support(g.device(), {"filter": list(ENTRY)}, "s_vo") is True
    assert g.checked == {"vocal": True, "dance": False, "visual": False, "assist": False}
    assert not g.popup and g.clicks[0] == ENTRY and g.clicks[-1] == DECIDE
    assert g.clicks[1] == CHECKS["vocal"]  # 先勾目标，再去掉别的


def test_apply_support_switches_from_sort_tab(popup):
    g = PopupGame(tab="sort")
    assert csf.apply_support(g.device(), {"filter": list(ENTRY)}, "s_as") is True
    assert FILTER_TAB in g.clicks and g.checked["assist"] and not g.popup


def test_apply_support_already_filtered_just_decides(popup):
    g = PopupGame(checked=("vocal",))
    assert csf.apply_support(g.device(), {"filter": list(ENTRY)}, "s_vo") is True
    assert g.clicks == [ENTRY, DECIDE]


def test_apply_support_unreadable_options_cancel_not_click(popup, _degraded):
    """「タイプ」组认不出：拖回顶部试两次，还不行就点キャンセル，绝不按猜的位置点勾选框或「決定」。"""
    g = PopupGame(checked=("dance",), readable=False)
    assert csf.apply_support(g.device(), {"filter": list(ENTRY)}, "s_vo") is False
    assert g.clicks == [ENTRY, CANCEL] and len(g.swipes) == 2
    assert not g.popup and g.checked == {"vocal": False, "dance": True, "visual": False, "assist": False}
    assert _degraded and _degraded[-1][0] == csf.SUPPORT_WHAT


def test_apply_support_stops_when_cancel_fails(popup):
    g = PopupGame(readable=False, cancel_works=False)
    with pytest.raises(csf.SearchFilterError, match="没关"):
        csf.apply_support(g.device(), {"filter": list(ENTRY)}, "s_vo")
    g = PopupGame(readable=False, cancel_text=False)  # 看得到标题、认不全弹窗（没有キャンセル）：不再点
    with pytest.raises(csf.SearchFilterError, match="认不全"):
        csf.apply_support(g.device(), {"filter": list(ENTRY)}, "s_vo")
    assert g.clicks == [ENTRY]


def test_apply_support_skips_without_touching(popup, _degraded):
    g = PopupGame()
    assert csf.apply_support(g.device(), {"filter": list(ENTRY)}, "s_unknown") is False  # 类型不明
    assert csf.apply_support(g.device(), {"cancel": [220, 1157]}, "s_vo") is False  # 没有入口
    assert csf.apply_support(g.device(), {"filter": [653, 1071]}, "s_vo") is False  # 那是升降序钮，不点
    assert g.clicks == [] and len(_degraded) == 3


def test_apply_support_popup_never_opens(popup):
    g = PopupGame()
    g.click = lambda x, y: g.clicks.append((x, y))  # 点了没反应
    assert csf.apply_support(g.device(), {"filter": list(ENTRY)}, "s_vo") is False
    assert g.clicks == [ENTRY]


def test_apply_support_saves_state_before_first_change(popup):
    """游戏会记住筛选：真改了勾选才记下改之前的状态，而且只记第一次（第二格筛之前已经是第一格筛过的样子）。"""
    g = PopupGame()  # 原来四个都不勾 = 不筛
    saved = {}
    assert csf.apply_support(g.device(), {"filter": list(ENTRY)}, "s_vo", saved=saved) is True
    assert saved == {"vocal": False, "dance": False, "visual": False, "assist": False}
    assert csf.apply_support(g.device(), {"filter": list(ENTRY)}, "s_as", saved=saved) is True
    assert g.checked == {"vocal": False, "dance": False, "visual": False, "assist": True}
    assert saved == {"vocal": False, "dance": False, "visual": False, "assist": False}
    g, saved = PopupGame(checked=("vocal",)), {}
    assert csf.apply_support(g.device(), {"filter": list(ENTRY)}, "s_vo", saved=saved) is True
    assert saved == {}  # 本来就只留这一类：没改，不用改回


def test_restore_support_back_to_no_filter_uses_clear_all(popup):
    g = PopupGame(checked=("assist",))
    before = dict.fromkeys(CHECKS, False)
    assert csf.restore_support(g.device(), {"filter": list(ENTRY)}, before) is True
    assert g.clicks == [ENTRY, TYPE_CLEAR, DECIDE]
    assert not g.popup and not any(g.checked.values())


def test_restore_support_back_to_user_types(popup):
    g = PopupGame(checked=("vocal",))
    before = {"vocal": False, "dance": True, "visual": True, "assist": False}
    assert csf.restore_support(g.device(), {"filter": list(ENTRY)}, before) is True
    assert g.checked == before and not g.popup
    assert g.clicks[1:3] == [CHECKS["dance"], CHECKS["visual"]]  # 先勾该勾的，再去掉 vocal


def test_restore_support_unreadable_cancels_and_records(popup, _degraded):
    g = PopupGame(checked=("vocal",), readable=False)
    assert csf.restore_support(g.device(), {"filter": list(ENTRY)}, dict.fromkeys(CHECKS, False)) is False
    assert g.clicks == [ENTRY, CANCEL] and not g.popup and g.checked["vocal"]
    assert _degraded[-1][0] == csf.RESTORE_WHAT


# ---------------------------------------------------------------- 支援卡：formation_writer 调用点


def _pick_rig(monkeypatch):
    calls = []
    tile = {"center": [138, 650]}
    monkeypatch.setattr(
        fw,
        "locate_support",
        lambda dev, target, **kw: calls.append("locate") or (tile, {"cancel": [1, 1], "decide": [2, 2]}),
    )
    dev = fw.Device(shoot=lambda: "img", click=lambda x, y: None, swipe=lambda *a: None, sleep=lambda s: None)
    read_list = lambda img: {"controls": {"filter": list(ENTRY)}, "cards": []}  # noqa: E731
    return calls, dev, read_list


def test_pick_support_off_never_calls_filter(monkeypatch):
    monkeypatch.delenv(csf.ENV, raising=False)
    monkeypatch.setattr(csf, "apply_support", lambda *a, **k: pytest.fail("开关关着不该筛"))
    calls, dev, _ = _pick_rig(monkeypatch)
    fw.pick_support(dev, "s_vo", read_list=lambda img: None)  # 点卡后列表关了：交给回读核对
    monkeypatch.setenv(csf.ENV, "idol")  # 只开偶像也不碰支援卡
    fw.pick_support(dev, "s_vo", read_list=lambda img: None)
    assert calls == ["locate", "locate"]


def test_pick_support_on_filters_then_locates(monkeypatch):
    monkeypatch.setenv(csf.ENV, "support")
    seen = []
    monkeypatch.setattr(
        csf,
        "apply_support",
        lambda dev, controls, target, attr, saved=None: seen.append((controls, target, attr, saved)) or True,
    )
    calls, dev, read_list = _pick_rig(monkeypatch)
    box = {}
    fw._search_filter(dev, "s_vo", read_list=read_list, attr="Vo", saved=box)
    assert seen == [({"filter": list(ENTRY)}, "s_vo", "Vo", box)]

    def boom(*a, **k):
        raise csf.SearchFilterError("弹窗认不出")

    monkeypatch.setattr(csf, "apply_support", boom)
    with pytest.raises(fw.FormationWriteError, match="支援卡筛选时停下"):
        fw.pick_support(dev, "s_vo", read_list=read_list)
    assert calls == []  # 停下了：不再往下找卡


def test_fix_support_passes_plan_attr(monkeypatch):
    seen = []
    monkeypatch.setattr(fw, "_settled_step2", lambda dev, rf, view="step2": {"view": view, "slots": [
        {"support_card_id": "x", "center": [1, 1]}]})  # fmt: skip
    monkeypatch.setattr(fw, "_open_support_list", lambda *a: None)
    monkeypatch.setattr(fw, "pick_support", lambda dev, target, **kw: seen.append((target, kw.get("attr"))))
    monkeypatch.setattr(
        fw, "_wait", lambda dev, read, ok, **kw: (None, {"view": "step2", "slots": [{"support_card_id": "s_vo"}]})
    )
    dev = fw.Device(shoot=lambda: None, click=lambda x, y: None, swipe=lambda *a: None, sleep=lambda s: None)
    plan = {"support": {"own": [{"support_card_id": "s_vo", "attr": "Vo"}]}}
    fw.fix_support(dev, plan, read_formation=lambda img: None, read_list=lambda img: None)
    assert seen == [("s_vo", "Vo")]


# ---------------------------------------------------------------- 偶像：头像下拉（假运行时）

STEP1 = {"Produce.TextStepIndicator1", "Produce.ButtonPIdolOverview"}


class IdolGame:
    """第 1 步 + 头像下拉。tap_closes：点入口能收起下拉；applies：点头像后入口变成筛选状态。"""

    def __init__(self, face, *, place=(397, 317), menu_open=False, tap_closes=True, applies=True, row_text=True):
        self.face, self.place, self.menu = face, place, menu_open
        self.tap_closes, self.applies, self.row_text = tap_closes, applies, row_text
        self.filtered, self.taps = False, []

    def shot(self):
        img = _canvas()
        texts = []
        if self.row_text:
            texts.append(text("特訓段階", 533, 748, 120))
        if self.filtered:
            img[725:730, 248:288] = ORANGE  # 入口上缘
            img[738:754, 230:235] = ORANGE  # 入口左缘
        if self.menu:
            if self.place is not None:
                _put(img, self.face, *self.place)
            texts.append(text("ALL", 447, 652))
        f = FakeFrame(img, texts)
        f.seen = set() if self.menu else set(STEP1)
        return f

    def tap(self, x, y):
        self.taps.append((x, y))
        if not self.menu:
            if (x, y) == csf.IDOL_ENTRY:
                self.menu = True
        elif (x, y) == csf.IDOL_ENTRY:
            self.menu = not self.tap_closes
        elif self.place is not None and (x, y) == (self.place[0] + 18, self.place[1] + 19):
            self.menu, self.filtered = False, self.applies

    def rt(self):
        return SimpleNamespace(screen=SimpleNamespace(shot=self.shot), device=SimpleNamespace(tap=self.tap),
                               sleep=lambda s: None)  # fmt: skip


@pytest.fixture
def idol(monkeypatch):
    face = _face(7)
    monkeypatch.setattr(csf, "avatar_template", lambda character: face if character == "shro" else None)
    monkeypatch.setattr(
        "hiro.runtime.nav.find", lambda f, name, **kw: object() if name in getattr(f, "seen", ()) else None
    )
    return face


def test_apply_idol_happy_path(idol):
    g = IdolGame(idol)
    assert csf.apply_idol(g.rt(), "i_card-skin-shro-3-007") is True
    assert g.taps == [csf.IDOL_ENTRY, (397 + 18, 317 + 19)] and g.filtered


def test_apply_idol_avatar_not_found_closes_menu(idol, _degraded):
    g = IdolGame(idol, place=None)
    assert csf.apply_idol(g.rt(), "i_card-skin-shro-3-007") is False
    assert g.taps == [csf.IDOL_ENTRY, csf.IDOL_ENTRY] and not g.menu
    assert _degraded[-1][0] == csf.IDOL_WHAT


def test_apply_idol_menu_stuck_raises(idol):
    g = IdolGame(idol, place=None, tap_closes=False)
    with pytest.raises(csf.SearchFilterError, match="没关上"):
        csf.apply_idol(g.rt(), "i_card-skin-shro-3-007")


def test_apply_idol_no_template_or_no_row_skips(idol):
    g = IdolGame(idol)
    assert csf.apply_idol(g.rt(), "i_card-skin-hski-3-001") is False  # 没有模板
    g2 = IdolGame(idol, row_text=False)
    assert csf.apply_idol(g2.rt(), "i_card-skin-shro-3-007") is False  # 按钮行没认出：入口位置不确定，不点
    assert g.taps == [] and g2.taps == []


def test_apply_idol_filter_state_not_shown(idol):
    g = IdolGame(idol, applies=False)
    assert csf.apply_idol(g.rt(), "i_card-skin-shro-3-007") is False  # 回到第 1 步但没显示筛选：交回一览


# ---------------------------------------------------------------- 偶像：opening.select_idol 调用点


class _Rt:
    """select_idol 的最小运行时：原流程走到偶像一览、locate 找不到就停（ResumeBlocked「找不到」）。"""

    def __init__(self):
        self.screen = SimpleNamespace(shot=lambda: FakeFrame(np.zeros((1280, 720, 3), np.uint8), []))
        self.device = SimpleNamespace(tap=lambda x, y: None, swipe=lambda *a, **k: None)
        self.sleep = lambda s: None

    def drive(self, fn, timeout, what):
        return fn(self.screen.shot())


@pytest.fixture
def opening_rig(monkeypatch):
    from hiro.produce import idol_select
    from hiro.runtime import opening

    located = []
    monkeypatch.setattr(idol_select, "locate", lambda skin, **kw: located.append(skin))
    monkeypatch.setattr(idol_select, "load_learned", lambda: None)
    monkeypatch.setattr(idol_select, "has_image", lambda skin: True)
    monkeypatch.setattr(
        opening.nav, "find", lambda f, name, **kw: object() if name == "Produce.IdolOverview.ButtonConfirm" else None
    )
    return opening, located


def test_select_idol_off_never_calls_filter(monkeypatch, opening_rig):
    opening, located = opening_rig
    monkeypatch.delenv(csf.ENV, raising=False)
    monkeypatch.setattr(csf, "apply_idol", lambda *a: pytest.fail("开关关着不该筛"))
    with pytest.raises(ResumeBlocked, match="找不到"):
        opening.select_idol(_Rt(), "i_card-skin-shro-3-007")
    monkeypatch.setenv(csf.ENV, "support")  # 只开支援卡也不碰偶像
    with pytest.raises(ResumeBlocked, match="找不到"):
        opening.select_idol(_Rt(), "i_card-skin-shro-3-007")
    assert len(located) == 2


def test_select_idol_filter_selected_target_skips_list(monkeypatch, opening_rig):
    opening, located = opening_rig
    monkeypatch.setenv(csf.ENV, "idol")
    monkeypatch.setattr(csf, "apply_idol", lambda rt, skin: True)
    monkeypatch.setattr(opening, "idol_selected", lambda f, skin: True)
    opening.select_idol(_Rt(), "i_card-skin-shro-3-007")
    assert located == []


def test_select_idol_filter_not_target_falls_back_to_list(monkeypatch, opening_rig):
    """筛上了但第 1 步选中的不是目标（宿主核对）：照常开一览找，不认筛选结果。重试（by_name）不再筛。"""
    opening, located = opening_rig
    monkeypatch.setenv(csf.ENV, "idol")
    calls = []
    monkeypatch.setattr(csf, "apply_idol", lambda rt, skin: calls.append(skin) or True)
    monkeypatch.setattr(opening, "idol_selected", lambda f, skin: False)
    with pytest.raises(ResumeBlocked, match="找不到"):
        opening.select_idol(_Rt(), "i_card-skin-shro-3-007")
    with pytest.raises(ResumeBlocked, match="找不到"):
        opening.select_idol(_Rt(), "i_card-skin-shro-3-007", by_name=True)
    assert calls == ["i_card-skin-shro-3-007"] and len(located) == 2


def test_select_idol_filter_error_stops(monkeypatch, opening_rig):
    opening, located = opening_rig
    monkeypatch.setenv(csf.ENV, "idol")

    def boom(rt, skin):
        raise csf.SearchFilterError("偶像头像下拉里没认出目标头像，下拉也没关上")

    monkeypatch.setattr(csf, "apply_idol", boom)
    with pytest.raises(ResumeBlocked, match="头像筛选停下"):
        opening.select_idol(_Rt(), "i_card-skin-shro-3-007")
    assert located == []


# ---------------------------------------------------------------- 支援卡：写完改回筛选


def _fix_rig(monkeypatch, *, change=True, fail=False):
    """两格都要换；假 pick_support 按 change 往 filter_saved 里写筛之前的状态，fail 时第二格报错。"""
    restored = []
    slots = [{"support_card_id": "x", "center": [100, 730]}, {"support_card_id": "y", "center": [360, 730]}]
    monkeypatch.setattr(fw, "_settled_step2", lambda dev, rf, view="step2": {"view": view, "slots": slots})
    monkeypatch.setattr(fw, "_open_support_list", lambda *a: None)

    def pick(dev, target, **kw):
        if fail and target == "s_as":
            raise fw.FormationWriteError("列表里没找到")
        if change and not kw["filter_saved"]:
            kw["filter_saved"].update(dict.fromkeys(CHECKS, False))

    monkeypatch.setattr(fw, "pick_support", pick)
    got = {
        "slots": [{"support_card_id": "s_vo", "center": [100, 730]}, {"support_card_id": "s_as", "center": [360, 730]}]
    }
    monkeypatch.setattr(fw, "_wait", lambda dev, read, ok, **kw: (None, {"view": "step2", **got}))
    monkeypatch.setattr(
        fw, "_restore_search_filter", lambda dev, center, before, **kw: restored.append((center, dict(before)))
    )
    dev = fw.Device(shoot=lambda: None, click=lambda x, y: None, swipe=lambda *a: None, sleep=lambda s: None)
    plan = {"support": {"own": [{"support_card_id": "s_vo"}, {"support_card_id": "s_as"}]}}
    return restored, lambda: fw.fix_support(dev, plan, read_formation=lambda img: None, read_list=lambda img: None)


def test_fix_support_restores_filter_once_after_all_slots(monkeypatch):
    restored, run = _fix_rig(monkeypatch)
    assert [d["slot"] for d in run()] == [0, 1]
    assert restored == [([360, 730], dict.fromkeys(CHECKS, False))]  # 写完一次、从最后改的那格点开


def test_fix_support_no_restore_when_filter_untouched(monkeypatch):
    restored, run = _fix_rig(monkeypatch, change=False)
    run()
    assert restored == []


def test_fix_support_error_records_unrestored_filter(monkeypatch, _degraded):
    restored, run = _fix_rig(monkeypatch, fail=True)
    with pytest.raises(fw.FormationWriteError, match="没找到"):
        run()
    assert restored == [] and _degraded[-1] == (csf.RESTORE_WHAT, "写编成中途停下")


class RestoreRig:
    """_restore_search_filter：点格子 → 列表（opens=False：没打开、还在编成页）→ 改回 → 列表キャンセル → 编成页。"""

    def __init__(self, *, opens=True):
        self.screen, self.opens, self.clicks, self.restored = "page", opens, [], []

    def read_list(self, img):
        return (
            {"controls": {"filter": list(ENTRY), "cancel": [220, 1157]}, "cards": []} if self.screen == "list" else None
        )

    def read_formation(self, img):
        return {"view": "formation", "slots": []} if self.screen == "page" else None

    def click(self, x, y):
        self.clicks.append((x, y))
        if self.screen == "page" and (x, y) == (360, 730) and self.opens:
            self.screen = "list"
        elif self.screen == "list" and (x, y) == (220, 1157):
            self.screen = "page"

    def device(self):
        return fw.Device(shoot=lambda: self.screen, click=self.click, swipe=lambda *a: None, sleep=lambda s: None)


def test_restore_search_filter_opens_list_restores_and_cancels(monkeypatch):
    g = RestoreRig()
    monkeypatch.setattr(csf, "restore_support", lambda dev, controls, before: g.restored.append(before) or True)
    before = dict.fromkeys(CHECKS, False)
    fw._restore_search_filter(g.device(), [360, 730], before, read_formation=g.read_formation,
                              read_list=g.read_list, view="formation")  # fmt: skip
    assert g.restored == [before] and g.clicks == [(360, 730), (220, 1157)] and g.screen == "page"


def test_restore_search_filter_list_not_opening_only_records(monkeypatch, _degraded):
    g = RestoreRig(opens=False)
    monkeypatch.setattr(csf, "restore_support", lambda *a: pytest.fail("列表没打开不该点筛选"))
    fw._restore_search_filter(g.device(), [360, 730], {}, read_formation=g.read_formation,
                              read_list=g.read_list, view="formation")  # fmt: skip
    assert g.screen == "page" and _degraded[-1][0] == csf.RESTORE_WHAT
