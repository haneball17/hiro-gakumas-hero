"""hiro settings show / skill list / skill read：通用助手看设置和读 skill（设计 2026-12-04「查询工具」）。"""

import json


def test_settings_show_masks_secrets(run_cli, hiro_home):
    hiro_home.mkdir(parents=True, exist_ok=True)
    (hiro_home / "settings.json").write_text(
        json.dumps(
            {
                "provider": "custom",
                "base_url": "https://x",
                "api_key": "sk-live-123",
                "station_token": "tok-9",
                "nested": {"password": "pw", "ok": 1},
                "permission": "read",
            }
        ),
        encoding="utf-8",
    )
    (hiro_home / "model-keys.json").write_text(json.dumps({"deepseek-api-key": "sk-ds"}), encoding="utf-8")
    code, env = run_cli("settings", "show")
    assert code == 0
    raw = json.dumps(env, ensure_ascii=False)
    assert "sk-live-123" not in raw and "tok-9" not in raw and "sk-ds" not in raw and '"pw"' not in raw
    d = env["data"]
    assert d["settings"]["provider"] == "custom" and d["settings"]["permission"] == "read"
    assert d["settings"]["api_key"] == "***" and d["settings"]["nested"]["password"] == "***"
    assert d["model_keys"] == {"deepseek-api-key": True}


def test_settings_show_without_file(run_cli):
    code, env = run_cli("settings", "show")
    assert code == 0 and env["data"]["settings"] == {}


def _skill(home, name, desc, body="正文"):
    d = home / "agent" / "skills" / name
    d.mkdir(parents=True)
    (d / "SKILL.md").write_text(f"---\nname: {name}\ndescription: {desc}\n---\n\n{body}\n", encoding="utf-8")


def test_skill_list_and_read(run_cli, hiro_home):
    _skill(hiro_home, "diagnose-job", "任务失败怎么查", "先看 job show")
    _skill(hiro_home, "environment", "运行环境怎么查")
    code, env = run_cli("skill", "list")
    assert code == 0
    assert env["data"]["skills"] == [
        {"name": "diagnose-job", "description": "任务失败怎么查"},
        {"name": "environment", "description": "运行环境怎么查"},
    ]
    code, env = run_cli("skill", "read", "diagnose-job")
    assert code == 0 and "先看 job show" in env["data"]["text"]


def test_skill_read_unknown_or_escape(run_cli, hiro_home):
    _skill(hiro_home, "a", "x")
    for name in ("nope", "../a", "a/../../x"):
        code, env = run_cli("skill", "read", name)
        assert code != 0 and env["ok"] is False


# CodeRabbit #373：敏感键下的列表 / 字典也要打码；地址里带的账号密码也不能露
def test_settings_show_masks_nested_and_url_credentials(run_cli, hiro_home):
    hiro_home.mkdir(parents=True, exist_ok=True)
    (hiro_home / "settings.json").write_text(
        json.dumps(
            {
                "api_keys": ["sk-live-1"],
                "keys": {"deepseek": "sk-live-2"},
                "has_key": True,
                "base_url": "https://user:pw-secret@proxy.example.com/v1",
            }
        ),
        encoding="utf-8",
    )
    _, env = run_cli("settings", "show")
    raw = json.dumps(env, ensure_ascii=False)
    for s in ("sk-live-1", "sk-live-2", "pw-secret"):
        assert s not in raw
    d = env["data"]["settings"]
    assert d["has_key"] is True and d["base_url"].startswith("https://") and "proxy.example.com" in d["base_url"]


def test_url_credentials_with_at_in_password(run_cli, hiro_home):
    # CodeRabbit #373 第二轮：密码里带 @ 时也要整段去掉；没有账号密码的地址（查询串里有 @）不动
    hiro_home.mkdir(parents=True, exist_ok=True)
    (hiro_home / "settings.json").write_text(
        json.dumps({"base_url": "https://u:pass@word@proxy.example/v1", "other": "https://proxy.example?next=a@b"}),
        encoding="utf-8",
    )
    _, env = run_cli("settings", "show")
    d = env["data"]["settings"]
    assert "word" not in d["base_url"] and d["base_url"].endswith("proxy.example/v1")
    assert d["other"] == "https://proxy.example?next=a@b"
