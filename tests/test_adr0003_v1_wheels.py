from tools.compat_verify import ROOT, load_toml
from tools.compat_wheels import select_revisions, validate_rows

import pytest

pytestmark = [pytest.mark.synthetic, pytest.mark.play_free]


def test_untrusted_hiro_revision_never_reaches_build():
    cfg = load_toml(ROOT / "compat/matrix.toml")
    cfg["hiro"]["candidate_h"]["sha"] = "a" * 40
    with pytest.raises(ValueError, match="candidate_h"):
        select_revisions(ROOT, cfg)


def test_missing_cell_and_duplicate_payload_block_matrix():
    cfg = load_toml(ROOT / "compat/matrix.toml")
    rows = {
        key: {"payload": "a" * 64, "cells": [c["cell_id"] for c in cfg["cells"] if c["hiro_key"] == key]}
        for key in cfg["hiro"]
    }
    with pytest.raises(ValueError, match="identical"):
        validate_rows(rows)
    rows["candidate_h"]["payload"] = "b" * 64
    validate_rows(rows)
    rows["current_h"]["cells"].pop()
    with pytest.raises(ValueError, match="cells"):
        validate_rows(rows)
