"""按开局编成方案在编成菜单里写支援卡 / 回忆，写完回读核对（hiro.produce.formation_menu）。

开局第 2 / 3 步只核对：回忆（以及想提前写好的支援卡）用这个工具在菜单里写。游戏停在主页或「プロデュース編成」页时运行：

    PYTHONPATH=src python tools/write_formation.py --mode hajime [--what support,memory] [--dry-run]

- --mode：hajime（初）/ nia（N.I.A）/ hif（H.I.F）。菜单里的编成按模式分开存，模式不对会先「プロデュース切替」。
- --what：写哪些，缺省两样都写（先支援卡后回忆）；编成号用方案的 support.set / memory.set。
- --dry-run：只进菜单、翻到编成号、报和方案差哪几格，不点格子。
- 方案文件：HIRO_FORMATION_PLAN，缺省 conf/formation-plan.json。回忆按方案里的库存位置（cell）找，库存是在菜单的回忆选择页扫的。
- 每一步的截图存 reports/live/calib/<时间>-编成菜单/。对不上就キャンセル 停下（退出码 3），不盲选。
- 写完核对通过（或 --dry-run 时两样都不用改）就在方案上记 written[模式]：hiro run start 开局前据此判断方案已经写进游戏。
- --name：写完顺便改游戏里的编成名（只能英文、数字、空格，最多 14 个字）；缺省「偶像名 模式 主属性」（Hiro HIF Da），
  --name off 不改名。写过的编成号、给谁、什么卡、起的名字记进 formation-registry.json（hiro.brain.formation_names）。
"""

from __future__ import annotations

import argparse
import contextlib
import json
import logging
import os
import time
from pathlib import Path

from hiro import outcome


def main() -> int:
    ap = argparse.ArgumentParser(description="编成菜单里按方案写支援卡 / 回忆")
    ap.add_argument("--mode", required=True, choices=["hajime", "nia", "hif"])
    ap.add_argument("--what", default="support,memory", help="support / memory，逗号分隔，按顺序写")
    ap.add_argument("--dry-run", action="store_true", help="只报差异，不改")
    ap.add_argument(
        "--blank-only",
        default="",
        help="support / memory，逗号分隔：这几样只在编成位全空时才写，有卡就停下（开局前自动准备用）",
    )
    ap.add_argument("--name", default="", help="编成名（英文、数字、空格，≤14 字）；缺省自动起名，off = 不改名")
    args = ap.parse_args()
    what = tuple(w.strip() for w in args.what.split(",") if w.strip())
    if not what or any(w not in ("support", "memory") for w in what):
        ap.error("--what 只能是 support / memory")
    logging.basicConfig(level=logging.INFO, format="[%(asctime)s] [%(levelname)s] [%(name)s] %(message)s")

    from hiro.produce import formation_menu
    from hiro.produce.formation_writer import Device, FormationWriteError
    from hiro.produce.memory_picker import SWIPE_DURATION, SWIPE_HOLD, Picker
    from hiro.runtime.loop import TakeoverInterrupted
    from hiro.tool_device import open_tool_device
    from hiro.vision.ocr import screen_texts
    from hiro.vision.support_screens import read_support_formation, read_support_list

    import cv2

    plan_path = Path(os.environ.get("HIRO_FORMATION_PLAN") or "conf/formation-plan.json")
    if not plan_path.exists():
        outcome.stop(f"没有方案文件 {plan_path}（python -m hiro.brain.formation_plan 生成）", kind="usage")
        return 2
    plan = json.loads(plan_path.read_text(encoding="utf-8"))
    from hiro.brain import formation_names as fnames
    from hiro.brain.formation_plan import home_of

    home = home_of(plan_path)  # 方案可能是 plans/<模式>/<偶像卡>.json（任务固定的那份）：登记写在 HIRO_HOME 根上

    name = None if args.name.strip().lower() == "off" else (args.name.strip() or fnames.auto_name(
        (plan.get("idol") or {}).get("idol_card_id"), args.mode, plan.get("main_attr")))  # fmt: skip
    if name and (why := fnames.check_name(name)):
        outcome.stop(f"编成名不行：{why}", kind="usage")
        return 2

    try:
        d = open_tool_device(pausable=True)
    except Exception as e:  # noqa: BLE001  设备连不上（游戏没开 / 窗口最小化截出全黑…）：打出原因停下，不带 traceback（11-29）
        outcome.stop(f"连不上游戏（{e}）", kind="device")
        return 3
    from hiro.imgio import calib_root, imwrite

    calib_dir = calib_root() / f"{time.strftime('%Y%m%d-%H%M%S')}-编成菜单"
    n = [0]

    def calib(img, tag):
        calib_dir.mkdir(parents=True, exist_ok=True)
        n[0] += 1
        # 目录名带中文（「编成菜单」）：cv2.imwrite 在 Windows 上会静默不写（11-25 两次停下都没留下截图）
        imwrite(calib_dir / f"{n[0]:02d}-{tag}.jpg", img, [cv2.IMWRITE_JPEG_QUALITY, 90])

    dev = Device(shoot=d.screenshot, click=d.tap, swipe=lambda x1, y1, x2, y2, dur=None, hold=None: d.swipe(x1, y1, x2, y2, duration=dur or 0.3, hold=hold or 0.0),
                 ocr=lambda img: [(t.text, 1.0, tuple(int(v) for v in t.rect)) for t in screen_texts(img)], sleep=time.sleep,
                 calib=calib, type_text=getattr(d, "type_text", None), backspace=getattr(d, "backspace", None))  # fmt: skip

    def shot_note() -> str:
        """停下时先把当前画面存一帧，再报截图目录（N292，12-09 Windows：报错路径没存过帧、目录不存在，日志却写了路径）；
        截图失败 / 目录没建成就不写路径。"""
        with contextlib.suppress(Exception):  # 存帧失败不影响报错
            calib(d.screenshot(), "stop")
        return f"（截图在 {calib_dir}）" if calib_dir.is_dir() and any(calib_dir.iterdir()) else ""

    def make_picker():  # 回忆列表慢滑 + 终点停住，不带惯性（同开局第 3 步、hiro.memory_scan）
        return Picker(
            d.screenshot,
            d.tap,
            lambda x1, y1, x2, y2: d.swipe(x1, y1, x2, y2, duration=SWIPE_DURATION, hold=SWIPE_HOLD),
            calib_dir=calib_dir,  # 回忆列表对不上时的帧也存进这次的截图目录（#148 review：原来不传，snap 什么都不写）
        )

    def on_write(kind: str, number: int):
        """N63（G1 第 5 轮 11-27）：动手写之前就记「这个号初星助手写过」。原来只在全部写完核对通过后（mark_written）才记，
        写到一半停下时，重试会把自己写了一半的编成当成玩家的、拒绝覆盖。返回撤销函数：一格都没改就失败时由写编成调，撤掉这条记录
        （本来就记着的号不撤，返回 None）。别的偶像方案对这个号的 written 也在这时作废（#227：写了一半停下也不会留着）。"""
        from hiro.brain.formation_plan import claim_slot

        return claim_slot(home, args.mode, (plan.get("idol") or {}).get("idol_card_id"), kind, number)

    try:
        out = formation_menu.run(dev, plan, args.mode, what=what, make_picker=make_picker, read_formation=read_support_formation,
                                 read_list=read_support_list, dry_run=args.dry_run,
                                 blank_only=tuple(w.strip() for w in args.blank_only.split(",") if w.strip()),
                                 on_write=on_write, name=name,
                                 ours=lambda k, n: fnames.program_names(home, args.mode, k, n))  # fmt: skip
    except TakeoverInterrupted:
        outcome.stop("手动接管后编成页面可能已变，请确认游戏画面后重新写编成")
        return 3
    except FormationWriteError as e:
        outcome.stop(f"{e}{shot_note()}")
        return 3
    except Exception as e:  # noqa: BLE001
        # 回忆筛选（MemoryFilterError）、设备断了、读数异常…：原来带 traceback 以码 1 退出，没写原因，
        # 任务失败原因和截图目录到不了界面（11-29 审查）。traceback 照样打进日志；这里接住是为了带上截图目录
        logging.getLogger("write_formation").exception("写编成出错")
        outcome.stop(f"写编成出错（{type(e).__name__}: {e}）{shot_note()}", kind="crash")
        return 3
    names = {"renamed": "编成名改好了", "same": "编成名本来就是这个"}
    for kind in what:
        done = out.get(kind)
        print(f"{kind}：{'不用改' if not done else done}")  # noqa: SIM212
        if f"{kind}_name" in out:
            print(f"{kind} 编成名「{name}」：{names.get(out[f'{kind}_name'], out[f'{kind}_name'])}")
        if not args.dry_run:  # 编成登记：哪个模式的几号放了谁的什么卡（用户 11-28）
            ok_name = name if out.get(f"{kind}_name") in names else None
            try:  # 登记写不成不影响编成（卡已经写好、核对过）
                fnames.record_written(home, args.mode, kind, int((plan.get(kind) or {})["set"]), plan,
                                      name=ok_name, game_name=out.get(f"{kind}_game_name"))  # fmt: skip
            except OSError as e:
                print(f"注意：编成登记没写成（{e}）", flush=True)
    print("只报了差异，没改" if args.dry_run else "写完，回读核对通过")
    if not args.dry_run or not any(out.values()):  # 写完核对通过，或只看差异时两样都不用改：游戏里就是这套编成
        from hiro.brain.formation_plan import mark_written

        if not mark_written(plan_path, args.mode, what, expected=plan):
            print("注意：写编成期间方案已更新，没有把这次写入记到新方案上", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(outcome.main(main))
