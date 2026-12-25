"""外部策略插件（插件市场设计稿 docs/ryugi/specs/2026-12-07-plugin-market-design.md 第 8 节）。

初星助手（Go）把能用的（装了、同意了、没被屏蔽的）策略插件写进 HIRO_HOME/plugins/advisors.json；这里读它，
给每个插件声明的每种 kind 生成一个代理（hiro.plugins 的第三个来源 external）。代理创建时只记配置、不起进程，
第一次真用到才起。

进程：stdin / stdout 一行一条 JSON-RPC 2.0（带请求 id），HIRO_PLUGIN_ROLE=advisor。
- 环境：和初星助手（Go 的 pluginEnv）同一份允许列表，只带起程序要的系统变量（PATH、HOME、TEMP…）和 HIRO_HOME、
  HIRO_PLUGIN_ID、HIRO_PLUGIN_DATA、HIRO_PLUGIN_ROLE；模型 Key、别的 HIRO_* 一概不带。工作目录是插件目录；stderr 写到日志文件。
- command 里的 ${HIRO_PYTHON} 换成 hiro 自己的 Python（插件不能往这个环境里装东西）。
- 超时杀进程（连子进程一起），这一步算失败；一段对局里最多起两次，再挂就放弃（ExternalGaveUp）。
"""

from __future__ import annotations

import atexit
import contextlib
import json
import os
import queue
import signal
import subprocess
import sys
import threading
import time
import weakref
from collections.abc import Iterator
from pathlib import Path
from typing import Any

PYTHON_VAR = "${HIRO_PYTHON}"
INIT_TIMEOUT_S = 10.0
DEFAULT_TIMEOUT_S = 30.0
NOTIFY_TIMEOUT_S = 5.0  # 通知不等回复，但写进去也有期限
MAX_STARTS = 2
SECRET_WORDS = ("KEY", "SECRET", "TOKEN", "PASSWORD")


class ExternalError(RuntimeError):
    """插件这一步没给出结果：进程起不来、崩了、回了错误。"""


class ExternalTimeout(ExternalError):
    """插件超时没回（进程已杀掉）。"""


class ExternalGaveUp(ExternalError):
    """这段对局里插件已经起过两次又挂了，不再用。"""


def expand_command(command: list[str]) -> list[str]:
    """${HIRO_PYTHON} 换成正在跑的 hiro 的 Python。"""
    return [a.replace(PYTHON_VAR, sys.executable) for a in command]


# 和初星助手 app/extplugin/ext.go 的 pluginEnv 同一份允许列表：只带起程序要的系统变量（模型 Key、HIRO_* 等一概不带）
PASS_SYSTEM = ("PATH", "HOME", "TMPDIR", "LANG", "LC_ALL", "SYSTEMROOT", "SystemRoot", "SYSTEMDRIVE", "WINDIR", "COMSPEC",
               "PATHEXT", "TEMP", "TMP", "USERPROFILE", "APPDATA", "LOCALAPPDATA")  # fmt: skip


def plugin_env(id: str, home: Path, role: str) -> dict[str, str]:
    env = {k: os.environ[k] for k in PASS_SYSTEM if k in os.environ and not any(w in k.upper() for w in SECRET_WORDS)}
    env.update(
        {
            "HIRO_HOME": str(home),
            "HIRO_PLUGIN_ID": id,
            "HIRO_PLUGIN_DATA": str(Path(home) / "plugin-data" / id),
            "HIRO_PLUGIN_ROLE": role,
            "PYTHONUTF8": "1",
            "PYTHONUNBUFFERED": "1",
        }
    )
    return env


_LIVE: weakref.WeakSet[ExternalProcess] = weakref.WeakSet()  # 起过进程的，退出时一起关（close_all）


def close_all() -> None:
    """关掉这个 hiro 进程起过的所有插件进程（进程退出时 atexit 调；插件不会变成孤儿）。"""
    for p in list(_LIVE):
        with contextlib.suppress(Exception):
            p.close()


atexit.register(close_all)


def _descendants(pid: int) -> list[int]:
    """pid 的子孙进程（POSIX，pgrep -P 一层层找；找不到 pgrep 就只有空表）。"""
    out, todo = [], [pid]
    while todo:
        cur = todo.pop()
        try:
            r = subprocess.run(["pgrep", "-P", str(cur)], capture_output=True, text=True, timeout=5, check=False)
        except (OSError, subprocess.TimeoutExpired):
            break
        kids = [int(x) for x in r.stdout.split() if x.strip().isdigit()]
        out += kids
        todo += kids
    return out


class ExternalProcess:
    """一个外部插件进程（懒启动、线程安全地一问一答）。"""

    def __init__(
        self,
        id: str,
        *,
        dir: Path | str,
        command: list[str],
        home: Path | str,
        role: str = "advisor",
        log: Path | str | None = None,
        hiro_version: str = "",
    ) -> None:
        self.id = id
        self.dir = Path(dir)
        self.argv = expand_command(list(command))
        self.home = Path(home)
        self.role = role
        self.log = Path(log) if log else None
        self.hiro_version = hiro_version
        self.starts = 0
        self.last_error: str | None = None
        self._notify: set[str] = set()
        self._proc: subprocess.Popen[str] | None = None
        self._lines: queue.Queue[str | None] = queue.Queue()
        self._next = 0
        self._lock = threading.Lock()
        _LIVE.add(self)

    def reset_budget(self) -> None:
        """新的一段对局（考试一场开始、育成开始、数据来源开始）：重新给 MAX_STARTS 次启动机会。"""
        self.starts = 0

    # ---- 进程 ----

    def alive(self) -> bool:
        return self._proc is not None and self._proc.poll() is None

    def _start(self) -> None:
        if self.starts >= MAX_STARTS:
            raise ExternalGaveUp(
                f"插件 {self.id} 这段对局里已经起过 {MAX_STARTS} 次又挂了，不再用（{self.last_error or ''}）"
            )
        self.starts += 1
        stderr: Any = subprocess.DEVNULL
        if self.log is not None:
            self.log.parent.mkdir(parents=True, exist_ok=True)
            stderr = open(self.log, "a", encoding="utf-8")  # noqa: SIM115  子进程持有，close() 时关
        kw: dict[str, Any] = {}
        if sys.platform == "win32":
            kw["creationflags"] = subprocess.CREATE_NO_WINDOW | subprocess.CREATE_NEW_PROCESS_GROUP  # type: ignore[attr-defined]
        # POSIX 上不另开会话：插件留在任务的进程组里，服务停任务（killpg）时一起带走；超时只杀插件和它的子孙（_kill）
        try:
            self._proc = subprocess.Popen(
                self.argv,
                cwd=self.dir,
                env=plugin_env(self.id, self.home, self.role),
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=stderr,
                text=True,
                encoding="utf-8",
                bufsize=1,
                **kw,
            )
        except OSError as e:
            self.last_error = f"起不来：{e}"
            raise ExternalError(f"插件 {self.id} 起不来：{e}") from e
        finally:
            if stderr is not subprocess.DEVNULL:
                stderr.close()  # 子进程有自己的一份
        self._lines = queue.Queue()
        threading.Thread(target=self._reader, args=(self._proc, self._lines), daemon=True).start()
        try:
            res = self._roundtrip(
                "initialize",
                {"role": self.role, "contracts": _contracts(), "hiro_version": self.hiro_version},
                INIT_TIMEOUT_S,
            )
        except BaseException:
            self._kill()  # 初始化回了错误也杀掉：不然进程活着，下次 call 会跳过 initialize 直接发业务请求
            raise
        if not isinstance(res, dict) or not res.get("ok"):
            self._kill()
            raise ExternalError(f"插件 {self.id} 初始化没回 ok：{res!r}")
        self._notify = {str(x) for x in res.get("notify") or []}

    @staticmethod
    def _reader(proc: subprocess.Popen[str], out: queue.Queue[str | None]) -> None:
        assert proc.stdout is not None
        for line in proc.stdout:
            out.put(line)
        out.put(None)  # 进程的 stdout 关了

    def _kill(self) -> None:
        p, self._proc = self._proc, None
        if p is None or p.poll() is not None:
            return
        if sys.platform == "win32":
            with contextlib.suppress(OSError, subprocess.TimeoutExpired):  # taskkill 偶尔卡住：别让持锁的调用跟着卡
                subprocess.run(
                    ["taskkill", "/T", "/F", "/PID", str(p.pid)], capture_output=True, check=False, timeout=10
                )
        else:
            for pid in reversed(_descendants(p.pid)):  # 先杀子孙再杀插件，免得子孙被过继给 init 后找不到
                with contextlib.suppress(OSError):
                    os.kill(pid, signal.SIGKILL)
        with contextlib.suppress(OSError):
            p.kill()
        with contextlib.suppress(subprocess.TimeoutExpired):
            p.wait(timeout=5)

    # ---- 一问一答 ----

    def wants(self, method: str) -> bool:
        """插件在 initialize 里声明了要这个通知。"""
        return method in self._notify

    def call(self, method: str, params: Any = None, timeout: float | None = None) -> Any:
        """发请求等回复。超时 / 崩了 / 回了错误都抛 ExternalError（超时和崩了会杀进程，下次用时再起一次）。"""
        with self._lock:
            if not self.alive():
                self._kill()
                self._start()
            return self._roundtrip(method, params, DEFAULT_TIMEOUT_S if timeout is None else timeout)

    def notify(self, method: str, params: Any = None) -> None:
        """发通知（不等回复）；插件没声明要、或进程不在就不发。"""
        with self._lock:
            if not self.wants(method) or not self.alive():
                return
            self._send({"jsonrpc": "2.0", "method": method, "params": params}, time.monotonic() + NOTIFY_TIMEOUT_S)

    def _send(self, msg: dict[str, Any], deadline: float) -> None:
        """写一行。插件不读 stdin、管道写满时 write 会一直卡住：写放在线程里，到期限还没写完就杀进程（管道一断写线程也就退了）。"""
        proc = self._proc
        assert proc is not None and proc.stdin is not None
        stdin = proc.stdin
        line = json.dumps(msg, ensure_ascii=False) + "\n"
        err: list[BaseException] = []

        def write() -> None:
            try:
                stdin.write(line)
                stdin.flush()
            except (OSError, ValueError) as e:
                err.append(e)

        t = threading.Thread(target=write, daemon=True)
        t.start()
        t.join(max(0.0, deadline - time.monotonic()))
        if t.is_alive():
            self.last_error = f"{msg.get('method')} 写不进去（插件没在读）"
            self._kill()
            raise ExternalTimeout(f"插件 {self.id} 的 {msg.get('method')} 发不出去（插件没在读输入）")
        if err:
            self.last_error = f"写不进去：{err[0]}"
            self._kill()
            raise ExternalError(f"插件 {self.id} 已退出：{err[0]}") from err[0]

    def _roundtrip(self, method: str, params: Any, timeout: float) -> Any:
        self._next += 1
        mid = self._next
        deadline = time.monotonic() + timeout  # 发和收共用一个期限
        self._send({"jsonrpc": "2.0", "id": mid, "method": method, "params": params}, deadline)
        while True:
            left = deadline - time.monotonic()
            if left <= 0:
                self.last_error = f"{method} 超时（{timeout:g} 秒）"
                self._kill()
                raise ExternalTimeout(f"插件 {self.id} 的 {method} {timeout:g} 秒没回")
            try:
                line = self._lines.get(timeout=left)
            except queue.Empty:
                continue
            if line is None:
                code = self._proc.poll() if self._proc else None
                self.last_error = f"{method} 时进程退出（{code}）"
                self._kill()
                raise ExternalError(f"插件 {self.id} 在 {method} 时退出了（退出码 {code}）")
            try:
                msg = json.loads(line)
            except json.JSONDecodeError:
                continue  # 插件往 stdout 打了别的东西：跳过
            if not isinstance(msg, dict) or msg.get("id") != mid:
                continue
            if msg.get("error") is not None:
                err = msg["error"]
                text = err.get("message") if isinstance(err, dict) else str(err)
                raise ExternalError(f"插件 {self.id} 的 {method} 出错：{text}")
            return msg.get("result")

    def close(self) -> None:
        """发 shutdown，2 秒不退就杀。"""
        with self._lock:
            p = self._proc
            if p is not None and p.poll() is None:
                try:
                    self._roundtrip("shutdown", None, 2.0)
                    p.wait(timeout=2)
                except (ExternalError, subprocess.TimeoutExpired):
                    pass
            self._kill()


def _contracts() -> str:
    from hiro.contracts import VERSION

    return VERSION


# ---- 发现 ----


def advisors_path(home: Path | str) -> Path:
    return Path(home) / "plugins" / "advisors.json"


_home_override: Path | None = None


@contextlib.contextmanager
def use_home(home: Path | str) -> Iterator[None]:
    """这段代码里按 home 找 advisors.json（服务进程用缺省数据目录、没设 HIRO_HOME 时：开局检查、plugins list、doctor）。"""
    global _home_override
    old, _home_override = _home_override, Path(home)
    try:
        yield
    finally:
        _home_override = old


def external_plugins(home: Path | str | None = None) -> list[dict[str, Any]]:
    """advisors.json 里的插件（读不到 / 读不懂 = 没有）。home 不给时按 HIRO_HOME，再按 use_home 指明的目录；
    都没有就不读（测试、没指明目录的命令行不碰缺省数据目录）。每项加 _home（插件进程的 HIRO_HOME）。"""
    if home is None:
        env = os.environ.get("HIRO_HOME")
        home = env or _home_override
        if home is None:
            return []
    try:
        data = json.loads(advisors_path(home).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    out = []
    for e in data.get("plugins") or [] if isinstance(data, dict) else []:
        if isinstance(e, dict) and isinstance(e.get("id"), str) and isinstance(e.get("command"), list) and e["command"]:
            out.append({**e, "_home": str(home)})
    return out


def declared(entry: dict[str, Any], kind: str) -> dict[str, Any] | None:
    """插件这一项里 kind 的声明（没有为 None）。"""
    for a in entry.get("advisors") or []:
        if isinstance(a, dict) and a.get("kind") == kind:
            return a
    return None


def external_ids(kind: str) -> dict[str, dict[str, Any]]:
    """这一种的外部插件：id → advisors.json 那一项。"""
    return {e["id"]: e for e in external_plugins() if declared(e, kind) is not None}


def make_proxy(kind: str, entry: dict[str, Any]) -> Any:
    """按种类生成代理（不起进程）。"""
    from hiro import plugins_external_proxies as px

    cls = {"exam_advisor": px.ExamProxy, "produce_advisor": px.ProduceProxy, "observation_source": px.SourceProxy}[kind]
    return cls(entry, declared(entry, kind) or {})
