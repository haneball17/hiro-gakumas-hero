"""开局前准备（G0 / D4，11-26）：一句话开局时方案没定编成号或还没写进游戏，不再反问玩家，而是在同一个开局任务里先准备好再开局。

由 hiro.cli.jobs 在开局任务（hajime / nia / hif 选拔）带 prepare 参数时包在原命令外面：

    python -m hiro.runtime.prepare_start --mode hajime --out <任务目录>/prepare.json -- <原来的开局命令…>

0. 玩家在开局检查里选了先升级支援卡（--upgrade 卡:目标等级，N278）：回首页后在编成菜单的支援卡「選択」列表里逐张长按进详情页、
   Lv強化 升到目标（hiro.produce.support_upgrade），最后点列表キャンセル（不点決定，编成不变）；升好的卡改方案等级、补一份支援卡快照。
   Pt 不够一张都不升，退出码 8；其他没升成（库存过期、读不出…）退出码 9。编成已经写好也要做。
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
import re
import subprocess
import sys
import time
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

    raw = open_tool_device(pausable=True)
    try:
        dev = formation_menu.tool_device(raw)
        return survey(dev, mode, kinds=tuple(kinds), read_formation=read_support_formation, stop_at_blank=True)
    finally:
        if hasattr(raw, "close"):
            raw.close()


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
    dev = None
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
        logger.warning("停下前退回首页没成功：%s", e)  # 不算降级：导航
    finally:
        if dev is not None and hasattr(dev, "close"):
            dev.close()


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

    dev = None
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
    finally:
        if dev is not None and hasattr(dev, "close"):
            dev.close()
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
    Windows 上（或本进程负责收尾 scrcpy 会话时）改成起子进程等它结束，原样返回它的退出码。"""
    sys.stdout.flush()
    sys.stderr.flush()
    if platform == "win32" or os.environ.get("HIRO_SCRCPY_SESSION_OWNER") == str(os.getpid()):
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
    from hiro import outcome

    outcome.stop(why)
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


MODE_NAMES = {"hajime": "初", "nia": "N.I.A", "hif": "H.I.F"}
LEVEL_NAMES = {"regular": "REGULAR", "pro": "PRO", "master": "MASTER", "legend": "LEGEND"}


RECHECK_ENV = "HIRO_RECHECK_DIFFICULTY"


def difficulty_locked(mode: str, inner: list[str]) -> str | None:
    """N235：账号开放档案里这个模式的这一档难度记着「没解放」（choose_difficulty 撞到锁、见到「解放」字样时记的）
    就返回停下的原因，写编成之前就停。档案没记 / 记的是开放 / 读不到都不挡（unknown 照常跑，撞到了再记）。
    出口：记录超过 idol_locks.TTL_DAYS 天自动不拦；没有 checked_at 的旧记录按已过期（宁可多点一次，不永久拦）；
    HIRO_RECHECK_DIFFICULTY=1 跳过这道检查，让 choose_difficulty 点一次并回写 open / locked。
    只有这个开关管难度锁，HIRO_IGNORE_IDOL_LOCKS 只管偶像卡锁。"""
    import time

    from hiro.state import idol_locks, unlocks

    if os.environ.get(RECHECK_ENV) == "1":
        return None
    level = _flag(inner, "--difficulty")
    if not level:
        return None
    feature = f"features.difficulty.{mode}.{level}"
    arch = unlocks.load()
    if unlocks.state_of(arch, feature) != unlocks.LOCKED:
        return None
    at = unlocks.checked_at_of(arch, feature)
    age = None if at is None else time.time() - at
    # 时刻在未来（本机时钟往回调过）超过 FUTURE_SLACK_S 也按过期，同 idol_locks.locked（#535 review）
    if age is None or not -idol_locks.FUTURE_SLACK_S <= age < idol_locks.TTL_DAYS * 86400:
        return None
    hint = unlocks.hint_of(arch, feature)
    name = f"{MODE_NAMES.get(mode, mode)} {LEVEL_NAMES.get(level, level)}"
    logger.warning("开放档案：%s 记着没解放（%s），写编成之前就停", feature, hint or "没有原文")
    return (
        f"{name} 在这个账号里还没解放"
        + (f"（{hint}）" if hint else "")
        + f"：换一档难度；已经在游戏里解放的话，设环境变量 {RECHECK_ENV}=1 重试，或等 {idol_locks.TTL_DAYS} 天后自动重新检查"
    )


# 开局命令的模式 / 难度 → 主数据的培育编号（ProduceCharacter 按它列可选角色）；不知道难度时查这个模式的全部档
MODE_PRODUCES = {
    "hajime": {"regular": "produce-001", "pro": "produce-002", "master": "produce-003", "legend": "produce-006"},
    "nia": {"pro": "produce-004", "master": "produce-005"},
    "hif": {"qualify": "produce-007", "main": "produce-008"},
}


def roster_reason(mode: str, inner: list[str]) -> str | None:
    """N302（12-09 Windows 第 63 张【憧れを抱いて一歩ずつ】氷渡香名江 N.I.A PRO）：偶像不在这个模式的可选名单里（主数据
    ProduceCharacter）时开局前就停。原来先写了编成、再在偶像一览里按图 / 放宽 / 点开读名字翻三遍到底（约 10 分钟）才报找不到。
    难度不知道时，这个模式的每一档都没有才停；主数据不可用 / 卡认不出角色就不拦（照旧到第 1 步再说）。"""
    idol = _flag(inner, "--idol")
    if not idol:
        return None
    produces = MODE_PRODUCES.get(mode) or {}
    level = _flag(inner, "--difficulty")
    pids = [produces[level]] if mode != "hif" and level in produces else list(produces.values())
    m = re.match(r"i_card-(?:skin-)?([a-z]+)-", idol)
    if not m or not pids:
        return None
    char = m.group(1)
    try:
        from hiro.state.context import catalog

        rows = catalog().rows_merged("ProduceCharacter")
    except Exception as e:  # noqa: BLE001  主数据不在：不拦
        logger.info("可选偶像名单查不了（%s），不拦", e)
        return None
    allowed = {r.get("characterId") for r in rows if r.get("produceId") in pids}
    if not allowed or char in allowed:
        return None
    if char not in {r.get("characterId") for r in rows}:
        # 主数据里哪个模式都没有这个角色：多半是主数据还没跟上游戏更新（新偶像），不拦（#531 review）
        logger.info("可选偶像名单：角色 %s 不在主数据的任何模式里（主数据可能落后），不拦", char)
        return None
    from hiro.cli import catalog as cat

    name = cat.idol_name(idol)
    where = MODE_NAMES.get(mode, mode) + (f" {LEVEL_NAMES[level]}" if mode != "hif" and level in LEVEL_NAMES else "")
    logger.warning(
        "可选偶像名单：%s（角色 %s）不在 %s 的可选偶像里（%s），写编成之前就停", idol, char, where, "、".join(pids)
    )
    return (
        f"「{name}」不在 {where} 的可选偶像里（游戏这个模式没有这位偶像），请换一张偶像卡。"
        "如果游戏刚更新、这个模式新加了这位偶像，请先更新游戏数据再试"
    )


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


def _write_rec(out: str | None, rec: dict) -> None:
    if out:
        Path(out).write_text(json.dumps(rec, ensure_ascii=False), encoding="utf-8")


def _upgrade_items(spec: str, plan: dict) -> list:
    """--upgrade「卡:目标等级,…」+ 方案 → 要升级的卡（hiro.produce.support_upgrade.Item）：现在等级取方案里记的，
    消耗按主数据 totalExp 差（hiro.brain.support_upgrade.cost，查不到 None，升级前会停；游戏里已经手动升过一点时，
    升级流程按游戏里的实际等级重算）。参数写错抛 ValueError；
    方案里没有这张卡（开局检查之后方案重出过）抛 UpgradeStop。"""
    from hiro.brain import support_upgrade as cost_of
    from hiro.produce.support_upgrade import Item, UpgradeStop, parse_spec

    own = {
        str(o.get("support_card_id")): o for o in (plan.get("support") or {}).get("own") or [] if not o.get("rental")
    }
    items = []
    for cid, target in parse_spec(spec):
        o = own.get(cid)
        now = None if o is None else (o.get("level_now") if o.get("level_now") is not None else o.get("level"))
        if o is None or now is None:
            raise UpgradeStop(f"开局编成方案里没有支援卡 {cid}（开局检查之后方案可能重新出过），没有升级；请重新开局")
        # 卡名用来核对长按打开的详情页是不是这张卡：游戏里显示的是主数据的名字，主数据查不到才用方案里记的
        name = cost_of.card_name(cid) or o.get("name")
        items.append(Item(card_id=cid, target=target, level_now=int(now), pt=cost_of.cost(cid, int(now), target),
                          name=name))  # fmt: skip
    return items


def _run_upgrade(items: list) -> list[dict]:
    """连游戏、进编成菜单的支援卡「選択」列表，把 items 升到目标等级（hiro.produce.support_upgrade.upgrade）。"""
    from hiro.produce import formation_menu
    from hiro.produce.support_upgrade import upgrade
    from hiro.tool_device import open_tool_device
    from hiro.vision.support_screens import read_support_formation, read_support_list

    raw = open_tool_device(pausable=True)
    try:
        dev = formation_menu.tool_device(raw)

        def open_list() -> None:
            formation_menu.open_picker(
                dev,
                "support",
                ready=lambda img: read_support_list(img) is not None,  # pyright: ignore[reportArgumentType]
                read_formation=read_support_formation,
            )

        return upgrade(dev, items, open_list=open_list, read_list=read_support_list)
    finally:
        if hasattr(raw, "close"):
            raw.close()


def _upgrade(items: list, path: Path, mode: str) -> tuple[int, list[dict]]:
    """升级支援卡（N278 PR 5）。升好的卡（停下前已经升好的也算）把方案里的等级、信息库的支援卡快照改成新等级。
    返回 (退出码, 每张卡的结果)：0 = 都升好了（或本来就到了）；8 = Pt 不够、一张没升；9 = 其他没升成的情况。"""
    from hiro.produce.formation_writer import FormationWriteError
    from hiro.produce.support_upgrade import UPGRADE_FAIL_EXIT, UpgradeStop

    names = "、".join(f"{i.label} Lv{i.level_now}→{i.target}" for i in items)
    logger.info("开局前准备：升级支援卡 %s", names)
    try:
        done = _run_upgrade(items)
    except UpgradeStop as e:
        _record_upgrades(path, mode, e.done)
        return _stop(e.message, e.code), e.done
    except FormationWriteError as e:  # 进编成菜单 / 选择列表时出错
        _record_upgrades(path, mode, getattr(e, "done", None) or [])
        return _stop(f"开局前升级支援卡：{e}，没有升级", UPGRADE_FAIL_EXIT), getattr(e, "done", None) or []
    except Exception as e:  # 设备断了 / 被接管等：先把已经升好的卡记进方案和库存，再照原样往上抛（CodeRabbit #549）
        if done := getattr(e, "done", None):
            _record_upgrades(path, mode, done)
        raise
    _record_upgrades(path, mode, done)
    ups = [d for d in done if not d.get("skipped")]
    logger.info(
        "开局前准备：支援卡升级做完（升了 %d 张，花 %s Pt；%d 张本来就到了）",
        len(ups),
        f"{sum(int(d.get('pt') or 0) for d in ups):,}",
        len(done) - len(ups),
    )
    return 0, done


def _record_upgrades(path: Path, mode: str, done: list[dict]) -> None:
    """升好的卡记下来：方案里 level_now / level 改成新等级（下次开局检查不再问，考试搜索按新等级算），
    信息库补一份支援卡快照（最新快照的原样拷贝、只改这几张的等级，来源 support_upgrade；扫描时间沿用原来的）。
    记不成只记警告：卡已经在游戏里升好了，不因为这个不开局。"""
    levels = {str(d["support_card_id"]): int(d["to"]) for d in done if d.get("to") is not None}
    if not levels:
        return
    from hiro.brain import formation_plan as fp

    try:
        plan = fp.load(path)
        if plan:
            for o in (plan.get("support") or {}).get("own") or []:
                if (lv := levels.get(str(o.get("support_card_id")))) is not None and not o.get("rental"):
                    o["level_now"] = o["level"] = lv
            _save_home_or_file(path, plan, mode)
    except OSError as e:
        logger.warning("支援卡升好了，但方案里的等级没改成（%s）：下次开局检查可能还会问", e)
    try:
        from hiro.cli.cmd_info import import_inventory
        from hiro.cli.store import open_store

        raw = open_store().latest_raw("supports")
        cards = raw.get("cards") if isinstance(raw, dict) else None
        if not isinstance(raw, dict) or not isinstance(cards, dict) or not any(cid in cards for cid in levels):
            logger.info("信息库里没有这几张支援卡的扫描记录，只改了方案里的等级")
            return
        new = {**raw, "cards": {cid: dict(c, level=levels.get(cid, c.get("level"))) for cid, c in cards.items()},
               "upgraded": {"at": time.strftime("%Y-%m-%d %H:%M:%S"), "levels": levels}}  # fmt: skip
        import_inventory("supports", new, source="support_upgrade")
    except Exception as e:  # noqa: BLE001  信息库写不成不影响开局（卡已经升好）
        logger.warning("支援卡升好了，但信息库的支援卡等级没改成（%s）：下次出方案前请重扫支援卡", e)


def main(argv: list[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    if "--" not in args:
        return _stop("用法：python -m hiro.runtime.prepare_start --mode <模式> [--out 文件] -- <开局命令…>", 2)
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
    ap.add_argument(
        "--upgrade",
        default="",
        help="玩家选了开局前先升级的支援卡（卡:目标等级，逗号分隔，N278）：读 / 写编成之前在编成菜单的选择列表里升好",
    )
    opts = ap.parse_args(args[:i])
    inner = args[i + 1 :]
    if not inner:
        return _stop("没有给开局命令", 2)
    logging.basicConfig(level=logging.INFO, format="[%(asctime)s] [%(levelname)s] [%(name)s] %(message)s")
    from hiro.devices.scrcpy_session import scrcpy_session
    from hiro.loop import pause_flag
    from hiro.runtime.loop import TakeoverInterrupted

    pause_flag.wait_until_recording()
    rc = 1
    with scrcpy_session(preserve_if=lambda: rc != 0):
        try:
            rc = _main_with_opts(opts, inner)
        except TakeoverInterrupted:
            rc = _stop("手动接管后编成页面可能已变，请确认游戏画面后重新开局", 6)
    return rc


def _main_with_opts(opts, inner: list[str]) -> int:
    if why := roster_reason(opts.mode, inner):
        return _stop(why, 7)
    if why := locked_reason(opts.mode, inner):
        return _stop(why, 7)
    if why := difficulty_locked(opts.mode, inner):
        return _stop(why, 7)

    from hiro.brain import formation_plan as fp

    mode = opts.mode
    path = plan_path()
    plan = fp.load(path)
    if not plan:
        return _stop(f"没有开局编成方案（{path}）", 2)
    if "memory" in opts.what.split(",") and (merr := (plan.get("memory") or {}).get("error")):
        # N216（12-04 Mac）：方案没选出回忆（回忆库存没扫全 / 没有能用的），原来照样写 6 分钟支援卡，开局时才报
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
            "开局前准备：编成方案改用玩家同意覆盖的 %s",
            "、".join(f"{LABEL[w]}编成 {n} 号" for w, n in consent.items()),  # 不算降级：玩家自己同意的
        )
    rec: dict = {"mode": mode, "picked": {}, "wrote": False}
    homed = False  # 这次准备里已经先回过首页（升级、读编成位或写编成之前各要一次，回过就不再回）
    if opts.upgrade:
        # N278 PR 5：玩家在开局检查里选了「升级」（开关 HIRO_SUPPORT_UPGRADE_ASK，PR 3；PR 6 起缺省开）。读 / 写编成之前做，
        # 不挂在下面「有没写的编成」里：编成早就写好了也要升级
        from hiro.cli.cmd_plan import with_current_levels
        from hiro.produce.support_upgrade import UpgradeStop

        try:
            # 现在等级和开局检查问的时候一样按信息库算（N339）：方案不分账号、可能是别的偶像卡开局前升过的旧等级；不存盘
            items = _upgrade_items(opts.upgrade, with_current_levels(plan))
        except ValueError as e:
            return _stop(f"开局前升级支援卡：{e}", 2)
        except UpgradeStop as e:
            return _stop(e.message, e.code)
        from hiro.devices import device_name
        from hiro.produce.support_upgrade import UPGRADE_DEVICES, UPGRADE_FAIL_EXIT

        if (dn := device_name()) not in UPGRADE_DEVICES:
            return _stop(
                f"开局前自动升级支援卡目前只在 Windows DMM 上实机验过（这台设备是 {dn}），没有升级；"
                "请先在游戏里手动升级，或在开局检查里选「不升级」",
                UPGRADE_FAIL_EXIT,
            )
        if stop := _ensure_home():
            return _stop(stop, 6)
        homed = True
        rc, rec["upgraded"] = _upgrade(items, path, mode)
        _write_rec(opts.out, rec)
        if rc:
            return rc
        plan = fp.load(path) or plan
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
        if not homed and (stop := _ensure_home()):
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
            # 具体原因写编成那一步（tools/write_formation，同一个结果文件）已经写过：这里只记一行普通日志，不再盖掉它
            # （G3 11-26：对话卡只显示「写编成没成功，没有开局（原因见上面的日志）」，界面里看不到日志）
            print("写编成没成功，没有开局", file=sys.stderr, flush=True)
            return rc
        rec["wrote"] = True
    _write_rec(opts.out, rec)
    logger.info("开局前准备做完，开局")
    return _exec(inner)


if __name__ == "__main__":
    from hiro import outcome

    sys.exit(outcome.main(main))
