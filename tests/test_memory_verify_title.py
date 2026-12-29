"""N158（12-02 Mac 探索第 30 张【一番星】十王星南）：回忆编成第 1 格是 men-3_058（アイドルになります+），大图标右上角压着「4」角标，
图标比对最像的就是它，但分数 31.6 / 分差 8.5 不够「认出」线：
- 写完核对报「改完认成 men-3_058，不是 men-3_058」停机（其实写对了）；
- 重开后读现状把这格当「认不出」，以为 men-3_058 不在编成里，要把它塞进第 3 格，结果第 3 格选成了别的卡（act-2_042）。
编成菜单读回忆图标时，认不准但最像的卡跟格子上方印的卡名对上，就算认出。"""

from pathlib import Path

from hiro.produce import formation_menu as fm
from hiro.produce import formation_writer as fw

import cv2
import pytest

FIX = Path(__file__).parent / "fixtures" / "formation" / "memory-verify-badge-mac-20261202.jpg"


def _img():
    if not FIX.exists():
        pytest.skip(f"需要实机截图 {FIX}")
    return cv2.imread(str(FIX))


@pytest.mark.master  # 卡名要跟主数据对：没有主数据库时跳过（不是失败）
def test_title_matches_on_real_frame():
    """实机帧真跑 OCR：第 1 格上方「アイドルにな / ります+」对上 men-3_058；别的卡键对不上。"""
    img = _img()
    assert fm.slot_title_matches(img, 0, "men-3_058")
    assert not fm.slot_title_matches(img, 0, "act-3_065")
    assert fm.slot_title_matches(img, 2, "men-3_006")  # 「国民的アイド / ル+」


@pytest.mark.master  # 卡名要跟主数据对：没有主数据库时跳过（不是失败）
def test_read_memory_icons_recovers_badge_covered_slot():
    reads = fm.read_memory_icons(_img())
    assert reads[0]["card"] == "men-3_058" and reads[0]["known"] and reads[0].get("by_title")
    assert [r["card"] for r in reads] == ["men-3_058", "men-3_005", "men-3_006", "men-2_037"]
    assert all(r["known"] for r in reads)


@pytest.mark.master  # 卡名要跟主数据对：没有主数据库时跳过（不是失败）
def test_menu_diff_sees_card_already_in_place():
    """重开时的现状：第 1 格算认出，方案里的 men-3_058 不再被当成缺的、塞进别的格。"""
    plan = {
        "memory": {
            "chosen": [{"card_id": f"p_card-00-{k}"} for k in ("men-3_058", "men-3_005", "men-3_006", "men-2_037")]
        }
    }
    assert fm.memory_diff(plan, fm.read_memory_icons(_img())) == []


def test_verify_messages():
    assert fw.verify_slot(None, [{"card": "men-3_058", "known": True}], 0, "men-3_058") is None
    assert "认成 men-3_005，不是 men-3_058" in fw.verify_slot(
        None, [{"card": "men-3_005", "known": True}], 0, "men-3_058"
    )
    assert "认不准（最像 men-3_058）" in fw.verify_slot(None, [{"card": "men-3_058", "known": False}], 0, "men-3_058")


def test_plain_handles_ocr_plus_variants():
    """SIMD 把「アイドルになります+」的「+」读成上标「⁺」（12-02 Mac 实机：['アイドルにな', 'ります⁺']），rapidocr 读成「+」。"""
    assert fm._plain("アイドルにな" + "ります⁺") == fm._plain("アイドルになります+") == "アイドルになります"
    assert fm._plain("国民的アイド ル＋") == "国民的アイドル"


def test_title_ocr_error_leaves_slot_unknown(monkeypatch):
    """卡名兜底的 OCR 出错不能让整个读数抛出去（扫描库存要靠读数切回原编成）：当这一格认不出（CodeRabbit #309）。"""
    from hiro.produce import formation_menu as fm

    import numpy as np

    def boom(img):
        raise RuntimeError("OCR 后端挂了")

    class Cat:
        def rows(self, table):
            return [{"id": "p_card-03-men-3_058", "name": "アイドルになります"}]

    monkeypatch.setattr("hiro.state.catalog.catalog", lambda: Cat())
    monkeypatch.setattr("hiro.vision.ocr.ocr", boom)
    assert fm.slot_title_matches(np.zeros((1280, 720, 3), np.uint8), 0, "men-3_058") is False


def test_plain_reads_trailing_ten_as_plus():
    """N168（12-03 Windows 探索第 13 张【Campus mode!!】花海咲季）：Windows 的 OCR 把第 4 格卡名第二行的「+」读成汉字「十」
    （['アイドル宣言', '十']），卡名对不上，写对了的编成报「改完认不准」停机。只认末尾的「十」，卡名中间的「十」（十王…）不动。"""
    assert fm._plain("アイドル宣言" + "十") == fm._plain("アイドル宣言+") == "アイドル宣言"
    assert fm._plain("国民的アイド" + "ル十十") == "国民的アイドル"
    assert fm._plain("十王星南の一番星") == "十王星南の一番星"


def test_title_matches_with_plus_read_as_ten(monkeypatch):
    """Windows 实机那一格的 OCR 读数（['アイドル宣言', '十']）对上 men-2_012（アイドル宣言+）。"""
    import numpy as np

    class Cat:
        def rows(self, table):
            return [{"id": "p_card-00-men-2_012", "name": "アイドル宣言+"}]

    monkeypatch.setattr("hiro.state.catalog.catalog", lambda: Cat())
    monkeypatch.setattr("hiro.vision.ocr.ocr", lambda img: [("アイドル宣言", 0.99), ("十", 0.9)])
    assert fm.slot_title_matches(np.zeros((1280, 720, 3), np.uint8), 3, "men-2_012") is True


@pytest.mark.master  # 卡名要跟主数据对：没有主数据库时跳过（不是失败）
def test_read_memory_icons_on_windows_frame():
    """Windows 12-03 写完的回忆编成 18（存在感+ / シュプレヒコール+ / 国民的アイドル+ / アイドル宣言+，第 4 格压着绿色角标）：
    四格都认出，第 4 格靠卡名。"""
    path = Path(__file__).parent / "fixtures" / "formation" / "memory-verify-plus-as-ten-win-20261203.jpg"
    if not path.exists():
        pytest.skip(f"需要实机截图 {path}")
    reads = fm.read_memory_icons(cv2.imread(str(path)))
    assert [r["card"] for r in reads] == ["men-2_037", "act-2_001", "men-3_006", "men-2_012"]
    assert all(r["known"] for r in reads) and reads[3].get("by_title")


def test_verify_checks_title_against_target_key(monkeypatch):
    """N279（12-07 Windows 第 52 张【め】篠澤広）：卡面库缺 act-1_042「積み重ね」，图标最像 act-1_022「準備運動」认不准；
    格子上方印的是「積み重ね+」。核对要拿卡名对要写的 act-1_042，不是对最像的 act-1_022。"""
    seen = []

    def title(img, slot, key):
        seen.append(key)
        return key == "act-1_042"

    monkeypatch.setattr(fm, "slot_title_matches", title)
    reads = [{}, {"card": "act-1_022", "known": False}]
    assert fw.verify_slot(None, reads, 1, "act-1_042") is None and seen == ["act-1_042"]
    assert "认不准（最像 act-1_022）" in fw.verify_slot(None, reads, 1, "men-3_058")  # 卡名对不上要写的卡：照旧停
    # 图标明确认成别的卡：不看卡名
    seen.clear()
    assert "认成 act-1_022，不是 act-1_042" in fw.verify_slot(
        None, [{}, {"card": "act-1_022", "known": True}], 1, "act-1_042"
    )
    assert seen == []
    # 空格不看卡名
    assert "认不准" in fw.verify_slot(None, [{}, {"card": None, "known": False, "empty": True}], 1, "act-1_042")


@pytest.mark.master  # 卡名要跟主数据对：没有主数据库时跳过（不是失败）
def test_verify_real_frame_title_confirms_target():
    """Windows 实机帧：第 2 格上方「積み重ね+」——图标读数换成当时那份（act-1_022 认不准）也能靠卡名确认是 act-1_042。"""
    path = Path(__file__).parent / "fixtures" / "formation" / "memory-verify-missing-art-win-20261207.jpg"
    if not path.exists():
        pytest.skip(f"需要实机截图 {path}")
    img = cv2.imread(str(path))
    assert fm.slot_title_matches(img, 1, "act-1_042") and not fm.slot_title_matches(img, 1, "act-1_022")
    reads = [{}, {"card": "act-1_022", "known": False, "score": 40.4, "margin": 1.73}]
    assert fw.verify_slot(img, reads, 1, "act-1_042") is None


def test_write_memory_final_readback_accepts_title_confirmed_slot(monkeypatch):
    """CodeRabbit #450：verify_slot 按卡名放行后，write_memory 的最后回读还是按图标认，那格仍是 known=False，
    memory_diff 当成缺卡、照样「回读还差」停机。最后回读对认不准、非空的格子同样拿卡名对方案要写的卡；明确错卡照旧停。"""
    chosen = [{"card_id": f"p_card-02-men-2_00{i}", "cell": [i, 0], "key": "k"} for i in range(1, 5)]
    plan = {"memory": {"set": 20, "chosen": chosen}}

    def reads(cards):
        return [{"slot": i, "card": c, "known": c is not None and not c.startswith("?"), "empty": False}
                for i, c in enumerate(cards)]  # fmt: skip

    before = reads(["men-2_001", None, "men-2_003", "men-2_004"])
    before[1]["empty"] = True  # 写之前第 2 格是空的
    after = reads(["men-2_001", "?act-1_022", "men-2_003", "men-2_004"])  # 第 2 格写好了但图标认不准
    it = iter([before] * 2 + [after] * 4)
    monkeypatch.setattr(fm, "read_memory_icons", lambda img: next(it))
    monkeypatch.setattr(fm, "fix_memory", lambda dev, plan, **kw: [{"slot": 1}])
    monkeypatch.setattr(fm, "slot_title_matches", lambda img, slot, key: slot == 1 and key == "men-2_002")
    dev = fm.Device(shoot=lambda: None, click=None, swipe=None, sleep=lambda s: None)
    assert fm.write_memory(dev, plan, make_picker=None) == [{"slot": 1}]

    # 卡名也对不上方案的卡：照旧停
    it = iter([before] * 2 + [after] * 4)
    monkeypatch.setattr(fm, "read_memory_icons", lambda img: next(it))
    monkeypatch.setattr(fm, "slot_title_matches", lambda img, slot, key: False)
    with pytest.raises(fm.FormationWriteError, match="回读还差"):
        fm.write_memory(dev, plan, make_picker=None)


def test_write_memory_initial_read_confirms_title_so_correct_slot_is_not_rewritten(monkeypatch):
    """90c9da8 / 9580c0c（#450）：重开时读现状也要按卡名认——卡面缺图的那格其实已经写对，不认的话会当缺卡再选一次。"""
    chosen = [{"card_id": f"p_card-02-men-2_00{i}", "cell": [i, 0], "key": "k"} for i in range(1, 5)]
    plan = {"memory": {"set": 20, "chosen": chosen}}
    page = [{"slot": i, "card": c, "known": i != 1, "empty": False}
            for i, c in enumerate(["men-2_001", "act-1_022", "men-2_003", "men-2_004"])]  # fmt: skip
    monkeypatch.setattr(fm, "read_memory_icons", lambda img: page)
    calls = []
    monkeypatch.setattr(fm, "fix_memory", lambda dev, plan, **kw: calls.append(1) or [{"slot": 1}])
    monkeypatch.setattr(fm, "slot_title_matches", lambda img, slot, key: slot == 1 and key == "men-2_002")
    dev = fm.Device(shoot=lambda: None, click=None, swipe=None, sleep=lambda s: None)
    assert fm.write_memory(dev, plan, make_picker=None) == [] and calls == []  # 已经都对：不动
