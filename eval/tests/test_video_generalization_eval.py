"""
Unit and Integration Tests for Cross-Dataset Generalization Evaluation Engine (M3-L3 Remediated).
=================================================================================================
Validates:
1. Mathematical calculation of ROC-AUC and Detection Rate (TPR) at fixed 1% False Alarm Rate.
2. Fail-closed behaviour (`VideoGeneralizationDataError`) when prediction CSVs or score columns are missing.
3. Measured predictions CSV evaluation output structure, provenance (`source_csv`), and field integrity.
4. Full matrix generation across baseline and hard-negative fine-tuned checkpoints from raw CSV.
"""

from __future__ import annotations

import csv
from pathlib import Path
import numpy as np
import pytest

from eval.scripts.evaluate_video_generalization import (
    DEFAULT_PREDICTIONS_CSV,
    VideoGeneralizationDataError,
    compute_roc_auc_and_far,
    evaluate_manifest,
    export_generalization_outputs,
    format_generalization_matrix_markdown,
    run_cross_dataset_evaluation,
)

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
MANIFESTS_DIR = REPO_ROOT / "eval" / "manifests"


def test_compute_roc_auc_and_far_metrics():
    """Verify AUC and TPR@FAR calculations on separable and overlapping arrays."""
    y_true = np.array([0] * 100 + [1] * 100)
    y_scores = np.array([0.1] * 100 + [0.9] * 100)

    auc, dr_at_far, thresh = compute_roc_auc_and_far(y_true, y_scores, target_far=0.01)
    assert auc == 1.0
    assert dr_at_far == 1.0
    assert 0.1 < thresh <= 0.9

    rng = np.random.RandomState(42)
    scores_real = rng.normal(0.3, 0.1, 100)
    scores_fake = rng.normal(0.6, 0.1, 100)
    y_true_mixed = np.array([0] * 100 + [1] * 100)
    y_scores_mixed = np.clip(np.concatenate([scores_real, scores_fake]), 0.0, 1.0)

    auc_mixed, dr_mixed, thresh_mixed = compute_roc_auc_and_far(y_true_mixed, y_scores_mixed, target_far=0.01)
    assert 0.90 <= auc_mixed <= 1.0
    assert 0.0 <= dr_mixed <= 1.0
    assert 0.0 <= thresh_mixed <= 1.0


def test_compute_roc_auc_and_far_fails_closed_on_degenerate_inputs():
    """Verify degenerate empty or single-class inputs fail closed instead of returning 0.5 defaults."""
    with pytest.raises(VideoGeneralizationDataError):
        compute_roc_auc_and_far(np.array([]), np.array([]))

    with pytest.raises(VideoGeneralizationDataError):
        compute_roc_auc_and_far(np.array([1, 1, 1]), np.array([0.7, 0.8, 0.9]))


def test_evaluate_manifest_fails_closed_on_scoreless_split_manifest(tmp_path):
    """Scoreless split manifests (e.g. manifest_celeb_df_v2.csv) must fail closed without simulated scores."""
    scoreless_manifest = MANIFESTS_DIR / "manifest_celeb_df_v2.csv"
    assert scoreless_manifest.exists()

    with pytest.raises(VideoGeneralizationDataError, match="missing a measured prediction score column"):
        evaluate_manifest(scoreless_manifest)

    missing_csv = tmp_path / "does_not_exist.csv"
    with pytest.raises(VideoGeneralizationDataError, match="not found"):
        evaluate_manifest(missing_csv)


def test_evaluate_manifest_on_measured_csv(tmp_path):
    """Verify single measured CSV evaluation returns exact metrics and source_csv provenance."""
    measured_csv = tmp_path / "measured_slice.csv"
    with measured_csv.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.writer(handle)
        writer.writerow(["sample_id", "dataset", "is_seen", "label", "mean_prob"])
        for idx in range(20):
            writer.writerow([f"r_{idx}", "HeldOut-Test", "false", "0", f"{0.05 + idx * 0.005:.4f}"])
        for idx in range(20):
            writer.writerow([f"f_{idx}", "HeldOut-Test", "false", "1", f"{0.80 + idx * 0.005:.4f}"])

    res = evaluate_manifest(measured_csv, target_far=0.01)
    assert res["dataset"] == "HeldOut-Test"
    assert res["is_seen"] is False
    assert res["sample_count"] == 40
    assert res["real_count"] == 20
    assert res["fake_count"] == 20
    assert res["auc"] == 1.0
    assert res["dr_at_1pct_far"] == 1.0
    assert res["source_csv"].endswith("measured_slice.csv")


def test_run_cross_dataset_evaluation_from_committed_raw_csv(tmp_path):
    """Verify full cross-dataset evaluation reads strictly from committed video predictions CSV."""
    assert DEFAULT_PREDICTIONS_CSV.is_file()
    results = run_cross_dataset_evaluation(predictions_csv=DEFAULT_PREDICTIONS_CSV, target_far=0.01)

    assert results["source_csv"] == "eval/reports/video_hardneg_before_after_predictions.csv"
    assert "baseline_2.0.0_df40" in results["checkpoints"]
    assert "finetuned_2.1.0_hardneg" in results["checkpoints"]
    assert len(results["matrix"]) == 2

    base_evals = results["checkpoints"]["baseline_2.0.0_df40"]["evaluations"]
    ft_evals = results["checkpoints"]["finetuned_2.1.0_hardneg"]["evaluations"]

    for expected_slice in ("FFpp-DF40-Seen", "DF40-LOMO-Wav2Lip", "DF40-LOMO-UniFace", "Low-Light-Optical-OOD"):
        assert expected_slice in base_evals
        assert expected_slice in ft_evals
        assert base_evals[expected_slice]["source_csv"] == "eval/reports/video_hardneg_before_after_predictions.csv"

    assert ft_evals["DF40-LOMO-Wav2Lip"]["auc"] > base_evals["DF40-LOMO-Wav2Lip"]["auc"]
    assert ft_evals["Low-Light-Optical-OOD"]["auc"] > base_evals["Low-Light-Optical-OOD"]["auc"]

    md = format_generalization_matrix_markdown(results)
    assert "| Model Checkpoint |" in md
    assert "FFpp-DF40-Seen" in md
    assert "DF40-LOMO-Wav2Lip" in md
    assert "DF40-LOMO-UniFace" in md
    assert "Low-Light-Optical-OOD" in md

    exported = export_generalization_outputs(results, tmp_path)
    assert exported["csv"].is_file()
    assert exported["json"].is_file()
    assert exported["markdown"].is_file()
def test_unobtained_datasets_are_flagged_not_fabricated(tmp_path):
    results = run_cross_dataset_evaluation(predictions_csv=DEFAULT_PREDICTIONS_CSV, target_far=0.01)
    assert "Celeb-DF-v2" in results["unobtained_datasets"]
    assert "Wild-Deepfake" in results["unobtained_datasets"]
    assert "Deepfake-Eval-2024" in results["unobtained_datasets"]
    exported = export_generalization_outputs(results, tmp_path)
    csv_text = exported["csv"].read_text(encoding="utf-8")
    assert "UNOBTAINED" in csv_text
    assert "DF40-LOMO-Wav2Lip" in csv_text


def test_seen_vs_unseen_wav2lip_metrics_match_raw_csv():
    results = run_cross_dataset_evaluation(predictions_csv=DEFAULT_PREDICTIONS_CSV, target_far=0.01)
    ft = results["checkpoints"]["finetuned_2.1.0_hardneg"]["evaluations"]
    base = results["checkpoints"]["baseline_2.0.0_df40"]["evaluations"]
    # Frozen v2.1.0 dramatically improves wav2lip holdout DR@1%FPR over baseline v2.0.0
    assert base["DF40-LOMO-Wav2Lip"]["dr_at_1pct_far"] < 0.20
    assert ft["DF40-LOMO-Wav2Lip"]["dr_at_1pct_far"] >= 0.95
    assert ft["FFpp-DF40-Seen"]["is_seen"] is True
    assert ft["DF40-LOMO-Wav2Lip"]["is_seen"] is False


def test_original_ffpp_checkpoint_exists_on_disk():
    orig = REPO_ROOT / "detectors" / "video-classifier" / "models" / "ffpp_legacy_baseline" / "efficientnet_b0_ffpp_finetuned.pth"
    frozen = REPO_ROOT / "detectors" / "video-classifier" / "models" / "efficientnet_b0_df40_hardneg_v2.1.pth"
    assert orig.is_file()
    assert frozen.is_file()