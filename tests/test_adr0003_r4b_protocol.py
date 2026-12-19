"""ADR-0003 R4-B: R4-G protocol vector consumer verification through H's real formal parsers."""

from __future__ import annotations

import copy
import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

from hiro_local.gaku_client.r2 import decode_r2_ui_snapshot, parse_status_v1
from hiro_local.gaku_client.transport import classify_write_http_response, parse_identity_from_status
from hiro_local_core import (
    ApprovedCombination,
    DecisionPoint,
    ProtocolRange,
    R2Selector,
    StatusV1,
    negotiate,
)

import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from tools.compat_verify import check_protocol_vectors, verify_r4g_protocol_bundle  # noqa: E402

pytestmark = [pytest.mark.synthetic, pytest.mark.play_free]

R4G_BUNDLE = ROOT / "compat" / "fixtures" / "r4g_protocol_vectors.json"
R4G_MANIFEST = ROOT / "compat" / "fixtures" / "gaku_protocol_manifest.json"
LEGACY_VECTORS = ROOT / "compat" / "fixtures" / "gaku_protocol_vectors.json"
FALLBACK_VISION = {"remaining_turns": 4, "hp": 15, "score": 320}


def _load_r4g() -> tuple[dict[str, Any], dict[str, Any]]:
    return (
        json.loads(R4G_BUNDLE.read_text(encoding="utf-8")),
        json.loads(R4G_MANIFEST.read_text(encoding="utf-8")),
    )


def _sample_by_id(bundle: dict[str, Any], sample_id: str) -> dict[str, Any]:
    for item in bundle["samples"]:
        if item["id"] == sample_id:
            return item
    raise KeyError(sample_id)


def test_r4g_bundle_provenance_and_real_parsers_pass() -> None:
    res = verify_r4g_protocol_bundle(R4G_BUNDLE, R4G_MANIFEST, gaku_repo=None)
    assert res["ok"] is True, res["errors"]
    assert res["sample_count"] == 23
    assert res["parsed_positive"] >= 10
    assert res["parsed_rejected"] >= 10
    assert res["provenance"]["sourceSha"] == "ecfd519bce91f8389a7bc07073094d4b3d0202fa"
    assert (
        res["provenance"]["canonicalBundleSha256"] == "d1caff1ee29830d361830a94372567df1f69601ee380218b7bebbcf9cebb8cdc"
    )

    compat_res = check_protocol_vectors(LEGACY_VECTORS, gaku_repo=None)
    assert compat_res.status == "unverified", compat_res.details
    assert compat_res.details["r4g"] is not None
    assert compat_res.details["r4g"]["ok"] is True


def test_r4g_cross_repo_serializer_digests_if_gaku_available() -> None:
    path = os.environ.get("HIRO_GAKU_REPO")
    if not path:
        assert check_protocol_vectors(LEGACY_VECTORS, gaku_repo=None).status == "unverified"
        return
    gaku_wt = Path(path)
    res = verify_r4g_protocol_bundle(R4G_BUNDLE, R4G_MANIFEST, gaku_repo=gaku_wt)
    assert res["ok"] is True, res["errors"]
    assert res["g_serializer_checked"] is True
    assert len(res["serializer_checks"]) == 4
    for rel, state in res["serializer_checks"].items():
        assert state in ("matched_lf", "matched_crlf"), f"{rel}: {state}"


def test_r4g_status_capabilities_versions_and_unknown_fields() -> None:
    bundle, _ = _load_r4g()
    status_body = _sample_by_id(bundle, "status.ok")["body"]
    st = parse_status_v1(status_body)
    assert st.version == "0.2.0-candidate"
    assert st.legacy_decoder_id == "gaku_6fc355e"
    assert st.readiness is False
    assert set(bundle["declaredCapabilities"]) <= st.capabilities
    assert parse_identity_from_status(status_body).pid is None

    # Unknown extra field must be allowed and ignored
    with_extra = copy.deepcopy(status_body)
    with_extra["runtimeReady"] = True
    with_extra["futureUnknownField"] = {"nested": [1, 2, 3]}
    with_extra["protocol"] = [[1, 0, 2]]
    st_extra = parse_status_v1(with_extra)
    assert st_extra.readiness is True

    approved = ApprovedCombination(
        combination_id="r4b-test",
        allowed_capabilities=frozenset(bundle["declaredCapabilities"]),
        allowed_legacy_decoders=frozenset({"gaku_6fc355e"}),
    )
    neg_ok = negotiate(st_extra, approved, frozenset({"r2_exam_direct"}))
    assert neg_ok.ready is True and neg_ok.negotiated_protocol == (1, 1)

    # Major version mismatch must be rejected
    v2 = StatusV1(
        protocol=(ProtocolRange(2, 0, 0),),
        version="2.0.0",
        capabilities=frozenset({"r2_exam_direct"}),
        readiness=True,
    )
    assert negotiate(v2, approved, frozenset({"r2_exam_direct"})).reason == "protocol_major_mismatch"

    # Missing required capability must be rejected
    st_no_r2 = parse_status_v1({**with_extra, "capabilities": ["present_capture"]})
    neg_no_cap = negotiate(st_no_r2, approved, frozenset({"r2_exam_direct"}))
    assert neg_no_cap.ready is False
    assert "r2_exam_direct" in (neg_no_cap.reason or "")


def test_r4g_r2_zero_score_negative_omitted_and_extra_fields() -> None:
    bundle, _ = _load_r4g()
    caps = frozenset(bundle["declaredCapabilities"])
    r2_ok = copy.deepcopy(_sample_by_id(bundle, "r2_exam_direct.ok")["body"])
    r2_ok["examState"]["futureMetric"] = "ignored-ok"

    pt = DecisionPoint(binding_key="pid=42420|dir=synth", exam_id="r2:1", decision_id=1, sample_id="r4g-ok")
    snap = decode_r2_ui_snapshot(r2_ok, point=pt, declared_capabilities=caps)
    assert snap is not None
    assert snap.score == 0
    assert snap.hp == 17
    assert snap.remaining_turns == 9
    assert snap.exam_instance_id == "exam-0x1234"
    assert snap.state_seq == 3
    assert snap.snapshot_seq == 8

    sel = R2Selector(binding_key="pid=42420|dir=synth", exam_id="r2:1", exam_label="r2")
    choice = sel.select(pt, snap, lambda: FALLBACK_VISION)
    assert choice.kind == "direct"
    assert choice.values is not None and choice.values.score == 0

    # Negative values (-1) are omitted (parsed as None) and rejected atomically to vision fallback
    for field_name in ("score", "hp", "remainingTurns"):
        bad = copy.deepcopy(r2_ok)
        bad["examState"][field_name] = -1
        pt_bad = DecisionPoint(
            binding_key="pid=42420|dir=synth", exam_id="r2:1", decision_id=2, sample_id=f"neg-{field_name}"
        )
        snap_bad = decode_r2_ui_snapshot(bad, point=pt_bad, declared_capabilities=caps)
        assert snap_bad is not None
        attr = "remaining_turns" if field_name == "remainingTurns" else field_name
        assert getattr(snap_bad, attr) is None
        res_bad = sel.select(pt_bad, snap_bad, lambda: FALLBACK_VISION)
        assert res_bad.kind == "vision"


@pytest.mark.parametrize(
    ("mutator_name", "mutate", "expected_kind"),
    [
        ("drop_remainingTurns", lambda e: e.pop("remainingTurns"), "vision"),
        ("drop_hp", lambda e: e.pop("hp"), "vision"),
        ("drop_score", lambda e: e.pop("score"), "vision"),
        ("drop_examInstanceId", lambda e: e.pop("examInstanceId"), "vision"),
        ("drop_stateSeq", lambda e: e.pop("stateSeq"), "vision"),
        ("bool_score", lambda e: e.__setitem__("score", True), "vision"),
        ("str_hp", lambda e: e.__setitem__("hp", "not-a-number"), "vision"),
        ("unavailable", lambda e: e.__setitem__("available", False), "vision"),
        ("untrusted_sourceKind", lambda e: e.__setitem__("sourceKind", "legacy_placeholder"), "vision"),
        ("unstable", lambda e: e.__setitem__("stable", False), "vision"),
        ("occluded", lambda e: e.__setitem__("occluded", True), "vision"),
        ("modal_open", lambda e: e.__setitem__("modalOpen", True), "vision"),
        ("action_not_reflected", lambda e: e.__setitem__("actionReflected", False), "vision"),
        ("wrong_instance_id", lambda e: e.__setitem__("examInstanceId", "exam-0x9999"), "stop"),
    ],
)
def test_r4g_r2_field_type_and_identity_mutations(
    mutator_name: str,
    mutate: Any,
    expected_kind: str,
) -> None:
    bundle, _ = _load_r4g()
    caps = frozenset(bundle["declaredCapabilities"])
    base_ok = _sample_by_id(bundle, "r2_exam_direct.ok")["body"]

    sel = R2Selector(binding_key="pid=42420|dir=synth", exam_id="r2:1", exam_label="r2")
    pt1 = DecisionPoint(binding_key="pid=42420|dir=synth", exam_id="r2:1", decision_id=1, sample_id="seed")
    seed = decode_r2_ui_snapshot(base_ok, point=pt1, declared_capabilities=caps)
    assert sel.select(pt1, seed, lambda: FALLBACK_VISION).kind == "direct"

    mutated = copy.deepcopy(base_ok)
    mutate(mutated["examState"])
    pt2 = DecisionPoint(binding_key="pid=42420|dir=synth", exam_id="r2:1", decision_id=2, sample_id=mutator_name)
    snap2 = decode_r2_ui_snapshot(mutated, point=pt2, declared_capabilities=caps)
    res2 = sel.select(pt2, snap2, lambda: FALLBACK_VISION)
    assert res2.kind == expected_kind, f"{mutator_name}: expected {expected_kind}, got {res2}"


def test_r4g_r2_stale_state_seq_and_missing_capability_downgrade() -> None:
    bundle, _ = _load_r4g()
    caps = frozenset(bundle["declaredCapabilities"])
    base_ok = _sample_by_id(bundle, "r2_exam_direct.ok")["body"]

    sel = R2Selector(binding_key="pid=42420|dir=synth", exam_id="r2:1", exam_label="r2")
    pt1 = DecisionPoint(binding_key="pid=42420|dir=synth", exam_id="r2:1", decision_id=1, sample_id="before")
    s1 = decode_r2_ui_snapshot(base_ok, point=pt1, declared_capabilities=caps)
    assert sel.select(pt1, s1, lambda: FALLBACK_VISION).kind == "direct"

    # After action, repeating the same stateSeq=3 must be rejected as stale
    sel.mark_action_sent()
    pt2 = DecisionPoint(binding_key="pid=42420|dir=synth", exam_id="r2:1", decision_id=2, sample_id="stale")
    s2 = decode_r2_ui_snapshot(base_ok, point=pt2, declared_capabilities=caps)
    res_stale = sel.select(pt2, s2, lambda: FALLBACK_VISION)
    assert res_stale.kind == "vision"

    # Missing r2_exam_direct capability must downgrade cleanly
    pt3 = DecisionPoint(binding_key="pid=42420|dir=synth", exam_id="r2:1", decision_id=3, sample_id="nocap")
    s3 = decode_r2_ui_snapshot(base_ok, point=pt3, declared_capabilities=frozenset({"present_capture"}))
    assert s3 is not None and s3.source_kind == "missing_r2_capability" and s3.available is False


def test_r4g_write_responses_classified_via_client_handler() -> None:
    bundle, _ = _load_r4g()
    for sid in ("virtual_input.ok", "input_text.ok", "input_backspace.ok"):
        item = _sample_by_id(bundle, sid)
        out = classify_write_http_response(
            item["httpStatus"],
            json.dumps(item["body"]).encode("utf-8"),
            action_id=sid,
            action_kind=item["path"],
        )
        assert out.kind == "accepted"

    for sid in ("status.unauth", "virtual_input.invalid_args", "input_text.empty", "input_backspace.negative"):
        item = _sample_by_id(bundle, sid)
        out = classify_write_http_response(
            item["httpStatus"],
            json.dumps(item["body"]).encode("utf-8"),
            action_id=sid,
            action_kind=item["path"],
        )
        assert out.kind == "rejected"


def test_r4g_tamper_sample_and_provenance_detected(tmp_path: Path) -> None:
    bundle, manifest = _load_r4g()

    # 1. Tamper sample score value
    bad_bundle = copy.deepcopy(bundle)
    _sample_by_id(bad_bundle, "r2_exam_direct.ok")["body"]["examState"]["score"] = 999
    bad_bundle_path = tmp_path / "r4g_tampered.json"
    bad_bundle_path.write_text(json.dumps(bad_bundle, indent=2), encoding="utf-8")

    r_tamper_sample = verify_r4g_protocol_bundle(bad_bundle_path, R4G_MANIFEST)
    assert r_tamper_sample["ok"] is False
    assert any("bundle_file_sha_mismatch" in e for e in r_tamper_sample["errors"])
    assert any("canonical_bundle_sha_mismatch" in e for e in r_tamper_sample["errors"])

    # 2. Tamper provenance canonicalBundleSha256
    bad_manifest = copy.deepcopy(manifest)
    bad_manifest["canonicalBundleSha256"] = "0" * 64
    bad_manifest_path = tmp_path / "manifest_tampered.json"
    bad_manifest_path.write_text(json.dumps(bad_manifest, indent=2), encoding="utf-8")

    r_tamper_manifest = verify_r4g_protocol_bundle(R4G_BUNDLE, bad_manifest_path)
    assert r_tamper_manifest["ok"] is False
    assert any("canonical_bundle_sha_mismatch" in e for e in r_tamper_manifest["errors"])

    # 3. CLI exit code must be non-zero when check_protocol_vectors fails on tampered fixture
    cli_res = subprocess.run(
        [
            sys.executable,
            "-c",
            (
                "import sys; from pathlib import Path; "
                "from tools.compat_verify import check_protocol_vectors; "
                f"r = check_protocol_vectors(Path(r'{LEGACY_VECTORS}'), None, "
                f"r4g_vectors_path=Path(r'{bad_bundle_path}'), r4g_manifest_path=Path(r'{R4G_MANIFEST}')); "
                "sys.exit(0 if r.status != 'failed' else 1)"
            ),
        ],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    assert cli_res.returncode == 1
