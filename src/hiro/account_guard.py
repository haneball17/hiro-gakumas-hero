"""开局前核一次游戏账号（N218，用户 12-04：账号隔离要自动——每个账号扫描到的信息自动存在它名下）。

信息库本来按プロデューサーID 分账号存（hiro.cli.store：snapshots.account，查询只看当前账号），但「当前账号」只在扫首页数值时更新。
游戏里换了账号（数据连携）没重扫的话，新任务、续打判断（N205）、锁卡记录（N197）、开局编成方案都按旧账号算。

对局任务（hif / hajime / nia / tower）的命令外面包这一层：
1. 读首页数值 + プロフィール的プロデューサーID（hiro.daily.account_scan.run，约 5–10 秒），按「读首页数值」任务的入库方式存一份；
2. 和信息库当前账号一样（或还没记过账号）：接着跑原来的命令；
3. 换了账号：信息库切到新账号（之后的扫描记在它名下、查询只看它的），本任务停下（退出码 EXIT_SWITCHED）写明——
   续打要接的上一局、开局编成方案都是按旧账号定的，重新开局才对；新账号还没扫过的库存提示先扫。
读不出 ID（弹窗挡住等）不拦，照常开、记一句警告。开关 HIRO_ACCOUNT_CHECK（缺省开，=0 关）。
扫描任务（偶像卡 / 支援卡 / 回忆 / 编成）用 --continue：换了账号就切过去接着扫，结果记在新账号名下（不用停）。

    python -m hiro.account_guard [--continue] -- <开局命令…>
"""

from __future__ import annotations

import contextlib
import logging
import os
import sys

logger = logging.getLogger(__name__)

SWITCH = "HIRO_ACCOUNT_CHECK"
EXIT_SWITCHED = 8


def enabled() -> bool:
    return os.environ.get(SWITCH, "1").strip().lower() not in ("0", "false", "off", "no")


def _read_account() -> dict:
    """读首页数值 + プロデューサーID；失败返回 {}。"""
    from hiro.daily import Popup, make_runtime
    from hiro.daily.account_scan import run
    from hiro.devices import open_device

    dev = open_device()
    dev.connect()
    return run(make_runtime(dev, popup=Popup())) or {}


_CONFUSABLE = str.maketrans("OISB", "0158")  # 0/O、1/I、5/S、8/B 这类 OCR 常混的对，统一成数字再比


def _similar(a: str, b: str) -> bool:
    """两个プロデューサーID 像不像同一个：只差 1 个字符（替换 / 多一个 / 少一个），或差异只在易混淆对上（OCR 误读，不是换号）。"""
    a, b = a.upper(), b.upper()
    if a == b or a.translate(_CONFUSABLE) == b.translate(_CONFUSABLE):
        return True
    if abs(len(a) - len(b)) > 1:
        return False
    if len(a) == len(b):
        return sum(x != y for x, y in zip(a, b, strict=True)) == 1
    short, long_ = sorted((a, b), key=len)
    return any(long_[:i] + long_[i + 1 :] == short for i in range(len(long_)))


FINALS_LOOKS = 3  # 看本战开局页最多几帧（隔 FINALS_LOOK_S 秒）：选拔结算刚点完时开始页可能还在淡入
FINALS_LOOK_S = 1.0


def _is_hif_main(argv: list[str]) -> bool:
    """开局命令是 H.I.F 本战新开一局（run_hif new --mode main）。"""
    if "hiro.run_hif" not in argv or "new" not in argv or "--mode" not in argv:
        return False
    return argv[argv.index("--mode") + 1 :][:1] == ["main"]


def _finals_page_open() -> bool:
    """游戏停在本战开局走到一半的页（开始确认页 / 第 1 步，opening.on_finals_page）。看不了（设备没连上等）当不是。"""
    import time

    from hiro.daily import Popup, make_runtime
    from hiro.devices import open_device
    from hiro.runtime.opening import on_finals_page

    dev = None
    try:
        dev = open_device()
        dev.connect()
        rt = make_runtime(dev, popup=Popup())
        for i in range(FINALS_LOOKS):
            if on_finals_page(rt.screen.shot()):
                return True
            if i + 1 < FINALS_LOOKS:
                time.sleep(FINALS_LOOK_S)
    except Exception as e:  # noqa: BLE001  看不了就照常读账号
        logger.info("开局前看本战开局页没看成（%s），照常读账号", e)  # 不算降级
    finally:
        if dev is not None:
            with contextlib.suppress(Exception):  # 只是收尾
                dev.close()
    return False


def _exec(argv: list[str]) -> int:
    from hiro.runtime.prepare_start import _exec as exec_

    return exec_(argv)


def _stop(why: str, code: int) -> int:
    from hiro import outcome

    outcome.stop(why)
    return code


def _try_read() -> dict:
    """读账号；读不出来返回 {}（不拦开局）。ResumeBlocked 照常往外抛。"""
    from hiro.loop.errors import ResumeBlocked

    try:
        return _read_account()
    except ResumeBlocked:
        raise
    except Exception as e:  # noqa: BLE001  读不出来不拦开局
        logger.warning("开局前没读出游戏账号（%s），照常开局", e)  # 不算降级：返回空，main 里记「账号核对没做成」
        return {}


def main(argv: list[str] | None = None) -> int:
    from hiro import outcome

    args = list(sys.argv[1:] if argv is None else argv)
    if "--" not in args or not args[args.index("--") + 1 :]:
        return _stop("用法：python -m hiro.account_guard -- <开局命令…>", 2)
    inner = args[args.index("--") + 1 :]
    keep_going = "--continue" in args[: args.index("--")]
    logging.basicConfig(level=logging.INFO, format="[%(asctime)s] [%(levelname)s] [%(name)s] %(message)s")

    from hiro.cli.cmd_info import import_inventory
    from hiro.cli.store import open_store
    from hiro.loop.errors import ResumeBlocked

    before = open_store().current_account()
    if _is_hif_main(inner) and _finals_page_open():
        # 12-17：游戏停在本战第 1 步（玩家选好了回忆）/ 开始确认页（选拔刚打完接着开本战）。读账号要回首页进プロフィール，
        # 这页一走 run_hif 就只能从首页重开。这一局本来就在这个账号的游戏里接着走，不读账号直接开
        logger.warning(
            "开局前核对账号：游戏停在本战开局页，不为读账号回首页，这一局没核对账号，直接开（信息库账号 %s）",
            before or "未识别",
        )
        outcome.degraded("开局前账号核对", "游戏停在本战开局页，读账号要回首页", fallback="这一局没核对账号，直接开")
        return _exec(inner)
    try:
        got = _try_read()
    except ResumeBlocked as e:  # 要人接手的停机：不能放行去开局
        return _stop(str(e), 1)
    pid = got.get("producer_id")
    if pid and before and pid != before:
        # 换号前防 OCR 误读：和旧 ID 只差一个字 / 只差易混淆字符，当同一账号；否则再读一次，两次一致才算换号
        if _similar(pid, before):
            logger.warning(
                "读到的プロデューサーID %s 和信息库的 %s 只差个别字符，当 OCR 误读、同一账号，不切库", pid, before
            )
            got["producer_id"] = pid = before
        else:
            try:
                again = _try_read().get("producer_id")
            except ResumeBlocked as e:
                return _stop(str(e), 1)
            if again and _similar(again, before):
                logger.warning(
                    "第二次读到 %s，和信息库的 %s 对得上，第一次的 %s 当 OCR 误读，不切库", again, before, pid
                )
                got["producer_id"] = pid = before
            elif again != pid:
                logger.warning(
                    "两次读到的プロデューサーID 不一致（%s / %s），不确定是不是换了号，不切库，照常开局（信息库账号 %s）",
                    pid,
                    again or "没读出",
                    before,
                )
                outcome.degraded(
                    "开局前账号核对",
                    f"两次读到的プロデューサーID 不一致（{pid} / {again or '没读出'}）",
                    fallback="照常开局",
                )
                return _exec(inner)
    if not pid:
        logger.warning("开局前没读出プロデューサーID，照常开局（信息库账号 %s）", before or "未识别")
        outcome.degraded("开局前账号核对", "没读出プロデューサーID", fallback="照常开局")
        return _exec(inner)
    import time

    import_inventory("account", {"scanned_at": time.strftime("%Y-%m-%d %H:%M:%S"), **got}, source="account_guard")
    if before is None or before == pid:
        logger.info("开局前核对账号：%s%s", pid, "（第一次识别，记下）" if before is None else "")
        return _exec(inner)
    if keep_going:
        logger.warning(
            "检测到游戏账号换成了 %s（信息库原来是 %s），信息库已切过去，扫描结果记在 %s 名下", pid, before, pid
        )
        return _exec(inner)
    return _stop(
        f"检测到游戏账号换成了 {pid}（信息库原来是 {before}），信息库已切到 {pid} 的库存；"
        f"续打要接的上一局和开局编成方案都是按 {before} 定的，请重新开局（{pid} 还没扫过的偶像卡 / 支援卡 / 回忆先扫一遍）",
        EXIT_SWITCHED,
    )


if __name__ == "__main__":
    from hiro import outcome

    raise SystemExit(outcome.main(main))
