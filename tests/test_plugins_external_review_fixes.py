"""插件市场终审修复（外部策略插件）：育成不写 pages = 全部页面、服务进程按自己的 HIRO_HOME 找外部插件、超时连子进程一起杀且
插件和任务同一进程组（停任务能带走）、退出时关掉所有插件进程、重启次数按对局清零、列表里转不了的元素占位不错位、
育成 / 数据来源不再双计时。"""

from __future__ import annotations

import contextlib
import json
import os
import sys
import time
from pathlib import Path

from hiro import plugins, plugins_external, strategy
from hiro.brain import plugin_gate
from hiro.contracts.action import Action
from hiro.contracts.decision import Decision
from hiro.plugin_record import RECORD
from hiro.plugins_external import ExternalProcess, make_proxy, use_home
from hiro.plugins_external_proxies import jsonable

import pytest

FAKE = str(Path(__file__).parent / "data" / "fake_plugin.py")


@pytest.fixture(autouse=True)
def _clean(monkeypatch):
    plugins.reset()
    strategy.reset()
    plugin_gate.reset()
    RECORD.reset()
    monkeypatch.delenv("HIRO_STRATEGY_FILE", raising=False)
    yield
    plugins_external.close_all()
    plugins.reset()
    strategy.reset()
    plugin_gate.reset()
    RECORD.reset()


def entry(tmp_path, kind, **decl):
    return {"id": "ext", "name": "外部", "version": "1.0.0", "dir": str(tmp_path), "command": ["${HIRO_PYTHON}", FAKE],
            "advisors": [{"kind": kind, **decl}], "source": "local"}  # fmt: skip


def test_produce_without_pages_takes_all_pages(tmp_path):
    p = make_proxy("produce_advisor", entry(tmp_path, "produce_advisor", modes=["hif"]))
    assert "ACTION_SELECT" in p.pages and p.pages == frozenset(strategy.PRODUCE_PAGES)


def test_service_finds_external_plugins_under_its_home(tmp_path, monkeypatch):
    """服务进程没设 HIRO_HOME（用缺省目录），开局检查 / plugins list 要按它自己的数据目录找外部插件，不报「没装」。"""
    monkeypatch.delenv("HIRO_HOME", raising=False)
    (tmp_path / "plugins").mkdir()
    (tmp_path / "plugins" / "advisors.json").write_text(json.dumps({"plugins": [entry(tmp_path, "exam_advisor")]}))
    assert not [i for i in plugins.available("exam_advisor") if i.id == "ext"]  # 没指明目录：不碰缺省目录（测试隔离）
    plugins.reset()
    with use_home(tmp_path):
        assert [i.origin for i in plugins.available("exam_advisor") if i.id == "ext"] == ["external"]
    from hiro.cli import cmd_plugins

    plugins.reset()
    monkeypatch.setattr("hiro.cli.home.ensure_home", lambda: tmp_path)
    assert [p["id"] for p in cmd_plugins.summary()["plugins"] if p["origin"] == "external"] == ["ext"]


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX 进程组；Windows 用 taskkill /T")
def test_timeout_kills_children_and_stays_in_job_group(tmp_path):
    p = ExternalProcess("fake", dir=tmp_path, command=["${HIRO_PYTHON}", FAKE], home=tmp_path)
    try:
        assert p.call("pgid") == os.getpgid(0)  # 和 hiro 同一进程组：服务停任务（killpg）时一起走
        child = p.call("spawn")
        with pytest.raises(plugins_external.ExternalTimeout):
            p.call("sleep", {"s": 5}, timeout=0.5)
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            try:
                os.kill(child, 0)
            except ProcessLookupError:
                break
            with contextlib.suppress(ChildProcessError):
                os.waitpid(child, os.WNOHANG)
            time.sleep(0.1)
        else:
            pytest.fail("插件超时被杀，它起的子进程还活着")
    finally:
        p.close()


def test_close_all_stops_every_live_plugin(tmp_path):
    p = make_proxy("exam_advisor", entry(tmp_path, "exam_advisor"))
    p.on_round_start(1, {})
    assert p.process.alive()
    plugins_external.close_all()  # atexit 里调的就是它
    assert not p.process.alive()


def test_restart_budget_resets_each_round(tmp_path):
    p = make_proxy("exam_advisor", entry(tmp_path, "exam_advisor"))
    legal = [Action.skip()]
    for _ in range(2):
        p.decide(None, None, None, legal)
        p.process._kill()
    with pytest.raises(plugins_external.ExternalGaveUp):
        p.decide(None, None, None, legal)
    p.on_round_start(2, {})  # 新的一场：重新给两次
    assert isinstance(p.decide(None, None, None, legal), Decision)


def test_jsonable_keeps_list_positions():
    out = jsonable([Action.skip(), object(), float("nan"), {"a": float("inf"), "b": object()}])
    assert out[0]["kind"] == "Skip" and out[1] is None and out[2] is None and out[3] == {"a": None}
    json.dumps(out, allow_nan=False)


def test_produce_gate_does_not_double_time_self_timing_plugins(tmp_path, monkeypatch):
    class SelfTimed:
        id, version, contracts = "st", "1", "1"
        pages = frozenset({"STUDY"})
        enforces_timeout = True

        def begin(self, context): ...
        def end(self, result): ...

        def decide(self, page, state, *, n_options, kw):
            from hiro.contracts.action import ActionKind

            return Decision(Action(ActionKind.EVENT_SELECT, {"select": 0}), reason="x")

    plugins.register("produce_advisor", SelfTimed, id="st")
    cfg = tmp_path / "s.json"
    cfg.write_text(json.dumps({"version": 1, "produce": {"STUDY": "st"}}))
    monkeypatch.setenv("HIRO_STRATEGY_FILE", str(cfg))
    strategy.reset()

    def boom(*a, **k):
        raise AssertionError("自己限时的插件不该再套一层线程计时")

    monkeypatch.setattr(plugin_gate, "call_with_timeout", boom)
    d, why = plugin_gate.produce_decide("STUDY", {}, 2, {}, context=dict, invalid=lambda *a: None)
    assert why is None and d is not None


# ---- 12-07 PR #451 CodeRabbit 复核 ----


def _proc(tmp_path: Path, *args: str) -> ExternalProcess:
    return ExternalProcess("ext", dir=str(tmp_path), command=["${HIRO_PYTHON}", FAKE, *args], home=tmp_path)


def test_initialize_error_kills_process_and_next_call_reinitializes(tmp_path):
    """initialize 回 JSON-RPC 错误：进程要杀掉，不能留着让下次 call 跳过初始化直接发业务请求。"""
    starts = tmp_path / "starts.txt"
    p = _proc(tmp_path, "mode=init_error", f"starts={starts}")
    try:
        with pytest.raises(plugins_external.ExternalError):
            p.call("echo", {"a": 1}, timeout=5)
        assert not p.alive()
        with pytest.raises(plugins_external.ExternalError):
            p.call("echo", {"a": 1}, timeout=5)  # 第二次又重新起、重新初始化（又失败）
        assert starts.read_text().count("start") == 2
    finally:
        p.close()


def test_send_is_bounded_when_plugin_stops_reading(tmp_path):
    """插件不读输入、管道写满：写也受这一步的期限约束，到期杀进程，调用方拿到超时去用内置。"""
    p = _proc(tmp_path, "mode=noread")
    try:
        t0 = time.monotonic()
        with pytest.raises(plugins_external.ExternalTimeout):
            p.call("echo", {"blob": "x" * (4 << 20)}, timeout=1.0)  # 4 MB 远大于管道缓冲
        assert time.monotonic() - t0 < 8 and not p.alive()
    finally:
        p.close()


def test_proxy_skips_modes_it_did_not_declare(tmp_path, monkeypatch):
    """插件只声明了 hif：手改 strategy.json 用全局 exam 键时，初的考试也不问它，交回内置。"""
    monkeypatch.setenv("HIRO_HOME", str(tmp_path))
    e = {"id": "ext", "version": "1", "dir": str(tmp_path), "command": ["${HIRO_PYTHON}", FAKE],
         "advisors": [{"kind": "exam_advisor", "modes": ["hif"]}], "source": "local"}  # fmt: skip
    px = make_proxy("exam_advisor", e)
    legal = [Action.play_card(0), Action.skip()]
    try:
        px.bind(mode="hajime", idol=None)
        assert px.decide({}, None, None, legal) is None and not px.process.alive()  # 没起进程
        px.bind(mode="hif", idol=None)
        d = px.decide({}, None, None, legal)
        assert isinstance(d, Decision) and d.action == legal[-1]
    finally:
        px.close()


def test_proxy_timeout_follows_idol_override(tmp_path, monkeypatch):
    """strategy.json 按偶像给插件写的超时，代理要认（原来只看全局）。"""
    cfg = tmp_path / "s.json"
    cfg.write_text(json.dumps({"version": 1, "timeouts": {"ext": 9}, "idols": {"shro": {"timeouts": {"ext": 0.5}}}}))
    monkeypatch.setenv("HIRO_STRATEGY_FILE", str(cfg))
    strategy.reset()
    e = {"id": "ext", "version": "1", "dir": str(tmp_path), "command": ["${HIRO_PYTHON}", FAKE],
         "advisors": [{"kind": "exam_advisor"}], "source": "local"}  # fmt: skip
    px = make_proxy("exam_advisor", e)
    px.bind(mode="hif", idol="shro")
    assert px._timeout(30.0) == 0.5
    px.bind(mode="hif", idol="fktn")
    assert px._timeout(30.0) == 9
