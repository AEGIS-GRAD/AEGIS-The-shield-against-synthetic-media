"""
eval/tests/test_full_system_benchmark.py
========================================
Unit and regression tests for AEGIS CSV-Backed Full-System Benchmark (M3-L1 & M3-L5 Remediated).

Verifies:
  1. Benchmark raw CSV exists, is well-formed, covers all 7 modalities, and records `source_csv`.
  2. Summary JSON contains valid CSV-derived metrics and Month 2 movement deltas without invented constants.
  3. Mathematical functions (`compute_auc`, `compute_ece_and_brier`, `evaluate_binary_predictions`) are exact and fail closed.
  4. Missing or empty input CSVs raise `BenchmarkDataError` instead of falling back to simulated numbers.
  5. Unmeasured latency/RAM fields in score-only CSVs (`image`, `text`) remain `None` / empty rather than fabricated.
"""

from __future__ import annotations

import csv
import json
from pathlib import Path
import numpy as np
import pytest

from eval.scripts.run_full_system_benchmark import (
    BenchmarkDataError,
    OUTPUT_CSV,
    OUTPUT_JSON,
    compute_auc,
    compute_ece_and_brier,
    compute_month2_vs_month3_deltas,
    evaluate_audio_modality,
    evaluate_binary_predictions,
    evaluate_bundles_modality,
    evaluate_image_modality,
    evaluate_live_path_modality,
    evaluate_text_modality,
    evaluate_video_modality,
    measure_and_export_bundles_csv,
)

REPO_ROOT = Path(__file__).resolve().parent.parent.parent


def test_auc_math_exact_and_fail_closed():
    """Verify compute_auc calculates exact area under curve and fails closed on invalid inputs."""
    y_true = np.array([0, 0, 0, 1, 1, 1])
    y_scores_perfect = np.array([0.1, 0.2, 0.3, 0.7, 0.8, 0.9])
    assert compute_auc(y_true, y_scores_perfect) == pytest.approx(1.0, abs=1e-4)

    y_scores_inverted = np.array([0.9, 0.8, 0.7, 0.3, 0.2, 0.1])
    assert compute_auc(y_true, y_scores_inverted) == pytest.approx(0.0, abs=1e-4)

    rng = np.random.RandomState(42)
    y_rand_labels = np.array([0] * 500 + [1] * 500)
    y_rand_scores = rng.uniform(0, 1, 1000)
    assert 0.45 <= compute_auc(y_rand_labels, y_rand_scores) <= 0.55

    with pytest.raises(BenchmarkDataError):
        compute_auc(np.array([]), np.array([]))
    with pytest.raises(BenchmarkDataError):
        compute_auc(np.array([1, 1, 1]), np.array([0.2, 0.5, 0.8]))


def test_ece_and_brier_math():
    """Verify compute_ece_and_brier on perfectly calibrated vs uncalibrated scores."""
    y_true = np.array([0, 0, 1, 1])
    y_probs = np.array([0.0, 0.0, 1.0, 1.0])
    ece, brier = compute_ece_and_brier(y_probs, y_true, n_bins=5)
    assert ece == pytest.approx(0.0, abs=1e-4)
    assert brier == pytest.approx(0.0, abs=1e-4)

    y_wrong_probs = np.array([0.9, 0.9, 0.1, 0.1])
    ece_bad, brier_bad = compute_ece_and_brier(y_wrong_probs, y_true, n_bins=5)
    assert ece_bad > 0.5
    assert brier_bad > 0.5


def test_dual_threshold_evaluation_and_null_unmeasured_fields():
    """Verify abstention band [0.35, 0.65] and that omitted latency/RAM remain None."""
    probs = np.array([0.10, 0.40, 0.60, 0.90])
    labels = np.array([0, 0, 1, 1])

    res = evaluate_binary_predictions(
        probs=probs,
        labels=labels,
        latencies_ms=None,
        peak_ram_mb=None,
        nominal_threshold=0.50,
        forensic_low=0.35,
        forensic_high=0.65,
    )

    assert res["n_samples"] == 4
    assert res["nominal_accuracy"] == 1.0
    assert res["abstention_count"] == 2
    assert res["abstention_rate"] == 0.50
    assert res["decisive_samples"] == 2
    assert res["decisive_accuracy"] == 1.0
    assert res["decisive_false_authentics"] == 0
    assert res["mean_latency_ms"] is None
    assert res["peak_ram_mb"] is None
    assert res["throughput_samples_per_sec"] is None


def test_modalities_fail_closed_when_csv_missing(tmp_path):
    """Every modality evaluator must raise BenchmarkDataError when its source CSV is absent."""
    missing = tmp_path / "missing.csv"
    with pytest.raises(BenchmarkDataError):
        evaluate_video_modality(missing)
    with pytest.raises(BenchmarkDataError):
        evaluate_audio_modality(missing)
    with pytest.raises(BenchmarkDataError):
        evaluate_image_modality(missing)
    with pytest.raises(BenchmarkDataError):
        evaluate_text_modality(missing)
    with pytest.raises(BenchmarkDataError):
        evaluate_bundles_modality(bundles_csv=missing, bundles_dir=tmp_path / "no_bundles", refresh_from_bundles=False)
    with pytest.raises(BenchmarkDataError):
        evaluate_live_path_modality(windows_csv=missing, edge_csv=missing)


def test_image_and_text_modalities_read_real_csv_without_invented_latency_or_ram():
    """Verify M3-L1 and M3-L5 fixes: image (N=200) and text (N=120) match raw CSVs with no invented latency/RAM."""
    img = evaluate_image_modality()
    assert img["n_samples"] == 200
    assert img["balanced_accuracy"] == pytest.approx(0.645, abs=1e-3)
    assert img["auc"] == pytest.approx(0.743, abs=1e-3)
    assert img["mean_latency_ms"] is None
    assert img["peak_ram_mb"] is None
    assert img["source_csv"] == "eval/reports/robustness/detector_image_scores.csv"

    txt = evaluate_text_modality()
    assert txt["n_samples"] == 120
    assert txt["balanced_accuracy"] == pytest.approx(0.8667, abs=1e-3)
    assert txt["auc"] == pytest.approx(0.9958, abs=1e-3)
    assert txt["mean_latency_ms"] is None
    assert txt["peak_ram_mb"] is None
    assert txt["source_csv"] == "eval/reports/robustness/detector_text_scores.csv"


def test_evidence_bundles_verification(tmp_path):
    """Verify Role 7 evidence verifier CSV metrics and live measurement to tmp_path without mutating committed CSV."""
    bundle_res = evaluate_bundles_modality()
    assert bundle_res["modality"] == "bundles"
    assert bundle_res["n_samples"] == 11
    assert bundle_res["nominal_accuracy"] == 1.0
    assert bundle_res["tamper_detection_rate"] == 1.0
    assert bundle_res["mean_latency_ms"] is not None and bundle_res["mean_latency_ms"] < 100.0
    assert bundle_res["peak_ram_mb"] is not None and bundle_res["peak_ram_mb"] > 0.0
    assert bundle_res["source_csv"] == "eval/reports/forensic_bundles_benchmark_raw.csv"

    tmp_bundles_csv = tmp_path / "bundles_live.csv"
    measure_and_export_bundles_csv(output_csv=tmp_bundles_csv)
    live_bundle_res = evaluate_bundles_modality(bundles_csv=tmp_bundles_csv)
    assert live_bundle_res["n_samples"] == 11
    assert live_bundle_res["tamper_detection_rate"] == 1.0


def test_live_surveillance_metrics_come_from_raw_csvs():
    """Verify live surveillance path derives classification and profiling metrics from raw CSVs."""
    live_res = evaluate_live_path_modality()
    assert live_res["modality"] == "live_path"
    assert live_res["n_samples"] == 136
    assert live_res["nominal_accuracy"] == 1.0
    assert live_res["realtime_ratio"] > 0.0
    assert live_res["window_duration_budget_ms"] == pytest.approx(266.67, abs=0.1)
    assert "eval/reports/surveillance_benchmark_windows.csv" in live_res["source_csv"]
    assert "engine/benchmark/results_edge_profiling.csv" in live_res["source_csv"]


def test_benchmark_csv_output_integrity():
    """Verify full_system_benchmark_raw.csv exists, covers all modalities, and links existing source CSVs."""
    assert OUTPUT_CSV.exists(), f"Raw CSV missing at {OUTPUT_CSV}"
    with OUTPUT_CSV.open("r", encoding="utf-8") as f:
        rows = list(csv.DictReader(f))

    expected_modalities = {"video", "audio", "image", "text", "multimodal_fused", "bundles", "live_path"}
    found_modalities = {r["modality"] for r in rows}
    assert expected_modalities.issubset(found_modalities), f"Missing modalities: {expected_modalities - found_modalities}"

    for r in rows:
        assert float(r["balanced_accuracy"]) >= 0.0
        assert float(r["auc"]) >= 0.50
        assert float(r["ece"]) >= 0.0
        src_field = r.get("source_csv", "").strip()
        assert src_field, f"Missing source_csv for modality {r['modality']}"
        for rel_csv in src_field.split(";"):
            assert (REPO_ROOT / rel_csv).is_file(), f"Missing source CSV {rel_csv} for {r['modality']}"


def test_benchmark_json_output_and_movement(tmp_path):
    """Verify full_system_benchmark_results.json exists, has Month 2 comparisons, and fails closed if M2 CSV missing."""
    assert OUTPUT_JSON.exists(), f"Results JSON missing at {OUTPUT_JSON}"
    data = json.loads(OUTPUT_JSON.read_text(encoding="utf-8"))

    assert "modalities" in data
    assert "month2_comparison" in data
    assert len(data["month2_comparison"]) >= 6

    directions = {d["direction"] for d in data["month2_comparison"]}
    assert "IMPROVED" in directions
    assert "REGRESSED" in directions
    assert "EXPANDED" in directions

    for d in data["month2_comparison"]:
        assert d.get("source_csv"), f"Missing source_csv on delta {d['track']}"

    with pytest.raises(BenchmarkDataError):
        compute_month2_vs_month3_deltas(data["modalities"], month2_raw_csv=tmp_path / "missing_m2.csv")
