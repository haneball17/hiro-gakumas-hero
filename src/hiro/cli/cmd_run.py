"""`hiro run …`：开局 / 扫描（交给 hiro 服务跑）、看状态和事件流、暂停 / 接手 / 继续 / 停止。"""

from __future__ import annotations

import json
import os
import re
import sys
import time
from collections.abc import Callable
from pathlib import Path

from hiro.cli import client
from hiro.cli.jobs import KINDS, LIVE, LLM_VARS
from hiro.cli.registry import Arg, CliError, Risk, command
from hiro.state.modes import DEFAULT_FAMILY
from hiro.state.tops_routes import ROUTES, configured

_TERMINAL_WAIT = 0.5


PARAMS = (
    "command",
    "mode",
    "idol",
    "layers",
    "max_runs",
    "tops_retry",
    "tops_takeover",
    "tops_route",
    "seconds",
    "no_llm",
    "scenario",
    "what",
    "name",
    "dry_run",
    "fix",
    "main_attr",
    "support_set",
    "memory_set",
    "difficulty",
    "farm",
    "farm_target",
    "exam_search",
    "boost",
    "event",
    "then_main",
    "items",
    "contest_pick",
    "shop",
    "shop_items",
    "shop_ap",
    "shop_refresh",
    "coin_gacha",
    "chapter",
    "until",
    "final_rank",
    "plugins",
    "sources",
    "only",
    "prepare",
    "prepare_note",
    "prepare_what",
    "prepare_upgrade",  # 任务要用（jobs._with_prepare → prepare_start --upgrade）；重发时开局检查先清掉、按这次的选择重算
    # support_upgrade（玩家对「是否升级」的回答）不进任务参数：首页「再打一把」/「再试一次」按任务参数重发时要重新问，
    # 不能拿上次的回答顶替（卡和 Pt 可能变了，全自动下确认卡会被自动点掉）
    "overwrite",
    "full",
    "dmm_locale",
)


SCENARIO_JOBS = ("write-formation", "scan-formations")  # 按 --scenario 选模式的编成任务


def _params(a: dict) -> dict:
    out = {k: a[k] for k in PARAMS if a.get(k) not in (None, False)}
    if a.get("kind") == "tops" and a.get("tops_job"):
        out["tops_job"] = a["tops_job"]
    if a.get("kind") in SCENARIO_JOBS:
        # 把实际用的模式写进 job.json：以后判断「写过哪个模式的编成」不靠当时的缺省值去猜（#360 CodeRabbit）
        # 读编成位缺省读所有已开放的模式（N246）；写编成缺省初
        from hiro.cli.jobs import SCAN_FORMATIONS_DEFAULT

        out.setdefault("scenario", SCAN_FORMATIONS_DEFAULT if a.get("kind") == "scan-formations" else DEFAULT_FAMILY)
    return out


def _precheck(a: dict) -> None:
    import sys

    from hiro.cli import jobs
    from hiro.cli.registry import CliError

    if a["kind"] == "tops":
        if a.get("tops_takeover") and a.get("command") == "resume":
            raise CliError("bad_args", "接管和续打不能同时使用", "请选择一种启动方式", exit_code=2)
        if route := a.get("tops_route"):
            if a.get("command") == "resume":
                raise CliError("bad_args", "续打沿用原路线", "请移除 --tops-route", exit_code=2)
            if route not in configured():
                raise CliError("bad_args", f"没有完整的 {route} 考试配置", "请检查游戏数据和开放路线", exit_code=2)
        limit = a.get("max_runs")
        if limit is not None and not 1 <= limit <= 10:
            raise CliError("bad_args", "TOPS 局数超出范围", "请选择 1 至 10 局", exit_code=2)
        if any(a.get(k) for k in ("idol", "mode", "memory_set", "support_set")):
            raise CliError("bad_args", "TOPS 使用游戏内编成", "请先在游戏中选择偶像和回忆编成", exit_code=2)
        if a.get("command") == "resume":
            from hiro.cli.home import hiro_home

            checkpoint = jobs.tops_checkpoint(hiro_home())
            if not checkpoint or a.get("tops_job", checkpoint.parent.parent.name) != checkpoint.parent.parent.name:
                raise CliError("bad_args", "当前账号没有匹配的 TOPS 中断记录", "请核对助手账号和游戏进度", exit_code=2)
            a["tops_job"] = checkpoint.parent.parent.name
    elif a.get("max_runs") is not None or a.get("tops_retry") or a.get("tops_takeover") or a.get("tops_route"):
        raise CliError("bad_args", "路线、局数和再挑战选项仅用于 TOPS", "请移除 TOPS 专用参数", exit_code=2)
    if a["kind"] == "fit-window" and jobs.sys.platform != "win32":
        raise CliError("windows_only", "调窗口大小只用于 Windows DMM 版", "Mac 上 PlayCover 的窗口不用调")
    if a["kind"] == "write-formation" and a.get("scenario") == "open":
        raise CliError(
            "bad_args",
            "写编成要指定一个模式（hif / hajime / nia），open 只用于读编成位",
            "写哪个模式的编成就传哪个，例如 --scenario hajime",
            exit_code=2,
        )
    dev_opt = str(a.get("device") or os.environ.get("HIRO_DEVICE") or "").strip().lower()
    if jobs.sys.platform == "win32" and dev_opt not in ("mumu", "adb", "leidian", "maatools", "scrcpy"):
        from hiro.cli import play_prefs
        from hiro.cli.home import hiro_home
        from hiro.devices.dmm_components import PendingVerificationBlockedError, assert_dmm_tasks_allowed
        from hiro.devices.dmm_locale import resolve_dmm_locale

        try:
            if a.get("dmm_locale"):
                eff_locale = resolve_dmm_locale(str(a["dmm_locale"]))
            else:
                eff_locale, _loc_src = play_prefs.resolve_locale_from_settings(hiro_home())
            assert_dmm_tasks_allowed(hiro_home(), locale=eff_locale)
        except ValueError as e:
            raise CliError("bad_locale", str(e), "HIRO_DMM_LOCALE 仅支持 ja 或 zh-CN", exit_code=2) from e
        except PendingVerificationBlockedError as e:
            raise CliError("dmm_pending_verify", str(e), "请先完成 DMM 组件就绪验证或回滚") from e
    if a["kind"] == "write-formation":
        from hiro.cli import paths
        from hiro.cli.home import hiro_home

        if not paths.plan_path(hiro_home()).is_file():
            raise CliError("no_plan", "尚未生成编成方案", "请先前往「编成方案」页生成方案")
        if not a.get("dry_run"):
            try:
                plan = json.loads(paths.plan_path(hiro_home()).read_text(encoding="utf-8"))
            except (OSError, ValueError) as e:
                # 文件在、但读不出来：和 plan show / run start 一样报 plan_unreadable，不当成空方案（CodeRabbit #270）
                raise CliError(
                    "plan_unreadable",
                    f"编成方案文件读不出来（{e}）",
                    f"文件在 {paths.plan_path(hiro_home())}；到「编成方案」页重新生成会覆盖它",
                ) from e
            what = [
                w.strip() for w in (a.get("what") or "support,memory").split(",") if w.strip() in ("support", "memory")
            ]
            _check_plan_sets(
                plan,
                what,
                ((plan.get("idol") or {}).get("idol_card_id") or ""),
                kind=a.get("scenario") or DEFAULT_FAMILY,
            )
        if a.get("name") and str(a["name"]).lower() != "off":
            from hiro.brain.formation_names import check_name

            if (why := check_name(str(a["name"]))) is not None:
                raise CliError("bad_args", why, "编成名例如 Hiro HIF Da；不改名写 --name off", exit_code=2)
        if not a.get("dry_run") and "memory" in (a.get("what") or "support,memory"):
            _check_memory_freshness(paths.plan_path(hiro_home()), hiro_home())
    if a["kind"] in ("hajime", "nia") and (a.get("command") or "new") == "new" and not a.get("idol"):
        from hiro.cli.home import hiro_home

        raise CliError(
            "bad_args",
            "开新的一局要指定偶像卡",
            "加 --idol <偶像卡编号>，例如 i_card-skin-shro-3-007",
            exit_code=2,
            data={"candidates": idol_candidates(hiro_home(), a["kind"])},
        )
    if a["kind"] == "daily" and a.get("items"):
        bad = [i for i in a["items"].split(",") if i and i not in jobs.DAILY_ITEMS]
        if bad:
            raise CliError(
                "bad_args", f"日常里没有这些项：{'、'.join(bad)}", "可选：" + "、".join(jobs.DAILY_ITEMS), exit_code=2
            )
    if a.get("exam_search") is not None and a["kind"] in jobs.EXAM_SEARCH_KEYS:
        # 写错的场次（如 hajime 写了 r1）原来静默变成「全部快速」（#197 review）：直接报出来
        keys = jobs.EXAM_SEARCH_KEYS[a["kind"]]
        given = [x.strip().lower() for x in str(a["exam_search"]).split(",") if x.strip()]
        if bad := [x for x in given if x not in keys and x != "none"]:
            raise CliError(
                "bad_args",
                f"{a['kind']} 没有这些场次：{'、'.join(bad)}",
                "可选：" + "、".join(keys) + "；都快速写 none",
                exit_code=2,
            )
    if a["kind"] == "nia" and a.get("difficulty") in ("regular", "legend"):
        raise CliError(
            "bad_args", f"N.I.A 没有 {a['difficulty'].upper()}，只有 pro / master", "改成 --difficulty pro", exit_code=2
        )
    _check_formation_plan(a)
    del sys


FORMATION_KINDS = ("hif", "hajime", "nia")  # 开局要走编成步骤（第 2、3 步）的模式


# 回忆扫描之后新多出来的回忆在这么多份以内，写回忆不要求重扫：列表按入手新到旧排，旧回忆按位置整体往后挪这么多格，
# 写编成按位置往后找 SHIFT_FWD（30）格（hiro.produce.formation_writer.pick_memory），留余量
STALE_NEW_OK = 24
NEW_MEMORIES = {"hif": 2}  # 一局大约多几份回忆：H.I.F 选拔 + 本战各一份；其余一局一份


IDOL_CHOICES = 6  # choose_idol 收 2～8 张；最近用过的最多 3 张，其余补库存里的 SSR
RECENT_IDOLS = 3


def idol_candidates(home: Path, kind: str) -> list[str]:
    """N97：玩家没点名偶像时给助手的候选偶像卡（info_idols 里的编号）：这个模式最近开局用过、库存里还在的在前（新的在前），
    再按库存顺序补 SSR，一共最多 IDOL_CHOICES 张。没扫描过偶像卡时只给最近用过的；什么都没有给 []。"""
    from hiro.cli import jobs
    from hiro.cli.store import open_store

    def key(cid: str) -> str:
        return cid.replace("i_card-skin-", "i_card-")

    try:
        _meta, rows = open_store().latest("idols")
    except Exception:  # noqa: BLE001  库打不开就当没扫描过：候选只是给玩家少打字，不挡报错本身
        rows = []
    owned = {key(r["id"]): r for r in rows if r.get("id")}
    out: list[str] = []
    for p in sorted(jobs.jobs_dir(home).glob("*/job.json"), reverse=True):
        if len(out) >= RECENT_IDOLS:
            break
        try:
            rec = json.loads(p.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        idol = str((rec.get("params") or {}).get("idol") or "") if rec.get("kind") == kind else ""
        if not idol or (owned and key(idol) not in owned):
            continue
        cid = owned[key(idol)]["id"] if owned else idol
        if cid not in out:
            out.append(cid)
    for r in rows:
        if len(out) >= IDOL_CHOICES:
            break
        if r.get("id") and r.get("rarity") == "SSR" and r["id"] not in out:
            out.append(r["id"])
    return out


def _check_memory_freshness(plan_path: Path, home: Path) -> None:
    """写回忆编成靠方案里记的库存位置（第几行第几列，按库存扫描时数的）：
    - 回忆扫描之后又打完过培育：每局多一份回忆，列表位置变了（Mac 11-24 16:44：11-23 11:22 扫的库存，
      20:33 那局「初」之后再写，翻了 28 格没找到才停）。估计多出来的回忆在 STALE_NEW_OK 份以内不算（见上）；
    - 方案比最近一次回忆扫描还早：方案里的位置是旧库存的。
    两种都在写之前说清楚，不进游戏。没有回忆扫描记录（导入的库存）时不判断。"""
    from datetime import datetime

    from hiro.cli.jobs import jobs_dir
    from hiro.cli.store import Store

    db = home / "hiro.db"
    if not db.is_file():
        return
    try:
        plan = json.loads(plan_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return
    st = Store(db)
    # 方案来自分片库存（设计 5.6 / D14）：看方案用到的那几片里最早的一次扫描，不看旧的整表快照
    used = {c["slice"] for c in (plan.get("memory") or {}).get("chosen") or [] if c.get("slice")}
    if used:
        cov = st.slice_coverage()
        times = [cov[k]["scanned_at"] for k in used if k in cov]
        if len(times) < len(used):
            return
        scanned = min(times)
    else:
        history = st.history("memories")
        if not history:
            return
        scanned = history[0]["scanned_at"]
    try:
        scanned_ts = datetime.strptime(scanned, "%Y-%m-%d %H:%M:%S").timestamp()
    except ValueError:
        return
    played = []
    for p in jobs_dir(home).glob("*/job.json"):
        try:
            j = json.loads(p.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if j.get("kind") in FORMATION_KINDS and j.get("state") == "done" and (j.get("ended_at") or 0) > scanned_ts:
            played.append(j)
    # 新回忆插在最前面，旧回忆按位置整体往后挪；写编成按位置往后找、每格点开核对，挪得不多就找得到、也不会选错，
    # 不用每打一局都重扫（用户 11-28）。估计多出来的回忆可能挪出搜索范围时才要求重扫
    new = sum(NEW_MEMORIES.get(j.get("kind"), 1) for j in played)
    chosen = (plan.get("memory") or {}).get("chosen") or []
    # 导入的回忆按内容在整片里找（#455，formation_writer.pick_memory_by_content），不靠位置：多了多少新回忆都找得到
    by_position = not chosen or any(c.get("locate") != "content" for c in chosen)
    if by_position and new > STALE_NEW_OK:
        raise CliError(
            "inventory_stale",
            f"回忆库存扫描于 {scanned}，之后已完成 {len(played)} 局培育（约新增 {new} 份回忆，列表位置变化较多）",
            "请先在「资料库 → 扫描」重扫回忆，并在「编成方案」页重新生成方案",
        )
    if (plan.get("created") or "") < scanned:
        raise CliError(
            "plan_stale",
            f"当前编成方案早于最新回忆扫描（{scanned}），列表位置已过期",
            "请前往「编成方案」页重新生成方案",
        )


def parse_overwrite(value) -> dict[str, int]:
    """--overwrite 的值（「memory=13」「support=18,memory=13」）→ {"memory": 13}。空值返回 {}；格式不对报 CliError（N65）。"""
    out: dict[str, int] = {}
    for part in str(value or "").split(","):
        if not part.strip():
            continue
        what, _, num = part.partition("=")
        what = what.strip()
        if what not in ("support", "memory") or not re.fullmatch(r"[0-9]{1,2}", num.strip()) or not 1 <= int(num) <= 20:
            raise CliError(
                "bad_overwrite",
                f"--overwrite 写法不对：{part.strip()}",
                "写成 memory=13 或 support=18,memory=13（玩家同意覆盖的编成位号，1–20）",
            )
        out[what] = int(num)
    return out


def _check_formation_plan(a: dict) -> None:
    """新开一局（H.I.F 只算选拔）又没指定编成号时，要有这张卡 × 这个模式的开局编成方案，而且已经写进游戏，
    否则任务进了游戏流程才报「开局要编成号」或第 2 / 3 步核对对不上退出（Mac 11-24：方案是给月村手毬的，H.I.F、藤田ことね的「初」都这样白开了一次）。

    2026-11-26 起方案按「偶像卡 × 模式」存（plans/<模式>/<偶像卡>.json）：这张卡在这个模式没有方案就按社区攻略自动出一份
    （编成位号沿用这个模式上一份方案的），再让玩家先「写编成」；有方案就把它设为当前方案（开局核对、写编成都读当前方案）。"""
    from hiro.brain import formation_plan as fp
    from hiro.cli import paths
    from hiro.cli.home import hiro_home

    _normalize_upgrade_choice(a)
    kind = a["kind"]
    if kind not in FORMATION_KINDS or (a.get("command") or "new") != "new":
        return
    if kind == "hif" and (a.get("mode") or "qualify") == "main":
        return  # 本战不走编成步骤，用的是选拔得到的回忆
    # 支援卡 / 回忆分开看：两样都指定了编成号才不看方案；只给了一样，另一样还要方案里有（CodeRabbit #88）
    explicit = {
        "support": a.get("support_set") or os.environ.get("HIRO_SUPPORT_SET"),
        "memory": a.get("memory_set") or os.environ.get("HIRO_MEMORY_SET"),
    }
    given = {k: bool(v) for k, v in explicit.items()}
    consent = parse_overwrite(a.get("overwrite"))
    if clash := [w for w in consent if given[w]]:
        label = {"support": "支援卡", "memory": "回忆"}
        raise CliError(
            "bad_overwrite",
            f"{'、'.join(label[w] for w in clash)}同时给了 --overwrite 和 --{clash[0]}-set",
            "要把方案写进某个号、覆盖原来的卡，只用 --overwrite（例 memory=13）；--memory-set 是直接用游戏里现成的编成，不写方案",
        )
    if all(given.values()):
        return
    env_plan = os.environ.get("HIRO_FORMATION_PLAN")
    idol = (a.get("idol") or "").replace("i_card-skin-", "i_card-")
    home = hiro_home()
    if consent and not idol:
        raise CliError(
            "bad_overwrite",
            "--overwrite 要和 --idol 一起用（按这张偶像卡在这个模式的编成方案写进点名的号）",
            "带上 --idol <偶像卡编号> 再发起",
        )  # #192 CodeRabbit：没给偶像时走旧方案文件的核对，同意会被悄悄忽略
    if consent and (env_plan == "off" or (env_plan and Path(env_plan).resolve() != paths.plan_path(home).resolve())):
        raise CliError(
            "bad_overwrite",
            "现在用的是指定的方案文件（HIRO_FORMATION_PLAN），--overwrite 用不上",
            "去掉 --overwrite；要写编成用 hiro run start write-formation",
        )  # #192 review：别悄悄忽略玩家的同意
    if env_plan == "off":
        return
    # 显式指定了别的方案文件：照以前只核对偶像。指向当前方案的（paths.apply_to_process 补进进程环境的缺省值，
    # 常驻服务出过一次方案后就一直在）不算显式
    if env_plan and Path(env_plan).resolve() != paths.plan_path(home).resolve():
        _check_plan_file(Path(env_plan), idol, kind, given)
        return
    todo = [w for w in ("support", "memory") if not given[w]]  # 开局给了编成号的那样直接用游戏里编好的，不用写

    def not_written(plan: dict, name: str, lead: str) -> CliError:
        """方案里没指定的那几样还没写进游戏：只列这几样的编成位号，写编成也只写这几样。"""
        parts = fp.unwritten(plan, kind, todo)
        label = {"support": "支援卡", "memory": "回忆"}
        where = "、".join(f"{label[w]}编成 {(plan.get(w) or {}).get('set')} 号" for w in parts)
        what = "" if len(parts) == 2 else f" --what {parts[0]}"
        return CliError(
            "plan_not_written",
            f"{lead}（{where}），游戏里{'这两个编成位' if len(parts) == 2 else '这个编成位'}还是之前的，要先写进去",
            f"写进游戏：hiro run start write-formation --scenario {kind}{what}；写完再开局",
        )

    if idol:
        # 这张卡在这个模式的方案文件在、但读不出来：别当成没方案自动出一份、也别让 find_plan 退回当前方案后 save_plan 写到这个路径上，
        # 都会把它盖掉。放在 find_plan 之前查（CodeRabbit #270 cmd_run.py:281、#273）
        key = fp.plan_key_path(home, idol, kind)
        if key.is_file() and fp.load(key) is None:
            raise CliError(
                "plan_unreadable",
                "这张偶像卡在这个模式的编成方案读不出来",
                f"文件是 {key}，自动出新方案会覆盖它；要留着先备份或修好，不要了就删掉它再开局",
            )
    found = fp.find_plan(home, idol, kind) if idol else None
    if found is None:
        if not idol:
            _check_plan_file(paths.plan_path(home), idol, kind, given)
            return
        from hiro.cli.cmd_plan import make_plan
        from hiro.cli.registry import CliError as _E

        s_set, m_set = fp.inherited_sets(home, kind)  # 没指定的沿用这个模式上一份方案的位号
        if sv := explicit["support"]:
            s_set = int(sv)
        if mv := explicit["memory"]:
            m_set = int(mv)
        try:
            plan, _path = make_plan(home, idol, kind, difficulty=a.get("difficulty"), support_set=s_set,
                                    memory_set=m_set, source="auto")  # fmt: skip
        except _E as e:
            if e.code == "no_inventory":
                raise CliError(
                    "no_plan",
                    "尚无编成方案，且缺少支援卡与回忆库存",
                    "请先前往「资料库 → 扫描」扫描支援卡与回忆，开局时将自动生成方案",
                ) from None
            raise
        name = (plan.get("idol") or {}).get("name") or idol
        plan, upgrade = _ask_support_upgrade(a, home, plan, kind, idol, given)
        base, (plan, _) = plan, fp.apply_consent(plan, kind, consent)
        if _auto_formation() and _prepare_in_job(a, home, plan, kind, todo, base=base):
            _apply_upgrade_choice(a, upgrade, todo)
            return
        _check_plan_sets(plan, [w for w in ("support", "memory") if not given[w]], idol, kind,
                         lead=f"已按社区攻略给「{name}」出了这个模式的开局编成方案，")  # fmt: skip
        raise not_written(plan, name, f"已按社区攻略给「{name}」出了这个模式的开局编成方案")
    plan, path = found
    if path != paths.plan_path(home):
        fp.activate(home, plan)  # 开局核对、写编成都读当前方案
    # 问不问升级按信息库的等级判断（N339）；只给 _ask_support_upgrade 看，往下写编成、存方案的还是原来那份（方案不分账号，不存别的账号的等级）
    view = plan
    if _upgrade_ask_on() and not given["support"]:  # 开关关着、给了编成号时不问，和以前一样
        from hiro.cli.cmd_plan import with_current_levels

        view = with_current_levels(plan)
    new, upgrade = _ask_support_upgrade(a, home, view, kind, idol, given)
    plan = plan if new is view else new  # 选了「不升级」时是按现在的等级重排的新方案
    base, (plan, _) = plan, fp.apply_consent(plan, kind, consent)
    name = (plan.get("idol") or {}).get("name") or idol
    if _auto_formation() and _prepare_in_job(a, home, plan, kind, todo, base=base):
        _apply_upgrade_choice(a, upgrade, todo)
        return
    _check_plan_sets(plan, [w for w in ("support", "memory") if not given[w]], idol, kind, lead=f"「{name}」的")
    if fp.needs_write(plan, kind, todo):
        raise not_written(plan, name, f"「{name}」的开局编成方案还没写进游戏")
    _apply_upgrade_choice(a, upgrade, todo)  # 编成已写好、不用准备：选了升级也要走开局前准备（升级那一步）


UPGRADE_ASK = "发现了更好的支援卡，是否将支援卡升级？"  # 用户原话（N278）
NO_UPGRADE_NOTE = "没有升级支援卡：按现在的等级重排了方案"
# 重扫支援卡 / 别的偶像卡开局前升了卡，都只改信息库：开局检查按信息库的等级判断要不要问（cmd_plan.with_current_levels，N339）
UPGRADE_UNSUPPORTED = (
    "这台设备还不能自动升级支援卡，请到游戏里手动升级后重扫支援卡，并在「编成方案」页重新生成方案，或选「不升级」"
)


def _upgrade_ask_on() -> bool:
    """N278 开局问「要不要先升级支援卡」。PR 6（用户 12-10 定，DMM 实机验收通过后）起缺省开；
    HIRO_SUPPORT_UPGRADE_ASK=0（false / off / no）关掉，开局和以前一模一样。"""
    return os.environ.get("HIRO_SUPPORT_UPGRADE_ASK", "").strip().lower() not in ("0", "false", "off", "no")


def _upgrade_supported() -> bool:
    """这台设备能不能在开局前自动升级支援卡：和 prepare_start 一样按 hiro.devices.device_name 判
    （HIRO_DEVICE 没设 = auto，Windows 上是 DMM），只认实机验过的 produce.support_upgrade.UPGRADE_DEVICES。"""
    from hiro.devices import device_name
    from hiro.produce.support_upgrade import UPGRADE_DEVICES

    return device_name(env=os.environ) in UPGRADE_DEVICES


def _normalize_upgrade_choice(a: dict) -> None:
    """--support-upgrade 和 --support-set 不能一起给（给了编成号就是直接用游戏里现成的编成，没有方案可升级 / 重排）。
    prepare_upgrade 只由开局检查填（重试卡会把上次的原样带回来，这里清掉按方案重算）；开关关着时 --support-upgrade 当没给，
    开局和以前一模一样。"""
    if a.get("support_upgrade") and a.get("support_set"):
        raise CliError(
            "bad_args",
            "--support-upgrade 和 --support-set 不能一起用",
            "--support-set 是直接用游戏里现成的支援卡编成，不按方案、也不升级；要按方案开局就去掉 --support-set",
            exit_code=2,
        )
    if a.get("prepare_upgrade"):
        a["prepare_upgrade"] = None
    if a.get("prepare_note"):
        # 重发带回来的升级那句（「把 … 升级（…）」/ 不升级那句）也清掉：这次问不问、升不升由下面重算，
        # 不然开关关了还写着要升级，或者卡 / Pt 变了出两句。只因为升级才强制的开局前准备（没有别的步骤）一起撤掉
        rest = [p for p in str(a["prepare_note"]).split("；") if p and not _is_upgrade_note(p)]
        a["prepare_note"] = "；".join(rest) or None
        if not rest:
            a["prepare"] = a["prepare_what"] = None
    if not _upgrade_ask_on() and a.get("support_upgrade"):
        a["support_upgrade"] = None


_UPGRADE_NOTE_RE = re.compile(r"把 .+ 升级（(约 [\d,]+ Pt|要多少 Pt 查不到)）")


def _is_upgrade_note(part: str) -> bool:
    return part == NO_UPGRADE_NOTE or _UPGRADE_NOTE_RE.fullmatch(part) is not None


def _reissue_args(a: dict) -> list[str]:
    """按解析后的参数拼回能直接重发的 run start 参数（不含 run start 两个词、不含 --support-upgrade）。
    开局检查自己填的 --prepare / --prepare-note / --prepare-what / --prepare-upgrade 不带，重发时会重新算。"""
    from hiro.cli.registry import COMMANDS

    skip = {"support_upgrade", "prepare", "prepare_note", "prepare_what", "prepare_upgrade"}
    out: list[str] = []
    for arg in COMMANDS["run start"].args:
        v = a.get(arg.dest)
        if arg.positional:
            out.append(str(v))
        elif arg.dest in skip or v is None or v is False or v == arg.default:
            continue
        elif arg.type == "bool":
            out.append(arg.name)
        else:
            out += [arg.name, str(v)]
    return out


def _upgrade_text(items: list[dict], total: int | None) -> str:
    cards = "、".join(f"{i.get('name') or i['support_card_id']} Lv{i['level_now']}→{i['level_target']}" for i in items)
    pt = f"约 {total:,} Pt" if total is not None else "要多少 Pt 查不到"
    return f"把 {cards} 升级（{pt}）"


def _ask_support_upgrade(a: dict, home: Path, plan: dict, kind: str, idol: str, given: dict) -> tuple[dict, dict]:
    """N278（用户 12-10）：推荐率方案里有自有卡现在等级 < 不用重复卡能升到的等级（照例拉满）时，开局前由玩家决定升不升级。
    参数里没有选择（--support-upgrade）：报 support_upgrade_ask，error.data 带要升级的卡、合计 Pt 和重发用的参数，不出确认卡。
    - no：按现在的等级重排方案（编成号、难度、来源、玩家指定的主属性、SP 卡张数沿用原方案），存盘后照常往下出确认卡（存盘在取方案快照之前，确认卡不会作废）。
    - yes：方案不动，返回要升级的卡，由 _apply_upgrade_choice 强制开局前准备、把卡传给任务。
    不问：开关关着；支援卡给了编成号；不是推荐率选法；方案记着 levels=now（玩家上次选了不升级）；没有要升级的卡。
    返回 (之后用的方案, {"note": 确认卡「开局前」要加的话, "upgrade": "卡:目标等级,…"})；不用管时第二项为空。"""
    from hiro.brain import support_upgrade

    if not _upgrade_ask_on() or given["support"]:
        return plan, {}
    sup = plan.get("support") or {}
    if sup.get("method") != "rate" or sup.get("levels") == "now":
        return plan, {}
    items = support_upgrade.upgrade_items(sup)
    if not items:
        return plan, {}
    total = support_upgrade.total_pt(items)
    choice = a.get("support_upgrade")
    supported = _upgrade_supported()
    if not choice:
        data = {"items": items, "pt_total": total, "pt_have": None, "args": _reissue_args(a),
                "upgrade_supported": supported}  # fmt: skip
        hint = (
            "由玩家决定，不要替玩家选：升级就带 --support-upgrade yes 重新开局（开局前先把这些卡升到能升到的等级），"
            "不升级就带 --support-upgrade no（按现在的等级重排编成方案）"
        )
        if not supported:
            # 照样问（用户要被问到），但标明这台设备选不了「升级」：界面藏掉「升级」、写上这句（N278 PR 6）
            data["upgrade_reason"] = UPGRADE_UNSUPPORTED
            hint = (
                f"{UPGRADE_UNSUPPORTED}。由玩家决定，不要替玩家选：不升级就带 --support-upgrade no"
                "（按现在的等级重排编成方案）；要升级请玩家先在游戏里手动升级、重扫支援卡，并在「编成方案」页重新生成方案，再重新开局"
            )
        raise CliError("support_upgrade_ask", UPGRADE_ASK, hint, data=data)
    if choice == "yes" and not supported:
        # 这台设备开局前准备里升不了（prepare_start 会停在 UPGRADE_FAIL_EXIT）：开局检查就拦下，不出确认卡（N278 PR 6）
        raise CliError(
            "support_upgrade_unsupported",
            UPGRADE_UNSUPPORTED,
            "去掉 --support-upgrade yes：玩家在游戏里手动升级后重扫支援卡，并在「编成方案」页重新生成方案再开局，"
            "或带 --support-upgrade no 按现在的等级开局",
            exit_code=2,
        )
    if choice == "no":
        from hiro.cli.cmd_plan import make_plan
        from hiro.state.modes import MODES

        m = MODES.get(plan.get("mode") or "")
        info = plan.get("idol") or {}
        need = sup.get("sp_need") or {}
        # 玩家在方案页指定的主属性（idol.main_why=指定）、SP 卡张数沿用原方案的，只换「按现在的等级」（N278 PR 3 review）
        new, _path = make_plan(home, idol, kind, difficulty=(m.difficulty if m is not None else None) or a.get("difficulty"),
                               support_set=sup.get("set"), memory_set=(plan.get("memory") or {}).get("set"),
                               main_attr=info.get("default_main") if info.get("main_why") == "指定" else None,
                               sp_main=need.get(sup.get("main_attr")), sp_sub=need.get(sup.get("sub_attr")),
                               source=plan.get("source"), support_levels="now")  # fmt: skip
        return new, {"note": NO_UPGRADE_NOTE}
    return plan, {
        "note": _upgrade_text(items, total),
        "upgrade": ",".join(f"{i['support_card_id']}:{i['level_target']}" for i in items),
    }


def _apply_upgrade_choice(a: dict, upgrade: dict, todo: list[str]) -> None:
    """把玩家的升级选择写进开局参数：确认卡「开局前」一行加一句；选了升级时强制开局前准备（编成已写好也要），
    prepare_upgrade 由 jobs._with_prepare 传给 prepare_start --upgrade。"""
    note = upgrade.get("note")
    if not note:
        return
    if upgrade.get("upgrade"):
        a["prepare_upgrade"] = upgrade["upgrade"]
        if not a.get("prepare"):
            a["prepare"] = True
            a["prepare_note"] = None  # 原来不用准备：之前的说明（重试带回来的）不算
        if not a.get("prepare_what"):
            a["prepare_what"] = ",".join(todo)
    elif not a.get("prepare"):
        return  # 不升级、又不用准备（重排后的方案总要重写编成，到不了这里）
    # 重发带回来的升级那句已由 _normalize_upgrade_choice 清掉
    rest = [p for p in str(a.get("prepare_note") or "").split("；") if p]
    a["prepare_note"] = "；".join([note, *rest])


def _auto_formation() -> bool:
    """D4（11-26）：开局时方案没定编成号 / 没写进游戏，在同一个开局任务里自己挑空白编成位、写好再开局，不再反问玩家。
    D7（11-26 用户本人定）：缺省打开；HIRO_AUTO_FORMATION=0 关掉，回到「报 plan_no_set / plan_not_written，让玩家定编成号、先写编成」。"""
    return os.environ.get("HIRO_AUTO_FORMATION", "1").strip() != "0"


_MODE_NAME = {"hif": "H.I.F", "hajime": "「初」", "nia": "N.I.A"}


def _prepare_in_job(a: dict, home: Path, plan: dict, kind: str, todo: list[str], *, base: dict | None = None) -> bool:
    """方案没定编成号或没写进游戏时，改成在开局任务里先准备（a["prepare"]，任务由 hiro.runtime.prepare_start 包一层）。
    缺省走固定编成位 18–20（_prepare_reserved，11-29 用户本人定）；设置里关掉后才走下面原来的做法：
    - 没定编成号：最近一次读的编成位现状（读完后没写过这个模式的编成）里挑空着的最小号；没读过就进游戏先读再挑；
      读过但都满了，报 formations_full 问玩家覆盖哪一个（不替玩家覆盖已有编成）。
    - 编成号定了、没写进去：任务里先写编成（写完回读核对）。
    什么都不用做时返回 False（照旧往下核对）。"""
    from hiro.brain import formation_plan as fp

    if fp.reserved_on(home):
        return _prepare_reserved(a, home, plan, kind, todo, base=plan if base is None else base)
    label = {"support": "支援卡", "memory": "回忆"}
    base = (
        plan if base is None else base
    )  # 磁盘上的方案（没套玩家同意的号）：开局检查只存挑好的空位号，同意要等任务开始才存（#192 review）
    # 真要靠玩家同意才能写的：同意的正是方案里的号、这一样还没写进游戏、而且那个位不是空的也不是初星助手写过的
    agreed = {
        w: n
        for w, n in parse_overwrite(a.get("overwrite")).items()
        if (plan.get(w) or {}).get("set") == n
        and w in fp.unwritten(plan, kind, todo)
        and not _slot_ours_or_blank(home, kind, w, n)
    }

    def writable(w: str) -> bool:
        """这一样能直接写：玩家同意覆盖的正是方案里这个号（N65），或者空位 / 初星助手写过的。"""
        return w in agreed or _slot_ours_or_blank(home, kind, w, (plan.get(w) or {}).get("set"))

    def where(w: str) -> str:
        n = (plan.get(w) or {}).get("set")
        return f"{label[w]}编成 {n} 号" + ("（你同意覆盖，原来的卡会被换掉）" if w in agreed else "")

    missing = [w for w in todo if (plan.get(w) or {}).get("set") is None]
    steps: list[str] = []
    # 编成号已经定了、还没写进去的那几样（例如支援卡定了号、回忆没定）：只有空位或初星助手写过的位才自动写，
    # 玩家自己的编成照旧让玩家确认覆盖；检查放在保存方案之前，免得留下挑好的另一样编成号（#134 review）
    given = [w for w in fp.unwritten(plan, kind, todo) if w not in missing]
    if missing and not all(writable(w) for w in given):
        return False
    if missing:
        meta, rows = latest_formations()
        fresh = [r for r in rows if r.get("mode") == kind] if meta is not None else []
        if meta is not None and fresh and not _wrote_formation_since(meta.get("scanned_at"), kind):
            picked, unread, reused = {}, [], set()
            for w in missing:
                if not any(r.get("kind") == w for r in fresh):
                    # 这一样没读过（开局前准备只读要挑号的那几样，#157 review）：不能当成全满，任务里先读再挑
                    unread.append(w)
                    continue
                blanks = sorted(int(r["set"]) for r in fresh if r.get("kind") == w and r.get("filled") == 0)
                if not blanks and any(r.get("kind") == w and r.get("carried") for r in fresh):
                    # N345 审查：一键全收集这次没刷新的号（沿用旧读数，不知道现在空不空）可能还空着：任务里先读再挑，不报都满了
                    unread.append(w)
                    continue
                if not blanks and (ours := own_full_slots(home, kind, w, fresh)):
                    picked[w] = ours[0]  # D26：都满了，覆盖初星助手自己写过的号
                    reused.add(w)
                    continue
                if not blanks:
                    raise CliError(
                        "formations_full",
                        f"{_MODE_NAME.get(kind, kind)}的{label[w]}编成位都满了，没有空着的可以放这套编成方案",
                        f"选一个可以覆盖的编成位（不重新选卡）：hiro plan set-slots --mode {kind} --support-set <号> --memory-set <号>；"
                        "或者开局时用 --support-set / --memory-set 直接开游戏里已经编好的",
                    )
                picked[w] = blanks[0]
            for w, n in picked.items():
                plan[w] = dict(plan.get(w) or {}, set=n)
            if picked:
                fp.save_plan(home, dict(base, **{w: dict(base.get(w) or {}, set=n) for w, n in picked.items()}), kind)
                steps.append(
                    "自动写入"
                    + "、".join(
                        f"{label[w]}编成 {n} 号（{'复用助手位' if w in reused else '空位'}）" for w, n in picked.items()
                    )
                )
            if given:  # 号定了、还没写进去的那几样（含玩家同意覆盖的）也写在确认卡上（#192 review）
                steps.append("自动写入" + "、".join(where(w) for w in given))
            if unread:
                steps.append(
                    f"先读取{_MODE_NAME.get(kind, kind)}的{'、'.join(label[w] for w in unread)}编成位并选用空位写入"
                )
        else:
            steps.append(f"先读取{_MODE_NAME.get(kind, kind)}的编成位并选用空位写入")
    elif left := fp.unwritten(plan, kind, todo):
        # 编成号是沿用的：只有那个位是空的、或者是初星助手自己写过的，才自动写；玩家自己的编成照旧让玩家确认覆盖（CodeRabbit #95）
        if not all(writable(w) for w in left):
            return False
        steps.append("自动写入" + "、".join(where(w) for w in left))
    if not steps:
        return False
    if "memory" in missing or "memory" in fp.unwritten(plan, kind, todo):
        # 要写回忆：库存扫描之后又打过培育、或方案比扫描旧，就在出确认卡之前说清楚（手动写编成那条路同样的检查，CodeRabbit #95）
        from hiro.cli import paths

        _check_memory_freshness(paths.plan_path(home), home)
    a["prepare"] = True
    a["prepare_what"] = ",".join(todo)
    a["prepare_note"] = "；".join(steps) + ("，写后自动核对" if agreed else "；仅写入空位或助手位，写后自动核对")
    # 玩家点名的号（这次真要写的）照样传给任务：任务开始时方案改用这个号，确认卡和任务用同一个号（#192 CodeRabbit：
    # 点名的是空位 / 初星助手写过的号时，原来把 overwrite 删了，任务读磁盘上的旧号开局）。要不要靠同意才能写，
    # 由 prepare_start 按方案号核对；确认卡说明里「你同意覆盖」只写给 agreed 里的
    targets = {
        w: n
        for w, n in parse_overwrite(a.get("overwrite")).items()
        if (plan.get(w) or {}).get("set") == n and w in fp.unwritten(plan, kind, todo)
    }
    if targets:
        a["overwrite"] = ",".join(f"{w}={n}" for w, n in sorted(targets.items()))
    else:
        a.pop("overwrite", None)
    return True


def _prepare_reserved(a: dict, home: Path, plan: dict, kind: str, todo: list[str], *, base: dict) -> bool:
    """11-29 用户本人定的固定编成位（formation_plan.reserved_on）：要写的那几样一律写进 18–20 号，允许覆盖原来的卡，
    不再停下问、不再读一遍全部编成位；确认卡「开局前」一行写明写进几号、原来的卡会被换掉。
    方案里的号不在 18–20（以前挑的空位）又没写进游戏的，改挑 18–20；玩家在对话里点名覆盖的号（--overwrite）照用。
    都写进去了（written 记着）返回 False，照旧往下核对。"""
    from hiro.brain import formation_plan as fp

    label = {"support": "支援卡", "memory": "回忆"}
    left = fp.unwritten(plan, kind, todo)
    if not left:
        return False
    named = {
        w: n
        for w, n in parse_overwrite(a.get("overwrite")).items()
        if (plan.get(w) or {}).get("set") == n and w in left
    }
    meta, rows = latest_formations()
    fresh = (
        [r for r in rows if r.get("mode") == kind]
        if meta is not None and not _wrote_formation_since(meta.get("scanned_at"), kind)
        else []
    )
    # 还没写进游戏、玩家又没点名的那几样都按挑号顺序挑：方案里已经是 18–20 号的（新偶像出方案时沿用上一份方案的号）也重挑，
    # 不然 19、20 号空着也照写 18 号、换掉别的偶像的卡，偶像轮流开局时每局都得重写（#227 review）。自己占过的号排前面，结果稳定
    picked = {
        w: pick_reserved(home, kind, w, fresh, idol=(plan.get("idol") or {}).get("idol_card_id"))
        for w in left
        if w not in named
    }
    for w, n in picked.items():
        plan[w] = dict(plan.get(w) or {}, set=n)
    if picked:
        fp.save_plan(home, dict(base, **{w: dict(base.get(w) or {}, set=n) for w, n in picked.items()}), kind)
    if "memory" in left:
        from hiro.cli import paths

        _check_memory_freshness(paths.plan_path(home), home)

    def blank(w: str) -> bool:
        n = (plan.get(w) or {}).get("set")
        return any(r.get("kind") == w and r.get("set") == n and r.get("filled") == 0 for r in fresh)

    def where(w: str) -> str:
        n = (plan.get(w) or {}).get("set")
        if w in named:  # 玩家点名覆盖的号：照实说换掉的是这一号（#227 review：原来只说 18–20 号会被换）
            return f"{label[w]}编成 {n} 号（你同意覆盖，原来的卡会被换掉）"
        return f"{label[w]}编成 {n} 号" + ("（空位）" if blank(w) else "")

    a["prepare"] = True
    a["prepare_what"] = ",".join(todo)
    # 「原来的卡会被换掉」只在真有 18–20 号、又不是空位的那几样时写（都是空位 / 都是点名的不写这句）
    replaced = [w for w in left if w not in named and not blank(w)]
    a["prepare_note"] = (
        "写入" + "、".join(where(w) for w in left)
        + ("；18–20 号是初星助手的固定编成位，原来的卡会被换掉" if replaced else "")
        + "，写后自动核对"
    )  # fmt: skip
    if named:
        a["overwrite"] = ",".join(f"{w}={n}" for w, n in sorted(named.items()))
    else:
        a.pop("overwrite", None)
    return True


def pick_reserved(home: Path, kind: str, what: str, rows: list, *, idol: str | None = None) -> int:
    """在固定编成位 18–20 里挑一个号写 what：读数里空着的 > 初星助手写过、现在没有别的偶像方案占着的 >
    玩家自己的（允许覆盖）> 别的偶像方案占着的里最早写的；同档挑小号。rows：最近一次可信的编成位读数（可以是空的）。"""
    from hiro.brain import formation_plan as fp

    def rank(n: int) -> tuple:
        if any(r.get("kind") == what and r.get("set") == n and r.get("filled") == 0 for r in rows):
            return (0, "", n)
        held = fp.holders(home, kind, what, n, skip=idol)
        if held:
            return (3, held[-1], n)
        return (1 if slot_written_by_us(home, kind, what, n) else 2, "", n)

    return min(fp.RESERVED_SETS, key=rank)


def own_full_slots(home: Path, kind: str, what: str, rows: list) -> list[int]:
    """编成位读数 rows 里这个模式的 what 编成号中初星助手写过的那几号（从小到大）。
    D26（11-26 用户本人定）：编成位都满了时直接覆盖这些号，不再停下来问；玩家自己配的照旧不动。"""
    nums = sorted({int(r["set"]) for r in rows if r.get("kind") == what and r.get("mode", kind) == kind})
    return [n for n in nums if slot_written_by_us(home, kind, what, n)]


def slot_written_by_us(home: Path, kind: str, what: str, n) -> bool:
    """这个模式的 what n 号编成位是初星助手写过的（formation-slots.json 记过，或哪份方案的 written 记着这个号）。"""
    from hiro.brain import formation_plan as fp
    from hiro.cli import paths

    if n is None:
        return False
    if int(n) in fp.recorded_slots(home, kind, what):
        return True
    files = list((home / "plans" / kind).glob("*.json")) if (home / "plans" / kind).is_dir() else []
    for f in [*files, paths.plan_path(home)]:
        w = ((fp.load(f) or {}).get("written") or {}).get(kind) or {}
        if what in (w.get("what") or ()) and w.get(f"{what}_set") == n:
            return True
    return False


def latest_formations() -> tuple[dict | None, list[dict]]:
    """最近一次的编成位读数，给「哪个号空着、能不能直接写」这类判断用：分级刷新时沿用上次读数的行（carried，N345）
    filled 改成 None（不知道现在空不空：这几天玩家可能自己配了卡），只有这次真读到的行才算数。"""
    from hiro.cli.store import open_store

    meta, rows = open_store().latest("formations")
    return meta, [{**r, "filled": None} if r.get("carried") else r for r in rows]


def _slot_ours_or_blank(home: Path, kind: str, what: str, n) -> bool:
    """这个模式的 what（support / memory）n 号编成位能不能直接写：初星助手写过（哪份方案的 written 记着这个号），
    或者最近一次读的编成位现状（读完没再写过）里它是空的。"""

    if n is None:
        return False
    if slot_written_by_us(home, kind, what, n):
        return True
    meta, rows = latest_formations()
    if meta is None or _wrote_formation_since(meta.get("scanned_at"), kind):
        return False
    return any(
        r.get("mode") == kind and r.get("kind") == what and r.get("set") == n and r.get("filled") == 0 for r in rows
    )


def _check_plan_file(path: Path, idol: str, kind: str, given: dict) -> None:
    """只看一个方案文件（HIRO_FORMATION_PLAN 指定的，或没给偶像时的当前方案）：有没有、偶像对不对。"""
    hint = (
        f"先给这位偶像出编成方案：hiro plan formation --idol {idol or '<偶像卡编号>'} --mode {kind}；"
        f"再写进游戏：hiro run start write-formation --scenario {kind}；然后再开局。"
        "也可以用 --support-set / --memory-set 指定游戏里已经编好的编成号"
    )
    if not path.is_file():
        raise CliError("no_plan", "还没有开局编成方案，不知道这局用哪套支援卡和回忆", hint)
    try:
        plan = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        # 文件在、但读不出来：不算「没方案」（no_plan 会被当成该生成一份新的，把它覆盖掉，#270 复审）
        raise CliError("plan_unreadable", "开局编成方案读不出来", f"文件是 {path}，重新生成会覆盖它。{hint}") from None
    want = (plan.get("idol") or {}).get("idol_card_id")
    if idol and want and idol != want:
        name = (plan.get("idol") or {}).get("name") or want
        raise CliError("plan_other_idol", f"现在的编成方案是给「{name}」出的，这局是 {idol}", hint)
    _check_plan_sets(plan, [w for w in ("support", "memory") if not given[w]], idol, kind)


def _check_plan_sets(plan: dict, what, idol: str = "", kind: str = "", lead: str = "") -> None:
    """方案里要用的编成号（支援卡 / 回忆）没定时，在出待确认之前就说清楚（11-26 Mac：方案没带编成号，
    确认开局后才报「new 开局要编成号」）。"""
    from hiro.cli.registry import CliError

    missing = [w for w in what if (plan.get(w) or {}).get("set") is None]
    if not missing:
        return
    names = "、".join({"support": "支援卡", "memory": "回忆"}[w] for w in missing)
    raise CliError(
        "plan_no_set",
        f"{lead}编成方案还没定{names}存进游戏里的哪个编成位，开局时不知道选哪一套",
        f"给方案定编成号（不重新选卡）：hiro plan set-slots --mode {kind or '<模式>'} --support-set <号> --memory-set <号>"
        "（哪些编成位空着用 hiro info formations 看，没读过就先 hiro run start scan-formations）；"
        "或者开局时直接加 --support-set / --memory-set",
    )


def _plan_file_used(a: dict) -> Path | None:
    """这个任务要读的开局编成方案文件；任务不读方案（不是开局 / 写编成，或两样编成号都指定了）时返回 None。"""
    from hiro.cli import paths
    from hiro.cli.home import hiro_home

    if a["kind"] == "write-formation":
        return paths.plan_path(hiro_home())
    if a["kind"] not in FORMATION_KINDS or (a.get("command") or "new") != "new":
        return None
    if a["kind"] == "hif" and (a.get("mode") or "qualify") == "main":
        return None
    if (a.get("support_set") or os.environ.get("HIRO_SUPPORT_SET")) and (
        a.get("memory_set") or os.environ.get("HIRO_MEMORY_SET")
    ):
        return None
    env_plan = os.environ.get("HIRO_FORMATION_PLAN")
    if env_plan == "off":
        return None
    return Path(env_plan) if env_plan else paths.plan_path(hiro_home())


def plan_snapshot(a: dict) -> dict | None:
    """出待确认时固定一份编成方案：内容哈希（confirm 时核对）+ 摘要（确认卡按它画）。
    确认卡原来每分钟读一次 `plan show`、执行时任务又读方案文件，期间方案被重新出过就会卡上和实际写的不一致（PR #79 CodeRabbit）。
    方案文件不存在时也算一份快照（哈希为空）：确认时它出现了或没了都能察觉。"""
    import hashlib

    from hiro.cli.cmd_plan import summarize, with_current_levels

    path = _plan_file_used(a)
    if path is None:
        return None
    try:
        raw = path.read_bytes()
    except OSError:
        return {"digest": "", "label": "编成方案", "plan": None}
    try:
        plan = json.loads(raw.decode("utf-8"))
    except ValueError:
        plan = None
    if isinstance(plan, dict) and a.get("overwrite"):
        from hiro.brain import formation_plan as fp

        # 卡上按玩家同意的号画（方案文件等任务开始才改，哈希照旧按磁盘上的算，确认时对得上）
        plan, _ = fp.apply_consent(plan, a.get("kind") or "", parse_overwrite(a["overwrite"]))
    return {
        "digest": hashlib.sha256(raw).hexdigest(),
        "label": "编成方案",
        # 卡上要升级的支援卡按信息库的等级算（N339，和开局检查一致；只影响卡上画的，哈希照旧按磁盘上的算）
        "plan": summarize(with_current_levels(plan)) if isinstance(plan, dict) else None,
    }


EXAM_KINDS = ("hif", "hajime", "nia", "tower", "tops")  # 有考试、出牌靠算法的任务


def run_access(a: dict) -> str:
    """操作类别（11-25 review：权限档参考 dsh）：read 只看画面；daily 领日常（用户说不用确认）；
    blank 写空白编成位（用户说不用确认）；write 改游戏（コミュ、竞赛编队）；overwrite 会覆盖已有编成；all 用掉培育次数 / 资源（开局、续打、初星課題）。"""
    kind = a["kind"]
    if a.get("command") == "resume" or kind in EXAM_KINDS or kind == "main-task":
        return "all"
    if kind == "check-settings" and a.get("fix"):
        return "write"  # 改游戏里的设置开关（D3）
    if kind.startswith("scan-") or kind in ("check-settings", "selftest", "collect-all"):
        return "read"
    if kind == "daily":
        return "daily"
    if kind in ("write-formation", "contest-unit") and a.get("dry_run"):
        return "read"
    if kind == "write-formation":
        return "blank" if _formation_slots_blank(a) else "overwrite"
    return "write"


def _formation_slots_blank(a: dict) -> bool:
    """要写的编成位（方案里的支援卡 / 回忆编成号）在最近一次读的编成位现状里都是空的。读不到、读的是别的模式都按不空算。"""
    from hiro.cli import paths
    from hiro.cli.home import hiro_home

    try:
        plan = json.loads(paths.plan_path(hiro_home()).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False
    mode = a.get("scenario") or DEFAULT_FAMILY
    what = [w.strip() for w in (a.get("what") or "support,memory").split(",") if w.strip()]
    want = {(w, (plan.get(w) or {}).get("set")) for w in what}
    if any(n is None for _, n in want):
        return False
    meta, rows = latest_formations()
    if meta is None or _wrote_formation_since(meta.get("scanned_at"), mode):
        return False  # 读完以后写过编成：读到的「空」已经不准（CodeRabbit #79）
    filled = {(r.get("kind"), r.get("set")): r.get("filled") for r in rows if r.get("mode") == mode}
    return all(filled.get(k) == 0 for k in want)


def _wrote_formation_since(scanned_at: str | None, mode: str) -> bool:
    """编成位现状读完之后，有没有开过写这个模式编成的任务（对照不算；没跑完的也算，可能写了一半）。"""
    from hiro.cli.home import hiro_home
    from hiro.cli.jobs import jobs_dir

    try:
        t0 = time.mktime(time.strptime(scanned_at or "", "%Y-%m-%d %H:%M:%S"))
    except ValueError:
        return True
    for f in jobs_dir(hiro_home()).glob("*/job.json"):
        try:
            j = json.loads(f.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        p = j.get("params") or {}
        # 写编成任务（对照不算），和带 prepare 的开局任务（任务里先写编成，CodeRabbit #95）都算
        # 没有 scenario 的是缺省改「初」之前的旧任务（当时缺省写 H.I.F）：认不出模式就保守地算每个模式都写过（#360 CodeRabbit）
        writes = j.get("kind") == "write-formation" and not p.get("dry_run") and p.get("scenario") in (None, mode)
        writes = writes or (bool(p.get("prepare")) and j.get("kind") == mode)
        if not writes:
            continue
        started = float(j.get("started_at") or 0)
        # 开始得比读早、但读的时候还没结束的也算（N345 审查：开局任务先在任务里读编成位、再写进挑中的空位）；
        # 没记结束时间的（还在跑、或崩了没写）按开始后 WRITE_JOB_MAX_S 内都可能在写
        ended = j.get("ended_at")
        if started >= t0 or float(ended if ended is not None else started + WRITE_JOB_MAX_S) >= t0:
            return True
    return False


WRITE_JOB_MAX_S = 6 * 3600


def _summary(a: dict, *, check_exam: bool = True) -> str:
    kind = KINDS.get(a["kind"])
    text = kind.summary(_params(a)) if kind else f"开始任务 {a['kind']}"
    if check_exam and a["kind"] in EXAM_KINDS and (warning := start_exam_warning(a["kind"])):
        text += f"\n⚠ {warning}"
    return text


def start_exam_warning(kind: str, *, on_check: Callable[[], None] | None = None) -> str:
    # TOPS 由 TopsExamAdvisor 直接调用 Rust 搜索，不走 gkbench / UINet。
    if kind == "tops":
        if _tops_search_available():
            return ""
        return "TOPS 搜索引擎未加载（gakumas_exam_rs），考试将使用规则出牌。"
    return exam_algo_warning(exam_algo_problem(on_check=on_check) if on_check else exam_algo_problem())


def _tops_search_available() -> bool:
    try:
        import hiro.sim  # noqa: F401

        import gakumas_exam_rs as rs  # pyright: ignore[reportMissingImports]
        from gakumas_exam import native  # pyright: ignore[reportMissingImports]
    except (ImportError, OSError, RuntimeError):
        return False
    return native.available() and callable(getattr(rs, "search", None))


def exam_algo_warning(why: str | None) -> str:
    return f"考试出牌只能用规则打，分数会明显低：出牌算法没加载上（{why}）" if why else ""


def exam_algo_problem(*, on_check: Callable[[], None] | None = None) -> str | None:
    """检查任务环境能否加载出牌算法。已有相同环境下的成功记录时，不再启动检查进程。"""
    import subprocess

    from hiro.bench_bridge import DEFAULT_ALGO, algo_spec, preflight
    from hiro.cli import paths, play_prefs
    from hiro.cli.home import hiro_home
    from hiro.cli.jobs import REPO

    home = hiro_home()
    use_uinet, keep_running = play_prefs.uinet_settings(home)
    if not use_uinet and algo_spec().partition(":")[0] == DEFAULT_ALGO:
        return None
    env = paths.apply_defaults(os.environ.copy(), home)
    src = str(REPO / "src")
    env["PYTHONPATH"] = src + (os.pathsep + env["PYTHONPATH"] if env.get("PYTHONPATH") else "")
    env["PYTHONUTF8"] = "1"
    ready = home / "work" / "exam-algo-ready.json"
    if preflight.is_ready(ready):
        return None
    deadline = time.monotonic() + 60
    if keep_running:
        from hiro.bench_bridge import resident

        if resident.ready() is not None:
            preflight.remember_success(ready)
            return None
        if on_check is not None:
            on_check()
        if resident.ready(wait=True) is not None:
            preflight.remember_success(ready)
            return None
    elif on_check is not None:
        on_check()
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        return "检查没跑完：TimeoutExpired"
    try:
        r = subprocess.run(
            [sys.executable, "-m", "hiro.bench_bridge", "check"],
            env=env, capture_output=True, text=True, timeout=remaining, stdin=subprocess.DEVNULL,
            # 子进程是 PYTHONUTF8=1，输出是 UTF-8；不指定的话 Windows 中文系统按 GBK 解，读输出出错、stdout 变 None（rc.3 实机）
            encoding="utf-8", errors="replace",
        )  # fmt: skip
    except (OSError, subprocess.TimeoutExpired) as e:
        return f"检查没跑完：{type(e).__name__}"
    if r.returncode != 0:
        return _first_reason((r.stdout or "") + (r.stderr or ""))
    preflight.remember_success(ready)
    return None


def _first_reason(out: str) -> str:
    """bench_bridge check 的输出里挑写给人看的那句（「缺 Python 模块 …」/「下载失败 …」），没有就第一行。"""
    lines = [x.strip() for x in out.splitlines() if x.strip()]
    pick = next((x for x in lines if x.startswith(("缺 ", "下载失败", "模型校验"))), lines[0] if lines else "原因不明")
    return pick[:160]


@command(
    "run start",
    Risk.ACT,
    "开一个任务（同一时间只能一个）：hif H.I.F 培育、hajime「初」培育、nia N.I.A 培育、tower 偶像之路、tops 等级考试（实验）、daily 日常、main-task 初星課題（关完成弹窗、读 NEXT）、story 看初星コミュ（逐话再生并跳过）、contest-unit 竞赛编队（おまかせ重排、读总合力）、scan-supports / scan-memories 扫描、selftest 自检。"
    "会动游戏，第一次返回待确认，用户同意后才开始。",
    args=(
        Arg("kind", "任务种类", choices=tuple(KINDS)),
        Arg(
            "--full",
            "scan-memories / collect-all：回忆全量读取（建立基线），不使用已知记录提前停止；collect-all 缺省增量补扫、7 天没全读的片全读",
            type="bool",
        ),
        Arg(
            "--command",
            "hif / hajime / nia：new 新开 / resume 接着打游戏里进行中的培育（上一个任务停了、出错了也用它续；别新开，会碰「破棄」）",
            choices=("new", "resume"),
        ),
        Arg("--mode", "hif：qualify 选拔 / main 本战", choices=("qualify", "main")),
        Arg("--idol", "hif / hajime / nia：偶像卡编号（如 i_card-skin-shro-3-007）；tower：路线的偶像名（如 篠澤広）"),
        Arg("--main-attr", "hif / hajime / nia：主属性（不给按编成方案）", choices=("Vo", "Da", "Vi")),
        Arg("--support-set", "hif / hajime / nia：用游戏里第几号支援卡编成（不给按编成方案）", type="int"),
        Arg("--memory-set", "hif / hajime / nia：用第几号回忆编成", type="int"),
        Arg(
            "--difficulty",
            "hajime：regular / pro / master / legend；nia：pro / master",
            choices=("regular", "pro", "master", "legend"),
        ),
        Arg(
            "--farm",
            "hajime：刷回忆（メモリー転写）。bad =「初」BAD 育成、目标评价 B（实验，缺省不刷；见 hiro/brain/farm.py）。"
            "租借回忆程序不会选：你在游戏里开好局后用 --command resume 接手",
            choices=("bad",),
        ),
        Arg("--farm-target", "hajime：刷回忆的转写目标技能卡 id，逗号分隔（缺省用回忆编成带的卡）"),
        Arg(
            "--exam-search",
            "hajime / nia / hif：哪几场考试用搜索出牌（更准、每步约 5 秒，H.I.F 本战约 15 秒），其余用快速出牌；逗号分隔，none = 都快速。"
            "hajime：mid1 final lesson（缺省全搜）；nia：mid1 mid2 final（缺省都不搜）；hif：q1 q2 q3（选拔，缺省不搜）r1 r2（本战，缺省都搜）",
        ),
        Arg(
            "--boost",
            "hif / hajime / nia：开局用不用双倍券（開始確認页「獲得量上昇アイテム」两项：ノート数 / 支援強化Pt）；"
            "on 都勾、off 都不勾，不给 = off（缺省不用券，取消画面上的勾）",
            choices=("on", "off"),
        ),
        Arg(
            "--event",
            "hif / hajime / nia：「イベントモード」开关（H.I.F 在 H.I.F 页，初 / N.I.A 在剧本页），只在 new 时用。"
            "on = 活动模式开局（H.I.F 活动模式本战只能用活动模式打出的选拔回忆）、off = 普通模式；"
            "不给 = 保持游戏现状。要开但这一期没有开关、切不过去时停下不开局",
            choices=("on", "off"),
        ),
        Arg(
            "--then-main",
            "hif 选拔（--mode qualify）：正常打完后服务接着开一个本战任务（回忆用刚打出的那份，从结算停下的本战开始页开；选拔没过就不开）",
            type="bool",
        ),
        Arg(
            "--final-rank",
            "hajime：期末要到第几名（如 1），没到就用再挑戦（免费 / チケット，不花ジュエル）",
            type="int",
        ),
        Arg(
            "--items",
            "daily：只领这几项（逗号分隔：activity_funds、presents、assignment、contest、shop、coin_gacha、mission_reward、club_reward）",
        ),
        Arg(
            "--contest-pick",
            "daily：竞赛挑哪个对手（lowest 综合力最低 / 1 / 2 / 3 由上到下第几个）",
            choices=("lowest", "1", "2", "3"),
        ),
        Arg(
            "--shop",
            "daily：商店每日兑换所买什么（off 不买，缺省 / recommended 推荐商品 / all 能买的都买），只用金币",
            choices=("recommended", "all", "off"),
        ),
        Arg(
            "--shop-items",
            "daily：商店另外要买的商品名，逗号分隔（名字包含就算，中文日文都行，如 仓本千奈的碎片 / 倉本千奈のピース）",
        ),
        Arg(
            "--shop-ap",
            "daily：体力（AP）商店买哪几样，逗号分隔：pt 支援强化点数获取提升 / note 笔记获取数提升 / retry 再挑战券 / regen 回忆再生成券（每样一天 2 次、一次 10 体力；缺省不买）",
        ),
        Arg(
            "--shop-refresh",
            "daily：买完以后用每日 1 次的免费刷新再买一轮（on / off，缺省 off）。只在右上角读到「リスト更新:1回無料」时点；"
            "点了出确认框一律点空白关掉、不刷新（不花钻石）",
            choices=("on", "off"),
        ),
        Arg(
            "--coin-gacha",
            "daily：硬币扭蛋（off 不抽，缺省 / auto 抽 1 次 / friend:1,sense:2，池：friend sense logic anomaly）",
        ),
        Arg("--max-runs", "tops：最多挑战局数（1 至 10，默认 1）", type="int"),
        Arg("--tops-route", "tops：指定考试路线，默认自动识别，续打沿用原路线", choices=tuple(ROUTES)),
        Arg("--tops-takeover", "tops：从当前奖励、选课、商店或突破页接管", type="bool"),
        Arg("--tops-retry", "tops：允许免费重试和使用再挑战券，默认关闭", type="bool"),
        Arg("--layers", "tower：打几层", type="int"),
        Arg("--chapter", "story：初星コミュ第几章（缺省 1）", type="int"),
        Arg("--until", "story：看到第几话为止（缺省看完所有解锁的新话）", type="int"),
        Arg("--seconds", "selftest：跑几秒", type="int"),
        Arg("--no-llm", "决策只用规则和算法，不调用模型", type="bool"),
        Arg(
            "--scenario",
            "write-formation：写哪个模式的编成（缺省 hajime 初）；scan-formations：读哪个模式的编成位，"
            "缺省 open = 一次读完所有已开放的模式（初 / N.I.A / H.I.F，没开放的跳过）。玩家没点名模式时不要传",
            choices=("hif", "hajime", "nia", "open"),
        ),
        Arg("--what", "write-formation：写哪些（support / memory，逗号分隔，缺省都写）"),
        Arg(
            "--name",
            "write-formation：顺便把游戏里的编成名改成这个（英文、数字、空格，≤14 字；缺省自动起名，off = 不改名）",
        ),
        Arg("--only", "collect-all：只做这几步（account,idols,supports,memories,formations，逗号分隔；缺省全做）"),
        Arg("--dry-run", "write-formation：只看差在哪几格，不改；contest-unit：只读总合力，不重排", type="bool"),
        Arg("--fix", "check-settings：快进 / 跳过演出那几项不对的顺手改好（会改游戏设置）", type="bool"),
        Arg(
            "--plugins",
            "这一局换用的插件（覆盖 HIRO_HOME/strategy.json）：决策点=插件 id，逗号分隔，如 produce.ACTION_SELECT=uinet,produce.hif.SELECT_CARD=p1,exam.hif=gakumas_engine,options.gakumas_engine.budget_ms=1500,idols.shro.exam=gnrpa；查已装插件用 hiro plugins list",
        ),
        Arg("--sources", "这一局用的数据来源插件 id，逗号分隔（覆盖 strategy.json 的 sources）"),
        Arg(
            "--prepare",
            "开局前先在同一个任务里挑空白编成位、把编成方案写进去（开局检查按需自动加上，不用手填）",
            type="bool",
        ),
        Arg("--prepare-note", "开局前准备做什么（开局检查填，给确认卡看）"),
        Arg("--prepare-what", "开局前准备哪几样（support / memory，逗号分隔；开局检查按没指定编成号的填）"),
        Arg(
            "--prepare-upgrade",
            "开局前先升级哪几张支援卡（卡:目标等级，逗号分隔；玩家选了升级时开局检查填，不用手填）",
            agent=False,
        ),
        Arg(
            "--support-upgrade",
            "开局检查报 support_upgrade_ask（发现了更好的支援卡，问要不要升级）后，玩家的选择：yes 开局前先升级这些卡，"
            "no 不升级、按现在的等级重排编成方案。只有玩家亲口说了「升级 / 不升级」才填，不要替玩家选；不能和 --support-set 一起用；"
            "问卡 data.upgrade_supported 是 false（这台设备还不能自动升级）时不能填 yes",
            choices=("yes", "no"),
        ),
        Arg(
            "--overwrite",
            "玩家亲口同意覆盖的编成位，格式 memory=13 或 support=18,memory=13：开局前把编成方案写进这个号，里面原来的卡会被换掉"
            "（确认卡上写明，玩家点确认才写）。只有玩家在对话里说了具体号码（「回忆 13 号可以覆盖」）才填；"
            "不要自己挑号，也不要和 --support-set / --memory-set（那是直接用游戏里现成的编成）给同一样",
        ),
    ),
    confirm_summary=_summary,
    precheck=_precheck,
    access=run_access,
    snapshot=plan_snapshot,
)
def _start(a: dict) -> dict:
    # 对局用哪个模型：跟着发起开局的这个进程的环境（桌面程序按模型设置传；终端里就是自己 shell 的 HIRO_LLM）
    llm_env = {k: os.environ[k] for k in LLM_VARS if os.environ.get(k)}
    params = _params(a)
    env_locale = (os.environ.get("HIRO_DMM_LOCALE") or "").strip()
    if "dmm_locale" not in params and env_locale:
        from hiro.devices.dmm_locale import resolve_dmm_locale

        try:
            params["dmm_locale"] = resolve_dmm_locale(env_locale)
        except ValueError as e:
            raise CliError("bad_locale", str(e), "HIRO_DMM_LOCALE 仅支持 ja 或 zh-CN", exit_code=2) from e
    return client.data("start", {"kind": a["kind"], "params": params, "llm_env": llm_env})


@command(
    "game close",
    Risk.READ,
    "关游戏（DMM 关 gakumas.exe；MuMu / 雷电关游戏应用）。--what emulator 连模拟器 / DMM Game Player 一起关。"
    "初星助手的「跑完关游戏」开着时，任务结束后自动调用。培育进度在服务器上，关了不丢。",
    args=(Arg("--what", "game 只关游戏（缺省）/ emulator 连模拟器一起关", choices=("game", "emulator")),),
    agent=False,
)
def _game_close(a: dict) -> dict:
    from hiro.runtime import close_game

    # 停止中（stopping）的任务还没退出，也不关（CodeRabbit #197：停了马上关会把还在收尾的任务的游戏关掉）
    if (cur := client.data("status").get("current")) and cur.get("state") in (*LIVE, "stopping"):
        raise CliError("busy", "有任务在跑，不关游戏", "等任务结束")
    what = a.get("what") or "game"
    if not close_game.commands(close_game.device_kind(), what):
        # Mac（PlayCover）等后端没有关游戏的办法：说清楚，不再让界面以为是没有管理员权限（#123 review）
        raise CliError("unsupported", "这个平台不能自动关游戏", "PlayCover 等请手动关；DMM / MuMu / 雷电可以")
    return {"closed": close_game.close(what, why="跑完关游戏（初星助手）")}


SCREEN_KEEP = 3  # game screen 存的图只留最近几张


@command("run tops-routes", Risk.READ, "读取具备完整考试配置的 TOPS 路线", agent=False)
def _tops_routes(a: dict) -> dict:
    return {"routes": configured()}


@command("game preview", Risk.READ, "连接 scrcpy 实时预览（桌面内部接口）", agent=False)
def _game_preview(a: dict) -> dict:
    from hiro.devices.scrcpy_session import is_scrcpy_device

    if not is_scrcpy_device():
        return {"enabled": False}
    status = client.data("status")
    info = client._info()
    assert info is not None
    return {"enabled": True, "port": info["port"], "token": info["token"], "manual": status["preview_manual"]}


@command(
    "game screen",
    Risk.READ,
    "截一张游戏现在的画面（只读，不点）：存到 HIRO_HOME/work/screen/，返回 path、width、height。"
    "游戏运行现状页没任务时用；有任务在跑时不截（设备归任务用，任务自己会发实时画面）。",
    agent=False,
)
def _game_screen(a: dict) -> dict:
    from hiro.cli.home import ensure_home
    from hiro.devices import open_device

    import cv2

    dev = open_device()
    readonly_parallel = hasattr(dev, "preview_screenshot")
    if (
        not readonly_parallel
        and (cur := client.data("status").get("current"))
        and cur.get("state") in (*LIVE, "stopping")
    ):
        raise CliError("busy", "有任务在跑，画面由任务发", "看游戏运行现状页上任务的实时画面")

    try:
        if readonly_parallel:
            # GakuAutoTools 只读预览：可与自动任务并行、不激活窗口、保持最小化、不抢占输入锁
            img, _meta = dev.preview_screenshot()  # pyright: ignore[reportAttributeAccessIssue]
        else:
            if hasattr(dev, "restore_minimized"):  # DMM：只看一眼，不还原玩家最小化的窗口
                dev.restore_minimized = False  # pyright: ignore[reportAttributeAccessIssue]
            dev.connect()
            try:
                img = dev.screenshot()
            finally:
                dev.close()
    except Exception as e:  # noqa: BLE001  连不上的原因原样给界面（画面框里写）
        raise CliError("unavailable", f"连不上游戏：{e}", "确认游戏开着、窗口没最小化") from e
    d = ensure_home() / "work" / "screen"
    d.mkdir(parents=True, exist_ok=True)
    path = d / f"screen-{int(time.time() * 1000):013d}.jpg"
    ok, buf = cv2.imencode(".jpg", img, [cv2.IMWRITE_JPEG_QUALITY, 85])
    if not ok:
        raise CliError("encode", "画面存不下来", "")
    path.write_bytes(buf.tobytes())
    for old in sorted(d.glob("screen-*.jpg"))[:-SCREEN_KEEP]:
        old.unlink(missing_ok=True)
    h, w = img.shape[:2]
    return {"path": str(path), "width": w, "height": h}


@command(
    "service stop",
    Risk.READ,
    "关掉 hiro 后台服务（正在跑的任务会先停下，培育不放弃，之后可以 resume）。初星助手关窗口时调用。",
    agent=False,
)
def _service_stop(a: dict) -> dict:
    client.shutdown()
    return {"stopped": True}


@command(
    "run status",
    Risk.READ,
    "查看当前任务和最近 10 个任务。paused / takeover 表示已请求；pause_ready 为 true 时才已停稳。"
    "培育任务带 game（属于哪一局）、segments（这一局按顺序的任务编号：停了再续打会拆成几个任务）、segment（第几段）。",
)
def _status(a: dict) -> dict:
    return client.data("status")


@command(
    "run events",
    Risk.READ,
    "读一个任务的事件（每一步的日志和结果）。--since 从第几条开始；--follow 一直跟到任务结束（每条事件一行 JSON）。",
    args=(
        Arg("--job", "任务编号（缺省：当前任务）"),
        Arg("--since", "从第几条事件开始", type="int", default=0),
        Arg("--follow", "一直跟到任务结束", type="bool", agent=False),
    ),
)
def _events(a: dict) -> dict:
    body = {"job": a["job"], "since": a["since"]}
    if not a["follow"]:
        return client.data("events", body)
    since, out = a["since"], None
    while True:
        out = client.data("events", {**body, "since": since})
        for ev in out["events"]:
            sys.stdout.write(json.dumps({"event": ev}, ensure_ascii=False) + "\n")
            since = ev["seq"] + 1
        sys.stdout.flush()
        body["job"] = out["job"]
        if out["state"] not in LIVE + ("stopping",):
            return {"job": out["job"], "state": out["state"], "next": since}
        time.sleep(_TERMINAL_WAIT)


def _control(action: str, help_: str):
    @command(f"run {action}", Risk.READ, help_, args=(Arg("--job", "任务编号（缺省：当前任务）"),))
    def _f(a: dict) -> dict:
        return client.data(action, {"job": a["job"]})

    return _f


_control("pause", "暂停当前任务：主循环停在下一个检查点，不再点击。")
_control("takeover", "请求手动接管：等 pause_ready 为 true 后再操作游戏；之后用 hiro run resume。")
_control(
    "resume",
    "继续暂停 / 接手中的任务：从当前画面重新判断在哪一页，接着自动打。任务已经停了 / 出错了要接着打：用 run start <种类> --command resume 开续打任务（H.I.F 本战再加 --mode main）。",
)
_control("stop", "停止当前任务（不会放弃培育：游戏停在原地，之后用 run start <种类> --command resume 续跑）。")


@command(
    "run report",
    Risk.READ,
    "一局的成绩摘要：步数、决策来源（规则 / 算法 / LLM / 兜底）、LLM 次数、故障恢复次数、每场考试分数。",
    args=(Arg("--job", "任务编号", required=True),),
)
def _report(a: dict) -> dict:
    from hiro.cli import report

    return report.summarize(report.trace_base(report.check_job(a["job"])))


@command(
    "run review",
    Risk.READ,
    "生成一局的复盘页（逐回合出牌、候选、状态曲线，带截图），返回本机文件路径。只给有考试的对局。",
    args=(Arg("--job", "任务编号", required=True),),
)
def _review(a: dict) -> dict:
    from hiro.cli import report

    jid = report.check_job(a["job"])
    base = report.trace_base(jid)  # 续打任务：复盘整局
    if not report.segments(report.traces_dir(), base):
        raise CliError("no_trace", f"任务 {jid} 没有对局记录", "只有对局才有复盘页")
    html = report.build_review_html(base, report.traces_dir())
    from hiro.cli.home import ensure_home

    out = ensure_home() / "jobs" / jid / "review.html"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(html, encoding="utf-8")
    return {"job": jid, "path": str(out), "url": f"review/{jid}.html"}
