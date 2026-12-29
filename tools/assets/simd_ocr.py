"""装缺省的文字识别后端 SIMD PaddleOCR（PP-OCRv6 small）：辅助程序、模型、.NET 10 Runtime（Windows 和 macOS）。

usage: python tools/assets/simd_ocr.py [--deps DIR] [--no-dotnet] [--force]

Windows 和 macOS 上做事（11-26 起 Mac 也缺省用 SIMD：Apple Vision 在 macOS 27.2.1 里每个进程只能读一次；其他系统用 RapidOCR）。装的东西都在依赖目录 deps 下
（HIRO_SIMD_DEPS，缺省仓库根的 .deps），不要管理员权限、不改系统 PATH：
1. 辅助程序 + 模型：本仓库 GitHub Release ocr-simd-v2 的一个 zip（tools/assets/pack_simd_ocr.py 打的），下载、校验 SHA256、解压到
   deps/simd-ocr 和 deps/SimdPaddleOCR/models；已经装好且是同一个版本就不重复下载。
2. .NET 10 Runtime：系统里已有就用系统的；没有就先从本仓库 Release dotnet-runtime-<版本>（微软官方包原样镜像，钉 SHA512）下好解到 deps/dotnet，
   镜像下不到再用微软官方的 dotnet-install.ps1 / .sh 装（运行时 hiro.vision.simd_deps 给辅助进程设 DOTNET_ROOT）。
   微软 CDN 在有的网络下很慢、时断时续（G1 第 5 轮 11-26：Mac 装环境时光下运行时就用了约 13 分钟，GitHub 镜像 9 秒）。

SIMD 是「装好才用」：这个脚本失败不算安装失败。退出码 0 = SIMD 可用（或不是 Windows、不用装）；1 = 没装成，识别会退回 RapidOCR，原因打在输出里。
安装脚本 scripts/setup.ps1 和桌面版首次安装都把非零当成「可选步骤没做成」，只提示、不中断。
"""

from __future__ import annotations

import argparse
import hashlib
import importlib.util
import platform
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
import time
import urllib.request
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
TAG = "ocr-simd-v2"
ASSET = "ocr-simd-v2.zip"
URL = f"https://github.com/matto49/hiro-gakumas-hero/releases/download/{TAG}/{ASSET}"
# 资产还没发布：发了 Release 之后，把 pack_simd_ocr.py 打印的 SHA256 填到这里（填之前下载会直接跳过，识别用 RapidOCR）
SHA256 = (
    "cb00487fbdfe669a50b783e6b2bb3a736f7b6c5cb0d8df409fc6c2e86949fbc0"  # Release ocr-simd-v2（PP-OCRv6 small，25.5 MB）
)
DOTNET_INSTALL_URL = "https://dot.net/v1/dotnet-install.ps1"
DOTNET_INSTALL_SH_URL = "https://dot.net/v1/dotnet-install.sh"  # macOS
DOTNET_CHANNEL = "10.0"
DOTNET_MIRROR_VERSION = "10.0.15"
DOTNET_MIRROR_URL = (
    f"https://github.com/matto49/hiro-gakumas-hero/releases/download/dotnet-runtime-{DOTNET_MIRROR_VERSION}/{{name}}"
)
# (sys.platform, 机器) → (镜像里的文件名, 微软 releases.json 里的 SHA512)
DOTNET_MIRROR = {
    ("darwin", "arm64"): (
        f"dotnet-runtime-{DOTNET_MIRROR_VERSION}-osx-arm64.tar.gz",
        "185c264d9e45f14da8c0b2b49a24d3a7aea471999a83aeed7a2bf164430292aabc15d9c22d2eb44b26576a4e331ca0f6b564805eb2f6588d5a290f026b86cce0",
    ),
    ("win32", "amd64"): (
        f"dotnet-runtime-{DOTNET_MIRROR_VERSION}-win-x64.zip",
        "06f0bedd59ae4ac722ada805a6d6bbf605bcdc790c71f59b7003878072902b5cde5dec8c40c0baa81192660d4748e9d79afdbdcb0c0ea9d6b821d0a044c4c6dd",
    ),
}
TOP_DIRS = ("simd-ocr", "SimdPaddleOCR")  # zip 里的两个顶层目录；顶层的文件（NOTICE、许可证）装好后放进 deps/simd-ocr
STAMP = ".simd-asset-sha256"  # 装好的资产的 SHA256，写在 deps 根（不在会被整个换掉的两个目录里）；和 SHA256 对得上就不重复下载

CONNECT_TIMEOUT = 30  # 连不上 / 一次读卡住超过这么久就放弃这次
DOWNLOAD_DEADLINE = 1800  # 一个文件整个下载最多这么久
ATTEMPTS = 3
BACKOFF = 5
DOTNET_TIMEOUT = 900  # dotnet-install.ps1 最多跑这么久


def _simd_deps():
    """hiro.vision.simd_deps（只用标准库）按路径加载：本脚本可以用任何 Python 跑，不要求先装好 hiro。"""
    spec = importlib.util.spec_from_file_location("hiro_simd_deps", ROOT / "src/hiro/vision/simd_deps.py")
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


simd_deps = _simd_deps()


class InstallError(Exception):
    """没装成；消息是给人看的原因。"""


def pinned(sha: str) -> bool:
    return re.fullmatch(r"[0-9a-f]{64}", sha) is not None


def _sha_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def download(url: str, dst: Path, *, timeout: float = CONNECT_TIMEOUT, deadline: float = DOWNLOAD_DEADLINE) -> None:
    """下到 dst（先写 .part 再改名）。连接 / 读超时 timeout 秒、整个下载超过 deadline 秒就报错。"""
    dst.parent.mkdir(parents=True, exist_ok=True)
    part = dst.with_suffix(dst.suffix + ".part")
    end = time.monotonic() + deadline
    try:
        with urllib.request.urlopen(url, timeout=timeout) as r, part.open("wb") as f:
            while chunk := r.read(1 << 20):
                f.write(chunk)
                if time.monotonic() > end:
                    raise TimeoutError(f"下载超过 {deadline:.0f} 秒")
        part.replace(dst)
    finally:
        part.unlink(missing_ok=True)


def _download_retry(url: str, dst: Path, **kw) -> None:
    for attempt in range(1, ATTEMPTS + 1):
        try:
            download(url, dst, **kw)
            return
        except OSError as e:  # URLError / TimeoutError / 连接中断都是 OSError
            if attempt == ATTEMPTS:
                raise InstallError(f"下载 {url} 失败：{e}") from e
            print(f"  下载没成功（{e}），{BACKOFF * attempt} 秒后重试（{attempt}/{ATTEMPTS}）", flush=True)
            time.sleep(BACKOFF * attempt)


def _extract(zf: zipfile.ZipFile, out: Path) -> None:
    """解到 out；有路径越界的条目（../ 或绝对路径）就整个拒绝。"""
    root = out.resolve()
    for info in zf.infolist():
        target = (out / info.filename).resolve()
        if root != target and root not in target.parents:
            raise InstallError(f"资产里有越界路径 {info.filename!r}，不解压")
    zf.extractall(out)


def _check_layout(staging: Path) -> None:
    missing = simd_deps.missing_files(staging)
    if missing:
        raise InstallError("资产里缺 " + "、".join(str(p.relative_to(staging)) for p in missing))


class RollbackFailed(InstallError):
    """换入新版本失败、恢复旧版本也没做完：旧文件的备份还在临时目录里，不能删。"""


def _swap_in(staging: Path, deps: Path, work: Path, sha: str) -> None:
    """把 staging 里的 TOP_DIRS 当一次更新换进 deps：都换成功才写新 stamp；任一步失败就把已经换进去的恢复成旧的
    （旧的备份在 work 里，提交成功之前不删），再把原来的异常抛出去。恢复也没做完抛 RollbackFailed（备份留着）。
    换的过程中 stamp 先写成 updating：中途进程被杀，下次因为 stamp 对不上会重新装，不会把半新半旧当成装好了。"""
    stamp = deps / STAMP
    prev_stamp = stamp.read_text() if stamp.is_file() else None
    state: dict[str, list[bool]] = {}  # 目录名 → [旧的已经挪到备份, 新的已经放进 deps]
    try:
        stamp.write_text("updating\n")
        for name in TOP_DIRS:
            cur, old = deps / name, work / f"old-{name}"
            state[name] = flags = [False, False]
            if cur.exists():
                cur.replace(old)
                flags[0] = True
            (staging / name).replace(cur)
            flags[1] = True
        stamp.write_text(sha + "\n")
    except BaseException:
        try:
            for name, (moved_old, placed_new) in reversed(state.items()):
                if placed_new:
                    shutil.rmtree(deps / name)
                if moved_old:
                    (work / f"old-{name}").replace(deps / name)
            if prev_stamp is None:
                stamp.unlink(missing_ok=True)
            else:
                stamp.write_text(prev_stamp)
        except OSError as e:
            raise RollbackFailed(
                f"换入新版本失败、恢复旧版本也没做完：{e}；旧文件的备份在 {work}，可以手动拷回 {deps}"
            ) from e
        raise


def fetch_asset(deps: Path, *, url: str | None = None, sha: str | None = None, force: bool = False) -> bool:
    """装辅助程序和模型到 deps。已经是这个版本就不动，返回 False；这次装了返回 True；没装成抛 InstallError。
    url / sha 缺省取模块常量 URL / SHA256（测试里传本机 http.server 的）。"""
    url, sha = url or URL, sha or SHA256
    if not pinned(sha):
        raise InstallError(f"{TAG} 资产还没发布（SHA256 没填）")
    stamp = deps / STAMP
    # 文件齐了、且不是别的版本的资产（没有 stamp 的是开发者自己用 build-simd-ocr.ps1 编的：不覆盖，要换用 --force）就不动
    if not force and not simd_deps.missing_files(deps) and (not stamp.is_file() or stamp.read_text().strip() == sha):
        return False
    deps.mkdir(parents=True, exist_ok=True)
    work = Path(tempfile.mkdtemp(prefix="simd-", dir=deps))
    keep_work = False
    try:
        zpath = work / ASSET
        print(f"下载 {url}", flush=True)
        _download_retry(url, zpath)
        if (got := _sha_file(zpath)) != sha:
            raise InstallError(f"{ASSET} 校验不对：{got}（应为 {sha}）")
        staging = work / "out"
        try:
            with zipfile.ZipFile(zpath) as zf:
                _extract(zf, staging)
        except zipfile.BadZipFile as e:
            raise InstallError(f"{ASSET} 不是有效的 zip：{e}") from e
        _check_layout(staging)
        for extra in staging.iterdir():  # 许可证 / NOTICE 跟着辅助程序放
            if extra.is_file():
                shutil.move(extra, staging / "simd-ocr" / extra.name)
        _swap_in(staging, deps, work, sha)
        return True
    except RollbackFailed:
        keep_work = True
        raise
    finally:
        if not keep_work:
            shutil.rmtree(work, ignore_errors=True)


def _sha512_file(path: Path) -> str:
    h = hashlib.sha512()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _extract_tar(tf: tarfile.TarFile, out: Path) -> None:
    """解 .tar.gz 到 out；有路径越界、指向外面的链接或特殊文件就整个拒绝。"""
    root = out.resolve()
    for m in tf.getmembers():
        target = (out / m.name).resolve()
        bad = root != target and root not in target.parents
        if m.issym() or m.islnk():
            link = (target.parent / m.linkname).resolve() if m.issym() else (out / m.linkname).resolve()
            bad = bad or (root != link and root not in link.parents)
        elif not (m.isfile() or m.isdir()):
            bad = True
        if bad:
            raise InstallError(f".NET 镜像包里有不安全的条目：{m.name}")
    # 上面已逐条检查；新版 Python 不带 filter 会报弃用警告，老的 3.10 小版本没有这个参数
    if hasattr(tarfile, "fully_trusted_filter"):
        tf.extractall(out, filter="fully_trusted")  # noqa: S202
    else:
        tf.extractall(out)  # noqa: S202


def _install_from_mirror(deps: Path) -> bool:
    """从本仓库 Release 的镜像装 .NET Runtime 到 deps/dotnet。这个平台没有镜像返回 False；下载 / 校验 / 解压失败抛 InstallError。"""
    key = (sys.platform, platform.machine().lower())
    if key not in DOTNET_MIRROR:
        return False
    name, sha512 = DOTNET_MIRROR[key]
    tmp = deps / "tmp"
    pkg = tmp / name
    staging = tmp / "dotnet-staging"
    print(f"下载 .NET {DOTNET_MIRROR_VERSION} Runtime（本仓库镜像，约 35 MB）", flush=True)
    try:
        _download_retry(DOTNET_MIRROR_URL.format(name=name), pkg)
        if (got := _sha512_file(pkg)) != sha512:
            raise InstallError(f".NET 镜像包 SHA512 对不上（{got[:16]}…），不用它")
        shutil.rmtree(staging, ignore_errors=True)
        staging.mkdir(parents=True)
        try:
            if name.endswith(".zip"):
                with zipfile.ZipFile(pkg) as zf:
                    _extract(zf, staging)
            else:
                with tarfile.open(pkg, "r:gz") as tf:
                    _extract_tar(tf, staging)
        except (OSError, zipfile.BadZipFile, tarfile.TarError) as e:
            raise InstallError(f".NET 镜像包解不开：{e}") from e
        target = deps / "dotnet"
        shutil.rmtree(target, ignore_errors=True)
        staging.replace(target)
    finally:
        pkg.unlink(missing_ok=True)
        shutil.rmtree(staging, ignore_errors=True)
    if simd_deps.find_dotnet(deps) is None:
        raise InstallError(f"镜像解完了但在 {deps / 'dotnet'} 里找不到能用的 .NET {DOTNET_CHANNEL} Runtime")
    return True


def install_dotnet(deps: Path, *, timeout: float = DOTNET_TIMEOUT) -> bool:
    """系统里或 deps/dotnet 里已经有 .NET 10 Runtime 就不装，返回 False；装了返回 True；没装成抛 InstallError。
    先用本仓库 Release 的镜像（钉 SHA512）；没有这个平台的镜像或镜像没装成，再用微软官方 dotnet-install.ps1 / .sh。
    都装到 deps/dotnet：不要管理员权限、不改系统 PATH（-NoPath）。"""
    if simd_deps.find_dotnet(deps) is not None:
        return False
    try:
        if _install_from_mirror(deps):
            return True
    except (InstallError, OSError) as e:  # OSError：建目录 / 换目录失败（磁盘满、权限、被占用）
        print(f"  镜像没装成（{e}），改用微软官方安装脚本", flush=True)  # 不算降级：安装脚本换下载源
    target = deps / "dotnet"
    win = sys.platform == "win32"
    url = DOTNET_INSTALL_URL if win else DOTNET_INSTALL_SH_URL
    script = deps / "tmp" / ("dotnet-install.ps1" if win else "dotnet-install.sh")
    print(f"下载 {url}（.NET {DOTNET_CHANNEL} Runtime 约 30 MB）", flush=True)
    _download_retry(url, script, deadline=120)
    if win:
        cmd = ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(script)]
        cmd += ["-Runtime", "dotnet", "-Channel", DOTNET_CHANNEL, "-InstallDir", str(target), "-NoPath"]
    else:  # macOS：官方 dotnet-install.sh，同样装到 deps/dotnet、不改 PATH、不要管理员权限
        cmd = [
            "bash",
            str(script),
            "--runtime",
            "dotnet",
            "--channel",
            DOTNET_CHANNEL,
            "--install-dir",
            str(target),
            "--no-path",
        ]
    try:
        r = subprocess.run(cmd, timeout=timeout, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except (OSError, subprocess.SubprocessError) as e:
        raise InstallError(f"{script.name} 没能跑完：{e}") from e
    finally:
        script.unlink(missing_ok=True)
    if r.returncode:
        raise InstallError(f"{script.name} 退出码 {r.returncode}")
    if simd_deps.find_dotnet(deps) is None:
        raise InstallError(f"装完了但在 {target} 里找不到能用的 .NET {DOTNET_CHANNEL} Runtime")
    return True


def run(
    deps: Path, *, dotnet: bool = True, force: bool = False, url: str | None = None, sha: str | None = None
) -> list[str]:
    """两样都试一遍（一样失败不挡着另一样），返回没装成的原因（空 = 都好了）。"""
    problems = []
    try:
        new = fetch_asset(deps, url=url, sha=sha, force=force)
        print("辅助程序和模型：" + ("装好了（新装）" if new else "已经是最新"))
    except (InstallError, OSError, zipfile.BadZipFile) as e:
        problems.append(f"辅助程序 / 模型没装成：{e}")
    if dotnet:
        try:
            print(".NET 10 Runtime：" + ("装好了（新装）" if install_dotnet(deps) else "已经有"))
        except (InstallError, OSError) as e:
            problems.append(f".NET 10 Runtime 没装成：{e}")
    return problems


def _install_rapidocr_fallback() -> bool:
    """SIMD 装不上时按需安装 RapidOCR 备用包与模型。返回是否装好。"""
    script = ROOT / "tools" / "assets" / "rapid_models.py"
    if not script.is_file():
        return False
    print("正在按需安装备用文字识别 RapidOCR（约 33 MB）…", flush=True)
    try:
        r = subprocess.run(
            [sys.executable, str(script), "--with-pkg"],
            cwd=str(ROOT),
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except OSError as e:
        print(f"  ⚠ 启动 RapidOCR 备用安装失败：{e}", flush=True)
        return False
    if r.returncode == 0:
        print("备用文字识别 RapidOCR 已就绪", flush=True)
        return True
    print(
        "  ⚠ RapidOCR 备用安装也没成功（可网络恢复后重跑安装，或手动运行 python tools/assets/rapid_models.py --with-pkg）",
        flush=True,
    )
    return False


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--deps", default=None, help="依赖目录（缺省 HIRO_SIMD_DEPS，再缺省仓库根的 .deps）")
    ap.add_argument("--no-dotnet", action="store_true", help="不装 .NET 10 Runtime（只装辅助程序和模型）")
    ap.add_argument("--force", action="store_true", help="已经装好也重新下载")
    ap.add_argument("--fallback-rapidocr", action="store_true", help="SIMD 安装失败时自动按需安装 RapidOCR 备用")
    args = ap.parse_args(argv)
    if sys.platform not in ("win32", "darwin"):
        print("SIMD OCR 只在 Windows / macOS 上装（其他系统用 RapidOCR）：跳过")
        return 0
    deps = Path(args.deps) if args.deps else simd_deps.deps_dir()
    problems = run(deps, dotnet=not args.no_dotnet, force=args.force)
    if why := simd_deps.unusable_reason(deps):
        problems.append(f"SIMD 现在用不了：{why}")
    if problems:
        # 都打到标准输出：安装脚本把 stderr 当错误记录，这里不算安装错误
        print(
            "SIMD OCR 没装成，文字识别将改用 RapidOCR 备用（不影响使用；网络好了重跑本脚本即可）："
        )  # 不算降级：安装脚本自己的总结；运行时用哪种识别由识别模块记
        for p in dict.fromkeys(problems):
            print("  - " + p)
        if args.fallback_rapidocr:
            _install_rapidocr_fallback()
        return 1
    print(f"SIMD OCR 可用（{deps}）：文字识别缺省用 SIMD")
    return 0


if __name__ == "__main__":
    sys.exit(main())
