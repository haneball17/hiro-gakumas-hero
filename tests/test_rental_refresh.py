"""租借支援卡多轮刷新（默认 10 次）、冷却重试、player=None 滚动回找与加好友询问文案。"""

from __future__ import annotations

from hiro.produce import rental
from hiro.runtime import opening


def _card_row(name: str, attr: str = "Da", level: int = 60, breaks: int = 4, player: str | None = "p1") -> dict:
    return {
        "player": player,
        "card": {"support_card_id": f"s-{name}", "name": name, "attr": attr, "level": level, "breaks": breaks},
        "center": [360, 600],
    }


def test_default_rental_refreshes_is_ten(monkeypatch):
    monkeypatch.delenv("HIRO_RENTAL_REFRESHES", raising=False)  # 不依赖跑测试时的环境（CodeRabbit #228）
    assert rental._env_int("HIRO_RENTAL_REFRESHES", 10, minimum=0) == 10
    monkeypatch.setenv("HIRO_RENTAL_REFRESHES", "7")
    assert rental._env_int("HIRO_RENTAL_REFRESHES", 10, minimum=0) == 7
    monkeypatch.setenv("HIRO_RENTAL_REFRESHES", "bad")
    assert rental._env_int("HIRO_RENTAL_REFRESHES", 10, minimum=0) == 10
    monkeypatch.setenv("HIRO_RENTAL_REFRESHES", "-3")
    assert rental._env_int("HIRO_RENTAL_REFRESHES", 10, minimum=0) == 0


def _exhaust(monkeypatch, *, fallback):
    """两页一直只有 Vi 卡、打分一张都打不上：数一共点了几次刷新。"""
    # 模块值按进程启动时的环境算好：这里固定成缺省的 10，不依赖跑测试时的 HIRO_RENTAL_REFRESHES
    monkeypatch.setattr(rental, "RENTAL_REFRESHES", 10)
    ctrl = {"decide": [497, 1157], "cancel": [220, 1157], "refresh": [400, 1071]}
    state = {"batch": 0, "refreshes": 0}
    shown: list[str] = []

    class Dev:
        def click(self, *a):
            if list(a) == ctrl["refresh"]:
                state["batch"] += 1
                state["refreshes"] += 1

        def swipe(self, *a):
            pass

        def screenshot(self):
            return None

    monkeypatch.setattr(rental, "device", Dev())
    monkeypatch.setattr(rental, "_ensure_plan_fit", lambda: None)
    monkeypatch.setattr(rental, "progress", shown.append)
    monkeypatch.setattr(rental, "_sleep", lambda s: None)
    monkeypatch.setattr(rental, "_to_top", lambda: None)
    monkeypatch.setattr(
        rental,
        "_rows",
        lambda: {
            "rows": [_card_row(f"vi-{state['batch']}", attr="Vi", player=f"v{state['batch']}")],
            "controls": ctrl,
            "pager": {"page": 1, "pages": 1},
        },
    )
    picked = rental._pick_once("Da", set(), scorer=lambda r: None, fallback=fallback)
    return picked, state["refreshes"], shown


def test_pick_once_refreshes_up_to_ten_times_and_records_exhausted(monkeypatch):
    # 没有退路（fallback=None）：照旧最多刷 10 次
    picked, refreshes, _shown = _exhaust(monkeypatch, fallback=None)
    assert picked is None
    assert refreshes == 10
    assert rental.last_failure() == {"reason": "no_card", "refreshes": 10, "max_refreshes": 10}


def test_pick_once_with_fallback_refreshes_ten_times_in_plain_words(monkeypatch):
    # N102：有退路（对应类型等级最高）时也刷满 10 次再退（用户 12-15 定「最好还是十次」）；进度说白话，不写「4-2」
    picked, refreshes, shown = _exhaust(monkeypatch, fallback=lambda attr: attr == "Da")
    assert picked is None  # 列表里只有 Vi，退路（Da 等级最高）也选不到
    assert refreshes == 10
    assert rental.last_failure() == {"reason": "no_card", "refreshes": 10, "max_refreshes": 10}
    assert shown and not any("4-2" in t for t in shown)
    assert "租借：没找到推荐的卡，换一批再找（第 1/10 次）" in shown


def test_pick_once_finds_card_after_multiple_refreshes_and_cooldown(monkeypatch):
    monkeypatch.setattr(rental, "RENTAL_REFRESHES", 10)  # 不依赖进程环境里的 HIRO_RENTAL_REFRESHES
    ctrl = {"decide": [497, 1157], "cancel": [220, 1157], "refresh": [400, 1071]}
    state = {"batch": 0, "refresh_clicks": 0, "cooldown_left": 1, "sleeps": []}

    class Dev:
        def click(self, *a):
            if list(a) == ctrl["refresh"]:
                state["refresh_clicks"] += 1
                if state["cooldown_left"] > 0:
                    state["cooldown_left"] -= 1  # 第一次点刷新还在冷却，列表不变
                    return
                state["batch"] += 1

        def swipe(self, *a):
            pass

        def screenshot(self):
            return None

    monkeypatch.setattr(rental, "device", Dev())
    monkeypatch.setattr(rental, "_ensure_plan_fit", lambda: None)
    monkeypatch.setattr(rental, "progress", lambda why: None)
    monkeypatch.setattr(rental, "_sleep", lambda s: state["sleeps"].append(s))
    monkeypatch.setattr(rental, "_to_top", lambda: None)
    monkeypatch.setattr(rental, "_list_still_open", lambda: False)

    def read_rows():
        b = state["batch"]
        row = (
            _card_row("target-da", attr="Da", player="friend-ok")
            if b >= 6
            else _card_row(f"vi-{b}", attr="Vi", player=f"p{b}")
        )
        return {"rows": [row], "controls": ctrl, "pager": {"page": 1, "pages": 1}}

    monkeypatch.setattr(rental, "_rows", read_rows)
    assert rental._pick_once("Da", set(), scorer=lambda r: 100.0 if r["card"]["attr"] == "Da" else None) == "target-da"
    assert state["batch"] == 6
    assert state["refresh_clicks"] == 7  # 含 1 次冷却重试
    assert rental.REFRESH_COOLDOWN_WAITS[0] in state["sleeps"]


def test_pick_once_scrolls_and_refinds_when_all_player_names_are_none(monkeypatch):
    """回归 11-29 Mac G1r7：所有行 player OCR 都是 None 时，按卡身份区分屏，不误判滑到底/顶。"""
    rows = [
        _card_row("c0", attr="Da", level=50, player=None),
        _card_row("gununu", attr="Da", level=60, breaks=4, player=None),
        _card_row("c2", attr="Vi", level=55, player=None),
        _card_row("c3", attr="Vo", level=50, player=None),
        _card_row("c4", attr="Vi", level=45, player=None),
    ]
    state = {"pos": 0, "clicked": []}

    class Dev:
        def click(self, *a):
            state["clicked"].append(a)

        def swipe(self, x1, y1, x2, y2, *a):
            if y1 > y2:
                state["pos"] = min(state["pos"] + 1, len(rows) - 2)
            else:
                state["pos"] = max(state["pos"] - 1, 0)

        def screenshot(self):
            return None

    monkeypatch.setattr(rental, "device", Dev())
    monkeypatch.setattr(rental, "_ensure_plan_fit", lambda: None)
    monkeypatch.setattr(rental, "progress", lambda why: None)
    monkeypatch.setattr(rental, "_sleep", lambda s: None)
    monkeypatch.setattr(rental, "_list_still_open", lambda: False)
    monkeypatch.setattr(
        rental,
        "_rows",
        lambda: {
            "rows": rows[state["pos"] : state["pos"] + 2],
            "controls": {"decide": [497, 1157], "cancel": [220, 1157]},
            "pager": {"page": 1, "pages": 2, "prev": [233, 533], "next": [485, 533]},
        },
    )

    picked = rental._pick_once("Da", set(), scorer=lambda r: 1355.0 if r["card"]["name"] == "gununu" else 900.0)
    assert picked == "gununu"
    assert state["clicked"][-1] == (497, 1157)


def test_rental_blocked_reason_asks_to_follow_friends(monkeypatch):
    plan = {"support": {"rental": {"name": "ぐぬぬぬぬ…………！", "attr": "Da"}}}
    monkeypatch.setattr(rental, "last_failure", lambda: {"reason": "no_card", "refreshes": 10, "max_refreshes": 10})
    msg = opening._rental_blocked_reason(18, plan, "Da", "Da")
    assert "刷新租借列表 10 次" in msg
    assert "ぐぬぬぬぬ…………！" in msg
    assert "关注带目标支援卡的好友后再重试？" in msg

    monkeypatch.setattr(rental, "last_failure", lambda: {"reason": "no_card", "refreshes": 0, "max_refreshes": 10})
    msg0 = opening._rental_blocked_reason(18, None, "Da", "Da")
    assert "租借列表中未找到可用支援卡（目标：Da）" in msg0
    assert "关注带目标支援卡的好友后再重试？" in msg0

    monkeypatch.setattr(
        rental, "last_failure", lambda: {"reason": "refind_failed", "refreshes": 0, "max_refreshes": 10}
    )
    msg_rf = opening._rental_blocked_reason(18, plan, "Da", "Da")
    assert "租借格未选中目标卡" in msg_rf
    assert "好友" not in msg_rf


def test_mismatch_exhausted_has_its_own_reason(monkeypatch):
    """连续 3 张租到プラン不一致：记 mismatch，文案不再让人去加好友（#228 review）。"""
    monkeypatch.setattr(rental, "_pick_once", lambda attr, exclude, scorer, fallback=None: f"卡{len(exclude)}")
    monkeypatch.setattr(rental, "rental_mismatch", lambda: True)
    assert rental.pick_rental() is False
    assert rental.last_failure() == {"reason": "mismatch", "tries": 3}
    why = opening._rental_blocked_reason(7, None, None, "Da")
    assert "プラン不一致" in why and "好友" not in why


def test_rental_blocked_reason_uses_chinese_card_name(monkeypatch):
    """N104：目标卡按卡号查中文名（界面其余地方都用中文卡名），查不到中文才用方案里记的日文名。"""
    from hiro.cli import catalog

    cards = {"s_card-3-0065": {"name": {"ja": "どんな関係なんですか？", "zh": "你们到底是什么关系？"}}}
    monkeypatch.setattr(catalog, "load_supports", lambda: {"cards": cards})
    monkeypatch.setattr(rental, "last_failure", lambda: {"reason": "no_card", "refreshes": 10, "max_refreshes": 10})
    plan = {"support": {"rental": {"support_card_id": "s_card-3-0065", "name": "どんな関係なんですか？", "attr": "Vi"}}}
    msg = opening._rental_blocked_reason(18, plan, "Vi", "Vi")
    assert "（目标：「你们到底是什么关系？」）" in msg
    assert "どんな関係" not in msg

    cards["s_card-3-0065"]["name"]["zh"] = ""
    assert "（目标：「どんな関係なんですか？」）" in opening._rental_blocked_reason(18, plan, "Vi", "Vi")

    monkeypatch.setattr(catalog, "load_supports", lambda: (_ for _ in ()).throw(OSError("没下载")))
    assert "（目标：「どんな関係なんですか？」）" in opening._rental_blocked_reason(18, plan, "Vi", "Vi")
