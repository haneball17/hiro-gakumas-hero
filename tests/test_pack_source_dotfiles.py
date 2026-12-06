"""精简源码包保留点文件的名字（0.1.3-rc.1 发现）：pack_source 原来用 name.lstrip("./")，
lstrip 剥掉的是开头所有「.」「/」字符，.github → github（没被排除、跟着进包）、.gitignore → gitignore。"""

import importlib.util
import subprocess
import tarfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def _mod():
    spec = importlib.util.spec_from_file_location("pack_assets_bundle", ROOT / "tools/assets/pack_assets_bundle.py")
    assert spec and spec.loader
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


def _git(repo, *args):
    subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True)


def test_pack_source_keeps_dotfile_names_and_excludes_github(tmp_path):
    repo = tmp_path / "repo"
    for rel in (
        ".github/workflows/ci.yml",
        ".gitignore",
        "plugins/p/.keep",
        "src/hiro/a.py",
        "tests/t.py",
        "README.md",
    ):
        p = repo / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text("x", encoding="utf-8")
    _git(repo, "init", "-q")
    _git(repo, "add", "-A")
    _git(repo, "-c", "user.name=t", "-c", "user.email=t@example.com", "commit", "-q", "-m", "init")

    meta = _mod().pack_source(repo, "9.9.9", tmp_path / "out")
    with tarfile.open(tmp_path / "out" / meta["asset"]) as tf:
        names = {n.removeprefix("hiro-src-9.9.9/") for n in tf.getnames()}

    assert ".gitignore" in names and "plugins/p/.keep" in names
    assert "gitignore" not in names
    assert not any(n == "github" or n.startswith(("github/", ".github")) for n in names)
    assert "tests/t.py" not in names and "src/hiro/a.py" in names
