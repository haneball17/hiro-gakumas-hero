"""scrcpy 单会话复用管理：同进程 / 跨子进程共享同一个虚拟屏与已启动的应用。

生命周期：
1. 启动时：先由后台会话进程打开 scrcpy 虚拟屏（或附着主屏），再在虚拟屏内拉起游戏；
2. 运行中：同一任务链（collect-all / prepare_start / play_game / 服务 Job）或包在 scrcpy_session()
   内的同进程多次 open_device() 复用同一个本地回环会话，中间步骤 close() 只断开客户端连接，不销毁虚拟屏；
3. 结束时：先强停应用（am force-stop），再关闭 scrcpy-server 释放虚拟屏。
"""

from __future__ import annotations

import contextlib
import hashlib
import hmac
import json
import logging
import os
import secrets
import socket
import stat
import struct
import subprocess
import sys
import tempfile
import threading
import time
from collections.abc import Callable, Mapping
from contextlib import contextmanager
from pathlib import Path

from .base import DeviceError, DeviceGone, DeviceUnavailable

logger = logging.getLogger(__name__)

SESSION_ENV = "HIRO_SCRCPY_SESSION"
SESSION_OWNER_ENV = "HIRO_SCRCPY_SESSION_OWNER"
_FRAME_HDR = struct.Struct(">II")
_RECOVERY_COOLDOWN = 2.0


def is_scrcpy_device(env: Mapping[str, str] | None = None) -> bool:
    if env is None:
        from .selection import apply_selected

        apply_selected()
    src = os.environ if env is None else env
    return (src.get("HIRO_DEVICE") or "").strip().lower() == "scrcpy"


def session_dir() -> Path:
    if os.name == "nt":
        d = Path(tempfile.gettempdir()) / "hiro-scrcpy"
        d.mkdir(parents=True, exist_ok=True)
        return d
    uid = os.getuid()
    runtime = (os.environ.get("XDG_RUNTIME_DIR") or "").strip()
    d = Path(runtime) / "hiro-scrcpy" if runtime else Path(tempfile.gettempdir()) / f"hiro-scrcpy-{uid}"
    if d.exists():
        if d.is_symlink() or not d.is_dir():
            raise DeviceUnavailable(f"不安全的 scrcpy 会话目录：{d}")
        st = d.stat()
        if st.st_uid != uid or (stat.S_IMODE(st.st_mode) & 0o077):
            raise DeviceUnavailable(f"scrcpy 会话目录权限过宽或属主不匹配：{d}")
    else:
        d.mkdir(parents=True, mode=0o700, exist_ok=True)
        os.chmod(d, 0o700)
    return d


def session_key(*, serial: str, display_mode: str, new_display: str, codec: str, package: str) -> str:
    raw = "|".join([serial.strip(), display_mode.strip().lower(), new_display.strip(), codec.strip().lower(), package])
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]


def default_session_file(
    *,
    serial: str = "",
    display_mode: str = "virtual",
    new_display: str = "720x1280/320",
    codec: str = "h265",
    package: str = "com.bandainamcoent.idolmaster_gakuen",
    env: Mapping[str, str] | None = None,
) -> Path:
    src = os.environ if env is None else env
    if explicit := (src.get(SESSION_ENV) or "").strip():
        return Path(explicit)
    key = session_key(
        serial=serial or (src.get("HIRO_ADB") or ""),
        display_mode=display_mode or (src.get("HIRO_SCRCPY_DISPLAY") or "virtual"),
        new_display=new_display or (src.get("HIRO_SCRCPY_NEW_DISPLAY") or "720x1280/320"),
        codec=codec or (src.get("HIRO_SCRCPY_CODEC") or "h265"),
        package=package,
    )
    return session_dir() / f"session-{key}.json"


def _send_msg(sock: socket.socket, meta: dict, blob: bytes = b"") -> None:
    head = json.dumps(meta, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    sock.sendall(_FRAME_HDR.pack(len(head), len(blob)) + head + blob)


def _recv_exact(sock: socket.socket, n: int) -> bytes:
    buf = bytearray()
    while len(buf) < n:
        chunk = sock.recv(n - len(buf))
        if not chunk:
            raise EOFError("scrcpy 会话连接已断开")
        buf.extend(chunk)
    return bytes(buf)


def _recv_msg(
    sock: socket.socket, *, max_meta: int = 1_048_576, max_blob: int = 64 * 1024 * 1024
) -> tuple[dict, bytes]:
    meta_len, blob_len = _FRAME_HDR.unpack(_recv_exact(sock, _FRAME_HDR.size))
    if meta_len > max_meta or blob_len > max_blob:
        raise ValueError(f"scrcpy 会话消息过大：meta={meta_len}，blob={blob_len}")
    meta = json.loads(_recv_exact(sock, meta_len).decode("utf-8"))
    blob = _recv_exact(sock, blob_len) if blob_len else b""
    return meta, blob


def _read_session_info(path: Path) -> dict | None:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict) or not data.get("port") or not data.get("token"):
        return None
    return data


def _write_session_info(path: Path, info: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(dir=path.parent, prefix=f".{path.stem}.", suffix=".tmp")
    tmp = Path(tmp_name)
    try:
        if os.name != "nt":
            os.chmod(tmp_name, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as fp:
            fp.write(json.dumps(info, ensure_ascii=False))
        os.replace(tmp, path)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise


def _pid_alive(pid: int | None) -> bool:
    if not isinstance(pid, int) or pid <= 0:
        return False
    if sys.platform == "win32":
        import ctypes

        SYNCHRONIZE = 0x00100000
        PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
        STILL_ACTIVE = 259
        handle = ctypes.windll.kernel32.OpenProcess(SYNCHRONIZE | PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
        if not handle:
            return False
        try:
            code = ctypes.c_ulong()
            if not ctypes.windll.kernel32.GetExitCodeProcess(handle, ctypes.byref(code)):
                return False
            return code.value == STILL_ACTIVE
        finally:
            ctypes.windll.kernel32.CloseHandle(handle)
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def _rpc_once(info: dict, req: dict, *, timeout: float = 5.0) -> dict:
    sock = socket.create_connection(("127.0.0.1", int(info["port"])), timeout=timeout)
    try:
        sock.settimeout(timeout)
        _send_msg(sock, {"op": "hello", "token": info["token"]})
        hello, _ = _recv_msg(sock)
        if not hello.get("ok"):
            raise DeviceUnavailable(hello.get("error") or "scrcpy 会话鉴权失败")
        _send_msg(sock, req)
        resp, _ = _recv_msg(sock)
        return resp
    finally:
        with contextlib.suppress(OSError):
            sock.close()


def set_session_manual(info: dict, manual: bool) -> None:
    try:
        response = _rpc_once(info, {"op": "control_mode", "manual": manual})
    except (OSError, EOFError) as exc:
        raise DeviceUnavailable(f"scrcpy 接管状态无法更改：{exc}") from exc
    if not response.get("ok"):
        raise DeviceUnavailable(response.get("error") or "scrcpy 接管状态无法更改")


def _pin_session(info: dict, owner_pid: int | None, persistent: bool) -> None:
    try:
        response = _rpc_once(info, {"op": "pin", "owner_pid": owner_pid, "persistent": persistent})
    except (OSError, EOFError) as exc:
        raise DeviceUnavailable(f"无法保留 scrcpy 会话：{exc}") from exc
    if not response.get("ok"):
        raise DeviceUnavailable(response.get("error") or "无法保留 scrcpy 会话")


def ping_session(path: Path, *, timeout: float = 1.5) -> dict | None:
    info = _read_session_info(path)
    if info is None:
        return None
    try:
        resp = _rpc_once(info, {"op": "ping"}, timeout=timeout)
    except (OSError, EOFError, ValueError, DeviceError):
        return None
    if not resp.get("ok"):
        return None
    return {**info, **resp}


def _want_filters(
    *,
    env: Mapping[str, str],
    serial: str = "",
    display_mode: str = "",
    new_display: str = "",
    codec: str = "",
    package: str = "",
) -> dict[str, str]:
    from .scrcpy import _normalize_codec

    raw_codec = (codec or env.get("HIRO_SCRCPY_CODEC") or "").strip()
    return {
        "serial": (serial or env.get("HIRO_ADB") or "").strip(),
        "display_mode": (display_mode or env.get("HIRO_SCRCPY_DISPLAY") or "").strip().lower(),
        "new_display": (new_display or env.get("HIRO_SCRCPY_NEW_DISPLAY") or "").strip(),
        "codec": _normalize_codec(raw_codec) if raw_codec else "",
        "package": package,
    }


def _session_matches(live: Mapping[str, object], want: Mapping[str, str]) -> bool:
    for key in ("serial", "display_mode", "codec", "package"):
        if want[key] and live.get(key) != want[key]:
            return False
    return (
        live.get("display_mode") != "virtual"
        or not want["new_display"]
        or live.get("new_display") == want["new_display"]
    )


def find_active_session(
    *,
    env: Mapping[str, str] | None = None,
    serial: str = "",
    display_mode: str = "",
    new_display: str = "",
    codec: str = "",
    package: str = "",
    include_dead: bool = False,
) -> tuple[Path, dict] | None:
    src = os.environ if env is None else env
    candidates: list[Path] = []
    if explicit := (src.get(SESSION_ENV) or "").strip():
        candidates.append(Path(explicit))
    want = _want_filters(
        env=src, serial=serial, display_mode=display_mode, new_display=new_display, codec=codec, package=package
    )
    default_path = default_session_file(
        serial=serial,
        display_mode=want["display_mode"] or "virtual",
        new_display=want["new_display"] or "720x1280/320",
        codec=want["codec"] or "h265",
        package=package or "com.bandainamcoent.idolmaster_gakuen",
        env={k: v for k, v in src.items() if k != SESSION_ENV},
    )
    if default_path not in candidates:
        candidates.append(default_path)
    for p in sorted(session_dir().glob("session-*.json")):
        if p not in candidates:
            candidates.append(p)

    for p in candidates:
        if not p.is_file():
            continue
        live = ping_session(p)
        if live is None:
            if not _pid_alive((_read_session_info(p) or {}).get("pid")):
                with contextlib.suppress(OSError):
                    p.unlink()
            continue
        if live.get("alive") is False:
            if not _session_matches(live, want):
                continue
            if include_dead:
                return p, live
            raise DeviceUnavailable("scrcpy 视频已断开，游戏现场已保留；不会自动关闭应用或虚拟屏，请显式处理串流")
        if not _session_matches(live, want):
            continue
        return p, live
    return None


@contextmanager
def _session_lock(path: Path):
    from hiro.cli.lock import FileLock

    lock_path = path.with_suffix(".lock")
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    lock = FileLock(lock_path)
    if not lock.acquire(blocking=True):
        raise DeviceUnavailable(f"等待 scrcpy 会话锁超时：{lock_path}")
    try:
        yield
    finally:
        lock.release()


class ScrcpySessionClient:
    """连接到后台 ScrcpySessionHub 的客户端句柄。"""

    def __init__(self, session_file: Path, info: dict, *, attach: bool = True):
        self.session_file = session_file
        self.info = info
        self._attached = attach
        self._lock = threading.Lock()
        self._sock = socket.create_connection(("127.0.0.1", int(info["port"])), timeout=15.0)
        self._sock.settimeout(30.0)
        _send_msg(self._sock, {"op": "hello", "token": info["token"], "attach": attach})
        resp, _ = _recv_msg(self._sock)
        if not resp.get("ok"):
            self._sock.close()
            raise DeviceUnavailable(resp.get("error") or "连接 scrcpy 会话失败")
        self.serial: str = resp.get("serial") or info.get("serial") or ""
        self.display_mode: str = resp.get("display_mode") or info.get("display_mode") or "virtual"
        self.codec: str = resp.get("codec") or info.get("codec") or "h265"
        self.frame_seq: int = 0
        self._frame_size: tuple[int, int] | None = None

    def _call(self, req: dict, *, timeout: float | None = 30.0) -> tuple[dict, bytes]:
        with self._lock:
            if self._sock is None:
                raise DeviceUnavailable("scrcpy 会话客户端已关闭")
            self._sock.settimeout(timeout)
            try:
                _send_msg(self._sock, req)
                resp, blob = _recv_msg(self._sock)
            except (OSError, EOFError, ValueError) as exc:
                raise DeviceGone(f"scrcpy 会话通道断开：{exc}") from exc
        if not resp.get("ok"):
            err_kind = resp.get("error_type")
            msg = resp.get("error") or "scrcpy 会话调用失败"
            if err_kind == "gone":
                raise DeviceGone(msg)
            if err_kind == "value":
                raise ValueError(msg)
            raise DeviceUnavailable(msg)
        return resp, blob

    def shot(self) -> tuple[int, int, bytes]:
        resp, blob = self._call({"op": "shot"})
        self.frame_seq = int(resp.get("seq") or 0)
        self._frame_size = (int(resp["width"]), int(resp["height"]))
        return int(resp["height"]), int(resp["width"]), blob

    def _send_input(self, req: dict) -> None:
        expected = self._frame_size

        def check_orientation():
            resp, _ = self._call({"op": "shot"})
            if (int(resp["width"]), int(resp["height"])) != expected:
                raise ValueError("设备横竖屏刚刚切换，请重新截图定位后再操作")

        if expected is not None:
            check_orientation()
            req.update(width=expected[0], height=expected[1])
        try:
            self._call(req, timeout=None)
        except DeviceUnavailable:
            # 校验后仍可能旋转；保留中的旧会话会把它报成设备错误，只在复读确实转向时改为重截帧。
            if expected is not None:
                check_orientation()
            raise

    def tap(self, x: int, y: int) -> None:
        self._send_input({"op": "tap", "x": int(x), "y": int(y)})

    def swipe(self, x1: int, y1: int, x2: int, y2: int, *, duration: float = 0.3, hold: float = 0.0) -> None:
        self._send_input(
            {
                "op": "swipe",
                "x1": int(x1),
                "y1": int(y1),
                "x2": int(x2),
                "y2": int(y2),
                "duration": duration,
                "hold": hold,
            },
        )

    def type_text(self, text: str) -> None:
        self._call({"op": "type_text", "text": text}, timeout=None)

    def backspace(self, n: int = 1) -> None:
        self._call({"op": "backspace", "n": int(n)}, timeout=None)

    def finish_text_input(self) -> None:
        self._call({"op": "finish_text_input"}, timeout=None)

    def alive(self) -> bool:
        try:
            resp, _ = self._call({"op": "ping"}, timeout=3.0)
            return bool(resp.get("alive"))
        except DeviceError:
            return False

    def close(self) -> None:
        with self._lock:
            sock = self._sock
            self._sock = None
        if sock is None:
            return
        try:
            if self._attached:
                sock.settimeout(15.0)
                _send_msg(sock, {"op": "bye"})
                _recv_msg(sock)
        except (OSError, EOFError, ValueError):
            pass
        finally:
            with contextlib.suppress(OSError):
                sock.close()


def _hub_popen_kwargs() -> dict:
    kw: dict = {
        "stdin": subprocess.DEVNULL,
        "stdout": subprocess.PIPE,
        "stderr": subprocess.STDOUT,
    }
    if sys.platform == "win32":
        # DETACHED_PROCESS cancels CREATE_NO_WINDOW; the venv Python launcher
        # needs a hidden console for the interpreter it starts to inherit.
        kw["creationflags"] = subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.CREATE_NO_WINDOW
    else:
        kw["start_new_session"] = True
    return kw


def _spawn_hub(
    session_file: Path,
    *,
    env: Mapping[str, str] | None = None,
    serial: str = "",
    adb: str = "",
    server_path: str | Path | None = None,
    display: str = "",
    new_display: str = "",
    codec: str = "",
    bitrate: int | None = None,
    max_fps: int | None = None,
    package: str = "",
    wake: bool | None = None,
    start_app: bool | None = None,
    pin: bool = False,
    owner_pid: int | None = None,
    persistent: bool = False,
    timeout: float = 25.0,
) -> dict:
    src = dict(os.environ if env is None else env)
    if serial:
        src["HIRO_ADB"] = serial
    if adb:
        src["HIRO_ADB_PATH"] = adb
    if server_path is not None:
        src["HIRO_SCRCPY_SERVER"] = str(server_path)
    if display:
        src["HIRO_SCRCPY_DISPLAY"] = display
    if new_display:
        src["HIRO_SCRCPY_NEW_DISPLAY"] = new_display
    if codec:
        src["HIRO_SCRCPY_CODEC"] = codec
    if bitrate is not None:
        src["HIRO_SCRCPY_BITRATE"] = str(bitrate)
    if max_fps is not None:
        src["HIRO_SCRCPY_FPS"] = str(max_fps)
    if wake is not None:
        src["HIRO_SCRCPY_WAKE"] = "1" if wake else "0"
    if start_app is not None:
        src["HIRO_SCRCPY_START_APP"] = "1" if start_app else "0"

    # 中转进程活得比这个任务长：不带任务的结果文件，免得以后写进别的任务里（审查 #11）
    src.pop("HIRO_OUTCOME", None)
    repo_src = str(Path(__file__).resolve().parents[2])
    old_pp = src.get("PYTHONPATH", "")
    if repo_src not in old_pp.split(os.pathsep):
        src["PYTHONPATH"] = repo_src + (os.pathsep + old_pp if old_pp else "")

    with contextlib.suppress(OSError):
        session_file.unlink()
    cmd = [sys.executable, "-m", "hiro.devices.scrcpy", "--serve", "--session-file", str(session_file)]
    if package:
        cmd += ["--package", package]
    if pin:
        cmd.append("--pin")
    if owner_pid:
        cmd += ["--owner-pid", str(owner_pid)]
    if persistent:
        cmd.append("--persistent")

    proc = subprocess.Popen(cmd, env=src, **_hub_popen_kwargs())
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if (live := ping_session(session_file, timeout=1.0)) is not None:
            if proc.stdout is not None:
                with contextlib.suppress(OSError):
                    proc.stdout.close()
            return live
        if proc.poll() is not None:
            out = ""
            if proc.stdout is not None:
                out = proc.stdout.read().decode("utf-8", "replace").strip()
            raise DeviceUnavailable(out or f"scrcpy 会话进程启动失败（退出码 {proc.returncode}）")
        time.sleep(0.05)

    with contextlib.suppress(Exception):
        proc.terminate()
    raise DeviceUnavailable(f"scrcpy 会话进程启动超时（{timeout:.0f}s）")


def acquire_session(
    *,
    env: Mapping[str, str] | None = None,
    session_file: Path | None = None,
    serial: str = "",
    adb: str = "",
    server_path: str | Path | None = None,
    display: str = "",
    new_display: str = "",
    codec: str = "",
    bitrate: int | None = None,
    max_fps: int | None = None,
    package: str = "",
    wake: bool | None = None,
    start_app: bool | None = None,
    pin: bool = False,
    owner_pid: int | None = None,
    persistent: bool = False,
) -> tuple[Path, dict, bool]:
    from .scrcpy import DEFAULT_CODEC, DEFAULT_NEW_DISPLAY, PACKAGE, _normalize_codec

    src = os.environ if env is None else env
    eff_display = (display or src.get("HIRO_SCRCPY_DISPLAY") or "virtual").strip().lower()
    eff_new_display = (new_display or src.get("HIRO_SCRCPY_NEW_DISPLAY") or DEFAULT_NEW_DISPLAY).strip()
    eff_codec = _normalize_codec(codec or src.get("HIRO_SCRCPY_CODEC") or DEFAULT_CODEC)
    package = package or PACKAGE
    target = session_file or default_session_file(
        serial=serial,
        display_mode=eff_display,
        new_display=eff_new_display,
        codec=eff_codec,
        package=package,
        env=src,
    )
    if (
        eff_display == "virtual"
        and find_active_session(
            env=src,
            serial=serial,
            display_mode=eff_display,
            new_display=eff_new_display,
            codec=eff_codec,
            package=package,
        )
        is None
    ):
        # N294：要新起会话时先在本进程查是不是模拟器；放在会话锁外面（adb 卡住时别让别的进程等锁超时，#520 review）
        _precheck_emulator(src, serial=serial, adb=adb)
    with _session_lock(target):
        if found := find_active_session(
            env=src,
            serial=serial,
            display_mode=eff_display,
            new_display=eff_new_display,
            codec=eff_codec,
            package=package,
        ):
            path, info = found
            if eff_display == "virtual":  # N294：升级前在模拟器上开着的虚拟屏会话不复用（只按序列号判，不多跑 adb）
                _refuse_emulator_serial(info, src)
            if pin and not info.get("persistent"):
                _pin_session(info, owner_pid, persistent)
            return path, info, False
        if target.is_file() and (raw := _read_session_info(target)) is not None and _pid_alive(raw.get("pid")):
            # 进程还活着但刚才 ping 超时：再确认一次，且仍须校对配置与设备匹配，不跨设备/跨分辨率误复用
            want = _want_filters(
                env=src,
                serial=serial,
                display_mode=eff_display,
                new_display=eff_new_display,
                codec=eff_codec,
                package=package,
            )
            live = ping_session(target, timeout=2.0)
            if live is not None and live.get("alive") is not False:
                if not _session_matches(live, want):
                    raise DeviceUnavailable(
                        f"scrcpy 会话（{live.get('serial')}/{live.get('display_mode')}/{live.get('new_display')}）"
                        "与当前请求配置不匹配，请取消 HIRO_SCRCPY_SESSION 或先执行 --session stop"
                    )
                if eff_display == "virtual":
                    _refuse_emulator_serial(live, src)
                if pin and not live.get("persistent"):
                    _pin_session(live, owner_pid, persistent)
                return target, live, False
            raise DeviceUnavailable(f"已有 scrcpy 会话进程（pid={raw['pid']}）未响应，请先结束或执行 --session stop")
        info = _spawn_hub(
            target,
            env=src,
            serial=serial,
            adb=adb,
            server_path=server_path,
            display=eff_display,
            new_display=eff_new_display,
            codec=eff_codec,
            bitrate=bitrate,
            max_fps=max_fps,
            package=package,
            wake=wake,
            start_app=start_app,
            pin=pin,
            owner_pid=owner_pid,
            persistent=persistent,
        )
        return target, info, True


def _refuse_emulator_serial(info: Mapping, env: Mapping[str, str]) -> None:
    """复用已有会话前按序列号判。会话进程自己是放行开着的（emulator_ok，经本机端口转发的真机）就照常复用。"""
    from .scrcpy import EmulatorUnsupported, emulator_message, emulator_ok, emulator_reason

    serial = str(info.get("serial") or "")
    if not serial or info.get("emulator_ok") or emulator_ok(env):
        return
    stop_hint = "；已有的 scrcpy 会话可用 python -m hiro.devices.scrcpy --session stop 关掉"
    if (why := emulator_reason(serial)) is not None:
        raise EmulatorUnsupported(emulator_message(why) + stop_hint)
    if "emulator_ok" not in info:
        # 升级前开的会话（没有 emulator_ok 字段）没经过检查：局域网地址连的模拟器只能读属性认（CodeRabbit #520），按进程缓存
        from .base import DeviceError
        from .scrcpy import ScrcpyDevice

        try:
            dev = ScrcpyDevice(serial, adb=str(info.get("adb") or "") or None, display="virtual")
            dev.check_emulator(env=env)
        except EmulatorUnsupported as e:
            raise EmulatorUnsupported(str(e) + stop_hint) from None
        except (ValueError, DeviceError):
            return


def _precheck_emulator(env: Mapping[str, str], *, serial: str, adb: str) -> None:
    """N294：起会话进程之前在本进程里查是不是模拟器，报错类型（EmulatorUnsupported）原样给任务 / 界面。
    选设备失败（没连 / 多台）不在这里报，交给会话进程照原样报。"""
    from .base import DeviceError
    from .scrcpy import ScrcpyDevice, emulator_ok

    if emulator_ok(env):
        return
    try:
        dev = ScrcpyDevice(
            serial or env.get("HIRO_ADB") or None, adb=adb or env.get("HIRO_ADB_PATH") or None, display="virtual"
        )
    except ValueError:  # 码率 / 帧率环境变量填错：交给会话进程照原样报（#520 review）
        return
    with contextlib.suppress(DeviceError, OSError):
        dev._select_device()  # ip:port 先 adb connect，没设 HIRO_ADB 时选唯一在线设备
    dev.check_emulator(env=env)


def ensure_session(**kwargs) -> tuple[Path, dict]:
    path, info, _created = acquire_session(**kwargs)
    return path, info


def connect_client(**kwargs) -> ScrcpySessionClient:
    path, info = ensure_session(**kwargs)
    return ScrcpySessionClient(path, info)


def close_session(
    session_file: Path | None = None,
    *,
    env: Mapping[str, str] | None = None,
    close_app: bool | None = None,
    timeout: float = 15.0,
) -> bool:
    src = os.environ if env is None else env
    target: Path | None = session_file
    info: dict | None = None
    if target is not None:
        info = ping_session(target, timeout=1.5)
    else:
        found = find_active_session(env=src, include_dead=True)
        if found is not None:
            target, info = found
    if target is None:
        return False
    if info is None:
        raw = _read_session_info(target)
        if raw is not None and _pid_alive(raw.get("pid")):
            return False
        with contextlib.suppress(OSError):
            target.unlink()
        return False
    try:
        resp = _rpc_once(info, {"op": "shutdown", "close_app": close_app}, timeout=timeout)
        ok = bool(resp.get("ok"))
        if not ok:
            logger.warning("关闭 scrcpy 会话失败：%s", resp.get("error") or "未收到关闭确认")
    except (OSError, EOFError, ValueError, DeviceError) as exc:
        logger.warning("关闭 scrcpy 会话失败：%s", exc)
        ok = False
    pid = info.get("pid")
    if pid and int(pid) != os.getpid():
        deadline = time.monotonic() + 3.0
        while _pid_alive(pid) and time.monotonic() < deadline:
            time.sleep(0.05)
        if _pid_alive(pid):
            with contextlib.suppress(OSError):
                os.kill(int(pid), 9 if sys.platform != "win32" else 15)
    with contextlib.suppress(OSError):
        target.unlink()
    return ok


@contextmanager
def scrcpy_session(
    env: dict[str, str] | None = None,
    *,
    preserve_if: Callable[[], bool] | None = None,
):
    """在顶层任务期间固定单条 scrcpy 会话：启动时先开虚拟屏再拉起软件，结束时先关应用再关虚拟屏；借用已存在的持久会话时退出不关。"""
    target_env = os.environ if env is None else env
    if not is_scrcpy_device(target_env):
        yield None
        return
    if (existing := (target_env.get(SESSION_ENV) or "").strip()) and ping_session(Path(existing)) is not None:
        yield None
        return
    path, info, created = acquire_session(env=target_env, pin=True, owner_pid=os.getpid())
    had = SESSION_ENV in target_env
    prev = target_env.get(SESSION_ENV)
    had_owner = SESSION_OWNER_ENV in target_env
    prev_owner = target_env.get(SESSION_OWNER_ENV)
    target_env[SESSION_ENV] = str(path)
    target_env[SESSION_OWNER_ENV] = str(os.getpid())
    aborted = False
    try:
        yield path
    except BaseException:
        aborted = True
        raise
    finally:
        if had:
            assert prev is not None
            target_env[SESSION_ENV] = prev
        else:
            target_env.pop(SESSION_ENV, None)
        if had_owner:
            assert prev_owner is not None
            target_env[SESSION_OWNER_ENV] = prev_owner
        else:
            target_env.pop(SESSION_OWNER_ENV, None)
        keep = aborted or (preserve_if is not None and preserve_if())
        if not info.get("persistent"):
            if keep:
                try:
                    _pin_session(info, None, True)
                except DeviceError as exc:
                    logger.warning("无法保留 scrcpy 游戏现场：%s", exc)
            elif created:
                close_session(path, env=target_env, close_app=None)


class ScrcpySessionHub:
    """在单进程内持有唯一 ScrcpyDevice 并向本机多客户端提供低延迟复用服务。"""

    def __init__(
        self,
        dev,
        session_file: Path,
        *,
        pin: bool = False,
        owner_pid: int | None = None,
        persistent: bool = False,
    ):
        self.dev = dev
        self.session_file = session_file
        self.token = secrets.token_hex(16)
        self._lock = threading.Lock()
        self._clients = 0
        self._input = threading.Condition()
        self._manual = False
        self._pinned = pin
        self._persistent = persistent
        self._owner_pid = owner_pid
        self._watcher_started = False
        self._stop = threading.Event()
        self._done = threading.Event()
        self._shutdown_replies: list[socket.socket] = []
        self._shutdown_response: dict = {"ok": False, "error": "scrcpy 会话清理未完成"}
        self._stream_lock = threading.Lock()
        self._srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self._srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self._srv.bind(("127.0.0.1", 0))
        self.port = self._srv.getsockname()[1]
        self._srv.listen(16)
        self._srv.settimeout(0.5)

    def info(self) -> dict:
        from .scrcpy import emulator_ok

        return {
            "pid": os.getpid(),
            "port": self.port,
            "token": self.token,
            "serial": self.dev.serial,
            "display_mode": self.dev.display_mode,
            "new_display": self.dev.new_display,
            "codec": self.dev.codec,
            "package": self.dev.package,
            "adb": self.dev.adb,
            "virtual": self.dev.virtual,
            "persistent": self._persistent,
            "display_id": getattr(self.dev, "display_id", None),
            "emulator_ok": emulator_ok(),  # N294：放行开着起的会话，别的进程复用时不按模拟器拒
        }

    def _ensure_owner_watcher(self) -> None:
        if self._owner_pid and not self._persistent and not self._watcher_started:
            self._watcher_started = True
            threading.Thread(target=self._watch_owner, name="scrcpy-hub-owner", daemon=True).start()

    def start(self) -> None:
        self.dev.connect()
        _write_session_info(self.session_file, self.info())
        threading.Thread(target=self._accept_loop, name="scrcpy-hub-accept", daemon=True).start()
        threading.Thread(target=self._recover_video, name="scrcpy-hub-video", daemon=True).start()
        self._ensure_owner_watcher()

    def serve_forever(self) -> None:
        self._done.wait()

    def _watch_owner(self) -> None:
        while not self._stop.wait(1.0):
            with self._lock:
                pid = self._owner_pid
                pinned = self._pinned and not self._persistent
            if pinned and pid and not _pid_alive(pid):
                self.shutdown(close_app=self.dev.virtual, only_if_ephemeral=True)
                return

    def _recover_video(self) -> None:
        while not self._stop.wait(_RECOVERY_COOLDOWN):
            with self._stream_lock:
                if self._stop.is_set():
                    return
                if self._persistent and not self.dev.alive():
                    try:
                        self.dev.reconnect_stream()
                    except (DeviceError, OSError) as exc:
                        logger.warning("scrcpy 后台重连失败：%s", exc)

    def _accept_loop(self) -> None:
        while not self._stop.is_set():
            try:
                conn, _ = self._srv.accept()
            except TimeoutError:
                continue
            except OSError:
                break
            threading.Thread(target=self._handle_conn, args=(conn,), daemon=True).start()

    def _handle_conn(self, conn: socket.socket) -> None:
        counted = False
        try:
            conn.settimeout(5.0)
            hello, _ = _recv_msg(conn, max_meta=16_384, max_blob=0)
            if hello.get("op") != "hello" or not hmac.compare_digest(str(hello.get("token") or ""), self.token):
                _send_msg(conn, {"ok": False, "error": "鉴权失败"})
                return
            if hello.get("attach"):
                with self._lock:
                    self._clients += 1
                counted = True
            conn.settimeout(None)
            frame_size = None  # 每个客户端独立记录定位帧，预览刷新不能覆盖自动操作的坐标依据。
            _send_msg(
                conn,
                {
                    "ok": True,
                    "serial": self.dev.serial,
                    "display_mode": self.dev.display_mode,
                    "codec": self.dev.codec,
                    "virtual": self.dev.virtual,
                },
            )
            while not self._stop.is_set():
                req, _ = _recv_msg(conn)
                op = req.get("op")
                if op == "ping":
                    _send_msg(
                        conn,
                        {
                            "ok": True,
                            "alive": self.dev.alive(),
                            "serial": self.dev.serial,
                            "display_mode": self.dev.display_mode,
                            "new_display": self.dev.new_display,
                            "codec": self.dev.codec,
                            "virtual": self.dev.virtual,
                            "persistent": self._persistent,
                            "display_id": getattr(self.dev, "display_id", None),
                            "clients": self._clients,
                        },
                    )
                    continue
                if op == "pin":
                    with self._lock:
                        self._pinned = True
                        if "owner_pid" in req:
                            self._owner_pid = int(req["owner_pid"]) if req["owner_pid"] else None
                        if req.get("persistent"):
                            self._persistent = True
                        self._ensure_owner_watcher()
                    _send_msg(conn, {"ok": True})
                    continue
                if op == "shutdown":
                    raw_close = req.get("close_app")
                    self.shutdown(close_app=self.dev.virtual if raw_close is None else bool(raw_close), reply_to=conn)
                    return
                if op == "bye":
                    should_close = False
                    with self._lock:
                        if counted:
                            self._clients = max(0, self._clients - 1)
                            counted = False
                        should_close = self._clients == 0 and not self._pinned
                    if should_close:
                        self.shutdown(close_app=self.dev.virtual, reply_to=conn)
                    else:
                        _send_msg(conn, {"ok": True})
                    return

                try:
                    if op == "prepare_app":
                        with self._input:
                            if self._manual:
                                raise ValueError("请先结束手动接管再连接游戏")
                            self.dev.prepare_app()
                        _send_msg(conn, {"ok": True})
                    elif op == "control_mode":
                        with self._input:
                            self._manual = bool(req["manual"])
                            self._input.notify_all()
                        _send_msg(conn, {"ok": True})
                    elif op in ("tap", "swipe", "manual_tap", "manual_swipe"):
                        manual = op.startswith("manual_")
                        with self._input:
                            while not manual and self._manual and not self._stop.is_set():
                                self._input.wait()
                            if self._stop.is_set():
                                raise DeviceGone("scrcpy 会话已关闭")
                            if manual and not self._manual:
                                raise ValueError("接管已经结束")
                            expected = (
                                (req["width"], req["height"]) if "width" in req and "height" in req else frame_size
                            )
                            if expected is not None:
                                current = self.dev.screenshot()
                                if (current.shape[1], current.shape[0]) != expected:
                                    raise ValueError("设备横竖屏刚刚切换，请重新截图定位后再操作")
                            if op.endswith("tap"):
                                self.dev.tap(int(req["x"]), int(req["y"]))
                            else:
                                self.dev.swipe(
                                    int(req["x1"] if "x1" in req else req["x"]),
                                    int(req["y1"] if "y1" in req else req["y"]),
                                    int(req["x2"]),
                                    int(req["y2"]),
                                    duration=float(req.get("duration", 0.3)),
                                    hold=float(req.get("hold", 0.0)),
                                )
                        _send_msg(conn, {"ok": True})
                    elif op == "shot":
                        with self._input:
                            img = self.dev.screenshot()
                        h, w = int(img.shape[0]), int(img.shape[1])
                        frame_size = (w, h)
                        _send_msg(
                            conn,
                            {"ok": True, "height": h, "width": w, "seq": getattr(self.dev, "_frame_seq", 0)},
                            img.tobytes(),
                        )
                    elif op in ("type_text", "backspace", "finish_text_input"):
                        with self._input:
                            while self._manual and not self._stop.is_set():
                                self._input.wait()
                            if self._stop.is_set():
                                raise DeviceGone("scrcpy 会话已关闭")
                            if op == "type_text":
                                self.dev.type_text(str(req["text"]))
                            elif op == "backspace":
                                self.dev.backspace(int(req.get("n", 1)))
                            else:
                                self.dev.finish_text_input()
                        _send_msg(conn, {"ok": True})
                    else:
                        _send_msg(conn, {"ok": False, "error": f"未知操作：{op}"})
                except DeviceGone as exc:
                    _send_msg(conn, {"ok": False, "error_type": "gone", "error": str(exc)})
                except ValueError as exc:
                    _send_msg(conn, {"ok": False, "error_type": "value", "error": str(exc)})
                except DeviceError as exc:
                    _send_msg(conn, {"ok": False, "error_type": "unavailable", "error": str(exc)})
        except (OSError, EOFError, ValueError):
            pass
        finally:
            with contextlib.suppress(OSError):
                conn.close()
            if counted:
                should_close = False
                with self._lock:
                    self._clients = max(0, self._clients - 1)
                    should_close = self._clients == 0 and not self._pinned
                if should_close:
                    self.shutdown(close_app=self.dev.virtual)

    def shutdown(
        self, *, close_app: bool = True, only_if_ephemeral: bool = False, reply_to: socket.socket | None = None
    ) -> None:
        with self._lock:
            if self._done.is_set():
                if reply_to is not None:
                    with contextlib.suppress(OSError):
                        _send_msg(reply_to, self._shutdown_response)
                return
            stopping = self._stop.is_set()
            if not stopping:
                if only_if_ephemeral and (self._persistent or not self._pinned):
                    return
                self._stop.set()
            if reply_to is not None:
                self._shutdown_replies.append(reply_to)
        if stopping:
            self._done.wait()
            return
        with self._input:
            self._input.notify_all()
        try:
            errors = []
            with self._stream_lock:
                # 等重连交还通道，再按顺序关闭应用、虚拟屏和转发。
                if close_app:
                    try:
                        self.dev.close_app()
                    except (DeviceError, OSError) as exc:
                        errors.append(f"未能关闭游戏：{exc}")
                try:
                    self.dev.close()
                except (DeviceError, OSError) as exc:
                    errors.append(f"未能释放串流：{exc}")
            if errors:
                logger.warning("%s", "；".join(errors))
                self._shutdown_response = {"ok": False, "error": "；".join(errors)}
            else:
                self._shutdown_response = {"ok": True}
            with contextlib.suppress(OSError):
                self._srv.close()
            with contextlib.suppress(OSError):
                self.session_file.unlink()
        finally:
            # serve_forever 返回时进程会退出，不能截断收尾 RPC 的应答。
            with self._lock:
                try:
                    replies, self._shutdown_replies = self._shutdown_replies, []
                    for conn in replies:
                        with contextlib.suppress(OSError):
                            _send_msg(conn, self._shutdown_response)
                finally:
                    self._done.set()
