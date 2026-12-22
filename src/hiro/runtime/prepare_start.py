"""开局前准备（G0 / D4，11-26）：一句话开局时方案没定编成号或还没写进游戏，不再反问玩家，而是在同一个开局任务里先准备好再开局。

由 hiro.cli.jobs 在开局任务（hajime / nia / hif 选拔）带 prepare 参数时包在原命令外面：

    python -m hiro.runtime.prepare_start --mode hajime --out <任务目录>/prepare.json -- <原来的开局命令…>

1. 方案没定编成号：进编成菜单读这个模式的编成位现状（只读，同 scan-formations），结果写进信息库；
   每样挑空着的最小号写进方案。都满了就停下（不替玩家覆盖已有编成），退出码 4。
   固定编成位（11-29 用户本人定，formation_plan.reserved_on，缺省开）：不读编成位，直接在 18–20 号里挑
   （cmd_run.pick_reserved），写的时候允许覆盖原来的卡、不加「只写空位」的闸。
2. 方案没写进游戏：跑写编成（tools/write_formation.py，写完回读核对，核对通过记 written）。失败就停，不开局。
3. exec 原来的开局命令。
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import subprocess
import sys
from pathlib import Path

logger = logging.getLogger(__name__)

REPO = Path(__file__).resolve().parents[3]
LABEL = {"support": "支援卡", "memory": "回忆"}
MODE_NAME = {"hif": "H.I.F", "hajime": "「初」", "nia": "N.I.A"}


def plan_path() -> Path:
    """开局核对和写编成读的当前方案（同 tools/write_formation.py）。"""
    env = os.environ.get("HIRO_FORMATION_PLAN")
    if env:
        return Path(env)
    from hiro.cli import paths
    from hiro.cli.home import hiro_home

    return paths.plan_path(hiro_home())


def _home_plan(path: Path) -> bool:
    """方案文件在 HIRO_HOME 下（当前方案，或任务固定下来的 plans/<模式>/<偶像卡>.json，jobs._pin_plan）。"""
    from hiro.brain import formation_plan as fp
    from hiro.cli.home import hiro_home

    return path.resolve() == plan_path().resolve() and fp.home_of(path) == Path(hiro_home()).resolve()


def _save_home_or_file(path: Path, plan: dict, mode: str) -> None:
    """更新方案编成号：在 HIRO_HOME 下时只写固定方案文件本身，仅当当前方案仍是同一份时才同步（不再无条件 activate 覆写）。"""
    from hiro.brain import formation_plan as fp

    cid = (plan.get("idol") or {}).get("idol_card_id")
    if cid and plan.get("version") == fp.PLAN_VERSION and _home_plan(path):
        fp.update_plan(path, plan, mode)
    else:
        path.write_text(json.dumps(plan, ensure_ascii=False, indent=1), encoding="utf-8")


def _survey(mode: str, kinds=("support", "memory")) -> dict:
    """进编成菜单读编成位现状（hiro.produce.formation_survey，只读）：只读要挑号的那几样，每样读到第一个空位就停（N33）。"""
    from hiro.produce import formation_menu
    from hiro.produce.formation_survey import survey
    from hiro.tool_device import open_tool_device
    from hiro.vision.support_screens import read_support_formation

    dev = formation_menu.tool_device(open_tool_device())
    return survey(dev, mode, kinds=tuple(kinds), read_formation=read_support_formation, stop_at_blank=True)


def _cleanup_device(dev: object, lease: object, prefix: str) -> None:
    try:
        if callable(close := getattr(dev, "close", None)):
            close()
    except Exception as close_exc:  # noqa: BLE001
        logger.warning("%s关闭设备失败：%s", prefix, close_exc)
    if lease is not None:
        try:
            lease.release()  # type: ignore[attr-defined]
        except Exception as rel_exc:  # noqa: BLE001
            logger.warning("%s释放租约失败：%s", prefix, rel_exc)


def _go_home() -> None:
    """停下前把游戏退回首页（N48，G2 11-26：读完编成位发现全满停下时游戏留在「メモリー編成」页，下一个任务得从那里起步）。
    尽力而为：退不回去只记警告，不盖掉停下的原因。"""
    try:
        from hiro.daily import Popup, make_runtime
        from hiro.devices import open_device, prepare_task_device
        from hiro.runtime import nav

        dev = open_device()
        lease = prepare_task_device(dev, owner_prefix="prepare")
        try:
            nav.goto_home(make_runtime(dev, popup=Popup()))
        finally:
            _cleanup_device(dev, lease, "停下前")
    except Exception as e:  # noqa: BLE001
        logger.warning("停下前退回首页没成功：%s", e)


def _ensure_home() -> str | None:
    """进编成菜单之前先确保在首页（N153，12-02 Windows：重启游戏后停在标题页，写编成的 formation_menu.open() 只会从首页 /
    编成页起步，报「游戏不在首页，也没能自己退回首页」）。nav.goto_home 认得标题页（走 finish.leave_title：TAP TO START、
    登录奖励 / 公告点掉、要データ連携就停下）；已经在首页时立刻返回。尽力而为：回不去只记警告，交给后面的编成菜单照旧报错。
    例外是该停下的信号：要データ連携（DataLinkBlocked）、危险弹窗（DangerBlocked）——这时继续写编成会点掉「閉じる」，
    越权操作。返回停下的原因交给 main 停；没事返回 None。"""
    from hiro.devices.dmm_components import PendingVerificationBlockedError
    from hiro.devices.gaku_autotools import InputFrozenError
    from hiro.loop.date_change import DataLinkBlocked
    from hiro.runtime.guard import DangerBlocked

    try:
        from hiro.daily import Popup, make_runtime
        from hiro.devices import open_device, prepare_task_device
        from hiro.runtime import nav

        dev = open_device()
        lease = prepare_task_device(dev, owner_prefix="prepare")
        try:
            nav.goto_home(make_runtime(dev, popup=Popup()))
        finally:
            _cleanup_device(dev, lease, "开局前准备：")
    except (DataLinkBlocked, DangerBlocked, InputFrozenError, PendingVerificationBlockedError) as e:
        logger.warning("开局前准备：先回首页时遇到必须停机的条件（%s），不再往下", e)
        return f"回首页时遇到要玩家处理或未解除冻结/待验证的条件（{e}），没有读 / 写编成，也没有开局"
    except Exception as e:  # noqa: BLE001
        logger.warning("开局前准备：先回首页没成功（%s），照旧进编成菜单", e)
    return None


def _write(mode: str, what=("support", "memory"), blank_only=()) -> int:
    """写编成（写完回读核对，通过后 mark_written）。返回退出码。blank_only 见 tools/write_formation.py --blank-only。"""
    argv = [sys.executable, str(REPO / "tools" / "write_formation.py"), "--mode", mode, "--what", ",".join(what)]
    if blank_only:
        argv += ["--blank-only", ",".join(blank_only)]
    return subprocess.run(argv, check=False).returncode  # noqa: S603


def _check_memory_freshness(plan_file: Path, home: Path) -> None:
    """写回忆前的库存新鲜度检查（同手动写编成，hiro.cli.cmd_run._check_memory_freshness）：不新鲜抛 CliError。"""
    from hiro.cli.cmd_run import _check_memory_freshness as check

    check(plan_file, home)


def _exec(argv: list[str], *, platform: str = sys.platform) -> int:
    """接着跑原来的开局命令（hiro.cli.jobs 拼的）。POSIX 用 exec 换掉本进程（退出码、停止信号都直接到对局进程）。
    Windows 不能 exec：os.execvp 在 Windows 上是另起新进程、本进程立刻以 0 退出——任务层等到 0 就报「完成」，
    对局出错也一样；停止时 taskkill /T 也找不到真正在打的那个进程（N51，G3 第 3 轮 11-26：收尾超时 180 秒仍报完成）。
    Windows 上改成起子进程等它结束，原样返回它的退出码；子进程在本进程的进程树里，停止任务时一起结束。"""
    sys.stdout.flush()
    sys.stderr.flush()
    if platform == "win32":
        return subprocess.call(argv)  # noqa: S603
    os.execvp(argv[0], argv)  # noqa: S606
    return 0  # 只在测试替身里走到


def _full_hint(mode: str, what: str, rows: list) -> str:
    """编成位都满了时说清楚：有哪几号、哪些是初星助手自己写过的（覆盖它不动玩家配的）、在对话里怎么说。
    G1 第 3 轮 11-26（N34）：原来只说「告诉初星助手用哪一号覆盖」，小白不知道有哪些号、哪个能覆盖。"""
    nums = sorted(int(r["set"]) for r in rows if r.get("kind") == what)
    span = f"{nums[0]}–{nums[-1]} 号" if nums else ""
    msg = (
        f"{MODE_NAME[mode]}的{LABEL[what]}编成 {span}都有卡，没有空位可写入编成方案，"
        "也没有初星助手以前写过的号可以复用（不会自动覆盖已有编成）"
    )
    return msg + f"。如需覆盖，请在「AI 助手」发送「{LABEL[what]}编成用 N 号覆盖」，或先在游戏内清空一组编成后再开局"


def _stop(why: str, code: int) -> int:
    print(f"停下：{why}", file=sys.stderr, flush=True)
    return code


IGNORE_ENV = "HIRO_IGNORE_IDOL_LOCKS"


def _flag(argv: list[str], name: str) -> str | None:
    """开局命令里 --name 的值（--name v 或 --name=v）；没有 None。"""
    for i, a in enumerate(argv):
        if a == name and i + 1 < len(argv):
            return argv[i + 1]
        if a.startswith(name + "="):
            return a.split("=", 1)[1]
    return None


def locked_reason(mode: str, inner: list[str], *, home: Path | None = None) -> str | None:
    """N197：这张偶像卡最近在这个模式里认出锁着（opening.step1 记的）就返回停下的原因，写编成之前就停。"""
    import time

    from hiro.state import idol_locks

    if os.environ.get(IGNORE_ENV) == "1":
        return None
    idol = _flag(inner, "--idol")
    scope = idol_locks.scope_for(mode, _flag(inner, "--difficulty"))
    if not idol or not scope:
        return None
    at = idol_locks.locked(idol, scope, home=home)
    if at is None:
        return None
    try:
        when = time.strftime("%m-%d %H:%M", time.localtime(at))
    except (OverflowError, OSError, ValueError):
        when = "时间不明"
    # 诊断信息（记录键、环境变量名、文件路径）只写日志；停下的原因是玩家看的，不放这些
    acct = idol_locks.current_account(home)
    logger.warning(
        "偶像卡锁定记录：%s 在 %s 里锁着，记录键 %s，%s 开局第 1 步「次へ」是灰的，%d 天内不再试；记录文件 %s",
        idol, scope, idol_locks.key(idol, scope, acct or "?"), when, idol_locks.TTL_DAYS, idol_locks.path(home),
    )  # fmt: skip
    logger.info(
        "玩家已经解锁的话：设环境变量 %s=1 重新开一次（只跳过这道检查，真锁着的话第 1 步还会停并重新记下），"
        "或者删掉记录文件里上面那个键",
        IGNORE_ENV,
    )
    from hiro.cli import catalog

    name = catalog.idol_name(idol)  # 资料库没下载 / 查不到时原样返回编号
    return (
        f"「{name}」在 {idol_locks.scope_label(scope)} 里锁着（上次开局时第 1 步「次へ」是灰的，{when}），"
        f"{idol_locks.TTL_DAYS} 天内不再试，请换一张偶像卡。已经解锁的话，在下次开局前删掉锁定记录（详见日志）"
    )


def main(argv: list[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    if "--" not in args:
        print("用法：python -m hiro.runtime.prepare_start --mode <模式> [--out 文件] -- <开局命令…>", file=sys.stderr)
        return 2
    i = args.index("--")
    ap = argparse.ArgumentParser(description="开局前准备：挑空白编成位、写编成，再开局")
    ap.add_argument("--mode", required=True, choices=["hajime", "nia", "hif"])
    ap.add_argument("--out", help="准备做了什么（json）")
    ap.add_argument(
        "--what", default="support,memory", help="准备哪几样（support / memory；开局命令里指定了编成号的那样不用管）"
    )
    ap.add_argument(
        "--overwrite",
        default="",
        help="玩家同意覆盖的编成位（memory=13 或 support=18,memory=13）：方案里正是这个号时，写编成不要求编成位是空的（N65）",
    )
    opts = ap.parse_args(args[:i])
    inner = args[i + 1 :]
    if not inner:
        return _stop("没有给开局命令", 2)
    logging.basicConfig(level=logging.INFO, format="[%(asctime)s] [%(levelname)s] [%(name)s] %(message)s")
    if why := locked_reason(opts.mode, inner):
        return _stop(why, 7)

    from hiro.brain import formation_plan as fp

    mode = opts.mode
    path = plan_path()
    plan = fp.load(path)
    if not plan:
        return _stop(f"没有开局编成方案（{path}）", 2)
    if "memory" in opts.what.split(",") and (merr := (plan.get("memory") or {}).get("error")):
        # N216（12-04 Mac 账号 3）：方案没选出回忆（回忆库存没扫全 / 没有能用的），原来照样写 6 分钟支援卡，开局时才报
        # 「开局没有定用哪一套编成」——原因说错、白写。写编成之前就停，原因写回忆
        return _stop(f"开局编成方案没选出回忆（{merr}）：先在助手里重新扫一遍回忆（扫完整），再开局", 5)
    from hiro.cli.cmd_run import parse_overwrite
    from hiro.cli.home import hiro_home

    consent = parse_overwrite(opts.overwrite)
    plan, changed = fp.apply_consent(plan, mode, consent)
    if changed:
        # N65：玩家点了确认、任务开始了，才把方案改用玩家同意的号（开局检查只在内存里套，玩家点「先不」时方案不变）
        _save_home_or_file(path, plan, mode)
        logger.info(
            "开局前准备：编成方案改用玩家同意覆盖的 %s", "、".join(f"{LABEL[w]}编成 {n} 号" for w, n in consent.items())
        )
    rec: dict = {"mode": mode, "picked": {}, "wrote": False}
    homed = False  # 这次准备里已经先回过首页（读编成位或写编成之前各要一次，回过就不再回）
    what = [w for w in ("support", "memory") if w in opts.what.split(",")]
    missing = [w for w in what if (plan.get(w) or {}).get("set") is None]
    reserved = fp.reserved_on(hiro_home())
    if missing and reserved:
        from hiro.cli.cmd_run import pick_reserved

        cid = (plan.get("idol") or {}).get("idol_card_id")
        for w in missing:
            rec["picked"][w] = pick_reserved(hiro_home(), mode, w, [], idol=cid)
            plan[w] = dict(plan.get(w) or {}, set=rec["picked"][w])
        _save_home_or_file(path, plan, mode)
        logger.info(
            "开局前准备：用初星助手固定编成位 %s（原来的卡会被换掉）",
            "、".join(f"{LABEL[w]}编成 {n} 号" for w, n in rec["picked"].items()),
        )
    elif missing:
        logger.info(
            "开局前准备：方案还没定%s编成号，先读%s的编成位", "、".join(LABEL[w] for w in missing), MODE_NAME[mode]
        )
        if stop := _ensure_home():
            return _stop(stop, 6)
        homed = True
        out = _survey(mode, missing)
        from hiro.cli.cmd_info import import_inventory

        import_inventory("formations", out, source="prepare_start")
        rows = out.get("sets") or []
        from hiro.cli.cmd_run import own_full_slots
        from hiro.cli.home import hiro_home

        reused = {}
        for w in missing:
            blanks = sorted(int(r["set"]) for r in rows if r.get("kind") == w and r.get("filled") == 0)
            if not blanks and (ours := own_full_slots(hiro_home(), mode, w, rows)):
                blanks = reused[w] = ours  # D26：都满了，覆盖初星助手自己写过的号（不动玩家配的）
            if not blanks:
                _go_home()
                return _stop(_full_hint(mode, w, rows), 4)
            rec["picked"][w] = blanks[0]
            plan[w] = dict(plan.get(w) or {}, set=blanks[0])
        if reused:
            rec["reused"] = {w: v[0] for w, v in reused.items()}
            logger.info(
                "开局前准备：%s都满了，覆盖初星助手之前写过的 %s",
                "、".join(LABEL[w] for w in reused),
                "、".join(f"{LABEL[w]}编成 {v[0]} 号" for w, v in reused.items()),
            )
        _save_home_or_file(path, plan, mode)
        logger.info("开局前准备：用 %s", "、".join(f"{LABEL[w]}编成 {n} 号" for w, n in rec["picked"].items()))
    plan = fp.load(path) or plan
    todo = fp.unwritten(plan, mode, what) if plan.get("version") == fp.PLAN_VERSION else []
    if todo:
        if "memory" in todo:
            from hiro.cli.home import hiro_home
            from hiro.cli.registry import CliError

            try:
                _check_memory_freshness(path, hiro_home())
            except CliError as e:
                return _stop(f"{e.message}。{e.hint}", 5)
        # 编成号是之前读数里挑的空位（或沿用的）：初星助手没写过的位，写之前再看一眼，玩家后来填了卡就停下、不覆盖（#134 review）
        from hiro.cli.cmd_run import slot_written_by_us

        # N65（G1 第 5 轮 11-27）：玩家在对话里说了「N 号可以覆盖」（--overwrite），那几样也不加闸；原来同意只写在确认卡的说明里，
        # 任务照样按「只写空位」拒绝，报错又让玩家「告诉初星助手可以覆盖哪一号」，绕不出去
        # 同意只对玩家点名的那个号有效：方案里的号变了（重新挑过）就照旧加闸
        agreed = {w for w, n in consent.items() if (plan.get(w) or {}).get("set") == n}
        # 固定编成位 18–20（11-29 用户本人定）：允许覆盖，不加闸
        free = {w for w in todo if reserved and (plan.get(w) or {}).get("set") in fp.RESERVED_SETS}
        guard = [w for w in todo
                 if w not in agreed and w not in free
                 and not slot_written_by_us(hiro_home(), mode, w, (plan.get(w) or {}).get("set"))]  # fmt: skip
        if free:
            logger.info(
                "开局前准备：写进初星助手固定编成位 %s，原来的卡会被换掉",
                "、".join(f"{LABEL[w]}编成 {(plan.get(w) or {}).get('set')} 号" for w in todo if w in free),
            )
        if agreed & set(todo):
            logger.info(
                "开局前准备：玩家同意覆盖 %s",
                "、".join(f"{LABEL[w]}编成 {(plan.get(w) or {}).get('set')} 号" for w in todo if w in agreed),
            )
        logger.info("开局前准备：把编成方案写进游戏（%s）", "、".join(LABEL[w] for w in todo))
        if not homed and (stop := _ensure_home()):
            return _stop(stop, 6)
        rc = _write(mode, todo, guard)
        if rc != 0:
            # 具体原因写编成那一步已经以「停下：…」打过（任务失败原因取最后一条「停下」）：这里只记一行普通日志，不再盖掉它
            # （G3 11-26：对话卡只显示「写编成没成功，没有开局（原因见上面的日志）」，界面里看不到日志）
            print("写编成没成功，没有开局", file=sys.stderr, flush=True)
            return rc
        rec["wrote"] = True
    if opts.out:
        Path(opts.out).write_text(json.dumps(rec, ensure_ascii=False), encoding="utf-8")
    logger.info("开局前准备做完，开局")
    return _exec(inner)


if __name__ == "__main__":
    sys.exit(main())
