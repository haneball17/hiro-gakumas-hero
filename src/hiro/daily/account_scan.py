"""读首页数值和プロデューサーID（初星助手「读首页数值」任务 scan-account）。

首页顶栏读 PLv / AP / ジュエル（hiro.vision.home_values），再点右下菜单 →「プロフィール」，读「P-ID XXXXXXXX」和名字，
最后回首页。信息库按プロデューサーID 分账号（hiro.cli.store），读到新的 ID 就切过去（11-25：Mac 在两个账号之间切换后，
信息库还是上一个账号的库存）。

プロフィール页（720x1280，11-25 实机 OCR）：左上标题「プロフィール」；「P-ID XXXXXXXX」(43,543)–(236,564)
（有时 ID 单独成框，在同一行右边）；名字在 P-ID 下面、「PLv 65」上面那一行的左半边。
"""

from __future__ import annotations

import logging
import re

from hiro import outcome
from hiro.daily import common
from hiro.loop.errors import DriveTimeoutError
from hiro.runtime import nav
from hiro.vision.home_values import read_home_values

logger = logging.getLogger(__name__)

MENU_TAP = (652, 1212)  # 首页右下「≡」菜单
TIMEOUT = 30.0
ID_RE = re.compile(r"\b([A-Z0-9]{8})\b")
NAME_X_MAX = 400

Box = tuple[str, float, tuple[int, int, int, int]]


def _cy(b: Box) -> float:
    return (b[2][1] + b[2][3]) / 2


def parse_profile(boxes: list[Box]) -> dict | None:
    """プロフィール页 → {producer_id, name}；不是这一页（找不到 P-ID）返回 None。"""
    # 不分大小写：RapidOCR 会读成「P-Id QwEr5678」（G1 第 4 轮 11-26 Mac：Vision 坏了换 RapidOCR，30 秒都认不出这一页）。
    # 只认以 P-ID 开头的框（名字里带「pid」不算，#177 review），并且逐个候选试，读得出 ID 的那个才是标签
    pid = label = None
    for cand in (b for b in boxes if re.match(r"P-?ID", b[0].replace(" ", ""), re.I)):
        row = sorted(
            (b for b in boxes if abs(_cy(b) - _cy(cand)) < 15 and b[2][0] >= cand[2][0]), key=lambda b: b[2][0]
        )
        for b in row:
            if m := ID_RE.search(re.sub(r"^P-?ID", "", b[0].replace(" ", "").upper())):  # 先转大写再去掉开头的标签
                pid, label = m.group(1), cand
                break
        if pid is not None:
            break
    if pid is None or label is None:
        return None
    plv = next((b for b in boxes if b[0].replace(" ", "").upper().startswith("PLV") and _cy(b) > _cy(label)), None)
    below = [b for b in boxes if _cy(b) > _cy(label) + 30 and (plv is None or _cy(b) < _cy(plv) - 10)
             and b[2][0] < NAME_X_MAX]  # fmt: skip
    name = min(below, key=_cy)[0].strip() if below else None
    return {"producer_id": pid, "name": name}


def _menu_profile(boxes: list[Box]) -> tuple[int, int] | None:
    """菜单页（「プロフィール」+「名刺」）里「プロフィール」的中心。"""
    if not any("名刺" in b[0] for b in boxes):
        return None
    b = next((b for b in boxes if b[0].strip().endswith("プロフィール")), None)
    if b is None:
        return None
    x1, y1, x2, y2 = b[2]
    return (x1 + x2) // 2, (y1 + y2) // 2


MAX_DATE_CHANGES = 2


def run(rt) -> dict:
    """首页读数值 → 菜单 → プロフィール 读 ID → 回首页。返回 {plv, ap, ap_max, jewel, producer_id, name}。
    12-09 DMM（读账号 ad3f）：游戏停在「日付変更」框，goto_home 抛 DateChanged 没人接，读首页数值直接失败退出。
    日切换（含通信错误回标题）按 back_home 的路回首页（タイトルへ → TAP TO START → 首页），从头再读一遍，最多 MAX_DATE_CHANGES 次。"""
    from hiro.loop.date_change import DateChanged

    for n in range(MAX_DATE_CHANGES + 1):
        try:
            return _run_once(rt)
        except DateChanged as e:
            if n == MAX_DATE_CHANGES:
                raise
            logger.warning("读首页数值时游戏%s：回标题再进首页，重新读", _why(e))
            if not nav.recover_date_change_home(rt):
                raise
    raise AssertionError("unreachable")


def go_home(rt) -> None:
    """回首页；中途碰到日切换就回标题再进首页（回不去照样抛 DateChanged）。"""
    from hiro.loop.date_change import DateChanged

    try:
        nav.goto_home(rt)
    except DateChanged as e:
        logger.warning("回首页时游戏%s：回标题再进首页", _why(e))
        if not nav.recover_date_change_home(rt):
            raise


def _why(e: Exception) -> str:
    return "通信错误回标题" if type(e).__name__ == "CommErrorToTitle" else "日切换（日付変更）"


def _run_once(rt) -> dict:
    def step(f):
        if (p := parse_profile(f.boxes)) is not None:
            return p
        if (pos := _menu_profile(f.boxes)) is not None:
            rt.device.tap(*pos)
            rt.sleep(1.5)
        return None

    def read_profile() -> tuple[dict, dict]:
        nav.goto_home(rt)
        values = read_home_values(common.frame(rt).img) or {}
        if not values:
            logger.warning("首页数值没读出来（弹窗挡住？），只读プロデューサーID")
        rt.device.tap(*MENU_TAP)
        rt.sleep(1.5)
        return values, rt.drive(step, TIMEOUT, "进プロフィール读プロデューサーID", every=0.5)

    try:
        vals, prof = read_profile()
    except DriveTimeoutError:
        logger.warning("读取账号超时，返回首页后再试一次")
        vals, prof = read_profile()
    logger.info("账号：プロデューサーID %s（%s）", prof["producer_id"], prof["name"] or "?")
    from hiro.loop.date_change import DateChanged

    try:
        go_home(rt)  # ID 已经读到：收尾回首页时日切换就回标题再进首页，不重读
    except DateChanged as e:  # 回标题后也回不到首页：读到的照样返回，不让外层再恢复一遍、重读（#519 review）
        logger.warning("读完账号后没回到首页（%s），读到的结果照样返回", e)
    return {**{k: vals.get(k) for k in ("plv", "ap", "ap_max", "jewel")}, **prof}


def read_unlocks_safe(dev, *, go_home) -> dict:
    """首页 → 编成菜单 → 看切替框里哪些模式开放 → 回首页（低等级账号设计 4.1）。读不出来返回 {}，不让读首页数值失败。
    dev 是设备（screenshot / tap / swipe）；go_home() 回首页（出错也回）。"""
    from hiro.loop.errors import ResumeBlocked
    from hiro.produce import formation_menu as fm

    try:
        menu = fm.Menu(fm.tool_device(dev) if hasattr(dev, "screenshot") else dev)
        menu.open()
        return {"modes": menu.read_unlocks()}
    except ResumeBlocked:
        go_home = None  # 危险弹窗等停机信号（#371 CodeRabbit）：不吞、不回首页，画面留给人看
        raise
    except Exception as e:  # noqa: BLE001  开放情况只是提示：读不到就全当不知道，运行中再兜底
        logger.warning("没读出开放情况（%s），先全当不知道", e)
        return {}
    finally:
        if go_home is not None:
            try:
                go_home()
            except ResumeBlocked:
                raise
            except Exception as e:  # noqa: BLE001
                logger.warning("读完开放情况回首页失败：%s", e)


def main(argv: list[str] | None = None) -> int:
    """命令行（初星助手的「读首页数值」任务）：python -m hiro.daily.account_scan --out out.json。"""
    import argparse
    import json
    import time
    from pathlib import Path

    ap = argparse.ArgumentParser(description="读首页 PLv / AP / ジュエル 和プロフィール里的プロデューサーID")
    ap.add_argument("--out", required=True)
    args = ap.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="[%(asctime)s] [%(levelname)s] [%(name)s] %(message)s")

    from hiro.daily import Popup, make_runtime
    from hiro.devices import open_device, prepare_task_device

    dev = open_device()
    lease = prepare_task_device(dev, owner_prefix="account-scan")
    try:
        rt = make_runtime(dev, popup=Popup())
        result = run(rt)
        # 走 rt.device（带危险点击拦截，终审 Important 4），不用裸设备
        result["unlocks"] = read_unlocks_safe(rt.device, go_home=lambda: go_home(rt))
    finally:
        try:
            if callable(close := getattr(dev, "close", None)):
                close()
        except Exception as close_exc:  # noqa: BLE001
            logger.warning("读首页数值：关闭设备失败：%s", close_exc)
        if lease is not None:
            try:
                lease.release()
            except Exception as rel_exc:  # noqa: BLE001
                logger.warning("读首页数值：释放租约失败：%s", rel_exc)
    Path(args.out).parent.mkdir(parents=True, exist_ok=True)
    Path(args.out).write_text(
        json.dumps({"scanned_at": time.strftime("%Y-%m-%d %H:%M:%S"), **result}, ensure_ascii=False), encoding="utf-8"
    )
    print(json.dumps(result, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(outcome.main(main))
