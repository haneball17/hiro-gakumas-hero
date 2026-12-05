"""密钥打码（终审 I5）：按值替换本机存的 Key（没有 sk- 前缀的也算），再加几条安全的正则；不误伤正常文字、不弄坏 JSON 行。"""

import json

from hiro.cli import redact


def test_known_key_without_sk_prefix_is_replaced(hiro_home):
    hiro_home.mkdir(parents=True, exist_ok=True)
    (hiro_home / "model-keys.json").write_text(json.dumps({"glm-api-key": "9f3c2a77b1.XYZabc123"}), encoding="utf-8")
    out = redact.text("请求失败，key=9f3c2a77b1.XYZabc123 已拒绝", redact.known_secrets(hiro_home))
    assert "9f3c2a77b1.XYZabc123" not in out


def test_json_lines_stay_valid():
    line = json.dumps(
        {"seq": 3, "type": "log", "text": "OPENAI_API_KEY=sk-live-abcdef123456 Authorization: Bearer tok-999"},
        ensure_ascii=False,
    )
    out = redact.text(line, [])
    d = json.loads(out)
    assert "sk-live-abcdef123456" not in d["text"] and "tok-999" not in d["text"]


def test_normal_words_untouched():
    for s in ("tokens: 1234", "hotkey: F5", "input_tokens=5000", "secret garden"):
        assert redact.text(s, []) == s


def test_job_show_events_are_redacted(run_cli, hiro_home):
    d = hiro_home / "jobs" / "J1"
    d.mkdir(parents=True)
    (d / "job.json").write_text(json.dumps({"id": "J1", "state": "failed"}), encoding="utf-8")
    (d / "events.jsonl").write_text(
        json.dumps({"seq": 1, "type": "log", "text": "OPENAI_API_KEY=sk-live-abcdef123456"}) + "\n", encoding="utf-8"
    )
    _, env = run_cli("job", "show", "J1")
    assert "sk-live-abcdef123456" not in json.dumps(env)


def test_job_show_warnings_are_redacted(run_cli, hiro_home):
    d = hiro_home / "jobs" / "J2"
    d.mkdir(parents=True)
    (d / "job.json").write_text(json.dumps({"id": "J2", "state": "failed"}), encoding="utf-8")
    (d / "events.jsonl").write_text(
        json.dumps({"seq": 1, "type": "step", "text": "x", "warnings": ["参数写错：options.x=sk-live-abcdef123456"]})
        + "\n",
        encoding="utf-8",
    )
    _, env = run_cli("job", "show", "J2")
    assert "sk-live-abcdef123456" not in json.dumps(env)
