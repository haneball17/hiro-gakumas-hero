"""hiro 服务：常驻后台进程，跑对局和扫描（同一时间只跑一个）。命令行和桌面程序都是它的客户端。

- 只监听 127.0.0.1，端口随机；HIRO_HOME/service.json 记 {port, token, pid}（权限 600），请求头 X-Hiro-Token 要对得上。
- 接口都是 POST + JSON：/ping /status /start /events /pause /takeover /resume /stop /shutdown。
- 服务重启时，上次没结束的任务标成 lost（子进程跟着服务退了，游戏停在原地，可以 resume 续跑）。

    python -m hiro.cli.service     # 一般不用手动起：命令行发现服务没在跑会自己拉起
"""

from __future__ import annotations

import hmac
import json
import logging
import os
import re
import secrets
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from hiro.cli.home import ensure_home
from hiro.cli.jobs import (
    DEVICE_FIELDS,
    KINDS,
    LIVE,
    RESUME_CHAIN,
    Job,
    chain_main_params,
    check_task_device,
    game_members,
    game_of,
    jobs_dir,
)
from hiro.devices.base import DeviceError

logger = logging.getLogger(__name__)

RECENT = 10
CHAIN_WAIT_S = 30  # 选拔任务收尾（写结束事件 / 状态）最多等这么久再开本战
PRODUCE_KINDS = ("hif", "hajime", "nia", "tower", "tops")


def _is_our_python(pid: int) -> bool:
    """pid 还活着，而且是一个 python 进程（防 pid 被别的程序复用时误杀）。"""
    import subprocess

    try:
        if sys.platform == "win32":
            res = subprocess.run(
                ["tasklist", "/FI", f"PID eq {pid}", "/FO", "CSV", "/NH"],
                capture_output=True,
                text=True,
                errors="replace",
                timeout=10,
            )
        else:
            res = subprocess.run(
                ["ps", "-o", "command=", "-p", str(pid)],
                capture_output=True,
                text=True,
                errors="replace",
                timeout=10,
            )
    except (OSError, subprocess.SubprocessError):
        return False
    return res.returncode == 0 and bool(res.stdout) and "python" in res.stdout.lower()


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
        from hiro.devices.selection import apply_selected

        apply_selected(home)
        self.current: Job | None = None
        self.preview_manual = False
        self.preview_session_file: Path | None = None
        self.jobs: dict[str, Job] = {}
        # 任务编号 → game_of（N126）；任务的 trace 开局后不变，读过就不再读
        self._game_cache: dict[str, tuple[str, int] | None] = {}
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
                rec = json.loads(p.read_text(encoding="utf-8"))
                rec.pop("task_device", None)
                rec["params"] = {k: v for k, v in (rec.get("params") or {}).items() if k not in DEVICE_FIELDS}
                recs.append(rec)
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
        out = {
            "current": cur.describe() if cur else None,
            "recent": self._recent(),
            "preview_manual": self.preview_manual,
        }
        self._mark_games([r for r in (out["current"], *out["recent"]) if r])
        return out

    def _mark_games(self, recs: list[dict]) -> None:
        """N126：一局培育停了再续打会拆成几个任务。给培育任务记录加上 game（这一局的 trace 基名）、segments（这一局按顺序的
        任务编号）、segment（自己是第几段，从 1 数）。第一段可能早掉出「最近 10 个」，见 jobs.game_members。"""
        keys = {r["id"]: k for r in recs if (k := game_of(r))}
        if not keys:
            return
        members = game_members(jobs_dir(self.home), keys, self._game_key)
        for r in recs:
            if (k := keys.get(r["id"])) is not None:
                segs = members[k[0]]
                r.update(game=k[0], segments=segs, segment=segs.index(r["id"]) + 1)

    def _game_key(self, d: Path) -> tuple[str, int] | None:
        if d.name in self._game_cache:
            return self._game_cache[d.name]
        job = self.jobs.get(d.name)
        if job is not None:
            key = game_of({"id": job.id, "kind": job.kind.name, "params": job.params})
        else:
            try:
                rec = json.loads((d / "job.json").read_text(encoding="utf-8"))
            except (OSError, ValueError):
                return None  # 还没写好 / 写到一半：不记缓存，下次再读
            key = game_of(rec) if isinstance(rec, dict) else None
        self._game_cache[d.name] = key
        return key

    def start(
        self,
        kind: str,
        params: dict,
        llm_env: dict | None = None,
        *,
        previous: Job | None = None,
        task_device: dict | None = None,
    ) -> dict:
        if kind not in KINDS:
            return _err("bad_args", f"没有这种任务：{kind}", "可选：" + "、".join(KINDS))
        from hiro.devices.dmm_components import PendingVerificationBlockedError

        with self.lock:
            cur = self.current
            if cur and cur.state in LIVE + ("stopping",):
                return _err(
                    "busy",
                    f"已经有任务在跑：{cur.kind.summary(cur.params)}",
                    "同一时间只能跑一个对局或扫描；等它结束，或 hiro run stop",
                )
            if previous is not None and (cur is not previous or previous.state != "done" or previous.exit_code != 0):
                return _err("stale_chain", "选拔任务已失效", "请核对当前任务")
            try:
                if task_device:
                    params = {**params, **{k: v for k, v in task_device.items() if k in DEVICE_FIELDS}}
                job = Job(self.home, KINDS[kind], params, on_exit=self._exited, llm_env=llm_env)
                if previous is not None and previous.account != job.account:
                    return _err("account_changed", "选拔后账号已变化", "请核对当前账号")
                check_task_device(self.home, job.params)
            except ValueError as e:
                return _err("bad_locale" if "HIRO_DMM_LOCALE" in str(e) else "device_config", str(e), "请核对任务配置")
            except PendingVerificationBlockedError as e:
                return _err("dmm_pending_verify", str(e), "请先完成 DMM 组件验证或回滚")
            except OSError as e:
                return _err("device_config", str(e), "请核对设备配置与组件账本")
            self.jobs[job.id] = job
            self.current = job
            try:
                job.start()
                if job.scrcpy_session_file is not None:
                    self.preview_session_file = job.scrcpy_session_file
                    self.preview_manual = False
            except (OSError, DeviceError, ValueError) as e:
                job.state = "failed"
                job.reason = f"任务没能启动：{e}"
                job.emit("failed", job.reason, reason=job.reason)
                self.current = None
                return _err("start_failed", f"任务没能启动：{e}", "运行 hiro doctor 检查环境")
        return {"ok": True, "data": {"job": job.describe()}}

    def _exited(self, job: Job) -> None:
        self._exited_report(job)
        if (nxt := chain_main_params(job.kind.name, job.params, job.exit_code, job.state)) is not None:
            job.emit("log", "选拔打完了：接着开本战任务（回忆用这局打出的）")
            threading.Thread(target=self._chain_main, args=(job, nxt), daemon=True).start()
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

    def _chain_main(self, job: Job, params: dict) -> None:
        """选拔任务写完结束状态后（start 要求没有在跑的任务）开本战任务。等不到或开不了只记日志：游戏停在本战开始页，人可以手动开。"""
        for _ in range(CHAIN_WAIT_S * 10):
            if job.state not in LIVE + ("stopping",):
                break
            time.sleep(0.1)
        if job.state != "done":  # 收尾那几秒里点了停止（stopped）/ 等不到结束：不开
            job.emit("log", f"选拔任务没有正常结束（{job.state}），不接着开本战")
            return
        res = self.start("hif", params, llm_env=job._llm_env, previous=job)
        if not res.get("ok"):
            why = (res.get("error") or {}).get("message") or str(res)
            logger.warning("选拔后接着开本战没开成：%s", why)
            job.emit("log", f"接着开本战没开成：{why}（游戏停在本战开始页，可以手动开本战）")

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
                    if job.kind.name == "tops":
                        line = report.tops_line(report.tops_results(base, report.traces_dir())) or line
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
            rec_p = p.parent / "job.json"
            evs = [e for e in map(json.loads, p.read_text(encoding="utf-8").splitlines()) if e["seq"] >= since]
            state = json.loads(rec_p.read_text(encoding="utf-8")).get("state") if rec_p.is_file() else None
            return {"ok": True, "data": {"job": jid, "state": state, "events": evs}}
        if job is None:
            return _err("no_job", "现在没有任务", "hiro run start 开一个")
        events = job.events(since)
        return {
            "ok": True,
            "data": {"job": job.id, "state": job.state, "pause_ready": job.pause_ready(), "events": events},
        }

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
            job.pause("请求暂停：等待自动操作停到检查点", "paused")
        elif action == "takeover":
            job.pause("请求接管：等待自动操作停到检查点", "takeover")
        elif action == "resume":
            if job.scrcpy_session_file is not None:
                from hiro.cli.preview import set_takeover
                from hiro.devices.base import DeviceUnavailable

                try:
                    set_takeover(False, job.scrcpy_session_file)
                except (DeviceUnavailable, OSError, EOFError) as exc:
                    job.emit("log", f"无法通知 scrcpy 预览结束接管，仍解除任务暂停：{exc}", control="resume")
            job.resume()
        elif action == "stop" and job.request_stop():
            # 先在这里标成停止中、再起线程发信号：原来顺序反过来，进程退得快时 _pump 已写 stopped，
            # 这一行又把它盖回 stopping，任务一直停在「停止中」（CI 上 test_second_job_is_busy 时好时坏就是它）
            threading.Thread(target=job.stop, daemon=True).start()
        return {"ok": True, "data": {"job": job.describe()}}


_JOB_ID = re.compile(r"[0-9A-Za-z][0-9A-Za-z_-]{0,63}")  # 任务号（20261210-153448-5268）：不收「.」「..」和带斜杠的


def _job_file(home: Path, jid: str, name: str) -> Path | None:
    """jobs/<jid>/<name>。jid 来自请求（CodeQL py/path-injection）：只收任务号的写法，解析后还得在 jobs 目录里，否则 None。"""
    if not isinstance(jid, str) or not _JOB_ID.fullmatch(jid):
        return None
    root = os.path.realpath(jobs_dir(home))
    path = os.path.realpath(os.path.join(root, jid, name))
    if not path.startswith(root + os.sep):
        return None
    return Path(path)


def _err(code: str, message: str, hint: str = "") -> dict:
    return {"ok": False, "error": {"code": code, "message": message, "hint": hint}}


def make_server(home: Path) -> tuple[ThreadingHTTPServer, str]:
    from hiro.bench_bridge.resident import ResidentUINet, use_local

    token = secrets.token_hex(16)
    mgr = Manager(home)
    prepare_start_lock = threading.Lock()
    uinet = ResidentUINet(home)

    class Server(ThreadingHTTPServer):
        def server_close(self):
            uinet.close()
            super().server_close()

    class H(BaseHTTPRequestHandler):
        def do_GET(self):  # noqa: N802
            if not hmac.compare_digest(self.headers.get("X-Hiro-Token", ""), token):
                return self._send(401, _err("unauthorized", "令牌不对"))
            if self.path != "/preview":
                return self._send(404, _err("not_found", "没有这个接口"))
            from hiro.cli.preview import stream

            stream(self, mgr.preview_session_file)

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
            elif path in ("device/list", "device/select", "device/prepare"):
                from hiro.devices import selection

                try:
                    with mgr.lock:
                        if path == "device/list":
                            data = selection.discover()
                        elif path == "device/select":
                            data = selection.select(mgr, body)
                            mgr.preview_session_file = None
                            mgr.preview_manual = False
                        else:
                            if mgr.current is not None and mgr.current.state in (*LIVE, "stopping"):
                                raise ValueError("有任务正在使用设备，请先结束任务再连接游戏")
                            confirm = body.get("confirm_restart") is True
                            data = selection.prepare(confirm_restart=confirm)
                            if confirm and data.get("prepared"):
                                mgr.preview_session_file = None
                                mgr.preview_manual = False
                    res = {"ok": True, "data": data}
                except (ValueError, DeviceError, OSError) as exc:
                    res = _err("device", str(exc))
            elif path == "start":
                res = mgr.start(
                    body.get("kind", ""),
                    body.get("params") or {},
                    body.get("llm_env") or {},
                    task_device=body.get("task_device"),
                )
            elif path == "run/prepare-start":
                args = body.get("args")
                if not isinstance(args, list) or not all(isinstance(arg, str) for arg in args):
                    return self._send(400, _err("bad_request", "开局参数必须是字符串列表"))
                from hiro.cli.main import run

                streaming = False

                def show_preview(update: dict) -> None:
                    nonlocal streaming
                    if not streaming:
                        self.send_response(200)
                        self.send_header("Content-Type", "application/x-ndjson; charset=utf-8")
                        self.end_headers()
                        streaming = True
                    self._write_preview(update)

                # 编成使用进程内共享的选卡参数；不要阻塞 status / events。
                with prepare_start_lock, use_local(uinet):
                    if body.get("preview") is True:
                        code, res = run(["run", "start", *args], on_exam_pending=show_preview)
                    else:
                        code, res = run(["run", "start", *args])
                res["exit"] = code
                if streaming:
                    return self._write_preview(res)
            elif path == "events":
                res = mgr.events(body.get("job"), int(body.get("since") or 0))
            elif path == "exam/uinet/sync":
                uinet.sync()
                res = {"ok": True, "data": {}}
            elif path == "exam/uinet/ready":
                res = {"ok": True, "data": uinet.ready(wait=body.get("wait") is True)}
            elif path == "exam/uinet/decide":
                generation, obs = body.get("generation"), body.get("obs")
                if not isinstance(generation, int) or not isinstance(obs, dict):
                    return self._send(400, _err("bad_request", "缺少 generation 或 obs"))
                res = {"ok": True, "data": uinet.decide(generation, obs)}
            elif path in ("preview/input", "preview/control"):
                from hiro.cli.preview import control, manual_input

                try:
                    with mgr.lock:
                        res = {"ok": True, "data": (manual_input if path == "preview/input" else control)(mgr, body)}
                except (KeyError, TypeError, ValueError, DeviceError, OSError, EOFError) as exc:
                    res = _err("preview_input", str(exc))
            elif path in ("pause", "takeover", "resume", "stop"):
                try:
                    with mgr.lock:
                        res = mgr.control(path, body.get("job"))
                except DeviceError as exc:
                    res = _err("device", str(exc))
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

        def _write_preview(self, obj: dict) -> None:
            self.wfile.write((json.dumps(obj, ensure_ascii=False) + "\n").encode("utf-8"))
            self.wfile.flush()

        def log_message(self, *a):
            pass

    srv = Server(("127.0.0.1", 0), H)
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
        _warm_card_icons(home)  # 卡图补完再建：卡面变了渲染库要重建
        time.sleep(3600)


WARM_TIMEOUT_S = 1800  # 预热子进程最多跑这么久（Mac 约 3 分钟）


def _warm_card_icons(home: Path) -> None:
    """后台把回忆认卡渲染库建好（识别效率 goal 12-08：第一次一键全收集在编成位里白等 3.2 分钟建它，期间没有进度）。
    路径和任务一样：任务的工作目录是 HIRO_HOME/work，库在它下面的 cache/。已是这一版素材的就什么都不做；出错只记日志。
    在子进程里建、调低优先级：在服务进程的线程里建会和处理请求 / 起任务抢 GIL，开服务头几分钟界面和开局都变慢（#491 CI：
    测试里起的服务被拖到起不来任务）。HIRO_WARM_CARD_ICONS=0 不预热（测试缺省关）。"""
    if os.environ.get("HIRO_WARM_CARD_ICONS", "1").strip().lower() in ("0", "off", "false", "no"):
        return
    try:
        from hiro.vision import card_icon_render

        _run_warm(home / "work" / card_icon_render.CACHE)
    except Exception as e:  # noqa: BLE001  后台预热失败不影响服务，任务用到时会自己再建
        logger.warning("回忆认卡渲染库预热失败（任务用到时再建）：%s", e)


def _run_warm(out: Path) -> None:
    """python -m hiro.vision.card_icon_render ensure <out>：低优先级、不弹窗；和任务的协调靠 ensure 里的文件锁。"""
    import subprocess

    import hiro

    work = out.parent.parent
    work.mkdir(parents=True, exist_ok=True)
    out.parent.mkdir(parents=True, exist_ok=True)
    # 子进程 cwd 换到了 work，父进程若靠相对 PYTHONPATH 找到 hiro，子进程会导入失败；把 hiro 所在目录写成绝对路径
    env = dict(os.environ)
    root = str(Path(hiro.__file__).resolve().parent.parent)
    env["PYTHONPATH"] = os.pathsep.join(x for x in (root, env.get("PYTHONPATH", "")) if x)
    log = out.with_name(out.name + ".warm.log")
    kw: dict = {"cwd": str(work), "env": env, "stdout": subprocess.DEVNULL}
    if sys.platform == "win32":
        kw["creationflags"] = subprocess.CREATE_NO_WINDOW | subprocess.BELOW_NORMAL_PRIORITY_CLASS
    # 其他平台在子进程里自己 os.nice（preexec_fn 在多线程的服务进程里不安全）
    with log.open("wb") as err:
        p = subprocess.Popen(
            [sys.executable, "-m", "hiro.vision.card_icon_render", "ensure", str(out)], stderr=err, **kw
        )
        try:
            rc = p.wait(timeout=WARM_TIMEOUT_S)
        except subprocess.TimeoutExpired:
            p.kill()
            p.wait()
            raise
    if rc != 0:
        tail = log.read_text(encoding="utf-8", errors="replace").strip().splitlines()[-5:]
        raise RuntimeError(f"预热子进程退出码 {rc}：" + " | ".join(tail))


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
        srv.server_close()
        try:
            if json.loads(info.read_text(encoding="utf-8")).get("pid") == os.getpid():
                info.unlink()
        except (OSError, ValueError):
            pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
