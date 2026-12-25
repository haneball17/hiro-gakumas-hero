"""离线本地化词表覆盖率与冲突审计工具（H2）。

只读读取 Hosted 资源目录（``--local-root``）或旧版 ``gakumas-local`` 目录（``--legacy-root``），
输出 JSON / Markdown 报告：未映射关键项、键/显示冲突、高风险歧义词、格式串占位符错误与责任模块提示。
不要将包含游戏文本的完整审计输出提交进仓库。
"""

from __future__ import annotations

import argparse
import json
from collections import Counter
from pathlib import Path
from typing import Any

from hiro.contracts.localization import SemanticCandidate
from hiro.vision.localify_dict import CONTEXT_RULES, LocalifyDictionary

HIGH_RISK_LABELS = ("结束", "取消", "重试", "返回标题", "开始", "确认", "废弃", "放弃", "破弃", "购买", "宝石")
EXPECTED_CRITICAL_KEYS = tuple(CONTEXT_RULES.keys())


def _module_hint(cands: list[SemanticCandidate]) -> str:
    for c in cands:
        rule = CONTEXT_RULES.get(c.key)
        if rule is not None:
            return rule.module_hint
        if c.table == "ProduceCard":
            return "vision/cards.py"
        if c.table == "ProduceDrink":
            return "vision/drinks.py"
        if c.table == "ProduceItem":
            return "vision/pages.py"
        if c.table == "IdolCard" or c.table == "Character":
            return "vision/scene.py"
        if c.key.startswith("common.network."):
            return "loop/comm_error.py"
        if "retire" in c.key.lower() or "discard" in c.key.lower():
            return "runtime/guard.py"
        if "multi_device" in c.key.lower():
            return "runtime/opening.py"
        if "retry" in c.key.lower() or "continue" in c.key.lower():
            return "produce/hif.py"
    return "vision/localify_dict.py"


def build_report(dic: LocalifyDictionary, *, top_n: int = 30) -> dict[str, Any]:
    by_kind = Counter(e.source_kind.value for e in dic.entries)
    by_origin = Counter(e.origin for e in dic.entries)

    raw_conflicts = dic.conflicts()
    sorted_conflicts = sorted(
        raw_conflicts.items(),
        key=lambda kv: (-len({c.key for c in kv[1]}), kv[0]),
    )

    top_conflicts = []
    for display_text, cands in sorted_conflicts[:top_n]:
        distinct_keys = sorted({c.key for c in cands})
        top_conflicts.append(
            {
                "display_text": display_text,
                "key_count": len(distinct_keys),
                "sample_keys": distinct_keys[:12],
                "source_kinds": sorted({c.source_kind.value for c in cands}),
                "module_hint": _module_hint(cands),
            }
        )

    ambiguous_labels: dict[str, Any] = {}
    for label in HIGH_RISK_LABELS:
        cands = raw_conflicts.get(label, [])
        if cands:
            distinct_keys = sorted({c.key for c in cands})
            ambiguous_labels[label] = {
                "key_count": len(distinct_keys),
                "sample_keys": distinct_keys[:12],
                "module_hint": _module_hint(cands),
            }
        else:
            hit = dic.match(label)
            if hit.candidates:
                ambiguous_labels[label] = {
                    "key_count": len({c.key for c in hit.candidates}),
                    "sample_keys": sorted({c.key for c in hit.candidates})[:12],
                    "module_hint": _module_hint(list(hit.candidates)),
                }
            else:
                ambiguous_labels[label] = {"key_count": 0, "sample_keys": [], "module_hint": "unmapped"}

    unmapped_critical = [k for k in EXPECTED_CRITICAL_KEYS if dic.lookup_key(k) is None]

    return {
        "state": dic.state.value,
        "error": dic.error,
        "is_legacy_probe": dic.is_legacy_probe,
        "epoch_fingerprint": dic.epoch.fingerprint() if dic.epoch is not None else None,
        "total_entries": len(dic.entries),
        "by_source_kind": dict(sorted(by_kind.items())),
        "by_origin": dict(sorted(by_origin.items())),
        "conflict_display_count": len(raw_conflicts),
        "format_error_count": len(dic.format_errors),
        "unmapped_critical_keys": unmapped_critical,
        "ambiguous_high_risk_labels": ambiguous_labels,
        "top_conflicts": top_conflicts,
        "format_errors_sample": list(dic.format_errors[:top_n]),
    }


def render_markdown(report: dict[str, Any]) -> str:
    lines = [
        "# GakuLocalify Coverage & Conflict Audit",
        "",
        f"- State: `{report['state']}` (legacy_probe={report['is_legacy_probe']})",
        f"- Epoch fingerprint: `{report['epoch_fingerprint']}`",
        f"- Total entries: **{report['total_entries']}**",
        f"- Source kinds: `{report['by_source_kind']}`",
        f"- Origins: `{report['by_origin']}`",
        f"- Colliding normalized displays: **{report['conflict_display_count']}**",
        f"- Format placeholder errors: **{report['format_error_count']}**",
        f"- Unmapped critical keys: `{report['unmapped_critical_keys']}`",
        "",
        "## High-Risk Ambiguous Labels",
        "",
        "| Label | Key Count | Module Hint | Sample Keys |",
        "|---|---:|---|---|",
    ]
    for label, info in report["ambiguous_high_risk_labels"].items():
        sample = ", ".join(info["sample_keys"][:5])
        lines.append(f"| {label} | {info['key_count']} | `{info['module_hint']}` | {sample} |")
    lines.extend(
        [
            "",
            "## Top Colliding Displays",
            "",
            "| Display | Key Count | Module Hint | Sample Keys |",
            "|---|---:|---|---|",
        ]
    )
    for row in report["top_conflicts"]:
        sample = ", ".join(row["sample_keys"][:5])
        lines.append(f"| {row['display_text']} | {row['key_count']} | `{row['module_hint']}` | {sample} |")
    lines.append("")
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Audit GakuLocalify coverage and key/display conflicts (read-only).")
    src = ap.add_mutually_exclusive_group(required=True)
    src.add_argument("--local-root", type=Path, help="Hosted GakuLoader/game root path.")
    src.add_argument("--legacy-root", type=Path, help="Legacy gakumas-local or local-files path (audit-only probe).")
    ap.add_argument("--out", type=Path, help="Write JSON report to this path.")
    ap.add_argument("--markdown", type=Path, help="Write Markdown report to this path.")
    ap.add_argument("--top", type=int, default=30, help="Number of top conflicts / format errors to include.")
    args = ap.parse_args(argv)

    if args.local_root is not None:
        dic = LocalifyDictionary.load_hosted(args.local_root)
    else:
        dic = LocalifyDictionary.load_legacy_probe(args.legacy_root)

    report = build_report(dic, top_n=args.top)
    rendered = json.dumps(report, ensure_ascii=False, indent=2)

    if args.out is not None:
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(rendered + "\n", encoding="utf-8")
    else:
        print(rendered)

    if args.markdown is not None:
        args.markdown.parent.mkdir(parents=True, exist_ok=True)
        args.markdown.write_text(render_markdown(report), encoding="utf-8")

    return 0 if dic.is_ready else 1


if __name__ == "__main__":
    raise SystemExit(main())
