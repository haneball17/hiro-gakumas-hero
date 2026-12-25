"""外部策略插件（插件市场设计稿 8.1 / 8.2）：advisors.json 发现、进程管理。"""

from __future__ import annotations

import json
import sys
from pathlib import Path

from hiro import plugins
from hiro.plugins_external import ExternalError, ExternalGaveUp, ExternalProcess, ExternalTimeout, external_plugins

import pytest

FAKE = str(Path(__file__).parent / "data" / "fake_plugin.py")


@pytest.fixture(autouse=True)
def _clean():
    plugins.reset()
    yield
    plugins.reset()


def proc(tmp_path: Path, *extra: str) -> ExternalProcess:
    p = ExternalProcess(
        "fake",
        dir=tmp_path,
        command=["${HIRO_PYTHON}", FAKE, *extra],
        home=tmp_path,
        role="advisor",
        log=tmp_path / "plugin-fake.log",
    )
    return p


def test_roundtrip_and_initialize(tmp_path: Path) -> None:
    p = proc(tmp_path)
    try:
        assert p.call("echo", {"x": 1}) == {"x": 1}
        assert p.wants("exam.executed") and not p.wants("exam.not_executed")
        p.notify("exam.executed", {"pick": 0})  # 声明了才发；不回
        assert p.call("echo", {"y": 2}) == {"y": 2}
    finally:
        p.close()
    assert not p.alive()


def test_timeout_kills_process(tmp_path: Path) -> None:
    p = proc(tmp_path)
    try:
        with pytest.raises(ExternalTimeout):
            p.call("sleep", {"s": 5}, timeout=0.5)
        assert not p.alive()
    finally:
        p.close()


def test_crash_restarts_once_then_gives_up(tmp_path: Path) -> None:
    starts = tmp_path / "starts.txt"
    p = proc(tmp_path, f"starts={starts}")
    try:
        with pytest.raises(ExternalError):
            p.call("die")
        assert p.call("echo", {"a": 1}) == {"a": 1}  # 重启一次
        with pytest.raises(ExternalError):
            p.call("die")
        with pytest.raises(ExternalGaveUp):
            p.call("echo", {"a": 2})  # 第三次不起
    finally:
        p.close()
    assert starts.read_text().count("start") == 2


def test_env_filtered(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DEEPSEEK_API_KEY", "x")
    monkeypatch.setenv("GITHUB_TOKEN", "y")
    monkeypatch.setenv("MY_PASSWORD", "z")
    monkeypatch.setenv("HIRO_LLM", "claude:sonnet")
    p = proc(tmp_path)
    try:
        names = p.call("env")
    finally:
        p.close()
    assert not [n for n in names if any(w in n.upper() for w in ("KEY", "SECRET", "TOKEN", "PASSWORD"))]
    assert {"HIRO_HOME", "HIRO_PLUGIN_ID", "HIRO_PLUGIN_DATA", "HIRO_PLUGIN_ROLE"} <= set(names)
    assert "HIRO_LLM" not in names  # 别的 HIRO_* 不带（允许列表，和 Go 的 pluginEnv 同一份）
    assert "PATH" in names


def _advisors_json(home: Path, starts: Path, id: str = "ext-adv") -> None:
    (home / "plugins").mkdir(parents=True, exist_ok=True)
    entry = {
        "id": id,
        "name": "外部出牌",
        "version": "1.0.0",
        "dir": str(home),
        "command": ["${HIRO_PYTHON}", FAKE, f"starts={starts}"],
        "advisors": [
            {"kind": "exam_advisor", "modes": ["hif"]},
            {"kind": "observation_source", "trust": "save", "pages": ["HIF_EXAM"]},
        ],
        "uses_hidden": True,
        "source": "market-community",
    }
    (home / "plugins" / "advisors.json").write_text(json.dumps({"version": 1, "plugins": [entry]}), encoding="utf-8")


def test_discovery_does_not_start_process(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    starts = tmp_path / "starts.txt"
    _advisors_json(tmp_path, starts)
    monkeypatch.setenv("HIRO_HOME", str(tmp_path))
    assert [e["id"] for e in external_plugins(tmp_path)] == ["ext-adv"]
    infos = {i.id: i for i in plugins.available("exam_advisor")}
    assert infos["ext-adv"].origin == "external" and infos["ext-adv"].ok and infos["ext-adv"].version == "1.0.0"
    src = {i.id: i for i in plugins.available("observation_source")}
    assert src["ext-adv"].trust == "save" and src["ext-adv"].pages == ["HIF_EXAM"]
    obj = plugins.get_by_id("exam_advisor", "ext-adv")
    assert obj is not None and getattr(obj, "uses_hidden", False)
    assert not starts.exists()  # 列出来、取到代理都不起进程


def test_registered_id_wins_over_external(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _advisors_json(tmp_path, tmp_path / "starts.txt")
    monkeypatch.setenv("HIRO_HOME", str(tmp_path))

    class Mine:
        id, version = "ext-adv", "9.9.9"

        def on_round_start(self, round_no, context): ...
        def decide(self, state, memory, previews, legal): ...
        def on_round_end(self, result): ...

    plugins.register("exam_advisor", Mine, id="ext-adv")
    info = {i.id: i for i in plugins.available("exam_advisor")}["ext-adv"]
    assert info.origin == "register" and info.version == "9.9.9"
    assert info.warning and "advisors.json" in info.warning


def test_hiro_python_expands_to_running_interpreter(tmp_path: Path) -> None:
    p = proc(tmp_path)
    assert p.argv[0] == sys.executable
