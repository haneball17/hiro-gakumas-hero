"""N304（12-09 Windows，第 66 张重跑 job 0079）：【白線】葛城リーリヤ 换了 '25ひな祭り 衣装，一览里的缩略图是衣装的画，
和图库两张（特训前后）都不像，按图从头翻到底认不出，每次都掉进按名字挨个点开（tap_and_read），选一次约 6 分钟。

修法：按名字认出目标时，把那一格（按卡之间的空白对齐）的描述子记进 HIRO_HOME/learned-idol-thumbs.json（按账号分开），
之后按图找时连同记下的一起比；记下的别的卡在按名字找时也当「认得出、不是目标」不点。"""

import base64
import json
import os
from pathlib import Path

from hiro.produce import idol_select
from hiro.state import idol_thumbs
from hiro.vision import idols
from hiro.vision.ui_templates import box

import numpy as np
import pytest

TARGET = "i_card-kllj-3-000"
DIM = idols.DIM


def _chi(a, b):
    return 0.5 * float(((a - b) ** 2 / (a + b + 1e-10)).sum())


# ---------------------------------------------------------------- 存储
@pytest.mark.synthetic
def test_store_roundtrip_is_per_account(tmp_path, monkeypatch):
    monkeypatch.setattr(idol_thumbs, "_account", lambda home: "ACCT1")
    v = np.random.default_rng(1).random(DIM).astype(np.float32)
    idol_thumbs.load(tmp_path, dim=DIM).learn("kllj-3-000", v)
    again = idol_thumbs.load(tmp_path, dim=DIM)
    assert again.has("kllj-3-000") and np.allclose(again.get("kllj-3-000"), v)
    keys, mat = again.table()
    assert keys == ("i_card-skin-kllj-3-000_learned.png",) and mat.shape == (1, DIM)
    assert idol_select.card_key(keys[0]) == "kllj-3-000"  # 和图库文件名同一套键
    monkeypatch.setattr(idol_thumbs, "_account", lambda home: "ACCT2")  # 衣装是账号自己的：别的账号看不到
    other = idol_thumbs.load(tmp_path, dim=DIM)
    assert not other.has("kllj-3-000") and other.table() is None


@pytest.mark.synthetic
def test_store_ignores_missing_and_corrupt(tmp_path, monkeypatch):
    monkeypatch.setattr(idol_thumbs, "_account", lambda home: "A")
    assert idol_thumbs.load(tmp_path, dim=DIM).table() is None  # 没有文件
    p = idol_thumbs.path(tmp_path)
    p.write_text("{not json", encoding="utf-8")
    assert idol_thumbs.load(tmp_path, dim=DIM).table() is None
    good = np.ones(DIM, np.float32)
    nan = np.full(DIM, np.nan, np.float32)

    def b64(a):
        return base64.b64encode(np.asarray(a, np.float32).tobytes()).decode()

    p.write_text(json.dumps({"accounts": {"A": {
        "ok-1-000": {"desc": b64(good)},
        "short-1-000": {"desc": b64(good[:10])},
        "nan-1-000": {"desc": b64(nan)},
        "bad-1-000": {"desc": "@@@"},
        "none-1-000": 5,
    }}}), encoding="utf-8")  # fmt: skip
    st = idol_thumbs.load(tmp_path, dim=DIM)
    assert st.has("ok-1-000")
    assert not any(st.has(k) for k in ("short-1-000", "nan-1-000", "bad-1-000", "none-1-000"))
    st.learn("new-1-000", good)  # 写的时候保留文件里原有的好条目
    assert idol_thumbs.load(tmp_path, dim=DIM).has("ok-1-000")


@pytest.mark.synthetic
def test_learn_does_not_overwrite_file_when_read_fails(tmp_path, monkeypatch):
    """写之前重读文件遇到暂时性读取错误（Windows 上被占用等 OSError）：只记在内存里，不拿空表覆盖文件（#534 CodeRabbit）。"""
    monkeypatch.setattr(idol_thumbs, "_account", lambda home: "A")
    good = np.ones(DIM, np.float32)
    st = idol_thumbs.load(tmp_path, dim=DIM)
    st.learn("old-1-000", good)
    p = idol_thumbs.path(tmp_path)
    before = p.read_text(encoding="utf-8")
    real = Path.read_text

    def flaky(self, *a, **k):
        if self == p:
            raise PermissionError("被占用")
        return real(self, *a, **k)

    monkeypatch.setattr(Path, "read_text", flaky)
    st.learn("new-1-000", good)
    monkeypatch.setattr(Path, "read_text", real)
    assert st.has("new-1-000")  # 内存里记下了
    assert p.read_text(encoding="utf-8") == before  # 文件没被覆盖
    assert idol_thumbs.load(tmp_path, dim=DIM).has("old-1-000")


# ---------------------------------------------------------------- 合成一屏（CI 也跑）
def _synthetic_overview():
    """背景 247 的一屏：第 2 行卡从 y=780 起、高 195（同 n304 实机帧），第 1 行上半截被顶部盖住（y<574 不是空白）。"""
    rng = np.random.default_rng(7)
    img = np.full((1280, 720, 3), 247, np.uint8)
    img[:574] = rng.integers(0, 255, (574, 720, 3), dtype=np.uint8)
    for top in (561, 780):
        for x in idol_select.COLS:
            img[top : top + 195, x + 3 : x + 146] = rng.integers(0, 255, (195, 143, 3), dtype=np.uint8)
    return img


@pytest.mark.synthetic
def test_cell_at_aligns_on_gaps():
    img = _synthetic_overview()
    x = idol_select.COLS[1] + idol_select.CARD_W // 2
    assert idol_select.cell_at(img, x, 828) == (idol_select.COLS[1], 780)
    assert idol_select.cell_at(img, x, 928) == (idol_select.COLS[1], 780)
    assert idol_select.cell_at(img, x, 628) is None  # 第 1 行上半截被盖住：量不准就不学


def _empty_gallery(monkeypatch):
    monkeypatch.setattr(idols, "_db", lambda: ((), np.zeros((0, DIM), np.float32)))


def _header(title, chara):
    return [(title, (150, 30, 320, 55)), (chara, (150, 60, 300, 90)), ("アノマリー", (600, 80, 690, 100))]


def _names():
    from hiro.produce.idol_scan import _title_key
    from hiro.vision.textnorm import fold

    return _title_key("白線"), fold("葛城リーリヤ")


def _reader(cell):
    """点到 cell（x1, y1, x2, y2）里时顶部读到目标的名字，否则读到别的卡。"""
    state = {"last": None}

    def tap(x, y):
        state["last"] = (x, y)

    def ocr():
        x, y = state["last"]
        if cell[0] <= x < cell[2] and cell[1] <= y < cell[3]:
            return _header("白線", "葛城 リーリヤ")
        return _header("ガラクタロード", "倉本 千奈")

    return tap, ocr


@pytest.mark.synthetic
def test_tap_and_read_learns_target_and_find_on_page_uses_it(monkeypatch):
    _empty_gallery(monkeypatch)
    img = _synthetic_overview()
    col = idol_select.COLS[1]
    learned = idol_thumbs.LearnedThumbs(dim=DIM)
    assert idol_select.find_on_page(img, TARGET, sure=True, learned=learned) is None
    tap, ocr = _reader((col, 780, col + idol_select.CARD_W, 975))
    hit = idol_select.tap_and_read(img, _names(), tap=tap, ocr=ocr, sleep=lambda s: None, tried=[],
                                   want=idol_select.card_key(TARGET), learned=learned)  # fmt: skip
    assert hit is not None and learned.has("kllj-3-000")
    ref = idols.descriptor(img[780 : 780 + idol_select.CARD_H, col : col + idol_select.CARD_W])
    assert _chi(learned.get("kllj-3-000"), ref) < 0.5  # 记的是对齐的那一格，不是点击点为中心的裁剪
    found = idol_select.find_on_page(img, TARGET, sure=True, learned=learned)
    assert found is not None and found.x1 == col and abs(found.y1 - 780) <= idol_select.ROW_STEP // 2
    assert idol_select.find_on_page(img, "i_card-kllj-3-001", sure=True, learned=learned) is None


@pytest.mark.synthetic
def test_tap_and_read_skips_cells_learned_as_other_cards(monkeypatch):
    _empty_gallery(monkeypatch)
    img = _synthetic_overview()
    x, y = idol_select.COLS[1] + idol_select.CARD_W // 2, 828
    crop = img[
        y - idol_select.CARD_H // 2 : y + idol_select.CARD_H // 2,
        x - idol_select.CARD_W // 2 : x + idol_select.CARD_W // 2,
    ]
    learned = idol_thumbs.LearnedThumbs(dim=DIM)
    learned.learn("ttmr-3-001", idols.descriptor(crop))  # 上次按名字认出过的别的卡
    taps = []
    idol_select.tap_and_read(img, _names(), tap=lambda *p: taps.append(p), ocr=lambda: _header("ガラクタロード", "倉本 千奈"),
                             sleep=lambda s: None, tried=[], want="kllj-3-000", learned=learned)  # fmt: skip
    assert taps and (x, y) not in taps
    taps.clear()
    idol_select.tap_and_read(img, _names(), tap=lambda *p: taps.append(p), ocr=lambda: _header("ガラクタロード", "倉本 千奈"),
                             sleep=lambda s: None, tried=[], want="ttmr-3-001", learned=learned)  # fmt: skip
    assert (x, y) in taps  # 记下的就是目标：照样点开核对


@pytest.mark.synthetic
def test_locate_tries_learned_image_before_names_for_card_without_gallery_image(monkeypatch):
    """图库没有图的新卡（11-28）记下过一览缩略图：先按图找，不挨个点开。"""
    _empty_gallery(monkeypatch)
    img = _synthetic_overview()
    col = idol_select.COLS[2]
    learned = idol_thumbs.LearnedThumbs(dim=DIM)
    learned.learn("amao-3-018", idols.descriptor(img[780 : 780 + idol_select.CARD_H, col : col + idol_select.CARD_W]))
    monkeypatch.setattr(idol_select, "card_names", lambda skin: ("標", "有村麻央"))
    hit = idol_select.locate("i_card-amao-3-018", shoot=lambda: img, swipe=lambda *a: None, sleep=lambda s: None,
                             tap=lambda x, y: pytest.fail("记下过缩略图：不该挨个点开"), ocr=list,
                             learned=learned)  # fmt: skip
    assert hit is not None and hit.x1 == col


@pytest.mark.synthetic
def test_tap_and_read_log_does_not_claim_gallery_missing(monkeypatch, caplog):
    """N304：图库有这张卡（只是一览的卡面对不上）时，日志不能写「图库没有」。"""
    _empty_gallery(monkeypatch)
    monkeypatch.setattr(idol_select, "has_image", lambda skin: True)
    img = _synthetic_overview()
    col = idol_select.COLS[1]
    tap, ocr = _reader((col, 780, col + idol_select.CARD_W, 975))
    with caplog.at_level("INFO", logger=idol_select.__name__):
        hit = idol_select.tap_and_read(
            img, _names(), tap=tap, ocr=ocr, sleep=lambda s: None, tried=[], want="kllj-3-000"
        )
    assert hit is not None
    msg = next(r.getMessage() for r in caplog.records if "按名字认出" in r.getMessage())
    assert "图库没有" not in msg


@pytest.mark.synthetic
def test_select_idol_passes_learned_store(monkeypatch, tmp_path):
    from types import SimpleNamespace

    from hiro.loop.errors import ResumeBlocked
    from hiro.runtime import opening

    monkeypatch.setenv("HIRO_HOME", str(tmp_path))
    seen = {}

    def locate(skin, **kw):
        seen.update(kw)

    monkeypatch.setattr(idol_select, "locate", locate)
    monkeypatch.setattr(
        opening.nav, "find", lambda f, name: object() if name == "Produce.IdolOverview.ButtonConfirm" else None
    )

    class Rt:
        def drive(self, fn, timeout, what):
            return fn(None)

        screen = None
        device = SimpleNamespace(tap=lambda x, y: None, swipe=lambda *a, **k: None)
        sleep = staticmethod(lambda s: None)

    with pytest.raises(ResumeBlocked):
        opening.select_idol(Rt(), TARGET)
    assert isinstance(seen.get("learned"), idol_thumbs.LearnedThumbs)


# ---------------------------------------------------------------- 实机帧
def _page(name):
    path = Path(os.environ.get("HIRO_FIXTURES", Path(__file__).parent / "fixtures")) / "pages" / name
    if not path.exists() or not idols._db()[0]:
        pytest.skip(f"需要实机截图 pages/{name} 和偶像卡图库")
    import cv2

    return cv2.imread(str(path))


def test_real_frame_n304_skin_learned_from_names(tmp_path, monkeypatch):
    """n304 实机帧（偶像一览筛到リーリヤ，目标在第 2 行第 2 列、带选中的橙框）：图库认不出目标；按名字认出一次之后，
    同一屏、上下挪了几像素的屏（下一次打开一览的滚动位置不同）都按图确定命中，别的格不误认。"""
    img = _page("idol-overview-skin-kllj-3-000-20261209.jpg")
    col = idol_select.COLS[1]
    assert idol_select.find_on_page(img, TARGET) is None  # 图库两张（特训前后）都不像衣装的画
    monkeypatch.setattr(idol_thumbs, "_account", lambda home: "ACCT1")
    learned = idol_thumbs.load(tmp_path, dim=DIM)
    tap, ocr = _reader((col + 3, 778, col + 146, 975))
    hit = idol_select.tap_and_read(img, _names(), tap=tap, ocr=ocr, sleep=lambda s: None, tried=[],
                                   want=idol_select.card_key(TARGET), learned=learned)  # fmt: skip
    assert hit is not None and learned.has("kllj-3-000")
    again = idol_thumbs.load(tmp_path, dim=DIM)  # 下一次开局：从文件读回来
    found = idol_select.find_on_page(img, TARGET, sure=True, learned=again)
    assert found is not None and found.x1 == col and abs(found.y1 - 778) <= idol_select.ROW_STEP // 2 + 2
    _x0, y0, _w, h = box("Produce.BoxIdolOverviewIdols").xywh
    for shift in (-11, -5, 6, 12):
        moved = img.copy()
        moved[y0 : y0 + h] = np.roll(img[y0 : y0 + h], shift, axis=0)
        f = idol_select.find_on_page(moved, TARGET, sure=True, learned=again)
        assert f is not None and f.x1 == col and abs(f.y1 - (778 + shift)) <= idol_select.ROW_STEP // 2 + 2, shift
    # 记下的目标不让同屏别的卡被认成目标；图库原来认得出的卡照旧认得出
    for other in ("i_card-kllj-1-001", "i_card-kllj-3-009"):
        f = idol_select.find_on_page(img, other, learned=again)
        assert f is None or f.x1 != col or abs(f.y1 - 778) > idol_select.CARD_H // 2, other
    assert idol_select.find_on_page(img, "i_card-kllj-1-001", sure=True, learned=again) is not None
