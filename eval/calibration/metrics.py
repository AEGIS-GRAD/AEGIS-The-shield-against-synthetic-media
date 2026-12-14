"""
AEGIS Calibration Module — Metrics
===================================
Calculates Expected Calibration Error (ECE), Maximum Calibration Error (MCE),
and Brier Score for probability calibration evaluation.
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional, Tuple, Union
import numpy as np


def compute_nll(probs: Any, labels: Any, eps: float = 1e-12) -> float:
    """Computes binary cross-entropy / negative log-likelihood on probabilities and labels."""
    p = np.asarray(probs, dtype=np.float64).ravel()
    y = np.asarray(labels, dtype=np.float64).ravel()
    if len(p) != len(y):
        raise ValueError(f"Lengths differ: probs ({len(p)}) vs labels ({len(y)})")
    if len(p) == 0:
        return 0.0
    p_c = np.clip(p, eps, 1.0 - eps)
    return float(-np.mean(y * np.log(p_c) + (1.0 - y) * np.log(1.0 - p_c)))


def compute_ece(
    probs: Any,
    labels: Any,
    n_bins: int = 10,
) -> Dict[str, Any]:
    """
    Computes Expected Calibration Error (ECE), Maximum Calibration Error (MCE),
    and Brier score on predicted probabilities and binary labels.

    Args:
        probs: Array-like of predicted probabilities in [0.0, 1.0] (probability of class 1 = SYNTHETIC).
        labels: Array-like of ground truth binary labels (0 = AUTHENTIC, 1 = SYNTHETIC).
        n_bins: Number of equal-width bins (default 10).

    Returns:
        Dict containing:
            - 'ece': Expected Calibration Error float in [0.0, 1.0]
            - 'mce': Maximum Calibration Error float in [0.0, 1.0]
            - 'brier_score': Mean squared error between probabilities and labels
            - 'bin_edges': Bin partition boundaries
            - 'bin_accuracies': Empirical positive label fraction per bin
            - 'bin_confidences': Mean confidence per bin
            - 'bin_counts': Number of samples falling in each bin
            - 'total_samples': Sample count
    """
    p = np.asarray(probs, dtype=np.float64).ravel()
    y = np.asarray(labels, dtype=np.float64).ravel()

    if len(p) != len(y):
        raise ValueError(f"Lengths differ: probs ({len(p)}) vs labels ({len(y)})")

    n_samples = len(p)
    if n_samples == 0:
        return {
            "ece": 0.0,
            "mce": 0.0,
            "brier_score": 0.0,
            "nll": 0.0,
            "bin_edges": [],
            "bin_accuracies": [],
            "bin_confidences": [],
            "bin_counts": [],
            "total_samples": 0,
        }

    # Brier score: MSE & NLL
    brier = float(np.mean((p - y) ** 2))
    nll = compute_nll(p, y)

    bin_edges = np.linspace(0.0, 1.0, n_bins + 1)
    bin_accuracies: List[float] = []
    bin_confidences: List[float] = []
    bin_counts: List[int] = []

    ece = 0.0
    mce = 0.0

    for i in range(n_bins):
        low, high = bin_edges[i], bin_edges[i + 1]
        if i == n_bins - 1:
            # Last bin includes the right endpoint 1.0
            in_bin = (p >= low) & (p <= high)
        else:
            in_bin = (p >= low) & (p < high)

        count = int(np.sum(in_bin))
        bin_counts.append(count)

        if count > 0:
            bin_acc = float(np.mean(y[in_bin]))
            bin_conf = float(np.mean(p[in_bin]))
            bin_accuracies.append(bin_acc)
            bin_confidences.append(bin_conf)

            diff = abs(bin_acc - bin_conf)
            ece += (count / n_samples) * diff
            if diff > mce:
                mce = diff
        else:
            bin_accuracies.append(float("nan"))
            bin_confidences.append(float("nan"))

    return {
        "ece": round(float(ece), 4),
        "mce": round(float(mce), 4),
        "brier_score": round(float(brier), 4),
        "nll": round(float(nll), 4),
        "bin_edges": [round(float(b), 3) for b in bin_edges],
        "bin_accuracies": [round(a, 4) if not np.isnan(a) else None for a in bin_accuracies],
        "bin_confidences": [round(c, 4) if not np.isnan(c) else None for c in bin_confidences],
        "bin_counts": bin_counts,
        "total_samples": n_samples,
    }


def compute_calibration_comparison(
    uncalibrated_probs: Any,
    calibrated_probs: Any,
    labels: Any,
    n_bins: int = 10,
) -> Dict[str, Any]:
    """Computes before vs after calibration metrics side-by-side."""
    before_metrics = compute_ece(uncalibrated_probs, labels, n_bins=n_bins)
    after_metrics = compute_ece(calibrated_probs, labels, n_bins=n_bins)

    ece_reduction = before_metrics["ece"] - after_metrics["ece"]
    pct_reduction = (ece_reduction / before_metrics["ece"] * 100.0) if before_metrics["ece"] > 0 else 0.0

    return {
        "before": before_metrics,
        "after": after_metrics,
        "ece_reduction": round(float(ece_reduction), 4),
        "ece_reduction_pct": round(float(pct_reduction), 2),
    }


def evaluate_calibrator_oof(
    method: str,
    scores: Any,
    labels: Any,
    n_splits: int = 5,
    n_bins: int = 10,
    seed: int = 42,
) -> Dict[str, Any]:
    """
    Evaluates a calibration method strictly out-of-fold using StratifiedKFold CV.

    Each fold fits a fresh calibrator on the training folds and predicts on the
    held-out fold so before/after ECE, MCE, Brier, and NLL are unbiased.
    """
    from sklearn.model_selection import StratifiedKFold
    from eval.calibration.calibrators import get_calibrator

    s = np.asarray(scores, dtype=np.float64).ravel()
    y = np.asarray(labels, dtype=np.int32).ravel()
    if len(s) != len(y):
        raise ValueError(f"Lengths differ: scores ({len(s)}) vs labels ({len(y)})")

    _, counts = np.unique(y, return_counts=True)
    if len(counts) < 2:
        raise ValueError("Both classes (0 and 1) are required for stratified out-of-fold evaluation.")
    min_class_count = int(np.min(counts))
    effective_splits = min(int(n_splits), min_class_count)
    if effective_splits < 2:
        raise ValueError(
            f"Need at least 2 samples per class for OOF evaluation, got min class count {min_class_count}."
        )

    skf = StratifiedKFold(n_splits=effective_splits, shuffle=True, random_state=seed)
    oof_probs = np.zeros_like(s, dtype=np.float64)
    for train_idx, val_idx in skf.split(s, y):
        fold_cal = get_calibrator(method)
        fold_cal.fit(s[train_idx], y[train_idx])
        oof_probs[val_idx] = fold_cal.predict_proba(s[val_idx])

    comparison = compute_calibration_comparison(s, oof_probs, y, n_bins=n_bins)
    return {
        "oof_probs": oof_probs,
        "comparison": comparison,
        "n_splits_used": effective_splits,
        "eval_protocol": f"{effective_splits}-fold_stratified_oof",
    }
