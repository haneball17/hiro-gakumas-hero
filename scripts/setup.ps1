# 一条命令装好实机游玩环境（Windows，PowerShell 版；步骤与 scripts/setup.sh 一一对应）：
# .venv（Python 3.10）→ 安装 → OCR 模型 → 识别用的游戏原图（resources/game_data）→ 模拟器主数据 + 主数据库 → 自检。
# 可重复跑，做过的步骤会跳过。需要 uv 和网络（不需要 git）。
#
#   powershell -NoProfile -ExecutionPolicy Bypass -File scripts\setup.ps1 [-NoData] [-OcrDevice auto|dml|cpu]
#
# -NoData：已用 HIRO_KAA_GAME_DATA / HIRO_MASTER_DB 指向现成数据时跳过下载。
# -OcrDevice：文字识别（RapidOCR）用的 onnxruntime。cpu（缺省）= 保持 CPU 版；auto / dml = 换成同版本的 onnxruntime-directml，有显卡就用 GPU
#   （DirectML，任意 DX12 显卡；整帧识别约 2 s → 0.4 s，CPU 占用和风扇声下降），没有时运行时自己退回 CPU。缺省不换：识别阈值、放大倍数都是按 CPU 版调的，GPU 版先显式打开、回归一致后再讨论默认开。
#   运行时再用 HIRO_OCR_DEVICE（auto / cuda / dml / cpu）选，见 hiro.vision.ocr.ocr_device_order。
#   CUDA 版（onnxruntime-gpu）要和 play 组钉的 1.14 及本机 CUDA 11.x / cuDNN 8 对得上，不自动装。
# 环境变量 HIRO_SETUP_EXTRAS：装哪些可选组，缺省 dev,play；桌面版给玩家装时传 play（不装 pytest / ruff / basedpyright 等开发工具）。
# -NoSimd：不装 SIMD 文字识别（下面第 2 步里的可选项）；桌面版安装程序把它当单独一步装，所以传这个开关。
# Windows 上没有 PlayCover：开局前设 HIRO_DEVICE（adb / mumu / leidian / dmm），见 AGENTS.md「设备」。
param([switch]$NoData, [switch]$NoSimd, [ValidateSet("auto", "dml", "cpu")][string]$OcrDevice = "cpu")
$ErrorActionPreference = "Stop"
# 中文提示与内嵌 Python 都按 UTF-8 传（PowerShell 5.1 默认用 ANSI 往管道写，中文会变成问号）
$OutputEncoding = [Console]::OutputEncoding = [Text.UTF8Encoding]::new($false)
$env:PYTHONUTF8 = "1"
$Root = Split-Path -Parent $PSScriptRoot
Set-Location $Root

function Step($t) { Write-Host ""; Write-Host "== $t" }
function Need($cmd, $hint) { if (-not (Get-Command $cmd -ErrorAction SilentlyContinue)) { throw "需要 $cmd（$hint）" } }

Need uv "https://docs.astral.sh/uv/getting-started/installation/"

Step "1/6 虚拟环境 .venv（Python 3.10）"
$Py = Join-Path $Root ".venv\Scripts\python.exe"
if (-not (Test-Path $Py)) {
    uv venv --quiet --python 3.10 .venv
    if ($LASTEXITCODE) { throw "建 .venv 失败" }
} else {
    Write-Host "已有 .venv（$(& $Py --version)）"
}

$Extras = if ($env:HIRO_SETUP_EXTRAS) { $env:HIRO_SETUP_EXTRAS } else { "dev,play" }
Step "2/6 安装本仓库（.[$Extras]）"
uv pip install --python $Py -e ".[$Extras]"
if ($LASTEXITCODE) { throw "安装失败" }
# DMM 截图的 WGC 后端（HIRO_DMM_CAPTURE=wgc，缺省关，N191）：开关打开时才装，--no-deps（windows-capture 声明依赖完整版 opencv-python，
# 和基础依赖的 opencv-python-headless 是同一个 cv2，两个都装会互相覆盖）；装完自检（导入 + 游戏开着时截一帧），不过就卸掉、保持 PrintWindow
if ($env:HIRO_DMM_CAPTURE -eq "wgc") {
    $WgcPkg = & $Py -c "from hiro.devices.wgc_capture import PACKAGE; print(PACKAGE)"
    uv pip install --python $Py -q --no-deps $WgcPkg
    & $Py -m hiro.devices.wgc_capture check
    if ($LASTEXITCODE) {
        Write-Host "  ⚠ WGC 截图没装好，已卸掉 windows-capture，截图保持 PrintWindow（HIRO_DMM_CAPTURE=wgc 时程序也会自动退回）"
        uv pip uninstall --python $Py -q windows-capture
    }
    $global:LASTEXITCODE = 0
}
# 文字识别：Windows 优先装 SIMD OCR（PP-OCRv6 small，约 26 MB + .NET 10 Runtime），成功时不再预装 RapidOCR（省 ~33 MB）。
# 仅在 SIMD 装不上、显式 -NoSimd（非桌面版按需模式）或显式 -OcrDevice dml/auto 时按需安装 RapidOCR。
$NeedRapidOcr = $false
if ($NoSimd) {
    if ($env:HIRO_RAPIDOCR_ON_DEMAND -eq "1") {
        Write-Host "  跳过 SIMD / RapidOCR（交由安装程序下一步按需安装）"
    } else {
        Write-Host "  跳过 SIMD 文字识别（-NoSimd），改用 RapidOCR"
        $NeedRapidOcr = $true
    }
} else {
    Write-Host "  SIMD 文字识别（Windows 缺省，约 26 MB，另需 .NET 10 Runtime）…"
    & $Py tools\assets\simd_ocr.py
    if ($LASTEXITCODE) {
        Write-Host "  ⚠ SIMD 文字识别没装上（原因见上面几行）：改为按需安装 RapidOCR 备用；网络好了重跑本脚本可补装 SIMD"
        $NeedRapidOcr = $true
    }
}
if ($OcrDevice -ne "cpu") {
    $NeedRapidOcr = $true
}
if ($NeedRapidOcr) {
    & $Py tools\assets\rapid_models.py --with-pkg
    if ($LASTEXITCODE) { throw "RapidOCR 备用文字识别安装失败（网络？）：可稍后重跑本脚本，或手动 python tools\assets\rapid_models.py --with-pkg" }
}

Step "3/6 识别用的游戏原图（本仓库 Release game-images-b9577da：技能卡 / 偶像卡 / 饮料 → resources/game_data，约 125 MB）"
if ($NoData) {
    Write-Host "跳过（-NoData）"
} else {
    & $Py tools\assets\game_images.py
    if ($LASTEXITCODE) { Write-Host "  ⚠ 游戏原图没下好（网络？）：卡面 / 偶像 / 饮料识别会退回 OCR；可稍后重跑本脚本" }
}

Step "4/6 游戏数据（模拟器主数据）+ 主数据库（社区公开 master，vertesan/gakumasu-diff；安装版下载本仓库 Release 里构建好的数据包，约 6 MB；再生成 game.db）"
if ($NoData) {
    Write-Host "跳过（-NoData）：模拟相关决策（轮间、饮料、考试预演）会退回社区规则"
} else {
    # 安装版（桌面程序装的 HIRO_HOME\src）：先按表下载数据包到 HIRO_HOME\master（hiro data update），失败再退回本地构建；
    # 开发环境（退出码 3）照旧用 fetch_master.py，数据跟着代码钉的版本、放在仓库里
    & $Py -m hiro.state.master_update
    $rc = $LASTEXITCODE
    if ($rc) {
        if ($rc -ne 3) { Write-Host "  数据包没装上，改用 fetch_master.py（整库约 38 MB；不行再下载 YAML 本地构建，约 216 MB / 2 分钟）…" }
        & $Py vendor/gakumas-player/scripts/fetch_master.py
        if ($LASTEXITCODE) {
            Write-Host "  ⚠ 模拟器主数据没装好（网络？）：可稍后重跑本脚本；没有时主数据查不到、模拟相关决策退回社区规则"
        } else {
            # 安装版：fetch_master.py 下到的是源码目录，HIRO_HOME\master 里的旧指针要挪开，程序才读刚下载的这份（开发环境不动）
            & $Py -m hiro.state.master_update --use-source-data
            if ($LASTEXITCODE) { Write-Host "  ⚠ 没能切到刚下载的这份数据（可能另一个更新正在进行）：装好后到设置页「游戏数据」看一下版本" }
            & $Py -m hiro.state.master_db
            if ($LASTEXITCODE) { Write-Host "  ⚠ 主数据库没生成成功：卡名 / 效果查不到，可稍后重跑本脚本" }
        }
    }
}

Step "5/6 考试引擎 Rust 后端与考试出牌算法（都可选）"
# 考试引擎的 Rust 后端（可选，快约 8 倍）：先下预编译包（GitHub Release，按源码哈希对版本、校验 sha256）；
# 下不到（改过 Rust 源码还没出包、离线）且有 Rust 工具链才本地编译；都不行就用 Python 版（同一套规则，结果相同）。
# N98（G3r3 Windows）：原来有 cargo 就先编译，编不过（N45：gnu 工具链没 gcc，mimalloc 编不了）刷一大段红色 cargo 报错才退预编译包。
# 编译输出写进日志，失败只说一句
$RsLog = Join-Path $Root ".venv\engine-rs-build.log"
& $Py scripts/engine_rs.py install --python $Py
if (-not $LASTEXITCODE) {
} elseif (Get-Command cargo -ErrorAction SilentlyContinue) {
    Write-Host "  没有对应的预编译包：本地编译 Rust 后端（首次约 1 分钟，输出记在 $RsLog）…"
    # 原生命令的 stderr 重定向进文件时，Windows PowerShell 5.1 会把每行包成错误记录，Stop 下直接中断脚本：这一段临时用 Continue
    $eap = $ErrorActionPreference
    $ErrorActionPreference = "Continue"
    uv pip install --python $Py -q maturin *> $RsLog
    $ok = -not $LASTEXITCODE
    if ($ok) {
        $env:VIRTUAL_ENV = Join-Path $Root ".venv"
        & $Py -m maturin develop --release -q -m vendor/gakumas-player/gakumas_exam_rs/Cargo.toml *>> $RsLog
        $ok = -not $LASTEXITCODE
    }
    $ErrorActionPreference = $eap
    if ($ok) {
        Write-Host "  Rust 后端编译好了"
    } else {
        Write-Host "  ⚠ Rust 后端没编译成（原因见 $RsLog）：考试引擎用 Python 版（结果相同，慢一些）"
    }
} else {
    Write-Host "  考试引擎用 Python 版（结果相同，慢一些）；装了 Rust（https://rustup.rs）后重跑本脚本可本地编译"
}

# 独立考试出牌插件：huochai67/gakumas-engine（约 4 MB）。设置里的开关默认关，但资源跟运行环境一起装好（12-13 用户定：
# 设置里有的能力，资源默认全部下载好），打开开关就能用，不用再重装。装不上不影响开局：退回内置 SearchAdvisor / UINet
& $Py tools\assets\gakumas_engine.py install
if ($LASTEXITCODE) { Write-Host "  ⚠ gakumas-engine 没装上：考试出牌将退回内置搜索 / UINet；网络好了重跑本脚本即可" }

# 考试出牌：gakumas-bench 的开源算法（缺省 UINet，默认开；HIRO_BENCH_ADVISOR=0 关）。装不上不影响开局：考试出牌退回社区规则
Write-Host "  考试出牌算法（gakumas-bench + UINet 模型 + 主数据导出）…"
uv pip install --python $Py -q -e ".[bench]"
if ($LASTEXITCODE) {
    Write-Host "  ⚠ gakumas-bench / UINet 没装上：考试出牌会退回社区规则"
} else {
    & $Py -m hiro.bench_bridge setup
    if ($LASTEXITCODE) { Write-Host "  ⚠ UINet 模型 / 主数据没准备好（原因见上面几行）：考试出牌会退回社区规则；修好后重跑本脚本" }
}

# 文字识别用 GPU（DirectML）：play 组依赖的是 onnxruntime（CPU 版），第 2 步每次都会把它装回来；两个包装在同一个 onnxruntime 目录里，
# 所以先卸 CPU 版、再按同一个版本重装 DirectML 版（--reinstall-package 只重装它自己、把被覆盖的文件补回来；整体 --reinstall 会把 numpy 升到 2.x，1.14 读不了）
if ($OcrDevice -ne "cpu") {
    $OrtVer = & $Py -c "import importlib.metadata as m; print(m.version('onnxruntime'))" 2>$null
    if ($LASTEXITCODE -eq 0 -and $OrtVer) {
        Write-Host "  文字识别改用 onnxruntime-directml==$OrtVer（GPU；没有可用显卡时运行时退回 CPU）…"
        uv pip uninstall --python $Py -q onnxruntime
        uv pip install --python $Py -q --reinstall-package onnxruntime-directml "onnxruntime-directml==$OrtVer"
        if ($LASTEXITCODE) {
            Write-Host "  ⚠ onnxruntime-directml 没装上，装回 CPU 版"
            uv pip install --python $Py -q "onnxruntime==$OrtVer"
        }
    } else {
        Write-Host "  文字识别：onnxruntime-directml 已装（或没有 onnxruntime），跳过"
    }
}

Step "6/6 自检"
# 只留 opencv-python-headless（ddddocr / rapidocr 声明依赖完整版 opencv-python，同一个 cv2 两份会互相覆盖）
& $Py tools\assets\opencv_headless.py
if ($LASTEXITCODE) { Write-Host "  ⚠ 没能清掉 opencv-python（见上面的输出），不影响使用" ; $global:LASTEXITCODE = 0 }
@'
import sys

import hiro.run_hif  # noqa: F401  入口能导入（策略、控制器、执行器）
import hiro_local_core  # noqa: F401  独立核心正式安装可导入
import hiro.devices.gaku_autotools  # noqa: F401
import hiro.devices.dmm_components  # noqa: F401
from hiro.loop import manifest

m = manifest.collect()
print(f"插件：资产 {m.asset_source}；局面 {m.exam_state_source}；出招 {m.exam_advisor}")
print(f"主数据库：{'有' if m.master_db else '没有'}；随仓库素材包：{m.bundled_assets or '没有'}；自建素材：{m.user_assets or '没有'}")
for p in m.problems:
    print(f"  ⚠ {p}")
from hiro.vision import ocr
print(f"文字识别后端：{ocr.engine()}")
from hiro.devices.wgc_capture import opencv_conflict
if opencv_conflict():
    print("  ⚠ 同时装了 opencv-python 和 opencv-python-headless（同一个 cv2 包，会互相覆盖）：卸掉 opencv-python 后重装 opencv-python-headless")
import hiro.sim
print(f"模拟器：引擎 {hiro.sim.ROOT}；主数据 {'已构建' if hiro.sim.master_ready() else '没有（模拟相关决策退回社区规则）'}")
from pathlib import Path
if not (Path("data") / "value_tables" / "drink_scale.json").exists():
    print("  ⚠ 没有 data/value_tables/（价值表随仓库发布）：轮间饮料增益不校准，请用完整源码（git clone 整个仓库，或下载 GitHub 的源码压缩包）")
print("自检通过：入口能导入")
'@ | & $Py -
if ($LASTEXITCODE) { throw "自检失败" }

# 收尾提示：开发者命令只在装了 dev 组时打印（N99：桌面版给玩家装时传 HIRO_SETUP_EXTRAS=play，设置页运行环境日志里不该出现）
Write-Host ""
if ($Extras -match "dev") {
  if (-not $env:HIRO_DEVICE) {
    Write-Host "设备：没设 HIRO_DEVICE 时按 DMM 版连游戏；用 MuMu 等模拟器时开局用 scripts\play.ps1 -Device mumu（会设好 HIRO_DEVICE），见 AGENTS.md「设备」。MuMu 与 DMM 版作者在 Windows 上实机打过；adb / 雷电没有实机验证过"
  }
  Write-Host "装好了。开一局（先在游戏里编好支援卡 / 回忆编成，缺省用编成 4 / 5；参数见 scripts\play.ps1 开头）："
  Write-Host '  powershell -NoProfile -ExecutionPolicy Bypass -File scripts\play.ps1 -Device mumu -Idol <偶像卡 skin id> -Tag 1'
  Write-Host '  （DMM 版用 -Device dmm，会弹一次 UAC；只打本战加 -MainOnly）'
  Write-Host "离线测试：.venv\Scripts\python.exe -m pytest -q"
} else {
  Write-Host "装好了。"
}
