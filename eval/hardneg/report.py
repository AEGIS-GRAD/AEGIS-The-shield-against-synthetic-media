"""Split notes and 6-axis leakage audit report generator for Task 7."""

from __future__ import annotations

import datetime as dt
import json
from pathlib import Path
from typing import Any, Dict, Iterable, List

from eval.hardneg.eval_index import ProtectedEvalIndex


def render_split_notes(
    eval_idx: ProtectedEvalIndex,
    modality_audits: Dict[str, Dict[str, Any]],
    immutability_report: Dict[str, Any],
    mode_label: str,
    raw_source_status: Dict[str, Dict[str, Dict[str, Any]]],
) -> str:
    """Render defense-ready Markdown split & leakage audit notes."""
    ts = dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%d %H:%M:%SZ")
    overall_pass = bool(immutability_report.get("intact")) and (
        mode_label == "EVAL_BASELINE_AUDIT_ONLY"
        or (bool(modality_audits) and all(a.get("passed") for a in modality_audits.values()))
    )
    status_str = "PASS" if overall_pass else "FAIL"

    lines: List[str] = [
        "# AEGIS Task 7 — Hard-Negative Pool Split & Leakage Audit Notes",
        "",
        f"- **Generated (UTC):** `{ts}`",
        f"- **Mode:** `{mode_label}`",
        f"- **Overall Audit Status:** `{status_str}`",
        f"- **Read-Only Eval Immutability:** `{'INTACT' if immutability_report.get('intact') else 'VIOLATED'}` "
        f"({immutability_report.get('checked_files', 0)} files verified unchanged)",
        "",
        "---",
        "",
        "## 1. Protected Read-Only Month 3 Evaluation Inventory",
        "",
        "| Modality | Indexed Eval Records | Identities Protected | Source/Parent IDs | Blocked Generators | SHA-256s | dHashes | Missing Optional Paths |",
        "|---|---:|---:|---:|---:|---:|---:|---|",
    ]

    for mod in ("video", "image", "text"):
        idx = eval_idx.for_modality(mod)
        missing_str = ", ".join(idx.missing_optional_paths) if idx.missing_optional_paths else "None"
        lines.append(
            f"| `{mod}` | {idx.record_count} | {len(idx.identities)} | {len(idx.source_ids)} | "
            f"{len(idx.blocked_generators)} | {len(idx.sha256s)} | {len(idx.dhashes)} | {missing_str} |"
        )

    lines.extend(["", "---", "", "## 2. External Raw Source Availability (Fail-Closed Status)", ""])
    lines.append("| Modality | Source Key | Configured Path | Status |")
    lines.append("|---|---|---|---|")
    for mod in ("video", "image", "text"):
        for key, info in (raw_source_status.get(mod) or {}).items():
            lines.append(f"| `{mod}` | `{key}` | `{info.get('path') or '—'}` | `{info.get('state')}` |")

    if modality_audits:
        lines.extend(["", "---", "", "## 3. Staged Hard-Negative Pool Summary & 6-Axis Leakage Proof", ""])
        lines.append("| Modality | Total | Train | Val | Labels (`0`:real/human, `1`:fake/ai) | Pool Audit | Rejected Pre-Filter |")
        lines.append("|---|---:|---:|---:|---|---|---:|")
        for mod, aud in modality_audits.items():
            lines.append(
                f"| `{mod}` | {aud['total_records']} | {aud['train_count']} | {aud['val_count']} | "
                f"`{aud['label_counts']}` | `{'PASS' if aud['passed'] else 'FAIL'}` | {aud.get('rejected_count', 0)} |"
            )

        lines.extend(
            [
                "",
                "### Leakage Overlap Matrix (All Values Must Be `0`)",
                "",
                "| Modality | Eval ID | Eval Source | Eval Gen | Eval SHA256 | Eval Near-Dup | Train↔Val ID | Train↔Val Source | Train↔Val SHA256 | Train↔Val Near-Dup | Prov Errors | Missing Files |",
                "|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|",
            ]
        )
        for mod, aud in modality_audits.items():
            ov = aud["overlap_counts"]
            lines.append(
                f"| `{mod}` | {ov['eval_identity']} | {ov['eval_source']} | {ov['eval_generator']} | "
                f"{ov['eval_sha256']} | {ov['eval_neardup']} | {ov['internal_train_val_identity']} | "
                f"{ov['internal_train_val_source']} | {ov['internal_train_val_sha256']} | "
                f"{ov['internal_train_val_neardup']} | {aud['provenance_error_count']} | {aud['missing_file_count']} |"
            )

        for mod, aud in modality_audits.items():
            lines.extend(["", f"### `{mod}` Pool Breakdown", ""])
            lines.append(f"- **Categories:** `{aud.get('category_counts', {})}`")
            lines.append(f"- **Generators:** `{aud.get('generators', [])}`")
            if aud.get("genre_counts"):
                lines.append(f"- **Genres:** `{aud.get('genre_counts')}`")
            if aud.get("style_counts"):
                lines.append(f"- **Writer Styles:** `{aud.get('style_counts')}`")
            lines.append(f"- **Licenses:** `{aud.get('licenses', [])}`")
            for disc in aud.get("disclosures") or []:
                lines.append(f"- **Protocol Disclosure:** {disc}")

    next_section = 4 if modality_audits else 3
    lines.extend(
        [
            "",
            "---",
            "",
            f"## {next_section}. Reproducible Staging & Verification Commands",
            "",
            "```bash",
            "# Stage all modalities once external raw roots in eval/config/data_paths.yaml are mounted (fail-closed):",
            "python eval/scripts/curate_hardneg.py --modality all --clean",
            "",
            "# Independently verify any staged pool under eval/data/hardneg/:",
            "python eval/scripts/validate_hardneg_pools.py --modality all",
            "```",
            "",
        ]
    )
    return "\n".join(lines)


def write_audit_artifacts(
    markdown_text: str,
    audit_payload: Dict[str, Any],
    md_paths: Iterable[Path],
    json_paths: Iterable[Path],
) -> None:
    """Write Markdown split notes and JSON audit payload to requested paths."""
    for p in md_paths:
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(markdown_text, encoding="utf-8")
    serialized = json.dumps(audit_payload, indent=2) + "\n"
    for p in json_paths:
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(serialized, encoding="utf-8")

