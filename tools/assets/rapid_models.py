"""按需准备 RapidOCR 备用后端（HIRO_OCR=rapidocr）：可选安装 rapidocr_onnxruntime 包，并下载 PP-OCRv3 日文 / 英文识别模型到 cache/rapidocr，校验 SHA256。

usage: python tools/assets/rapid_models.py [--out cache/rapidocr] [--with-pkg]

Windows / macOS 默认用 SIMD OCR（PP-OCRv6 small），正常安装不再预先下载 RapidOCR；仅在 SIMD 装不上、运行时回退到 RapidOCR 或 Linux 上按需调用本脚本。
模型原来随 KAA 带（kotonebot-resource/models），去 KAA 后托管在本仓库的 GitHub Release ocr-models-v1：
PaddleOCR 的 PP-OCRv3（Apache-2.0），由 RapidOCR 转成 ONNX，见 Release 里的 NOTICE.txt。检测模型用 rapidocr_onnxruntime 包自带的。
已经下好、校验对的文件不重复下载。
"""

from __future__ import annotations

import argparse
import hashlib
import importlib.util
import os
import shutil
import subprocess
import sys
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
BASE = "https://github.com/matto49/hiro-gakumas-hero/releases/download/ocr-models-v1"
MODELS = {  # 文件名 → (地址, SHA256)
    "japan_PP-OCRv3_rec_infer.onnx": (
        f"{BASE}/japan_PP-OCRv3_rec_infer.onnx",
        "329eec1da950c729780712052b50aee602fadbdc985b7b4984394332a5cdd7e2",
    ),
    "en_PP-OCRv3_rec_infer.onnx": (
        f"{BASE}/en_PP-OCRv3_rec_infer.onnx",
        "ef7abd8bd3629ae57ea2c28b425c1bd258a871b93fd2fe7c433946ade9b5d9ea",
    ),
}
PKG_SPECS = ("rapidocr_onnxruntime~=1.4", "onnxruntime~=1.14.0", "numpy<2.0")


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _find_uv() -> str | None:
    env_uv = (os.environ.get("HIRO_UV") or "").strip()
    if env_uv and Path(env_uv).is_file():
        return env_uv
    return shutil.which("uv")


def install_package(python: str | Path | None = None) -> bool:
    """若当前环境未装 rapidocr_onnxruntime，则按需安装（保持 onnxruntime~=1.14 与 numpy<2 约束）。返回是否新装。"""
    py = Path(python) if python else Path(sys.executable)
    if python is None and importlib.util.find_spec("rapidocr_onnxruntime") is not None:
        return False
    uv = _find_uv()
    if uv:
        cmd = [uv, "pip", "install", "--python", str(py), "-q", *PKG_SPECS]
    else:
        cmd = [str(py), "-m", "pip", "install", "-q", *PKG_SPECS]
    print("按需安装 rapidocr_onnxruntime（约 15 MB）…", flush=True)
    try:
        r = subprocess.run(cmd, cwd=str(ROOT), creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except OSError as e:
        raise RuntimeError(f"无法启动安装命令（{cmd[0]}）：{e}") from e
    if r.returncode != 0:
        raise RuntimeError(f"安装 rapidocr_onnxruntime 失败（退出码 {r.returncode}）")
    return True


def fetch(out: Path) -> list[str]:
    """把缺的 / 校验不对的模型下到 out，返回这次下了哪些（按名字排序）。校验不对就退出（不留坏文件）。"""
    out.mkdir(parents=True, exist_ok=True)
    got = []
    for name, (url, sha) in sorted(MODELS.items()):
        dst = out / name
        if dst.exists() and _sha(dst.read_bytes()) == sha:
            continue
        print("下载", url, flush=True)
        with urllib.request.urlopen(url, timeout=300) as r:
            data = r.read()
        if (h := _sha(data)) != sha:
            sys.exit(f"{name} 校验不对：{h}（应为 {sha}）")
        tmp = dst.with_suffix(".part")
        tmp.write_bytes(data)
        tmp.replace(dst)
        got.append(name)
    return got


def main(argv: list[str] | None = None) -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--out", default=str(ROOT / "cache" / "rapidocr"))
    ap.add_argument("--with-pkg", action="store_true", help="若未安装 rapidocr_onnxruntime，同时安装 Python 包")
    args = ap.parse_args(argv)
    if args.with_pkg:
        try:
            install_package()
        except RuntimeError as e:
            sys.exit(str(e))
    got = fetch(Path(args.out))
    print("已下载：" + "、".join(got) if got else "模型都在，校验通过")


if __name__ == "__main__":
    main()
