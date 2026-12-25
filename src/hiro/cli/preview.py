"""桌面预览共享任务的 scrcpy 视频流；手动输入只在接管状态放行。"""

from __future__ import annotations

import math
import time
from pathlib import Path

from hiro.cli.jobs import LIVE
from hiro.devices.base import DeviceError, DeviceUnavailable
from hiro.devices.scrcpy_session import (
    ScrcpySessionClient,
    _rpc_once,
    find_active_session,
    is_scrcpy_device,
    ping_session,
    set_session_manual,
)


def session_info(session_file: Path | None = None, *, include_dead: bool = False) -> tuple[Path, dict]:
    if session_file is not None:
        info = ping_session(session_file)
        if info is None or (not include_dead and info.get("alive") is False):
            raise DeviceUnavailable("任务的 scrcpy 视频会话不可用")
        return session_file, info
    if not is_scrcpy_device():
        raise DeviceUnavailable("实时预览需要 scrcpy 设备后端")
    found = find_active_session(include_dead=include_dead)
    if found is None:
        raise DeviceUnavailable("scrcpy 游戏会话尚未启动")
    return found


def set_takeover(enabled: bool, session_file: Path | None = None) -> None:
    _, info = session_info(session_file, include_dead=not enabled)
    set_session_manual(info, enabled)


def manual_input(manager, body: dict) -> dict:
    job = manager.current
    active_job = job if job is not None and job.state in LIVE + ("stopping",) else None
    if active_job is not None:
        if active_job.id != body.get("job") or active_job.state != "takeover":
            raise ValueError("请先接管当前任务，再操作预览")
        if not active_job.pause_ready():
            raise ValueError("正在等待自动操作停到检查点，请稍候再操作")
    elif not manager.preview_manual:
        raise ValueError("请先接管当前任务，再操作预览")
    kind = body.get("kind")
    if kind not in ("tap", "swipe"):
        raise ValueError("只支持点击和拖动")
    fields = ("x", "y") if kind == "tap" else ("x", "y", "x2", "y2")
    values = {k: float(body[k]) for k in fields}
    if not all(math.isfinite(v) and 0 <= v < 1 for v in values.values()):
        raise ValueError("操作位置超出预览画面")
    w, h = body.get("width"), body.get("height")
    if type(w) is not int or type(h) is not int or w <= 0 or h <= 0:
        raise ValueError("缺少有效的预览画面尺寸")
    # Hub 在输入锁内用当前帧核对尺寸，不把整帧额外传回服务。
    _, info = session_info(manager.preview_session_file)
    req = {
        "op": "manual_" + kind,
        "width": w,
        "height": h,
        **{k: int(v * (w if k.startswith("x") else h)) for k, v in values.items()},
    }
    if kind == "swipe":
        duration = float(body.get("duration", 0.3))
        if not math.isfinite(duration) or not 0.02 <= duration <= 5:
            raise ValueError("拖动时长须为 0.02 到 5 秒")
        req["duration"] = duration
    set_session_manual(info, True)
    if active_job is not None:
        active_job.flag.with_suffix(".flag.manual").touch()
    response = _rpc_once(info, req, timeout=10)
    if not response.get("ok"):
        raise DeviceUnavailable(response.get("error") or "预览操作失败")
    return {"sent": True}


def control(manager, body: dict) -> dict:
    """没有自动任务时接管仍在运行的游戏，不改写已结束任务的状态。"""
    if manager.current is not None and manager.current.state in LIVE + ("stopping",):
        raise ValueError("自动任务仍在运行，请先使用任务的接管按钮")
    enabled = body["manual"]
    if not isinstance(enabled, bool):
        raise ValueError("manual 必须是布尔值")
    set_takeover(enabled, manager.preview_session_file)
    manager.preview_manual = enabled
    return {"manual": enabled}


def stream(handler, session_file: Path | None = None) -> None:
    import cv2
    import numpy as np

    try:
        path, info = session_info(session_file)
        client = ScrcpySessionClient(path, info)
    except DeviceError as exc:
        handler._send(503, {"ok": False, "error": {"code": "unavailable", "message": str(exc)}})
        return
    try:
        handler.send_response(200)
        handler.send_header("Content-Type", "multipart/x-mixed-replace; boundary=frame")
        handler.send_header("Cache-Control", "no-store")
        handler.end_headers()
        while True:
            started = time.monotonic()
            h, w, raw = client.shot()
            img = np.frombuffer(raw, dtype=np.uint8).reshape(h, w, 3)
            ok, buf = cv2.imencode(".jpg", img, [cv2.IMWRITE_JPEG_QUALITY, 90])
            if not ok:
                raise DeviceUnavailable("预览帧编码失败")
            blob = buf.tobytes()
            handler.wfile.write(f"--frame\r\nContent-Type: image/jpeg\r\nContent-Length: {len(blob)}\r\n\r\n".encode())
            handler.wfile.write(blob + b"\r\n")
            handler.wfile.flush()
            time.sleep(max(0, 1 / 30 - (time.monotonic() - started)))
    except (OSError, DeviceError):
        # 用户关掉预览或任务回收了设备会话：结束这条流，画面保留最后一帧。
        pass
    finally:
        client.close()
