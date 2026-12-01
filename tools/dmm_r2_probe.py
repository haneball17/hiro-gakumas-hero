"""Windows DMM H.I.F 本战 R2 实机采样、双路对照与扩展字段盘点工具（任务 5 & 6）。

用法示例：
  PYTHONPATH=src .venv/Scripts/python.exe tools/dmm_r2_probe.py --out reports/dmm_r2_probe.json
  PYTHONPATH=src .venv/Scripts/python.exe tools/dmm_r2_probe.py --dual-compare --samples 5 --interval 1.0
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path
from typing import Any

from hiro.devices.exam_direct import (
    HifR2DirectObserver,
    extract_r2_snapshot_from_ui,
    inventory_extended_fields,
)
from hiro.devices.gaku_autotools import GakuAutoToolsDevice, resolve_local_port_identity
from hiro.devices.unity_menu import sanitize_snapshot


def _build_card_name_index() -> dict[str, list[str]]:
    try:
        from hiro import master

        index: dict[str, list[str]] = {}
        for card in master.skill_cards():
            name = getattr(card, "name", None)
            cid = getattr(card, "id", None)
            if name and cid:
                index.setdefault(name, []).append(cid)
        return index
    except Exception:  # noqa: BLE001
        return {}


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="采集 Windows DMM H.I.F 本战 R2 快照、双路对照与扩展字段盘点")
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=17170)
    ap.add_argument("--token", default=None)
    ap.add_argument("--samples", type=int, default=1, help="采样次数")
    ap.add_argument("--interval", type=float, default=1.0, help="采样间隔（秒）")
    ap.add_argument("--dual-compare", action="store_true", help="同时抓取画面跑视觉识别做双路对照")
    ap.add_argument("--out", default="", help="输出 JSON 路径（可选）")
    args = ap.parse_args(argv)

    dev = GakuAutoToolsDevice(
        host=args.host,
        port=args.port,
        token=args.token,
        identity_resolver=resolve_local_port_identity,
    )
    dev.connect()
    report = dev.diagnose_readiness()
    card_index = _build_card_name_index()
    obs = HifR2DirectObserver(
        session_key=dev.session_key,
        exam_id="r2-probe",
        exam_label="r2",
        dual_compare=args.dual_compare,
    )

    records: list[dict[str, Any]] = []
    for idx in range(1, max(1, args.samples) + 1):
        raw_ui = dev.ui_snapshot(include_buttons=True, timeout_ms=3000)
        if isinstance(raw_ui, dict) and raw_ui.get("snapshotSeq") is None and raw_ui.get("ticks") is None:
            st = dev.fetch_status()
            if isinstance(st, dict) and st.get("ticks") is not None:
                raw_ui = dict(raw_ui)
                raw_ui["ticks"] = st["ticks"]
        snap = extract_r2_snapshot_from_ui(
            raw_ui,
            session_key=dev.session_key,
            exam_id="r2-probe",
            decision_point=idx,
            http_received_at=time.monotonic(),
            allow_legacy_ui_texts=True,
        )
        inv = inventory_extended_fields(raw_ui, card_name_index=card_index)
        vision_triple: dict[str, Any] = {}
        if args.dual_compare:
            from hiro.vision.hif import read_hif_exam

            img, meta = dev.preview_screenshot()
            raw_vis = read_hif_exam(img, cache=None)
            vision_triple = {
                "remaining_turns": raw_vis.get("remaining_turns"),
                "hp": raw_vis.get("hp"),
                "score": raw_vis.get("score"),
                "frame_source": meta.frame_source,
                "unity_frame": meta.unity_frame,
            }
        res = obs.resolve(decision_point=idx, vision_fields=vision_triple, direct_snapshot=snap)
        records.append(
            {
                "decision_point": idx,
                "direct_snapshot": snap.values() if snap else None,
                "snapshot_seq": snap.snapshot_seq if snap else None,
                "stable": snap.stable if snap else None,
                "occluded": snap.occluded if snap else None,
                "modal_open": snap.modal_open if snap else None,
                "vision_triple": vision_triple or None,
                "effective_source": res.source,
                "fallback_reason": res.fallback_reason,
                "extended_inventory": inv,
                "sanitized_ui": sanitize_snapshot(raw_ui),
            }
        )
        if idx < args.samples:
            time.sleep(max(0.0, args.interval))

    payload = {
        "session_key": dev.session_key,
        "readiness": {
            "ready": report.ready,
            "version": report.version,
            "frame_source": report.frame_source,
            "client_size": report.client_size,
            "ui_readable": report.ui_readable,
            "virtual_input_ready": report.virtual_input_ready,
            "text_input_ready": report.text_input_ready,
            "errors": report.errors,
        },
        "samples": records,
    }
    text = json.dumps(payload, ensure_ascii=False, indent=2)
    if args.out:
        out_path = Path(args.out)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(text, encoding="utf-8")
        print(f"已写入 R2 采样报告：{out_path}")
    else:
        print(text)
    dev.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
