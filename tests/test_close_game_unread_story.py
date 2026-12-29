"""跑完关游戏（hiro.runtime.close_game）+ 未读剧情停下等人（hiro.runtime.unread_story）。不碰设备：命令和截图都是假的。"""

import subprocess
import sys

from hiro.loop import pause_flag, skip_settings
from hiro.runtime import close_game as cg
from hiro.runtime import unread_story as us

import pytest

MGR = r"C:\Program Files\Netease\MuMuPlayer\nx_main\MuMuManager.exe"


@pytest.mark.parametrize("v, want", [(None, "off"), ("", "off"), ("0", "off"), ("off", "off"), ("1", "emulator"), ("on", "emulator"),
                                     ("emulator", "emulator"), ("game", "game"), ("GAME", "game"), ("bogus", "off")])  # fmt: skip
def test_target(v, want):
    assert cg.target({} if v is None else {"HIRO_CLOSE_GAME": v}) == want


def test_mumu_emulator_uses_manager_shutdown():
    env = {
        "HIRO_DEVICE": "mumu",
        "HIRO_ADB_PATH": r"C:\Program Files\Netease\MuMuPlayer\nx_main\adb.exe",
        "HIRO_EMULATOR_INSTANCE": "2",
    }
    assert cg.commands("mumu", "emulator", env, exists=lambda p: p == MGR) == [[MGR, "control", "-v", "2", "shutdown"]]
    assert cg.commands("mumu", "game", env, exists=lambda p: p == MGR) == [
        [MGR, "control", "-v", "2", "app", "close", "-pkg", cg.PACKAGE]
    ]


def test_mumu_without_manager_falls_back_to_adb_force_stop():
    cmds = cg.commands("mumu", "emulator", {"HIRO_EMULATOR_INSTANCE": "1"}, exists=lambda p: False)
    assert cmds == [["adb", "-s", "127.0.0.1:16416", "shell", "am", "force-stop", cg.PACKAGE]]


def test_dmm_and_adb_commands():
    # 默认 gaku-autotools 走绑定实例优雅退出（不发 taskkill）；显式切回 dmm-win32 时走 taskkill
    assert cg.commands("dmm", "game", {}) == []
    assert cg.commands("dmm", "game", {"HIRO_DMM_BACKEND": "dmm-win32"}) == [["taskkill", "/f", "/im", "gakumas.exe"]]
    assert cg.commands("dmm", "emulator", {"HIRO_DMM_BACKEND": "dmm-win32"})[-1] == [
        "taskkill",
        "/f",
        "/im",
        "DMMGamePlayer.exe",
    ]
    ld = cg.commands("leidian", "emulator", {"HIRO_ADB": "127.0.0.1:5557", "HIRO_LDCONSOLE": "ld.exe"})
    assert ld == [
        ["adb", "-s", "127.0.0.1:5557", "shell", "am", "force-stop", cg.PACKAGE],
        ["ld.exe", "quit", "--index", "0"],
    ]
    assert cg.commands("maatools", "emulator", {}) == []

    scrcpy_cmds = cg.commands("scrcpy", "game", {"HIRO_DEVICE": "scrcpy", "HIRO_ADB": "R52W00TEST"})
    assert scrcpy_cmds == [
        ["adb", "-s", "R52W00TEST", "shell", "am", "force-stop", cg.PACKAGE],
        [sys.executable, "-m", "hiro.devices.scrcpy", "--close-session", "--no-close-app"],
    ]


@pytest.mark.parametrize("devices", ["", "A\tdevice\nB\tdevice\n"])
def test_scrcpy_close_without_unique_serial_only_releases_session(monkeypatch, caplog, devices):
    from hiro.devices import scrcpy_session

    monkeypatch.setattr(scrcpy_session, "find_active_session", lambda **_kw: None)
    monkeypatch.setattr(
        cg.subprocess,
        "run",
        lambda cmd, **_kw: subprocess.CompletedProcess(cmd, 0, "List of devices attached\n" + devices),
    )
    ran = []
    assert cg.close("game", env={"HIRO_DEVICE": "scrcpy"}, run=lambda cmd: ran.append(cmd) or 0) is False
    assert ran == [[sys.executable, "-m", "hiro.devices.scrcpy", "--close-session", "--no-close-app"]]
    assert "无法确定唯一的 scrcpy 设备" in caplog.text


@pytest.mark.parametrize("force_stop_code", [0, 1])
def test_scrcpy_close_requires_successful_force_stop(force_stop_code):
    ran = []

    def run(cmd):
        ran.append(cmd)
        return force_stop_code if "force-stop" in cmd else 0

    env = {"HIRO_DEVICE": "scrcpy", "HIRO_ADB": "TEST"}
    assert cg.close("game", env=env, run=run) is (force_stop_code == 0)
    assert ran == [
        ["adb", "-s", "TEST", "shell", "am", "force-stop", cg.PACKAGE],
        [sys.executable, "-m", "hiro.devices.scrcpy", "--close-session", "--no-close-app"],
    ]


def test_close_at_exit_respects_switch_and_parent():
    ran = []
    run = lambda c: ran.append(c) or 0  # noqa: E731
    assert not cg.close_at_exit(env={"HIRO_DEVICE": "dmm"}, run=run) and ran == []  # 开关没开
    assert not cg.close_at_exit(
        env={"HIRO_DEVICE": "dmm", "HIRO_CLOSE_GAME": "game", "HIRO_CLOSE_GAME_BY_PARENT": "1"}, run=run
    )
    assert ran == []  # play_game 的子进程不关
    assert cg.close_at_exit(
        env={"HIRO_DEVICE": "dmm", "HIRO_DMM_BACKEND": "dmm-win32", "HIRO_CLOSE_GAME": "game"}, run=run
    )
    assert ran == [["taskkill", "/f", "/im", "gakumas.exe"]]


# ---------------------------------------------------------------- 未读剧情
DIALOG = ["スキップ確認", "未読のコミュです", "スキップしますか？", "キャンセル", "決定"]
COMMU = ["ログ", "AUTO", "SKIP", "早送り"]
HOME = ["プロデュース", "ホーム"]


def test_detectors():
    assert us.is_unread_dialog(DIALOG) and not us.is_unread_dialog(COMMU)
    assert us.is_commu(COMMU) and not us.is_commu(HOME)


class Rig:
    def __init__(self, tmp_path, screens, *, delete_at=None, mode="stop", timeout="60"):
        self.env = {
            "HIRO_UNREAD_STORY": mode,
            "HIRO_UNREAD_TIMEOUT_S": timeout,
            "HIRO_WAIT_FILE": str(tmp_path / "wait.txt"),
        }
        self.screens, self.delete_at, self.t, self.calls, self.notes = list(screens), delete_at, 0.0, [], []
        us._allow_until[0] = 0.0

    def sleep(self, s):
        self.t += s
        if self.delete_at is not None and self.t >= self.delete_at:
            us.wait_file(self.env).unlink(missing_ok=True)

    def texts(self):
        return self.screens.pop(0) if len(self.screens) > 1 else self.screens[0]

    def run(self):
        return us.handle(cancel=lambda: self.calls.append("cancel"), confirm=lambda: self.calls.append("confirm"), texts=self.texts,
                         sleep=self.sleep, clock=lambda: self.t, close=lambda what, why: self.calls.append(("close", what)),
                         notifier=lambda t, b: self.notes.append(t), env=self.env)  # fmt: skip


def test_skip_mode_confirms_like_before(tmp_path):
    r = Rig(tmp_path, [COMMU], mode="skip")
    assert r.run() == "skipped" and r.calls == ["confirm"] and r.notes == []


def test_stop_waits_until_user_deletes_file_then_allows_skip(tmp_path):
    r = Rig(tmp_path, [COMMU], delete_at=30)
    assert r.run() == "user"
    assert r.calls == ["cancel"] and r.notes and not us.wait_file(r.env).exists()
    assert us.allow_skip(r.t + 1) and not us.allow_skip(r.t + us.ALLOW_SKIP_S + 1)
    assert r.run() == "skipped" and r.calls[-1] == "confirm"  # 你同意跳过后，下一个未读确认框按「決定」


def test_stop_resumes_when_story_page_is_gone(tmp_path):
    r = Rig(tmp_path, [COMMU, COMMU] + [HOME] * us.LEFT_POLLS)
    assert r.run() == "left" and r.calls == ["cancel"] and not us.wait_file(r.env).exists()


def test_stop_timeout_closes_emulator_and_raises(tmp_path):
    r = Rig(tmp_path, [COMMU], timeout="60")
    with pytest.raises(us.UnreadStoryTimeout):
        r.run()
    assert r.calls == ["cancel", ("close", "emulator")] and r.t >= 60
    assert "已关闭游戏" in us.wait_file(r.env).read_text(encoding="utf-8")


def test_timeout_uses_close_game_target(tmp_path):
    r = Rig(tmp_path, [COMMU], timeout="30")
    r.env["HIRO_CLOSE_GAME"] = "game"
    with pytest.raises(us.UnreadStoryTimeout):
        r.run()
    assert r.calls[-1] == ("close", "game")


def test_wait_counts_as_pause(tmp_path):
    seen = []
    r = Rig(tmp_path, [COMMU], delete_at=6)
    orig = r.sleep
    r.sleep = lambda s: (seen.append(pause_flag.paused()), orig(s))
    r.run()
    assert seen and all(seen) and not pause_flag.paused()


def test_skip_settings_stop_mode_turns_unread_fast_forward_off():
    boxes = [("コミュ早送り設定", 1, (200, 300, 520, 340)), ("コミュを早送りする", 1, (100, 500, 400, 540)),
             ("未読コミュでも早送りする", 1, (100, 700, 420, 740)), ("ON", 1, (580, 700, 640, 740)), ("決定", 1, (450, 1100, 560, 1150))]  # fmt: skip
    assert skip_settings.read(boxes, stop_story=False)["off"] == []  # 平常：ON 就不动
    assert skip_settings.read(boxes, stop_story=True)["off"] == [(610, 720)]  # stop：要 OFF，点一下
    perf = [("【プロデュース】演出スキップ設定", 1, (100, 200, 600, 240)), ("サポートイベントの", 1, (60, 400, 300, 430)),
            ("OFF", 1, (580, 400, 640, 440)), ("決定", 1, (450, 1100, 560, 1150))]  # fmt: skip
    assert skip_settings.read(perf, stop_story=False)["off"] == [(610, 420)]
    assert skip_settings.read(perf, stop_story=True)["off"] == []  # stop：跳剧情类开关不动


def test_flag_watcher_does_not_end_a_hold(tmp_path):
    """11-20 DMM 实测：等未读剧情时录屏看守看到「在暂停、但没有旗标」就当录屏恢复了，把等人的时间又算回看门狗。"""
    calls = []
    flow = type(
        "F", (), {"request_pause": lambda s: calls.append("pause"), "request_resume": lambda s: calls.append("resume")}
    )()
    w = pause_flag.Watcher(flow, flag=tmp_path / "none.flag")
    with pause_flag.hold():
        w.tick()
        assert pause_flag.paused() and calls == []
    assert not pause_flag.paused()


def test_dialog_text_ignores_bar_and_other_regions():
    items = [("麻央", 880), ("みんな、今日もよろしくね。", 960), ("ログ", 1220), ("AUTO", 1220), ("SKIP", 1220), ("早送り", 1220),
             ("プロデュースコミュ", 60)]  # fmt: skip
    assert us.dialog_text(items) == "麻央みんな、今日もよろしくね。"
    assert not us._changed("麻央みんな、今日もよろしくね。", "麻央みんな、今日もよろしくね")  # OCR 差一个字不算推进


def test_idle_timer_resets_while_story_advances(tmp_path):
    """剧情在推进（剧情框文字在变）就不关；停在同一句 60 秒才关。画面动态（人物待机、风）不影响：只看文字。"""
    says = ["おはよう", "今日もレッスン頑張ろう", "プロデューサー、見てて", "ふふっ、ありがとう", "次はダンスだね",
            "少し休憩しようか", "うん、大丈夫", "まだまだいけるよ", "本番が楽しみ", "それじゃあ、また明日"]  # fmt: skip
    lines = [[("麻央", 880), (t, 960), ("SKIP", 1220), ("早送り", 1220)] for t in says]
    screens = [lines[i // 4] for i in range(40)] + [lines[9]]  # 每 4 次（12 秒）换一句，换到最后一句后不动
    r = Rig(tmp_path, screens, timeout="60")
    with pytest.raises(us.UnreadStoryTimeout):
        r.run()
    assert r.t >= 40 * us.POLL_S - 12 + 60  # 最后一次换句之后又等满 60 秒
    assert r.calls[-1] == ("close", "emulator")


def test_translated_story_bar_still_counts_as_story():
    """汉化插件（用户 11-20：不重启就能开关）把底栏译成中文：照样认成剧情页。"""
    assert us.is_commu(["日志", "自动", "跳过", "快进"])
    assert not us.is_game_page(["日志", "自动", "跳过", "快进"])


def test_chinese_ui_after_story_does_not_resume(tmp_path):
    """剧情结束了但汉化还开着（中文界面，程序看不懂）：不继续操作，接着等；剧情框文字不动 60 秒就关游戏。"""
    chinese_home = ["制作", "主页", "体力回复", "商店"]
    r = Rig(tmp_path, [COMMU, chinese_home], timeout="60")
    with pytest.raises(us.UnreadStoryTimeout):
        r.run()


def test_turning_translation_off_resumes(tmp_path):
    chinese_home = ["制作", "主页", "商店"]
    r = Rig(tmp_path, [COMMU, chinese_home, chinese_home] + [HOME] * us.LEFT_POLLS, timeout="60")
    assert r.run() == "left"


def test_center_pos():
    from hiro.devices.win_window import center_pos

    assert center_pos(600, 1100, (0, 0, 1920, 1040)) == (660, 0)
    assert center_pos(400, 800, (0, 0, 1920, 1040)) == (760, 120)
    assert center_pos(2000, 1200, (100, 50, 1920, 1040)) == (100, 50)  # 放不下：贴左上角


def test_dmm_pause_centers_game_window(tmp_path, monkeypatch):
    from hiro.devices import win_window

    moved = []
    monkeypatch.setattr(win_window, "center", lambda title=win_window.WINDOW_TITLE: moved.append(1) or (1, 2))
    monkeypatch.setattr(us.sys, "platform", "win32")
    r = Rig(tmp_path, [COMMU], delete_at=3)
    r.env["HIRO_DEVICE"] = "dmm"
    r.run()
    assert moved == [1]
    r2 = Rig(tmp_path, [COMMU], delete_at=3)
    r2.env["HIRO_DEVICE"] = "mumu"
    r2.run()
    assert moved == [1]  # 模拟器不挪


def test_story_ending_into_exam_resumes(tmp_path):
    """11-20 DMM：第 2 回 選抜試験 的开场剧情看完直接进考试（Now loading → 开始页「スター性:達成…」），
    以前认不出是游戏页面，干等 60 秒关了游戏。"""
    loading, exam = ["第2回", "Now loading"], ["`229スター性:達成12744507%", "1H"]
    r = Rig(tmp_path, [COMMU, loading] + [exam] * us.LEFT_POLLS, timeout="60")
    assert r.run() == "left" and r.calls == ["cancel"]


def test_kana_heavy_page_counts_but_chinese_does_not():
    assert us.is_game_page(["実力は十分ですね。好成績を狙うには"])  # 没有关键词，但假名多、没有简体字
    assert not us.is_game_page(["表送情感的歌曲", "理解得根快", "我根期待"])
    assert not us.is_game_page(COMMU)


def _landscape(items):
    s = us.Screen(items)
    s.portrait = False
    return s


def test_in_story_live_does_not_time_out_or_resume(tmp_path):
    """剧情里插的 LIVE（横屏、没有底栏，字幕里一堆假名）：不计空闲、也不当成回到游戏（用户 11-21）。"""
    live = _landscape(["きらきらひかるステージのうえで", "作詞 なにがし"])
    r = Rig(tmp_path, [COMMU] + [live] * 60 + [HOME] * us.LEFT_POLLS, timeout="60")
    assert r.run() == "left" and r.t > 180  # LIVE 播了 3 分钟也没关游戏


def test_portrait_cutscene_without_bar_does_not_time_out(tmp_path):
    cut = ["……"]
    r = Rig(tmp_path, [COMMU] + [cut] * 40 + [COMMU] * 30, timeout="60")
    with pytest.raises(us.UnreadStoryTimeout):
        r.run()
    assert r.t >= 40 * us.POLL_S + 60  # 过场播完回到剧情页后才开始计 60 秒


def test_cutscene_forever_still_times_out(tmp_path):
    r = Rig(tmp_path, [COMMU] + [_landscape(["…"])], timeout="60")
    with pytest.raises(us.UnreadStoryTimeout):
        r.run()
    assert us.PLAYING_MAX_S + 60 <= r.t <= us.PLAYING_MAX_S + 60 + 2 * us.POLL_S


def test_runtime_skip_confirm_goes_to_unread_story_when_stopping(monkeypatch):
    """review #13：新主循环（HIRO_RUNTIME=own）里「スキップ確認」原来直接点決定；stop 时要交给 unread_story.handle。"""
    from types import SimpleNamespace as NS

    from hiro.runtime import scenes

    called = []
    monkeypatch.setattr(us, "handle", lambda **kw: called.append(sorted(kw)) or "left")
    frame = NS(texts=[NS(text="スキップ確認"), NS(text="未読のコミュです")])
    rt = NS(session=None, screen=NS(shot=lambda: NS(img=None)), device=NS(tap=lambda x, y: None), sleep=lambda s: None)
    monkeypatch.setenv("HIRO_UNREAD_STORY", "stop")
    assert scenes.first_run_settings(rt, frame) is True and called and "cancel" in called[0]
    called.clear()
    monkeypatch.setenv("HIRO_UNREAD_STORY", "skip")
    monkeypatch.setattr(scenes, "screen_texts", lambda img: [])
    scenes.first_run_settings(rt, frame)
    assert called == []  # skip：照旧走一次性设置框（点決定），不等人


def test_run_hif_does_not_close_game_per_segment():
    """review #13：单段 run_hif 不关游戏（初星助手把选拔、本战拆成两个任务；DMM 关了拉不起来）。只有 play_game 整局结束关。"""
    import inspect

    import hiro.run_hif as rh

    assert "close_game" not in inspect.getsource(rh)


def test_taskkill_not_found_counts_as_closed(monkeypatch):
    """#123 review：游戏本来就不在时 taskkill 返回 128，算关好了（原来当成失败、提示要管理员）。"""

    class R:
        def __init__(self, code):
            self.returncode, self.stdout, self.stderr = code, "", "ERROR: The process not found."

    monkeypatch.setattr(subprocess, "run", lambda *a, **k: R(128))
    assert cg._run(["taskkill", "/f", "/im", "gakumas.exe"]) == 0
    monkeypatch.setattr(subprocess, "run", lambda *a, **k: R(1))
    assert cg._run(["taskkill", "/f", "/im", "gakumas.exe"]) == 1
    assert cg._run(["adb", "shell", "x"]) == 1


def test_no_close_commands_on_playcover():
    """Mac（PlayCover）没有关游戏的办法：commands 为空，game close 报「这个平台不能自动关游戏」。"""
    assert cg.commands("maatools", "game") == []


def test_game_close_refuses_while_stopping(monkeypatch):
    """CodeRabbit #197：任务停止中（还没退出）也不关游戏。"""
    from hiro.cli import client, cmd_run
    from hiro.cli.registry import CliError

    import pytest

    for state in ("running", "stopping"):
        monkeypatch.setattr(client, "data", lambda what, s=state: {"current": {"state": s}})
        with pytest.raises(CliError, match="有任务在跑"):
            cmd_run._game_close({})


def _paged(items, page):
    s = us.Screen(items)
    s.page = page
    return s


def test_kanji_only_game_page_recognized_by_classifier_resumes(tmp_path):
    """11-28 DMM：剧情后是「活動支給」页，只有汉字（活動支給 / 審査基準），文字判不出，当成过场干等。
    主循环判页认得出（ALLOWANCE）就算回到游戏；黑屏加载 / 剧情页不算。"""
    allowance = ["活動支給", "審査基準", "30/33", "270"]
    assert not us.is_game_page(allowance)
    r = Rig(tmp_path, [COMMU, _paged(["…"], "LOADING"), _paged(allowance, "ALLOWANCE"), _paged(allowance, "ALLOWANCE")],
            timeout="60")  # fmt: skip
    assert r.run() == "left" and r.t <= 5 * us.POLL_S
    r = Rig(tmp_path, [COMMU] + [_paged(["…"], "LOADING")] * 10 + [_paged(COMMU, "commu")] * 30, timeout="60")
    with pytest.raises(us.UnreadStoryTimeout):  # 加载 / 剧情页名不算回到游戏
        r.run()


def test_read_screen_records_page_name(monkeypatch):
    import numpy as np

    monkeypatch.setattr("hiro.vision.ocr.screen_texts", lambda img: [])

    img = np.zeros((1280, 720, 3), np.uint8)
    s = us.read_screen(img, lambda im: type("Hit", (), {"name": "ALLOWANCE"})())
    assert s.page == "ALLOWANCE" and s.portrait
    assert us.read_screen(img).page is None


def test_classifier_page_with_story_bar_is_still_story(tmp_path):
    """判页把剧情帧认成别的页（选项框等），但剧情底栏还在：不算回到游戏。"""
    odd = _paged(COMMU, "EVENT_CHOICE")
    r = Rig(tmp_path, [COMMU] + [odd] * 30, timeout="60")
    with pytest.raises(us.UnreadStoryTimeout):
        r.run()


# ---------------------------------------------------------------- 授業开场（12-16 用户：只是系统提示，不该当剧情停下）
def _box(text, x, y):
    from types import SimpleNamespace as NS

    return NS(text=text, rect=NS(center=NS(x=x, y=y)))


def test_lesson_intro_detected_by_top_left_tab_only():
    """授業开场左上页签只写「授業」（前面偶尔多一个图标读成的单字）；真剧情是「親愛度 第N話」「プロデュースコミュ」等。
    12-16 本机 100 多张未读剧情帧离线核对：「授業」只出现在授業开场。"""
    assert us.is_lesson_intro([_box("圆", 40, 60), _box("授業", 120, 60), _box("ログ", 400, 1200)])
    assert us.is_lesson_intro([_box("授 業", 110, 58)])
    assert not us.is_lesson_intro([_box("親愛度", 80, 40), _box("第32話", 80, 80)])
    assert not us.is_lesson_intro([_box("プロデュースコミュ", 120, 40), _box("試験の結果は...", 120, 80)])
    assert not us.is_lesson_intro([_box("授業", 360, 1000)])  # 台词里的「授業」不算


LINE1 = COMMU + [("本戦前とっても重要", 1000)]
LINE2 = COMMU + [("アイドルのコンディション維持", 1000)]
STUDY = ["ビジュアルレッスンの基礎", "ライブとビジュアルの関係", "最新の体型維持法", "トラブル追加", "早送り"]


class IntroRig(Rig):
    def __init__(self, tmp_path, screens, *, intro=True, **kw):
        super().__init__(tmp_path, screens, **kw)
        self.intro = intro

    def run(self):
        return us.handle(cancel=lambda: self.calls.append("cancel"), confirm=lambda: self.calls.append("confirm"), texts=self.texts,
                         sleep=self.sleep, clock=lambda: self.t, close=lambda what, why: self.calls.append(("close", what)),
                         notifier=lambda t, b: self.notes.append(t), env=self.env,
                         intro=lambda: self.intro, advance=lambda: self.calls.append("advance"))  # fmt: skip


def test_lesson_intro_that_ends_after_one_tap_does_not_pause(tmp_path):
    """授業开场：点キャンセル后再点一下台词框，剧情就没了（进了授業三选一）→ 不是剧情，不写等人文件、不通知，接着跑。"""
    r = IntroRig(tmp_path, [LINE1, STUDY])
    assert r.run() == "intro"
    assert r.calls == ["cancel", "advance"] and r.notes == [] and not us.wait_file(r.env).exists()


def test_lesson_intro_with_next_line_pauses_like_a_story(tmp_path):
    """点一下后进了下一句：为保险起见照常当剧情停下通知（只多点了这一下）。"""
    r = IntroRig(tmp_path, [LINE1, LINE2], delete_at=30)
    assert r.run() == "user"
    assert r.calls == ["cancel", "advance"] and r.notes


def test_lesson_intro_unclear_after_tap_pauses(tmp_path):
    """点一下后一直认不出（还是同一句、过场黑屏）：按剧情停下通知，不猜。"""
    r = IntroRig(tmp_path, [LINE1, LINE1], delete_at=30)
    assert r.run() == "user" and r.notes


def test_real_story_is_not_tapped(tmp_path):
    """不是授業开场（真剧情）：只点キャンセル，不多点一下（不跳过第一句）。"""
    r = IntroRig(tmp_path, [LINE1], intro=False, delete_at=30)
    assert r.run() == "user"
    assert r.calls == ["cancel"] and r.notes


def test_lesson_intro_tab_merged_with_icon():
    """OCR 偶尔把页签图标和字读成一个框（「签授業」）。"""
    assert us.is_lesson_intro([_box("签授業", 100, 60)])
    assert not us.is_lesson_intro([_box("授業の前に", 100, 60)])


def test_lesson_intro_single_frame_without_bar_does_not_count(tmp_path):
    """review #1：点完一帧漏读了剧情底栏（台词假名多）不算结束，要连续 INTRO_SURE 帧都是游戏页。"""
    glitch = [("アイドルのコンディションを維持しましょう", 1000)]
    r = IntroRig(tmp_path, [LINE1, glitch, LINE1], delete_at=30)
    assert r.run() == "user" and r.notes


def test_lesson_intro_dialog_still_open_does_not_tap(tmp_path):
    """review #2：キャンセル没点上（确认框还在）时不多点台词框，照常等人。"""
    r = IntroRig(tmp_path, [DIALOG + COMMU] * 5 + [COMMU], delete_at=30)  # 等底栏的窗口里框一直在
    assert r.run() == "user" and "advance" not in r.calls and r.notes


def test_lesson_intro_waits_for_story_bar_after_cancel(tmp_path):
    """review 2-#2：点完キャンセル那一帧剧情底栏还没淡入，等一会儿认出来再点，不直接当剧情通知。"""
    r = IntroRig(tmp_path, [[("本戦前とっても重要", 1000)], LINE1, STUDY])
    assert r.run() == "intro" and r.calls == ["cancel", "advance"] and r.notes == []


def test_lesson_intro_check_error_still_pauses(tmp_path):
    """#654 CodeRabbit：判授業开场的截图 / OCR 出了普通异常，原来整个 handle 抛出去，跳过通知、等人文件和等待。
    现在当成不是授業开场：不多点，照常通知等人。设备没了（DeviceError）照样往外抛。"""
    from hiro.devices.base import DeviceError

    def boom(exc):
        def f():
            raise exc

        return f

    r = IntroRig(tmp_path, [LINE1], delete_at=30)
    r.intro = None
    r.run = lambda: us.handle(cancel=lambda: r.calls.append("cancel"), confirm=lambda: None, texts=r.texts, sleep=r.sleep,
                              clock=lambda: r.t, close=lambda what, why: None, notifier=lambda t, b: r.notes.append(t), env=r.env,
                              intro=boom(ValueError("ocr")), advance=lambda: r.calls.append("advance"))  # fmt: skip
    assert r.run() == "user"
    assert r.calls == ["cancel"] and r.notes
    us._allow_until[0] = 0.0  # 删等人文件开的「随后按決定」窗口：清掉，下一次照常走等人
    with pytest.raises(DeviceError):
        us.handle(cancel=lambda: None, confirm=lambda: None, texts=r.texts, sleep=r.sleep, clock=lambda: r.t,
                  close=lambda what, why: None, notifier=lambda t, b: None, env=r.env,
                  intro=boom(DeviceError("gone")), advance=lambda: None)  # fmt: skip
