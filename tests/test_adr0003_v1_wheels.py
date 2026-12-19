import json

from tools.compat_verify import ROOT, load_toml
from tools.compat_wheels import exported_candidate, select_revisions, validate_rows

import pytest

pytestmark = [pytest.mark.synthetic, pytest.mark.play_free]


def test_exported_status_cannot_borrow_synthetic_capabilities():
    from tools.compat_matrix import run_cross_version_matrix

    cfg = load_toml(ROOT / "compat/matrix.toml")
    fixtures = ROOT / "compat/fixtures"
    bundle = json.loads((fixtures / "r4g_protocol_vectors.json").read_text(encoding="utf-8"))
    observed = exported_candidate(cfg, bundle, active_hiro_key="candidate_h")
    assert observed["gaku"]["candidate_g"]["plugin_version"] == "0.2.0-candidate"
    assert "formation_rename_text" not in observed["gaku"]["candidate_g"]["declared_capabilities"]
    assert "input_text" in observed["gaku"]["candidate_g"]["declared_capabilities"]
    assert "input_backspace" in observed["gaku"]["candidate_g"]["declared_capabilities"]

    result = run_cross_version_matrix(ROOT, observed, fixtures / "gaku_protocol_vectors.json", run_isolation=False)
    assert result["ok"]
    assert len(result["entries"]) == 2
    by_id = {entry.cell_id: entry for entry in result["entries"]}

    cur = by_id["current_h_x_candidate_g"]
    assert cur.actual == "blocked"
    assert "missing_capabilities:formation_rename_text" in cur.reasons
    assert cur.artifact_digests["allowed_write_requests"] == "0"
    assert cur.write_requests_on_reject == 0

    cand = by_id["candidate_h_x_candidate_g"]
    assert cand.actual == "compatible_full"
    assert not cand.reasons
    assert cand.artifact_digests["allowed_write_requests"] == "1"
    assert cand.write_requests_on_reject == 0

    bundle["declaredCapabilities"].append("formation_rename_text")
    with pytest.raises(ValueError, match="inconsistent"):
        exported_candidate(cfg, bundle)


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
