"""每个任务入口都走统一入口 hiro.outcome.main、停机原因都走 outcome.stop（12-09 日志重构的防回归）。

原来约 20 个入口各写各的收尾（print("停下：…") / logger.error / 返回码），任务管理从输出里猜原因，换个入口 / 报错就猜错。
现在：任务清单（hiro.cli.jobs.KINDS）里每种任务实际跑的命令——连同外面包的 account_guard / memory_refresh / prepare_start——
入口都必须是 ``outcome.main(...)``；源码里不再有手写的「停下：」。新加的任务或包装忘了接，这里直接失败。"""

import ast
import importlib.util
from pathlib import Path

from hiro.cli import jobs

import pytest

REPO = Path(__file__).resolve().parents[1]
SRC = REPO / "src" / "hiro"
TOOLS = REPO / "tools"
NOT_PYTHON_ENTRY = {"selftest"}  # python -c 的自检脚本：不碰游戏，只测任务管理本身


def _entry_files(argv: list[str]) -> list[Path]:
    """命令里的入口：每个 `-m 模块` 和 .py 脚本（包装进程的命令里会有好几个）。"""
    out = []
    for i, a in enumerate(argv):
        if a == "-m" and i + 1 < len(argv):
            spec = importlib.util.find_spec(argv[i + 1])
            assert spec is not None and spec.origin, argv[i + 1]
            origin = Path(spec.origin)
            if origin.name == "__init__.py":
                origin = origin.with_name("__main__.py")
            out.append(origin)
        elif a.endswith(".py"):
            out.append(Path(a))
    return out


def _all_entries(monkeypatch, tmp_path) -> dict[Path, set[str]]:
    # 包装都打开（账号核对、开局前补扫回忆、开局前准备），命令里才会出现包装进程
    monkeypatch.setattr("hiro.account_guard.enabled", lambda: True)
    monkeypatch.setattr("hiro.memory_refresh.enabled", lambda: True)
    params = {"idol": "i_card-shro-3-007", "prepare": {"x": 1}, "command": "new", "layers": 1, "mode": "qualify"}
    found: dict[Path, set[str]] = {}
    for name, kind in jobs.KINDS.items():
        if name in NOT_PYTHON_ENTRY:
            continue
        try:
            argv = kind.argv(dict(params), tmp_path)
        except Exception as e:  # noqa: BLE001
            pytest.fail(f"{name}: 拼命令出错 {e!r}")
        files = _entry_files(argv)
        assert files, f"{name}: 命令里找不到入口 {argv}"
        for f in files:
            found.setdefault(f.resolve(), set()).add(name)
    return found


def _main_block_uses_outcome(path: Path) -> bool:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    for node in tree.body:
        if (
            isinstance(node, ast.If)
            and isinstance(node.test, ast.Compare)
            and getattr(node.test.left, "id", None) == "__name__"
        ):
            for sub in ast.walk(node):
                if (
                    isinstance(sub, ast.Call)
                    and isinstance(sub.func, ast.Attribute)
                    and sub.func.attr == "main"
                    and getattr(sub.func.value, "id", None) == "outcome"
                ):
                    return True
    return False


def test_every_job_entry_goes_through_outcome_main(monkeypatch, tmp_path):
    found = _all_entries(monkeypatch, tmp_path)
    for wrapper in ("account_guard.py", "memory_refresh.py", "runtime/prepare_start.py"):
        assert (SRC / wrapper).resolve() in found, f"命令里没出现包装 {wrapper}（测试没打开它？）"
    bad = sorted(
        f"{p.relative_to(REPO)}（{', '.join(sorted(k))}）" for p, k in found.items() if not _main_block_uses_outcome(p)
    )
    assert not bad, "这些任务入口没走 hiro.outcome.main：\n" + "\n".join(bad)


def _string_literals(path: Path):
    tree = ast.parse(path.read_text(encoding="utf-8"))
    for node in ast.walk(tree):
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            yield node.lineno, node.value
        elif isinstance(node, ast.JoinedStr) and node.values and isinstance(node.values[0], ast.Constant):
            yield node.lineno, str(node.values[0].value)


def test_no_hand_written_stop_lines():
    """「停下：」只由 outcome.stop 打：手写的 print("停下：…") 进不了结果文件，任务管理看不到。"""
    allowed = {SRC / "outcome.py", SRC / "cli" / "jobs.py"}  # 打「停下：」的本身；任务管理读老日志时认这个前缀
    bad = set()
    for root in (SRC, TOOLS):
        for f in root.rglob("*.py"):
            if f in allowed:
                continue
            for line, text in _string_literals(f):
                if text.startswith("停下："):
                    bad.add(f"{f.relative_to(REPO)}:{line}")
    assert not bad, "改用 hiro.outcome.stop：\n" + "\n".join(sorted(bad))


DEGRADE_WORDS = ("改用", "退回", "回退", "兜底", "没用上", "用规则", "照常", "fallback", "fall back")
LOG_METHODS = {"debug", "info", "warning", "warn", "error", "exception", "critical"}
NOT_DEGRADED = "# 不算降级"


def _text_of(node: ast.AST) -> str:
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    if isinstance(node, ast.JoinedStr):
        return "".join(v.value for v in node.values if isinstance(v, ast.Constant) and isinstance(v.value, str))
    if isinstance(node, ast.BinOp):
        return _text_of(node.left) + _text_of(node.right)
    return ""


def _is_log_call(call: ast.Call) -> bool:
    f = call.func
    if isinstance(f, ast.Name):
        return f.id == "print"
    return isinstance(f, ast.Attribute) and f.attr in LOG_METHODS


def _calls_degraded(fn: ast.AST) -> bool:
    for n in ast.walk(fn):
        if isinstance(n, ast.Call):
            f = n.func
            name = f.attr if isinstance(f, ast.Attribute) else f.id if isinstance(f, ast.Name) else ""
            if name in ("degraded", "_fallback", "_back", "announce_start_failure"):
                return True
    return False


def test_fallback_logs_record_a_degradation():
    """兜底 / 退回 / 改用 的日志行所在的函数必须记 outcome.degraded（或调用记降级的兜底函数），
    不然这次降级只留在日志里，任务结果里看不到（12-09：偶像之路整场退回 uinet，任务结果一个字没有）。
    不是功能降级的（导航退回首页、重试、改用另一种点法…）在那一行末尾写「# 不算降级」。

    只拦明显的（审查 #9）：按函数看（函数里记过一次降级，同函数别的兜底日志也放过）、只看第一个参数里的字面文字
    （用变量拼的文案、不带这几个关键词的兜底查不到）。这是防漏网的下限，不是「兜底都记了」的保证。"""
    bad = []
    for root in (SRC, TOOLS):
        for f in root.rglob("*.py"):
            if f == SRC / "outcome.py":
                continue
            src = f.read_text(encoding="utf-8")
            lines = src.splitlines()
            tree = ast.parse(src)
            for fn in ast.walk(tree):
                if not isinstance(fn, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    continue
                hits = []
                for n in ast.walk(fn):
                    if isinstance(n, ast.Call) and _is_log_call(n) and n.args:
                        text = _text_of(n.args[0])
                        if any(w in text for w in DEGRADE_WORDS):
                            span = lines[n.lineno - 1 : (n.end_lineno or n.lineno)]
                            if not any(NOT_DEGRADED in s for s in span):
                                hits.append(n.lineno)
                if hits and not _calls_degraded(fn):
                    bad += [f"{f.relative_to(REPO)}:{ln} {fn.name}" for ln in hits]
    assert not bad, (
        "这些兜底日志所在的函数没记 outcome.degraded（是功能降级就记；不是就在那一行写「# 不算降级」）：\n"
        + "\n".join(sorted(set(bad)))
    )


def test_run_hif_manifest_stop_names_problem(monkeypatch, tmp_path):
    """#537 复审：资源清单不一致停下时，结果文件里的原因要写出具体哪项有问题（原来任务卡看的是那条 ERROR），不只一句固定话。"""
    import sys
    from types import SimpleNamespace

    import hiro.run_hif as rh
    from hiro import outcome

    p = tmp_path / "outcome.jsonl"
    monkeypatch.setenv(outcome.ENV, str(p))
    monkeypatch.chdir(tmp_path)
    probs = ["插件 exam 不可用：ImportError('x')", "识别素材不可用：OSError('y')", "插件配置读不了：z"]
    monkeypatch.setattr(rh.manifest_mod, "collect", lambda: SimpleNamespace(problems=probs, to_dict=dict))
    monkeypatch.setattr(sys, "argv", ["run_hif", "resume", "--mode", "main", "--trace", "t-m"])
    assert rh.main() == 2
    msg = outcome.read(p).stop["message"]
    assert "插件 exam 不可用" in msg and "识别素材不可用" in msg and "另有 1 项" in msg and "--force" in msg, msg
