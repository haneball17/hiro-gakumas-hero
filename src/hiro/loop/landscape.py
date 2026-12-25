"""横屏 LIVE 黑屏的处理（PlayCover 已知问题，PlayCover issue #1496、社区「画面回転でブラックアウトしたらフルスクリーン切替」）。

选拔赛 / 本战结束后的 LIVE 要求横屏，PlayCover 窗口不跟着转，游戏在跑但画面全黑、后台点击无效。
进入全屏（应用菜单「显示 → 进入全屏幕」）会让窗口重新布局，LIVE 就能渲染；LIVE 结束回到竖屏后再退出全屏，否则又是黑屏。
菜单操作需要把游戏短暂切到前台，结束后把原来的前台应用还回去。实机 2026-10-31 第四局验证。
"""

from __future__ import annotations

import logging
import subprocess
import time
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from AppKit import NSRunningApplication  # pyobjc，只在 macOS 上有

BUNDLE_ID = "jp.co.bandainamcoent.BNEI0421"
MENU_VIEW = "显示"  # 系统语言为中文；英文 / 日文系统按下面的候选找
ENTER = ("进入全屏幕", "Enter Full Screen", "フルスクリーンにする")
EXIT = ("退出全屏幕", "Exit Full Screen", "フルスクリーンを解除")
MENUS = ("显示", "View", "表示")

logger = logging.getLogger(__name__)


def _game_pid() -> int | None:
    from AppKit import NSRunningApplication

    apps = NSRunningApplication.runningApplicationsWithBundleIdentifier_(BUNDLE_ID)
    return int(apps[0].processIdentifier()) if apps and len(apps) else None


def _front_app():
    from AppKit import NSWorkspace

    return NSWorkspace.sharedWorkspace().frontmostApplication()


def _click_menu(pid: int, items: tuple[str, ...]) -> bool:
    script = f"""
tell application "System Events" to tell (first process whose unix id is {pid})
  set frontmost to true
  delay 0.5
  repeat with mname in {{{", ".join(f'"{m}"' for m in MENUS)}}}
    try
      set theMenu to menu 1 of menu bar item (mname as text) of menu bar 1
      repeat with itm in {{{", ".join(f'"{i}"' for i in items)}}}
        if exists menu item (itm as text) of theMenu then
          click menu item (itm as text) of theMenu
          return "ok"
        end if
      end repeat
    end try
  end repeat
  return "none"
end tell"""
    r = subprocess.run(["osascript", "-e", script], capture_output=True, text=True, timeout=20)
    global _LAST_ERR
    _LAST_ERR = r.stderr or ""
    return r.stdout.strip() == "ok"


_LAST_ERR = ""  # 上一次 osascript 的报错（看是不是没有「自动化」权限：-1743）
AUTOMATION_HINT = "系统设置 → 隐私与安全性 → 自动化 → 初星助手，打开「System Events」"


def _automation_denied() -> bool:
    """上一次点菜单被系统拒绝发送 Apple 事件（没有「自动化」权限控制 System Events，osascript 报 -1743）。"""
    return (
        "-1743" in _LAST_ERR
        or "Not authorized to send Apple events" in _LAST_ERR
        or "不允许发送 Apple 事件" in _LAST_ERR
    )


def frozen_exit_enabled() -> bool:
    """开关 HIRO_LIVE_FROZEN_EXIT=1（默认关，协调 11-17 初 True End LIVE）：全屏里 LIVE 画面冻住（游戏其实暂停了，全屏里看不到暂停提示）
    FROZEN_S 秒就退出全屏；退出后竖屏显示「画面タップで再開」，由中断层 live_resume 点掉。"""
    import os

    return os.environ.get("HIRO_LIVE_FROZEN_EXIT") == "1"


class LandscapeGuard:
    """controller 每轮喂一帧：黑屏持续 BLACK_S 秒 → 进全屏；全屏中 LIVE 计时消失或又黑屏持续 → 退全屏并还原前台应用。"""

    BLACK_S = 20.0
    EXIT_BLACK_S = 8.0
    FROZEN_S = 8.0  # 全屏横屏画面连续这么久几乎不变 = LIVE 暂停（演出镜头一直在动）
    FROZEN_DIFF = 1.0  # 相邻两帧 64x36 灰度缩略图平均差小于这个算没变（实机冻住的两帧完全相同）

    def __init__(self, *, active: bool = True):
        self.active = active  # 只有 PlayCover 有横屏黑屏问题；其他平台（模拟器 / DMM）只用 in_live 判断，不切全屏
        self.black_since: float | None = None
        self.fullscreen = False
        self.prev_front: NSRunningApplication | None = None
        self.entered_at = 0.0
        self.frozen_since: float | None = None
        self._thumb = None

    def in_live(self, img) -> bool:
        """LIVE 演出中（横向画面、全屏中或黑屏）：画面本来就认不出，调用方不要按「持续未识别」停下。"""
        if img is None:
            return self.fullscreen
        mid = img[img.shape[0] // 8 : img.shape[0] * 7 // 8, img.shape[1] // 8 : img.shape[1] * 7 // 8]
        return self.fullscreen or img.shape[1] > img.shape[0] or float(mid.mean()) < 3.0

    def tick(self, img, texts: list[str] | None = None) -> bool:
        """返回 True 表示本轮做了窗口操作（调用方跳过本轮分发）。"""
        if not self.active:
            return False
        now = time.monotonic()
        # 只看中间区域：全屏后窗口顶部有一条白边，整帧均值会超过阈值（q8 / q9 LIVE 结束后一直没退出全屏）
        black = (
            img is not None
            and float(img[img.shape[0] // 8 : img.shape[0] * 7 // 8, img.shape[1] // 8 : img.shape[1] * 7 // 8].mean())
            < 3.0
        )
        if not black:
            self.black_since = None
        elif self.black_since is None:
            self.black_since = now
        if not self.fullscreen and img is not None and img.shape[1] > img.shape[0] and not black:
            # 横向且有画面：已经在全屏 LIVE 里（例如人工点了「进入全屏幕」），之后照常负责退出
            self.fullscreen, self.entered_at = True, now
        if not self.fullscreen:
            if black and self.black_since is not None and now - self.black_since >= self.BLACK_S:
                return self._enter()
            return False
        # 全屏中：LIVE 结束后游戏回竖屏 → 横向全屏窗口又是黑的
        if (
            black
            and self.black_since is not None
            and self.entered_at is not None
            and now - self.black_since >= self.EXIT_BLACK_S
            and now - self.entered_at > 30
        ):
            return self._exit()
        if self._frozen(img, black, now):
            elapsed = now - self.frozen_since if self.frozen_since is not None else 0.0
            logger.warning(
                "全屏 LIVE 画面 %.0fs 没变（游戏暂停了，全屏里看不到「画面タップで再開」）：退出全屏",
                elapsed,
            )
            self.frozen_since = None
            return self._exit()
        return False

    def _frozen(self, img, black: bool, now: float) -> bool:
        if not frozen_exit_enabled() or img is None or black or img.shape[1] <= img.shape[0]:
            self.frozen_since, self._thumb = None, None
            return False
        import cv2

        thumb = cv2.resize(cv2.cvtColor(img, cv2.COLOR_BGR2GRAY), (64, 36)).astype("float32")
        same = self._thumb is not None and float(abs(thumb - self._thumb).mean()) < self.FROZEN_DIFF
        self._thumb = thumb
        if not same:
            self.frozen_since = None
            return False
        if self.frozen_since is None:
            self.frozen_since = now
        return now - self.frozen_since >= self.FROZEN_S and now - self.entered_at >= self.FROZEN_S

    def _enter(self) -> bool:
        pid = _game_pid()
        if pid is None:
            return False
        self.prev_front = _front_app()
        ok = _click_menu(pid, ENTER)
        if not ok and _click_menu(pid, EXIT):
            # 「进入全屏幕」点不到但有「退出全屏幕」：窗口还停在上一段进程留下的全屏里（DeviceGone 停机后 resume，11-25），
            # 全屏里又黑了这么久 = LIVE 已经结束、游戏回竖屏：退出全屏（同「全屏中黑屏就退」）。以前每 2 秒点一次进入全屏、永远不退
            logger.warning("横屏黑屏 %.0fs，但窗口已经在全屏里（上一段留下的）：退出全屏", self.BLACK_S)
            self.fullscreen, self.black_since = False, None
            self.prev_front = None
            return True
        logger.warning("横屏 LIVE 黑屏 %.0fs：进入全屏让窗口重新布局（%s）", self.BLACK_S, "成功" if ok else "失败")
        if not ok:
            from hiro.devices import mac_access
            from hiro.loop.errors import ResumeBlocked

            if mac_access.trusted() is False:
                # N101（11-29 Mac G1r8）：没有辅助功能权限，点不了菜单，原来每 3 秒再试、黑屏 3 分钟后停机报 LOADING。
                # 立刻停下说清楚；开好权限后「开始培育」→「接着游戏里正在进行的培育」，LIVE 还黑着会再进全屏
                raise ResumeBlocked(
                    f"横屏 LIVE 黑屏，要让游戏窗口进全屏，但初星助手没有「辅助功能」权限：{mac_access.HINT}（{mac_access.STALE}，再点「+」加回来打开），开好后点「开始培育」→「接着游戏里正在进行的培育」"
                )
            if _automation_denied():
                # 同上，另一种权限：osascript 控制 System Events 要「自动化」权限，拒绝过就一直 -1743（N101 审查）
                raise ResumeBlocked(
                    f"横屏 LIVE 黑屏，要让游戏窗口进全屏，但初星助手没有「自动化」权限：{AUTOMATION_HINT}，开好后点「开始培育」→「接着游戏里正在进行的培育」"
                )
        if ok:
            self.fullscreen, self.entered_at, self.black_since = True, time.monotonic(), None
        return ok

    def _exit(self) -> bool:
        pid = _game_pid()
        ok = pid is not None and _click_menu(pid, EXIT)
        logger.warning("LIVE 结束：退出全屏（%s）", "成功" if ok else "失败")
        self.fullscreen, self.black_since = False, None
        if self.prev_front is not None and int(self.prev_front.processIdentifier()) != pid:
            self.prev_front.activateWithOptions_(0)
        self.prev_front = None
        return ok
