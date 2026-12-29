"""仅供开发使用的 Win32 只读截图诊断。"""

from __future__ import annotations

import argparse
import json
import time
from pathlib import Path

from hiro.devices.dmm_win32 import DmmWin32Device


def window_rect(hwnd):
    import ctypes
    from ctypes import wintypes

    r = wintypes.RECT()
    ctypes.windll.user32.GetWindowRect(int(hwnd), ctypes.byref(r))
    return [r.left, r.top, r.right, r.bottom]


def is_admin():
    import ctypes

    try:
        return bool(ctypes.windll.shell32.IsUserAnAdmin())
    except Exception:  # noqa: BLE001
        return None


def save(img, path):
    import cv2

    cv2.imwrite(str(path), img)


def shots(out: Path, n: int) -> dict:
    rep = {"admin": is_admin(), "methods": {}}
    for method in ("printwindow", "gdi"):
        dev = DmmWin32Device(capture=method)
        row = {}
        try:
            dev.connect()
            ts = []
            for _ in range(n):
                t = time.perf_counter()
                img = dev.screenshot()
                ts.append((time.perf_counter() - t) * 1000)
            row = {
                "ok": True,
                "logical": list(img.shape[1::-1]),
                "native": list(dev.screen.native),
                "orientation": dev.orientation,
                "ms_median": round(sorted(ts)[len(ts) // 2], 1),
                "ms_max": round(max(ts), 1),
                "mean": round(float(img.mean()), 1),
                "alive": dev.alive(),
                "window": window_rect(dev._hwnd),
            }
            save(img, out / f"shot-{method}.png")
        except Exception as e:  # noqa: BLE001
            row = {"ok": False, "error": f"{type(e).__name__}: {e}"}
        finally:
            dev.close()
        rep["methods"][method] = row
    return rep


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("stage", choices=("shots",))
    ap.add_argument("--out", required=True)
    ap.add_argument("--n", type=int, default=10)
    a = ap.parse_args()
    out = Path(a.out)
    out.mkdir(parents=True, exist_ok=True)
    rep = shots(out, max(5, a.n))
    (out / f"report-{a.stage}.json").write_text(json.dumps(rep, ensure_ascii=False, indent=1), encoding="utf-8")
    print(json.dumps({k: v for k, v in rep.items() if k != "rounds"}, ensure_ascii=False))


if __name__ == "__main__":
    main()
