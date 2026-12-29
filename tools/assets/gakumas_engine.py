"""下载并安装独立考试引擎插件的原生二进制（huochai67/gakumas-engine + tools/gakumas-engine/serve.patch）。

用法：
    python tools/assets/gakumas_engine.py hash                 # 12 位构建哈希（Release 标签 gakumas-engine-<哈希>）
    python tools/assets/gakumas_engine.py platform             # 本机平台键（darwin-arm64 / darwin-x86_64 / win32-amd64 / linux-x86_64）
    python tools/assets/gakumas_engine.py status [--deps DIR]  # 检查本机是否已装好可用二进制
    python tools/assets/gakumas_engine.py install [--deps DIR] [--force] [--if-enabled]  # 下载、校验 SHA256、原子安装
    python tools/assets/gakumas_engine.py manifest <目录>      # CI 用：生成 manifest.json（平台键 → 文件名 + sha256）

独立考试引擎是可选的实验功能、开关默认关（12-03 用户定），但预编译包跟运行环境一起装好（12-13 用户定：设置里有的能力，
资源默认全部下载好）：安装脚本直接跑 `install`。`--if-enabled` 只在插件打开（环境变量 HIRO_GAKUMAS_ENGINE=1、设置页勾选后
写进 settings.json 的 exam_engine_gakumas，或安装时设 HIRO_SETUP_GAKUMAS_ENGINE=1）时才下载，留给想省这 4 MB 的手动安装用。

只用 Python 标准库；装在 `.deps/gakumas-engine/`（或 HIRO_GAKUMAS_ENGINE_DEPS），不改系统 PATH、不需要管理员权限。
安装失败不中断 setup.sh / setup.ps1：运行时会自动回退到内置 SearchAdvisor / UINet / 规则。
"""

from __future__ import annotations

import argparse
import contextlib
import hashlib
import json
import os
import platform
import shutil
import stat
import subprocess
import sys
import tarfile
import tempfile
import time
import urllib.error
import urllib.request
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SPEC_DIR = ROOT / "tools" / "gakumas-engine"
UPSTREAM_REPO = "https://github.com/huochai67/gakumas-engine.git"
UPSTREAM_COMMIT = "ec30dd6fa3f60e5df80be2cc7e04de3bf0c82c82"
BASE = "https://github.com/matto49/hiro-gakumas-hero/releases/download"
TAG_PREFIX = "gakumas-engine-"
SUBDIR = "gakumas-engine"
STAMP = ".gakumas-engine-tag"

CONNECT_TIMEOUT = 30
DOWNLOAD_TIMEOUT = 300
ATTEMPTS = 3
BACKOFF = 3


def _hiro_home() -> Path:
    """与 hiro.cli.home.hiro_home 同一套规则（这个脚本只用标准库，不 import hiro）。"""
    env = os.environ.get("HIRO_HOME")
    if env:
        return Path(env)
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Application Support" / "hiro-console"
    if sys.platform == "win32":
        return Path(os.environ.get("APPDATA") or Path.home() / "AppData" / "Roaming") / "hiro-console"
    return Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local" / "share") / "hiro-console"


def wanted(home: Path | None = None) -> tuple[bool, str]:
    """要不要装：插件默认关，打开了（或安装时显式要求）才装。HIRO_GAKUMAS_ENGINE 显式写 0 压过设置。"""
    flag = os.environ.get("HIRO_GAKUMAS_ENGINE", "").strip().lower()
    if flag in ("0", "false", "off", "no"):
        return False, "HIRO_GAKUMAS_ENGINE=0，独立考试引擎已关闭"
    if flag in ("1", "true", "on", "yes"):
        return True, "HIRO_GAKUMAS_ENGINE=1"
    if os.environ.get("HIRO_SETUP_GAKUMAS_ENGINE", "").strip().lower() in ("1", "true", "on", "yes"):
        return True, "HIRO_SETUP_GAKUMAS_ENGINE=1"
    try:
        s = json.loads(((home or _hiro_home()) / "settings.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        s = {}
    if isinstance(s, dict) and s.get("exam_engine_gakumas") is True:
        return True, "设置里打开了「使用独立考试引擎」"
    return False, "独立考试引擎是可选的实验功能，默认关"


def default_deps_dir() -> Path:
    env = os.environ.get("HIRO_GAKUMAS_ENGINE_DEPS", "").strip()
    if env:
        return Path(env).expanduser()
    return ROOT / ".deps"


def binary_name(system: str | None = None) -> str:
    sys_name = (system or sys.platform).lower()
    return "gakumas.exe" if sys_name.startswith("win") else "gakumas"


def binary_path(deps: Path | None = None) -> Path:
    env = os.environ.get("HIRO_GAKUMAS_ENGINE_BIN", "").strip()
    if env:
        return Path(env).expanduser()
    return (deps or default_deps_dir()) / SUBDIR / binary_name()


def source_hash(spec_dir: Path = SPEC_DIR) -> str:
    """构建哈希：上游固定提交 + serve.patch（统一 LF），取 sha256 前 12 位。"""
    h = hashlib.sha256()
    h.update(f"upstream:{UPSTREAM_COMMIT}\n".encode())
    patch = spec_dir / "serve.patch"
    if patch.is_file():
        h.update(b"serve.patch\0")
        h.update(patch.read_bytes().replace(b"\r\n", b"\n") + b"\0")
    return h.hexdigest()[:12]


def release_tag(spec_dir: Path = SPEC_DIR) -> str:
    return TAG_PREFIX + source_hash(spec_dir)


def platform_key(system: str | None = None, machine: str | None = None) -> str:
    """平台键：darwin-arm64 / darwin-x86_64 / win32-amd64 / linux-x86_64（与 scripts/engine_rs.py 一致）。"""
    sys_name = (system or sys.platform).lower()
    mach = (machine or platform.machine()).lower()
    if sys_name.startswith("win"):
        return "win32-amd64" if mach in ("amd64", "x86_64") else f"win32-{mach}"
    cpu = {"aarch64": "arm64", "amd64": "x86_64"}.get(mach, mach)
    os_name = "darwin" if sys_name == "darwin" else "linux" if sys_name.startswith("linux") else sys_name
    return f"{os_name}-{cpu}"


def archive_platform_key(filename: str) -> str | None:
    """从归档文件名 `gakumas-engine-<platform_key>.(zip|tar.gz)` 提取平台键。"""
    if not filename.startswith(TAG_PREFIX):
        return None
    rest = filename[len(TAG_PREFIX) :]
    for suffix in (".tar.gz", ".zip"):
        if rest.endswith(suffix):
            key = rest[: -len(suffix)]
            if key in ("darwin-arm64", "darwin-x86_64", "win32-amd64", "linux-x86_64", "linux-arm64"):
                return key
    return None


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def write_manifest(dist: Path, spec_dir: Path = SPEC_DIR) -> dict:
    assets: dict[str, dict[str, str | int]] = {}
    for p in sorted(dist.iterdir()):
        if not p.is_file():
            continue
        key = archive_platform_key(p.name)
        if key is None:
            continue
        assets[key] = {
            "file": p.name,
            "sha256": _sha256_file(p),
            "bytes": p.stat().st_size,
        }
    if not assets:
        raise SystemExit(f"目录 {dist} 里没有找到 gakumas-engine-*.(tar.gz|zip)")
    manifest = {
        "upstream_commit": UPSTREAM_COMMIT,
        "source_hash": source_hash(spec_dir),
        "tag": release_tag(spec_dir),
        "assets": assets,
    }
    (dist / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
    return manifest


def _fetch(url: str, timeout: float = CONNECT_TIMEOUT) -> bytes:
    last_err: Exception | None = None
    for attempt in range(1, ATTEMPTS + 1):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "hiro-gakumas-hero-setup"})
            with urllib.request.urlopen(req, timeout=timeout) as r:  # noqa: S310  固定发布地址或用户环境变量
                return r.read()
        except (urllib.error.URLError, OSError) as e:
            last_err = e
            if attempt < ATTEMPTS:
                time.sleep(BACKOFF * attempt)
    assert last_err is not None
    raise last_err


def _safe_extract_zip(archive: Path, out: Path) -> None:
    root = out.resolve()
    with zipfile.ZipFile(archive) as zf:
        for info in zf.infolist():
            target = (out / info.filename).resolve()
            if root != target and root not in target.parents:
                raise ValueError(f"压缩包包含越界路径：{info.filename!r}")
        zf.extractall(out)


def _safe_extract_tar(archive: Path, out: Path) -> None:
    root = out.resolve()
    with tarfile.open(archive, "r:gz") as tf:
        members = tf.getmembers()
        for m in members:
            if m.issym() or m.islnk():
                raise ValueError(f"压缩包包含不支持的链接条目：{m.name!r}")
            target = (out / m.name).resolve()
            if root != target and root not in target.parents:
                raise ValueError(f"压缩包包含越界路径：{m.name!r}")
        tf.extractall(out, members=members)  # noqa: S202  已逐条校验路径与链接


def _child_env() -> dict[str, str]:
    """自检子进程的环境：去掉 API key 一类的密钥（同 hiro.search.gakumas_engine._child_env；这里是独立脚本，不 import hiro）。"""
    marks = ("API_KEY", "SECRET", "TOKEN", "PASSWORD")
    return {k: v for k, v in os.environ.items() if not any(m in k.upper() for m in marks)}


def _verify_binary(exe: Path) -> tuple[bool, str]:
    if not exe.is_file():
        return False, f"找不到二进制：{exe}"
    try:
        r = subprocess.run([str(exe), "serve", "--help"], capture_output=True, text=True, timeout=15, env=_child_env())
    except (OSError, subprocess.SubprocessError) as e:
        return False, f"运行 {exe} 失败：{e}"
    if r.returncode != 0:
        return False, f"{exe} 自检退出码 {r.returncode}：{(r.stderr or r.stdout).strip()[-200:]}"
    return True, "ok"


def status(deps: Path | None = None, spec_dir: Path = SPEC_DIR) -> tuple[bool, str]:
    env_bin = os.environ.get("HIRO_GAKUMAS_ENGINE_BIN", "").strip()
    if env_bin:
        exe = Path(env_bin).expanduser()
        ok, msg = _verify_binary(exe)
        return ok, (f"已就绪（HIRO_GAKUMAS_ENGINE_BIN={exe}）" if ok else f"HIRO_GAKUMAS_ENGINE_BIN 不可用：{msg}")
    d = deps or default_deps_dir()
    target_dir = d / SUBDIR
    exe = target_dir / binary_name()
    stamp = target_dir / STAMP
    want_tag = release_tag(spec_dir)
    if not exe.is_file():
        return False, f"未安装（缺少 {exe}）"
    cur_tag = stamp.read_text(encoding="utf-8").strip() if stamp.is_file() else ""
    if cur_tag and cur_tag != want_tag:
        return False, f"版本过期（已装 {cur_tag}，需要 {want_tag}）"
    ok, msg = _verify_binary(exe)
    return ok, (f"已就绪（{exe}，{cur_tag or 'local'}）" if ok else f"自检失败：{msg}")


def install(
    *,
    deps: Path | None = None,
    base: str | None = None,
    key: str | None = None,
    force: bool = False,
    spec_dir: Path = SPEC_DIR,
) -> tuple[bool, str]:
    """下载并原子安装本机平台的 gakumas-engine 二进制。不抛异常，返回 (是否成功, 说明)。"""
    d = deps or default_deps_dir()
    target_dir = d / SUBDIR
    exe = target_dir / binary_name()
    stamp = target_dir / STAMP
    want_tag = release_tag(spec_dir)

    if not force and exe.is_file() and stamp.is_file() and stamp.read_text(encoding="utf-8").strip() == want_tag:
        ok, _ = _verify_binary(exe)
        if ok:
            return True, f"gakumas-engine 已是最新（{want_tag}，跳过下载）"

    base_url = (base or os.environ.get("HIRO_GAKUMAS_ENGINE_BASE") or BASE).rstrip("/")
    plat = key or platform_key()
    try:
        manifest = json.loads(_fetch(f"{base_url}/{want_tag}/manifest.json", timeout=CONNECT_TIMEOUT))
    except (urllib.error.URLError, OSError, ValueError) as e:
        return False, f"没有找到预编译包 {want_tag}（当前版本还没出包或网络不通：{e}）"

    if manifest.get("source_hash") != source_hash(spec_dir):
        return False, f"预编译包 {want_tag} 的构建哈希对不上（{manifest.get('source_hash')}），拒绝安装"

    entry = (manifest.get("assets") or {}).get(plat)
    if not entry:
        return False, f"预编译包 {want_tag} 里没有本机平台 {plat}（可用 {sorted(manifest.get('assets') or {})}）"

    fname = str(entry.get("file") or "")
    want_sha = str(entry.get("sha256") or "")
    if not fname or len(want_sha) != 64:
        return False, f"预编译包 {want_tag} 清单格式无效"
    if archive_platform_key(fname) != plat:  # 文件名只认 gakumas-engine-<本机平台>.(zip|tar.gz)，不带路径
        return False, f"预编译包 {want_tag} 清单里的文件名不对：{fname!r}"

    try:
        blob = _fetch(f"{base_url}/{want_tag}/{fname}", timeout=DOWNLOAD_TIMEOUT)
    except (urllib.error.URLError, OSError) as e:
        return False, f"下载 {fname} 失败：{e}"

    got_sha = _sha256_bytes(blob)
    if got_sha != want_sha:
        return False, f"{fname} 的 SHA256 校验失败（{got_sha[:12]}… ≠ {want_sha[:12]}…）"

    d.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=".gakumas-engine-", dir=d) as tmp_str:
        tmp = Path(tmp_str)
        archive = tmp / fname
        archive.write_bytes(blob)
        stage = tmp / "stage"
        stage.mkdir()
        try:
            if fname.endswith(".zip"):
                _safe_extract_zip(archive, stage)
            elif fname.endswith(".tar.gz"):
                _safe_extract_tar(archive, stage)
            else:
                return False, f"不支持的压缩格式：{fname}"
        except (OSError, ValueError, zipfile.BadZipFile, tarfile.TarError) as e:
            return False, f"解压 {fname} 失败：{e}"

        want_bin_name = binary_name("win32" if plat.startswith("win32") else "posix")
        found = next((p for p in stage.rglob(want_bin_name) if p.is_file()), None)
        if found is None:
            return False, f"压缩包 {fname} 里找不到 {want_bin_name}"

        new_dir = tmp / "install"
        new_dir.mkdir()
        staged_exe = new_dir / want_bin_name
        shutil.copy2(found, staged_exe)
        if not plat.startswith("win32"):
            staged_exe.chmod(staged_exe.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
        for extra_name in ("NOTICE.txt", "LICENSE"):
            extra = next((p for p in stage.rglob(extra_name) if p.is_file()), None)
            if extra is not None:
                shutil.copy2(extra, new_dir / extra_name)
        (new_dir / STAMP).write_text(want_tag + "\n", encoding="utf-8")

        if plat == platform_key():
            ok, msg = _verify_binary(staged_exe)
            if not ok:
                return False, f"解压后自检失败：{msg}"

        backup = tmp / "backup"
        try:
            if target_dir.exists():
                target_dir.replace(backup)
            new_dir.replace(target_dir)
        except OSError as e:
            if backup.exists() and not target_dir.exists():
                with contextlib.suppress(OSError):
                    backup.replace(target_dir)
            return False, f"替换安装目录失败：{e}"

    return True, f"已安装 gakumas-engine（{want_tag}，{plat} → {target_dir / want_bin_name}）"


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="安装/检查 gakumas-engine 原生考试出牌二进制")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("hash")
    sub.add_parser("platform")
    p_st = sub.add_parser("status")
    p_st.add_argument("--deps", type=Path, default=None)
    p_in = sub.add_parser("install")
    p_in.add_argument("--deps", type=Path, default=None)
    p_in.add_argument("--force", action="store_true")
    p_in.add_argument("--if-enabled", action="store_true", help="只在插件打开时才下载（安装脚本用；没打开就跳过）")
    p_mf = sub.add_parser("manifest")
    p_mf.add_argument("dist", type=Path)
    args = ap.parse_args(argv)

    if args.cmd == "hash":
        print(source_hash())
        return 0
    if args.cmd == "platform":
        print(platform_key())
        return 0
    if args.cmd == "manifest":
        print(json.dumps(write_manifest(args.dist), ensure_ascii=False, indent=2))
        return 0
    if args.cmd == "status":
        ok, msg = status(args.deps)
        print(("  " if ok else "  ⚠ ") + msg)
        return 0 if ok else 1
    if args.if_enabled:
        want, why = wanted()
        if not want:
            print(f"  跳过 gakumas-engine 预编译包（{why}；要用时在设置页打开后重跑安装 / 更新运行环境）")
            return 0
    ok, msg = install(deps=args.deps, force=args.force)
    print(("  " if ok else "  ⚠ ") + msg)
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
