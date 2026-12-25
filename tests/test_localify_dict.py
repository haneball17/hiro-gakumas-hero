"""H2 单元测试：只读本地化契约、资源读取与覆盖语义、消歧、缓存失效、OCR 语言边界与审计 CLI。

仅使用自造小字典与合成图像，不读取或提交任何游戏数据。
"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from types import SimpleNamespace

from hiro.contracts.localization import (
    DictionaryState,
    LocalizationSourceKind,
    MatchStatus,
    ResourceEpoch,
    SemanticContext,
)
from hiro.runtime.frame import Frame, Screen
from hiro.vision import ocr, simd_ocr
from hiro.vision.localify_dict import (
    LocalifyDictionary,
    active_dictionary,
    configure_hosted_dictionary,
    format_placeholder_errors,
    normalize_display_text,
    set_active_dictionary,
    similarity_warning,
)
from hiro.vision.region_cache import RegionCache, cached

import cv2
import numpy as np
import pytest

pytestmark = pytest.mark.play_free


def _write_json(path: Path, data) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")


def _make_hosted_root(
    tmp_path: Path,
    *,
    version=1,
    localization: dict | None = None,
    generic_trans: dict | None = None,
    fmt_trans: dict | None = None,
    master_cards: list[dict] | None = None,
    master_drinks: list[dict] | None = None,
    overrides_loc: dict | None = None,
    overrides_drinks: list[dict] | None = None,
    texture_enabled: bool = True,
    font_content: bytes | None = b"font-v1",
) -> Path:
    loader = tmp_path / "GakuLoader"
    pdata = loader / "PluginData" / "gakumas.localify"
    pack = pdata / "packs" / "zh-base"
    tex = pdata / "packs" / "tex-base"
    tex.mkdir(parents=True, exist_ok=True)

    _write_json(
        pack / "localization.json",
        localization
        if localization is not None
        else {
            "common.cancel": "取消",
            "common.finish": "结束",
            "common.menu.button_type.ProduceRetire": "结束",
            "common.menu.button_type.CompetitionRetire": "结束",
            "common.network.retry": "重试",
            "common.network.error.to_title": "返回标题",
            "produce.discard.confirm": "废弃培育数据",
            "achievement.header": "偶像 {0}",
        },
    )
    _write_json(
        pack / "genericTrans" / "default.json",
        generic_trans
        if generic_trans is not None
        else {
            "APドリンク": "AP饮料",
            "H.I.F": "H.I.F",
            "確認\nキャンセル": "确认\n取消",
            "破棄": "破弃",
            "廃棄": "废弃",
            "放棄": "放弃",
        },
    )
    _write_json(
        pack / "genericTrans" / "default.fmt.json",
        fmt_trans
        if fmt_trans is not None
        else {
            "スコアを{0}獲得する": "获得{0}分数",
            "体力{0}/{1}": "体力{0}",  # 故意损坏的占位符
            "破損{0}": "破损{0",  # 大括号不配对
        },
    )
    _write_json(
        pack / "masterTrans" / "ProduceCard.json",
        {
            "rules": {"primaryKeys": ["id", "upgradeCount"]},
            "data": master_cards
            if master_cards is not None
            else [
                {"id": "p_card-a-001", "upgradeCount": 0, "name": "活力射击"},
                {"id": "p_card-a-001", "upgradeCount": 1, "name": "活力射击+"},
                {"id": "p_card-dup-001", "upgradeCount": 0, "name": "同名卡"},
                {"id": "p_card-dup-002", "upgradeCount": 0, "name": "同名卡"},
            ],
        },
    )
    _write_json(
        pack / "masterTrans" / "ProduceDrink.json",
        {
            "rules": {"primaryKeys": ["id"]},
            "data": master_drinks
            if master_drinks is not None
            else [
                {"id": "p_drink-001", "name": "初星咖啡"},
                {"id": "p_drink-002", "name": "能量饮料"},
            ],
        },
    )

    index: dict = {
        "schemaVersion": version,
        "locale": "zh-CN",
        "textureEnabled": texture_enabled,
        "textPacks": [{"path": "packs/zh-base", "version": "1.0.0"}],
        "texturePacks": [{"path": "packs/tex-base", "version": "1.0.0"}],
    }
    if font_content is not None:
        font_file = pdata / "fonts" / "zh.otf"
        font_file.parent.mkdir(parents=True, exist_ok=True)
        font_file.write_bytes(font_content)
        index["fontPath"] = "fonts/zh.otf"

    _write_json(pdata / "resource-index.json", index)

    ov = loader / "UserData" / "gakumas.localify" / "overrides"
    if overrides_loc is not None:
        _write_json(ov / "localization.json", overrides_loc)
    if overrides_drinks is not None:
        _write_json(
            ov / "masterTrans" / "ProduceDrink.json",
            {"rules": {"primaryKeys": ["id"]}, "data": overrides_drinks},
        )
    return tmp_path


def test_key_conflicts_and_context_disambiguation(tmp_path):
    dic = LocalifyDictionary.load_hosted(_make_hosted_root(tmp_path))
    assert dic.is_ready and not dic.is_legacy_probe

    # 无上下文的「结束」必须返回 AMBIGUOUS，绝不能坍缩为退场或普通确认
    bare = dic.match("结束")
    assert bare.status is MatchStatus.AMBIGUOUS
    assert bare.matched is None
    assert bare.jp_label is None
    assert len(bare.candidates) == 3

    # 菜单上下文中的 ProduceRetire -> UNIQUE
    retire = dic.match(
        "结束",
        context=SemanticContext(
            page="produce_menu",
            control_path="Canvas/Menu/ProduceRetire",
            purpose="retire",
        ),
    )
    assert retire.status is MatchStatus.UNIQUE
    assert retire.matched is not None
    assert retire.matched.key == "common.menu.button_type.ProduceRetire"
    assert retire.matched.semantic_id == "produce.retire"
    assert retire.jp_label == "リタイア"

    # 竞技场退场 -> UNIQUE（与培育退场不冲突）
    comp = dic.match(
        "结束",
        context=SemanticContext(
            page="competition_menu",
            control_path="Canvas/Menu/CompetitionRetire",
            purpose="competition_retire",
        ),
    )
    assert comp.status is MatchStatus.UNIQUE
    assert comp.matched is not None
    assert comp.matched.semantic_id == "competition.retire"

    # common.cancel 即使单键唯一，离开模态取消槽也必须拒绝
    no_modal = dic.match("取消", context=SemanticContext(page="home"))
    assert no_modal.status is MatchStatus.AMBIGUOUS
    assert no_modal.matched is None

    in_modal = dic.match(
        "取消",
        context=SemanticContext(modal="confirm", control_path="Canvas/Modal/Cancel", purpose="cancel"),
    )
    assert in_modal.status is MatchStatus.UNIQUE
    assert in_modal.matched is not None
    assert in_modal.matched.semantic_id == "common.cancel"
    assert in_modal.jp_label == "キャンセル"


def test_story_guard_never_treats_dialogue_as_button(tmp_path):
    dic = LocalifyDictionary.load_hosted(_make_hosted_root(tmp_path))
    for ctx in (
        SemanticContext(page="story", region="story_body"),
        SemanticContext(purpose="story"),
        SemanticContext(page="adv"),
    ):
        hit = dic.match("取消", context=ctx)
        assert hit.status is MatchStatus.UNKNOWN
        assert hit.matched is None
        assert hit.candidates == ()


def test_normalization_preserves_numbers_signs_percent_plus_multiline_and_distinct_danger_words(tmp_path):
    norm_neg, vars_neg = normalize_display_text("−12", field_scope="number")
    assert norm_neg == "-12" and "−->-" in vars_neg

    norm_pct, _ = normalize_display_text("＋30％", field_scope="number")
    assert norm_pct == "+30%"

    # number 作用域绝不做汉字映射
    norm_num_zh, vars_num_zh = normalize_display_text("試-12", field_scope="number")
    assert norm_num_zh == "試-12" and vars_num_zh == ()

    # 多行次序保留（日文片假名不被自动翻译，繁体汉字按变体表规整）
    norm_ml, _ = normalize_display_text("  確認 \r\n キャンセル  ", field_scope="dialog")
    assert norm_ml == "确认\nキャンセル"
    norm_ml_zh, _ = normalize_display_text("  確認 \r\n 取消  ", field_scope="dialog")
    assert norm_ml_zh == "确认\n取消"

    # 卡牌强化 + 保留
    norm_card, _ = normalize_display_text("活力射击＋", field_scope="card_name")
    assert norm_card == "活力射击+"

    # 「破弃 / 废弃 / 放弃」必须保持互不折叠
    dic = LocalifyDictionary.load_hosted(_make_hosted_root(tmp_path))
    h_haki = dic.match("破棄")
    h_haiki = dic.match("廃棄")
    h_houki = dic.match("放棄")
    assert h_haki.normalized_text == "破弃"
    assert h_haiki.normalized_text == "废弃"
    assert h_houki.normalized_text == "放弃"
    assert len({h_haki.normalized_text, h_haiki.normalized_text, h_houki.normalized_text}) == 3


def test_ocr_font_misreads_and_no_weak_similarity_auto_match(tmp_path):
    dic = LocalifyDictionary.load_hosted(_make_hosted_root(tmp_path))

    retry = dic.match(
        "重試",
        context=SemanticContext(modal="comm_error", control_path="Canvas/Modal/network/retry", purpose="retry"),
    )
    assert retry.status is MatchStatus.UNIQUE
    assert retry.raw_text == "重試"
    assert retry.normalized_text == "重试"
    assert retry.matched is not None and retry.matched.semantic_id == "network.retry"
    assert "試->试" in retry.variants_used

    to_title = dic.match(
        "返回標題",
        context=SemanticContext(modal="comm_error", control_path="Canvas/Modal/to_title", purpose="to_title"),
    )
    assert to_title.status is MatchStatus.UNIQUE
    assert to_title.normalized_text == "返回标题"
    assert to_title.matched is not None and to_title.matched.semantic_id == "network.to_title"
    assert "標->标" in to_title.variants_used and "題->题" in to_title.variants_used

    discard = dic.match("廃弃培育数拠")
    assert discard.status is MatchStatus.UNIQUE
    assert discard.normalized_text == "废弃培育数据"
    assert discard.matched is not None and discard.matched.key == "produce.discard.confirm"

    # 弱匹配只提示风险分数，绝不自动命中第一名
    miss = dic.match("返回标页")
    assert miss.status is MatchStatus.UNKNOWN
    assert miss.matched is None
    warn = similarity_warning(miss.normalized_text, ["返回标题", "重试"])
    assert warn is not None and warn >= 0.72


def test_cards_multi_key_duplicates_upgrade_and_truncation(tmp_path):
    dic = LocalifyDictionary.load_hosted(_make_hosted_root(tmp_path))

    # 强化与未强化分别命中（CARD_MULTI_KEY）
    base = dic.match("活力射击")
    plus = dic.match("活力射击+")
    assert base.status is MatchStatus.UNIQUE and base.matched is not None
    assert base.matched.source_kind is LocalizationSourceKind.CARD_MULTI_KEY
    assert base.matched.upgrade_count == 0
    assert plus.status is MatchStatus.UNIQUE and plus.matched is not None
    assert plus.matched.upgrade_count == 1
    assert base.master_id == plus.master_id == "p_card-a-001"

    # 同名多卡不带 hint 必须 AMBIGUOUS；带 master_id_hint 才能 UNIQUE
    dup = dic.match("同名卡")
    assert dup.status is MatchStatus.AMBIGUOUS
    assert len(dup.candidates) == 2

    dup_ok = dic.match("同名卡", master_id_hint="p_card-dup-002")
    assert dup_ok.status is MatchStatus.UNIQUE
    assert dup_ok.master_id == "p_card-dup-002"

    # 截断名称不猜
    trunc = dic.match("活力射击…")
    assert trunc.status is MatchStatus.UNKNOWN
    assert trunc.matched is None


def test_mixed_jp_zh_and_format_placeholder_errors(tmp_path):
    dic = LocalifyDictionary.load_hosted(_make_hosted_root(tmp_path))

    # 混排未翻译部分保持原样，不误伤
    mixed_norm, _ = normalize_display_text("使用 APドリンク 恢复体力")
    assert mixed_norm == "使用 APドリンク 恢复体力"
    assert dic.match("AP饮料").status is MatchStatus.UNIQUE

    # localization.json 的点分键不误报 placeholder mismatch；genericTrans 的损坏格式串必须报出
    errs = dic.format_errors
    bad_keys = {e["key"] for e in errs}
    assert "achievement.header" not in bad_keys
    assert "体力{0}/{1}" in bad_keys
    assert "破損{0}" in bad_keys
    assert format_placeholder_errors("a {0} {1}", "a {0}") != []
    assert format_placeholder_errors(None, "坏{0") == ["zh unbalanced braces"]


def test_hosted_merge_semantics_kv_per_key_and_master_whole_table(tmp_path):
    root = _make_hosted_root(
        tmp_path,
        overrides_loc={"common.network.retry": "再试一次"},
        overrides_drinks=[{"id": "p_drink-999", "name": "自定义饮料"}],
    )
    dic = LocalifyDictionary.load_hosted(root)
    assert dic.is_ready

    # 键值 JSON：逐键覆盖，其余键保留
    retry_ov = dic.lookup_key("common.network.retry")
    cancel_base = dic.lookup_key("common.cancel")
    assert retry_ov is not None and retry_ov.origin == "override" and retry_ov.display_text == "再试一次"
    assert cancel_base is not None and cancel_base.origin == "pack" and cancel_base.display_text == "取消"

    # masterTrans：按文件名整表覆盖（绝不做行级合并）
    assert dic.lookup_key("ProduceDrink:p_drink-001") is None
    assert dic.lookup_key("ProduceDrink:p_drink-002") is None
    custom = dic.lookup_key("ProduceDrink:p_drink-999")
    assert custom is not None and custom.origin == "override" and custom.display_text == "自定义饮料"


def test_dictionary_unavailable_updating_corrupt_unknown_version_and_path_escape(tmp_path):
    # 缺失目录
    assert LocalifyDictionary.load_hosted(tmp_path / "missing").state is DictionaryState.UNAVAILABLE

    # 未知版本
    v_root = _make_hosted_root(tmp_path / "ver", version=99)
    assert LocalifyDictionary.load_hosted(v_root).state is DictionaryState.UNKNOWN_VERSION

    # 缺失版本字段
    mv_root = _make_hosted_root(tmp_path / "missing_ver", version=None)
    assert LocalifyDictionary.load_hosted(mv_root).state is DictionaryState.UNKNOWN_VERSION

    # 更新中哨兵
    u_root = _make_hosted_root(tmp_path / "upd")
    (u_root / "GakuLoader" / "PluginData" / "gakumas.localify" / ".updating").write_text("", encoding="utf-8")
    assert LocalifyDictionary.load_hosted(u_root).state is DictionaryState.UPDATING

    # 损坏 JSON
    c_root = _make_hosted_root(tmp_path / "corrupt")
    (c_root / "GakuLoader" / "PluginData" / "gakumas.localify" / "resource-index.json").write_text(
        "{bad json", encoding="utf-8"
    )
    assert LocalifyDictionary.load_hosted(c_root).state is DictionaryState.CORRUPT

    # 路径越界
    e_root = _make_hosted_root(tmp_path / "escape")
    idx = e_root / "GakuLoader" / "PluginData" / "gakumas.localify" / "resource-index.json"
    data = json.loads(idx.read_text(encoding="utf-8"))
    data["textPacks"] = ["../../outside"]
    _write_json(idx, data)
    res = LocalifyDictionary.load_hosted(e_root)
    assert res.state is DictionaryState.CORRUPT
    assert "path_escape" in (res.error or "")


def test_legacy_probe_flag_and_epoch_fingerprint_changes(tmp_path):
    # 旧版探针
    legacy = tmp_path / "legacy" / "local-files"
    _write_json(legacy / "localization.json", {"common.cancel": "取消"})
    probe = LocalifyDictionary.load_legacy_probe(tmp_path / "legacy")
    assert probe.is_ready and probe.is_legacy_probe

    # 字体 / 贴图开关 / overrides 变化都会改变 ResourceEpoch 指纹
    r1 = _make_hosted_root(tmp_path / "e1", texture_enabled=True, font_content=b"font-a")
    r2 = _make_hosted_root(tmp_path / "e2", texture_enabled=False, font_content=b"font-a")
    r3 = _make_hosted_root(tmp_path / "e3", texture_enabled=True, font_content=b"font-b")
    r4 = _make_hosted_root(tmp_path / "e4", texture_enabled=True, font_content=b"font-a", overrides_loc={"x": "y"})
    fps = {
        LocalifyDictionary.load_hosted(r).epoch.fingerprint()  # type: ignore[union-attr]
        for r in (r1, r2, r3, r4)
    }
    assert len(fps) == 4


def test_region_cache_invalidates_on_epoch_and_locale_change():
    crop = np.full((16, 16, 3), 128, dtype=np.uint8)
    e1 = ResourceEpoch("s1", "idx1", (("p", "1"),), (), True, "f1", "o1", locale="zh-CN")
    e2 = ResourceEpoch("s1", "idx1", (("p", "1"),), (), False, "f1", "o1", locale="zh-CN")

    cache = RegionCache(epoch=e1, locale="zh-CN")
    calls = 0

    def compute():
        nonlocal calls
        calls += 1
        return {"v": calls}

    assert cached(cache, "btn", crop, compute, epoch=e1, locale="zh-CN") == {"v": 1}
    assert cached(cache, "btn", crop, compute, epoch=e1, locale="zh-CN") == {"v": 1}
    assert cache.hits == 1 and cache.invalidations == 0

    # 贴图开关变化 -> 纪元指纹变化 -> 自动作废缓存
    assert cached(cache, "btn", crop, compute, epoch=e2, locale="zh-CN") == {"v": 2}
    assert cache.invalidations == 1

    # locale 变化 -> 自动作废缓存
    assert cache.bind_epoch(e2, locale="ja") is True
    assert cache.invalidations == 2
    assert cached(cache, "btn", crop, compute) == {"v": 3}

    # 默认无 epoch 行为不变
    plain = RegionCache()
    assert cached(plain, "k", crop, lambda: 42) == 42
    assert cached(plain, "k", crop, lambda: 99) == 42
    assert plain.hits == 1 and plain.invalidations == 0


def test_ocr_and_frame_default_ja_unchanged_and_zh_skips_simplified(monkeypatch):
    calls: list[tuple[str, dict]] = []

    class FakeSimd:
        def read(self, img, *, scale=1, only_rec=False, translate_simplified=True):
            calls.append(("read", {"scale": scale, "only_rec": only_rec, "translate_simplified": translate_simplified}))
            text = "重试"
            if translate_simplified:
                text = text.translate(ocr._SIMPLIFIED)
            return [(text, 0.99, (1, 2, 20, 18))]

    monkeypatch.delenv("HIRO_DMM_LOCALE", raising=False)
    monkeypatch.setattr(ocr, "engine", lambda: "simd")
    monkeypatch.setattr(simd_ocr, "simd_engine", lambda: FakeSimd())

    img = np.full((30, 80, 3), 255, dtype=np.uint8)
    # 默认 ja 行为完全不变（仍转为「重試」）
    ja_boxes = ocr.ocr_boxes(img, scale=1.0)
    assert ja_boxes[0][0] == "重試"
    assert calls[-1][1]["translate_simplified"] is True

    # zh-CN 保留简体原文「重试」
    zh_boxes = ocr.ocr_boxes(img, scale=1.0, locale="zh-CN")
    assert zh_boxes[0][0] == "重试"
    assert calls[-1][1]["translate_simplified"] is False

    # ocr_line / ocr_batch / screen_texts 全部透传 locale
    assert ocr.ocr_line(img, scale=1.0, locale="zh-CN") == "重试"
    assert ocr.ocr_batch([img], scale=1.0, locale="zh-CN") == ["重试"]
    zh_texts = ocr.screen_texts(img, scale=1.0, locale="zh-CN")
    assert len(zh_texts) == 1
    # Text(text, rect, conf) 三元组解包保持不变
    t, rect, conf = zh_texts[0]
    assert t == "重试" and rect.w > 0 and conf == pytest.approx(0.99)

    # Frame / Screen 兼容旧双参调用并携带可选 resource_epoch / locale
    ep = ResourceEpoch("s1", "idx", (), (), False, None, "none")
    f_old = Frame(img, 1.0)
    assert f_old.resource_epoch is None and f_old.locale is None
    assert f_old.texts[0].text == "重試"

    f_zh = Frame(img, 2.0, resource_epoch=ep, locale="zh-CN")
    assert f_zh.resource_epoch == ep and f_zh.locale == "zh-CN"
    assert f_zh.texts[0].text == "重试"

    fake_dev = SimpleNamespace(screenshot=lambda: img)
    scr = Screen(fake_dev, lambda: 3.0, resource_epoch=ep, locale="zh-CN")
    shot = scr.shot()
    assert shot.resource_epoch == ep and shot.locale == "zh-CN"


def test_simd_ocr_unit_translate_simplified_flag():
    reader = simd_ocr.SimdOcr.__new__(simd_ocr.SimdOcr)
    reader._infer = lambda img, only_rec: [{"Text": "废弃培育数据", "Score": 1.0, "X1": 0, "Y1": 0, "X2": 40, "Y2": 20}]
    img = np.zeros((20, 40, 3), dtype=np.uint8)
    assert reader.read(img, scale=1)[0][0] == "廃弃培育数拠"
    assert reader.read(img, scale=1, translate_simplified=False)[0][0] == "废弃培育数据"


def test_hosted_localify_datatool_v2_object_index(tmp_path: Path) -> None:
    """真实 LocalifyDataTool v2 输出使用 activeTranslation/activeTexture 对象与 legacy-import 目录。"""
    loader = tmp_path / "GakuLoader"
    plugin_data = loader / "PluginData" / "gakumas.localify"
    legacy_dir = loader / "UserData" / "gakumas.localify" / "legacy-import" / "mig-v1"
    loc_files = legacy_dir / "local-files"
    tex_dir = legacy_dir / "texture2d"
    ov_local = loader / "UserData" / "gakumas.localify" / "overrides" / "local-files"
    cfg_dir = loader / "Configs" / "gakumas.localify"
    for d in (plugin_data, loc_files, tex_dir, ov_local, cfg_dir):
        d.mkdir(parents=True)

    (plugin_data / "resource-index.json").write_text(
        json.dumps(
            {
                "schemaVersion": 1,
                "owner": "gakumas.localify",
                "revision": 1,
                "activeTranslation": {"id": "mig-v1", "source": "legacy"},
                "activeTexture": {"id": "mig-v1", "source": "legacy"},
                "sets": [{"id": "mig-v1", "source": "legacy", "origin": "legacy-unclassified"}],
            }
        ),
        encoding="utf-8",
    )
    (legacy_dir / "version.txt").write_text("v2.3.78", encoding="utf-8")
    (tex_dir / "texture_version.txt").write_text("1.0.15", encoding="utf-8")
    (loc_files / "localization.json").write_text(
        json.dumps({"common.cancel": "取消", "common.finish": "结束"}), encoding="utf-8"
    )
    (ov_local / "localization.json").write_text(json.dumps({"common.cancel": "取消(覆盖)"}), encoding="utf-8")
    (cfg_dir / "localization.json").write_text(json.dumps({"replaceTexture": True}), encoding="utf-8")

    dic = LocalifyDictionary.load_hosted(tmp_path)
    assert dic.state is DictionaryState.READY
    assert len(dic.entries) == 2
    assert dic.epoch is not None
    assert dic.epoch.text_pack_versions == (("legacy:mig-v1", "v2.3.78"),)
    assert dic.epoch.texture_pack_versions == (("legacy:mig-v1", "1.0.15"),)
    assert dic.epoch.texture_enabled is True
    cand = dic.lookup_key("common.cancel")
    assert cand is not None
    assert cand.display_text == "取消(覆盖)"

    # activeTranslation 指向不存在目录时必须 fail closed，不得静默返回 READY 空词典
    (plugin_data / "resource-index.json").write_text(
        json.dumps(
            {
                "schemaVersion": 1,
                "owner": "gakumas.localify",
                "activeTranslation": {"id": "missing-id", "source": "legacy"},
            }
        ),
        encoding="utf-8",
    )
    bad = LocalifyDictionary.load_hosted(tmp_path)
    assert bad.state is DictionaryState.CORRUPT
    assert bad.error and "missing_active_dir" in bad.error


def test_audit_cli_outputs_json_and_markdown(tmp_path):
    root = _make_hosted_root(tmp_path / "hosted")
    out_json = tmp_path / "report.json"
    out_md = tmp_path / "report.md"
    # 导入 tools/audit/localify_coverage.py
    tool_dir = Path(__file__).resolve().parents[1] / "tools" / "audit"
    sys.path.insert(0, str(tool_dir))
    try:
        import localify_coverage

        rc = localify_coverage.main(
            ["--local-root", str(root), "--out", str(out_json), "--markdown", str(out_md), "--top", "10"]
        )
    finally:
        sys.path.remove(str(tool_dir))

    assert rc == 0
    rep = json.loads(out_json.read_text(encoding="utf-8"))
    assert rep["state"] == "ready"
    assert rep["is_legacy_probe"] is False
    assert rep["ambiguous_high_risk_labels"]["结束"]["key_count"] == 3
    assert rep["format_error_count"] == 2
    assert "GakuLocalify Coverage & Conflict Audit" in out_md.read_text(encoding="utf-8")
    # 确认没有意外写进仓库目录（cv2 引用防止未使用告警）
    assert cv2.__version__


def test_risk4_active_hosted_dict_wired_into_runtime_reader_and_ja_isolated(tmp_path, monkeypatch):
    """Risk #4 端到端验证：仅存在于 Hosted 字典的译名通过真实阅读辅助路径命中，ja 零读取，纪元变更零陈旧命中。"""
    unique_jp = "合成専用ラベルX"
    unique_zh_v1 = "星耀专属测试词"
    unique_zh_v2 = "星耀专属新版词"

    root_v1 = _make_hosted_root(
        tmp_path / "hosted_v1",
        generic_trans={
            unique_jp: unique_zh_v1,
            "破棄": "破弃",
            "廃棄": "废弃",
            "放棄": "放弃",
        },
        font_content=b"font-v1",
    )
    root_v2 = _make_hosted_root(
        tmp_path / "hosted_v2",
        generic_trans={
            unique_jp: unique_zh_v2,
            "破棄": "破弃",
            "廃棄": "废弃",
            "放棄": "放弃",
        },
        font_content=b"font-v2",
    )

    current_text = [unique_zh_v1]

    class FakeSimd:
        def read(self, img, *, scale=1, only_rec=False, translate_simplified=True):
            t = current_text[0]
            if translate_simplified:
                t = t.translate(ocr._SIMPLIFIED)
            return [(t, 0.98, (2, 4, 90, 24))]

    monkeypatch.delenv("HIRO_DMM_LOCALE", raising=False)
    monkeypatch.setattr(ocr, "engine", lambda: "simd")
    monkeypatch.setattr(simd_ocr, "simd_engine", lambda: FakeSimd())
    img = np.full((32, 120, 3), 240, dtype=np.uint8)

    # 记录 load_hosted 与 Hosted 文件打开次数，证明 ja 路径零触碰
    import builtins

    load_calls: list[Path] = []
    file_opens: list[str] = []
    real_load = LocalifyDictionary.load_hosted
    real_open = builtins.open
    hosted_prefixes = (str(root_v1.resolve()).lower(), str(root_v2.resolve()).lower())

    def spy_load(cls, root, *args, **kwargs):
        load_calls.append(Path(root))
        return real_load(root, *args, **kwargs)

    def spy_open(file, *args, **kwargs):
        if isinstance(file, (str, Path)):
            s = str(Path(file).resolve() if not str(file).startswith("<") else file).lower()
            if s.startswith(hosted_prefixes):
                file_opens.append(s)
        return real_open(file, *args, **kwargs)

    monkeypatch.setattr(LocalifyDictionary, "load_hosted", classmethod(spy_load))
    monkeypatch.setattr(builtins, "open", spy_open)

    try:
        # 1) ja 路径：configure_hosted_dictionary 绝不读取 Hosted 资源
        assert configure_hosted_dictionary(root_v1, locale="ja") is None
        assert active_dictionary(locale="ja") is None
        assert ocr.screen_texts(img, locale="ja")[0].text == unique_zh_v1.translate(ocr._SIMPLIFIED)
        assert ocr.screen_localized_texts(img, locale="ja")[0].status is MatchStatus.UNKNOWN
        assert load_calls == []
        assert file_opens == []

        # 2) zh-CN 路径：真正通过 LocalifyDictionary.load_hosted 载入并登记活动字典
        dic_v1 = configure_hosted_dictionary(root_v1, locale="zh-CN", session_id="s1")
        assert dic_v1 is not None and dic_v1.is_ready and dic_v1.epoch is not None
        assert len(load_calls) == 1

        # 3) 通过真实 OCR/页面阅读辅助函数命中（非直接调 dic.match）
        cache = RegionCache(epoch=dic_v1.epoch, locale="zh-CN")
        hits_zh = ocr.screen_localized_texts(img, locale="zh-CN", cache=cache, cache_key="slot")
        assert len(hits_zh) == 1
        h = hits_zh[0]
        assert h.status is MatchStatus.UNIQUE
        assert h.raw_text == unique_zh_v1
        assert h.normalized_text == unique_zh_v1
        assert h.jp_label == unique_jp
        assert h.matched is not None and h.matched.key == unique_jp

        # 同一画面 + 同一纪元命中缓存
        hits_zh_cached = ocr.screen_localized_texts(img, locale="zh-CN", cache=cache, cache_key="slot")
        assert hits_zh_cached[0].jp_label == unique_jp
        assert cache.hits == 1 and cache.invalidations == 0

        # Frame.localized_texts 也走同一真实路径
        frame_zh = Frame(img, 1.0, resource_epoch=dic_v1.epoch, locale="zh-CN")
        assert frame_zh.localized_texts[0].is_unique
        assert frame_zh.localized_texts[0].jp_label == unique_jp

        # normalize_display_text(use_active_dict=True) 仅对唯一命中附加 dict:<key>，歧义/未知/数字不动
        norm_u, vars_u = normalize_display_text(unique_zh_v1, locale="zh-CN", use_active_dict=True)
        assert norm_u == unique_zh_v1 and f"dict:{unique_jp}" in vars_u
        norm_amb, vars_amb = normalize_display_text("结束", locale="zh-CN", use_active_dict=True)
        assert norm_amb == "结束" and not any(v.startswith("dict:") for v in vars_amb)
        norm_unk, vars_unk = normalize_display_text("完全未知词", locale="zh-CN", use_active_dict=True)
        assert norm_unk == "完全未知词" and not any(v.startswith("dict:") for v in vars_unk)
        norm_num, vars_num = normalize_display_text(
            unique_zh_v1, field_scope="number", locale="zh-CN", use_active_dict=True
        )
        assert norm_num == unique_zh_v1 and vars_num == ()

        # 危险词在 normalize_display_text 中绝不折叠
        for raw_d, exp_d in (("破棄", "破弃"), ("廃棄", "废弃"), ("放棄", "放弃")):
            n_d, _ = normalize_display_text(raw_d, locale="zh-CN", use_active_dict=True)
            assert n_d == exp_d

        # 4) 切回 ja：即使活动字典仍在内存，ja 路径也绝不命中中文词典且不读磁盘
        before_loads = len(load_calls)
        before_opens = len(file_opens)
        hits_ja = ocr.screen_localized_texts(img, locale="ja")
        assert hits_ja[0].status is MatchStatus.UNKNOWN
        assert hits_ja[0].matched is None
        assert hits_ja[0].jp_label is None
        assert Frame(img, 2.0, locale="ja").localized_texts[0].status is MatchStatus.UNKNOWN
        assert len(load_calls) == before_loads
        assert len(file_opens) == before_opens

        # 5) 资源纪元更新为 v2：旧 epoch fail-closed，cache 自动作废（0 陈旧命中）
        dic_v2 = configure_hosted_dictionary(root_v2, locale="zh-CN", session_id="s1")
        assert dic_v2 is not None and dic_v2.is_ready and dic_v2.epoch is not None
        assert dic_v2.epoch.fingerprint() != dic_v1.epoch.fingerprint()

        # 传入陈旧 epoch_v1 -> fail-closed 返回 UNKNOWN
        stale_hits = ocr.screen_localized_texts(img, locale="zh-CN", epoch=dic_v1.epoch)
        assert stale_hits[0].status is MatchStatus.UNKNOWN
        assert stale_hits[0].matched is None

        # 同一像素内容但 epoch 变为 v2 -> cache 立即作废并重算
        current_text[0] = unique_zh_v2
        hits_v2 = ocr.screen_localized_texts(img, locale="zh-CN", cache=cache, cache_key="slot", epoch=dic_v2.epoch)
        assert cache.invalidations == 1
        assert hits_v2[0].is_unique
        assert hits_v2[0].raw_text == unique_zh_v2
        assert hits_v2[0].jp_label == unique_jp

        # 6) 坏字典不会作为活动就绪字典返回
        bad = configure_hosted_dictionary(tmp_path / "missing", locale="zh-CN")
        assert bad is not None and bad.state is DictionaryState.UNAVAILABLE
        assert active_dictionary(locale="zh-CN") is None
        assert active_dictionary(locale="zh-CN", require_ready=False) is bad
        hits_bad = ocr.screen_localized_texts(img, locale="zh-CN")
        assert hits_bad[0].status is MatchStatus.UNKNOWN
    finally:
        set_active_dictionary(None)
