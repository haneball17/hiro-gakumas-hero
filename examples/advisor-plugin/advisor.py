"""示例外部策略插件（初星助手插件市场，docs/plugins.md「外部策略插件」）。

hiro 用到它时才起这个进程：stdin / stdout 一行一条 JSON-RPC 2.0。只用标准库，用 hiro 自己的 Python 跑
（plugin.json 的 command 写 ${HIRO_PYTHON}），不能往那个环境里装东西。print 调试信息请写 stderr（hiro 记进 trace 目录的
plugin-<id>.log），stdout 只能写回复。
"""

from __future__ import annotations

import json
import sys


def initialize(params):
    # params：role、contracts（契约版本，如 "1.3"）、hiro_version。notify 里列要收的通知。
    return {"ok": True, "notify": ["exam.executed", "exam.not_executed"]}


def exam_decide(params):
    # params：state（BattleState 公开字段）、memory、previews、legal（Action 列表）。回 legal 的下标，或 None = 交回内置。
    legal = params.get("legal") or []
    if not legal:
        return None
    return {"pick": 0, "reason": "示例插件：总选第一个合法动作"}


def produce_decide(params):
    # params：page、state、n_options、kw。回 Decision 字典，或 None = 交回内置决策器。
    if params.get("page") != "STUDY" or not params.get("n_options"):
        return None
    return {
        "action": {"kind": "EventSelect", "args": {"select": 0}},
        "reason": "示例插件：授業总选第一项",
        "source": "rule",
    }


HANDLERS = {
    "initialize": initialize,
    "exam.decide": exam_decide,
    "produce.decide": produce_decide,
    # 这些只要回个 null：exam.round_start / exam.round_end / produce.begin / produce.end
}


def main() -> None:
    for line in sys.stdin:
        try:
            msg = json.loads(line)
        except json.JSONDecodeError:
            continue
        method, mid = msg.get("method"), msg.get("id")
        if method == "shutdown":
            if mid is not None:
                print(json.dumps({"jsonrpc": "2.0", "id": mid, "result": None}), flush=True)
            return
        if mid is None:  # 通知（exam.executed 等），不回
            print(f"通知 {method} {msg.get('params')}", file=sys.stderr, flush=True)
            continue
        try:
            fn = HANDLERS.get(method)
            reply = {"jsonrpc": "2.0", "id": mid, "result": fn(msg.get("params") or {}) if fn else None}
        except Exception as e:  # noqa: BLE001  出错回 error，hiro 这一步交回内置
            reply = {"jsonrpc": "2.0", "id": mid, "error": {"code": -32000, "message": f"{type(e).__name__}: {e}"}}
        print(json.dumps(reply, ensure_ascii=False), flush=True)


if __name__ == "__main__":
    main()
