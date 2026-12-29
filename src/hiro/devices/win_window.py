"""DMM 窗口只读诊断。窗口调整仅支持已准入的插件任务。"""

from __future__ import annotations

import sys

from hiro import outcome

MIN_SIZE, MAX_SIZE = (540, 960), (1080, 1920)
WINDOW_CLASS, WINDOW_TITLE = "UnityWndClass", "gakumas"


def _user32():
    import ctypes

    u = ctypes.windll.user32
    try:  # noqa: SIM105
        u.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))  # PER_MONITOR_AWARE_V2：拿物理像素
    except Exception:  # noqa: BLE001  老系统没有这个函数
        pass
    return u


def find(title: str = WINDOW_TITLE) -> int | None:
    h = _user32().FindWindowW(WINDOW_CLASS, title)
    return int(h) or None


def client_size(hwnd: int) -> tuple[int, int]:
    import ctypes
    from ctypes import wintypes

    r = wintypes.RECT()
    _user32().GetClientRect(hwnd, ctypes.byref(r))
    return r.right - r.left, r.bottom - r.top


def frame_size(hwnd: int) -> tuple[int, int]:
    """窗口外框比客户区多出的宽、高（边框 + 标题栏，物理像素）。"""
    import ctypes
    from ctypes import wintypes

    u = _user32()
    win, cli = wintypes.RECT(), wintypes.RECT()
    u.GetWindowRect(hwnd, ctypes.byref(win))
    u.GetClientRect(hwnd, ctypes.byref(cli))
    return (win.right - win.left) - (cli.right - cli.left), (win.bottom - win.top) - (cli.bottom - cli.top)


def work_area() -> tuple[int, int, int, int]:
    """主显示器工作区（去掉任务栏）(left, top, right, bottom)，物理像素。"""
    import ctypes
    from ctypes import wintypes

    r = wintypes.RECT()
    _user32().SystemParametersInfoW(0x0030, 0, ctypes.byref(r), 0)  # SPI_GETWORKAREA
    return r.left, r.top, r.right, r.bottom


def fit_size(work_height: int, frame_height: int) -> tuple[int, int] | None:
    """按规则算目标客户区：高 = 工作区高 − 外框高，宽按 9:16，夹到上限；比下限小返回 None。"""
    h = min(work_height - frame_height, MAX_SIZE[1])
    w = round(h * 9 / 16)
    return (w, h) if (w, h) >= MIN_SIZE and h >= MIN_SIZE[1] else None


def target_size(hwnd: int) -> tuple[int, int] | None:
    _, top, _, bottom = work_area()
    return fit_size(bottom - top, frame_size(hwnd)[1])


def center_pos(win_w: int, win_h: int, work: tuple[int, int, int, int]) -> tuple[int, int]:
    """窗口（外框尺寸 win_w x win_h）放在工作区正中的左上角坐标；放不下时贴工作区左上角，保证标题栏在屏幕内。"""
    left, top, right, bottom = work
    return max(left, left + (right - left - win_w) // 2), max(top, top + (bottom - top - win_h) // 2)


def center(title: str = WINDOW_TITLE) -> tuple[int, int] | None:
    """兼容旧调用，插件模式不移动窗口。"""
    return None


Rect = tuple[int, int, int, int]  # (left, top, right, bottom)，物理像素
TITLE_GRIP = (100, 30)  # 标题栏至少要露出这么宽 / 高在工作区里，才算「在屏幕上、拖得动」


def on_screen(rect: Rect, work: Rect) -> bool:
    """窗口标题栏是不是在主显示器工作区里（露出 TITLE_GRIP 那么大一块），手能拖到。
    已知限制：work 只是主显示器工作区，窗口摆在副屏会被判成「不在屏幕上」，结束时拉回主屏（和以前一律居中一样，不是回退）。"""
    left, top, right, _ = rect
    wl, wt, wr, wb = work
    gx, gy = TITLE_GRIP
    return top >= wt and top + gy <= wb and left + gx <= wr and right - gx >= wl


def restore_pos(start: Rect | None, now: Rect, work: Rect, *, iconic: bool) -> tuple[int, int] | None:
    """任务结束时游戏窗口该挪到哪（左上角），不用挪返回 None（N211）。
    - 开局前的位置在（主显示器）屏幕上：挪回那里（和别的程序分好屏时，不挪进别人的区域）；
    - 没记到 / 那时就不在屏幕上：现在出屏或最小化了才挪到工作区正中，其余不动（原来一律居中，压进了 MuMu 的区域）。
    「在屏幕上就不动」只指主显示器：窗口在副屏时按出屏处理，会被拉回主屏。
    iconic 时 now 是最小化外框（尺寸不是真实窗口尺寸），要居中的调用方得先还原再用还原后的外框重算（见 restore）。"""
    if start is not None and on_screen(start, work):
        return None if (start[0], start[1]) == (now[0], now[1]) and not iconic else (start[0], start[1])
    if iconic or not on_screen(now, work):
        return center_pos(now[2] - now[0], now[3] - now[1], work)
    return None


def _rect(hwnd: int) -> Rect:
    import ctypes
    from ctypes import wintypes

    r = wintypes.RECT()
    _user32().GetWindowRect(hwnd, ctypes.byref(r))
    return r.left, r.top, r.right, r.bottom


def rect(title: str = WINDOW_TITLE) -> Rect | None:
    """游戏窗口外框 (left, top, right, bottom)；找不到窗口返回 None。"""
    hwnd = find(title)
    return None if hwnd is None else _rect(hwnd)


def restore(start: Rect | None, title: str = WINDOW_TITLE) -> None:
    """兼容旧调用，插件模式不移动窗口。"""
    return None


def ensure(size: tuple[int, int] | None = None, title: str = WINDOW_TITLE) -> tuple[tuple[int, int], tuple[int, int]]:
    raise RuntimeError("Win32 调窗已停用，请迁移到 DMM 插件任务入口")


def main(argv: list[str]) -> int:
    if argv:
        outcome.stop("Win32 调窗已停用，请迁移到 DMM 插件任务入口")
        return 2
    hwnd = find()
    if hwnd is None:
        outcome.stop("找不到游戏窗口")
        return 2
    w, h = client_size(hwnd)
    print(f"client {w}x{h}，work area {work_area()}，frame {frame_size(hwnd)}，target {target_size(hwnd)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(outcome.main(main, sys.argv[1:]))
