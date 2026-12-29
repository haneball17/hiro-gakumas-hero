"""离线任务入口加载 Hosted 词典。设备只提供合成图，OCR 使用固定读数。"""

from __future__ import annotations

import json
from types import SimpleNamespace

from hiro.contracts.localization import MatchStatus
from hiro.runtime import play
from hiro.vision import localify_dict, ocr, pages

import numpy as np
import pytest

pytestmark = pytest.mark.play_free

TITLE = "本次榜单"
IMAGE = np.zeros((1280, 720, 3), np.uint8)


def hosted(root, translations):
    data = root / "GakuLoader/PluginData/gakumas.localify"
    path = data / "base/genericTrans/default.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(translations), encoding="utf-8")
    index = {"schemaVersion": 1, "textPacks": [{"path": "base", "version": "1"}]}
    (data / "resource-index.json").write_text(json.dumps(index), encoding="utf-8")
    return path


def build(device):
    args = SimpleNamespace(no_llm=True, llm=None, main_attr="Vo", exams_done=0, mode="qualify", idol=None)
    return play.build(args, None, device)[1]


@pytest.fixture
def device(tmp_path, monkeypatch):
    monkeypatch.setenv("HIRO_DMM_LOCALE", "zh-CN")
    monkeypatch.setenv("HIRO_LOCALIFY_ROOT", str(tmp_path))
    monkeypatch.delenv("HIRO_DMM_GAME_DIR", raising=False)
    monkeypatch.setattr(
        ocr,
        "ocr_boxes",
        lambda *a, **kw: [
            (TITLE, 0.87, (110, 150, 290, 210)),
            ("1,234Pt", 0.94, (360, 380, 520, 420)),
            ("ジュエル", 0.99, (120, 610, 220, 640)),
        ],
    )
    yield SimpleNamespace(name="offline", screenshot=lambda: IMAGE)
    localify_dict.set_active_dictionary(None)


def test_hif_build_configures_hosted(device, monkeypatch, tmp_path):
    calls = []
    original = localify_dict.configure_hosted_dictionary

    def record(*args, **kwargs):
        calls.append((args, kwargs))
        return original(*args, **kwargs)

    monkeypatch.setattr(localify_dict, "configure_hosted_dictionary", record)
    rt = build(device)
    assert (rt.locale, len(calls)) == ("zh-CN", 1)
    assert localify_dict.active_dictionary() is None


def test_page_reader_and_session_boundaries(device, tmp_path, monkeypatch):
    hosted(tmp_path, {"現在順位": TITLE})
    rt = build(device)
    shot = rt.screen.shot()
    hit = shot.localized_texts[0]
    assert (hit.jp_label, hit.raw_text, hit.rect, hit.conf) == ("現在順位", TITLE, (110, 150, 290, 210), 0.87)
    assert shot.boxes[-1][0] == "ジュエル"
    page, data = pages.classify_page(shot.img, locale=rt.locale)
    assert page == "HIF_FINALS_RANKING"
    assert data["entries"][0]["score"] == 1234
    hosted(tmp_path, {"現在順位": TITLE, "破棄": TITLE})
    new = build(device)
    assert new.screen.shot().localized_texts[0].status == MatchStatus.AMBIGUOUS
    assert pages.classify_page(shot.img, locale=new.locale) is None
    assert rt.screen.shot().localized_texts[0].status == MatchStatus.UNKNOWN
    file = hosted(tmp_path, {"現在順位": TITLE})
    assert build(device).screen.shot().localized_texts[0].is_unique
    file.write_bytes(b"\xff")
    assert build(device).screen.shot().localized_texts[0].status == MatchStatus.UNKNOWN
    hosted(tmp_path, {"現在順位": TITLE})
    assert build(device).screen.shot().localized_texts[0].is_unique
    monkeypatch.delenv("HIRO_LOCALIFY_ROOT")
    assert build(device).screen.shot().localized_texts[0].status == MatchStatus.UNKNOWN
    device.install_dir = str(tmp_path)
    assert build(device).screen.shot().localized_texts[0].is_unique
    monkeypatch.setenv("HIRO_DMM_LOCALE", "ja")
    monkeypatch.setattr(
        localify_dict.LocalifyDictionary, "load_hosted", lambda *a, **kw: pytest.fail("日文读取中文资源")
    )
    ja = build(device)
    assert ja.locale == "ja"
    assert ja.screen.shot().localized_texts[0].status == MatchStatus.UNKNOWN
    assert localify_dict.active_dictionary(locale="zh-CN") is None


@pytest.mark.parametrize("mode", ["hajime", "nia_sample", "tower_play", "tops_play", "daily"])
def test_other_task_entry_points(device, tmp_path, monkeypatch, mode):
    from hiro import contracts, devices, formation_env
    from hiro.brain import guides
    from hiro.daily import make_runtime
    from hiro.devices import active
    from hiro.runtime import hajime, nia_sample, tops_play, tower_play

    hosted(tmp_path, {"現在順位": TITLE})
    monkeypatch.setenv("HIRO_HOME", str(tmp_path))
    monkeypatch.setattr(devices, "open_device", lambda: device)
    monkeypatch.setattr(devices, "device_name", lambda *a, **kw: "offline")
    monkeypatch.setattr(tower_play, "idol_code", lambda _name: None)
    monkeypatch.setattr(guides, "refresh_if_stale", lambda: None)
    monkeypatch.setattr(formation_env, "apply_formation_plan", lambda *a, **kw: None)
    device.connect = device.close = lambda: None
    device.alive = lambda: True
    args = SimpleNamespace(
        no_llm=True,
        llm=None,
        main_attr="Vo",
        idol=None,
        command="new",
        out=tmp_path / "out",
        difficulty="pro",
        final_rank=None,
        trace="offline",
        support_set=1,
        memory_set=1,
        idol_name="広",
        layers=1,
        resume_job=None,
        scratch_dir=str(tmp_path / "tops"),
        max_runs=1,
        target_grade=3,
        desktop=False,
        tops_route="auto",
        tops_takeover=False,
    )
    writer = contracts.TraceWriter
    monkeypatch.setattr(contracts, "TraceWriter", lambda **kw: writer(root=tmp_path, **kw))

    class Built(Exception):
        pass

    def check(rt):
        if rt is None:
            return
        assert rt.locale == "zh-CN"
        assert rt.screen.shot().localized_texts[0].jp_label == "現在順位"
        raise Built

    events = []
    if mode == "tops_play":

        def prepare(dev, *, owner_prefix):
            assert dev is device
            events.append(owner_prefix)
            return SimpleNamespace(release=lambda: events.append("release"))

        monkeypatch.setattr(devices, "prepare_task_device", prepare)
    monkeypatch.setattr(active, "use", check)
    with pytest.raises(Built):
        if mode == "daily":
            check(make_runtime(device))
        else:
            entry = {"hajime": hajime, "nia_sample": nia_sample, "tower_play": tower_play, "tops_play": tops_play}
            entry[mode].run(args)
    if mode == "tops_play":
        assert events == ["tops", "release"]


def test_guard_blocks_stale_or_wrong_dictionary(device, tmp_path, monkeypatch):
    from hiro.runtime.guard import DangerBlocked
    from hiro.vision.region_cache import RegionCache

    path = hosted(tmp_path, {"現在順位": TITLE})
    writes = []
    device.tap = lambda x, y: writes.append((x, y))
    rt = build(device)
    cache = RegionCache()
    epoch = rt.screen.resource_epoch
    assert ocr.screen_localized_texts(IMAGE, epoch=epoch, cache=cache)[0].is_unique
    path.write_text("{}", encoding="utf-8")
    with pytest.raises(DangerBlocked):
        rt.device.tap(400, 150)
    assert ocr.screen_localized_texts(IMAGE, epoch=epoch, cache=cache)[0].status == MatchStatus.UNKNOWN
    hosted(tmp_path, {"現在順位": TITLE})
    device.install_dir = tmp_path / "other"
    hosted(device.install_dir, {"現在順位": TITLE})
    other = build(device)
    assert other.screen.shot().localized_texts[0].status == MatchStatus.UNKNOWN
    with pytest.raises(DangerBlocked):
        other.device.tap(400, 150)
    assert not writes


@pytest.mark.parametrize(
    "translations", [{"破棄": TITLE}, {"現在順位": TITLE, "決定": TITLE}, {"common.cancel": TITLE}]
)
def test_guard_rejects_dictionary_conflict(device, tmp_path, monkeypatch, translations):
    from hiro.runtime.guard import TAP_ROI, DangerBlocked

    hosted(tmp_path, translations)
    dx, dy = TAP_ROI
    monkeypatch.setattr(ocr, "ocr_boxes", lambda *a, **kw: [(TITLE, 0.99, (dx - 20, dy - 15, dx + 20, dy + 15))])
    writes = []
    device.tap = lambda x, y: writes.append((x, y))
    with pytest.raises(DangerBlocked):
        build(device).device.tap(300, 600)
    assert not writes


@pytest.mark.parametrize("name", ["adb", "scrcpy", "maatools"])
def test_non_dmm_runtime_ignores_chinese_settings(device, name):
    device.name = name
    rt = build(device)
    assert rt.locale == "ja"
    assert rt.screen.resource_epoch is None
