"""N74：回忆扫描中途游戏弹「日付変更 / データ更新」（只有「タイトルへ」）：原来选择页被盖住，扫描按「选择页不见了 / 不在选择页」
报错或停下（还说「编成可能被改」）。#434 只接住了收尾回首页那一下，#551（N311）只接住了进编成菜单那一下。
现在：扫描停下时画面上是这种框，就回标题进首页、重新打开同一个空编成的回忆选择页，没读完的片接着扫（最多 FORCED_TITLE_RETRIES 次）；
框盖在上面时不去盲点恢复排序 / キャンセル，最后恢复的是扫描前原来的排序。"""

from hiro import memory_scan
from hiro.produce import formation_menu as fm

import pytest


class P:
    def __init__(self):
        self.t, self.log = 0.0, []
        self.formation_may_have_changed = False

    def clock(self):
        return self.t

    def cancel(self):
        self.log.append("cancel")
        return True


@pytest.fixture
def fakes(monkeypatch):
    """dialog["on"] 为真时画面上盖着日付変更框；broken 里的片第一次扫时被框打断（scan 抛「不在回忆选择页」）。"""
    from hiro.produce import memory_filter, memory_picker

    p = P()
    dialog = {"on": False}
    broken: dict[str, str] = {}
    monkeypatch.setattr(memory_filter, "read_state", lambda pk: (pk.log.append("read"), {"sort": "アイドル"})[1])
    monkeypatch.setattr(memory_filter, "apply_slice", lambda pk, k: pk.log.append(f"apply {k}"))
    monkeypatch.setattr(
        memory_filter, "restore", lambda pk, st, **kw: (pk.log.append(f"restore {st['sort']}"), True)[1]
    )
    monkeypatch.setattr(memory_filter, "close_popup", lambda pk: None)

    def fake_scan(pk, out, **kw):
        key = pk.log[-1].split()[-1]
        pk.log.append(f"scan {key}")
        how = broken.pop(key, None)
        if how == "raise":
            dialog["on"] = True
            raise RuntimeError("不在回忆选择页")
        if how == "closed":  # 列表底时选择页「被关了」（其实是被框盖住）
            dialog["on"] = True
            return {
                "entries": [],
                "complete": False,
                "new": None,
                "stopped": None,
                "picker_closed": True,
                "aborted": "x",
            }
        return {"entries": [{"card": {"card_id": key}}] * 2, "complete": True, "new": 1, "stopped": None}

    monkeypatch.setattr(memory_picker, "scan", fake_scan)
    monkeypatch.setattr(memory_scan, "_sort_confirmed", lambda pk: (True, ""))
    return p, dialog, broken


def _run(p, dialog, tmp_path, *, recover_ok=True, recover_log=None):
    def run(keys, state):
        return memory_scan.scan_slices(p, keys, tmp_path, known_for=lambda k: None, plan_of=lambda c: None,
                                       state=state, forced_title=lambda: dialog["on"])  # fmt: skip

    def recover():
        (recover_log if recover_log is not None else []).append("recover")
        p.log.append("recover")
        dialog["on"] = not recover_ok
        return recover_ok

    return memory_scan.scan_slices_recovering(run, KEYS, picker=p, recover=recover)


KEYS = ["sense:hif", "common:hif", "logic:hif"]


def test_date_change_mid_scan_recovers_and_continues(fakes, tmp_path):
    p, dialog, broken = fakes
    broken["common:hif"] = "raise"
    out = _run(p, dialog, tmp_path)
    assert out["complete"] is True
    assert [s["key"] for s in out["slices"]] == KEYS and all(s["complete"] for s in out["slices"])
    # 框盖着时不恢复排序、不点キャンセル；重开后不再读一次排序（最后恢复的是扫描前的「アイドル」）
    assert p.log == ["read", "apply sense:hif", "scan sense:hif", "apply common:hif", "scan common:hif", "recover",
                     "apply common:hif", "scan common:hif", "apply logic:hif", "scan logic:hif",
                     "restore アイドル", "cancel"]  # fmt: skip
    assert "sort_state" not in out


def test_picker_closed_by_dialog_is_not_formation_changed(fakes, tmp_path):
    """选择页「被关了」其实是被框盖住：恢复后不再按「编成可能被改」停下。"""
    p, dialog, broken = fakes
    broken["common:hif"] = "closed"
    out = _run(p, dialog, tmp_path)
    assert out["complete"] is True and out["formation_may_have_changed"] is False
    assert p.formation_may_have_changed is False
    assert [s["key"] for s in out["slices"]] == KEYS and all(s["complete"] for s in out["slices"])


def test_recover_failed_reports_date_change(fakes, tmp_path):
    p, dialog, broken = fakes
    broken["common:hif"] = "raise"
    out = _run(p, dialog, tmp_path, recover_ok=False)
    assert out["complete"] is False and out["date_change_failed"]
    assert out["formation_may_have_changed"] is False and p.formation_may_have_changed is False
    assert [s["key"] for s in out["slices"]] == ["sense:hif"] and "common:hif" in out["pending"]


def test_without_dialog_errors_still_raise(fakes, tmp_path):
    p, _dialog, broken = fakes
    broken["common:hif"] = "raise"
    dialog_off = {"on": False}

    def run(keys, state):
        return memory_scan.scan_slices(p, keys, tmp_path, known_for=lambda k: None, plan_of=lambda c: None,
                                       state=state, forced_title=lambda: dialog_off["on"])  # fmt: skip

    with pytest.raises(RuntimeError, match="不在回忆选择页"):
        memory_scan.scan_slices_recovering(run, KEYS, picker=p, recover=lambda: True)


def test_recoveries_are_capped(fakes, tmp_path):
    p, dialog, broken = fakes
    tries = []

    def run(keys, state):
        broken[keys[0]] = "raise"  # 每次一开扫就被框打断
        return memory_scan.scan_slices(p, keys, tmp_path, known_for=lambda k: None, plan_of=lambda c: None,
                                       state=state, forced_title=lambda: dialog["on"])  # fmt: skip

    def recover():
        tries.append(1)
        dialog["on"] = False
        return True

    out = memory_scan.scan_slices_recovering(run, KEYS, picker=p, recover=recover)
    assert len(tries) == memory_scan.FORCED_TITLE_RETRIES
    assert out["complete"] is False and out["date_change_failed"]


def test_make_recover_needs_same_empty_set():
    p = P()
    where = {"mode": "hif", "set": 3, "used_mode": "hif", "used": 12, "empty": True}
    p.formation_may_have_changed = True
    ok = memory_scan.make_recover(None, p, [], {}, where, open_picker=lambda *a, **k: dict(where))
    assert ok() is True and p.formation_may_have_changed is False
    other = memory_scan.make_recover(None, p, [], {}, where, open_picker=lambda *a, **k: {**where, "used": 13})
    assert other() is False
    not_empty = memory_scan.make_recover(None, p, [], {}, where, open_picker=lambda *a, **k: {**where, "empty": False})
    assert not_empty() is False
    assert memory_scan.make_recover(None, p, [], {}, None, open_picker=lambda *a, **k: dict(where))() is False

    def boom(*a, **k):
        raise fm.FormationWriteError("回标题后没能回到首页")

    assert memory_scan.make_recover(None, p, [], {}, where, open_picker=boom)() is False


def test_forced_title_on_ignores_notice_text():
    dialog = [
        ("日付変更", (200, 520, 520, 560)),
        ("日付が変わりました", (120, 700, 600, 740)),
        ("タイトルへ", (280, 1140, 440, 1180)),
    ]
    assert fm.forced_title_on(dialog)
    notice = [
        ("データ更新のお知らせ", (100, 400, 600, 440)),
        ("タイトルへ", (280, 300, 440, 330)),
    ]  # 按钮不在下半屏：公告里的字
    assert not fm.forced_title_on(notice)


@pytest.mark.parametrize("failed", [True, False])
def test_main_records_degraded_when_recovery_failed(monkeypatch, tmp_path, failed):
    """恢复失败、任务照常退出（0）时，结果里记一条降级「补扫回忆没用上」；恢复成功不记（CodeRabbit #638）。"""
    import sys

    from hiro import outcome

    class Dev:
        def screenshot(self):
            return None

        def tap(self, x, y):
            pass

        def swipe(self, *a, **k):
            pass

    inv = {"slices": [], "complete": False, "restored": True}
    if failed:
        inv["date_change_failed"] = memory_scan.DATE_CHANGE_FAILED
    monkeypatch.setattr(memory_scan, "open_tool_device", lambda: Dev())
    monkeypatch.setattr(memory_scan, "scan_slices_recovering", lambda run, keys, **kw: dict(inv))
    monkeypatch.setattr(memory_scan, "new_in_store", lambda slices: 0)
    monkeypatch.setattr(memory_scan, "resume_enabled", lambda: False)
    got = []
    monkeypatch.setattr(outcome, "degraded", lambda what, why, **kw: got.append((what, why, kw)))
    out = tmp_path / "o.json"
    monkeypatch.setattr(sys, "argv", ["memory_scan", "scan", "--no-calib", "--slices", "sense:hif", "--out", str(out)])
    assert memory_scan.main() == 0
    if failed:
        assert [(w, why) for w, why, _ in got] == [("补扫回忆", memory_scan.DATE_CHANGE_FAILED)]
        assert got[0][2]["fallback"]
    else:
        assert got == []
