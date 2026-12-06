"""一键全收集（资料库扫描设计 5.7 / D7 / D12）：按顺序做 5 步扫描（首页数值 → 偶像卡 → 支援卡 → 编成 → 回忆），每步跑完就入库；某一步出错就停下，写明第几步。
回忆这一步是 12 片逐片全读（不是增量）。只读：每一步都是现有的只读扫描任务（不点決定、不改编成）。

    python -m hiro.collect_all --dir <任务目录> [--only idols,memories]
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from pathlib import Path

STEPS = (
    ("account", "scan-account", "首页数值"),
    ("idols", "scan-idols", "偶像卡"),
    ("supports", "scan-supports", "支援卡"),
    ("formations", "scan-formations", "编成"),  # 编成在回忆前：回忆扫描靠编成快照挑全空的编成（终审 I4）
    ("memories", "scan-memories", "回忆"),
)
KIND_NAMES = tuple(k for k, _, _ in STEPS)


KEEP_SCENE_EXIT = 5  # 同 hiro.memory_scan：选择页中途关了、编成可能被改，要保留现场，后面的步骤都不做


def run(job_dir: Path, only: list[str] | None, *, runner=None, importer=None) -> int:
    """only：只做这几步（FirstScan 只补没扫过的）。按步隔离（低等级账号设计 3 / 5.4）：一步出错不挡后面的，全部跑完再汇总；
    返回退出码：0 = 每步完成或只是跳过了没开放的部分；非 0 = 第一个出错的那一步的退出码。退出码 5（保留现场）立即停下。"""
    if importer is None:
        from hiro.cli.cmd_info import import_inventory as importer
    runner = runner or (lambda argv, env=None: subprocess.run(argv, env=env, check=False))
    steps = [s for s in STEPS if not only or s[0] in only]
    done, failed, skipped, first, menu_gone = 0, [], [], 0, False
    for i, (kind, job_kind, label) in enumerate(STEPS, 1):
        if (kind, job_kind, label) not in steps:
            continue
        if kind == "memories" and menu_gone:  # 编成菜单进不去：回忆选择页也进不去（设计 8.1-6）
            skipped.append("回忆：跳过（编成菜单进不去）")
            continue
        flag = job_dir / f"{i}-{kind}" / "danger"
        rc = _one(job_dir, i, kind, job_kind, label, runner, importer, flag)
        skipped += _skipped(kind, job_dir / f"{i}-{kind}" / "out.json")
        menu_gone = menu_gone or (kind == "formations" and any("编成菜单进不去" in s for s in skipped))
        if flag.is_file():  # 被危险拦截（#371 CodeRabbit）：不管退出码是几，都当保留现场
            rc = KEEP_SCENE_EXIT
        if rc == 0:
            done += 1
            continue
        failed.append(label)
        first = first or rc
        if kind == "account":
            # 没认出账号：后面的库存会记到上一个账号名下（#371 CodeRabbit），后面各步跳过、不入库
            left = [lb for k2, _j, lb in steps if k2 != "account"]
            if left:
                skipped.append(f"没认出账号，{'、'.join(left)}没做（免得记到别的账号）")
            print(f"一键全收集：第 {i} 步（{label}）没认出账号，后面的步骤不做，免得记到别的账号", flush=True)
            break
        if rc == KEEP_SCENE_EXIT:
            print(f"一键全收集：第 {i} 步（{label}）要保留现场，后面的步骤不做了", flush=True)
            break
        print(f"一键全收集：第 {i} 步（{label}）运行出错（退出码 {rc}），已入库的照样保留，接着做下一步", flush=True)
    parts = [f"完成 {done} 步"]
    if skipped:
        parts.append(f"跳过 {len(skipped)} 项（{'；'.join(skipped)}）")
    if failed:
        parts.append(f"失败 {len(failed)} 步（{'、'.join(failed)}）")
    print("一键全收集：" + "，".join(parts), flush=True)
    return first


def _skipped(kind: str, out: Path) -> list[str]:
    """这一步输出里跳过的部分（模式没解锁等），写成给人看的一句：「H.I.F 编成：未解锁（…）」「回忆 H.I.F 3 片：未解锁」。"""
    from hiro.state.unlocks import NAMES

    try:
        items = json.loads(out.read_text(encoding="utf-8")).get("skipped") or []
    except (OSError, ValueError, AttributeError):
        return []
    why = {"locked": "未解锁", "failed": "读不了"}
    if kind == "formations":
        if any(x.get("mode") == "all" for x in items):  # 编成菜单整个进不去（设计 8.1-6）
            return ["编成：跳过（编成菜单进不去）"]
        return [f"{NAMES.get(x['mode'], x['mode'])} 编成：{why.get(x.get('reason'), '跳过')}"
                + (f"（{x['hint']}）" if x.get("hint") and x.get("reason") == "locked" else "") for x in items]  # fmt: skip
    if kind == "memories":
        by: dict[str, int] = {}
        for x in items:
            mode = x["key"].rpartition(":")[2]
            by[mode] = by.get(mode, 0) + 1
        return [f"回忆 {NAMES.get(m, m)} {n} 片：未解锁" for m, n in by.items()]
    return []


def _one(
    job_dir: Path, i: int, kind: str, job_kind: str, label: str, runner, importer, flag: Path | None = None
) -> int:
    """做一步：跑扫描任务、入库（回忆按片扫描失败时改整表扫描）。返回这一步的退出码。"""
    from hiro.cli.jobs import KINDS

    k = KINDS[job_kind]
    d = job_dir / f"{i}-{kind}"
    d.mkdir(parents=True, exist_ok=True)
    print(f"一键全收集：第 {i}/{len(STEPS)} 步 {label}", flush=True)
    # 编成读所有已开放的模式（低等级账号设计：没开放的跳过，不再只读缺省的那一个）
    params = {"full": True} if kind == "memories" else {"scenario": "open"} if kind == "formations" else {}
    danger = {"HIRO_DANGER_FLAG": str(flag)} if flag is not None else {}  # 子任务被危险拦截时在这里留记号
    r = runner(k.argv(params, d), env={**os.environ, **k.env, **danger})
    out = d / "out.json"
    if k.output and out.is_file():
        try:
            inv = json.loads(out.read_text(encoding="utf-8"))
        except (OSError, ValueError) as e:
            print(f"一键全收集：第 {i} 步（{label}）的结果读不出来，没能入库：{e}", flush=True)
            return r.returncode or 1
        # 出错时只导入按片逐片落盘的回忆（带 slices）；整表扫描的半截结果不存成最新快照（设计 I2，#116 第三轮）
        if kind == "formations" and inv.get("modes") == []:
            # 一个模式都没读成（编成菜单进不去等，终审 Important 5）：不入库，免得拿空快照盖掉原来读好的编成位
            return r.returncode
        if r.returncode == 0 or (kind == "memories" and "slices" in inv):
            try:
                res = importer(k.output, inv, source=f"collect:{job_dir.name}:{kind}")
            except (OSError, ValueError, KeyError) as e:  # 导入失败让任务失败，不能吞掉后报完成（#116 第三轮）
                print(f"一键全收集：第 {i} 步（{label}）没能入库：{e}", flush=True)
                return r.returncode or 1
            print(
                f"一键全收集：{label}已入库 {res.get('count')} 条" + ("（没做完的部分）" if r.returncode else ""),
                flush=True,
            )
    if r.returncode == SLICE_FILTER_EXIT and kind == "memories" and _slices_on() and _filter_reset(out):
        # N43（G2 11-26 Mac rc.7）：按片扫描靠读「ソート・フィルタ」弹窗，Vision 坏了换 RapidOCR 后页签 / 按钮常读不出，
        # 按片扫描停下。回忆这一步改用整表滚动扫描再做一遍（不碰筛选弹窗，RapidOCR 下也扫得完），对话里说明
        print("一键全收集：分组扫描回忆失败，切换为整表扫描重试", flush=True)
        d2 = job_dir / f"{i}-{kind}-whole"
        d2.mkdir(parents=True, exist_ok=True)
        env = {**os.environ, **k.env, "HIRO_MEMORY_SLICES": "0"}
        old = os.environ.get("HIRO_MEMORY_SLICES")
        os.environ["HIRO_MEMORY_SLICES"] = "0"  # 参数按开关算：算参数时先关上
        try:
            argv = k.argv({"full": True}, d2)
        finally:
            if old is None:
                os.environ.pop("HIRO_MEMORY_SLICES", None)
            else:
                os.environ["HIRO_MEMORY_SLICES"] = old
        r = runner(argv, env=env)
        out2 = d2 / "out.json"
        if r.returncode == 0 and k.output and out2.is_file():
            try:
                whole = json.loads(out2.read_text(encoding="utf-8"))
            except (OSError, ValueError) as e:
                print(f"一键全收集：第 {i} 步（{label}）整表扫描的结果读不出来：{e}", flush=True)
                return 1
            if not whole.get("complete"):
                # 退出码 0 不等于扫完（翻页对不上会写 complete=False 正常退出）：半截不当最新库存（#173 review）
                print(
                    f"一键全收集：第 {i} 步（{label}）整表扫描没扫完（翻页对不上），没有入库，可以再扫一次",
                    flush=True,
                )
                return 1
            try:
                res = importer(k.output, whole, source=f"collect:{job_dir.name}:{kind}:whole")
            except (OSError, ValueError, KeyError) as e:
                print(f"一键全收集：第 {i} 步（{label}）整表扫描的结果没能入库：{e}", flush=True)
                return 1
            print(f"一键全收集：{label}已入库 {res.get('count')} 条（整表扫描）", flush=True)
    if r.returncode == SLICE_FILTER_EXIT and kind == "memories" and not _filter_reset(out):
        print("停下：分组扫描回忆时筛选异常且未能确认重置；"
              "请在游戏回忆选择页点击「ソート・フィルタ」→「フィルタをリセット」后重试", flush=True)  # fmt: skip
    if r.returncode != 0:
        return r.returncode or 1
    if kind == "memories" and (left := _pending(out)):
        # 退出码 0 但还有片没扫完（选择页中途被关、重开后接着扫，N218，#380 CodeRabbit）：不算完成，重试会补这几片
        print(f"一键全收集：第 {i} 步（{label}）还有 {len(left)} 片没扫完：{'、'.join(left)}，重试会补", flush=True)
        return 1
    return 0


def _pending(out: Path) -> list[str]:
    try:
        return list(json.loads(out.read_text(encoding="utf-8")).get("pending") or [])
    except (OSError, ValueError, AttributeError):
        return []


SLICE_FILTER_EXIT = 6  # 同 hiro.memory_scan.SLICE_FILTER_EXIT（这里不导入 memory_scan：它会拉起设备、视觉等模块）


def _filter_reset(out: Path) -> bool:
    """按片扫描出错后，筛选确认重置了没有（out.json 的 filter_reset）：没确认就不能改用整表扫描——
    筛选还停在某一片时「整表」其实只读到那一片（#173 review）。"""
    try:
        return bool(json.loads(out.read_text(encoding="utf-8")).get("filter_reset"))
    except (OSError, ValueError):
        return False


def _slices_on() -> bool:
    from hiro.state.memory_slices import enabled

    return enabled()


def main() -> int:
    ap = argparse.ArgumentParser(description="一键全收集（只读）")
    ap.add_argument("--dir", required=True, help="任务目录（每一步的输出放在子目录里）")
    ap.add_argument("--only", help=f"只做这几步，逗号分隔：{','.join(KIND_NAMES)}")
    a = ap.parse_args()
    only = [x.strip() for x in a.only.split(",") if x.strip()] if a.only else None
    return run(Path(a.dir), only)


if __name__ == "__main__":
    sys.exit(main())
