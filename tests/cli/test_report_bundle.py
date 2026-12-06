"""hiro report bundle：把出错任务的材料打包成 zip，给出固定格式的 issue 正文和群消息（设计 2026-12-04「整理错误信息」）。"""

import json
import urllib.parse
import zipfile

import cv2
import numpy as np
import pytest

pytestmark = pytest.mark.synthetic  # 画面是测试里现画的


def _job(home):
    d = home / "jobs" / "J9"
    (d / "frames").mkdir(parents=True)
    (d / "job.json").write_text(
        json.dumps(
            {
                "id": "J9",
                "kind": "nia",
                "state": "failed",
                "summary": "N.I.A PRO · 藤田琴音",
                "reason": "SELECT_DRINK：饮料候选都没认出",
                "params": {"idol": "i_card-x"},
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    with open(d / "events.jsonl", "w", encoding="utf-8") as f:
        for i, t in enumerate(
            [
                "开始",
                "OPENAI_API_KEY=sk-live-abcdef123456 不该出现",
                "Authorization: Bearer tok-secret-999",
                "出错停下",
            ],
            1,
        ):
            f.write(json.dumps({"seq": i, "type": "log", "text": t}, ensure_ascii=False) + "\n")
    for i in range(15):
        cv2.imwrite(str(d / "frames" / f"{i:05d}-x.jpg"), np.full((64, 36, 3), i, np.uint8))
    home.joinpath("settings.json").write_text(
        json.dumps({"provider": "custom", "api_key": "sk-in-settings-777"}), encoding="utf-8"
    )


def test_bundle_zip_contents_and_redaction(run_cli, hiro_home):
    _job(hiro_home)
    code, env = run_cli("report", "bundle", "J9")
    assert code == 0
    d = env["data"]
    with zipfile.ZipFile(d["zip"]) as z:
        names = z.namelist()
        assert "job.json" in names and "events.jsonl" in names and "doctor.json" in names and "about.json" in names
        frames = [n for n in names if n.startswith("frames/")]
        assert 0 < len(frames) <= 10 and "frames/00014-x.jpg" in frames  # 只带最后几张
        everything = b"".join(z.read(n) for n in names if not n.startswith("frames/")).decode("utf-8")
    for secret in ("sk-live-abcdef123456", "tok-secret-999", "sk-in-settings-777"):
        assert secret not in everything
    assert "settings.json" not in names  # 设置原文不放，只放打码后的摘要（about.json 里）


def test_bundle_issue_text_and_url(run_cli, hiro_home):
    _job(hiro_home)
    _, env = run_cli("report", "bundle", "J9")
    d = env["data"]
    for part in ("【现象】", "【复现】", "【环境】", "【附件】", "饮料候选都没认出", "N.I.A PRO"):
        assert part in d["issue_body"]
    assert d["issue_title"] and "J9" in d["group_message"]
    q = urllib.parse.parse_qs(urllib.parse.urlparse(d["issue_url"]).query)
    assert d["issue_url"].startswith("https://github.com/matto49/hiro-gakumas-hero/issues/new?")
    assert q["title"][0] == d["issue_title"] and q["body"][0] == d["issue_body"]
    assert "昵称" in d["privacy_note"]


def test_bundle_unknown_job(run_cli):
    code, env = run_cli("report", "bundle", "nope")
    assert code != 0 and env["ok"] is False


def test_bundle_uses_known_keys_and_keeps_json_lines(run_cli, hiro_home):
    # 终审 I5：没有 sk- 前缀的 Key 也要按值打掉；打码后 events.jsonl 每行仍是合法 JSON
    _job(hiro_home)
    (hiro_home / "model-keys.json").write_text(json.dumps({"glm-api-key": "9f3c2a77b1.XYZabc123"}), encoding="utf-8")
    ev = hiro_home / "jobs" / "J9" / "events.jsonl"
    with open(ev, "a", encoding="utf-8") as f:
        f.write(
            json.dumps(
                {"seq": 9, "type": "log", "text": "glm key 9f3c2a77b1.XYZabc123 失效；tokens: 1234"}, ensure_ascii=False
            )
            + "\n"
        )
    _, env = run_cli("report", "bundle", "J9")
    with zipfile.ZipFile(env["data"]["zip"]) as z:
        lines = z.read("events.jsonl").decode("utf-8").splitlines()
    assert all(json.loads(x) for x in lines if x.strip())
    joined = "\n".join(lines)
    assert "9f3c2a77b1.XYZabc123" not in joined and "tokens: 1234" in joined


def test_issue_text_and_link_redacted(run_cli, hiro_home):
    # CodeRabbit #378：出错原因可能带着日志里的密钥；issue 标题 / 正文、群消息和预填链接也要打码（链接一打开就发给 GitHub）
    _job(hiro_home)
    p = hiro_home / "jobs" / "J9" / "job.json"
    j = json.loads(p.read_text(encoding="utf-8"))
    j["reason"] = "模型调用失败：Authorization: Bearer tok-in-reason-42 被拒"
    j["summary"] = "N.I.A · key=sk-in-summary-4242424242"
    p.write_text(json.dumps(j, ensure_ascii=False), encoding="utf-8")
    code, env = run_cli("report", "bundle", "J9")
    assert code == 0
    d = env["data"]
    shown = d["issue_title"] + d["issue_body"] + d["group_message"] + urllib.parse.unquote_plus(d["issue_url"])
    for secret in ("tok-in-reason-42", "sk-in-summary-4242424242"):
        assert secret not in shown
    assert "模型调用失败" in d["issue_body"]


def test_bundle_rewrite_leaves_no_temp_file(run_cli, hiro_home):
    # CodeRabbit #378：重新生成时先写临时文件再换上，中途断了也不会留下半截 zip
    _job(hiro_home)
    run_cli("report", "bundle", "J9")
    code, env = run_cli("report", "bundle", "J9")
    assert code == 0
    files = sorted(p.name for p in (hiro_home / "reports").iterdir())
    assert files == ["issue-J9.zip"]
    assert zipfile.is_zipfile(env["data"]["zip"])


def test_title_redacts_before_cutting(run_cli, hiro_home):
    # CodeRabbit #378：标题只取原因前 40 字；先截再打码会把本机 Key 截成一半、半截认不出来，留在标题、群消息和链接里
    _job(hiro_home)
    key = "Zq9Lm2Xv7Rt4Np8Ks3Hd"  # 本机存的 Key，不像任何常见格式，只能按值认
    hiro_home.joinpath("settings.json").write_text(json.dumps({"provider": "custom", "api_key": key}), encoding="utf-8")
    p = hiro_home / "jobs" / "J9" / "job.json"
    j = json.loads(p.read_text(encoding="utf-8"))
    j["reason"] = "模型调用失败，服务端回了一段很长很长长的报错文字，里面带着 Zq9Lm2Xv7Rt4Np8Ks3Hd 这个值"
    p.write_text(json.dumps(j, ensure_ascii=False), encoding="utf-8")
    cut = j["reason"][:40]
    assert key[:6] in cut and key not in cut  # 用例本身：截断正好落在 Key 中间
    code, env = run_cli("report", "bundle", "J9")
    assert code == 0
    d = env["data"]
    shown = d["issue_title"] + d["group_message"] + urllib.parse.unquote_plus(d["issue_url"])
    assert key[:6] not in shown
