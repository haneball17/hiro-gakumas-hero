"""TOPS 外部策略示例。只用标准库，stdout 留给 JSON-RPC。"""

import json
import os
import sys
from pathlib import Path


def decide(params):
    path = Path(__file__).with_name("preferences.json")
    if data := os.environ.get("HIRO_PLUGIN_DATA"):
        user = Path(data) / "preferences.json"
        if user.is_file():
            path = user
    prefs = json.loads(path.read_text(encoding="utf-8"))

    page, state = params["page"], params["state"]
    choices = params["kw"]["choices"]
    order = prefs.get(page, [])
    if not isinstance(order, list):
        return None
    for key in order:
        if not isinstance(key, str) or not key:
            continue
        if page == "TOPS_LESSON_SELECT" and key == "lowest":
            bonus = state["bonus_pct"]
            if len(bonus) != 3 or min(bonus) <= 0:
                return None
            key = ["Vo", "Da", "Vi"][bonus.index(min(bonus))]
        for i, option in enumerate(choices):
            if key in option["keys"]:
                return {
                    "action": {"kind": "EventSelect", "args": {"select": i}},
                    "reason": f"偏好匹配 {key}",
                    "source": "plugin",
                }
    return None


def main():
    for line in sys.stdin:
        msg = json.loads(line)
        method = msg["method"]
        if "id" in msg:
            reply = {"jsonrpc": "2.0", "id": msg["id"]}
            try:
                result = None
                if method == "initialize":
                    result = {"ok": True}
                elif method == "produce.decide":
                    result = decide(msg["params"])
                reply["result"] = result
            except (OSError, ValueError, TypeError, KeyError, AttributeError) as exc:
                reply["error"] = {"code": -32000, "message": str(exc)}
            print(json.dumps(reply), flush=True)
        if method == "shutdown":
            break


if __name__ == "__main__":
    main()
