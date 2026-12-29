"""12-08 筱泽広选拔续跑：选卡交给 Codex，Codex 连不上（WebSocket 被拒、一直 Reconnecting），同步干等满 120 秒超时，
这 2 分钟里一句日志都没有，看起来像卡死，暂停也要等它结束。之后每次调用 LLM 都会再等 120 秒。

hiro.brain.llm.Metered（所有适配器的统一包装）：调用前后各记一行；一次调用慢失败（≥ SLOW_FAIL_S 才失败，超时 / 网络）后
COOLDOWN_S 内的调用直接返回失败、不再干等（各调用方照常走兜底），冷却过了再真问。"""

import logging

from hiro.brain import llm
from hiro.loop import rescue

import numpy as np
import pytest


class _Clock:
    def __init__(self):
        self.now = 1000.0

    def monotonic(self):
        return self.now


class _Inner:
    """假适配器：按序返回 (data, error, seconds)，每次调用推进时钟 seconds 秒。"""

    name, model = "codex-cli", None

    def __init__(self, clock, results):
        self.clock, self.results, self.calls = clock, list(results), 0

    def ask_json(self, system, user):
        self.calls += 1
        data, error, seconds = self.results.pop(0)
        self.clock.now += seconds
        return llm.LLMResult(data, "", seconds, error, self.name, self.model)

    def ask_json_image(self, system, user, image_jpeg):
        return self.ask_json(system, user)


@pytest.fixture
def clock(monkeypatch):
    c = _Clock()
    monkeypatch.setattr(llm.time, "monotonic", c.monotonic)
    return c


def test_slow_failure_cools_down_then_retries(clock):
    inner = _Inner(clock, [(None, "timeout", 120.0), ({"ok": 1}, None, 5.0)])
    m = llm.Metered(inner, "decision")
    assert m.ask_json("s", "u").error == "timeout" and inner.calls == 1
    clock.now += 30
    r = m.ask_json("s", "u")  # 冷却中：不调适配器、立刻失败
    assert inner.calls == 1 and r.data is None and "冷却" in r.error and r.seconds == 0
    assert m.ask_json_image("s", "u", b"").data is None and inner.calls == 1
    clock.now += llm.COOLDOWN_S
    assert m.ask_json("s", "u").data == {"ok": 1} and inner.calls == 2


def test_rescue_adapter_does_not_cool_down(clock):
    """卡兜底在后台线程里问、不挡主循环，自己按 RESCUE_EVERY 重问：超时一次后下一次要真问到、点下去
    （冷却的话重问全是瞬间失败，3 次就放弃画面，12-08 GIFT 那样 180 秒停机）。"""
    inner = _Inner(clock, [(None, "timeout", 62.0), ({"action": "tap_blank"}, None, 5.0)])
    img = np.full((1280, 720, 3), 90, np.uint8)
    clicks = []
    r = rescue.Rescuer(llm.Metered(inner, "rescue"), ocr=lambda i: [], shoot=lambda: img,
                       click=lambda x, y: clicks.append((x, y)), sleep=lambda s: None, clock=clock.monotonic,
                       out_dir=None, enabled=True)  # fmt: skip
    for _ in range(4):
        if r.due(100, img=img):
            r.tick(img, {})
        if clicks:
            break
        clock.now += rescue.RESCUE_EVERY
    assert inner.calls == 2 and clicks and r.gave_up is None


def test_fast_failure_and_unparseable_reply_do_not_cool_down(clock):
    """立刻失败（找不到 codex、退出码）不花时间，不冷却；回复了但读不出 JSON 说明 LLM 通着，也不冷却。"""
    inner = _Inner(clock, [(None, "exit 1: boom", 0.5), (None, llm.NO_JSON, 40.0), ({"ok": 1}, None, 5.0)])
    m = llm.Metered(inner, "decision")
    m.ask_json("s", "u")
    m.ask_json("s", "u")
    assert m.ask_json("s", "u").data == {"ok": 1} and inner.calls == 3


def test_logs_before_and_after_call(clock, caplog):
    """同步等 LLM 时日志里要看得出在等什么（原来 2 分钟一句都没有）。"""
    inner = _Inner(clock, [(None, "timeout", 120.0)])
    m = llm.Metered(inner, "decision")
    with caplog.at_level(logging.INFO, logger="hiro.brain.llm"):
        m.ask_json("s", "u")
    text = caplog.text
    assert "问 LLM" in text and "codex-cli" in text and "timeout" in text and "120" in text


def test_logs_when_cooldown_ends(clock, caplog):
    inner = _Inner(clock, [(None, "timeout", 120.0), ({"ok": 1}, None, 5.0)])
    m = llm.Metered(inner, "decision")
    m.ask_json("s", "u")
    clock.now += llm.COOLDOWN_S
    with caplog.at_level(logging.INFO, logger="hiro.brain.llm"):
        m.ask_json("s", "u")
    assert "冷却结束" in caplog.text
