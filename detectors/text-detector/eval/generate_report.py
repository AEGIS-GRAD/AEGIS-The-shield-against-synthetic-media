"""
Comparative evaluation report generator: Baseline (Pre-Fine-Tuning) vs. Task 3 LoRA.

Delegates to `eval/evaluate.py` so clean vs. paraphrased metrics, OOD human FPR
at matched recall (vs. 27% baseline), and held-out LLM recall are computed strictly
from real model inference outputs without hardcoded placeholders.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import List, Optional

_EVAL_DIR = Path(__file__).resolve().parent
_PARENT_DIR = _EVAL_DIR.parent
_REPO_ROOT = _PARENT_DIR.parent.parent
for _p in (str(_EVAL_DIR), str(_PARENT_DIR), str(_REPO_ROOT)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from evaluate import evaluate_before_and_after  # noqa: E402
from task3_data import load_text_records  # noqa: E402


def run_comparison(
    data_file: str = "eval/data/text/text_eval_manifest.jsonl",
    base_model_dir: str = "detectors/text-detector/models/desklib-base",
    adapter_dir: str = "detectors/text-detector/models/desklib-finetuned/lora_adapter",
    report_dir: str = "eval/reports",
    report_prefix: str = "text_lora_task3_eval",
    baseline_ood_fpr_ref: float = 0.27,
) -> dict:
    records = load_text_records(Path(data_file))
    result = evaluate_before_and_after(
        records,
        base_model_dir=base_model_dir,
        adapter_dir=adapter_dir,
        baseline_ood_fpr_ref=baseline_ood_fpr_ref,
        report_dir=Path(report_dir),
        report_prefix=report_prefix,
    )
    print(json.dumps(result["summary"], indent=2))
    return result


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Generate Task 3 before/after DeBERTa-v3 LoRA evaluation report.")
    parser.add_argument("--data-file", default="eval/data/text/text_eval_manifest.jsonl")
    parser.add_argument("--base-model-dir", default="detectors/text-detector/models/desklib-base")
    parser.add_argument("--adapter-dir", default="detectors/text-detector/models/desklib-finetuned/lora_adapter")
    parser.add_argument("--report-dir", default="eval/reports")
    parser.add_argument("--report-prefix", default="text_lora_task3_eval")
    parser.add_argument("--baseline-ood-fpr-ref", type=float, default=0.27)
    args = parser.parse_args(argv)
    run_comparison(
        data_file=args.data_file,
        base_model_dir=args.base_model_dir,
        adapter_dir=args.adapter_dir,
        report_dir=args.report_dir,
        report_prefix=args.report_prefix,
        baseline_ood_fpr_ref=args.baseline_ood_fpr_ref,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
