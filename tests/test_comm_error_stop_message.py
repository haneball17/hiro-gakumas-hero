"""N295（12-09 MuMu 断网实测）：通信エラー 一直点不过去时，停机原因原来是「通信エラー 点了 10 次リトライ（40s）还在，停机（帧 None）」——
玩家看不懂该做什么，而且扫描 / 读首页数值这类没有对局记录的任务一律「帧 None」。现在说清是网络问题、让人检查网络后点「重试」，
画面存进任务目录 stop/。"""

from pathlib import Path
from types import SimpleNamespace as NS

from hiro.loop.errors import ResumeBlocked
from hiro.runtime import interrupts

import pytest

REAL = Path(__file__).with_name("fixtures") / "comm_error" / "m22-retry.png"


def _rt(frame, taps, clock):
    return NS(
        screen=NS(shot=lambda: frame),
        device=NS(tap=lambda x, y: taps.append((x, y))),
        sleep=lambda s: None,
        clock=lambda: clock["now"],
        session=None,
    )


def _drive_to_stop(frame, rt, clock):
    for _ in range(interrupts.COMM_RETRY_MAX):
        assert interrupts.comm(frame, rt) == "通信エラー：retry"
        clock["now"] += 4.0
    with pytest.raises(ResumeBlocked) as ei:
        interrupts.comm(frame, rt)
    return str(ei.value)


def test_real_frame_stop_message_and_frame_saved(tmp_path, monkeypatch):
    """实机帧（通信エラー + リトライ）：点满 COMM_RETRY_MAX 次停下；原因是人话、存了画面（任务目录 stop/）、不再出现「帧 None」。"""
    if not REAL.exists():
        pytest.skip("需要实机截图 comm_error/m22-retry.png")
    from hiro.runtime.frame import Frame

    import cv2

    job = tmp_path / "jobs" / "20261209-153306-94df"
    monkeypatch.setenv("HIRO_LIVE_DIR", str(job / "live"))  # 任务服务给每个任务设的实时画面目录
    frame = Frame(cv2.imread(str(REAL)), 0.0)
    taps, clock = [], {"now": 0.0}
    msg = _drive_to_stop(frame, _rt(frame, taps, clock), clock)
    assert len(taps) == interrupts.COMM_RETRY_MAX and all(abs(y - 1160) <= 15 for _, y in taps)  # 只点リトライ
    assert "连不上服务器" in msg and "检查网络" in msg and "「重试」" in msg
    assert "None" not in msg and "帧" not in msg and "截图在" in msg
    saved = list((job / "stop").glob("comm-*.jpg"))
    assert len(saved) == 1 and str(saved[0]) in msg


def test_no_job_dir_message_has_no_frame_clause(monkeypatch):
    """命令行直接跑（没有任务目录）：存不了画面，原因里就不提画面，不写「帧 None」。"""
    from tests.test_runtime import _comm_frame, runtime

    monkeypatch.delenv("HIRO_LIVE_DIR", raising=False)
    rt, _clock = runtime([_comm_frame()])
    rt.session = None
    for _ in range(interrupts.COMM_RETRY_MAX):
        interrupts.comm(rt.screen.shot(), rt)
    with pytest.raises(ResumeBlocked) as ei:
        interrupts.comm(rt.screen.shot(), rt)
    msg = str(ei.value)
    assert "连不上服务器" in msg and "None" not in msg and "截图在" not in msg


def test_save_stop_frame_bad_dir_returns_none(tmp_path):
    """存不下来（目录是个文件）返回 None，不盖掉停机原因。"""
    import numpy as np

    blocker = tmp_path / "job"
    blocker.write_text("x")
    assert (
        interrupts.save_stop_frame(np.zeros((4, 4, 3), np.uint8), "comm", {"HIRO_LIVE_DIR": str(blocker / "live")})
        is None
    )


def test_job_reason_drops_frame_path_and_is_not_truncated():
    """#521 review：原因里带长路径会超过 REASON_MAX 被截成「…」；路径按「（截图在 …）」写，任务原因里去掉，提示完整。"""
    from hiro.cli.jobs import REASON_MAX, failure_reason

    shot = (
        "C:\\Users\\someone\\AppData\\Roaming\\hiro-console\\jobs\\20261209-153306-94df\\stop\\comm-20261209-153345.jpg"
    )
    msg = (
        "游戏连不上服务器（通信エラー）：自动点了 10 次「リトライ」、40 秒还是失败，已停下。"
        f"请检查网络（Wi-Fi、代理或加速器），确认游戏能正常联网后点「重试」{interrupts._shot_note(shot)}"
    )
    why = failure_reason([f"停下：{msg}"])
    assert why is not None and why.endswith("后点「重试」") and len(why) <= REASON_MAX and "stop" not in why
