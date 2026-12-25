"""N99：设置页「运行环境」日志末尾出现给开发者的命令（Mac：HIRO_SUPPORT_SET=… tools/play_game.py；Windows：scripts\\play.ps1 -Device mumu …），
小白看不懂。桌面版给玩家装时传 HIRO_SETUP_EXTRAS=play（app/bootstrap.go，不装 dev 组）：这时只说「装好了」，开发者命令只在装了 dev 组时打印。"""

import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
MARK = "# 收尾提示"  # 两个脚本收尾那段的开头
DEV_WORDS = ("play_game.py", "HIRO_SUPPORT_SET", "play.ps1", "pytest")


def _tail(script: str) -> str:
    text = (ROOT / "scripts" / script).read_text(encoding="utf-8")
    assert MARK in text, f"{script} 没有「{MARK}」段"
    return text[text.index(MARK) :]


@pytest.mark.parametrize(("extras", "dev"), [("play", False), ("dev,play", True), ("play,dev", True)])
def test_setup_sh_tail_hides_dev_commands_for_player_install(extras, dev):
    out = subprocess.run(
        ["bash", "-c", f"EXTRAS={extras}\n{_tail('setup.sh')}"], capture_output=True, text=True, check=True
    ).stdout
    assert "装好了" in out
    assert any(w in out for w in DEV_WORDS) is dev, out


def test_setup_ps1_dev_commands_only_in_dev_branch():
    """本机跑不了 PowerShell：按文本核。收尾段里开发者命令都在 `if ($Extras -match "dev")` 那块里，块外只说「装好了」；
    自检的 Python 段（@' … '@）里不再写 play.ps1（原来没设 HIRO_DEVICE 时打印「开局用 scripts\\play.ps1 -Device mumu」）。"""
    tail = _tail("setup.ps1")
    head, sep, rest = tail.partition('if ($Extras -match "dev") {')
    assert sep, "收尾段没有 dev 分支"
    block = rest[: rest.index("\n}")]
    after = rest[rest.index("\n}") + 2 :]
    assert "装好了" in head + after
    for w in DEV_WORDS:
        assert w not in head and w not in after, w
    assert "play.ps1" in block and "pytest" in block
    text = (ROOT / "scripts" / "setup.ps1").read_text(encoding="utf-8")
    selfcheck = text[text.index('Step "6/6 自检"') : text.index(MARK)]
    assert "play.ps1" not in selfcheck
