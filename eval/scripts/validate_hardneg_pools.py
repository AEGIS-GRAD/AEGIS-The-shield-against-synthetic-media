"""Standalone fail-closed validator for staged Task 7 hard-negative pools.

Examples:
    python eval/scripts/validate_hardneg_pools.py --modality all
    python eval/scripts/validate_hardneg_pools.py --pool-dir eval/data/hardneg --modality text
"""

from __future__ import annotations

import argparse
import csv
import json
import sys
from pathlib import Path
from typing import Any, Dict, List

REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from eval.hardneg.config import (  # noqa: E402
    DEFAULT_CONFIG_PATH,
    check_raw_sources_status,
    load_hardneg_config,
    resolve_path,
)
from eval.hardneg.eval_index import build_protected_eval_index  # noqa: E402
from eval.hardneg.leakage import audit_modality_pool  # noqa: E402
from eval.hardneg.report import render_split_notes, write_audit_artifacts  # noqa: E402


def _load_csv_records(path: Path) -> List[Dict[str, Any]]:
    with open(path, "r", encoding="utf-8-sig", newline="") as fh:
        rows = list(csv.DictReader(fh))
    for r in rows:
        if "label" in r and str(r["label"]).strip() in {"0", "1"}:
            r["label"] = int(r["label"])
    return rows


def _load_jsonl_records(path: Path) -> List[Dict[str, Any]]:
    rows: List[Dict[str, Any]] = []
    with open(path, "r", encoding="utf-8") as fh:
        for line in fh:
            if line.strip():
                rows.append(json.loads(line))
    return rows


def parse_args(argv: List[str] | None = None) -> argparse.Namespace:
    ap = argparse.ArgumentParser(description="Validate staged Task 7 hard-negative pools against Month 3 eval sets.")
    ap.add_argument("--config", type=Path, default=DEFAULT_CONFIG_PATH)
    ap.add_argument("--pool-dir", type=Path, default=None, help="Staged pool root (default: eval/data/hardneg)")
    ap.add_argument("--modality", choices=("video", "image", "text", "all"), default="all")
    ap.add_argument("--report", type=Path, default=None, help="Optional Markdown report output path")
    ap.add_argument("--audit-json", type=Path, default=None, help="Optional JSON audit output path")
    return ap.parse_args(argv)


def main(argv: List[str] | None = None) -> int:
    args = parse_args(argv)
    cfg = load_hardneg_config(args.config)
    eval_idx = build_protected_eval_index(cfg, repo_root=REPO_ROOT)
    pool_root = Path(args.pool_dir) if args.pool_dir else resolve_path(cfg["staged_root"], REPO_ROOT)
    near_dup_cfg = cfg.get("near_dup") or {}

    targets = ("video", "image", "text") if args.modality == "all" else (args.modality,)
    audits: Dict[str, Dict[str, Any]] = {}
    errors: List[str] = []

    for mod in targets:
        if mod in ("video", "image"):
            label_file = pool_root / mod / "labels.csv"
            if not label_file.is_file():
                errors.append(f"Missing staged {mod} label file: {label_file}")
                continue
            records = _load_csv_records(label_file)
            retrain_ok = {
                str(g).strip().lower()
                for g in (cfg[mod].get("identity_isolated_retrain_generators") or [])
            }
            aud = audit_modality_pool(
                records,
                eval_idx=eval_idx.for_modality(mod),
                modality=mod,
                near_dup_cfg=near_dup_cfg,
                allowed_retrain_generators=retrain_ok,
                check_files_exist=True,
                repo_root=REPO_ROOT,
            )
        else:
            label_file = pool_root / "text" / "labels.jsonl"
            if not label_file.is_file():
                errors.append(f"Missing staged text label file: {label_file}")
                continue
            records = _load_jsonl_records(label_file)
            aud = audit_modality_pool(
                records,
                eval_idx=eval_idx.text,
                modality="text",
                near_dup_cfg=near_dup_cfg,
                allowed_retrain_generators=set(),
                check_files_exist=False,
                repo_root=REPO_ROOT,
            )
        audits[mod] = aud
        if not aud["passed"]:
            errors.append(
                f"{mod} audit FAILED: overlaps={aud['overlap_counts']} "
                f"prov_errs={aud['provenance_error_count']} missing={aud['missing_file_count']}"
            )

    immutability = eval_idx.verify_immutability()
    if not immutability["intact"]:
        errors.append(f"Eval immutability violated: {immutability}")

    if args.report or args.audit_json:
        md_text = render_split_notes(
            eval_idx=eval_idx,
            modality_audits=audits,
            immutability_report=immutability,
            mode_label="VALIDATED_STAGED_POOLS",
            raw_source_status=check_raw_sources_status(cfg, repo_root=REPO_ROOT),
        )
        payload = {"immutability": immutability, "modality_audits": audits, "errors": errors}
        write_audit_artifacts(
            md_text,
            payload,
            [args.report] if args.report else [],
            [args.audit_json] if args.audit_json else [],
        )

    if errors:
        print("VALIDATION FAILED:", file=sys.stderr)
        for err in errors:
            print(f"  - {err}", file=sys.stderr)
        return 1

    print(f"VALIDATION PASSED for {list(audits.keys())} (eval files intact={immutability['checked_files']}).")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

