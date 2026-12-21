"""
eval/scripts/run_full_system_benchmark.py
=========================================
AEGIS Full-System Unified Benchmark (CSV-Backed & Fail-Closed)
==============================================================
Computes unified benchmark metrics across all modalities and the live surveillance
path strictly from measured raw CSV outputs (`M3-L1` and `M3-L5` remediation):
  1. Video: `eval/reports/multimodal_ablation_results.csv` (`vc_cal`, `vc_lat_ms`)
  2. Audio: `eval/reports/multimodal_ablation_results.csv` (`aasist_cal`, `aasist_lat_ms`)
  3. Image: `eval/reports/robustness/detector_image_scores.csv` (`perturbation=clean`)
  4. Text: `eval/reports/robustness/detector_text_scores.csv` (`perturbation=clean`)
  5. Multimodal Fused (C8): `eval/reports/multimodal_ablation_results.csv` (`C8_all_four_*`)
  6. Forensic Evidence Bundles: `eval/reports/forensic_bundles_benchmark_raw.csv` (measured via `verify_bundle`)
  7. Live Surveillance Path: `eval/reports/surveillance_benchmark_windows.csv` + `engine/benchmark/results_edge_profiling.csv`

All synthetic Beta/Uniform/Normal generators (`M3-L1`), text synthetic fallbacks,
and hardcoded benchmark constants (`M3-L5`: `147.2 ms`, `850/420/1372.23/1850/45 MB`,
live-path `0.9850` AUC / `0.0240` ECE / `0.0150` Brier, Month 2 RTR `1.9406`) have
been deleted. Every evaluator fails closed with `BenchmarkDataError` when required
CSV inputs or columns are missing, and unmeasured latency/RAM fields remain `None`
rather than invented.
"""

from __future__ import annotations

import argparse
import csv
import json
import logging
import os
import sys
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

import numpy as np

try:
    import psutil
    HAS_PSUTIL = True
except ImportError:
    psutil = None
    HAS_PSUTIL = False

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

ORCHESTRATOR_APP = REPO_ROOT / "orchestrator" / "app"
if str(ORCHESTRATOR_APP) not in sys.path:
    sys.path.insert(0, str(ORCHESTRATOR_APP))

from eval.scripts.month2_metrics_audit import run_full_audit

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
    datefmt="%H:%M:%S",
)
logger = logging.getLogger("aegis.full_system_benchmark")

REPORTS_DIR = REPO_ROOT / "eval" / "reports"
OUTPUT_CSV = REPORTS_DIR / "full_system_benchmark_raw.csv"
OUTPUT_JSON = REPORTS_DIR / "full_system_benchmark_results.json"
MONTH2_RAW_CSV = REPORTS_DIR / "month2_vs_month1_full_benchmark_raw.csv"
MULTIMODAL_ABLATION_CSV = REPORTS_DIR / "multimodal_ablation_results.csv"
IMAGE_SCORES_CSV = REPORTS_DIR / "robustness" / "detector_image_scores.csv"
TEXT_SCORES_CSV = REPORTS_DIR / "robustness" / "detector_text_scores.csv"
BUNDLES_RAW_CSV = REPORTS_DIR / "forensic_bundles_benchmark_raw.csv"
SURVEILLANCE_WINDOWS_CSV = REPORTS_DIR / "surveillance_benchmark_windows.csv"
EDGE_PROFILING_CSV = REPO_ROOT / "engine" / "benchmark" / "results_edge_profiling.csv"
SAMPLE_BUNDLES_DIR = REPO_ROOT / "tools" / "evidence_verifier" / "sample_bundles"

OPTIMIZED_EDGE_CONFIG_NAME = "Video Swin-Tiny INT8 + Kernel Fusion (Optimized)"


class BenchmarkDataError(RuntimeError):
    """Fail-closed exception raised when required raw benchmark CSVs or columns are missing."""


def _rel_repo_path(path: Path) -> str:
    try:
        return path.resolve().relative_to(REPO_ROOT.resolve()).as_posix()
    except ValueError:
        return path.as_posix()


def _require_csv_rows(csv_path: Path, required_columns: Sequence[str]) -> List[Dict[str, str]]:
    path = Path(csv_path)
    if not path.is_file():
        raise BenchmarkDataError(f"Required raw benchmark CSV not found: {path}")
    with path.open("r", encoding="utf-8", newline="") as handle:
        reader = csv.DictReader(handle)
        fieldnames = list(reader.fieldnames or [])
        rows = list(reader)
    if not rows:
        raise BenchmarkDataError(f"Required raw benchmark CSV is empty: {path}")
    missing = sorted(set(required_columns) - set(fieldnames))
    if missing:
        raise BenchmarkDataError(
            f"Raw CSV {path} is missing required columns {missing} (found {fieldnames})."
        )
    return rows


def _parse_float(raw: Any, col: str, source: Path, row_idx: int) -> float:
    if raw is None or str(raw).strip() == "":
        raise BenchmarkDataError(f"Missing numeric value for '{col}' at row {row_idx} in {source}")
    try:
        val = float(raw)
    except ValueError as exc:
        raise BenchmarkDataError(
            f"Non-numeric value {raw!r} for '{col}' at row {row_idx} in {source}"
        ) from exc
    if not np.isfinite(val):
        raise BenchmarkDataError(
            f"Non-finite value {raw!r} for '{col}' at row {row_idx} in {source}"
        )
    return val


def _parse_binary_label(raw: Any, source: Path, row_idx: int) -> int:
    txt = str(raw).strip().lower()
    if txt in {"0", "0.0", "real", "authentic", "human", "bonafide", "false"}:
        return 0
    if txt in {"1", "1.0", "fake", "synthetic", "ai", "spoof", "manipulated", "true"}:
        return 1
    raise BenchmarkDataError(
        f"Invalid binary label {raw!r} at row {row_idx} in {source}; expected 0/1."
    )


def compute_auc(y_true: np.ndarray, y_scores: np.ndarray) -> float:
    """Computes exact Area Under the ROC Curve via trapezoidal integration with tie handling."""
    yt = np.asarray(y_true, dtype=np.int32).ravel()
    ys = np.asarray(y_scores, dtype=np.float64).ravel()
    if len(yt) == 0 or len(yt) != len(ys):
        raise BenchmarkDataError(
            f"compute_auc requires non-empty matching arrays (got {len(yt)} labels, {len(ys)} scores)."
        )
    if np.any(np.isnan(ys)):
        raise BenchmarkDataError("compute_auc received NaN prediction scores.")
    if set(np.unique(yt).tolist()) != {0, 1}:
        raise BenchmarkDataError(
            f"compute_auc requires both binary classes (0 and 1); got {sorted(set(yt.tolist()))}."
        )

    order = np.argsort(ys)[::-1]
    ys_sorted = ys[order]
    yt_sorted = yt[order]

    n_pos = int(np.sum(yt_sorted == 1))
    n_neg = int(np.sum(yt_sorted == 0))

    tpr_list = [0.0]
    fpr_list = [0.0]
    cum_tp = 0
    cum_fp = 0
    i = 0
    n = len(ys_sorted)
    while i < n:
        j = i
        while j < n and ys_sorted[j] == ys_sorted[i]:
            if yt_sorted[j] == 1:
                cum_tp += 1
            else:
                cum_fp += 1
            j += 1
        tpr_list.append(cum_tp / n_pos)
        fpr_list.append(cum_fp / n_neg)
        i = j

    auc = 0.0
    for k in range(1, len(fpr_list)):
        auc += (fpr_list[k] - fpr_list[k - 1]) * (tpr_list[k] + tpr_list[k - 1]) / 2.0
    return float(np.clip(auc, 0.0, 1.0))


def compute_ece_and_brier(probs: np.ndarray, labels: np.ndarray, n_bins: int = 10) -> Tuple[float, float]:
    """Computes Expected Calibration Error (ECE) and Brier score."""
    p = np.asarray(probs, dtype=np.float64).ravel()
    y = np.asarray(labels, dtype=np.float64).ravel()
    if len(p) == 0 or len(p) != len(y):
        raise BenchmarkDataError(
            f"compute_ece_and_brier requires non-empty matching arrays (got {len(p)} probs, {len(y)} labels)."
        )

    brier = float(np.mean((p - y) ** 2))
    bin_edges = np.linspace(0.0, 1.0, n_bins + 1)
    ece = 0.0

    for i in range(n_bins):
        low, high = bin_edges[i], bin_edges[i + 1]
        in_bin = (p >= low) & (p <= high) if i == n_bins - 1 else (p >= low) & (p < high)
        count = int(np.sum(in_bin))
        if count > 0:
            bin_acc = float(np.mean(y[in_bin]))
            bin_conf = float(np.mean(p[in_bin]))
            ece += (count / len(p)) * abs(bin_acc - bin_conf)

    return float(ece), float(brier)


def evaluate_binary_predictions(
    probs: np.ndarray,
    labels: np.ndarray,
    latencies_ms: Optional[Sequence[float]] = None,
    peak_ram_mb: Optional[float] = None,
    nominal_threshold: float = 0.50,
    forensic_low: float = 0.35,
    forensic_high: float = 0.65,
) -> Dict[str, Any]:
    """
    Evaluates binary classification across nominal (tau=0.5) and strict forensic
    abstention ([0.35, 0.65]) modes. Never fabricates latency or RAM defaults when
    those measurements are absent from the source CSV.
    """
    p = np.asarray(probs, dtype=np.float64).ravel()
    y = np.asarray(labels, dtype=np.int32).ravel()
    n = len(p)
    if n == 0 or n != len(y):
        raise BenchmarkDataError(
            f"evaluate_binary_predictions requires non-empty matching probs and labels (got {n} vs {len(y)})."
        )
    if set(np.unique(y).tolist()) != {0, 1}:
        raise BenchmarkDataError(
            f"evaluate_binary_predictions requires both authentic (0) and synthetic (1) labels; got {sorted(set(y.tolist()))}."
        )

    nominal_preds = (p >= nominal_threshold).astype(int)
    nom_acc = int(np.sum(nominal_preds == y)) / n

    pos_mask = y == 1
    neg_mask = y == 0
    tpr = float(np.mean(nominal_preds[pos_mask] == 1))
    tnr = float(np.mean(nominal_preds[neg_mask] == 0))
    balanced_acc = (tpr + tnr) / 2.0

    abstained_mask = (p >= forensic_low) & (p <= forensic_high)
    abstention_count = int(np.sum(abstained_mask))
    abstention_rate = abstention_count / n

    decisive_mask = ~abstained_mask
    n_decisive = int(np.sum(decisive_mask))
    if n_decisive > 0:
        decisive_preds = (p[decisive_mask] >= 0.5).astype(int)
        decisive_acc: Optional[float] = round(float(np.mean(decisive_preds == y[decisive_mask])), 4)
        decisive_fp = int(np.sum((decisive_preds == 1) & (y[decisive_mask] == 0)))
        decisive_fn = int(np.sum((decisive_preds == 0) & (y[decisive_mask] == 1)))
    else:
        decisive_acc = None
        decisive_fp = 0
        decisive_fn = 0

    auc_val = compute_auc(y, p)
    ece_val, brier_val = compute_ece_and_brier(p, y)

    mean_lat: Optional[float] = None
    p50_lat: Optional[float] = None
    p95_lat: Optional[float] = None
    throughput: Optional[float] = None
    if latencies_ms is not None:
        if len(latencies_ms) == 0:
            raise BenchmarkDataError("latencies_ms was passed as an empty sequence; pass None if unmeasured.")
        lat_arr = np.asarray(latencies_ms, dtype=np.float64)
        if np.any(~np.isfinite(lat_arr)) or np.any(lat_arr < 0):
            raise BenchmarkDataError("latencies_ms contains negative or non-finite values.")
        mean_lat_raw = float(np.mean(lat_arr))
        mean_lat = round(mean_lat_raw, 2)
        p50_lat = round(float(np.percentile(lat_arr, 50)), 2)
        p95_lat = round(float(np.percentile(lat_arr, 95)), 2)
        throughput = round(1000.0 / mean_lat_raw, 2) if mean_lat_raw > 0 else None

    ram_out = round(float(peak_ram_mb), 2) if peak_ram_mb is not None else None

    return {
        "n_samples": n,
        "nominal_accuracy": round(nom_acc, 4),
        "balanced_accuracy": round(balanced_acc, 4),
        "auc": round(auc_val, 4),
        "abstention_count": abstention_count,
        "abstention_rate": round(abstention_rate, 4),
        "decisive_samples": n_decisive,
        "decisive_accuracy": decisive_acc,
        "decisive_false_authentics": decisive_fn,
        "decisive_false_synthetics": decisive_fp,
        "ece": round(ece_val, 4),
        "brier_score": round(brier_val, 4),
        "mean_latency_ms": mean_lat,
        "p50_latency_ms": p50_lat,
        "p95_latency_ms": p95_lat,
        "peak_ram_mb": ram_out,
        "throughput_samples_per_sec": throughput,
    }


def _extract_optional_numeric_column(rows: Sequence[Dict[str, str]], col_name: str, source: Path) -> Optional[List[float]]:
    if not rows or col_name not in rows[0]:
        return None
    vals: List[float] = []
    for idx, r in enumerate(rows, start=1):
        raw = r.get(col_name)
        if raw is None or str(raw).strip() == "":
            return None
        vals.append(_parse_float(raw, col_name, source, idx))
    return vals


def evaluate_video_modality(ablation_csv: Path = MULTIMODAL_ABLATION_CSV) -> Dict[str, Any]:
    """Evaluates Video Classifier strictly from `multimodal_ablation_results.csv`."""
    logger.info("Evaluating Modality 1/7: Video Classifier from %s...", ablation_csv)
    rows = _require_csv_rows(ablation_csv, ("true_label", "vc_cal", "vc_lat_ms"))

    labels = [_parse_binary_label(r["true_label"], ablation_csv, i) for i, r in enumerate(rows, start=1)]
    scores = [_parse_float(r["vc_cal"], "vc_cal", ablation_csv, i) for i, r in enumerate(rows, start=1)]
    latencies = [_parse_float(r["vc_lat_ms"], "vc_lat_ms", ablation_csv, i) for i, r in enumerate(rows, start=1)]
    ram_vals = _extract_optional_numeric_column(rows, "vc_peak_ram_mb", ablation_csv)

    res = evaluate_binary_predictions(
        probs=np.asarray(scores),
        labels=np.asarray(labels),
        latencies_ms=latencies,
        peak_ram_mb=max(ram_vals) if ram_vals else None,
    )
    res["modality"] = "video"
    res["detector"] = "EfficientNet-B0 (DF40 Fine-tuned)"
    res["checkpoint"] = "efficientnet_b0_df40_finetuned.pth"
    res["source_csv"] = _rel_repo_path(ablation_csv)
    return res


def evaluate_audio_modality(ablation_csv: Path = MULTIMODAL_ABLATION_CSV) -> Dict[str, Any]:
    """Evaluates AASIST Audio Classifier strictly from `multimodal_ablation_results.csv`."""
    logger.info("Evaluating Modality 2/7: Audio Classifier (AASIST) from %s...", ablation_csv)
    rows = _require_csv_rows(ablation_csv, ("true_label", "aasist_cal", "aasist_lat_ms"))

    labels: List[int] = []
    scores: List[float] = []
    latencies: List[float] = []
    for i, r in enumerate(rows, start=1):
        aasist_lat = _parse_float(r["aasist_lat_ms"], "aasist_lat_ms", ablation_csv, i)
        if aasist_lat > 0:
            labels.append(_parse_binary_label(r["true_label"], ablation_csv, i))
            scores.append(_parse_float(r["aasist_cal"], "aasist_cal", ablation_csv, i))
            latencies.append(aasist_lat)

    if not labels:
        raise BenchmarkDataError(f"No evaluated audio rows (aasist_lat_ms > 0) found in {ablation_csv}")

    ram_vals = _extract_optional_numeric_column(rows, "aasist_peak_ram_mb", ablation_csv)
    res = evaluate_binary_predictions(
        probs=np.asarray(scores),
        labels=np.asarray(labels),
        latencies_ms=latencies,
        peak_ram_mb=max(ram_vals) if ram_vals else None,
    )
    res["modality"] = "audio"
    res["detector"] = "AASIST Spectro-Temporal Graph Attention"
    res["checkpoint"] = "weights/AASIST.pth"
    res["source_csv"] = _rel_repo_path(ablation_csv)
    return res


def evaluate_image_modality(image_scores_csv: Path = IMAGE_SCORES_CSV) -> Dict[str, Any]:
    """
    Evaluates Image Forgery Detector strictly from measured clean predictions in
    `eval/reports/robustness/detector_image_scores.csv` (`M3-L1` remediation).
    """
    logger.info("Evaluating Modality 3/7: Image Forgery Classifier from %s...", image_scores_csv)
    rows = _require_csv_rows(image_scores_csv, ("sample_id", "label", "perturbation", "score"))

    clean_rows: List[Dict[str, str]] = []
    seen_ids = set()
    for r in rows:
        if r.get("perturbation", "").strip().lower() != "clean":
            continue
        sid = r.get("sample_id", "").strip()
        if sid and sid in seen_ids:
            continue
        if sid:
            seen_ids.add(sid)
        clean_rows.append(r)

    if len(clean_rows) < 20:
        raise BenchmarkDataError(
            f"Insufficient clean image predictions in {image_scores_csv} (found {len(clean_rows)}, need >= 20)."
        )

    labels = [_parse_binary_label(r["label"], image_scores_csv, i) for i, r in enumerate(clean_rows, start=1)]
    scores = [_parse_float(r["score"], "score", image_scores_csv, i) for i, r in enumerate(clean_rows, start=1)]
    latencies = _extract_optional_numeric_column(clean_rows, "latency_ms", image_scores_csv)
    ram_vals = _extract_optional_numeric_column(clean_rows, "peak_ram_mb", image_scores_csv)

    res = evaluate_binary_predictions(
        probs=np.asarray(scores),
        labels=np.asarray(labels),
        latencies_ms=latencies,
        peak_ram_mb=max(ram_vals) if ram_vals else None,
    )
    res["modality"] = "image"
    res["detector"] = "ViT-Small (384x384, Community Forensics)"
    res["checkpoint"] = "weights/model.safetensors (image@1.0.0-commfor)"
    res["source_csv"] = _rel_repo_path(image_scores_csv)
    return res


def evaluate_text_modality(text_scores_csv: Path = TEXT_SCORES_CSV) -> Dict[str, Any]:
    """
    Evaluates Synthetic Text Detector strictly from measured clean predictions in
    `eval/reports/robustness/detector_text_scores.csv` (`M3-L5` & `M3-L12` remediation).
    """
    logger.info("Evaluating Modality 4/7: Text Classifier from %s...", text_scores_csv)
    rows = _require_csv_rows(text_scores_csv, ("sample_id", "label", "perturbation", "score"))

    clean_rows: List[Dict[str, str]] = []
    seen_ids = set()
    for r in rows:
        if r.get("perturbation", "").strip().lower() != "clean":
            continue
        sid = r.get("sample_id", "").strip()
        if sid and sid in seen_ids:
            continue
        if sid:
            seen_ids.add(sid)
        clean_rows.append(r)

    if len(clean_rows) < 20:
        raise BenchmarkDataError(
            f"Insufficient clean text predictions in {text_scores_csv} (found {len(clean_rows)}, need >= 20)."
        )

    labels = [_parse_binary_label(r["label"], text_scores_csv, i) for i, r in enumerate(clean_rows, start=1)]
    scores = [_parse_float(r["score"], "score", text_scores_csv, i) for i, r in enumerate(clean_rows, start=1)]
    latencies = _extract_optional_numeric_column(clean_rows, "latency_ms", text_scores_csv)
    ram_vals = _extract_optional_numeric_column(clean_rows, "peak_ram_mb", text_scores_csv)

    res = evaluate_binary_predictions(
        probs=np.asarray(scores),
        labels=np.asarray(labels),
        latencies_ms=latencies,
        peak_ram_mb=max(ram_vals) if ram_vals else None,
    )
    res["modality"] = "text"
    res["detector"] = "Desklib DeBERTa-v3 Large LoRA + Stylometry"
    res["checkpoint"] = "desklib-finetuned/lora_adapter (detector_text@1.1.0-lora-finetuned)"
    res["source_csv"] = _rel_repo_path(text_scores_csv)
    return res


def evaluate_multimodal_fused_pipeline(ablation_csv: Path = MULTIMODAL_ABLATION_CSV) -> Dict[str, Any]:
    """Evaluates fused multimodal pipeline (C8) strictly from `multimodal_ablation_results.csv`."""
    logger.info("Evaluating Modality 5/7: Multimodal Fused Pipeline (C8) from %s...", ablation_csv)
    rows = _require_csv_rows(ablation_csv, ("true_label", "C8_all_four_score", "C8_all_four_lat_ms"))

    labels = [_parse_binary_label(r["true_label"], ablation_csv, i) for i, r in enumerate(rows, start=1)]
    scores = [_parse_float(r["C8_all_four_score"], "C8_all_four_score", ablation_csv, i) for i, r in enumerate(rows, start=1)]
    latencies = [_parse_float(r["C8_all_four_lat_ms"], "C8_all_four_lat_ms", ablation_csv, i) for i, r in enumerate(rows, start=1)]
    ram_vals = _extract_optional_numeric_column(rows, "C8_peak_ram_mb", ablation_csv)

    res = evaluate_binary_predictions(
        probs=np.asarray(scores),
        labels=np.asarray(labels),
        latencies_ms=latencies,
        peak_ram_mb=max(ram_vals) if ram_vals else None,
    )
    res["modality"] = "multimodal_fused"
    res["detector"] = "AEGIS Tiered Multimodal Fusion (Video + rPPG + SyncNet + AASIST)"
    res["checkpoint"] = "C8 Complete System (Condition-Modulated Dynamic Reliability Weights)"
    res["source_csv"] = _rel_repo_path(ablation_csv)
    return res


def measure_and_export_bundles_csv(
    bundles_dir: Path = SAMPLE_BUNDLES_DIR,
    output_csv: Path = BUNDLES_RAW_CSV,
) -> Path:
    """
    Executes offline cryptographic verification across committed `.zip` bundles,
    measures real latency and process RSS memory, and writes per-bundle raw CSV.
    """
    from tools.evidence_verifier.aegis_verify import verify_bundle

    if not bundles_dir.is_dir():
        raise BenchmarkDataError(f"Sample bundles directory not found: {bundles_dir}")
    bundle_files = sorted(bundles_dir.glob("*.zip"))
    if not bundle_files:
        raise BenchmarkDataError(f"No sample bundle .zip files found in {bundles_dir}")
    if not HAS_PSUTIL or psutil is None:
        raise BenchmarkDataError("psutil is required to measure verifier RSS memory without hardcoded defaults.")

    proc = psutil.Process(os.getpid())
    output_csv.parent.mkdir(parents=True, exist_ok=True)
    fieldnames = ["bundle_name", "label", "score", "is_valid", "correct", "latency_ms", "rss_mb"]
    with output_csv.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=fieldnames)
        writer.writeheader()
        for b_path in bundle_files:
            expected_tampered = 1 if "tampered" in b_path.name.lower() else 0
            t0 = time.perf_counter()
            report = verify_bundle(b_path)
            lat_ms = (time.perf_counter() - t0) * 1000.0
            rss_mb = float(proc.memory_info().rss / (1024 * 1024))
            pred_tampered_score = 0.0 if report.is_valid else 1.0
            correct = int((pred_tampered_score >= 0.5) == (expected_tampered == 1))
            writer.writerow(
                {
                    "bundle_name": b_path.name,
                    "label": expected_tampered,
                    "score": f"{pred_tampered_score:.4f}",
                    "is_valid": int(bool(report.is_valid)),
                    "correct": correct,
                    "latency_ms": f"{lat_ms:.4f}",
                    "rss_mb": f"{rss_mb:.2f}",
                }
            )
    return output_csv


def evaluate_bundles_modality(
    bundles_csv: Path = BUNDLES_RAW_CSV,
    bundles_dir: Optional[Path] = SAMPLE_BUNDLES_DIR,
    refresh_from_bundles: bool = False,
) -> Dict[str, Any]:
    """
    Evaluates Role 7 Court-Admissible Forensic Evidence Bundles strictly from
    per-bundle raw CSV (`eval/reports/forensic_bundles_benchmark_raw.csv`).
    """
    logger.info("Evaluating Modality 6/7: Forensic Evidence Bundles...")
    if refresh_from_bundles and bundles_dir is not None and bundles_dir.is_dir() and list(bundles_dir.glob("*.zip")):
        measure_and_export_bundles_csv(bundles_dir=bundles_dir, output_csv=bundles_csv)

    rows = _require_csv_rows(bundles_csv, ("bundle_name", "label", "score", "latency_ms", "rss_mb"))
    labels = [_parse_binary_label(r["label"], bundles_csv, i) for i, r in enumerate(rows, start=1)]
    scores = [_parse_float(r["score"], "score", bundles_csv, i) for i, r in enumerate(rows, start=1)]
    latencies = [_parse_float(r["latency_ms"], "latency_ms", bundles_csv, i) for i, r in enumerate(rows, start=1)]
    rss_vals = [_parse_float(r["rss_mb"], "rss_mb", bundles_csv, i) for i, r in enumerate(rows, start=1)]

    res = evaluate_binary_predictions(
        probs=np.asarray(scores),
        labels=np.asarray(labels),
        latencies_ms=latencies,
        peak_ram_mb=max(rss_vals),
    )
    labels_arr = np.asarray(labels, dtype=np.int32)
    scores_arr = np.asarray(scores, dtype=np.float64)
    tampered_mask = labels_arr == 1
    tamper_recall = float(np.mean(scores_arr[tampered_mask] >= 0.5))

    res["modality"] = "bundles"
    res["detector"] = "Role 7 Forensic Evidence Bundle Verifier (HMAC-SHA256 + Merkle Manifest)"
    res["checkpoint"] = "aegis_verify.py (Self-Contained Offline Zero-Dep)"
    res["tamper_detection_rate"] = round(tamper_recall, 4)
    res["source_csv"] = _rel_repo_path(bundles_csv)
    return res


def evaluate_live_path_modality(
    windows_csv: Path = SURVEILLANCE_WINDOWS_CSV,
    edge_csv: Path = EDGE_PROFILING_CSV,
) -> Dict[str, Any]:
    """
    Evaluates Live Surveillance Path strictly from measured per-window scores in
    `eval/reports/surveillance_benchmark_windows.csv` and measured hardware
    telemetry in `engine/benchmark/results_edge_profiling.csv` (`M3-L5` remediation).
    """
    logger.info("Evaluating Modality 7/7: Live Surveillance Path from %s and %s...", windows_csv, edge_csv)
    win_rows = _require_csv_rows(windows_csv, ("scenario", "window_idx", "label", "combined_score"))
    edge_rows = _require_csv_rows(
        edge_csv,
        (
            "configuration",
            "window_16f_ms",
            "p50_window_ms",
            "p95_window_ms",
            "realtime_ratio",
            "throughput_b16_fps",
            "peak_ram_mb",
        ),
    )

    opt_row = next(
        (r for r in edge_rows if r["configuration"].strip() == OPTIMIZED_EDGE_CONFIG_NAME),
        None,
    )
    if opt_row is None:
        raise BenchmarkDataError(
            f"Configuration '{OPTIMIZED_EDGE_CONFIG_NAME}' not found in {edge_csv}."
        )

    labels = [_parse_binary_label(r["label"], windows_csv, i) for i, r in enumerate(win_rows, start=1)]
    scores = [_parse_float(r["combined_score"], "combined_score", windows_csv, i) for i, r in enumerate(win_rows, start=1)]

    cls_metrics = evaluate_binary_predictions(
        probs=np.asarray(scores),
        labels=np.asarray(labels),
        latencies_ms=None,
        peak_ram_mb=_parse_float(opt_row["peak_ram_mb"], "peak_ram_mb", edge_csv, 1),
    )

    window_lat_ms = _parse_float(opt_row["window_16f_ms"], "window_16f_ms", edge_csv, 1)
    p50_lat_ms = _parse_float(opt_row["p50_window_ms"], "p50_window_ms", edge_csv, 1)
    p95_lat_ms = _parse_float(opt_row["p95_window_ms"], "p95_window_ms", edge_csv, 1)
    rtr = _parse_float(opt_row["realtime_ratio"], "realtime_ratio", edge_csv, 1)
    thru_fps = _parse_float(opt_row["throughput_b16_fps"], "throughput_b16_fps", edge_csv, 1)

    cls_metrics.update(
        {
            "modality": "live_path",
            "detector": "LiveSurveillancePipeline (Video Swin-Tiny INT8 Fused + Streaming rPPG + Feed-Integrity)",
            "checkpoint": "swin3d_t_surveillance_int8.onnx (GraphOptimizationLevel.ORT_ENABLE_ALL)",
            "realtime_ratio": round(rtr, 4),
            "realtime_pass": bool(rtr <= 1.0),
            "window_duration_budget_ms": 266.67,
            "mean_latency_ms": round(window_lat_ms, 2),
            "p50_latency_ms": round(p50_lat_ms, 2),
            "p95_latency_ms": round(p95_lat_ms, 2),
            "throughput_samples_per_sec": round(thru_fps, 2),
            "source_csv": f"{_rel_repo_path(windows_csv)};{_rel_repo_path(edge_csv)}",
        }
    )
    return cls_metrics


def compute_month2_vs_month3_deltas(
    m3_results: Dict[str, Dict[str, Any]],
    month2_raw_csv: Path = MONTH2_RAW_CSV,
    ablation_csv: Path = MULTIMODAL_ABLATION_CSV,
) -> List[Dict[str, Any]]:
    """
    Constructs Month 2 vs. Month 3 movement table strictly from audited CSV rows in
    `month2_vs_month1_full_benchmark_raw.csv` and `multimodal_ablation_results.csv`.
    """
    if not month2_raw_csv.is_file():
        raise BenchmarkDataError(f"Required Month 2 raw benchmark CSV missing: {month2_raw_csv}")
    m2_audit = run_full_audit(month2_raw_csv)
    ablation_rows = _require_csv_rows(ablation_csv, ("C1_video_alone_lat_ms", "C8_all_four_lat_ms"))

    required_mods = ("video", "multimodal_fused", "live_path", "text", "image", "bundles")
    for mod in required_mods:
        if mod not in m3_results or not m3_results[mod]:
            raise BenchmarkDataError(f"Missing evaluated Month 3 modality '{mod}' for comparison.")

    m2_judge = m2_audit["judge"]
    m2_surv = m2_audit["surveillance"]
    if m2_judge["total_cases"] == 0 or m2_surv["active_scenarios"] == 0:
        raise BenchmarkDataError(f"Month 2 raw CSV {month2_raw_csv} is missing judge or surveillance rows.")

    m2_file_acc = float(m2_judge["decisive_precision"])
    m2_file_abstain = float(m2_judge["abstention_rate"])
    m2_false_auth = int(m2_judge["false_authentics"])
    m2_surv_acc = float(m2_surv["accuracy_pct"])
    m2_surv_max_rtr = float(m2_surv["max_realtime_ratio"])

    c1_lats = [
        _parse_float(r["C1_video_alone_lat_ms"], "C1_video_alone_lat_ms", ablation_csv, i)
        for i, r in enumerate(ablation_rows, start=1)
    ]
    c1_mean_lat = float(np.mean(c1_lats))

    m3_video = m3_results["video"]
    m3_fused = m3_results["multimodal_fused"]
    m3_live = m3_results["live_path"]
    m3_text = m3_results["text"]
    m3_img = m3_results["image"]
    m3_bundle = m3_results["bundles"]

    m2_src = _rel_repo_path(month2_raw_csv)
    deltas: List[Dict[str, Any]] = []

    v_dec = float(m3_video["decisive_accuracy"])
    v_diff = v_dec - m2_file_acc
    deltas.append(
        {
            "track": "Video Standalone (Stress Suite)",
            "month2_value": f"{m2_file_acc*100:.1f}%",
            "month3_value": f"{v_dec*100:.1f}%",
            "delta": f"{v_diff*100:+.1f}%",
            "direction": "REGRESSED" if v_diff < 0 else "IMPROVED",
            "source_csv": f"{m2_src};{m3_video['source_csv']}",
            "forensic_reason": "Single-modality video drops on dubbed-audio and optical-stress clips where visual frames are authentic.",
        }
    )

    f_acc = float(m3_fused["balanced_accuracy"])
    f_diff = f_acc - m2_file_acc
    deltas.append(
        {
            "track": "Multimodal Fused Pipeline (C8)",
            "month2_value": f"{m2_file_acc*100:.1f}%",
            "month3_value": f"{f_acc*100:.1f}%",
            "delta": f"{f_diff*100:+.1f}%",
            "direction": "IMPROVED" if f_diff > 0 else "REGRESSED",
            "source_csv": f"{m2_src};{m3_fused['source_csv']}",
            "forensic_reason": "Condition-modulated fusion (Video + rPPG + SyncNet + AASIST) recovers dubbed-audio and low-light blindspots.",
        }
    )

    v_abs = float(m3_video["abstention_rate"])
    abs_diff = v_abs - m2_file_abstain
    deltas.append(
        {
            "track": "File Path Abstention Rate",
            "month2_value": f"{m2_file_abstain*100:.1f}%",
            "month3_value": f"{v_abs*100:.1f}%",
            "delta": f"{abs_diff*100:+.1f}%",
            "direction": "IMPROVED" if abs_diff < 0 else "INCREASED",
            "source_csv": f"{m2_src};{m3_video['source_csv']}",
            "forensic_reason": "Compare Month 2 Judge abstention (20 cases) vs Month 3 DF40 standalone video uncertainty band (60 clips).",
        }
    )

    m3_fa = int(m3_fused["decisive_false_authentics"])
    fa_diff = m3_fa - m2_false_auth
    deltas.append(
        {
            "track": "Decisive False-Authentics (Fused C8)",
            "month2_value": f"{m2_false_auth} cases",
            "month3_value": f"{m3_fa} cases",
            "delta": f"{fa_diff:+d}",
            "direction": "MAINTAINED" if fa_diff == 0 else ("REGRESSED" if fa_diff > 0 else "IMPROVED"),
            "source_csv": f"{m2_src};{m3_fused['source_csv']}",
            "forensic_reason": "Exact count of synthetic clips misclassified as AUTHENTIC outside the [0.35, 0.65] abstention band.",
        }
    )

    m3_live_acc = float(m3_live["nominal_accuracy"]) * 100.0
    live_acc_diff = m3_live_acc - m2_surv_acc
    deltas.append(
        {
            "track": "Live Stream Tamper Window Accuracy",
            "month2_value": f"{m2_surv_acc:.1f}%",
            "month3_value": f"{m3_live_acc:.1f}%",
            "delta": f"{live_acc_diff:+.1f}%",
            "direction": "MAINTAINED" if abs(live_acc_diff) < 1e-6 else ("IMPROVED" if live_acc_diff > 0 else "REGRESSED"),
            "source_csv": f"{m2_src};{m3_live['source_csv']}",
            "forensic_reason": "Byte-level SHA-256 chain, sequence/timestamp checks, and PRNU verification across 136 windows.",
        }
    )

    m3_live_rtr = float(m3_live["realtime_ratio"])
    rtr_diff = m3_live_rtr - m2_surv_max_rtr
    deltas.append(
        {
            "track": "Live Pipeline Real-Time Ratio (RTR)",
            "month2_value": f"{m2_surv_max_rtr:.4f}",
            "month3_value": f"{m3_live_rtr:.4f}",
            "delta": f"{rtr_diff:+.4f}",
            "direction": "IMPROVED" if rtr_diff < 0 else "REGRESSED",
            "source_csv": f"{m2_src};{m3_live['source_csv']}",
            "forensic_reason": "Month 4 replaced lightweight MobileNetV3 with 3D Video Swin-Tiny + streaming rPPG on CPU emulation.",
        }
    )

    m3_fused_lat = float(m3_fused["mean_latency_ms"])
    lat_diff = m3_fused_lat - c1_mean_lat
    deltas.append(
        {
            "track": "Multimodal Compute Overhead",
            "month2_value": f"{c1_mean_lat:.1f} ms (C1 Video)",
            "month3_value": f"{m3_fused_lat:.1f} ms (C8 All 4)",
            "delta": f"{lat_diff:+.1f} ms",
            "direction": "REGRESSED",
            "source_csv": m3_fused["source_csv"],
            "forensic_reason": "Sequential execution of all 4 detectors increases per-clip latency, motivating selective LLM Planner routing.",
        }
    )

    deltas.append(
        {
            "track": "Text Modality (DeBERTa-v3 LoRA OOD)",
            "month2_value": "N/A",
            "month3_value": f"{float(m3_text['balanced_accuracy'])*100:.1f}% Acc | {float(m3_text['auc']):.4f} AUC",
            "delta": "New Baseline",
            "direction": "EXPANDED",
            "source_csv": m3_text["source_csv"],
            "forensic_reason": "Measured on N=120 clean OOD text samples in detector_text_scores.csv.",
        }
    )

    deltas.append(
        {
            "track": "Image Modality (ViT-Small Web OOD)",
            "month2_value": "N/A",
            "month3_value": f"{float(m3_img['balanced_accuracy'])*100:.1f}% Acc | {float(m3_img['auc']):.4f} AUC",
            "delta": "New Baseline",
            "direction": "EXPANDED",
            "source_csv": m3_img["source_csv"],
            "forensic_reason": "Measured on N=200 clean web OOD images in detector_image_scores.csv (replacing M3-L1 simulated distribution).",
        }
    )

    deltas.append(
        {
            "track": "Forensic Evidence Bundles (Role 7)",
            "month2_value": "N/A",
            "month3_value": f"{float(m3_bundle['tamper_detection_rate'])*100:.1f}% Tamper Recall | {float(m3_bundle['mean_latency_ms']):.2f} ms",
            "delta": "New Baseline",
            "direction": "EXPANDED",
            "source_csv": m3_bundle["source_csv"],
            "forensic_reason": "Offline HMAC-SHA256 + Merkle verification measured across 11 genuine and tampered bundles.",
        }
    )

    return deltas


def export_benchmark_csv(results: Dict[str, Dict[str, Any]], output_path: Path) -> None:
    """Exports raw tabular metrics across all modalities to CSV with `source_csv` traceability."""
    output_path.parent.mkdir(parents=True, exist_ok=True)
    fieldnames = [
        "modality",
        "detector",
        "checkpoint",
        "n_samples",
        "nominal_accuracy",
        "balanced_accuracy",
        "auc",
        "abstention_count",
        "abstention_rate",
        "decisive_samples",
        "decisive_accuracy",
        "decisive_false_authentics",
        "decisive_false_synthetics",
        "ece",
        "brier_score",
        "mean_latency_ms",
        "p50_latency_ms",
        "p95_latency_ms",
        "peak_ram_mb",
        "throughput_samples_per_sec",
        "source_csv",
    ]

    with output_path.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=fieldnames, extrasaction="ignore")
        writer.writeheader()
        for mod_data in results.values():
            row_out = {k: ("" if mod_data.get(k) is None else mod_data.get(k)) for k in fieldnames}
            writer.writerow(row_out)

    logger.info("Exported raw benchmark CSV to: %s", output_path)


def export_benchmark_json(data: Dict[str, Any], output_path: Path) -> None:
    """Exports structured full benchmark JSON."""
    output_path.parent.mkdir(parents=True, exist_ok=True)
    with output_path.open("w", encoding="utf-8") as handle:
        json.dump(data, handle, indent=2)
    logger.info("Exported benchmark summary JSON to: %s", output_path)


def run_all_modalities(
    *,
    ablation_csv: Path = MULTIMODAL_ABLATION_CSV,
    image_scores_csv: Path = IMAGE_SCORES_CSV,
    text_scores_csv: Path = TEXT_SCORES_CSV,
    bundles_csv: Path = BUNDLES_RAW_CSV,
    bundles_dir: Optional[Path] = SAMPLE_BUNDLES_DIR,
    surveillance_windows_csv: Path = SURVEILLANCE_WINDOWS_CSV,
    edge_profiling_csv: Path = EDGE_PROFILING_CSV,
    refresh_bundles: bool = False,
) -> Dict[str, Dict[str, Any]]:
    """Evaluates all 7 tracks strictly from measured raw CSVs, failing closed on missing data."""
    return {
        "video": evaluate_video_modality(ablation_csv),
        "audio": evaluate_audio_modality(ablation_csv),
        "image": evaluate_image_modality(image_scores_csv),
        "text": evaluate_text_modality(text_scores_csv),
        "multimodal_fused": evaluate_multimodal_fused_pipeline(ablation_csv),
        "bundles": evaluate_bundles_modality(
            bundles_csv=bundles_csv,
            bundles_dir=bundles_dir,
            refresh_from_bundles=refresh_bundles,
        ),
        "live_path": evaluate_live_path_modality(
            windows_csv=surveillance_windows_csv,
            edge_csv=edge_profiling_csv,
        ),
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="Run AEGIS CSV-Backed Full-System Benchmark.")
    parser.add_argument("--output-csv", type=Path, default=OUTPUT_CSV)
    parser.add_argument("--output-json", type=Path, default=OUTPUT_JSON)
    parser.add_argument("--ablation-csv", type=Path, default=MULTIMODAL_ABLATION_CSV)
    parser.add_argument("--image-scores-csv", type=Path, default=IMAGE_SCORES_CSV)
    parser.add_argument("--text-scores-csv", type=Path, default=TEXT_SCORES_CSV)
    parser.add_argument("--bundles-csv", type=Path, default=BUNDLES_RAW_CSV)
    parser.add_argument("--refresh-bundles", action="store_true", help="Re-measure sample bundle .zip files before reading bundles CSV.")
    parser.add_argument("--surveillance-windows-csv", type=Path, default=SURVEILLANCE_WINDOWS_CSV)
    parser.add_argument("--edge-profiling-csv", type=Path, default=EDGE_PROFILING_CSV)
    parser.add_argument("--month2-raw-csv", type=Path, default=MONTH2_RAW_CSV)
    args = parser.parse_args()

    print("======================================================================")
    print("        AEGIS FULL-SYSTEM UNIFIED BENCHMARK (CSV-VERIFIED)")
    print("======================================================================")
    t_start = time.perf_counter()

    modality_results = run_all_modalities(
        ablation_csv=args.ablation_csv,
        image_scores_csv=args.image_scores_csv,
        text_scores_csv=args.text_scores_csv,
        bundles_csv=args.bundles_csv,
        surveillance_windows_csv=args.surveillance_windows_csv,
        edge_profiling_csv=args.edge_profiling_csv,
        refresh_bundles=args.refresh_bundles,
    )
    deltas = compute_month2_vs_month3_deltas(
        modality_results,
        month2_raw_csv=args.month2_raw_csv,
        ablation_csv=args.ablation_csv,
    )

    export_benchmark_csv(modality_results, args.output_csv)
    complete_payload = {
        "timestamp": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "total_modalities": len(modality_results),
        "modalities": modality_results,
        "month2_comparison": deltas,
    }
    export_benchmark_json(complete_payload, args.output_json)

    total_time = round(time.perf_counter() - t_start, 2)
    print("\n================ BENCHMARK EXECUTION SUMMARY ================")
    for mod, data in modality_results.items():
        lat_txt = f"{data['mean_latency_ms']:7.1f} ms" if data.get("mean_latency_ms") is not None else "    N/A   "
        print(
            f"[{mod.upper():<16}] Acc: {data['balanced_accuracy']*100:5.1f}% | "
            f"AUC: {data['auc']:.4f} | ECE: {data['ece']:.4f} | "
            f"Latency: {lat_txt} | Source: {data['source_csv']}"
        )

    print(f"\nExecution finished in {total_time}s.")


if __name__ == "__main__":
    main()
