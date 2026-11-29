"""离线对局环境：用 gakumas-player 的考试引擎 gakumas_exam（默认 Rust 后端 gakumas_exam_rs，没编译时用 Python 版）
和培育层公式 gakumas_produce 驱动决策层（社区公开 master）。

引擎随仓库在 vendor/gakumas-player（主数据另行下载：安装版用 hiro data update 下到 HIRO_HOME/master，开发环境用
python vendor/gakumas-player/scripts/fetch_master.py，setup 脚本会做）；
环境变量 GAKUMAS_PLAYER 可指向别处的引擎目录。
"""

import os
import sys
from pathlib import Path

_CANDIDATES = [
    os.environ.get("GAKUMAS_PLAYER"),
    str(Path(__file__).resolve().parents[3] / "vendor" / "gakumas-player"),
]


def engine_root() -> Path:
    for c in _CANDIDATES:
        root = Path(c).expanduser() if c else None
        if root and (root / "gakumas_exam" / "battle.py").exists() and (root / "gakumas_produce").is_dir():
            return root
    raise RuntimeError(
        "找不到考试引擎 gakumas_exam / gakumas_produce：应在 vendor/gakumas-player，或设置 GAKUMAS_PLAYER"
    )


def master_ready() -> bool:
    """模拟器主数据（catalog.sqlite）已构建。没有时模拟相关决策退回社区规则。目录见 hiro.state.master_dir。"""
    from hiro.state.master_dir import catalog_path

    return catalog_path() is not None


ROOT = engine_root()
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


def _apply_master_env() -> None:
    from hiro.state.master_dir import apply_env

    apply_env()  # 引擎只认 GAKUMAS_MASTER_DIR：安装版指到 HIRO_HOME/master，开发环境是仓库里的数据


_apply_master_env()
FIXTURES = ROOT / "data" / "openings"  # 考试开局快照：campus-20261019/r1-opening、r2-opening
