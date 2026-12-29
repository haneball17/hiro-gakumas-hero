"""N98（G3r3 Windows）：运行环境同步时本机有 cargo，setup 先本地编译考试引擎 Rust 后端，编不过（gnu 工具链没 gcc 等）
刷一大段红色「maturin failed」cargo 报错，才退回预编译包装好。玩家机器上编不编得过都不该刷屏。
现在先下预编译包；下不到（改过 Rust 源码还没出包、离线）且有 cargo 才本地编译，编译输出写进日志，失败只说一句。"""

import os
import shutil
import stat
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
START, END = "# 考试引擎的 Rust 后端", "# 独立考试出牌插件"
RED = "error: failed to run custom build command for mimalloc"


def _block(script: str) -> str:
    text = (ROOT / "scripts" / script).read_text(encoding="utf-8")
    return text[text.index(START) : text.index(END)]


def _exe(path: Path, body: str) -> None:
    path.write_text("#!/bin/bash\n" + body, encoding="utf-8", newline="\n")
    path.chmod(path.stat().st_mode | stat.S_IEXEC)


def _run(tmp_path, *, prebuilt_ok: bool, cargo: bool):
    tmp_path = tmp_path / "setup with spaces"
    tmp_path.mkdir()
    bin_ = tmp_path / "bin"
    bin_.mkdir()
    calls = tmp_path / "calls"
    (tmp_path / ".venv").mkdir()
    _exe(bin_ / "uv", 'echo "uv $*" >> calls\n')
    if cargo:
        _exe(bin_ / "cargo", "exit 0\n")
    engine = 'echo "  预编译包装好了"; exit 0' if prebuilt_ok else 'echo "  ⚠ 没有对应的预编译包"; exit 1'
    _exe(
        tmp_path / "py",
        'echo "py $*" >> calls\n'
        f'case "$*" in\n'
        f'  *maturin*) echo "{RED}" >&2; echo "💥 maturin failed" >&2; exit 1;;\n'
        f"  *engine_rs.py*) {engine};;\n"
        f"esac\n",
    )
    bash = "bash"
    if os.name == "nt" and (git := shutil.which("git")):
        git_bash = Path(git).resolve().parents[1] / "bin/bash.exe"
        if git_bash.is_file():
            bash = str(git_bash)
    setup = 'set -euo pipefail\nexport PATH="$PWD/bin" PY="$PWD/py"\n'
    r = subprocess.run(
        [bash, "-c", setup + _block("setup.sh") + 'printf "%s" "$PWD" > cwd'],
        cwd=tmp_path,
        capture_output=True,
        encoding="utf-8",
        check=True,
    )
    cwd = (tmp_path / "cwd").read_text(encoding="utf-8")
    log = tmp_path / ".venv" / "engine-rs-build.log"
    return r.stdout + r.stderr, calls.read_text(encoding="utf-8"), log, f"{cwd}/.venv/{log.name}"


def test_prebuilt_first_even_with_cargo(tmp_path):
    out, calls, _, _ = _run(tmp_path, prebuilt_ok=True, cargo=True)
    assert "engine_rs.py install" in calls
    assert "maturin" not in calls  # 预编译包装上了就不编译
    assert RED not in out


def test_compile_only_when_no_prebuilt_and_quiet(tmp_path):
    out, calls, log, log_path = _run(tmp_path, prebuilt_ok=False, cargo=True)
    assert calls.index("engine_rs.py install") < calls.index("maturin develop")  # 先试预编译包
    assert RED not in out and "maturin failed" not in out  # 编译报错不刷屏
    assert RED in log.read_text(encoding="utf-8")  # 写进日志
    assert log_path in out and "Python 版" in out  # 一句话：原因在哪个日志、退回 Python 版


def test_no_cargo_no_prebuilt_falls_back(tmp_path):
    out, calls, _, _ = _run(tmp_path, prebuilt_ok=False, cargo=False)
    assert "engine_rs.py install" in calls
    assert "maturin" not in calls and "Python 版" in out


def test_setup_ps1_prebuilt_first_and_build_log():
    """跨平台核对脚本。先调 engine_rs.py install，maturin 在它后面、输出重定向进日志。"""
    block = _block("setup.ps1")
    assert block.index("engine_rs.py install") < block.index("maturin develop")
    line = next(ln for ln in block.splitlines() if "maturin develop" in ln)
    assert "*>" in line or ("2>&1" in line and ">" in line.replace("2>&1", "")), line
    assert "engine-rs-build.log" in block


@pytest.mark.parametrize("script", ["setup.sh", "setup.ps1"])
def test_block_markers_present(script):
    assert _block(script)
