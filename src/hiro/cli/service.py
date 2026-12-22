"""hiro 服务：常驻后台进程，跑对局和扫描（同一时间只跑一个）。命令行和桌面程序都是它的客户端。

- 只监听 127.0.0.1，端口随机；HIRO_HOME/service.json 记 {port, token, pid}（权限 600），请求头 X-Hiro-Token 要对得上。
- 接口都是 POST + JSON：/ping /status /start /events /pause /takeover /resume /stop /shutdown。
- 服务重启时，上次没结束的任务标成 lost（子进程跟着服务退了，游戏停在原地，可以 resume 续跑）。

    python -m hiro.cli.service     # 一般不用手动起：命令行发现服务没在跑会自己拉起
"""

from __future__ import annotations

import hmac
import json
import os
import secrets
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from hiro.cli.home import ensure_home
from hiro.cli.jobs import KINDS, LIVE, RESUME_CHAIN, Job, jobs_dir

RECENT = 10
PRODUCE_KINDS = ("hif", "hajime", "nia", "tower")


def _is_our_python(pid: int) -> bool:
    """pid 还活着，而且是一个 python 进程（防 pid 被别的程序复用时误杀）。"""
    import subprocess

    try:
        if sys.platform == "win32":
            out = subprocess.run(
                ["tasklist", "/FI", f"PID eq {pid}", "/FO", "CSV", "/NH"], capture_output=True, text=True, timeout=10
            ).stdout
        else:
            out = subprocess.run(
                ["ps", "-o", "command=", "-p", str(pid)], capture_output=True, text=True, timeout=10
            ).stdout
    except (OSError, subprocess.SubprocessError):
        return False
    return "python" in out.lower()


def _kill_orphan(pid) -> None:
    import signal
    import time

    if not isinstance(pid, int) or pid <= 0 or not _is_our_python(pid):
        return
    try:
        os.kill(pid, signal.SIGTERM)
    except OSError:
        return
    t0 = time.monotonic()
    while time.monotonic() - t0 < 5 and _is_our_python(pid):
        time.sleep(0.1)
    if sys.platform != "win32" and _is_our_python(pid):
        try:  # noqa: SIM105
            os.kill(pid, signal.SIGKILL)
        except OSError:
            pass


class Manager:
    def __init__(self, home: Path):
        self.home = home
        self.lock = threading.Lock()
        self.current: Job | None = None
        self.jobs: dict[str, Job] = {}
        self._mark_lost()

    def _mark_lost(self) -> None:
        for p in jobs_dir(self.home).glob("*/job.json"):
            try:
                rec = json.loads(p.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            if rec.get("state") in LIVE + ("stopping",):
                _kill_orphan(rec.get("pid"))  # 上一个服务的子进程还在点游戏：先停掉，免得两个主循环同时操作
                rec["state"] = "lost"
                p.write_text(json.dumps(rec, ensure_ascii=False), encoding="utf-8")
                (p.parent / "pause.flag").unlink(missing_ok=True)

    def _recent(self) -> list[dict]:
        recs = []
        for p in sorted(jobs_dir(self.home).glob("*/job.json"), reverse=True)[:RECENT]:
            job = self.jobs.get(p.parent.name)
            if job:
                recs.append(job.describe())
                continue
            try:
                recs.append(json.loads(p.read_text(encoding="utf-8")))
            except (OSError, ValueError):
                continue
        return recs

    def _resume_task_hint(self) -> str | None:
        """N150（12-02 Mac）：上一个培育任务停了 / 出错了，游戏里培育多半还在。`run resume` 只管暂停 / 接手中的任务，
        这时要开续打任务；原来只回「没有在跑的任务」，助手就劝用户重新开局（会碰「破棄」）。最近一个任务打完了或不是培育：None。"""
        recs = self._recent()
        last = recs[0] if recs else None
        if not last or last.get("kind") not in RESUME_CHAIN or last.get("state") in (*LIVE, "stopping", "done"):
            return None
        what = (last.get("summary") or last["kind"]).splitlines()[0]
        cmd = f"hiro run start {last['kind']} --command resume"
        if last["kind"] == "hif" and (mode := (last.get("params") or {}).get("mode")):
            cmd += f" --mode {mode}"  # H.I.F 本战不带 --mode main 会按选拔续打（CodeRabbit #303）
        return (
            f"上一局「{what}」已经停了（{last.get('state')}）。游戏里这局培育还在的话，用 {cmd} "
            "开续打任务接着打；不要重新开局：游戏里有进行中的培育，新开会碰到「破棄」"
        )

    def status(self) -> dict:
        cur = self.current if self.current and self.current.state in LIVE + ("stopping",) else None
        return {"current": cur.describe() if cur else None, "recent": self._recent()}

    def start(self, kind: str, params: dict, llm_env: dict | None = None) -> dict:
        if kind not in KINDS:
            return _err("bad_args", f"没有这种任务：{kind}", "可选：" + "、".join(KINDS))
        dev_opt = str(params.get("device") or os.environ.get("HIRO_DEVICE") or "").strip().lower()
        if sys.platform == "win32" and dev_opt not in ("mumu", "adb", "leidian", "maatools"):
            from hiro.devices.dmm_components import PendingVerificationBlockedError, assert_dmm_tasks_allowed

            try:
                assert_dmm_tasks_allowed(self.home)
            except PendingVerificationBlockedError as e:
                return _err("dmm_pending_verify", str(e), "请先完成 DMM 组件验证或回滚")
        with self.lock:
            cur = self.current
            if cur and cur.state in LIVE + ("stopping",):
                return _err(
                    "busy",
                    f"已经有任务在跑：{cur.kind.summary(cur.params)}",
                    "同一时间只能跑一个对局或扫描；等它结束，或 hiro run stop",
                )
            job = Job(self.home, KINDS[kind], params, on_exit=self._exited, llm_env=llm_env)
            self.jobs[job.id] = job
            self.current = job
            try:
                job.start()
            except OSError as e:
                job.state = "failed"
                job.reason = f"任务没能启动：{e}"
                job.emit("failed", job.reason, reason=job.reason)
                self.current = None
                return _err("start_failed", f"任务没能启动：{e}", "运行 hiro doctor 检查环境")
        return {"ok": True, "data": {"job": job.describe()}}

    def _exited(self, job: Job) -> None:
        self._exited_report(job)
        # 设置「存储空间」：不保存截图时正常结束的删光，再按保留天数 / 自动清理上限清理（用户 11-28）。
        # 放到后台线程：清理要遍历整个 HIRO_HOME、可能删几个 GB，同步跑会卡住结束事件和状态，这期间开不了下一个任务（#215 review）
        ok = job.exit_code == 0 and job.state != "stopping"  # 状态这时还没改

        def clean() -> None:
            try:
                from hiro.cli import storage

                storage.after_job(self.home, job.id, ok)
                storage.prune(self.home)
            except Exception as e:  # noqa: BLE001 清理出错不影响任务
                job.emit("log", f"清理截图没做完：{e}")

        threading.Thread(target=clean, daemon=True).start()

    def _exited_report(self, job: Job) -> None:
        if job.kind.name in PRODUCE_KINDS:  # 对局结束：成绩摘要 + 本局模型用量（在结束事件之前）
            line, exams, hidden, note = "", [], False, ""
            try:
                from hiro.cli import report

                base = report.trace_base(job.id)  # 续打任务按整局（上一段起）算成绩
                segs = report.segments(report.traces_dir(), base)
                if segs:
                    exams = report.exam_scores(base, report.traces_dir())
                    line = report.score_line(exams) or ""
                    hidden = report.uses_hidden(
                        report.traces_dir(), base
                    )  # 插件给过隐藏信息（含种子还原）：战绩单独统计
                    note = report.hidden_note(report.traces_dir(), base) if hidden else ""
                    if line and note:
                        line += f"（{note}）"
                    if farm := report.farm_line(report.traces_dir(), base):  # 刷回忆：这局刷出了什么回忆
                        line = f"{line}；{farm}" if line else farm
            except Exception as e:  # noqa: BLE001 成绩摘要出错不影响任务
                job.emit("log", f"成绩摘要没算出来：{e}")
            usage = None
            try:
                from hiro.usage import report as usage_report

                usage = usage_report.write_job_usage(self.home, job.id)  # 写 jobs/<id>/usage.json
            except Exception as e:  # noqa: BLE001 用量没算出来不影响任务
                job.emit("log", f"本局模型用量没算出来：{e}")
            if line or usage is not None:  # 没有成绩也发（带用量），设计稿 §3
                job.emit("report", line, exams=exams, usage=usage, uses_hidden=hidden, hidden_note=note)
        if job.kind.output:
            try:
                from hiro.cli.scan_ingest import ingest

                ingest(job)
            except ImportError:
                pass

    def _job(self, jid: str | None) -> Job | None:
        if jid:
            return self.jobs.get(jid)
        return self.current

    def events(self, jid: str | None, since: int) -> dict:
        job = self._job(jid)
        if job is None and jid:  # 服务重启前的任务：直接读文件
            root = jobs_dir(self.home)
            matched = (
                next(
                    (d for d in root.iterdir() if d.is_dir() and not d.is_symlink() and d.name == jid),
                    None,
                )
                if root.is_dir()
                else None
            )
            if matched is None:
                return _err("not_found", f"没有这个任务：{jid}", "hiro run status 看最近的任务")
            p = matched / "events.jsonl"
            rec_p = matched / "job.json"
            if not p.is_file():
                return _err("not_found", f"没有这个任务：{jid}", "hiro run status 看最近的任务")
            evs = [e for e in map(json.loads, p.read_text(encoding="utf-8").splitlines()) if e["seq"] >= since]
            state = json.loads(rec_p.read_text(encoding="utf-8")).get("state") if rec_p.is_file() else None
            return {"ok": True, "data": {"job": jid, "state": state, "events": evs}}
        if job is None:
            return _err("no_job", "现在没有任务", "hiro run start 开一个")
        return {"ok": True, "data": {"job": job.id, "state": job.state, "events": job.events(since)}}

    def control(self, action: str, jid: str | None) -> dict:
        job = self._job(jid)
        if (
            job is not None and job.state not in LIVE
        ):  # 有这个任务但已不在跑（停止中 / 已结束）：也记下收到了请求（CodeRabbit #345）
            job.note_control(action, rejected=f"任务状态是 {job.state}，不在运行中")
        if job is None or job.state not in LIVE:
            if action == "resume" and (hint := self._resume_task_hint()):
                return _err("no_job", "现在没有在跑的任务", hint)
            return _err("no_job", "现在没有在跑的任务", "hiro run status 看状态")
        if action in ("pause", "takeover") and not job.kind.pausable:
            job.note_control(action, rejected="这个任务不能暂停或接手，只能停止")
            return _err(
                "not_pausable",
                f"「{job.kind.summary(job.params)}」不能暂停或接手，只能停止",
                "要自己操作就先 hiro run stop（不会放弃培育）",
            )
        job.note_control(action)  # N194：收到就记，事后能分清请求有没有送到
        if action == "pause":
            job.pause("用户暂停", "paused")
        elif action == "takeover":
            job.pause("用户接手：自动操作停在检查点，不再点击", "takeover")
        elif action == "resume":
            job.resume()
        elif action == "stop" and job.request_stop():
            # 先在这里标成停止中、再起线程发信号：原来顺序反过来，进程退得快时 _pump 已写 stopped，
            # 这一行又把它盖回 stopping，任务一直停在「停止中」（CI 上 test_second_job_is_busy 时好时坏就是它）
            threading.Thread(target=job.stop, daemon=True).start()
        return {"ok": True, "data": {"job": job.describe()}}


def _err(code: str, message: str, hint: str = "") -> dict:
    return {"ok": False, "error": {"code": code, "message": message, "hint": hint}}


def make_server(home: Path) -> tuple[ThreadingHTTPServer, str]:
    token = secrets.token_hex(16)
    mgr = Manager(home)

    class H(BaseHTTPRequestHandler):
        def do_POST(self):  # noqa: N802
            if not hmac.compare_digest(self.headers.get("X-Hiro-Token", ""), token):
                return self._send(401, _err("unauthorized", "令牌不对"))
            n = int(self.headers.get("Content-Length") or 0)
            try:
                body = json.loads(self.rfile.read(n) or b"{}")
            except ValueError:
                return self._send(400, _err("bad_request", "请求不是 JSON"))
            path = self.path.strip("/")
            if path == "ping":
                res = {"ok": True, "data": {"pid": os.getpid()}}
            elif path == "status":
                res = {"ok": True, "data": mgr.status()}
            elif path == "start":
                res = mgr.start(body.get("kind", ""), body.get("params") or {}, body.get("llm_env") or {})
            elif path == "events":
                res = mgr.events(body.get("job"), int(body.get("since") or 0))
            elif path in ("pause", "takeover", "resume", "stop"):
                res = mgr.control(path, body.get("job"))
            elif path == "shutdown":
                cur = mgr.current
                if cur and cur.state in LIVE:
                    cur.stop()
                threading.Thread(target=srv.shutdown, daemon=True).start()
                res = {"ok": True, "data": {}}
            else:
                return self._send(404, _err("not_found", f"没有这个接口：{path}"))
            self._send(200, res)

        def _send(self, code: int, obj: dict) -> None:
            body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *a):
            pass

    srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
    srv.daemon_threads = True
    return srv, token


def write_info(home: Path, port: int, token: str) -> Path:
    p = home / "service.json"
    tmp = home / "service.json.tmp"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump({"port": port, "token": token, "pid": os.getpid()}, f)
    os.replace(tmp, p)
    return p


def _images_loop(home: Path) -> None:
    """公开游戏图只补新卡（hiro.game_images_update）：开服务时查一次，之后每小时看一眼、满一天才真去查上游。
    游戏图路径同任务（hiro.cli.paths）；出错只记日志。"""
    import time

    from hiro.cli import paths
    from hiro.game_images_update import update_quietly

    paths.apply_to_process(home)
    while True:
        update_quietly()
        time.sleep(3600)


def main() -> int:
    home = ensure_home()
    from hiro.cli.lock import FileLock

    lock = FileLock(home / "service.lock")  # 整个服务进程一直拿着：同一个 HIRO_HOME 只能有一个服务
    if not lock.acquire(blocking=False):
        print("已经有一个 hiro 服务在跑", file=sys.stderr)
        return 3
    threading.Thread(target=_images_loop, args=(home,), daemon=True).start()
    try:  # 开服务时按设置清理一次（日志天数、7 天截图、总量上限）
        from hiro.cli import storage

        threading.Thread(target=storage.prune, args=(home,), daemon=True).start()
    except Exception:  # noqa: BLE001
        pass
    srv, token = make_server(home)
    info = write_info(home, srv.server_port, token)
    try:
        srv.serve_forever()
    finally:
        try:
            if json.loads(info.read_text(encoding="utf-8")).get("pid") == os.getpid():
                info.unlink()
        except (OSError, ValueError):
            pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
