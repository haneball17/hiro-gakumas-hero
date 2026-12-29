#!/usr/bin/env bash
# 一条命令装好实机游玩环境（macOS + PlayCover；Windows 用 scripts/setup.ps1）：.venv（Python 3.10）→ 安装 → OCR 模型
# → 识别用的游戏原图（技能卡 / 偶像卡 / 饮料 → resources/game_data）→ 模拟器主数据 + 主数据库 → 自检。
#
#   scripts/setup.sh            # 第一次装 / 更新后重跑（已有的步骤会跳过）
#   scripts/setup.sh --no-data  # 不下载游戏数据（已用 HIRO_KAA_GAME_DATA / HIRO_MASTER_DB 指向别处时）
#
# 只装开发 / 测试（不玩实机）不需要这个脚本：uv venv && uv pip install -e ".[dev]"。
# HIRO_SETUP_EXTRAS：装哪些可选组，缺省 dev,play；桌面版给玩家装时传 play（不装 pytest / ruff / basedpyright 等开发工具）。
set -euo pipefail
cd "$(dirname "$0")/.."
ROOT=$(pwd)
DATA=1
for a in "$@"; do
  case "$a" in
    --no-data) DATA=0 ;;
    -h|--help) sed -n 2,7p "$0"; exit 0 ;;
    *) echo "未知参数：$a（可用 --no-data）" >&2; exit 2 ;;
  esac
done

step() { printf '\n==> %s\n' "$*"; }

command -v uv >/dev/null || { echo "需要 uv（https://docs.astral.sh/uv/getting-started/installation/）" >&2; exit 1; }

step "1/6 虚拟环境 .venv（Python 3.10）"
venv_py() { if [ -x .venv/Scripts/python.exe ]; then echo .venv/Scripts/python.exe; else echo .venv/bin/python; fi; }  # Windows / 其他
if [ ! -x "$(venv_py)" ]; then
  uv venv --quiet --python 3.10 .venv
else
  echo "已有 .venv（$("$(venv_py)" --version)）"
fi
PY="$ROOT/$(venv_py)"

EXTRAS="${HIRO_SETUP_EXTRAS:-dev,play}"
step "2/6 安装本仓库（.[$EXTRAS]）"
uv pip install --python "$PY" -e ".[$EXTRAS]"
# 文字识别：macOS 优先装 SIMD OCR（PP-OCRv6 small，约 26 MB + .NET 10 Runtime），成功时不再下载 RapidOCR（省 ~33 MB）；
# SIMD 装不上时自动按需补装 RapidOCR 备用（同时 Mac 也有 Apple Vision）。Linux 直接装 RapidOCR。
if [ "$(uname -s)" = "Darwin" ]; then
  echo "  SIMD 文字识别（Mac 缺省，约 26 MB，另需 .NET 10 Runtime；失败时自动装 RapidOCR 备用）…"
  "$PY" tools/assets/simd_ocr.py --fallback-rapidocr || echo "  ⚠ SIMD 文字识别没装上（原因见上面几行）：已尝试安装 RapidOCR 备用，不影响使用；网络好了重跑本脚本即可"
else
  "$PY" tools/assets/rapid_models.py --with-pkg || echo "  ⚠ RapidOCR 没装好（网络？）：要用 HIRO_OCR=rapidocr 时再跑 python tools/assets/rapid_models.py --with-pkg"
fi

step "3/6 识别用的游戏原图（本仓库 Release game-images-b9577da：技能卡 / 偶像卡 / 饮料 → resources/game_data，约 125 MB）"
if [ "$DATA" = 0 ]; then
  echo "跳过（--no-data）"
else
  "$PY" tools/assets/game_images.py || echo "  ⚠ 游戏原图没下好（网络？）：卡面 / 偶像 / 饮料识别会退回 OCR；可稍后重跑本脚本"
fi

step "4/6 游戏数据（模拟器主数据）+ 主数据库（社区公开 master，vertesan/gakumasu-diff；安装版下载本仓库 Release 里构建好的数据包，约 6 MB；再生成 game.db）"
if [ "$DATA" = 0 ]; then
  echo "跳过（--no-data）：模拟相关决策（轮间、饮料、考试预演）会退回社区规则"
else
  # 安装版（桌面程序装的 HIRO_HOME/src）：先按表下载数据包到 HIRO_HOME/master（hiro data update），失败再退回本地构建；
  # 开发环境（退出码 3）照旧用 fetch_master.py，数据跟着代码钉的版本、放在仓库里
  set +e
  "$PY" -m hiro.state.master_update
  rc=$?
  set -e
  if [ "$rc" != 0 ]; then
    [ "$rc" = 3 ] || echo "  数据包没装上，改用 fetch_master.py（整库约 38 MB；不行再下载 YAML 本地构建，约 216 MB / 2 分钟）…"
    if "$PY" vendor/gakumas-player/scripts/fetch_master.py; then
      # 安装版：fetch_master.py 下到的是源码目录，HIRO_HOME/master 里的旧指针要挪开，程序才读刚下载的这份（开发环境不动）
      "$PY" -m hiro.state.master_update --use-source-data || echo "  ⚠ 没能切到刚下载的这份数据（可能另一个更新正在进行）：装好后到设置页「游戏数据」看一下版本"
      "$PY" -m hiro.state.master_db || echo "  ⚠ 主数据库没生成成功：卡名 / 效果查不到，可稍后重跑本脚本"
    else
      echo "  ⚠ 模拟器主数据没装好（网络？）：可稍后重跑本脚本；没有时主数据查不到、模拟相关决策退回社区规则"
    fi
  fi
fi

step "5/6 考试引擎 Rust 后端与考试出牌算法（都可选）"
# 考试引擎的 Rust 后端（可选，快约 8 倍）：先下预编译包（GitHub Release，按源码哈希对版本、校验 sha256）；
# 下不到（改过 Rust 源码还没出包、离线）且有 Rust 工具链才本地编译；都不行就用 Python 版（同一套规则，结果相同）。
# N98（G3r3 Windows）：原来有 cargo 就先编译，编不过（gnu 工具链没 gcc 等）刷一大段红色 cargo 报错才退预编译包。
# 编译输出写进日志，失败只说一句
RS_LOG="$PWD/.venv/engine-rs-build.log"
if "$PY" scripts/engine_rs.py install --python "$PY"; then
  :
elif command -v cargo >/dev/null 2>&1; then
  echo "  没有对应的预编译包：本地编译 Rust 后端（首次约 1 分钟，输出记在 ${RS_LOG}）…"
  if uv pip install --python "$PY" -q maturin >"${RS_LOG}" 2>&1 \
    && VIRTUAL_ENV="$PWD/.venv" "$PY" -m maturin develop --release -q -m vendor/gakumas-player/gakumas_exam_rs/Cargo.toml >>"${RS_LOG}" 2>&1; then
    echo "  Rust 后端编译好了"
  else
    echo "  ⚠ Rust 后端没编译成（原因见 ${RS_LOG}）：考试引擎用 Python 版（结果相同，慢一些）"
  fi
else
  echo "  考试引擎用 Python 版（结果相同，慢一些）；装了 Rust（https://rustup.rs）后重跑本脚本可本地编译"
fi

# 独立考试出牌插件：huochai67/gakumas-engine（约 4 MB）。设置里的开关默认关，但资源跟运行环境一起装好（12-13 用户定：
# 设置里有的能力，资源默认全部下载好），打开开关就能用，不用再重装。装不上不影响开局：退回内置 SearchAdvisor / UINet
"$PY" tools/assets/gakumas_engine.py install || echo "  ⚠ gakumas-engine 没装上：考试出牌将退回内置搜索 / UINet；网络好了重跑本脚本即可"

# 考试出牌：gakumas-bench 的开源算法（缺省 UINet，默认开；HIRO_BENCH_ADVISOR=0 关）。装不上不影响开局：考试出牌退回社区规则
echo "  考试出牌算法（gakumas-bench + UINet 模型 + 主数据导出）…"
if uv pip install --python "$PY" -q -e ".[bench]"; then
  "$PY" -m hiro.bench_bridge setup || echo "  ⚠ UINet 模型 / 主数据没准备好（原因见上面几行）：考试出牌会退回社区规则；修好后重跑本脚本"
else
  echo "  ⚠ gakumas-bench / UINet 没装上：考试出牌会退回社区规则"
fi

step "6/6 自检"
# 只留 opencv-python-headless（ddddocr / rapidocr 声明依赖完整版 opencv-python，同一个 cv2 两份会互相覆盖）
"$PY" tools/assets/opencv_headless.py || echo "  ⚠ 没能清掉 opencv-python（见上面的输出），不影响使用"
"$PY" - <<'PY'
import sys

import hiro.run_hif  # noqa: F401  入口能导入（策略、控制器、执行器）
import hiro_local_core  # noqa: F401  独立核心正式安装可导入
import hiro.devices.gaku_autotools  # noqa: F401
import hiro.devices.dmm_components  # noqa: F401
from hiro.loop import manifest

m = manifest.collect()
print(f"插件：资产 {m.asset_source}；局面 {m.exam_state_source}；出招 {m.exam_advisor}")
print(f"主数据库：{'有' if m.master_db else '没有'}；随仓库素材包：{m.bundled_assets or '没有（考试效果名读不到，可用 tools/assets/capture_icons.py 补）'}；自建素材：{m.user_assets or '没有'}")
for p in m.problems:
    print(f"  ⚠ {p}")
import os
if sys.platform != "darwin" and not os.environ.get("HIRO_DEVICE"):
    print("  ⚠ 这台机器不是 macOS：开局前设 HIRO_DEVICE（dmm / adb / mumu / leidian），见 AGENTS.md「设备」")
import hiro.sim
print(f"模拟器：引擎 {hiro.sim.ROOT}；主数据 {'已构建' if hiro.sim.master_ready() else '没有（模拟相关决策退回社区规则）'}")
from pathlib import Path
if not (Path("data") / "value_tables" / "drink_scale.json").exists():
    print("  ⚠ 没有 data/value_tables/（价值表随仓库发布）：轮间饮料增益不校准，请用完整源码（git clone 整个仓库，或下载 GitHub 的源码压缩包）")
print("自检通过：入口能导入")
PY

# 收尾提示：开发者命令只在装了 dev 组时打印（N99：桌面版给玩家装时传 HIRO_SETUP_EXTRAS=play，设置页运行环境日志里不该出现）
case ",$EXTRAS," in
  *,dev,*)
    cat <<'MSG'

装好了。开一局（先在游戏里编好支援卡 / 回忆编成）：
  HIRO_SUPPORT_SET=<支援卡编成号> HIRO_MEMORY_SET=<回忆编成号> .venv/bin/python tools/play_game.py --idol <偶像卡 skin id> --main-attr <Vo|Da|Vi>
MSG
    echo "离线测试：.venv/bin/python -m pytest -q"
    ;;
  *)
    echo ""
    echo "装好了。"
    ;;
esac
