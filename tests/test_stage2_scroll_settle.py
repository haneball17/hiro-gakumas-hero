"""12-08 Windows DMM H.I.F：换卡阶段 2 翻屏找到要换的卡就点，列表到底回弹，连着 3 次选中别的卡、绕回阶段 1，看门狗停机。"""

from hiro.produce import card_ops


def _env(monkeypatch, frames):
    seq = list(frames)
    monkeypatch.setattr(card_ops, "_sleep", lambda s: None)
    monkeypatch.setattr(card_ops, "device", type("D", (), {"screenshot": staticmethod(lambda: "img")})())

    def read(img, area):
        return {"cards": seq.pop(0) if seq else []}

    return read


def _card(cid, y, up=1, x=434):
    return {"card_id": cid, "upgrade": up, "center": [x, y], "name": cid}


T = "p_card-00-men-1_005"  # 気合十分！


def test_settle_follows_bounce_then_taps_stable_position(monkeypatch):
    """找到时在 y=1100（滑过头），回弹后两帧都在 y=992：点 992。"""
    read = _env(monkeypatch, [[_card(T, 992)], [_card(T, 992)]])
    got = card_ops._settle_target("area", _card(T, 1100), read)
    assert got is not None and got["center"] == [434, 992]


def test_settle_already_still(monkeypatch):
    read = _env(monkeypatch, [[_card(T, 1100)]])
    assert card_ops._settle_target("area", _card(T, 1100), read)["center"] == [434, 1100]


def test_settle_never_still_uses_last_seen_position(monkeypatch):
    """一直在动 / 时有时无（12-08 第三次续跑）：不放弃，用最后看到的位置点，点后详情栏核对和改点重试兜底。"""
    read = _env(monkeypatch, [[_card(T, 900)], [], [_card(T, 700)]])
    assert card_ops._settle_target("area", _card(T, 1100), read)["center"] == [434, 700]


def test_settle_never_seen_again_uses_found_position(monkeypatch):
    read = _env(monkeypatch, [[], [], []])
    assert card_ops._settle_target("area", _card(T, 1100), read)["center"] == [434, 1100]


def test_settle_ignores_other_upgrade_of_same_card(monkeypatch):
    """同 card_id 另一份强化次数不同：不当成目标。"""
    read = _env(monkeypatch, [[_card(T, 992, up=0)], [_card(T, 992, up=0)], [_card(T, 992, up=0)]])
    assert card_ops._settle_target("area", _card(T, 1100, up=1), read)["center"] == [
        434,
        1100,
    ]  # 别的强化不算：用找到时的位置
