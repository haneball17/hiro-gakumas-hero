"""GakuAutoTools status and /ui/snapshot R2 protocol decoders (zero hiro imports)."""

from __future__ import annotations

import re
from typing import Any

from hiro_local_core.contracts import DecisionPoint, ProtocolRange, R2Sample, StatusV1

_TURN_PATH_HINTS = ("ExamAuditionTurnView/txt/TurnValue", "RemainingTurn", "TurnValue")
_TURN_LABEL_EXCLUDES = ("ExamAuditionTurnView/TurnValue",)
_EXTRA_TURN_PATH_HINTS = ("ExtraTurn", "AddTurn", "TurnPlus")
_HP_PATH_HINTS = ("GaugeRoot/Text/StaminaValue", "HpValue", "HPValue")
_HP_EXCLUDES = ("CostGroup/", "HandPresenter/")
_SCORE_PATH_HINTS = ("MyScoreValue", "PlayerScoreValue", "ScoreValue", "CurrentScore", "ExamAuditionScoreRankingView")

_INT_RE = re.compile(r"^\s*([0-9][0-9,]*)\s*$")
_EXTRA_RE = re.compile(r"^\s*\+\s*([1-9])\s*$")


def _runtime_int(value: Any) -> int | None:
    return value if type(value) is int and value >= 0 else None


def _parse_strict_int(val: Any) -> int | None:
    if isinstance(val, bool) or val is None:
        return None
    if isinstance(val, int):
        return val if val >= 0 else None
    m = _INT_RE.match(str(val))
    if not m:
        return None
    return int(m.group(1).replace(",", ""))


def _node_matches(path: str, hints: tuple[str, ...]) -> bool:
    return any(h in path for h in hints)


def _parse_protocol_ranges(raw_proto: Any) -> tuple[ProtocolRange, ...]:
    if not isinstance(raw_proto, list):
        return ()
    out: list[ProtocolRange] = []
    for item in raw_proto:
        if isinstance(item, (list, tuple)) and len(item) == 3:
            try:
                out.append(ProtocolRange(int(item[0]), int(item[1]), int(item[2])))
            except (TypeError, ValueError):
                continue
        elif isinstance(item, dict) and {"major", "minMinor", "maxMinor"} <= set(item):
            try:
                out.append(ProtocolRange(int(item["major"]), int(item["minMinor"]), int(item["maxMinor"])))
            except (TypeError, ValueError):
                continue
    return tuple(out)


def parse_status_v1(raw_status: dict[str, Any] | None) -> StatusV1:
    """Parse GakuAutoTools /status payload into StatusV1, mapping legacy versions without protocol field."""
    if not isinstance(raw_status, dict):
        return StatusV1(protocol=(), version="", capabilities=frozenset(), readiness=False)

    version = str(raw_status.get("version") or "")
    raw_caps = raw_status.get("capabilities")
    caps = frozenset(str(c) for c in raw_caps) if isinstance(raw_caps, list) else frozenset()
    proto = _parse_protocol_ranges(raw_status.get("protocol"))
    readiness = bool(raw_status.get("ok")) and bool(raw_status.get("runtimeReady", True))
    pid = raw_status.get("pid")
    proc_start = raw_status.get("processStartTime")
    evidence = f"pid={pid}|start={proc_start}" if pid is not None else None

    legacy_id: str | None = None
    if not proto:
        if "r2_exam_direct" in caps:
            legacy_id = "gaku_6fc355e"
        elif "ui_snapshot_seq" in caps:
            legacy_id = "gaku_d97cc20"
        elif raw_status.get("plugin") == "gaku.autotools" and raw_status.get("ok") is True:
            legacy_id = "gaku_v0_1_0"

    return StatusV1(
        protocol=proto,
        version=version,
        capabilities=caps,
        readiness=readiness,
        instance_evidence=evidence,
        legacy_decoder_id=legacy_id,
    )


def decode_r2_ui_snapshot(
    raw_ui: dict[str, Any] | None,
    *,
    point: DecisionPoint,
    declared_capabilities: frozenset[str] | None = None,
    allow_legacy_ui_texts: bool = False,
) -> R2Sample | None:
    """Decode /ui/snapshot JSON into an immutable R2Sample."""
    if not isinstance(raw_ui, dict):
        return None

    seq_raw = raw_ui.get("snapshotSeq")
    if seq_raw is None:
        seq_raw = raw_ui.get("unityFrame")
    if seq_raw is None:
        seq_raw = raw_ui.get("ticks")
    snapshot_seq = _parse_strict_int(seq_raw) if seq_raw is not None else None

    if (
        declared_capabilities is not None
        and "r2_exam_direct" not in declared_capabilities
        and not allow_legacy_ui_texts
    ):
        return R2Sample(
            point=point,
            source_kind="missing_r2_capability",
            available=False,
            snapshot_seq=snapshot_seq,
        )

    modal_open = bool(raw_ui.get("modalOpen", False))
    occluded = bool(raw_ui.get("occluded", False))
    stable = not bool(raw_ui.get("scoreAnimating", False) or raw_ui.get("scrolling", False))
    if "stable" in raw_ui:
        stable = stable and bool(raw_ui.get("stable"))

    exam_state = raw_ui.get("examState")
    if isinstance(exam_state, dict):
        raw_stable = exam_state.get("stable")
        es_stable: bool | None = raw_stable if isinstance(raw_stable, bool) else None
        if es_stable is not None and (
            raw_ui.get("stable") is False
            or bool(raw_ui.get("scoreAnimating", False))
            or bool(raw_ui.get("scrolling", False))
            or bool(exam_state.get("scoreAnimating"))
            or bool(exam_state.get("transitioning"))
        ):
            es_stable = False

        raw_occ_es = exam_state.get("occluded")
        raw_occ_ui = raw_ui.get("occluded")
        es_occluded: bool | None
        if isinstance(raw_occ_es, bool) or isinstance(raw_occ_ui, bool):
            es_occluded = (raw_occ_es is True) or (raw_occ_ui is True)
        else:
            es_occluded = None

        has_ar = "actionReflected" in exam_state or "action_reflected" in exam_state
        raw_ar = exam_state.get("actionReflected", exam_state.get("action_reflected")) if has_ar else None
        action_reflected: bool | None = raw_ar if isinstance(raw_ar, bool) else None

        available = exam_state.get("available") is True
        source_kind = (
            str(exam_state.get("sourceKind") or exam_state.get("source_kind") or "unknown").strip() or "unknown"
        )
        state_seq = _runtime_int(exam_state.get("stateSeq", exam_state.get("state_seq")))
        raw_inst = exam_state.get("examInstanceId", exam_state.get("exam_instance_id"))
        exam_instance_id = raw_inst.strip() if isinstance(raw_inst, str) and raw_inst.strip() else None

        return R2Sample(
            point=point,
            source_kind=source_kind,
            available=available,
            exam_instance_id=exam_instance_id,
            state_seq=state_seq,
            snapshot_seq=snapshot_seq,
            stable=es_stable,
            occluded=es_occluded,
            modal_open=modal_open or bool(exam_state.get("modalOpen", False)),
            action_reflected=action_reflected,
            remaining_turns=_runtime_int(exam_state.get("remainingTurns", exam_state.get("remaining_turns"))),
            hp=_runtime_int(exam_state.get("hp", exam_state.get("stamina"))),
            score=_runtime_int(exam_state.get("score")),
        )

    if not allow_legacy_ui_texts:
        return R2Sample(
            point=point,
            source_kind="legacy_ui_texts",
            available=False,
            snapshot_seq=snapshot_seq,
            stable=stable,
            occluded=occluded,
            modal_open=modal_open,
            action_reflected=False,
        )

    nodes = raw_ui.get("nodes") or raw_ui.get("elements") or raw_ui.get("texts") or []
    if not isinstance(nodes, list):
        return None
    if "modalOpen" not in raw_ui:
        modal_open = any(
            isinstance(it, dict)
            and it.get("active", True)
            and any(k in str(it.get("path") or "") for k in ("Modal", "Dialog", "Popup", "SheetRoot"))
            for it in nodes
        )

    base_turn: int | None = None
    extra_turn = 0
    hp: int | None = None
    score: int | None = None
    ranking_scores: list[tuple[float, int | None, bool, bool]] = []

    for item in nodes:
        if not isinstance(item, dict) or not item.get("active", True):
            continue
        path = str(item.get("path") or "")
        text = str(item.get("text") or "").strip()
        node_occluded = bool(item.get("occluded", False))

        if any(path.endswith(ex) or ex in path for ex in _TURN_LABEL_EXCLUDES):
            continue
        if _node_matches(path, _EXTRA_TURN_PATH_HINTS):
            m = _EXTRA_RE.match(text)
            if m:
                extra_turn = int(m.group(1))
            elif text:
                stable = False
        elif _node_matches(path, _TURN_PATH_HINTS):
            if node_occluded:
                occluded = True
            v = _parse_strict_int(text)
            if v is not None:
                base_turn = v
            elif text:
                stable = False
        elif _node_matches(path, _HP_PATH_HINTS) and not any(ex in path for ex in _HP_EXCLUDES):
            if node_occluded:
                occluded = True
            v = _parse_strict_int(text)
            if v is not None:
                hp = v
            elif text:
                stable = False
        elif _node_matches(path, _SCORE_PATH_HINTS):
            v = _parse_strict_int(text)
            if "ExamAuditionScoreRankingView" in path:
                if "ScoreRoot/Score" not in path:
                    continue
                r = item.get("rect")
                rx = (
                    float(r[0])
                    if isinstance(r, (list, tuple)) and r
                    else float(r.get("x", 0.0))
                    if isinstance(r, dict)
                    else 0.0
                )
                ranking_scores.append((rx, v, node_occluded, bool(text)))
            else:
                if node_occluded:
                    occluded = True
                if v is not None:
                    score = v
                elif text:
                    stable = False

    if score is None and ranking_scores:
        ranking_scores.sort(key=lambda x: x[0])
        _, val, r_occ, has_txt = ranking_scores[-1]
        if r_occ:
            occluded = True
        if val is not None:
            score = val
        elif has_txt:
            stable = False

    remaining = (base_turn + extra_turn) if base_turn is not None else None
    return R2Sample(
        point=point,
        source_kind="legacy_ui_texts",
        available=True,
        snapshot_seq=snapshot_seq,
        stable=stable,
        occluded=occluded,
        modal_open=modal_open,
        action_reflected=False,
        remaining_turns=remaining,
        hp=hp,
        score=score,
    )
