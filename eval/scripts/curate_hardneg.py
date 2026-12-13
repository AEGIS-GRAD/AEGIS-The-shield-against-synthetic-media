"""Unified CLI for Task 7 hard-negative fine-tuning pool curation (fail-closed).

Examples:
    python eval/scripts/curate_hardneg.py --audit-eval-only
    python eval/scripts/curate_hardneg.py --modality all --clean
    python eval/scripts/curate_hardneg.py --modality text --text-human-root D:/datasets/human_ood_genres
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path
from typing import Any, Dict, List

REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from eval.hardneg.config import (  # noqa: E402
    DEFAULT_CONFIG_PATH,
    MissingRawDataError,
    check_raw_sources_status,
    load_hardneg_config,
    resolve_path,
)
from eval.hardneg.eval_index import build_protected_eval_index  # noqa: E402
from eval.hardneg.image_curator import curate_image_pool  # noqa: E402
from eval.hardneg.report import render_split_notes, write_audit_artifacts  # noqa: E402
from eval.hardneg.text_curator import curate_text_pool  # noqa: E402
from eval.hardneg.video_curator import curate_video_pool  # noqa: E402


def parse_args(argv: List[str] | None = None) -> argparse.Namespace:
    ap = argparse.ArgumentParser(description="Curate leakage-free Task 7 hard-negative fine-tuning pools.")
    ap.add_argument("--config", type=Path, default=DEFAULT_CONFIG_PATH, help="Path to eval/config/data_paths.yaml")
    ap.add_argument("--modality", choices=("video", "image", "text", "all"), default="all")
    ap.add_argument("--output-dir", type=Path, default=None, help="Override staged root (default: eval/data/hardneg)")
    ap.add_argument("--clean", action="store_true", help="Clean target modality dir(s) before staging")
    ap.add_argument(
        "--audit-eval-only",
        action="store_true",
        help="Read-only audit of Month 3 eval inventory and raw source availability without staging media.",
    )
    ap.add_argument("--video-wav2lip-root", type=Path, default=None)
    ap.add_argument("--video-ffpp-root", type=Path, default=None)
    ap.add_argument("--image-web-root", type=Path, default=None)
    ap.add_argument("--image-real-root", type=Path, default=None)
    ap.add_argument("--text-human-root", type=Path, default=None)
    ap.add_argument("--text-non-native-root", type=Path, default=None)
    ap.add_argument("--text-ai-root", type=Path, default=None)
    ap.add_argument("--text-scores-csv", type=Path, default=None)
    ap.add_argument("--tracked-report", type=Path, default=None, help="Override tracked Markdown report path")
    ap.add_argument("--tracked-audit-json", type=Path, default=None, help="Override tracked JSON audit path")
    return ap.parse_args(argv)


def main(argv: List[str] | None = None) -> int:
    args = parse_args(argv)
    cfg = load_hardneg_config(args.config)
    eval_idx = build_protected_eval_index(cfg, repo_root=REPO_ROOT)
    raw_status = check_raw_sources_status(cfg, repo_root=REPO_ROOT)

    staged_root = Path(args.output_dir) if args.output_dir else resolve_path(cfg["staged_root"], REPO_ROOT)
    tracked_md = Path(args.tracked_report) if args.tracked_report else resolve_path(cfg["tracked_report"], REPO_ROOT)
    tracked_json = Path(args.tracked_audit_json) if args.tracked_audit_json else resolve_path(cfg["tracked_audit_json"], REPO_ROOT)

    modality_audits: Dict[str, Dict[str, Any]] = {}
    if args.audit_eval_only:
        mode_label = "EVAL_BASELINE_AUDIT_ONLY"
        md_targets = [tracked_md]
        json_targets = [tracked_json]
    else:
        mode_label = "STAGED_AND_VERIFIED"
        targets = ("video", "image", "text") if args.modality == "all" else (args.modality,)
        try:
            for mod in targets:
                sub_out = staged_root / mod
                if mod == "video":
                    modality_audits["video"] = curate_video_pool(
                        cfg,
                        eval_idx.video,
                        output_dir=sub_out,
                        wav2lip_root=args.video_wav2lip_root,
                        ffpp_root=args.video_ffpp_root,
                        clean=args.clean,
                        repo_root=REPO_ROOT,
                    )
                elif mod == "image":
                    modality_audits["image"] = curate_image_pool(
                        cfg,
                        eval_idx.image,
                        output_dir=sub_out,
                        web_root=args.image_web_root,
                        matched_real_root=args.image_real_root,
                        clean=args.clean,
                        repo_root=REPO_ROOT,
                    )
                elif mod == "text":
                    modality_audits["text"] = curate_text_pool(
                        cfg,
                        eval_idx.text,
                        output_dir=sub_out,
                        human_root=args.text_human_root,
                        non_native_root=args.text_non_native_root,
                        ai_root=args.text_ai_root,
                        scores_csv=args.text_scores_csv,
                        clean=args.clean,
                        repo_root=REPO_ROOT,
                    )
        except MissingRawDataError as exc:
            print(f"FAIL-CLOSED (missing raw data): {exc}", file=sys.stderr)
            return 1

        md_targets = [staged_root / "split_notes.md", tracked_md]
        json_targets = [staged_root / "audit_report.json", tracked_json]

    immutability = eval_idx.verify_immutability()
    md_text = render_split_notes(
        eval_idx=eval_idx,
        modality_audits=modality_audits,
        immutability_report=immutability,
        mode_label=mode_label,
        raw_source_status=raw_status,
    )
    payload = {
        "mode": mode_label,
        "immutability": immutability,
        "eval_inventory": {
            m: {
                "record_count": eval_idx.for_modality(m).record_count,
                "identities": len(eval_idx.for_modality(m).identities),
                "source_ids": len(eval_idx.for_modality(m).source_ids),
                "blocked_generators": sorted(eval_idx.for_modality(m).blocked_generators),
                "sha256s": len(eval_idx.for_modality(m).sha256s),
                "dhashes": len(eval_idx.for_modality(m).dhashes),
                "missing_optional_paths": eval_idx.for_modality(m).missing_optional_paths,
            }
            for m in ("video", "image", "text")
        },
        "raw_source_status": raw_status,
        "modality_audits": modality_audits,
    }
    write_audit_artifacts(md_text, payload, md_targets, json_targets)

    all_passed = bool(immutability["intact"]) and (
        args.audit_eval_only or (bool(modality_audits) and all(a["passed"] for a in modality_audits.values()))
    )
    print(f"Task 7 curation ({mode_label}): status={'PASS' if all_passed else 'FAIL'}")
    print(f"Eval immutability: {immutability['checked_files']} files verified intact={immutability['intact']}")
    for mod, aud in modality_audits.items():
        print(
            f"  [{mod}] total={aud['total_records']} train={aud['train_count']} "
            f"val={aud['val_count']} passed={aud['passed']}"
        )
    return 0 if all_passed else 1


if __name__ == "__main__":
    raise SystemExit(main())

