"""app/extplugin/plugin_rules.json（插件市场 / 桌面端校验 plugin.json 用的允许列表）和运行时的表一致。

服务器（gakumas-bench server/plugin_rules.json）用同一份文件；这里改了要同步过去。
"""

import json
from pathlib import Path

from hiro.contracts.observation import FIELD_CATALOG
from hiro.strategy import EXAM_MODES, PRODUCE_PAGES, TOPS_PAGES

RULES = Path(__file__).resolve().parents[1] / "app" / "extplugin" / "plugin_rules.json"


def test_plugin_rules_match_runtime() -> None:
    rules = json.loads(RULES.read_text(encoding="utf-8"))
    assert rules["modes"] == list(EXAM_MODES)
    assert rules["tops_pages"] == list(TOPS_PAGES)
    assert rules["produce_pages"] == list(PRODUCE_PAGES)
    assert sorted(rules["source_pages"]) == sorted(FIELD_CATALOG)
    assert rules["kinds"] == ["exam_advisor", "produce_advisor", "observation_source"]
