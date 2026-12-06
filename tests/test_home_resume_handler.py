"""培育中途回到首页（11-29：通信エラー 点リトライ 后游戏重新加载回首页，培育还挂着「プロデュース中 3日目」）：
首页处理器读得到「プロデュース中」就续跑（finish.resume_produce），读不到就不动（照旧停机），不乱点。"""

from types import SimpleNamespace as NS

from hiro.produce.handlers import make_handlers
from hiro.runtime import finish
from hiro.runtime.loop import DONE, STAY


class _Core:
    """HifCore 替身：页面方法都有，这里用不到。"""

    def __getattr__(self, name):
        return lambda *a, **k: None


def _box(x=360, y=1010):
    return NS(center=NS(x=x, y=y))


def _frame(*texts, pos=(360, 1010)):
    return NS(texts=[NS(text=t, rect=_box(*pos)) for t in texts])


def test_home_with_ongoing_produce_resumes(monkeypatch):
    calls = []
    monkeypatch.setattr(finish, "resume_produce", lambda rt: calls.append(rt) or "resumed")
    home = make_handlers(_Core())["home"]
    assert home("rt", _frame("ホーム", "プロデュース中", "3日目"), None) is DONE
    assert calls == ["rt"]


def test_home_without_ongoing_produce_does_nothing(monkeypatch):
    monkeypatch.setattr(finish, "resume_produce", lambda rt: (_ for _ in ()).throw(AssertionError("不该续跑")))
    home = make_handlers(_Core())["home"]
    assert home("rt", _frame("ホーム", "コンテスト"), None) is STAY


def test_home_ignores_similar_words_and_outside_ongoing_box(monkeypatch):
    """「プロデュース編成」「プロデュース開始」「プロデュース報酬」或 Produce.BoxProduceOngoing 区域外的文字绝不误触发续跑。"""
    monkeypatch.setattr(finish, "resume_produce", lambda rt: (_ for _ in ()).throw(AssertionError("不该续跑")))
    home = make_handlers(_Core())["home"]
    for word in ("プロデュース編成", "プロデュース開始", "プロデュース報酬", "プロデュース記念"):
        assert home("rt", _frame(word), None) is STAY
    assert home("rt", _frame("プロデュース中", pos=(360, 200)), None) is STAY
    assert home("rt", _frame("プロデュース中", pos=(50, 1010)), None) is STAY
    assert home("rt", NS(texts=[NS(text="プロデュース中")]), None) is STAY


def test_pitem_customize_page_goes_to_select_pitem():
    """P 道具定制三选一判成 PITEM_CUSTOMIZE 时（模板没认出、OCR 认出「カスタム後を選択」），交给 on_select_pitem，不再没人管。"""
    calls = []

    class Core(_Core):
        def on_select_pitem(self, ctx):
            calls.append("pitem")

    out = make_handlers(Core())["PITEM_CUSTOMIZE"]("rt", _frame(), None)
    assert calls == ["pitem"] and out is DONE


def test_pitem_customize_passes_custom_flag_when_supported():
    calls = []

    class Core(_Core):
        def on_select_pitem(self, ctx, *, custom: bool = False):
            calls.append(custom)

    out = make_handlers(Core())["PITEM_CUSTOMIZE"]("rt", _frame(), None)
    assert calls == [True] and out is DONE
