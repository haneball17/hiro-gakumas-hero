"""bench 中转层：hiro 的考试局面 ↔ gakumas-bench 的算法接口（UIObs v1 公开观测）。

- uiobs：局面 → UIObs v2（格式照 GKMSUINet 公开的 uiobs.v2.schema.json）
- advisor：ExamAdvisor 实现，按名字加载 bench 算法（HIRO_BENCH_ALGO，缺省 uinet）出牌，出错时退回规则
"""

import os
from pathlib import Path

UINET_COMMIT = "1fc50378753bd35fb239bebb77cb315c019915ff"  # yuzeis/GKMSUINet Ver2.1-Kummertranen（MIT）
UINET_TABLES = (
    "ProduceCard",
    "ProduceCardCustomize",
    "ProduceCardGrowEffect",
    "ProduceCardSearch",
    "ProduceExamEffect",
    "ProduceExamTrigger",
    "ProduceExamStatusEnchant",
    "ProduceDrink",
    "ProduceDrinkEffect",
)
DEFAULT_ALGO = "uinet"


def cache_dir() -> Path:
    return Path(os.environ.get("HIRO_BENCH_CACHE") or Path.home() / ".cache" / "hiro" / "bench").expanduser()


def algo_spec() -> str:
    return (os.environ.get("HIRO_BENCH_ALGO") or DEFAULT_ALGO).strip()


def enabled() -> bool:
    return os.environ.get("HIRO_BENCH_ADVISOR", "1").strip().lower() not in ("0", "false", "off", "no")


def permits_uinet(spec: str) -> bool:
    return spec.partition(":")[0] != DEFAULT_ALGO or os.environ.get("HIRO_UINET") != "0"
