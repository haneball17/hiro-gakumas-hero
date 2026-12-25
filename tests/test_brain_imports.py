"""策略层照搬部分：不装 KAA / kotonebot / 私有模拟器也能导入；提示词都带版本号。"""

import subprocess
import sys

MODULES = [
    "hiro.brain.llm",
    "hiro.brain.rules",
    "hiro.brain.state",
    "hiro.brain.battle",
    "hiro.brain.cards",
    "hiro.brain.pick",
    "hiro.brain.pitem",
    "hiro.state.knowledge",
    "hiro.state.memory_priority",
]


def test_imports_without_private_deps():
    # 在独立解释器里导入，避免把已被其他模块引用的类换成另一个同名类。
    script = """
import importlib
import sys

for name in ("kaa", "kotonebot", "gakumas_exam", "gakumas_produce"):
    sys.modules[name] = None
for name in sys.argv[1:]:
    importlib.import_module(name)
"""
    subprocess.run([sys.executable, "-c", script, *MODULES], check=True)


def test_profile_and_prompts():
    from hiro.brain.llm import prompt_version
    from hiro.brain.state import CAMPUS_HIRO

    assert CAMPUS_HIRO.name
    for name in ("exam.md", "action_select.md", "card_pick.md"):
        assert prompt_version(name)
