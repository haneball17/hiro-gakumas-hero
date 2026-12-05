"""只留 opencv-python-headless（同一个 cv2 包装两份会互相覆盖，卸掉其中一个 cv2 就坏）。

基础依赖是 opencv-python-headless，但 play 组的 ddddocr（Windows / macOS）和按需装的 rapidocr-onnxruntime 都声明依赖完整版
opencv-python，所以每次装完都会两份并存（12-03 Windows / Mac 运行环境都是这样，12-01 装运行环境时带进来的）。N195。

setup 在所有依赖装完、自检之前跑一次：
1. 先按原版本重装一次 headless（确认装得上，wheel 进 uv 缓存）；装不上就什么都不动，退出 1。
2. 卸掉 opencv-python（这一步会删掉共用的 cv2 文件）。
3. 用缓存离线重装 headless，新开解释器验 `import cv2`。
4. 第 3 步不成：把 opencv-python 按原版本装回去（回到两份并存但 cv2 能用的状态），退出 1。
只有 headless 时也验一次 cv2，导入不了就重装 headless（上次停在第 2、3 步之间的情况）。

    python tools/assets/opencv_headless.py      # 用当前解释器的环境；需要 PATH 里有 uv
"""

from __future__ import annotations

import subprocess
import sys
from importlib import metadata


def _version(name: str) -> str | None:
    try:
        return metadata.version(name)
    except metadata.PackageNotFoundError:
        return None


def _uv(*args: str) -> bool:
    return subprocess.run(["uv", "pip", *args, "--python", sys.executable, "-q"], check=False).returncode == 0


def _install_headless(version: str, *, offline: bool = False) -> bool:
    extra = ["--offline"] if offline else []
    return _uv("install", *extra, "--reinstall", "--no-deps", f"opencv-python-headless=={version}")


def cv2_ok() -> bool:
    """新开解释器验 cv2 能导入、能用（本进程可能已经加载过旧的 cv2）。"""
    code = "import cv2, numpy; cv2.imencode('.png', numpy.zeros((2, 2, 3), 'uint8'))"
    return subprocess.run([sys.executable, "-c", code], check=False, capture_output=True).returncode == 0


def main() -> int:
    full, headless = _version("opencv-python"), _version("opencv-python-headless")
    if full is None:
        if cv2_ok():
            print("opencv：只有 opencv-python-headless，cv2 能用，不用处理")
            return 0
        want = headless or "4.11.0.86"
        print(f"opencv：只有 headless 但 cv2 导入不了（上次清理没走完？），重装 opencv-python-headless {want}")
        return 0 if _install_headless(want) and cv2_ok() else 1
    want = headless or full
    print(f"opencv：卸掉 opencv-python {full}（ddddocr / rapidocr 带进来的），只留 opencv-python-headless {want}")
    if not _install_headless(want):  # 先确认装得上（顺便进缓存）：装不上就不动现状
        print("opencv：opencv-python-headless 装不上，保持现状（两份并存，cv2 能用）")
        return 1
    if not _uv("uninstall", "opencv-python"):
        print("opencv：卸 opencv-python 失败，保持现状")
        return 1
    if (_install_headless(want, offline=True) or _install_headless(want)) and cv2_ok():
        print("opencv：处理完，cv2 能用")
        return 0
    print(f"opencv：重装 headless 后 cv2 不能用，把 opencv-python {full} 装回去")
    restored = _uv("install", "--reinstall", "--no-deps", f"opencv-python=={full}") and cv2_ok()
    print("opencv：已恢复（两份并存，cv2 能用）" if restored else "opencv：恢复也失败了：cv2 不能用，请重跑安装")
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
