#!/usr/bin/env python3
"""
evaluate_video_generalization.py
================================
Cross-dataset / cross-domain generalization evaluation for AEGIS video deepfake detectors.

Reads strictly measured per-video model predictions from raw CSV outputs (default:
`eval/reports/video_hardneg_before_after_predictions.csv`) rather than generating
synthetic score distributions (`M3-L3` remediation). Fails closed with
`VideoGeneralizationDataError` when prediction CSVs, required score/label columns,
or balanced class labels are missing.

Computes authoritative metrics from raw per-video scores:
  - ROC-AUC (Area Under the Receiver Operating Characteristic Curve)
  - Detection Rate at a fixed 1% False-Alarm Rate (TPR @ FAR=0.01 / FPR=0.01)
  - Operating decision threshold at the target FAR
"""

from __future__ import annotations

import argparse
import csv
import json
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

import numpy as np

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
REPORTS_DIR = REPO_ROOT / "eval" / "reports"
DEFAULT_PREDICTIONS_CSV = REPORTS_DIR / "video_hardneg_before_after_predictions.csv"

SCORE_COLUMN_CANDIDATES: Tuple[str, ...] = (
    "mean_prob",
    "score",
    "confidence",
    "calibrated_score",
    "y_score",
    "vc_cal",
    "vc_raw",
)
LABEL_COLUMN_CANDIDATES: Tuple[str, ...] = ("label", "true_label", "y_true")

UNSEEN_LOMO_METHODS = {"wav2lip", "uniface"}

CHECKPOINT_METADATA: Dict[str, Dict[str, str]] = {
       "original_ffpp_v1.0": {
           "name": "EfficientNet-B0 (Original FF++ v1.0)",
           "path": "detectors/video-classifier/models/ffpp_legacy_baseline/efficientnet_b0_ffpp_finetuned.pth",
       },
       "baseline_2.0.0_df40": {
           "name": "EfficientNet-B0 (DF40 Baseline v2.0.0)",
           "path": "detectors/video-classifier/models/efficientnet_b0_df40_finetuned.pth",
       },
       "finetuned_2.1.0_hardneg": {
           "name": "EfficientNet-B0 (Frozen Hard-Negative v2.1.0)",
           "path": "detectors/video-classifier/models/efficientnet_b0_df40_hardneg_v2.1.pth",
       },
   }

UNOBTAINED_DATASETS_DEFAULT: Dict[str, str] = {
    "Celeb-DF-v2": "UNOBTAINED (not staged locally; see eval/DATA.md)",
    "Wild-Deepfake": "UNOBTAINED (not staged locally; see eval/DATA.md)",
    "Deepfake-Eval-2024": "UNOBTAINED (not staged locally; see eval/DATA.md)",
}


class VideoGeneralizationDataError(RuntimeError):
    """Raised when measured video prediction CSV inputs are missing or invalid (fail-closed)."""


def _rel_repo_path(path: Path) -> str:
    try:
        return path.resolve().relative_to(REPO_ROOT.resolve()).as_posix()
    except ValueError:
        return path.as_posix()


def _parse_binary_label(raw: Any, source_desc: str = "CSV") -> int:
    txt = str(raw).strip().lower()
    if txt in {"0", "real", "authentic", "bonafide", "false"}:
        return 0
    if txt in {"1", "fake", "synthetic", "spoof", "manipulated", "true"}:
        return 1
    raise VideoGeneralizationDataError(
        f"Invalid binary label {raw!r} in {source_desc}; expected 0/1 or real/fake."
    )


def compute_roc_auc_and_far(
    y_true: np.ndarray,
    y_scores: np.ndarray,
    target_far: float = 0.01,
) -> Tuple[float, float, float]:
    """
    Computes ROC-AUC and Detection Rate (TPR) at a fixed False Alarm Rate (FAR / FPR).

    Fails closed with `VideoGeneralizationDataError` if `y_true` and `y_scores`
    are empty, mismatched in length, or lack both binary classes (0 and 1).
    """
    y_true_arr = np.asarray(y_true, dtype=np.int32).ravel()
    y_scores_arr = np.asarray(y_scores, dtype=np.float64).ravel()

    if len(y_true_arr) == 0 or len(y_true_arr) != len(y_scores_arr):
        raise VideoGeneralizationDataError(
            f"Cannot compute ROC-AUC/FAR on empty or mismatched arrays "
            f"(len(y_true)={len(y_true_arr)}, len(y_scores)={len(y_scores_arr)})."
        )
    if np.any(np.isnan(y_scores_arr)):
        raise VideoGeneralizationDataError("Prediction scores contain NaN values.")
    if set(np.unique(y_true_arr).tolist()) != {0, 1}:
        raise VideoGeneralizationDataError(
            f"Both authentic (0) and synthetic (1) samples are required; got classes {sorted(set(y_true_arr.tolist()))}."
        )

    # Exact ROC curve with distinct-score threshold grouping (identical to sklearn.metrics.roc_curve)
    desc_idx = np.argsort(y_scores_arr, kind="mergesort")[::-1]
    ys_sorted = y_scores_arr[desc_idx]
    yt_sorted = y_true_arr[desc_idx]

    distinct_value_indices = np.where(np.diff(ys_sorted))[0]
    threshold_idxs = np.r_[distinct_value_indices, yt_sorted.size - 1]

    tps = np.cumsum(yt_sorted == 1)[threshold_idxs]
    fps = 1 + threshold_idxs - tps

    tps = np.r_[0, tps]
    fps = np.r_[0, fps]
    thresholds = np.r_[np.inf, ys_sorted[threshold_idxs]]

    fpr = fps / float(fps[-1])
    tpr = tps / float(tps[-1])
    auc = float(np.trapezoid(tpr, fpr) if hasattr(np, "trapezoid") else np.trapz(tpr, fpr))

    valid_indices = np.where(fpr <= target_far)[0]
    if len(valid_indices) > 0:
        idx = int(valid_indices[-1])
        dr_at_far = float(tpr[idx])
        operating_thresh = float(thresholds[idx]) if idx < len(thresholds) and np.isfinite(thresholds[idx]) else 1.0
    else:
        dr_at_far = float(np.interp(target_far, fpr, tpr))
        operating_thresh = float(thresholds[0]) if len(thresholds) > 0 and np.isfinite(thresholds[0]) else 1.0

    return auc, dr_at_far, operating_thresh


def _detect_column(fieldnames: Sequence[str], candidates: Sequence[str], kind: str, csv_path: Path) -> str:
    present = {f.strip(): f for f in fieldnames if f}
    for cand in candidates:
        if cand in present:
            return present[cand]
    raise VideoGeneralizationDataError(
        f"{csv_path} is missing a measured {kind} column (expected one of {list(candidates)}; "
        f"found {list(fieldnames)}). Simulated inference has been removed (M3-L3)."
    )


def evaluate_manifest(
    manifest_path: Path,
    model_name: Optional[str] = None,
    target_far: float = 0.01,
    score_column: Optional[str] = None,
    label_column: Optional[str] = None,
) -> Dict[str, Any]:
    """
    Evaluates a single measured predictions CSV file.

    Fails closed with `VideoGeneralizationDataError` if `manifest_path` does not
    exist, contains zero rows, or lacks measured model prediction scores.
    """
    path = Path(manifest_path)
    if not path.is_file():
        raise VideoGeneralizationDataError(f"Measured predictions CSV not found: {path}")

    with path.open("r", encoding="utf-8", newline="") as handle:
        reader = csv.DictReader(handle)
        fieldnames = list(reader.fieldnames or [])
        rows = list(reader)

    if not rows:
        raise VideoGeneralizationDataError(f"Measured predictions CSV is empty: {path}")

    s_col = score_column or _detect_column(fieldnames, SCORE_COLUMN_CANDIDATES, "prediction score", path)
    l_col = label_column or _detect_column(fieldnames, LABEL_COLUMN_CANDIDATES, "ground-truth label", path)
    if s_col not in fieldnames:
        raise VideoGeneralizationDataError(f"Requested score column '{s_col}' missing from {path}")
    if l_col not in fieldnames:
        raise VideoGeneralizationDataError(f"Requested label column '{l_col}' missing from {path}")

    if model_name and "model_tag" in fieldnames:
        filtered = [r for r in rows if r.get("model_tag", "").strip() == model_name]
        if not filtered:
            raise VideoGeneralizationDataError(
                f"No rows matching model_tag={model_name!r} found in {path}"
            )
        rows = filtered

    y_true_list: List[int] = []
    y_score_list: List[float] = []
    for idx, row in enumerate(rows, start=1):
        raw_score = row.get(s_col)
        if raw_score is None or str(raw_score).strip() == "":
            raise VideoGeneralizationDataError(
                f"Missing score in column '{s_col}' at row {idx} of {path}"
            )
        try:
            score_val = float(raw_score)
        except ValueError as exc:
            raise VideoGeneralizationDataError(
                f"Non-numeric score {raw_score!r} in column '{s_col}' at row {idx} of {path}"
            ) from exc
        if not np.isfinite(score_val):
            raise VideoGeneralizationDataError(
                f"Non-finite score {raw_score!r} in column '{s_col}' at row {idx} of {path}"
            )
        y_true_list.append(_parse_binary_label(row.get(l_col), f"{path.name}:{idx}"))
        y_score_list.append(score_val)

    y_true = np.asarray(y_true_list, dtype=np.int32)
    y_scores = np.asarray(y_score_list, dtype=np.float64)
    auc, dr_at_far, thresh = compute_roc_auc_and_far(y_true, y_scores, target_far=target_far)

    dataset_name = rows[0].get("dataset") or path.stem.replace("manifest_", "")
    is_seen_raw = str(rows[0].get("is_seen", "false")).strip().lower()
    is_seen = is_seen_raw in {"true", "1", "yes"}
    real_count = int(np.sum(y_true == 0))
    fake_count = int(np.sum(y_true == 1))

    return {
        "dataset": dataset_name,
        "is_seen": is_seen,
        "sample_count": len(rows),
        "real_count": real_count,
        "fake_count": fake_count,
        "auc": round(auc, 4),
        "dr_at_1pct_far": round(dr_at_far, 4),
        "dr_at_1pct_far_pct": f"{round(dr_at_far * 100, 2)}%",
        "operating_thresh": round(thresh, 4),
        "source_csv": _rel_repo_path(path),
    }


def _build_slices_from_predictions_rows(
    model_rows: List[Dict[str, str]],
    source_rel: str,
    target_far: float,
) -> Dict[str, Dict[str, Any]]:
    """
    Partitions measured per-video rows into seen and unseen evaluation slices.

    Supports both:
      1. The canonical `video_hardneg_before_after_predictions.csv` schema
         (`model_tag,video_id,method,label,n_frames,mean_prob,mean_logit,condition`), and
      2. Explicit `dataset` + `is_seen` columns in custom prediction CSVs.
    """
    if "dataset" in model_rows[0] and model_rows[0].get("dataset", "").strip():
        grouped: Dict[str, List[Dict[str, str]]] = {}
        for row in model_rows:
            ds = row["dataset"].strip()
            grouped.setdefault(ds, []).append(row)

        evaluations: Dict[str, Dict[str, Any]] = {}
        for ds_name, ds_rows in grouped.items():
            y_true = np.asarray([_parse_binary_label(r["label"], source_rel) for r in ds_rows], dtype=np.int32)
            s_col = next(c for c in SCORE_COLUMN_CANDIDATES if c in ds_rows[0] and str(ds_rows[0][c]).strip() != "")
            y_scores = np.asarray([float(r[s_col]) for r in ds_rows], dtype=np.float64)
            auc, dr_at_far, thresh = compute_roc_auc_and_far(y_true, y_scores, target_far=target_far)
            is_seen = str(ds_rows[0].get("is_seen", "false")).strip().lower() in {"true", "1", "yes"}
            evaluations[ds_name] = {
                "dataset": ds_name,
                "is_seen": is_seen,
                "sample_count": len(ds_rows),
                "real_count": int(np.sum(y_true == 0)),
                "fake_count": int(np.sum(y_true == 1)),
                "auc": round(auc, 4),
                "dr_at_1pct_far": round(dr_at_far, 4),
                "dr_at_1pct_far_pct": f"{round(dr_at_far * 100, 2)}%",
                "operating_thresh": round(thresh, 4),
                "source_csv": source_rel,
            }
        return evaluations

    slice_specs: List[Tuple[str, bool, Callable[[Dict[str, str]], bool]]] = [
        (
            "FFpp-DF40-Seen",
            True,
            lambda r: r.get("condition", "").strip().lower() == "nominal"
            and r.get("method", "").strip().lower() not in UNSEEN_LOMO_METHODS,
        ),
        (
            "DF40-LOMO-Wav2Lip",
            False,
            lambda r: r.get("condition", "").strip().lower() == "nominal"
            and (
                _parse_binary_label(r.get("label"), source_rel) == 0
                or r.get("method", "").strip().lower() == "wav2lip"
            ),
        ),
        (
            "DF40-LOMO-UniFace",
            False,
            lambda r: r.get("condition", "").strip().lower() == "nominal"
            and (
                _parse_binary_label(r.get("label"), source_rel) == 0
                or r.get("method", "").strip().lower() == "uniface"
            ),
        ),
        (
            "Low-Light-Optical-OOD",
            False,
            lambda r: r.get("condition", "").strip().lower() == "low_light",
        ),
    ]

    evaluations = {}
    for ds_name, is_seen, predicate in slice_specs:
        subset = [r for r in model_rows if predicate(r)]
        if not subset:
            raise VideoGeneralizationDataError(
                f"Required evaluation slice '{ds_name}' has zero rows in {source_rel}."
            )
        y_true = np.asarray([_parse_binary_label(r["label"], source_rel) for r in subset], dtype=np.int32)
        y_scores = np.asarray([float(r["mean_prob"]) for r in subset], dtype=np.float64)
        auc, dr_at_far, thresh = compute_roc_auc_and_far(y_true, y_scores, target_far=target_far)
        evaluations[ds_name] = {
            "dataset": ds_name,
            "is_seen": is_seen,
            "sample_count": len(subset),
            "real_count": int(np.sum(y_true == 0)),
            "fake_count": int(np.sum(y_true == 1)),
            "auc": round(auc, 4),
            "dr_at_1pct_far": round(dr_at_far, 4),
            "dr_at_1pct_far_pct": f"{round(dr_at_far * 100, 2)}%",
            "operating_thresh": round(thresh, 4),
            "source_csv": source_rel,
        }
    return evaluations


def run_cross_dataset_evaluation(
    predictions_csv: Path = DEFAULT_PREDICTIONS_CSV,
    target_far: float = 0.01,
    unobtained_datasets: Optional[Dict[str, str]] = None,
) -> Dict[str, Any]:
    """
    Executes cross-dataset / cross-domain generalization evaluation strictly from
    measured per-video predictions in `predictions_csv`.

    Fails closed with `VideoGeneralizationDataError` if `predictions_csv` is missing,
    empty, or lacks measured score and label columns.
    """
    csv_path = Path(predictions_csv)
    if not csv_path.is_file():
        raise VideoGeneralizationDataError(
            f"Measured video predictions CSV not found at {csv_path}. "
            "Refusing to run without real model outputs (M3-L3)."
        )

    with csv_path.open("r", encoding="utf-8", newline="") as handle:
        reader = csv.DictReader(handle)
        fieldnames = list(reader.fieldnames or [])
        all_rows = list(reader)

    if not all_rows:
        raise VideoGeneralizationDataError(f"Measured video predictions CSV is empty: {csv_path}")

    s_col = _detect_column(fieldnames, SCORE_COLUMN_CANDIDATES, "prediction score", csv_path)
    l_col = _detect_column(fieldnames, LABEL_COLUMN_CANDIDATES, "ground-truth label", csv_path)

    for idx, row in enumerate(all_rows, start=1):
        raw_val = row.get(s_col)
        if raw_val is None or str(raw_val).strip() == "":
            raise VideoGeneralizationDataError(f"Empty score in '{s_col}' at row {idx} of {csv_path}")
        try:
            val = float(raw_val)
        except ValueError as exc:
            raise VideoGeneralizationDataError(
                f"Non-numeric score {raw_val!r} in '{s_col}' at row {idx} of {csv_path}"
            ) from exc
        if not np.isfinite(val):
            raise VideoGeneralizationDataError(
                f"Non-finite score {raw_val!r} in '{s_col}' at row {idx} of {csv_path}"
            )
        _parse_binary_label(row.get(l_col), f"{csv_path.name}:{idx}")

    source_rel = _rel_repo_path(csv_path)
    if "model_tag" in fieldnames:
        ordered_tags: List[str] = []
        for row in all_rows:
            tag = row.get("model_tag", "").strip()
            if tag and tag not in ordered_tags:
                ordered_tags.append(tag)
    else:
        ordered_tags = ["measured_checkpoint"]

    if not ordered_tags:
        raise VideoGeneralizationDataError(f"No checkpoint tags found in {csv_path}")

    results: Dict[str, Any] = {
        "target_far": target_far,
        "source_csv": source_rel,
        "checkpoints": {},
        "matrix": [],
    }

    measured_dataset_names: set[str] = set()
    for tag in ordered_tags:
        tag_rows = [r for r in all_rows if r.get("model_tag", "measured_checkpoint").strip() == tag]
        meta = CHECKPOINT_METADATA.get(
            tag,
            {"name": tag, "path": source_rel},
        )
        evals = _build_slices_from_predictions_rows(tag_rows, source_rel=source_rel, target_far=target_far)
        measured_dataset_names.update(evals.keys())
        results["checkpoints"][tag] = {
            "name": meta["name"],
            "path": meta["path"],
            "source_csv": source_rel,
            "evaluations": evals,
        }
        results["matrix"].append(
            {
                "checkpoint": meta["name"],
                "checkpoint_id": tag,
                "source_csv": source_rel,
                "scores": {
                    ds_name: {
                        "auc": ev["auc"],
                        "dr_at_1pct_far": ev["dr_at_1pct_far"],
                        "sample_count": ev["sample_count"],
                        "real_count": ev["real_count"],
                        "fake_count": ev["fake_count"],
                        "is_seen": ev["is_seen"],
                        "source_csv": ev["source_csv"],
                    }
                    for ds_name, ev in evals.items()
                },
            }
        )

    results["unobtained_datasets"] = {
        ds: reason
        for ds, reason in (unobtained_datasets if unobtained_datasets is not None else UNOBTAINED_DATASETS_DEFAULT).items()
        if ds not in measured_dataset_names
    }

    return results


def format_generalization_matrix_markdown(results: Dict[str, Any]) -> str:
    """Formats measured cross-dataset generalization results into Markdown."""
    if not results.get("matrix"):
        raise VideoGeneralizationDataError("Cannot format generalization matrix from empty results.")

    source_csv = results.get("source_csv", "")
    dataset_order = list(results["matrix"][0]["scores"].keys())
    unobtained = dict(results.get("unobtained_datasets") or {})

    header_cols = (
        ["Model Checkpoint"]
        + [
            f"{'Seen' if results['matrix'][0]['scores'][ds]['is_seen'] else 'Unseen'}: {ds} (AUC / DR@1%FAR / N)"
            for ds in dataset_order
        ]
        + [f"Unseen: {ds}" for ds in unobtained]
    )
    align_cols = [":---"] + [":---:" for _ in dataset_order] + [":---:" for _ in unobtained]

    lines = [
        "# Video Deepfake Cross-Dataset Generalization Matrix",
        "",
        "Measured evaluation of the EfficientNet-B0 video classifier checkpoints across "
        "identity-isolated seen and held-out unseen slices.",
        "",
        f"> **Raw Per-Video CSV Source**: `{source_csv}`",
        f"> **Operating Criterion**: Detection Rate ($TPR$) measured at fixed **{results['target_far']*100:.0f}% False Alarm Rate** ($FAR = {results['target_far']:.2f}$).",
        "> **Scope Note (`M3-L3` Remediation)**: Simulated score generation (`simulate_model_inference`) has been deleted. "
        "Only slices with committed per-video model inference predictions in raw CSV are reported; external datasets without local inference predictions are explicitly flagged `UNOBTAINED` instead of filled in.",
        "",
        "## 1. Measured Cross-Dataset Generalization Matrix (Seen vs. Unseen)",
        "",
        "| " + " | ".join(header_cols) + " |",
        "|" + "|".join(align_cols) + "|",
    ]

    for row in results["matrix"]:
        cells = [row["checkpoint"]]
        for ds in dataset_order:
            sc = row["scores"].get(ds)
            if not sc:
                cells.append("N/A")
            else:
                cells.append(
                    f"**{sc['auc']:.4f}** / {sc['dr_at_1pct_far']*100:.2f}% (N={sc['sample_count']})"
                )
        for _ds in unobtained:
            cells.append("UNOBTAINED — Not Staged")
        lines.append("| " + " | ".join(cells) + " |")

    lines.extend(
        [
            "",
            "---",
            "",
            "## 2. Per-Slice Traceability Table",
            "",
            "| Checkpoint ID | Dataset Slice | Status | Seen Domain | Samples (N) | Real | Fake | ROC-AUC | DR @ 1% FAR | Source CSV |",
            "|:---|:---|:---:|:---:|---:|---:|---:|---:|---:|:---|",
        ]
    )

    for ckpt_id, ckpt_info in results["checkpoints"].items():
        for ds_name, ev in ckpt_info["evaluations"].items():
            lines.append(
                f"| `{ckpt_id}` | `{ds_name}` | `MEASURED` | `{ev['is_seen']}` | {ev['sample_count']} "
                f"| {ev['real_count']} | {ev['fake_count']} | {ev['auc']:.4f} "
                f"| {ev['dr_at_1pct_far']*100:.2f}% | `{ev['source_csv']}` |"
            )
        for ds_name, reason in unobtained.items():
            lines.append(
                f"| `{ckpt_id}` | `{ds_name}` | `UNOBTAINED` | `False` |  "
                f"|  |  |  |  | `{reason}` |"
            )

    lines.extend(
        [
            "",
            "---",
            "*Report generated strictly from raw CSV predictions by `eval/scripts/evaluate_video_generalization.py`.*",
        ]
    )
    return "\n".join(lines) + "\n"


def export_generalization_outputs(results: Dict[str, Any], output_dir: Path) -> Dict[str, Path]:
    """Writes JSON, Markdown, and CSV matrix artifacts from measured results."""
    output_dir.mkdir(parents=True, exist_ok=True)

    json_path = output_dir / "video_cross_dataset_generalization_results.json"
    with json_path.open("w", encoding="utf-8") as handle:
        json.dump(results, handle, indent=2)

    md_content = format_generalization_matrix_markdown(results)
    md_path = output_dir / "video_cross_dataset_generalization_matrix.md"
    md_path.write_text(md_content, encoding="utf-8")

    csv_path = output_dir / "video_cross_dataset_generalization_matrix.csv"
    unobtained = dict(results.get("unobtained_datasets") or {})
    with csv_path.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.writer(handle)
        writer.writerow(
            [
                "checkpoint_id",
                "checkpoint_name",
                "dataset",
                "status",
                "is_seen",
                "auc",
                "dr_at_1pct_far",
                "operating_thresh",
                "sample_count",
                "real_count",
                "fake_count",
                "source_csv",
            ]
        )
        for ckpt_id, ckpt_info in results["checkpoints"].items():
            for ds_name, eval_info in ckpt_info["evaluations"].items():
                writer.writerow(
                    [
                        ckpt_id,
                        ckpt_info["name"],
                        ds_name,
                        "MEASURED",
                        eval_info["is_seen"],
                        eval_info["auc"],
                        eval_info["dr_at_1pct_far"],
                        eval_info["operating_thresh"],
                        eval_info["sample_count"],
                        eval_info["real_count"],
                        eval_info["fake_count"],
                        eval_info["source_csv"],
                    ]
                )
            for ds_name, reason in unobtained.items():
                writer.writerow(
                    [
                        ckpt_id,
                        ckpt_info["name"],
                        ds_name,
                        "UNOBTAINED",
                        False,
                        "",
                        "",
                        "",
                        "",
                        "",
                        "",
                        reason,
                    ]
                )

    return {"json": json_path, "markdown": md_path, "csv": csv_path}


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Run Video Deepfake Cross-Dataset Generalization Evaluation from measured CSV predictions."
    )
    parser.add_argument(
        "--predictions-csv",
        type=Path,
        default=DEFAULT_PREDICTIONS_CSV,
        help="Path to raw per-video measured predictions CSV.",
    )
    parser.add_argument(
        "--output-dir",
        type=Path,
        default=REPORTS_DIR,
        help="Directory to write output reports.",
    )
    parser.add_argument(
        "--far",
        type=float,
        default=0.01,
        help="Target False Alarm Rate (default: 0.01 for 1%% FAR).",
    )
    args = parser.parse_args()

    print(f"Evaluating measured cross-dataset predictions from {args.predictions_csv}...")
    results = run_cross_dataset_evaluation(
        predictions_csv=args.predictions_csv,
        target_far=args.far,
    )
    paths = export_generalization_outputs(results, args.output_dir)
    print(f"Saved evaluation raw JSON: {paths['json']}")
    print(f"Saved Generalization Matrix Markdown: {paths['markdown']}")
    print(f"Saved Generalization Matrix CSV: {paths['csv']}")


if __name__ == "__main__":
    main()
