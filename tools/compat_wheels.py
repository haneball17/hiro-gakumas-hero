"""Run the acceptance matrix against two isolated, locally built Hiro distributions."""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
import sysconfig
import tempfile
import zipfile
from pathlib import Path
from typing import Any

BASELINE = "bd94080a45e79bcfc296a454fa8c5ea20460aeaa"
ROWS = {
    "current_h": ("current_g", "candidate_g", "legacy_g_v0_1_0", "incompatible_g_proto_v2"),
    "candidate_h": ("current_g", "candidate_g"),
}


def select_revisions(root: Path, cfg: dict[str, Any]) -> dict[str, str]:
    profiles = cfg["hiro"]
    if profiles["current_h"]["sha"] != BASELINE:
        raise ValueError("current_h must be the reviewed R3 baseline")
    if profiles["candidate_h"]["sha"] != "HEAD":
        raise ValueError("candidate_h must use the tested checkout HEAD")
    head = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=root, text=True).strip()
    subprocess.run(["git", "merge-base", "--is-ancestor", BASELINE, head], cwd=root, check=True)
    if head == BASELINE:
        raise ValueError("candidate_h is the baseline")
    return {"current_h": BASELINE, "candidate_h": head}


def validate_rows(rows: dict[str, Any]) -> None:
    for key, columns in ROWS.items():
        if sorted(rows[key]["cells"]) != sorted(
            f"{key}_x_{col.replace('incompatible_g_', 'incompatible_')}" for col in columns
        ):
            raise ValueError(f"missing or duplicate cells in {key}")
    if rows["current_h"]["payload"] == rows["candidate_h"]["payload"]:
        raise ValueError("identical Hiro wheel payloads")


def _build(root: Path, sha: str, dest: Path, python: Path) -> dict[str, str]:
    archive = dest / "sources.zip"
    subprocess.run(
        [
            "git",
            "archive",
            "--format=zip",
            "-o",
            str(archive),
            sha,
            "pyproject.toml",
            "src",
            "packages/hiro_local_core/src",
        ],
        cwd=root,
        check=True,
    )
    with zipfile.ZipFile(archive) as z:
        z.extractall(dest / "source")
    proc = subprocess.run(
        [
            str(python),
            "-I",
            "-m",
            "pip",
            "wheel",
            "--no-index",
            "--no-deps",
            "--no-build-isolation",
            "--no-cache-dir",
            "-w",
            str(dest),
            ".",
        ],
        cwd=dest / "source",
        env={**os.environ, "SOURCE_DATE_EPOCH": "946684800"},
        capture_output=True,
        timeout=180,
    )
    if proc.returncode:
        raise ValueError(f"wheel build failed for {sha}: {proc.stderr.decode('utf-8', 'replace')[-600:]}")
    (wheel,) = dest.glob("*.whl")
    with zipfile.ZipFile(wheel) as z:
        z.extractall(dest / "installed")
        files = {
            p: hashlib.sha256(z.read(p)).hexdigest()
            for p in z.namelist()
            if p.startswith(("hiro/", "hiro_local/", "hiro_local_core/"))
        }
    return {
        "commit": sha,
        "wheel_sha256": hashlib.sha256(wheel.read_bytes()).hexdigest(),
        "payload": hashlib.sha256(json.dumps(files, sort_keys=True).encode()).hexdigest(),
    }


def exported_candidate(
    cfg: dict[str, Any],
    bundle: dict[str, Any],
    *,
    active_hiro_key: str | None = None,
) -> dict[str, Any]:
    from hiro_local.gaku_client.r2 import parse_status_v1
    from hiro_local_core import REQUIRED_SWITCH_CAPABILITIES

    (sample,) = [item for item in bundle["samples"] if item["id"] == "status.ok"]
    status = parse_status_v1(sample["body"])
    if (
        sample["httpStatus"] != 200
        or sample["body"].get("ok") is not True
        or not status.version
        or status.version != bundle["pluginVersion"]
        or status.capabilities != frozenset(bundle["declaredCapabilities"])
    ):
        raise ValueError("inconsistent G status and export")
    check_keys = (active_hiro_key,) if active_hiro_key is not None else tuple(cfg["hiro"].keys())
    for key in check_keys:
        if not REQUIRED_SWITCH_CAPABILITIES.issubset(cfg["hiro"][key]["required_capabilities"]):
            raise ValueError(f"incomplete required Hiro capabilities for {key}")
    candidate = {
        **cfg["gaku"]["candidate_g"],
        "plugin_version": status.version,
        "declared_capabilities": sorted(status.capabilities),
    }
    return {
        **cfg,
        "gaku": {**cfg["gaku"], "candidate_g": candidate},
        "cells": [cell for cell in cfg["cells"] if cell["gaku_key"] == "candidate_g"],
    }


def _worker() -> None:
    request = json.loads(sys.stdin.buffer.read())
    dest = Path.cwd()
    installed = dest / "installed"
    sys.path[:0] = [str(installed), str(Path(__file__).resolve().parents[1]), *request["libs"]]
    from tools.compat_matrix import run_cross_version_matrix
    from tools.compat_verify import verify_r4g_protocol_bundle

    vectors = Path(request["vectors"])
    gaku = Path(request["gaku"])
    if os.name != "nt" and request.get("hiro_key") == "current_h":
        vec_data = json.loads(vectors.read_text(encoding="utf-8"))
        synth_id = dict(vec_data.get("synthetic_identity") or {})
        raw_dir = str(synth_id.get("install_dir") or "")
        if len(raw_dir) >= 3 and raw_dir[0].isalpha() and raw_dir[1] == ":" and raw_dir[2] in "\\/":
            # Historical baseline wheel (bd94080a) lacks the POSIX Windows-drive guard in normalize_install_dir.
            # Rewrite only for current_h into a distinct file so candidate_h (HEAD) still tests Windows drive paths.
            game_dir = dest / "synthetic-game"
            game_dir.mkdir(parents=True, exist_ok=True)
            synth_id["install_dir"] = str(game_dir.resolve())
            vec_data["synthetic_identity"] = synth_id
            local_vectors = dest / "worker_vectors.json"
            local_vectors.write_text(json.dumps(vec_data, ensure_ascii=False, indent=2), encoding="utf-8")
            for sibling in ("r4g_protocol_vectors.json", "gaku_protocol_manifest.json"):
                src_sib = vectors.with_name(sibling)
                if src_sib.is_file():
                    (dest / sibling).write_bytes(src_sib.read_bytes())
            vectors = local_vectors
    protocol = verify_r4g_protocol_bundle(
        vectors.with_name("r4g_protocol_vectors.json"), vectors.with_name("gaku_protocol_manifest.json"), gaku
    )
    if not protocol["ok"] or not protocol["g_serializer_checked"]:
        raise ValueError(f"unverified G protocol: {protocol['errors']}")
    candidate = request["cfg"]["gaku"]["candidate_g"]
    provenance = protocol["provenance"]
    if (candidate["sha"], candidate["r4g_dll_sha256"], candidate["r4g_canonical_bundle_sha256"]) != (
        provenance["sourceSha"],
        provenance["dllSha256"],
        provenance["canonicalBundleSha256"],
    ):
        raise ValueError("G candidate does not match exported protocol manifest")
    result = run_cross_version_matrix(dest / "source", request["cfg"], vectors, gaku_repo=gaku)
    bundle = json.loads(vectors.with_name("r4g_protocol_vectors.json").read_text(encoding="utf-8"))
    observed = exported_candidate(request["cfg"], bundle, active_hiro_key=request.get("hiro_key"))
    admission = run_cross_version_matrix(dest / "source", observed, vectors, gaku_repo=gaku, run_isolation=False)
    (cell,) = admission["entries"]
    result["exported_admission"] = {
        "ok": admission["ok"],
        "cell": cell.cell_id,
        "version": bundle["pluginVersion"],
        "capabilities": bundle["declaredCapabilities"],
        "actual": cell.actual,
        "reasons": cell.reasons,
        "observations": admission["write_observation_summary"][cell.cell_id],
    }
    origins = {}
    for name, module in tuple(sys.modules.items()):
        if name.partition(".")[0] in {"hiro", "hiro_local", "hiro_local_core"}:
            path = getattr(module, "__file__", None)
            if path:
                origins[name] = Path(path).resolve().relative_to(installed).as_posix()
    required = ("hiro.devices.gaku_autotools", "hiro_local.bridge.exam_r2", "hiro_local_core")
    if not all(name in origins for name in required):
        raise ValueError("missing Hiro imports")
    result["imports"] = {name: origins[name] for name in required}
    result["samples"] = protocol["sample_count"]
    result["entries"] = [e.to_dict() for e in result["entries"]]
    (dest / "result.json").write_text(json.dumps(result), encoding="utf-8")


def run_wheel_matrix(root: Path, cfg: dict[str, Any], vectors: Path, gaku: Path | None, python: Path) -> dict[str, Any]:
    from hiro_local_core import CombinationMatrixEntry

    rows: dict[str, Any] = {}
    entries = []
    try:
        revisions = select_revisions(root, cfg)
        if not gaku or not (gaku / ".git").exists():
            raise ValueError("missing G repository")
        actual_g = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=gaku, text=True).strip()
        if actual_g != cfg["gaku"]["candidate_g"]["sha"]:
            raise ValueError("candidate_g does not match G checkout")
        cells = cfg["cells"]
        if len(cells) != sum(map(len, ROWS.values())):
            raise ValueError("expected six matrix cells")
        for key, sha in revisions.items():
            selected = [c for c in cells if c["hiro_key"] == key]
            if sorted(c["gaku_key"] for c in selected) != sorted(ROWS[key]):
                raise ValueError(f"wrong G profiles for {key}")
            for cell in selected:
                col = cell["gaku_key"]
                suffix = col.replace("incompatible_g_", "incompatible_")
                expected = (
                    "blocked"
                    if (key == "current_h" and col == "candidate_g")
                    else {"candidate_g": "compatible_full", "current_g": "vision_only_r2_rejected"}.get(col, "blocked")
                )
                if (
                    cell["cell_id"] != f"{key}_x_{suffix}"
                    or cell["expected"] != expected
                    or cell["expect_write_requests_on_reject"] != 0
                ):
                    raise ValueError(f"invalid cell for {key} and {col}")
            profile = {**cfg["hiro"][key], "sha": sha, "ref": sha}
            row_cfg = {**cfg, "cells": selected, "hiro": {**cfg["hiro"], key: profile}}
            with tempfile.TemporaryDirectory(prefix="hiro-wheel-") as tmp:
                dest = Path(tmp).resolve()
                evidence = _build(root, sha, dest, python)
                request = {
                    "cfg": row_cfg,
                    "hiro_key": key,
                    "vectors": str(vectors.resolve()),
                    "gaku": str(gaku.resolve()),
                    "libs": [sysconfig.get_path(k) for k in ("purelib", "platlib")],
                }
                proc = subprocess.run(
                    [str(python), "-I", "-S", "-B", str(Path(__file__).resolve())],
                    input=json.dumps(request).encode(),
                    cwd=dest,
                    capture_output=True,
                    timeout=120,
                )
                if proc.returncode:
                    raise ValueError(f"{key} worker failed: {proc.stderr.decode('utf-8', 'replace')[-700:]}")
                row = json.loads((dest / "result.json").read_text(encoding="utf-8"))
            rows[key] = {
                **evidence,
                "imports": row["imports"],
                "samples": row["samples"],
                "cells": [e["cell_id"] for e in row["entries"]],
                "observations": row["write_observation_summary"],
                "exported_admission": row["exported_admission"],
                "isolation": row["isolation_check"],
                "g_source_errors": row["g_source_errors"],
            }
            for entry in row["entries"]:
                digests = entry["artifact_digests"]
                for component in ("loader", "plugin"):
                    digests[f"synthetic_{component}_sha256"] = digests.pop(f"{component}_sha256")
                digests.update(evidence)
                entries.append(CombinationMatrixEntry(**entry))
            if not row["ok"] or not row["g_source_verified"]:
                raise ValueError(f"matrix failure in {key}")
        validate_rows(rows)
    except (OSError, subprocess.SubprocessError, KeyError, TypeError, ValueError) as exc:
        return {"ok": False, "entries": entries, "builds": rows, "error": str(exc)}
    return {"ok": True, "entries": entries, "builds": rows}


if __name__ == "__main__":
    _worker()
