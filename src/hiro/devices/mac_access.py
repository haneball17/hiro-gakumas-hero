"""macOS「辅助功能」权限（N101，11-29 Mac G1r8）。

横屏 LIVE 黑屏时要点 PlayCover 的「显示 → 进入全屏幕」让窗口重新布局（hiro.loop.landscape），这一步用 osascript 点菜单，
要初星助手有「辅助功能」权限。系统按「负责进程」记账：后台服务、osascript 都是初星助手开出来的，算在初星助手头上。
0.1.2 起发布包用项目自签名证书签名（.github/workflows/desktop.yml），系统按「标识符 + 证书」认身份，更新后授权还在；
之前的 ad-hoc 签名每个版本都是新身份，从 ad-hoc 版本升上来要再打开一次（N101 ③）。本机构建（mygo build 不带 -sign）仍是 ad-hoc。

不依赖 pyobjc 的 ApplicationServices 包（运行环境没装）：直接用 ctypes 调系统框架。
"""

from __future__ import annotations

import ctypes
import subprocess
import sys

SETTINGS_URL = "x-apple.systempreferences:com.apple.preference.security?Privacy_Accessibility"
HINT = "系统设置 → 隐私与安全性 → 辅助功能，打开「初星助手」"
# N113：系统按签名认人，换了版本（ad-hoc 签名的测试版、本机构建）后列表里的开关可能还记在旧版本上，开着也判没有；删掉再加才认新版本
STALE = "已经开着还不行：在列表里选中「初星助手」点「−」删掉"

_AS = "/System/Library/Frameworks/ApplicationServices.framework/ApplicationServices"
_CF = "/System/Library/Frameworks/CoreFoundation.framework/CoreFoundation"


def trusted() -> bool | None:
    """有没有辅助功能权限；不是 macOS 或判断不了返回 None（调用方按「不知道」处理，不拦）。"""
    if sys.platform != "darwin":
        return None
    try:
        lib = ctypes.cdll.LoadLibrary(_AS)
        f = lib.AXIsProcessTrusted
        f.restype = ctypes.c_bool
        return bool(f())
    except Exception:  # noqa: BLE001
        return None


def ask() -> bool | None:
    """申请权限：AXIsProcessTrustedWithOptions(prompt=True) 让系统弹「…想使用辅助功能控制这台电脑」并把初星助手加进列表
    （新机器上不先申请一次，列表里找不到它），再打开系统设置的辅助功能那一页。返回当前是否已有权限。"""
    if sys.platform != "darwin":
        return None
    ok = None
    try:
        ax = ctypes.cdll.LoadLibrary(_AS)
        cf = ctypes.cdll.LoadLibrary(_CF)
        key = ctypes.c_void_p.in_dll(ax, "kAXTrustedCheckOptionPrompt")
        true = ctypes.c_void_p.in_dll(cf, "kCFBooleanTrue")
        cf.CFDictionaryCreate.restype = ctypes.c_void_p
        cf.CFDictionaryCreate.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p), ctypes.POINTER(ctypes.c_void_p),
                                          ctypes.c_long, ctypes.c_void_p, ctypes.c_void_p]  # fmt: skip
        keys = (ctypes.c_void_p * 1)(key.value)
        vals = (ctypes.c_void_p * 1)(true.value)
        opts = cf.CFDictionaryCreate(None, keys, vals, 1, ctypes.addressof(ctypes.c_char.in_dll(cf, "kCFTypeDictionaryKeyCallBacks")),
                                     ctypes.addressof(ctypes.c_char.in_dll(cf, "kCFTypeDictionaryValueCallBacks")))  # fmt: skip
        f = ax.AXIsProcessTrustedWithOptions
        f.restype, f.argtypes = ctypes.c_bool, [ctypes.c_void_p]
        ok = bool(f(opts))
        cf.CFRelease.argtypes = [ctypes.c_void_p]
        cf.CFRelease(opts)
    except Exception:  # noqa: BLE001  申请不了也照样打开设置页
        ok = trusted()
    if not ok:
        subprocess.run(["open", SETTINGS_URL], check=False, timeout=10)
    return ok
