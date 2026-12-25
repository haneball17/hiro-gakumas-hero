"""测试用的外部策略插件：stdin / stdout 一行一条 JSON-RPC 2.0（tests/test_plugins_external.py）。

方法：initialize、echo（原样回 params）、env（回环境变量名）、sleep（睡 params.s 秒再回）、die（直接退出）、
exam.decide（按参数 mode=：缺省回最后一个合法动作的下标；null / oob（越界）/ hidden（带 hidden）/ sleep）、
produce.decide（回 params.kw.reply）、source.read（回一份 {t, fields, hidden}；mode=null 回 null）、
exam.executed 等通知记进 notes= 指的文件、shutdown（回 null 后退出）；其余方法回 null。
参数见下面 ARGS。
"""

import json
import os
import sys
import time

# 参数：starts=<文件>（每次启动追加一行）、mode=<null|oob|hidden|sleep|init_error|noread>、notes=<文件>（记通知）。
# init_error：initialize 回 JSON-RPC 错误；noread：回完 initialize 就不再读输入（测写满管道时的期限）。
# 不用环境变量传：插件进程的环境只带允许列表里的系统变量。
ARGS = dict(a.split("=", 1) for a in sys.argv[1:] if "=" in a)
MODE = ARGS.get("mode", "")
if ARGS.get("starts"):
    with open(ARGS["starts"], "a", encoding="utf-8") as f:
        f.write("start\n")

for line in sys.stdin:
    msg = json.loads(line)
    method, params, mid = msg.get("method"), msg.get("params") or {}, msg.get("id")
    result = None
    if method == "initialize":
        if MODE == "init_error":
            print(json.dumps({"jsonrpc": "2.0", "id": mid, "error": {"code": -1, "message": "不行"}}), flush=True)
            continue
        result = {"ok": True, "notify": ["exam.executed"]}
        if MODE == "noread":
            print(json.dumps({"jsonrpc": "2.0", "id": mid, "result": result}), flush=True)
            time.sleep(60)
    elif method == "echo":
        result = params
    elif method == "env":
        result = sorted(os.environ)
    elif method == "spawn":  # 起一个睡着的子进程，回它的 pid（测超时连子进程一起杀）
        import subprocess

        result = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"]).pid
    elif method == "pgid":
        result = os.getpgid(0) if hasattr(os, "getpgid") else None
    elif method == "sleep":
        time.sleep(float(params.get("s", 5)))
        result = "woke"
    elif method == "die":
        sys.exit(3)
    elif method == "exam.decide":
        mode = MODE
        n = len(params.get("legal") or [])
        if mode == "null":
            result = None
        elif mode == "oob":
            result = {"pick": n + 5}
        elif mode == "sleep":
            time.sleep(10)
        elif mode == "hidden":
            result = {"pick": 0, "reason": "看了种子", "hidden": {"seed": 7}}
        else:
            result = {"pick": n - 1, "reason": "选最后一个"}
    elif method == "produce.decide":
        result = (params.get("kw") or {}).get("reply")
    elif method == "source.read":
        if MODE != "null":
            result = {
                "t": params.get("frame_t"),
                "fields": {"score": 1234},
                "meta": {},
                "hidden": {"deck_order": ["a"]},
            }
    elif mid is None and ARGS.get("notes"):
        with open(ARGS["notes"], "a", encoding="utf-8") as f:
            f.write(json.dumps({"method": method, "params": params}) + "\n")
    elif method == "shutdown":
        print(json.dumps({"jsonrpc": "2.0", "id": mid, "result": None}), flush=True)
        break
    if mid is not None:
        print(json.dumps({"jsonrpc": "2.0", "id": mid, "result": result}), flush=True)
