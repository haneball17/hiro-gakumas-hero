"""桌面设备选择接口。"""

import os

from hiro.cli import client
from hiro.cli.registry import Arg, Risk, command
from hiro.devices import selection

_DISCOVER_ENV_KEYS = ("HIRO_ADB_PATH", "HIRO_MUMU_DIR", "HIRO_MUMU_MANAGER")


@command("device list", Risk.READ, "搜索连接到电脑的 Android 设备并列出可用后端", agent=False)
def _list(a: dict) -> dict:
    res = client.data("device/list")
    if any(os.environ.get(k) for k in _DISCOVER_ENV_KEYS):
        # 服务进程可能早已在没有这些环境变量时启动：在当前命令行进程补搜，保留服务返回的 current。
        local = selection.discover()
        res["devices"] = local["devices"]
        res["search_error"] = local["search_error"]
    return res


@command(
    "device select",
    Risk.READ,
    "保存育成设备；任务或串流运行中拒绝切换",
    agent=False,
    args=(Arg("--backend", "设备后端", required=True), Arg("--serial", "ADB 序列号或地址", default="")),
)
def _select(a: dict) -> dict:
    return client.data("device/select", a)


@command(
    "device prepare",
    Risk.READ,
    "连接所选 scrcpy 虚拟屏并准备游戏",
    agent=False,
    args=(Arg("--confirm-restart", "确认退出当前游戏并在虚拟屏重建", type="bool", default=False),),
)
def _prepare(a: dict) -> dict:
    return client.data("device/prepare", a)
