"""独立考试出牌插件：通过常驻子进程接入 `huochai67/gakumas-engine`（MIT）原生 Rust 引擎 + 算法。

**默认关闭，是可选的实验功能**（用户 12-03 定）：缺省的考试出牌仍是内置 `SearchAdvisor`。打开方式二选一：
设置页「考试出牌」里勾选「使用独立考试引擎」（settings.json 的 `exam_engine_gakumas`，任务启动时由 `hiro.cli.play_prefs`
变成 `HIRO_GAKUMAS_ENGINE=1`），或直接设环境变量 `HIRO_GAKUMAS_ENGINE=1`。

打开后缺省**不看种子**：
- 常规考试（H.I.F 选拔/本战、初 中間/最終、N.I.A 试镜）一律 `public-tree`（只用画面上看得到的信息的盲打高效搜索）。
- 种子还原（`seedlock-fast` / `hybrid`：反推随机种子、提前知道抽牌顺序）是另一个显式开关：设置页「使用种子还原」
  （`exam_engine_seedlock`，变成 `HIRO_GAKUMAS_ENGINE_MODE=auto`）或直接设 `HIRO_GAKUMAS_ENGINE_MODE=auto|seedlock-fast|hybrid`。
  `auto` = 第 1 回合拿到完整审查日程（`exam.turn_types`，要同时开「考试首回合读取审查日程」）且有培育牌组时用 `seedlock-fast`
  （实机 `online_hosted=True`，T1–T2 锁种后走明牌级 GNRPA；任何错锁/矛盾/耗尽时引擎内部自动退守 `public-tree`），否则 `public-tree`。
  **真的锁到种子并按它出牌的对局会打标记**：`plugins.json` 记 `uses_hidden` + `hidden_fields`（`seed`），报告 / 运行状态成绩标
  「用了种子还原，战绩单独统计」，不和正常战绩混算。
- 课程（`hajime-lesson-*`）与偶像之路（`tower*`）：保持交给父类 `SearchAdvisor` / `BenchAdvisor`
  （`ExamGnrpa` 有课程合格/满分线目标，`TowerGnrpa` 有重试已知抽牌顺序优化）。
- 若未安装 `gakumas` 二进制、主数据包构建失败、进程异常或设了 `HIRO_GAKUMAS_ENGINE=0`：
  平滑退回到父类 `SearchAdvisor` → `BenchAdvisor`（UINet）→ 规则，绝不中断对局。
  二进制跟运行环境一起由安装脚本下载（`tools/assets/gakumas_engine.py install`），开关默认关，打开就能用。

插件注册：
- `pyproject.toml`: `[project.entry-points."hiro_gakumas.plugins"]` → `"exam_advisor.gakumas_engine"`（按 id 选用，strategy.json 的 exam 里写 `gakumas_engine`）
- 环境变量：
  - `HIRO_GAKUMAS_ENGINE=1`：把本插件当缺省的考试出牌（没设 / 空 = 不接管；`0` = 关闭，即使显式选了本插件也退回 `SearchAdvisor`）
  - `HIRO_GAKUMAS_ENGINE_MODE=public-tree`（缺省）`|auto|seedlock-fast|hybrid`：后三个会还原种子，用了的对局会标记
  - `HIRO_GAKUMAS_ENGINE_BUDGET_MS`：每步搜索预算毫秒数（默认 `800`）
  - `HIRO_GAKUMAS_ENGINE_THREADS`：工作线程数（默认 `0` = 自动）
  - `HIRO_GAKUMAS_ENGINE_BIN`：覆盖二进制路径（默认 `.deps/gakumas-engine/gakumas[.exe]`）
  - `HIRO_GAKUMAS_ENGINE_MASTER`：覆盖 `.gkmp` 主数据包路径（默认由本地 `catalog.sqlite` 按需自动编译并缓存）
  - `HIRO_GAKUMAS_ENGINE_NN`：可选 `.gknn` 权重路径（vocab hash 失配时子进程自动降级无 NN，不报错）
"""

from __future__ import annotations

import atexit
import copy
import json
import logging
import os
import queue
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path
from typing import Any

from hiro import outcome
from hiro.bench_bridge.advisor import (
    HIF_QUALIFY_ROUNDS,
    items_from_enchants,
    round_key,
    uiobs_log,
)
from hiro.contracts import Action, Decision, Preview
from hiro.search.advisor import SearchAdvisor

logger = logging.getLogger("hiro.search.gakumas_engine")

# 与 gakumas-engine crates/engine-core/src/master_pack.rs REQUIRED_TABLES + OPTIONAL_TABLES 对齐（共 28 张表）
MASTER_PACK_TABLES: tuple[str, ...] = (
    "ExamSetting",
    "ProduceCard",
    "ProduceExamEffect",
    "ProduceExamTrigger",
    "ProduceExamStatusEnchant",
    "ProduceCardStatusEnchant",
    "ProduceCardGrowEffect",
    "ProduceCardCustomize",
    "ProduceCardSearch",
    "ProduceCardPool",
    "ProduceItem",
    "ProduceItemEffect",
    "ProduceDrink",
    "ProduceDrinkEffect",
    "ProduceExamGimmickEffectGroup",
    "EffectGroup",
    "ProduceEffect",
    "ProduceExamAutoCardSelectEvaluation",
    "ProduceExamAutoTriggerEvaluation",
    "ProduceExamAutoPlayProduceCardEvaluation",
    "ProduceCustomizeItem",
    "Produce",
    "IdolCard",
    "SupportCard",
    "MemoryAbility",
    "ProduceSkill",
    "ProduceStepAuditionDifficulty",
    "ProduceExamBattleNpcGroup",
)

DEFAULT_BUDGET_MS = 800
RPC_TIMEOUT_FLOOR_S = 12.0
READY_TIMEOUT_S = 20.0
BUILD_TIMEOUT_S = 60.0
HIF_MAIN_ROUNDS = {"r1": "mid1", "r2": "final"}
_REPO_ROOT = Path(__file__).resolve().parents[3]


_ENV_ON = ("1", "true", "on", "yes")
_ENV_OFF = ("0", "false", "off", "no")
SEEDLOCK_MODES = ("auto", "seedlock-fast", "seedlock", "hybrid")  # 会反推种子的模式
SAFE_MODE = "public-tree"  # 不看种子，缺省


def engine_requested() -> bool:
    """HIRO_GAKUMAS_ENGINE=1：把本插件当缺省的考试出牌（hiro.plugins 选缺省实现时看这个）。没设 / 空 / 0 都不接管。"""
    return os.environ.get("HIRO_GAKUMAS_ENGINE", "").strip().lower() in _ENV_ON


def engine_enabled() -> bool:
    """本插件被选中后还让不让它出牌：只有显式 =0 才关（显式选了这个类、或 strategy.json 里指定它，就是要用它）。"""
    return os.environ.get("HIRO_GAKUMAS_ENGINE", "").strip().lower() not in _ENV_OFF


def configured_mode() -> str:
    """本分支遵守不读种子规则，始终返回 public-tree；若收到种子还原模式请求则记录警告并降级。"""
    raw = os.environ.get("HIRO_GAKUMAS_ENGINE_MODE", "").strip().lower()
    if raw in SEEDLOCK_MODES:
        logger.warning("本分支已禁用 gakumas-engine 种子还原（%s -> %s）", raw, SAFE_MODE)
    return SAFE_MODE


def seedlock_requested() -> bool:
    return configured_mode() != SAFE_MODE


MAX_BUDGET_MS = 2100  # 上游 seedlock clamp 上限安全边界（<= 2100ms，避免 min > max panic）


def configured_budget_ms() -> int:
    raw = os.environ.get("HIRO_GAKUMAS_ENGINE_BUDGET_MS", "").strip()
    if raw.isdigit():
        return max(50, min(MAX_BUDGET_MS, int(raw)))
    return DEFAULT_BUDGET_MS


def configured_threads() -> int:
    raw = os.environ.get("HIRO_GAKUMAS_ENGINE_THREADS", "").strip()
    if raw.isdigit():
        return min(64, int(raw))
    return 0


def cache_dir() -> Path:
    env = os.environ.get("HIRO_GAKUMAS_ENGINE_CACHE", "").strip()
    if env:
        return Path(env).expanduser()
    return (Path.home() / ".cache" / "hiro" / "gakumas-engine").expanduser()


def find_binary() -> Path | None:
    """定位 `gakumas` 原生二进制（仅做 stat 检查，不启动子进程）。"""
    env = os.environ.get("HIRO_GAKUMAS_ENGINE_BIN", "").strip()
    if env:
        p = Path(env).expanduser()
        return p if p.is_file() else None
    exe_name = "gakumas.exe" if sys.platform.startswith("win") else "gakumas"
    candidates: list[Path] = []
    deps_env = os.environ.get("HIRO_GAKUMAS_ENGINE_DEPS", "").strip()
    if deps_env:
        candidates.append(Path(deps_env).expanduser() / "gakumas-engine" / exe_name)
    candidates.append(_REPO_ROOT / ".deps" / "gakumas-engine" / exe_name)
    hiro_home = os.environ.get("HIRO_HOME", "").strip()
    if hiro_home:
        home = Path(hiro_home).expanduser()
        candidates.append(home / "src" / ".deps" / "gakumas-engine" / exe_name)
        candidates.append(home / ".deps" / "gakumas-engine" / exe_name)
    for c in candidates:
        if c.is_file():
            return c
    return None


_SECRET_ENV_MARKERS = ("API_KEY", "SECRET", "TOKEN", "PASSWORD")


def _child_env() -> dict[str, str]:
    """给引擎子进程的环境：去掉模型 API key 一类的密钥。引擎用不到，它的 stderr 又会进日志（#283 审查）。"""
    return {k: v for k, v in os.environ.items() if not any(m in k.upper() for m in _SECRET_ENV_MARKERS)}


def _cleanup_old_packs(root: Path, keep_name: str) -> None:
    if not root.is_dir():
        return
    for p in root.glob("master-*.gkmp"):
        if p.name != keep_name and p.is_file():
            p.unlink(missing_ok=True)


def ensure_master_pack(exe: Path) -> Path:
    """确保当前主数据版本对应的 `.gkmp` 已生成并缓存（约 420 KB，首次 ~0.8s，后续 0ms 复用）。"""
    env = os.environ.get("HIRO_GAKUMAS_ENGINE_MASTER", "").strip()
    if env:
        p = Path(env).expanduser()
        if not p.exists():
            raise FileNotFoundError(f"HIRO_GAKUMAS_ENGINE_MASTER 指向的路径不存在：{p}")
        return p

    import hiro.sim  # noqa: F401  将 vendor/gakumas-player 加入 sys.path

    from gakumas_exam.catalog import Catalog  # pyright: ignore[reportMissingImports]

    cat = Catalog()
    try:
        commit = str(cat.info.get("commit") or "local")[:12]
        out_dir = cache_dir()
        target = out_dir / f"master-{commit}.gkmp"
        if target.is_file() and target.stat().st_size > 48:
            _cleanup_old_packs(out_dir, target.name)
            return target

        out_dir.mkdir(parents=True, exist_ok=True)
        t0 = time.monotonic()
        with tempfile.TemporaryDirectory(prefix="gkmp-build-", dir=out_dir) as tmp_str:
            tmp = Path(tmp_str)
            json_dir = tmp / "json"
            json_dir.mkdir()
            for table in MASTER_PACK_TABLES:
                rows = list(cat.rows(table))
                if rows:
                    (json_dir / f"{table}.json").write_text(
                        json.dumps(rows, ensure_ascii=False),
                        encoding="utf-8",
                    )
            part = tmp / f"master-{commit}.gkmp.part"
            r = subprocess.run(
                [str(exe), "master", "build", str(json_dir), "-o", str(part)],
                capture_output=True,
                text=True,
                timeout=BUILD_TIMEOUT_S,
                check=False,
                env=_child_env(),
            )
            if r.returncode != 0 or not part.is_file():
                err = (r.stderr or r.stdout).strip()[-300:]
                raise RuntimeError(f"构建 .gkmp 失败（退出码 {r.returncode}）：{err}")
            part.replace(target)
        _cleanup_old_packs(out_dir, target.name)
        logger.info("已编译 gakumas-engine 主数据包 %s（%.2fs）", target.name, time.monotonic() - t0)
        return target
    finally:
        cat.db.close()


class GakumasEngineError(RuntimeError):
    """子进程通信或决策失败。"""


class GakumasEngineClient:
    """`gakumas serve` 常驻子进程的同步 JSON-Lines 客户端（跨平台，带超时保护与自动清理）。"""

    def __init__(
        self,
        exe: Path,
        master: Path,
        *,
        nn_model: Path | None = None,
        threads: int = 0,
        default_mode: str = SAFE_MODE,
        default_budget_ms: int = DEFAULT_BUDGET_MS,
    ) -> None:
        self.exe = exe
        self.master = master
        self.nn_model = nn_model
        self.threads = threads
        self._proc: subprocess.Popen[str] | None = None
        self._out_q: queue.Queue[str | None] = queue.Queue()
        self._lock = threading.Lock()
        self.ready_info: dict[str, Any] = {}
        self._start(default_mode=default_mode, default_budget_ms=default_budget_ms)
        atexit.register(self.close)

    def _start(self, *, default_mode: str, default_budget_ms: int) -> None:
        cmd = [
            str(self.exe),
            "serve",
            "--master",
            str(self.master),
            "--mode",
            default_mode,
            "--budget-ms",
            str(max(50, default_budget_ms)),
        ]
        if self.threads > 0:
            cmd.extend(["--threads", str(self.threads)])
        if self.nn_model is not None and self.nn_model.is_file():
            cmd.extend(["--nn-model", str(self.nn_model)])

        creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        self._proc = subprocess.Popen(
            cmd,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
            bufsize=1,
            creationflags=creationflags,
            env=_child_env(),
        )
        assert self._proc.stdout is not None and self._proc.stderr is not None
        threading.Thread(target=self._pump_stdout, args=(self._proc.stdout,), daemon=True).start()
        threading.Thread(target=self._pump_stderr, args=(self._proc.stderr,), daemon=True).start()

        info = self._read_reply(READY_TIMEOUT_S)
        if not info.get("ok") or not info.get("ready"):
            self.close()
            raise GakumasEngineError(f"gakumas serve 启动握手失败：{info}")
        self.ready_info = info
        logger.info(
            "gakumas-engine 已就绪（load=%.0fms, threads=%s, nn=%s）",
            float(info.get("load_ms") or 0),
            info.get("threads"),
            info.get("nn_loaded"),
        )

    def _pump_stdout(self, stream: Any) -> None:
        try:
            for line in stream:
                self._out_q.put(line)
        finally:
            self._out_q.put(None)

    @staticmethod
    def _pump_stderr(stream: Any) -> None:
        try:
            for line in stream:
                msg = line.rstrip()
                if msg:
                    logger.debug("[gakumas] %s", msg)
        except Exception:  # noqa: BLE001
            pass

    @property
    def alive(self) -> bool:
        return self._proc is not None and self._proc.poll() is None

    def _read_reply(self, timeout_s: float) -> dict[str, Any]:
        try:
            line = self._out_q.get(timeout=timeout_s)
        except queue.Empty as e:
            self.close()
            raise GakumasEngineError(f"gakumas serve 响应超时（>{timeout_s:.1f}s）") from e
        if line is None:
            rc = self._proc.poll() if self._proc is not None else None
            self.close()
            raise GakumasEngineError(f"gakumas serve 意外退出（returncode={rc}）")
        try:
            data = json.loads(line)
        except ValueError as e:
            raise GakumasEngineError(f"gakumas serve 返回非 JSON：{line[:160]!r}") from e
        if not isinstance(data, dict):
            raise GakumasEngineError(f"gakumas serve 返回异常类型：{type(data).__name__}")
        return data

    def call(self, payload: dict[str, Any], *, timeout_s: float = RPC_TIMEOUT_FLOOR_S) -> dict[str, Any]:
        with self._lock:
            if not self.alive or self._proc is None or self._proc.stdin is None:
                raise GakumasEngineError("gakumas serve 子进程未运行")
            try:
                self._proc.stdin.write(json.dumps(payload, ensure_ascii=False, separators=(",", ":")) + "\n")
                self._proc.stdin.flush()
            except OSError as e:
                self.close()
                raise GakumasEngineError(f"写入 gakumas serve 失败：{e}") from e
            reply = self._read_reply(timeout_s)
            if not reply.get("ok"):
                raise GakumasEngineError(str(reply.get("error") or "未知错误"))
            return reply

    def begin(
        self,
        *,
        mode: str,
        budget_ms: int,
        loadout: dict[str, Any],
        online_hosted: bool = True,
        threads: int = 0,
    ) -> dict[str, Any]:
        req: dict[str, Any] = {
            "cmd": "begin",
            "mode": mode,
            "budget_ms": budget_ms,
            "online_hosted": online_hosted,
            "loadout": loadout,
        }
        if threads > 0:
            req["threads"] = threads
        return self.call(req, timeout_s=10.0)

    def decide(
        self,
        obs: dict[str, Any],
        *,
        budget_ms: int | None = None,
        mode: str | None = None,
    ) -> dict[str, Any]:
        req: dict[str, Any] = {"cmd": "decide", "obs": obs}
        if budget_ms is not None:
            req["budget_ms"] = budget_ms
        if mode is not None:
            req["mode"] = mode
        eff_budget = budget_ms if budget_ms is not None else DEFAULT_BUDGET_MS
        timeout_s = max(RPC_TIMEOUT_FLOOR_S, eff_budget / 1000.0 * 4.0 + 6.0)
        return self.call(req, timeout_s=timeout_s)

    def undo(self) -> bool:
        try:
            rep = self.call({"cmd": "undo"}, timeout_s=5.0)
            return bool(rep.get("restored"))
        except GakumasEngineError:
            return False

    def close(self) -> None:
        proc = self._proc
        self._proc = None
        if proc is None:
            return
        try:
            if proc.poll() is None and proc.stdin is not None:
                try:
                    proc.stdin.write('{"cmd":"quit"}\n')
                    proc.stdin.flush()
                    proc.stdin.close()
                except OSError:
                    pass
                try:
                    proc.wait(timeout=2.0)
                except subprocess.TimeoutExpired:
                    proc.terminate()
                    try:
                        proc.wait(timeout=2.0)
                    except subprocess.TimeoutExpired:
                        proc.kill()
        except Exception:  # noqa: BLE001
            pass


def _remap_hand_indices(state: Any, obs: dict[str, Any]) -> tuple[dict[str, Any], list[int]]:
    """将画面手牌槽位压缩映射为 `0..len(hand)-1`，确保 `obs["legal"]` 中 `["play", i]` 与 `obs["hand"][i]` 严格一致。"""
    hand_cards = [c for c in (getattr(state, "hand", None) or ()) if getattr(c, "card_id", None)]
    slot_of = [int(c.slot) for c in hand_cards]
    if slot_of == list(range(len(slot_of))):
        return obs, slot_of
    slot_to_idx = {slot: idx for idx, slot in enumerate(slot_of)}
    out = copy.deepcopy(obs)
    new_legal: list[list[Any]] = []
    for act in out.get("legal") or ():
        if act and act[0] == "play":
            slot = int(act[1])
            if slot in slot_to_idx:
                new_legal.append(["play", slot_to_idx[slot]])
        else:
            new_legal.append(list(act))
    out["legal"] = new_legal
    return out, slot_of


def _normalize_support_cards(raw_supports: Any) -> list[str]:
    out: list[str] = []
    for item in raw_supports or ():
        if isinstance(item, str) and item:
            out.append(item)
        elif isinstance(item, dict):
            sid = str(item.get("support_card_id") or item.get("id") or "")
            if sid:
                permil = int(item.get("permil") or item.get("produceCardUpgradePermil") or 0)
                out.append(f"{sid}:{permil}")
        elif isinstance(item, (list, tuple)) and item:
            sid = str(item[0] or "")
            if sid:
                permil = int(item[1] or 0) if len(item) > 1 else 0
                out.append(f"{sid}:{permil}")
    return out


def _normalize_deck_cards(deck: list[Any], fallback_cards: list[Any] | None = None) -> list[str]:
    if fallback_cards:
        cards = [str(c) for c in fallback_cards if c]
        if cards:
            return cards
    out: list[str] = []
    for c in deck:
        if isinstance(c, str) and c:
            out.append(c)
        elif isinstance(c, dict) and c.get("card_id"):
            cid = str(c["card_id"])
            up = int(c.get("upgrade") or 0)
            out.append(f"{cid}+{up}" if up else cid)
        elif isinstance(c, (list, tuple)) and c and c[0]:
            cid = str(c[0])
            up = int(c[1] or 0) if len(c) > 1 else 0
            out.append(f"{cid}+{up}" if up else cid)
    return out


class GakumasEngineAdvisor(SearchAdvisor):
    """可选的考试出牌插件（默认关）：打开后用 `gakumas-engine`，缺省 public-tree（不看种子）；种子还原要另外显式打开并会标记。

    课程 / 偶像之路 / 二进制缺失 / 任意运行错误均平滑回退到父类 `SearchAdvisor` → `BenchAdvisor`（UINet）→ 规则。
    """

    id = "gakumas_engine"
    version = "0.2.0"
    contracts = "1"

    def __init__(self, profile: Any = None, llm: Any = None) -> None:
        super().__init__(profile, llm)
        self._ge_client: GakumasEngineClient | None = None
        self._ge_began = False
        self._ge_disabled_round: str | None = None
        self._ge_mode = SAFE_MODE
        self._ge_last_used = False
        self._ge_locked_logged = False
        self._ge_stats = {"engine": 0, "fallback": 0}
        self._ge_options: dict[str, Any] = {}

    def close(self) -> None:
        if self._ge_client is not None:
            self._ge_client.close()
            self._ge_client = None

    def _round_eligibility(self, context: dict[str, Any]) -> str | None:
        if not engine_enabled():
            return "HIRO_GAKUMAS_ENGINE=0"
        base = str(self.label or context.get("exam") or "").split("#", 1)[0].lower()
        if "lesson" in base or self.exam.get("lesson"):
            return "课程交由内置 ExamGnrpa 处理"
        if base.startswith("tower"):
            return "偶像之路交由内置 TowerGnrpa 处理"
        if self.off_why:
            return self.off_why
        return None

    def on_round_start(self, round_no: int, context: dict[str, Any]) -> None:
        super().on_round_start(round_no, context)
        self._ge_began = False
        self._ge_mode = SAFE_MODE
        self._ge_last_used = False
        self._ge_locked_logged = False
        self._ge_stats = {"engine": 0, "fallback": 0}
        ctx = context or {}
        if isinstance(ctx.get("options"), dict):
            self._ge_options = dict(ctx["options"])
        else:
            from hiro import strategy as _strategy
            from hiro.exec.exam import mode_of_exam

            sess = ctx.get("session")
            produce = ((getattr(getattr(sess, "state", None), "produce", None)) or {}) if sess is not None else {}
            mode = mode_of_exam(ctx.get("exam"), produce.get("mode"))
            idol = ctx.get("idol") or produce.get("idol")
            self._ge_options = _strategy.current().options_for(self.id, mode=mode, idol=idol)
        self._ge_disabled_round = self._round_eligibility(ctx)

    def _effective_budget_ms(self) -> int:
        raw = self._ge_options.get("budget_ms")
        if raw is not None and not isinstance(raw, bool):
            try:
                return max(50, min(MAX_BUDGET_MS, int(raw)))
            except (TypeError, ValueError):
                pass
        return configured_budget_ms()

    def _effective_threads(self) -> int:
        raw = self._ge_options.get("threads")
        if raw is not None and not isinstance(raw, bool):
            try:
                return max(0, min(64, int(raw)))
            except (TypeError, ValueError):
                pass
        return configured_threads()

    def _effective_mode(self) -> str:
        raw = self._ge_options.get("mode")
        if isinstance(raw, str):
            m = raw.strip().lower()
            if m in SEEDLOCK_MODES or m == SAFE_MODE:
                return m
        return configured_mode()

    def on_round_end(self, result: dict[str, Any] | None) -> None:
        if self._ge_stats["engine"] or self._ge_stats["fallback"]:
            logger.info(
                "[%s] gakumas-engine 出牌统计：引擎 %d 步，退回 %d 步（模式 %s）",  # 不算降级：每步退回在 _fallback_super 记
                self.label,
                self._ge_stats["engine"],
                self._ge_stats["fallback"],
                self._ge_mode,
            )
        super().on_round_end(result)

    def not_executed(self, action: Any, why: str) -> None:
        if self._ge_last_used and self._ge_client is not None and self._ge_client.alive:
            restored = self._ge_client.undo()
            self._ge_last_used = False
            logger.info(  # 不算降级：撤销引擎里没生效的那一步，引擎照常用
                "[%s] 上一个决策 %s 未生效（%s）：gakumas-engine 状态回退=%s", self.label, action, why, restored
            )
        super().not_executed(action, why)

    def _ensure_client(self) -> GakumasEngineClient:
        if self._ge_client is not None and self._ge_client.alive:
            return self._ge_client
        exe = find_binary()
        if exe is None:
            raise FileNotFoundError(
                "未安装 gakumas-engine 二进制（运行 python tools/assets/gakumas_engine.py install）"
            )
        gkmp = ensure_master_pack(exe)
        nn_env = os.environ.get("HIRO_GAKUMAS_ENGINE_NN", "").strip()
        nn_path = Path(nn_env).expanduser() if nn_env else None
        self._ge_client = GakumasEngineClient(
            exe,
            gkmp,
            nn_model=nn_path,
            threads=self._effective_threads(),
            default_mode=SAFE_MODE,
            default_budget_ms=self._effective_budget_ms(),
        )
        self._ge_began = False
        return self._ge_client

    def _build_engine_loadout(self, obs: dict[str, Any]) -> dict[str, Any]:
        """组装 `gakumas-engine` `build_loadout_template_engine` 所需的公开 `loadout`。"""
        base = str(self.label or "").split("#", 1)[0].lower()
        rnd = HIF_MAIN_ROUNDS.get(base) or HIF_QUALIFY_ROUNDS.get(base) or round_key(self.label) or "mid1"
        if rnd not in ("mid1", "mid2", "final"):
            rnd = "mid1"

        ex = obs.get("exam") or {}
        num = obs.get("num") or {}
        prod_id = ex.get("produce") or self.exam.get("produce")
        if not prod_id:
            if base in HIF_MAIN_ROUNDS:
                prod_id = "produce-008"
            elif base in HIF_QUALIFY_ROUNDS:
                prod_id = "produce-007"
            else:
                prod_id = "produce-008"

        idol_id = (
            (self.profile.idol_id if self.profile is not None else None)
            or ex.get("idol")
            or self.exam.get("idol")
            or ""
        )
        # 防止把皮肤 ID（i_card-skin-…）传给主数据试镜查询
        if str(idol_id).startswith("i_card-skin-") and self.profile is not None and self.profile.idol_id:
            idol_id = self.profile.idol_id

        existing_lo = self.exam_loadout or {}
        deck_cards = _normalize_deck_cards(
            self.deck,
            existing_lo.get("deck_cards") or existing_lo.get("produce_cards"),
        )
        if not deck_cards:
            # 培育牌组未记账时，用当前观测到的全部区域合集作为近似牌组（供 public-tree / fallback 使用）
            seen_cards: list[str] = []
            for zone in ("hand", "deck", "grave", "hold", "lost"):
                for c in obs.get(zone) or ():
                    cid = c.get("id")
                    if cid:
                        u = int(c.get("u") or 0)
                        seen_cards.append(f"{cid}+{u}" if u else str(cid))
            deck_cards = seen_cards

        ps_raw = getattr(getattr(self._session, "state", None), "produce", None) if self._session is not None else None
        ps = ps_raw if isinstance(ps_raw, dict) else (getattr(ps_raw, "__dict__", {}) if ps_raw is not None else {})
        params_dict = ps.get("params") or {}
        if all(params_dict.get(a) for a in ("Vo", "Da", "Vi")):
            params = [int(params_dict["Vo"]), int(params_dict["Da"]), int(params_dict["Vi"])]
        else:
            params = [1000, 1000, 1000]

        items: list[str] = list(existing_lo.get("produce_item_ids") or [])
        supports: list[str] = _normalize_support_cards(
            existing_lo.get("support_cards") or existing_lo.get("supports") or []
        )
        if not items and not supports:
            try:
                from hiro.search.loadout import run_loadout

                plan = None
                if os.environ.get("HIRO_FORMATION_PLAN", "").lower() != "off":
                    try:
                        from hiro.brain.formation_plan import load as load_plan

                        plan = load_plan(os.environ.get("HIRO_FORMATION_PLAN") or None)
                    except Exception:  # noqa: BLE001
                        plan = None
                run, _notes = run_loadout(ps, plan)
                items = list(run.get("items") or [])
                supports = _normalize_support_cards(run.get("supports") or [])
            except Exception:  # noqa: BLE001
                pass
        for eid_item in items_from_enchants(obs.get("ench")):
            if eid_item not in items:
                items.append(eid_item)

        stamina = int(num.get("stamina") or 30)
        max_stamina = int(num.get("max_stamina") or ps.get("max_stamina") or stamina or 30)
        lo: dict[str, Any] = {
            "produce_id": prod_id,
            "idol_card_id": idol_id,
            "round": rnd,
            "parameters": params,
            "score_bonus_permils": list(ex.get("permil") or [10000, 10000, 10000]),
            "deck_cards": deck_cards,
            "produce_item_ids": items,
            "support_cards": supports,
            "starting_stamina": stamina,
            "max_stamina": max_stamina,
            "drink_ids": list(obs.get("drinks") or []),
        }
        step_num = existing_lo.get("audition_number") or existing_lo.get("step_select_number") or self._number
        if step_num:
            lo["step_select_number"] = int(step_num)
        return lo

    def _pick_round_mode(self, obs: dict[str, Any], loadout: dict[str, Any]) -> str:
        """缺省 `public-tree`（不看种子）。只有显式开了种子还原：写死 seedlock-fast / seedlock / hybrid 就用它；
        `auto` 要 T1 + 完整实测日程 + 有效牌组才 `seedlock-fast`，否则 `public-tree`。"""
        override = self._effective_mode()
        if override != "auto":
            return override
        ex = obs.get("exam") or {}
        turn = int(ex.get("turn") or 1)
        limit = int(ex.get("limit") or 0)
        probed = self._turn_types()
        has_full_schedule = bool(probed and limit > 3 and len(probed) >= limit and all(probed[:limit]))
        has_deck = bool(self.deck and loadout.get("deck_cards"))
        if turn == 1 and has_full_schedule and has_deck:
            return "seedlock-fast"
        return SAFE_MODE

    def _fallback_super(
        self,
        state: Any,
        memory: Any,
        previews: list[Preview] | None,
        legal: list[Action],
        why: str,
        *,
        disable_round: bool = False,
        degrade: bool = True,
    ) -> Decision:
        self._ge_stats["fallback"] += 1
        if degrade:  # 等倍率 / 没有合法动作这类「还没轮到」的不算降级（审查 #3）
            outcome.degraded("gakumas-engine", why, fallback="内置出招", where=self.label or None)
        if disable_round:
            self._ge_disabled_round = why
        d = super().decide(state, memory, previews, legal)
        d.warnings = list(d.warnings) + [f"gakumas-engine 未生效，退回内置出招：{why}"]
        return d

    def decide(
        self,
        state: Any,
        memory: Any,
        previews: list[Preview] | None,
        legal: list[Action],
    ) -> Decision:
        self._ge_last_used = False
        if self._ge_disabled_round:
            return super().decide(state, memory, previews, legal)

        if find_binary() is None:
            self._ge_disabled_round = "未安装 gakumas-engine 二进制"
            outcome.degraded("gakumas-engine", self._ge_disabled_round, fallback="内置出招", where=self.label or None)
            return super().decide(state, memory, previews, legal)

        t0 = time.monotonic()
        try:
            obs, drink_slot_of, origin = self._obs(state, memory, legal)
            self._seen_pm.update({k: v for k, v in (getattr(state, "attr_permils", None) or {}).items() if v})
            if not getattr(self, "_round_checked", True):
                self._round_checked = True
                before = self.label
                self._check_round(obs, state, memory)
                if self.label != before and not self._ge_began:
                    self._pick_algo()
            # 注入第 1 回合实测审查日程与三项倍率（H.I.F / 初 / N.I.A 全部生效）
            self._fix_obs(obs)
            uiobs_log.info(
                "[%s T%s %s/ge] %s",
                self.label,
                getattr(memory, "turn", None),
                origin,
                json.dumps(obs, ensure_ascii=False, separators=(",", ":")),
            )

            permil = (obs.get("exam") or {}).get("permil") or [0, 0, 0]
            if not any(int(v or 0) > 0 for v in permil):
                return self._fallback_super(state, memory, previews, legal, "画面尚未读到三项倍率", degrade=False)

            engine_obs, hand_slot_of = _remap_hand_indices(state, obs)
            if not engine_obs.get("legal"):
                return self._fallback_super(state, memory, previews, legal, "没有可用合法动作", degrade=False)

            client = self._ensure_client()
            budget_ms = self._effective_budget_ms()
            if not self._ge_began:
                loadout = self._build_engine_loadout(engine_obs)
                self._ge_mode = self._pick_round_mode(engine_obs, loadout)
                online_hosted = os.environ.get("HIRO_GAKUMAS_ENGINE_OFFLINE", "").strip().lower() not in (
                    "1",
                    "true",
                    "on",
                    "yes",
                )
                client.begin(
                    mode=self._ge_mode,
                    budget_ms=budget_ms,
                    loadout=loadout,
                    online_hosted=online_hosted,
                    threads=self._effective_threads(),
                )
                self._ge_began = True
                logger.info(
                    "[%s] gakumas-engine 开局：mode=%s, online_hosted=%s, deck=%d, items=%d, supports=%d",
                    self.label,
                    self._ge_mode,
                    online_hosted,
                    len(loadout.get("deck_cards") or ()),
                    len(loadout.get("produce_item_ids") or ()),
                    len(loadout.get("support_cards") or ()),
                )

            rep = client.decide(engine_obs, budget_ms=budget_ms)
            act = list(rep.get("action") or ())
        except FileNotFoundError as e:
            return self._fallback_super(state, memory, previews, legal, str(e), disable_round=True)
        except Exception as e:  # noqa: BLE001
            logger.warning("[%s] gakumas-engine 决策失败，这一步退回内置出招：%s: %s", self.label, type(e).__name__, e)
            return self._fallback_super(state, memory, previews, legal, f"{type(e).__name__}: {e}")

        def _reject_and_fallback(why: str) -> Decision:
            if client.alive:
                client.undo()
            return self._fallback_super(state, memory, previews, legal, why)

        if act not in engine_obs["legal"]:
            return _reject_and_fallback(f"返回动作 {act} 不在合法列表 {engine_obs['legal']} 中")

        if act[0] == "play":
            idx = int(act[1])
            if idx < 0 or idx >= len(hand_slot_of):
                return _reject_and_fallback(f"手牌下标越界：{idx}")
            slot = hand_slot_of[idx]
            action = Action.play_card(slot)
            card = next((c for c in state.hand if c.slot == slot), None)
            what = card.name if card else f"手牌 {slot}"
        elif act[0] == "drink":
            idx = int(act[1])
            if idx < 0 or idx >= len(drink_slot_of):
                return _reject_and_fallback(f"饮料下标越界：{idx}")
            slot = drink_slot_of[idx]
            action = Action.use_drink(slot)
            dv = next((x for x in state.drinks if x.slot == slot), None)
            what = dv.name if dv is not None else f"饮料 {slot}"
        else:
            action = Action.skip()
            what = "结束回合"

        if action.legal_key() not in {a.legal_key() for a in legal}:
            return _reject_and_fallback(f"{action.legal_key()} 不在当前合法动作中")

        if self.tracker is not None:
            if act[0] == "play":
                card = next((c for c in state.hand if c.slot == action.slot), None)
                if card is not None:
                    self.tracker.played_card(card)
            elif act[0] == "drink":
                dv = next((x for x in state.drinks if x.slot == action.slot), None)
                if dv is not None:
                    self.tracker.drank(getattr(dv, "drink_id", None))

        self._ge_last_used = True
        self._ge_stats["engine"] += 1
        locked = bool(rep.get("locked"))
        retired = bool(rep.get("public_retired"))
        if locked:
            # 真的锁到了种子并按它出牌：这一局用了画面上看不到的信息（抽牌顺序），打 uses_hidden 标记、战绩单列
            from hiro.plugin_record import RECORD

            RECORD.hidden(["seed"], f"{self.id}@{self.version}")
        if locked and not self._ge_locked_logged:
            self._ge_locked_logged = True
            logger.warning(
                "[%s] gakumas-engine 已锁种（seed=%s, burn=%s）：这一局用了种子还原，已打标记，战绩单独统计",
                self.label,
                rep.get("seed"),
                rep.get("burn"),
            )
        elapsed_ms = float(rep.get("elapsed_ms") or (time.monotonic() - t0) * 1000.0)
        rollouts = int(rep.get("rollouts") or 0)
        tag = self._ge_mode
        if self._ge_mode.startswith("seedlock"):
            if locked:
                tag = f"{self._ge_mode}·已锁种，用了种子还原"
            elif retired:
                tag = f"{self._ge_mode}→public-tree"
        reason = f"gakumas-engine（{tag}，{elapsed_ms:.0f}ms，{rollouts:,} 局续打）：{what}"
        if getattr(self, "_label_note", None):
            reason += f"；{self._label_note}"
        return Decision(
            action=action,
            reason=reason,
            source="plugin",
            confidence=1.0 if locked else None,
            candidates=[],
            seconds=time.monotonic() - t0,
            decider="battle",
        )
