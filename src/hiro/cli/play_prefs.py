"""初星助手设置页「培育」那一节 → 任务的环境变量（11-27 用户：LIVE / 选照片等开关原来只写在启动脚本里，界面上找不到）。

设置页是准的：每一项都按 settings.json 设，没设过的项按程序缺省（下表括号里的），一律盖过启动环境里的同名变量。
设置页上看到的就是任务实际用的（CodeRabbit #197 / #198：原来没设过的项沿用启动环境，页面显示「跳过」、任务却可能停下等人）。

| settings.json | 环境变量 |
|---|---|
| live：play（缺省）/ play_pick / watch / pick / auto | HIRO_LIVE + HIRO_PHOTO_PICK（play_pick = 照常播 LIVE、照片自己选） |
| unread_story：skip（缺省）/ stop | HIRO_UNREAD_STORY |
| retry_max："0"–"3"（缺省 3） | HIRO_RETRY_MAX |
| retry_handoff：true / false | HIRO_RETRY_HANDOFF |
| hif_guides：true / false | HIRO_HIF_GUIDES |
| exam_schedule_probe：true / false | HIRO_EXAM_SCHEDULE_PROBE |
| exam_engine_gakumas：true / false（缺省关，可选的实验功能） | HIRO_GAKUMAS_ENGINE（开 "1"，关 = 不设；启动环境里的同名变量不算） |
| exam_engine_seedlock：true / false（缺省关；只在上一项开着时生效，会反推种子，用了的对局会标记） | HIRO_GAKUMAS_ENGINE_MODE（开 "auto"，关 "public-tree"） |
| card_search_filter_idol / card_search_filter_support：true / false（缺省都关，还没实机验证） | HIRO_CARD_SEARCH_FILTER（两个都开 "idol,support"，开一个写那一个，都关 "0"） |
| gkms_off：true / false（缺省 false = 开；装了 GKMS 才起作用） | HIRO_GKMS（关 "0"，开 = 不设；12-07 用户定 GKMS 育成插件随包、默认启用） |
| user_wait："30" / "60"（缺省）/ "120" / "180" / "300"（秒） | 所有「等你」的超时：HIRO_UNREAD_TIMEOUT_S（未读剧情）、HIRO_PHOTO_TIMEOUT_S（选回忆照片）、HIRO_LIVE_TIMEOUT_S（亲自看 LIVE）、HIRO_RETRY_HANDOFF_TIMEOUT_S（再挑战前交给你） |

user_wait（11-28 用户）：原来这几处各管各的（剧情 / LIVE / 再挑战 60 秒、选照片 600 秒），选照片等 10 分钟游戏闲置太久，保存照片时报
「通信エラー（FBR_ERR_IDLE_TIMEOUT）」。统一成一个设置。
"""

from __future__ import annotations

import json
import os
from collections.abc import Mapping
from pathlib import Path

from hiro.devices.dmm_locale import resolve_dmm_locale
from hiro_local_core import DmmLocale

USER_WAIT_CHOICES = ("30", "60", "120", "180", "300")
USER_WAIT_DEFAULT = "60"
USER_WAIT_VARS = (
    "HIRO_UNREAD_TIMEOUT_S",
    "HIRO_PHOTO_TIMEOUT_S",
    "HIRO_LIVE_TIMEOUT_S",
    "HIRO_RETRY_HANDOFF_TIMEOUT_S",
)

LIVE = {
    "play": {"HIRO_LIVE": "play", "HIRO_PHOTO_PICK": "auto"},
    "play_pick": {"HIRO_LIVE": "play", "HIRO_PHOTO_PICK": "stop"},
    "watch": {"HIRO_LIVE": "watch"},
    "pick": {"HIRO_LIVE": "pick"},
    "auto": {"HIRO_LIVE": "auto", "HIRO_PHOTO_PICK": "auto"},
}


def _flag(v) -> str:
    return "1" if v is True or str(v).lower() in ("1", "true", "on") else "0"


def _read_settings_checked(home: Path) -> tuple[dict, str | None]:
    settings_path = Path(home) / "settings.json"
    try:
        raw = settings_path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return {}, None
    except OSError as exc:
        return {}, f"settings.json 无法读取：{exc}"
    try:
        s = json.loads(raw)
    except ValueError as exc:
        return {}, f"settings.json JSON 损坏：{exc}"
    if not isinstance(s, dict):
        return {}, "settings.json 顶层必须是 JSON 对象"
    return s, None


def _settings(home: Path) -> dict:
    s, _err = _read_settings_checked(home)
    return s


def uinet_settings(home: Path) -> tuple[bool, bool]:
    s = _settings(home)
    use = not s.get("exam_uinet_off")
    return use, use and s.get("exam_uinet_resident") is True


def _read_settings_dict(home: Path) -> dict:
    s, _err = _read_settings_checked(home)
    return s


def resolve_locale_from_settings(home: Path, *, environ: Mapping[str, str] | None = None) -> tuple[DmmLocale, str]:
    """解析 HIRO_DMM_LOCALE：显式环境变量优先于 settings.json，缺省 'ja'；损坏配置或非法值抛 ValueError。"""
    source = environ if environ is not None else os.environ
    raw_env = source.get("HIRO_DMM_LOCALE")
    if raw_env is not None and str(raw_env).strip() != "":
        return resolve_dmm_locale(str(raw_env)), "env"
    s, err = _read_settings_checked(home)
    if err is not None:
        raise ValueError(f"无法读取 HIRO_DMM_LOCALE（{err}）")
    raw_setting = s.get("dmm_locale")
    if raw_setting is not None and str(raw_setting).strip() != "":
        return resolve_dmm_locale(str(raw_setting)), "settings"
    return "ja", "default"


def env_from_settings(home: Path, *, environ: Mapping[str, str] | None = None) -> dict[str, str]:
    """settings.json 里「培育」那几项对应的环境变量；没有 settings.json、某项没设或写了认不出的值时按缺省。

    HIRO_DMM_LOCALE 与其他培育开关不同：显式环境变量优先于 settings.json，且非法值直接抛 ValueError 拒绝静默回退。
    """
    s = _read_settings_dict(home)
    env: dict[str, str] = {}
    env.update(LIVE.get(str(s.get("live") or "play"), LIVE["play"]))
    env["HIRO_UNREAD_STORY"] = u if (u := s.get("unread_story")) in ("skip", "stop") else "skip"
    env["HIRO_RETRY_MAX"] = r if (r := str(s.get("retry_max", ""))) in ("0", "1", "2", "3") else "3"
    for key, var in (
        ("retry_handoff", "HIRO_RETRY_HANDOFF"),
        ("hif_guides", "HIRO_HIF_GUIDES"),
        ("exam_schedule_probe", "HIRO_EXAM_SCHEDULE_PROBE"),
    ):
        env[var] = _flag(s.get(key, False))
    # 独立考试引擎（可选实验功能，12-03 用户定：默认关）；种子还原是它的子开关，引擎没开时勾了也不算。关时写 ""（jobs 把空值当成「从环境里去掉」）而不是 "0"：
    # "0" 会连 strategy.json 里显式选了这个插件的也一并关掉，不设只是不让它当缺省
    engine_on = _flag(s.get("exam_engine_gakumas", False)) == "1"
    env["HIRO_GAKUMAS_ENGINE"] = "1" if engine_on else ""
    env["HIRO_GAKUMAS_ENGINE_MODE"] = "public-tree"  # 本分支禁用种子还原，仅使用 public-tree
    # 编成找卡前先用游戏内筛选（hiro.produce.card_search_filter）：偶像头像、支援卡类型各一个开关
    env["HIRO_CARD_SEARCH_FILTER"] = (
        ",".join(k for k in ("idol", "support") if _flag(s.get(f"card_search_filter_{k}", False)) == "1") or "0"
    )
    # GKMS 育成插件（随包、装了 GKMS 就默认启用）：设置里关掉写 "0"，开着写 ""（从环境里去掉，按本机装没装 GKMS 决定）
    env["HIRO_GKMS"] = "0" if _flag(s.get("gkms_off", False)) == "1" else ""
    use_uinet, keep_uinet = uinet_settings(home)
    env["HIRO_UINET"] = "1" if use_uinet else "0"
    env["HIRO_UINET_RESIDENT"] = "1" if keep_uinet else ""
    wait = w if (w := str(s.get("user_wait", ""))) in USER_WAIT_CHOICES else USER_WAIT_DEFAULT
    for var in USER_WAIT_VARS:  # 所有「等你」统一一个时间
        env[var] = wait
    loc, _src = resolve_locale_from_settings(home, environ=environ)
    env["HIRO_DMM_LOCALE"] = loc
    return env
