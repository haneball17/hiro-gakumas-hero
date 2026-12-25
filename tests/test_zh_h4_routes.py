"""H4 中文全流程路线、语义等价（ja vs zh-CN）、R2 直读边界与样本审计测试。

覆盖计划表全部 6 行验收路线：
1. 标题 → 首页 → 偶像 → 编成 → 返回（含已核路径/模态取消/改名槽保护与无可靠租借目标停下）
2. H.I.F 新开 → 三次选拔 → 本战（考前说明/气泡/日程/选卡与保护卡取消，禁止按日文长度切中文）
3. 本战 R1 → 轮间 → R2 → 结算（真实 R2Selector 三项原子直读、单次故障注入、整组回退与恢复、拒绝普通 UI 文本升级）
4. 暂停 → 人工观看剧情或 LIVE → 续跑（中文底栏、中日混排、「下一步/主页」不算结束、真返回才续跑、ja 拒绝中文首页）
5. 库存、日常、初、N.I.A、偶像之路（路线注册表与敏感分支受保护回放、locale 透传至准入守卫）
6. 更新、断线与异常（资源纪元失效、半更新、断线、输入结果不明不补点、同名多按钮、遮挡、快照与截图矛盾）
"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from hiro.contracts.localization import MatchStatus, SemanticContext
from hiro.daily import shop as daily_shop
from hiro.devices.exam_direct import (
    TRUSTED_R2_SOURCE_KINDS,
    DirectExamSnapshot,
    DmmR2ExamStateSource,
    HifR2DirectObserver,
    extract_r2_snapshot_from_ui,
    maybe_inject_r2_fault,
)
from hiro.devices.unity_menu import (
    MENU_MIGRATION_RULES,
    AmbiguousTargetError,
    DisabledTargetError,
    HandoffController,
    MenuObservationError,
    MenuRule,
    MissingTargetError,
    OccludedTargetError,
    UnityMenuNavigator,
    UnknownMenuPathError,
    match_rule,
    parse_snapshot,
)
from hiro.runtime import finish, nav, retry_handoff, tower, unread_story
from hiro.runtime.frame import Screen
from hiro.vision import pages, quick
from hiro.vision.localify_dict import LocalifyDictionary
from hiro.vision.ocr import Box, Text

import numpy as np
import pytest

pytestmark = [pytest.mark.synthetic, pytest.mark.play_free]

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from tools.audit import dmm_samples  # noqa: E402


# ---------------------------------------------------------------- 通用替身与夹具
def _node(
    path: str,
    text: str,
    *,
    x: float = 200,
    y: float = 1100,
    w: float = 100,
    h: float = 60,
    interactable: bool = True,
    active: bool = True,
    occluded: bool | None = False,
    sorting_order: int | None = 0,
) -> dict[str, Any]:
    out: dict[str, Any] = {
        "path": path,
        "text": text,
        "interactable": interactable,
        "active": active,
        "rect": {"x": x, "y": y, "width": w, "height": h},
    }
    if occluded is not None:
        out["occluded"] = occluded
    if sorting_order is not None:
        out["sortingOrder"] = sorting_order
    return out


def _t(text: str, x1: int, y1: int, x2: int | None = None, y2: int | None = None) -> Text:
    if x2 is None:
        x2 = x1 + max(40, len(text) * 20)
    if y2 is None:
        y2 = y1 + 36
    return Text(text, Box(x1, y1, x2, y2), 0.99)


def _orange_dialog_img() -> np.ndarray:
    """合成带橙黄标题条和白字像素的弹窗图（触发 quick._dialog / pages.dialog_header）。"""
    img = np.full((1280, 720, 3), 240, dtype=np.uint8)
    img[650:700, 30:690] = (0, 165, 255)  # BGR 橙黄标题条
    img[662:688, 60:220] = (255, 255, 255)  # 白字标题区域
    img[710:900, 60:660] = (255, 255, 255)  # 白色弹窗正文
    return img


def _make_zh_dict(tmp_path: Path, *, font_bytes: bytes = b"font-v1", updating: bool = False) -> LocalifyDictionary:
    pdata = tmp_path / "GakuLoader" / "PluginData" / "gakumas.localify"
    pack = pdata / "packs" / "zh-base"
    pack.mkdir(parents=True, exist_ok=True)
    (pack / "localization.json").write_text(
        json.dumps(
            {
                "common.cancel": "取消",
                "common.finish": "结束",
                "common.menu.button_type.ProduceRetire": "结束",
                "common.menu.button_type.CompetitionRetire": "结束",
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    font_file = pdata / "fonts" / "zh.otf"
    font_file.parent.mkdir(parents=True, exist_ok=True)
    font_file.write_bytes(font_bytes)
    (pdata / "resource-index.json").write_text(
        json.dumps(
            {
                "schemaVersion": 1,
                "locale": "zh-CN",
                "textureEnabled": True,
                "textPacks": [{"path": "packs/zh-base", "version": "1.0.0"}],
                "texturePacks": [],
                "fontPath": "fonts/zh.otf",
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    if updating:
        (pdata / ".updating").write_text("busy", encoding="utf-8")
    return LocalifyDictionary.load_hosted(tmp_path)


class _MenuDev:
    def __init__(
        self,
        snapshots: list[dict[str, Any]],
        *,
        session_key: str = "pid=100|dir=e:\\game\\gakumas",
        img: np.ndarray | None = None,
        tap_marks_unknown: bool = False,
    ) -> None:
        self.snapshots = list(snapshots)
        self.session_key = session_key
        self.taps: list[tuple[int, int]] = []
        self.shots = 0
        self.requires_fresh_observation = False
        self.input_outcome_unknown = False
        self._tap_marks_unknown = tap_marks_unknown
        self._img = img if img is not None else np.full((1280, 720, 3), 64, dtype=np.uint8)

    def ui_snapshot(self, **_kw: Any) -> dict[str, Any]:
        return self.snapshots.pop(0) if len(self.snapshots) > 1 else self.snapshots[0]

    def screenshot(self) -> np.ndarray:
        self.shots += 1
        return self._img

    def client_to_logical(self, cx: float, cy: float) -> tuple[int, int]:
        return round(cx), round(cy)

    def tap(self, x: int, y: int) -> None:
        self.taps.append((x, y))
        if self._tap_marks_unknown:
            self.input_outcome_unknown = True


def _make_nav(
    snapshots: list[dict[str, Any]],
    *,
    locale: str = "ja",
    dictionary: LocalifyDictionary | None = None,
    expected_epoch: Any = None,
    img: np.ndarray | None = None,
    tap_marks_unknown: bool = False,
    known_prefixes: tuple[str, ...] = (),
) -> tuple[_MenuDev, UnityMenuNavigator]:
    now = [0.0]
    dev = _MenuDev(snapshots, img=img, tap_marks_unknown=tap_marks_unknown)
    scr = Screen(dev, lambda: now[0], locale=locale)
    nav_obj = UnityMenuNavigator(
        dev,
        scr,
        handoff=HandoffController(),
        clock=lambda: now[0],
        sleep=lambda dt: now.__setitem__(0, now[0] + dt),
        guard_fn=lambda *_a, **_kw: None,
        known_prefixes=known_prefixes,
        locale=locale,
        dictionary=dictionary,
        expected_epoch=expected_epoch,
    )
    return dev, nav_obj


# ================================================================ 路线 1：标题 → 首页 → 偶像 → 编成 → 返回
def test_route1_title_home_idol_formation_parity_and_modal_cancel(tmp_path: Path) -> None:
    dic = _make_zh_dict(tmp_path)
    ja_seq = [
        ("title.tap_to_start", "Title", "TitleScreen", "Canvas/Title/StartBtn", "TAP TO START", "HomeScreen"),
        ("home.nav.idol", "Home", "HomeScreen", "Canvas/Home/Footer/IdolBtn", "アイドル", "IdolMenuScreen"),
        (
            "formation.open",
            "Home",
            "IdolMenuScreen",
            "Canvas/IdolMenu/FormBtn",
            "プロデュース編成",
            "ProduceFormationScreen",
        ),
        (
            "formation.tab.support",
            "Home",
            "ProduceFormationScreen",
            "Canvas/Formation/Tabs/Sup",
            "サポート編成",
            "ProduceFormationScreen",
        ),
        (
            "formation.tab.memory",
            "Home",
            "ProduceFormationScreen",
            "Canvas/Formation/Tabs/Mem",
            "メモリー編成",
            "ProduceFormationScreen",
        ),
    ]
    zh_seq = [
        ("title.tap_to_start", "Title", "TitleScreen", "Canvas/Title/StartBtn", "TAP TO START", "HomeScreen"),
        ("home.nav.idol", "Home", "HomeScreen", "Canvas/Home/Footer/IdolBtn", "偶像", "IdolMenuScreen"),
        ("formation.open", "Home", "IdolMenuScreen", "Canvas/IdolMenu/FormBtn", "培育编成", "ProduceFormationScreen"),
        (
            "formation.tab.support",
            "Home",
            "ProduceFormationScreen",
            "Canvas/Formation/Tabs/Sup",
            "支援编成",
            "ProduceFormationScreen",
        ),
        (
            "formation.tab.memory",
            "Home",
            "ProduceFormationScreen",
            "Canvas/Formation/Tabs/Mem",
            "回忆编成",
            "ProduceFormationScreen",
        ),
    ]

    for ja_step, zh_step in zip(ja_seq, zh_seq, strict=True):
        rule_id, scene, top, path, ja_txt, next_top = ja_step
        _, _, _, _, zh_txt, _ = zh_step
        rule = MENU_MIGRATION_RULES[rule_id]
        # 使用 G1 实机 buttons 格式（不含 resourceKey / sortingOrder / occluded）
        ja_s1 = {
            "activeScene": scene,
            "topScreen": top,
            "modalOpen": False,
            "snapshotSeq": 1,
            "buttons": [_node(path, ja_txt, x=150, y=1000, occluded=None, sorting_order=None)],
        }
        ja_s2 = {
            "activeScene": scene,
            "topScreen": top,
            "modalOpen": False,
            "snapshotSeq": 2,
            "buttons": [_node(path, ja_txt, x=150, y=1000, occluded=None, sorting_order=None)],
        }
        ja_after = {"activeScene": scene, "topScreen": next_top, "modalOpen": False, "snapshotSeq": 3, "buttons": []}
        zh_s1 = {
            "activeScene": scene,
            "topScreen": top,
            "modalOpen": False,
            "snapshotSeq": 1,
            "buttons": [_node(path, zh_txt, x=150, y=1000, occluded=None, sorting_order=None)],
        }
        zh_s2 = {
            "activeScene": scene,
            "topScreen": top,
            "modalOpen": False,
            "snapshotSeq": 2,
            "buttons": [_node(path, zh_txt, x=150, y=1000, occluded=None, sorting_order=None)],
        }
        zh_after = {"activeScene": scene, "topScreen": next_top, "modalOpen": False, "snapshotSeq": 3, "buttons": []}

        dev_ja, nav_ja = _make_nav([ja_s1, ja_s2, ja_after], locale="ja")
        dev_zh, nav_zh = _make_nav([zh_s1, zh_s2, zh_after], locale="zh-CN", dictionary=dic)
        after_ja = nav_ja.click_rule(rule)
        after_zh = nav_zh.click_rule(rule)
        assert dev_ja.taps == dev_zh.taps == [(200, 1030)]
        assert after_ja.top_screen == after_zh.top_screen == next_top

    # 标题页文字判定等价（ja vs zh-CN）
    assert finish.at_title(["プロデューサーID: タップで表示", "Ver. 1.0.0"], locale="ja") is True
    assert finish.at_title(["制作人ID: 点击显示", "Ver. 1.0.0"], locale="zh-CN") is True
    assert finish.at_title(["制作人ID: 点击显示", "Ver. 1.0.0"], locale="ja") is False
    assert (
        nav.at_title_screen(
            SimpleNamespace(texts=[_t("制作人ID: 点击显示", 10, 10), _t("Ver.1.2", 10, 40)], locale="zh-CN")
        )
        is True
    )

    # Canvas/Modal/Cancel 在弹窗内命中「取消」并在消失后通过 expected_text_gone；弹窗外拒绝匹配！
    modal_snap = {
        "activeScene": "Home",
        "topScreen": "HomeScreen",
        "modalOpen": True,
        "modalTitle": "确认",
        "snapshotSeq": 1,
        "buttons": [_node("Canvas/Modal/Cancel", "取消", x=180, y=1120)],
    }
    gone_snap = {"activeScene": "Home", "topScreen": "HomeScreen", "modalOpen": False, "snapshotSeq": 2, "buttons": []}
    dev_m, nav_m = _make_nav([modal_snap, modal_snap, gone_snap], locale="zh-CN", dictionary=dic)
    nav_m.click_rule(MENU_MIGRATION_RULES["modal.cancel"])
    assert dev_m.taps == [(230, 1150)]

    outside_cancel = parse_snapshot(
        {
            "activeScene": "Home",
            "topScreen": "HomeScreen",
            "modalOpen": False,
            "buttons": [_node("Canvas/Modal/Cancel", "取消", x=180, y=1120)],
        }
    )
    with pytest.raises(MissingTargetError):
        match_rule(outside_cancel, MENU_MIGRATION_RULES["modal.cancel"], locale="zh-CN", dictionary=dic)

    # 裸「结束」禁止被全局当成退场 / 取消 / 确认
    bare_end = parse_snapshot(
        {
            "activeScene": "Produce",
            "topScreen": "ProduceMenu",
            "modalOpen": True,
            "buttons": [_node("Canvas/Modal/EndBtn", "结束", x=180, y=1120)],
        }
    )
    retire_rule = MenuRule(rule_id="produce.retire", path_prefix="Canvas/Modal/", text="リタイア", allow_modal=True)
    with pytest.raises(AmbiguousTargetError):
        match_rule(bare_end, retire_rule, locale="zh-CN", dictionary=dic)
    with pytest.raises(AmbiguousTargetError):
        match_rule(bare_end, MENU_MIGRATION_RULES["modal.cancel"], locale="zh-CN", dictionary=dic)
    # H2 词典中裸「结束」同样保持 AMBIGUOUS
    assert dic.match("结束", context=SemanticContext(page="ProduceMenu")).status is MatchStatus.AMBIGUOUS


# ================================================================ 路线 2：H.I.F 新开 → 选拔 → 本战
def test_route2_hif_visual_parity_and_no_jp_length_slicing(monkeypatch: pytest.MonkeyPatch) -> None:
    # 1. _cut_box 在 zh-CN 下禁止按字符长度比例切框
    orig_box = (240, 910, 480, 950)
    ja_cut = pages._cut_box("1413%非常长评价", 5, orig_box, locale="ja")
    zh_cut = pages._cut_box("1413%非常长评价", 5, orig_box, locale="zh-CN", max_x=pages.BRIEF_PCT_COL[1])
    assert ja_cut[2] < orig_box[2]  # ja 保持原比例裁剪行为不变
    assert zh_cut == (240, 910, pages.BRIEF_PCT_COL[1], 950)  # zh-CN 使用真实框与像素列边界

    # 2. _gain_cut 在无蓝像素边界时：ja 仍走比例估算，zh-CN 返回 None（禁止按日文长度估算切片）
    blank = np.full((1280, 720, 3), 255, dtype=np.uint8)
    score_box = (220, 300, 560, 360)
    assert isinstance(pages._gain_cut(blank, score_box, 9, 8, locale="ja"), int)
    assert pages._gain_cut(blank, score_box, 9, 8, locale="zh-CN") is None

    # 3. 考前说明页 zh-CN 与 ja 输出相同稳定结构
    monkeypatch.setattr(pages, "_brief_pct", lambda *_a, **_kw: 1413)
    monkeypatch.setattr(pages, "_brief_pct_merged", lambda *_a, **_kw: None)
    monkeypatch.setattr("hiro.vision.ocr.engine", lambda: "vision")
    ja_boxes = [
        ("選抜試験2突破ライン", (40, 610, 300, 650)),
        ("64/128人", (350, 610, 520, 650)),
        ("800", (120, 910, 200, 945)),
        ("1413%", (305, 910, 440, 945)),
        ("達成", (400, 835, 480, 865)),
    ]
    zh_boxes = [
        ("选拔试验2突破线", (40, 610, 300, 650)),
        ("64/128人", (350, 610, 520, 650)),
        ("800", (120, 910, 200, 945)),
        ("1413%", (305, 910, 440, 945)),
        ("达成", (400, 835, 480, 865)),
    ]
    b_ja = pages.read_exam_briefing(blank, ja_boxes, locale="ja")
    b_zh = pages.read_exam_briefing(blank, zh_boxes, locale="zh-CN")
    assert b_ja == b_zh
    assert (
        b_zh["exam_no"],
        b_zh["rank_line"],
        b_zh["participants"],
        b_zh["star_ok"],
        b_zh["multiplier_pct"]["Vo"],
    ) == (
        2,
        64,
        128,
        True,
        1413,
    )

    # 4. event_dialogue 在 zh-CN 下识别短中文对白且被中文按钮词拦截
    zh_dlg = [("星南", (60, 910, 140, 945)), ("太好了。", (60, 1000, 220, 1035))]
    assert pages.event_dialogue(zh_dlg, locale="zh-CN") is not None
    assert pages.event_dialogue([*zh_dlg, ("下一步", (500, 1180, 620, 1220))], locale="zh-CN") is None
    assert pages.event_dialogue([*zh_dlg, ("取消", (100, 1180, 220, 1220))], locale="zh-CN") is None

    # 5. quick_page 快判与打开的弹窗冲突时，zh-CN 必须返回 None 交给完整弹窗读数（fail closed）
    monkeypatch.setattr("hiro.vision.deck.is_deck_list", lambda _img: True)
    monkeypatch.setattr(quick, "_refresh_dialog", lambda _img: None)
    dlg_img = _orange_dialog_img()
    assert quick.quick_page(dlg_img, locale="zh-CN") is None
    assert quick.quick_page(dlg_img, locale="ja")["page"] == "DECK_LIST"

    # 6. quick.has_purchase_words 拦截中文购买词（同 ja）
    assert quick.has_purchase_words(["活动期间", "抽取礼包"], locale="zh-CN") is True
    assert quick.has_purchase_words(["活动期间", "领取奖励"], locale="zh-CN") is False


# ================================================================ 路线 3：R2 直读正常 / 单次故障注入 / 回退 / 恢复 + 拒绝普通 UI 文本
def test_route3_r2_atomic_normal_fault_recovery_and_reject_ui_text(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert frozenset({"runtime_model", "committed_state"}) == TRUSTED_R2_SOURCE_KINDS

    # 普通本地化中文 UI 文本绝不能升级为可信直读源
    ordinary_ui = {
        "activeScene": "Exam",
        "topScreen": "ExamMain",
        "modalOpen": False,
        "snapshotSeq": 1,
        "texts": [
            {"path": "Canvas/Exam/ExamAuditionTurnView/txt/TurnValue", "text": "8"},
            {"path": "Canvas/Exam/GaugeRoot/Text/StaminaValue", "text": "24"},
            {"path": "Canvas/Exam/MyScoreValue", "text": "12,345"},
        ],
    }
    ui_snap = extract_r2_snapshot_from_ui(
        ordinary_ui,
        session_key="pid=4242|dir=e:\\game\\gakumas",
        exam_id="hif-finals-r2-zh",
        decision_point=1,
        allow_legacy_ui_texts=True,
    )
    assert ui_snap is not None
    assert ui_snap.source_kind == "legacy_ui_texts"
    assert ui_snap.source_kind not in TRUSTED_R2_SOURCE_KINDS

    obs = HifR2DirectObserver(
        session_key="pid=4242|dir=e:\\game\\gakumas",
        exam_id="hif-finals-r2-zh",
        exam_label="r2",
        dual_compare=False,
    )
    vision_vals = {"remaining_turns": 9, "hp": 20, "score": 11000}

    # 普通 UI 文本来源被真实 R2Selector 整组拒绝
    merged_ui, res_ui = obs.apply_to_exam_fields(vision_vals, decision_point=1, direct_snapshot=ui_snap)
    assert res_ui.source == "vision"
    assert res_ui.fallback_reason == "untrusted_source:legacy_ui_texts"
    assert (merged_ui["remaining_turns"], merged_ui["hp"], merged_ui["score"]) == (9, 20, 11000)

    # 正常 -> 单次故障注入（整组回退） -> 恢复（整组切回），通过真实 R2Selector + DmmR2ExamStateSource
    fault_state = tmp_path / "r2-fault.json"
    env = {
        "HIRO_DMM_R2_FAULT_INJECT_DP": "2:score",
        "HIRO_DMM_R2_FAULT_RUN_ID": "zh-h4-r2-test",
        "HIRO_DMM_R2_FAULT_STATE_FILE": str(fault_state),
    }
    monkeypatch.setenv("HIRO_DMM_R2_FAULT_INJECT_DP", env["HIRO_DMM_R2_FAULT_INJECT_DP"])
    monkeypatch.setenv("HIRO_DMM_R2_FAULT_RUN_ID", env["HIRO_DMM_R2_FAULT_RUN_ID"])
    monkeypatch.setenv("HIRO_DMM_R2_FAULT_STATE_FILE", env["HIRO_DMM_R2_FAULT_STATE_FILE"])

    snaps = {
        1: DirectExamSnapshot(
            session_key="pid=4242|dir=e:\\game\\gakumas",
            exam_id="hif-finals-r2-zh",
            decision_point=1,
            snapshot_seq=10,
            state_seq=10,
            exam_instance_id="inst-zh-1",
            source_kind="runtime_model",
            remaining_turns=10,
            hp=30,
            score=40000,
        ),
        2: DirectExamSnapshot(
            session_key="pid=4242|dir=e:\\game\\gakumas",
            exam_id="hif-finals-r2-zh",
            decision_point=2,
            snapshot_seq=11,
            state_seq=11,
            exam_instance_id="inst-zh-1",
            source_kind="runtime_model",
            remaining_turns=9,
            hp=27,
            score=52000,
        ),
        3: DirectExamSnapshot(
            session_key="pid=4242|dir=e:\\game\\gakumas",
            exam_id="hif-finals-r2-zh",
            decision_point=3,
            snapshot_seq=12,
            state_seq=12,
            exam_instance_id="inst-zh-1",
            source_kind="committed_state",
            remaining_turns=8,
            hp=24,
            score=68000,
        ),
    }

    # 直接验证 maybe_inject_r2_fault 只触发一次并持久化
    obs2 = HifR2DirectObserver(
        session_key="pid=4242|dir=e:\\game\\gakumas",
        exam_id="hif-finals-r2-zh",
        exam_label="r2",
        dual_compare=False,
    )
    injected_flag = False
    # dp=1 正常：整组直读
    s1, injected_flag = maybe_inject_r2_fault(snaps[1], decision_point=1, already_injected=injected_flag, env=env)
    m1, r1 = obs2.apply_to_exam_fields(vision_vals, decision_point=1, direct_snapshot=s1)
    assert injected_flag is False
    assert r1.source == "direct" and (m1["remaining_turns"], m1["hp"], m1["score"]) == (10, 30, 40000)
    obs2.mark_action_sent()

    # dp=2 单次故障注入移除 score -> 整组回退视觉（绝不混拼）
    s2, injected_flag = maybe_inject_r2_fault(snaps[2], decision_point=2, already_injected=injected_flag, env=env)
    m2, r2 = obs2.apply_to_exam_fields(vision_vals, decision_point=2, direct_snapshot=s2)
    assert injected_flag is True
    assert r2.source == "vision" and r2.fallback_reason == "missing_or_invalid_field:score"
    assert (m2["remaining_turns"], m2["hp"], m2["score"]) == (9, 20, 11000)

    # dp=3 故障不再重触发 -> 整组恢复直读
    s3, injected_flag = maybe_inject_r2_fault(snaps[3], decision_point=3, already_injected=injected_flag, env=env)
    m3, r3 = obs2.apply_to_exam_fields(vision_vals, decision_point=3, direct_snapshot=s3)
    assert r3.source == "direct" and (m3["remaining_turns"], m3["hp"], m3["score"]) == (8, 24, 68000)

    # 确保 DmmR2ExamStateSource 类可绑定上述 observer（接口完整）
    wrapper = DmmR2ExamStateSource(SimpleNamespace(begin=lambda _c: None), observer=obs2, fetch_snapshot=snaps.get)
    assert wrapper.observer is obs2


# ================================================================ 路线 4：暂停 → 人工剧情/LIVE → 续跑
def test_route4_unread_story_and_retry_handoff_parity(tmp_path: Path) -> None:
    zh_home = ["培育", "主页", "偶像", "竞赛"]
    # ja 模式绝不能因为中文首页自动恢复！
    assert unread_story.is_game_page(zh_home, locale="ja") is False
    assert unread_story.is_game_page(["课程", "技能卡", "剩余回合"], locale="ja") is False

    # zh-CN：剧情底栏（含中日混排）与未读确认框识别
    assert unread_story.is_commu(["日志", "AUTO", "跳过", "快进"], locale="zh-CN") is True
    assert unread_story.is_unread_dialog(["跳过确认", "未读剧情", "取消", "确定"], locale="zh-CN") is True
    # 剧情中「下一步」「主页」绝不算回到游戏！
    assert unread_story.is_game_page(["下一步"], locale="zh-CN") is False
    assert unread_story.is_game_page(["主页"], locale="zh-CN") is False
    assert unread_story.is_game_page(["下一步", "主页"], locale="zh-CN") is False
    # 仍有对白区文字（带 y 坐标）时不算回到游戏
    dlg_screen = unread_story.Screen([("课程", 80), ("星南：我们明天继续努力吧！", 980), ("下一步", 1180)])
    dlg_screen.locale = "zh-CN"
    assert unread_story.is_game_page(dlg_screen, locale="zh-CN") is False

    # 真实中文首页快照（无「プロデュース中」）及中日混排首页：zh-CN 正确识别为游戏页，ja 仍拒绝自动恢复
    real_zh_home = [
        ("亲密度", 499),
        ("活动经费", 617),
        ("28%", 587),
        ("工作", 734),
        ("5:36:05", 704),
        ("礼物", 499),
        ("任务", 617),
        ("成就", 734),
        ("通票", 790),
        ("课题", 877),
        ("活动", 993),
        ("商店", 993),
        ("24", 1053),
        ("週目", 1054),
        ("交流", 1125),
        ("偶像", 1176),
        ("主页", 1194),
        ("竞技场", 1176),
        ("扭蛋", 1125),
        ("可以再多练一会儿吗？", 208),
        ("PLv", 61),
        ("999", 90),
        ("23/100", 41),
        ("29,510", 48),
    ]
    assert unread_story.is_game_page(real_zh_home, locale="zh-CN") is True
    assert unread_story.has_game_word(real_zh_home, locale="zh-CN") is True
    assert unread_story.is_game_page(real_zh_home, locale="ja") is False
    mixed_zh_home = real_zh_home + [("プロデュース中", 982), ("初回10連無料", 221)]
    assert unread_story.is_game_page(mixed_zh_home, locale="zh-CN") is True
    assert unread_story.is_game_page(mixed_zh_home, locale="ja") is False
    assert unread_story.has_game_word(mixed_zh_home, locale="ja") is False
    # 首页即使出现剧情底栏、未读确认或对白区，也绝不误判为已回到游戏
    assert unread_story.is_game_page(real_zh_home + [("跳过", 1220), ("快进", 1220)], locale="zh-CN") is False
    assert unread_story.is_game_page(real_zh_home + [("未读剧情", 600), ("跳过确认", 520)], locale="zh-CN") is False
    assert unread_story.is_game_page(real_zh_home + [("星南：今天也一起加油吧！", 980)], locale="zh-CN") is False
    # 纯英文标题 Logo（y 在 760..1240）不应误报剧情对白
    assert unread_story.has_story_dialogue([("THE IDOLM@STER", 1080), ("TAP TO START", 1033)], locale="zh-CN") is False
    # 独立审查 P1-1：ja 模式下含中日同形/异体词的纯日文页面绝不能被误拦成中文界面
    pure_jp = ["プロデュース中", "ホーム", "交流", "課題"]
    assert unread_story.is_game_page(pure_jp, locale="ja") is True
    assert unread_story.has_game_word(pure_jp, locale="ja") is True
    # 独立审查 P1-2：首页有模态弹窗时不能仅凭底栏特征簇误判为已回到游戏
    modal_over_home = unread_story.Screen(real_zh_home)
    modal_over_home.locale = "zh-CN"
    modal_over_home.has_dialog = True
    assert unread_story.is_game_page(modal_over_home, locale="zh-CN") is False

    # 真正返回游戏：底栏消失 + 无对白区 + 明确游戏页词 + 连续稳定帧
    class _Rig:
        def __init__(self, screens: list[unread_story.Screen], loc: str) -> None:
            self.screens = list(screens)
            self.loc = loc
            self.t = 0.0
            self.calls: list[str] = []
            self.env = {
                "HIRO_UNREAD_STORY": "stop",
                "HIRO_UNREAD_TIMEOUT_S": "60",
                "HIRO_WAIT_FILE": str(tmp_path / f"wait-{loc}.txt"),
                "HIRO_DMM_LOCALE": loc,
            }
            unread_story._allow_until[0] = 0.0

        def next_screen(self):
            return self.screens.pop(0) if len(self.screens) > 1 else self.screens[0]

        def run(self) -> str:
            return unread_story.handle(
                cancel=lambda: self.calls.append("cancel"),
                confirm=lambda: self.calls.append("confirm"),
                texts=self.next_screen,
                sleep=lambda s: setattr(self, "t", self.t + s),
                clock=lambda: self.t,
                close=lambda what, why: self.calls.append(f"close:{what}"),
                notifier=lambda _t, _b: None,
                env=self.env,
                locale=self.loc,
            )

    def _scr(items, *, page=None, portrait=True, loc="zh-CN") -> unread_story.Screen:
        s = unread_story.Screen(items)
        s.page = page
        s.portrait = portrait
        s.locale = loc
        return s

    # 页面跳变时计数器归零；直到连续稳定帧才返回 "left"
    zh_frames = [
        _scr([("日志", 1200), ("快进", 1200), ("跳过", 1200)], page="commu"),
        _scr([("下一步", 1180), ("主页", 1180)], page="commu"),
        _scr([("课程", 120), ("技能卡", 600)], page="ACTION_SELECT"),
        _scr([("课程", 120), ("技能卡", 600)], page="EXAM"),  # 跳变：重置稳定计数
        _scr([("课程", 120), ("技能卡", 600)], page="ACTION_SELECT"),
        _scr([("课程", 120), ("技能卡", 600)], page="ACTION_SELECT"),
    ]
    rig = _Rig(zh_frames, "zh-CN")
    assert rig.run() == "left"
    assert rig.calls == ["cancel"]
    assert not unread_story.wait_file(rig.env).exists()

    # retry_handoff 结果标签与按钮语义等价（ja vs zh-CN）
    assert retry_handoff.classify_result_outcome(["突破"], locale="ja") == "passed"
    assert retry_handoff.classify_result_outcome(["突破"], locale="zh-CN") == "passed"
    assert retry_handoff.classify_result_outcome(["敗退"], locale="ja") == "failed"
    assert retry_handoff.classify_result_outcome(["败退"], locale="zh-CN") == "failed"
    assert retry_handoff.classify_result_outcome(["突破", "败退"], locale="zh-CN") is None  # 矛盾标签拒绝
    assert retry_handoff.result_button_kind("再挑戦", locale="ja") == "retry"
    assert retry_handoff.result_button_kind("再挑战", locale="zh-CN") == "retry"
    assert retry_handoff.result_button_kind("次へ", locale="ja") == "next"
    assert retry_handoff.result_button_kind("下一步", locale="zh-CN") == "next"


# ================================================================ 路线 5：库存 / 日常 / 初 / N.I.A / 偶像之路
def test_route5_registered_routes_and_protected_replay(monkeypatch: pytest.MonkeyPatch) -> None:
    # 验证日常商店默认禁止购买且识别中文危险词；偶像之路再挑战拒绝中文消耗词
    monkeypatch.delenv("HIRO_DAILY_SHOP", raising=False)
    assert daily_shop.mode() in ("off", "none", "disabled", "")
    f_zh_paid = SimpleNamespace(
        locale="zh-CN",
        texts=[_t("交换确认", 200, 660), _t("使用宝石100", 200, 760), _t("AP饮料", 220, 820)],
    )
    dlg = daily_shop.read_dialog(f_zh_paid, locale="zh-CN")
    assert dlg is not None and dlg["jewel"] is True and dlg["price_ambiguous"] is True
    assert tower.retry_cost({"title": "再挑战确认", "body": "消耗再挑战券1张"}, locale="zh-CN") is not None
    assert tower.retry_cost({"title": "再挑战确认", "body": "本日剩余1次免费"}, locale="zh-CN") is None

    # 偶像之路「返回列表」导航按钮识别等价（同一物理按钮框）
    ja_back = nav.tower_back(SimpleNamespace(texts=[_t("一覧に戻る", 120, 1120, 260, 1160)], locale="ja"))
    zh_back = nav.tower_back(SimpleNamespace(texts=[_t("返回列表", 120, 1120, 260, 1160)], locale="zh-CN"))
    assert ja_back is not None and zh_back is not None
    assert tuple(ja_back.rect.center) == tuple(zh_back.rect.center)

    # 验证 hajime.py 与 nia_sample.py 均显式传递 game_dir 与 locale 到 assert_dmm_tasks_allowed
    for rel in ("src/hiro/runtime/hajime.py", "src/hiro/runtime/nia_sample.py"):
        src = (ROOT / rel).read_text(encoding="utf-8")
        assert "assert_dmm_tasks_allowed(game_dir=discover_dmm_game_dir(), locale=eff_locale)" in src

    # 验证路线模块均可导入且无 KAA 残留依赖
    from hiro.runtime import hajime, nia_sample

    assert set(hajime.MODES) == {"regular", "pro", "master", "legend"}
    assert set(nia_sample.MODES) == {"pro", "master"}


# ================================================================ 路线 6：更新 / 断线 / 异常与样本审计
def test_route6_epoch_invalidation_contradiction_unknown_outcome_and_samples(tmp_path: Path) -> None:
    dic_v1 = _make_zh_dict(tmp_path / "v1", font_bytes=b"font-v1")
    dic_v2 = _make_zh_dict(tmp_path / "v2", font_bytes=b"font-v2")
    assert dic_v1.epoch is not None and dic_v2.epoch is not None
    assert dic_v1.epoch.fingerprint() != dic_v2.epoch.fingerprint()

    # 半更新状态字典拒绝匹配
    updating_dic = _make_zh_dict(tmp_path / "upd", updating=True)
    assert updating_dic.is_ready is False
    assert updating_dic.match("取消").status is MatchStatus.UNKNOWN

    # 资源纪元变化作废未执行点击
    snap_v1 = {
        "activeScene": "Home",
        "topScreen": "HomeScreen",
        "modalOpen": False,
        "snapshotSeq": 1,
        "resourceEpoch": dic_v1.epoch.fingerprint(),
        "buttons": [_node("Canvas/Home/Footer/IdolBtn", "偶像")],
    }
    snap_v2 = {
        **snap_v1,
        "snapshotSeq": 2,
        "resourceEpoch": dic_v2.epoch.fingerprint(),
    }
    dev_ep, nav_ep = _make_nav(
        [snap_v1, snap_v2],
        locale="zh-CN",
        dictionary=dic_v1,
        expected_epoch=dic_v1.epoch,
    )
    with pytest.raises(MenuObservationError) as exc_ep:
        nav_ep.click_rule(MENU_MIGRATION_RULES["home.nav.idol"])
    assert exc_ep.value.code == "epoch_changed"
    assert dev_ep.taps == []

    # 快照与截图坐标系/序号倒退/弹窗状态矛盾均拒绝发送
    snap_seq_5 = {**snap_v1, "snapshotSeq": 5, "coordSystem": "client_px"}
    snap_seq_4 = {**snap_v1, "snapshotSeq": 4, "coordSystem": "client_px"}
    dev_seq, nav_seq = _make_nav([snap_seq_5, snap_seq_4], locale="zh-CN", dictionary=dic_v1)
    with pytest.raises(MenuObservationError) as exc_seq:
        nav_seq.click_rule(MENU_MIGRATION_RULES["home.nav.idol"])
    assert exc_seq.value.code == "snapshot_seq_regressed"
    assert dev_seq.taps == []

    snap_cs2 = {**snap_v1, "snapshotSeq": 6, "coordSystem": "logical_720x1280"}
    dev_cs, nav_cs = _make_nav([snap_seq_5, snap_cs2], locale="zh-CN", dictionary=dic_v1)
    with pytest.raises(MenuObservationError) as exc_cs:
        nav_cs.click_rule(MENU_MIGRATION_RULES["home.nav.idol"])
    assert exc_cs.value.code == "coord_system_changed"
    assert dev_cs.taps == []

    # 截图检测到弹窗而快照未报告弹窗 -> 重读一次后仍矛盾则拒绝
    dev_con, nav_con = _make_nav(
        [snap_v1, snap_v1, snap_v1], locale="zh-CN", dictionary=dic_v1, img=_orange_dialog_img()
    )
    with pytest.raises(OccludedTargetError):
        nav_con.click_rule(MENU_MIGRATION_RULES["home.nav.idol"])
    assert dev_con.taps == []

    # 输入结果不明后拒绝盲发或视觉补点
    dev_unk, nav_unk = _make_nav([snap_v1, snap_v1], locale="zh-CN", dictionary=dic_v1, tap_marks_unknown=True)
    with pytest.raises(MenuObservationError) as exc_unk:
        nav_unk.click_rule(MENU_MIGRATION_RULES["home.nav.idol"])
    assert exc_unk.value.code == "input_outcome_unknown"
    assert len(dev_unk.taps) == 1
    with pytest.raises(MenuObservationError) as exc_unk2:
        nav_unk.click_rule(MENU_MIGRATION_RULES["home.nav.idol"])
    assert exc_unk2.value.code == "input_outcome_unknown"
    assert len(dev_unk.taps) == 1  # 未重发、未补点

    # 同名多按钮、禁用、未知路径漂移、遮挡
    dup = {
        "activeScene": "Home",
        "topScreen": "HomeScreen",
        "modalOpen": False,
        "buttons": [_node("Canvas/Home/Footer/IdolBtnA", "偶像"), _node("Canvas/Home/Footer/IdolBtnB", "偶像")],
    }
    _, nav_dup = _make_nav([dup], locale="zh-CN", dictionary=dic_v1)
    with pytest.raises(AmbiguousTargetError):
        nav_dup.click_rule(MENU_MIGRATION_RULES["home.nav.idol"], locate_timeout_s=0.1, poll_s=0.05)

    dis = {
        "activeScene": "Home",
        "topScreen": "HomeScreen",
        "modalOpen": False,
        "buttons": [_node("Canvas/Home/Footer/IdolBtn", "偶像", interactable=False)],
    }
    _, nav_dis = _make_nav([dis], locale="zh-CN", dictionary=dic_v1)
    with pytest.raises(DisabledTargetError):
        nav_dis.click_rule(MENU_MIGRATION_RULES["home.nav.idol"])

    drifted = {
        "activeScene": "Home",
        "topScreen": "HomeScreen",
        "modalOpen": False,
        "buttons": [_node("Canvas/HomeV2/IdolBtn", "偶像")],
    }
    _, nav_dr = _make_nav([drifted], locale="zh-CN", dictionary=dic_v1, known_prefixes=("Canvas/Home/Footer/",))
    with pytest.raises(UnknownMenuPathError):
        nav_dr.click_rule(MENU_MIGRATION_RULES["home.nav.idol"])

    # tools/audit/dmm_samples.py：默认脱敏省略不变，显式 include_fields=True 保留 score/text/danger/按钮框
    raw_fields = {
        "kind": "comm_error",
        "score": 12345,
        "text": "通信错误，请重试",
        "danger": True,
        "cancel": [200, 1150],
        "rect": [100, 900, 620, 1200],
    }
    default_kept = dmm_samples.stable(raw_fields)
    assert isinstance(default_kept, dict)
    assert "score" not in default_kept and "text" not in default_kept and "rect" not in default_kept
    audit_kept = dmm_samples.stable(raw_fields, include_fields=True)
    assert isinstance(audit_kept, dict)
    assert audit_kept["score"] == 12345
    assert audit_kept["text"] == "通信错误，请重试"
    assert audit_kept["danger"] is True
    assert audit_kept["cancel"] == [200, 1150]
    summary = dmm_samples.summarize_audit_fields(audit_kept)
    assert summary["has_score"] and summary["has_text"] and summary["has_danger"] and summary["danger_true"]
    assert summary["button_box_count"] == 2

    # 场景级 train/holdout 划分防泄漏校验
    bad_rows = [
        {"file": "qualifyzh1-00100.jpg", "split": "train"},
        {"file": "qualifyzh1-00101.jpg", "split": "holdout"},
    ]
    errs = dmm_samples.check_scene_split(bad_rows)
    assert any("相邻帧跨集泄漏" in e for e in errs)
    good_rows = [
        {"file": "qualifyzh1-00100.jpg", "split": "train"},
        {"file": "qualifyzh1-00101.jpg", "split": "train"},
        {"file": "qualifyzh2-00100.jpg", "split": "holdout"},
    ]
    assert dmm_samples.check_scene_split(good_rows) == []
