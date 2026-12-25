"""回忆认卡渲染库（cache/card_icons.npz）提前建好（识别效率 goal，12-08 实测）：
Mac 第一次一键全收集在支援卡编成和回忆编成之间白等 3.2 分钟生成它、期间没有进度。
改成服务一开就在后台建（和任务同一个路径），写文件原子替换，任务撞上正在建时等它建完、不重复建。"""

from __future__ import annotations

import os
import threading
import time
from pathlib import Path

from hiro.vision import card_icon_render as cir

import numpy as np
import pytest


def test_save_is_atomic(tmp_path, monkeypatch):
    out = tmp_path / "cache" / "card_icons.npz"

    def boom(path, **arrays):
        Path(path).write_bytes(b"half")  # 写了一半就出错
        raise OSError("disk full")

    monkeypatch.setattr(cir.np, "savez_compressed", boom)
    with pytest.raises(OSError):
        cir._save(out, names=np.array(["a"]), imgs=np.zeros((1, 2, 2, 3), np.uint8))
    assert not out.exists() and not list(out.parent.glob("*"))  # 不留半截文件、不留临时文件


def test_ensure_waits_for_a_build_in_progress(tmp_path, monkeypatch):
    out = tmp_path / "cache" / "card_icons.npz"
    monkeypatch.setattr(cir, "card_dir_stamp", lambda: "s1")
    calls = []
    monkeypatch.setattr(cir, "build", lambda o, stamp=None: calls.append(o))
    from hiro.cli.lock import FileLock

    lock = FileLock(cir._lock_path(out))
    assert lock.acquire()

    def other_builder():  # 服务那边正在建
        time.sleep(0.3)
        cir._save(out, names=np.array(["a"]), imgs=np.zeros((1, 2, 2, 3), np.uint8), stamp=np.array("s1"))
        lock.release()

    t = threading.Thread(target=other_builder)
    t.start()
    assert cir.ensure(out) == out
    t.join()
    assert calls == []  # 等它建完直接用，不重复建


def test_service_warms_the_job_cache_path(tmp_path, monkeypatch):
    from hiro.cli import service

    monkeypatch.setenv("HIRO_WARM_CARD_ICONS", "1")
    seen = []
    monkeypatch.setattr(service, "_run_warm", lambda out: seen.append(Path(out)))
    service._warm_card_icons(tmp_path)
    assert seen == [tmp_path / "work" / "cache" / "card_icons.npz"]  # 任务的工作目录是 HIRO_HOME/work


def test_warm_switch_off(tmp_path, monkeypatch):
    from hiro.cli import service

    monkeypatch.setenv("HIRO_WARM_CARD_ICONS", "0")
    seen = []
    monkeypatch.setattr(service, "_run_warm", lambda out: seen.append(out))
    service._warm_card_icons(tmp_path)
    assert seen == []


def test_warm_runs_in_a_low_priority_subprocess(tmp_path, monkeypatch):
    """#491 CI：在服务进程的线程里建会和处理请求 / 起任务抢 GIL（测试里的服务被拖到起不来任务）。改在子进程里建。"""
    import subprocess
    import sys

    from hiro.cli import service

    calls = []

    class P:
        def __init__(self, argv, **kw):
            calls.append((argv, kw))

        def wait(self, timeout=None):
            return 0

    monkeypatch.setattr(subprocess, "Popen", P)
    out = tmp_path / "work" / "cache" / "card_icons.npz"
    service._run_warm(out)
    argv, kw = calls[0]
    assert argv == [sys.executable, "-m", "hiro.vision.card_icon_render", "ensure", str(out)]
    assert kw["cwd"] == str(tmp_path / "work") and (tmp_path / "work").is_dir()
    assert "preexec_fn" not in kw  # 服务进程是多线程的：不用 preexec_fn
    if sys.platform == "win32":
        assert kw["creationflags"] & subprocess.CREATE_NO_WINDOW
    # 子进程 cwd 换了：hiro 所在目录要以绝对路径排在 PYTHONPATH 最前（父进程可能用的是相对 PYTHONPATH=src）
    import hiro

    first = kw["env"]["PYTHONPATH"].split(os.pathsep)[0]
    assert os.path.isabs(first) and (Path(first) / "hiro") == Path(hiro.__file__).resolve().parent


def test_warm_subprocess_failure_reports_stderr_tail(tmp_path, monkeypatch):
    import subprocess

    from hiro.cli import service

    class P:
        def __init__(self, argv, stderr, **kw):
            stderr.write(b"Traceback ...\nModuleNotFoundError: No module named 'hiro'\n")

        def wait(self, timeout=None):
            return 1

    monkeypatch.setattr(subprocess, "Popen", P)
    with pytest.raises(RuntimeError, match="No module named 'hiro'"):
        service._run_warm(tmp_path / "work" / "cache" / "card_icons.npz")


def test_images_loop_warms_after_new_card_art(tmp_path, monkeypatch):
    from hiro.cli import paths, service

    order = []
    monkeypatch.setattr(paths, "apply_to_process", lambda home: None)
    monkeypatch.setattr("hiro.game_images_update.update_quietly", lambda: order.append("images"))
    monkeypatch.setattr(service, "_warm_card_icons", lambda home: order.append("warm"))

    class Stop(Exception):
        pass

    def stop(_s):
        raise Stop

    monkeypatch.setattr(time, "sleep", stop)
    with pytest.raises(Stop):
        service._images_loop(tmp_path)
    assert order == ["images", "warm"]  # 新卡图补完再建（卡面变了渲染库要重建）


def test_warm_failure_does_not_crash_the_service(tmp_path, monkeypatch):
    from hiro.cli import service

    def boom(out=None):
        raise RuntimeError("素材坏了")

    monkeypatch.setenv("HIRO_WARM_CARD_ICONS", "1")
    monkeypatch.setattr(service, "_run_warm", boom)
    service._warm_card_icons(tmp_path)  # 只记日志，不往外抛


@pytest.mark.parametrize("damage", ["truncated", "garbage"])
def test_damaged_library_is_rebuilt(tmp_path, monkeypatch, damage):
    """坏库当没有、重建（#491 review）：写了一半的 npz（断电 / 磁盘满，旧版非原子写会留下）np.load 抛 zipfile.BadZipFile，
    原来只接 OSError / ValueError，会直接冒出去。乱写的文件抛 ValueError。两种都要重建。"""
    out = tmp_path / "cache" / "card_icons.npz"
    out.parent.mkdir(parents=True)
    np.savez_compressed(out, names=np.array(["a"]), imgs=np.zeros((1, 2, 2, 3), np.uint8), stamp=np.array("old"))
    data = out.read_bytes()
    out.write_bytes(data[: len(data) // 2] if damage == "truncated" else b"garbage")
    built = []
    monkeypatch.setattr(cir, "card_dir_stamp", lambda: "new")

    def build(path, stamp=None):
        built.append(stamp)
        cir._save(path, names=np.array(["a"]), imgs=np.zeros((1, 2, 2, 3), np.uint8), stamp=np.array(stamp))
        return 1

    monkeypatch.setattr(cir, "build", build)
    assert cir.ensure(out) == out and built == ["new"]
