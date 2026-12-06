"""N184（12-03 Mac 第 40 张花海咲季 25 层）：自己那列是红底，判页 is_tower_exam 只认青色，认不出偶像之路考试页；
画面被 KAA 模板判成 EXAM、偶像之路没有这一页的处理器，62 秒没操作停机（23 / 24 层是舞台蓝光碰巧让青色过线才认出）。
偶像之路流程里：EXAM 页有「残りターン」+ 6 人名次条白框认得出自己那列 → 当偶像之路考试打。"""

from pathlib import Path
from types import SimpleNamespace as NS

from hiro.runtime import tower_play as tp
from hiro.runtime.loop import DONE, STAY
from hiro.runtime.tower import TowerRun

import pytest

FIX = Path(__file__).parent / "fixtures" / "tower"


def _img(name):
    import cv2

    path = FIX / name
    if not path.exists():
        pytest.skip(f"需要实机截图 tests/fixtures/tower/{name}")
    return cv2.imread(str(path))


def test_red_column_start_frame_is_tower_exam_in_run():
    from hiro.vision import tower

    img = _img("exam-rank1-red-start-mac-20261203.jpg")
    assert not tower.is_tower_exam(img)  # 全局判页照旧只认青色（初 LEGEND 的考试页不能判成偶像之路）
    assert tower.is_tower_exam_in_run(img)


def test_tower_runner_plays_exam_page(tmp_path, monkeypatch):
    monkeypatch.setenv("HIRO_TOWER_CACHE", str(tmp_path / "cache"))
    p = tp.TowerPlay(NS(), TowerRun("t"), idol_name="花海咲季", layers=1, loadout_path=tmp_path / "lo.json")
    called = []
    monkeypatch.setattr(p, "on_exam", lambda rt, f, hit: called.append(hit.name) or DONE)
    h = p.handlers()["EXAM"]
    rt = NS(advance=lambda rt, f, hit: False)
    assert h(rt, NS(img=_img("exam-rank1-red-start-mac-20261203.jpg")), NS(name="EXAM")) is DONE
    assert called == ["EXAM"]


def test_non_tower_exam_page_falls_back(tmp_path, monkeypatch):
    import numpy as np

    monkeypatch.setenv("HIRO_TOWER_CACHE", str(tmp_path / "cache"))
    p = tp.TowerPlay(NS(), TowerRun("t"), idol_name="花海咲季", layers=1, loadout_path=tmp_path / "lo.json")
    monkeypatch.setattr(p, "on_exam", lambda *a: pytest.fail("不是偶像之路考试页"))
    h = p.handlers()["EXAM"]
    rt = NS(advance=lambda rt, f, hit: False)
    assert h(rt, NS(img=np.zeros((1280, 720, 3), np.uint8)), NS(name="EXAM")) is STAY
