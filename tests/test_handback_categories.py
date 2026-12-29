"""12-15 Windows 偶像之路（job 599f）：考试最后一回合弹「通信エラー / 別の端末でログイン…」，考试循环按 #462 交回主循环，
HandBack 的 category 写成了 "comm_error"，不在 RECOVER_KINDS 里，主循环 _hand_back 记 recover 时 assert 失败，
整个任务以 AssertionError 崩掉，中断层（hiro.runtime.interrupts.comm）根本没机会按回标题规则处理。
交回的 category 是写进 trace 的 recover 类别，必须是 RECOVER_KINDS 之一。"""

import ast
from pathlib import Path

SRC = Path(__file__).resolve().parents[1] / "src" / "hiro"


def _handback_categories():
    for path in sorted(SRC.rglob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            name = getattr(node.func, "id", None) or getattr(node.func, "attr", None)
            if name != "HandBack":
                continue
            for kw in node.keywords:
                if kw.arg == "category":
                    assert isinstance(kw.value, ast.Constant), f"{path}:{node.lineno} category 要写字面量，便于核对"
                    yield f"{path.relative_to(SRC)}:{node.lineno}", kw.value.value


def test_handback_categories_are_recover_kinds():
    from hiro.loop.session import RECOVER_KINDS

    found = list(_handback_categories())
    assert found  # 扫到了（exam 里至少有通信エラー / 日期切换两处）
    bad = [(where, c) for where, c in found if c not in RECOVER_KINDS]
    assert not bad, f"HandBack category 不在 RECOVER_KINDS：{bad}"


def test_handback_default_category_is_recover_kind():
    from hiro.loop.errors import HandBack
    from hiro.loop.session import RECOVER_KINDS

    assert HandBack("x").category in RECOVER_KINDS


def test_exam_comm_error_handback_records_recover(monkeypatch):
    """考试里通信エラー 交回：category 能被 Session.recover 记下（不再 AssertionError）。"""
    from collections import Counter

    from hiro.exec import exam
    from hiro.loop.errors import HandBack
    from hiro.loop.session import Session

    import pytest

    monkeypatch.setattr(exam, "_comm_error_dialog", lambda img: True)
    with pytest.raises(HandBack) as e:
        exam._handle_dialogs(object())
    s = Session.__new__(Session)
    s.recoveries, s.notes = Counter(), []
    Session.recover(s, e.value.category, "考试里弹了通信エラー")
    assert s.recoveries[e.value.category] == 1
