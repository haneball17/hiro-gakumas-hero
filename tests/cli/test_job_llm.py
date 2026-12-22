"""对局里的 LLM 跟着控制台的模型设置走：桌面程序在确认开局时把 HIRO_LLM / OPENAI_* 交给工具层，任务子进程拿到；Key 不落盘、不进事件。"""

import json  # noqa: F401
import time

import pytest

pytestmark = pytest.mark.synthetic

KEY = "sk-test-not-a-real-key-123"


@pytest.fixture
def service(hiro_home):
    yield
    from hiro.cli import client

    client.shutdown()


def _run_selftest(run_cli):
    _, env = run_cli("run", "start", "selftest", "--seconds", "1")
    _, env = run_cli("confirm", env["data"]["pending"]["id"])
    job = env["data"]["job"]["id"]
    t0 = time.time()
    while time.time() - t0 < 15:
        _, st = run_cli("run", "events", "--job", job)
        if st["data"]["state"] == "done":
            return job, st["data"]["events"]
        time.sleep(0.2)
    raise AssertionError(st)


def test_model_env_reaches_the_job_but_not_disk(run_cli, service, hiro_home, monkeypatch):
    monkeypatch.setenv("HIRO_LLM", "openai:deepseek-chat")
    monkeypatch.setenv("OPENAI_BASE_URL", "https://api.deepseek.com")
    monkeypatch.setenv("OPENAI_API_KEY", KEY)
    _job, events = _run_selftest(run_cli)
    logs = [e["text"] for e in events if e["type"] == "log"]
    assert "llm=openai:deepseek-chat base=https://api.deepseek.com key=set" in logs
    from hiro.cli import client

    client.shutdown()
    for p in hiro_home.rglob("*"):
        if p.is_file():
            if p.name == "service.lock":
                # Windows 上 msvcrt 字节锁在进程完全退出前阻止读取（锁文件只存占位字节，不存密钥）
                deadline = time.time() + 5
                while time.time() < deadline:
                    try:
                        data = p.read_bytes()
                        break
                    except PermissionError:
                        time.sleep(0.1)
                else:
                    continue
            else:
                data = p.read_bytes()
            assert KEY.encode() not in data, p


def test_llm_off_means_rules_only(hiro_home):
    from hiro.cli.jobs import KINDS, Job

    job = Job(hiro_home, KINDS["hif"], {}, llm_env={"HIRO_LLM": "off"})
    argv = job.kind.argv(job.params, job.dir)
    assert "--no-llm" in argv
    assert "HIRO_LLM" not in job.child_env()
    tower = Job(hiro_home, KINDS["tower"], {"idol": "篠澤広"}, llm_env={"HIRO_LLM": "off"})
    assert "--no-llm" in tower.kind.argv(tower.params, tower.dir)


def test_only_model_variables_are_forwarded(hiro_home):
    from hiro.cli.jobs import KINDS, Job

    job = Job(hiro_home, KINDS["selftest"], {}, llm_env={"HIRO_LLM": "codex", "PATH": "/evil", "PYTHONPATH": "/evil"})
    env = job.child_env()
    assert env["HIRO_LLM"] == "codex" and env["PATH"] != "/evil" and "/evil" not in env["PYTHONPATH"]


def test_llm_off_also_turns_off_screen_rescue(hiro_home, monkeypatch):
    # 终审 2 C1：关了「育成兜底」，认不出画面时的看图兜底（hiro.loop.rescue，只看 HIRO_RESCUE_LLM）也要关，
    # 否则 HIRO_LLM 被删后它退回缺省 claude:sonnet，截图照样发给模型
    from hiro.cli.jobs import KINDS, Job

    monkeypatch.setenv("HIRO_RESCUE_LLM", "1")
    job = Job(hiro_home, KINDS["hif"], {}, llm_env={"HIRO_LLM": "off"})
    assert job.child_env().get("HIRO_RESCUE_LLM") == "0"
    on = Job(hiro_home, KINDS["hif"], {}, llm_env={"HIRO_LLM": "codex"})
    assert on.child_env().get("HIRO_RESCUE_LLM") != "0"
