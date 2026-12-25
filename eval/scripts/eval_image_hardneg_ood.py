#!/usr/bin/env python3
"""
Held-out OOD Evaluation, v2.1.0 Temperature Calibrator Refit, and Report Generator
for Image ViT-Small Hard-Negative Fine-Tuning.

Evaluates Baseline (`image@1.0.0-commfor`) vs. Fine-Tuned (`image@1.1.0-hardneg-finetuned`)
side-by-side on identical fixed splits:
  - Clean validation split (`val_labels.csv`) — also used strictly for `v2.1.0` calibrator fit
  - Held-out whole-generator OOD split (`heldout_generators_labels.csv`), clean + per-generator
  - Disjoint JPEG variants `{90, 75, 60, 50, 40, 25}` and resize variants `{0.75, 0.5, 0.4, 0.25}`
  - Held-out in-the-wild web Reddit OOD split (`heldout_web_reddit_labels.csv`), clean + Q25 + 0.25x

Outputs:
  - Raw per-sample CSV (`eval/reports/image_hardneg_before_after_predictions.csv`)
  - Temperature calibrator (`eval/calibration/checkpoints/v2/image_temperature_v2.1.0.json`, LF)
  - Structured JSON (`eval/reports/image_hardneg_finetune_results.json`)
  - Markdown report (`eval/reports/image_hardneg_finetune_report.md`)
"""

from __future__ import annotations

import argparse
import csv
import gc
import hashlib
import json
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

import numpy as np
from PIL import Image
from sklearn.metrics import roc_auc_score, roc_curve

REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from debate.calibration import CalibratorRegistry  # noqa: E402
from eval.calibration.calibrators import TemperatureCalibrator  # noqa: E402
from eval.robustness.perturbations import img_jpeg, img_resize  # noqa: E402

EVAL_JPEG_QUALITIES: Tuple[int, ...] = (90, 75, 60, 50, 40, 25)
EVAL_RESIZE_SCALES: Tuple[float, ...] = (0.75, 0.5, 0.4, 0.25)

M3_L11_WEB_RECALL = 0.380
M3_L11_WEB_FPR = 0.090
M3_L11_WEB_AUC = 0.7430

PREDICTIONS_CSV_FIELDS = [
    "split",
    "slice_name",
    "perturbation",
    "strength",
    "sample_id",
    "label",
    "generator",
    "source",
    "baseline_prob",
    "finetuned_prob",
    "finetuned_calibrated_prob",
]


def _compute_sha256(path: Path, chunk_size: int = 1 << 20) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        while chunk := fh.read(chunk_size):
            h.update(chunk)
    return h.hexdigest().lower()


def _to_repo_rel(path: Path, repo_root: Path) -> str:
    try:
        return path.resolve().relative_to(repo_root.resolve()).as_posix()
    except ValueError:
        return path.as_posix()


def _compute_ece_10bin(y_true: np.ndarray, probs: np.ndarray) -> float:
    bins = np.linspace(0.0, 1.0, 11)
    ece = 0.0
    n = len(y_true)
    if n == 0:
        return 0.0
    for i in range(10):
        lo, hi = bins[i], bins[i + 1]
        if i == 9:
            mask = (probs >= lo) & (probs <= hi)
        else:
            mask = (probs >= lo) & (probs < hi)
        if np.any(mask):
            ece += (mask.sum() / n) * abs(float(y_true[mask].mean()) - float(probs[mask].mean()))
    return round(float(ece), 6)


def _compute_brier(y_true: np.ndarray, probs: np.ndarray) -> float:
    return round(float(np.mean((probs - y_true) ** 2)), 6)


def _compute_nll(y_true: np.ndarray, probs: np.ndarray) -> float:
    p = np.clip(probs, 1e-7, 1.0 - 1e-7)
    return round(float(-np.mean(y_true * np.log(p) + (1.0 - y_true) * np.log(1.0 - p))), 6)


def _confusion(y_true: np.ndarray, preds: np.ndarray) -> Dict[str, int]:
    return {
        "tp": int(np.sum((y_true == 1) & (preds == 1))),
        "fp": int(np.sum((y_true == 0) & (preds == 1))),
        "tn": int(np.sum((y_true == 0) & (preds == 0))),
        "fn": int(np.sum((y_true == 1) & (preds == 0))),
    }


def compute_slice_metrics(y_true: Sequence[int], probs: Sequence[float]) -> Dict[str, Any]:
    """Compute binary classification, 1%-FPR operating point, calibration, and confusion metrics."""
    y = np.asarray(y_true, dtype=np.int64)
    p = np.asarray(probs, dtype=np.float64)
    n_real = int(np.sum(y == 0))
    n_fake = int(np.sum(y == 1))
    if len(y) == 0 or n_real == 0 or n_fake == 0:
        raise ValueError(f"Need both classes to compute slice metrics (real={n_real}, fake={n_fake}).")

    auc = float(roc_auc_score(y, p))
    fpr_arr, tpr_arr, thr_arr = roc_curve(y, p)
    valid = np.where(fpr_arr <= 0.01)[0]
    best_i = int(valid[-1]) if len(valid) > 0 else 0
    rec_1pct = float(tpr_arr[best_i])
    real_fpr_1pct = float(fpr_arr[best_i])
    thr_1pct = float(thr_arr[best_i]) if np.isfinite(thr_arr[best_i]) else 1.0

    preds_05 = (p >= 0.5).astype(np.int64)
    preds_1pct = (p >= thr_1pct).astype(np.int64)
    cm_05 = _confusion(y, preds_05)
    cm_1pct = _confusion(y, preds_1pct)
    rec_05 = float(cm_05["tp"] / n_fake)
    fpr_05 = float(cm_05["fp"] / n_real)
    bacc_05 = 0.5 * (rec_05 + (1.0 - fpr_05))

    return {
        "n_total": int(len(y)),
        "n_real": n_real,
        "n_fake": n_fake,
        "roc_auc": round(auc, 6),
        "recall_at_1pct_fpr": round(rec_1pct, 6),
        "real_fpr_at_1pct_fpr": round(real_fpr_1pct, 6),
        "threshold_1pct_fpr": round(thr_1pct, 6),
        "recall_at_05": round(rec_05, 6),
        "fpr_at_05": round(fpr_05, 6),
        "balanced_acc_05": round(bacc_05, 6),
        "ece_10bin": _compute_ece_10bin(y, p),
        "brier": _compute_brier(y, p),
        "nll": _compute_nll(y, p),
        "confusion_at_05": cm_05,
        "confusion_at_1pct_fpr": cm_1pct,
    }


def _recall_at_1pct_fpr_fast(y: np.ndarray, p: np.ndarray) -> float:
    fpr_arr, tpr_arr, _ = roc_curve(y, p)
    valid = np.where(fpr_arr <= 0.01)[0]
    return float(tpr_arr[int(valid[-1])]) if len(valid) > 0 else 0.0


def bootstrap_metric_delta_ci(
    y_true: Sequence[int],
    base_probs: Sequence[float],
    ft_probs: Sequence[float],
    n_boot: int = 500,
    seed: int = 42,
) -> Dict[str, List[float]]:
    """Compute stratified 95% percentile bootstrap CIs for fine-tuned metrics and deltas."""
    y = np.asarray(y_true, dtype=np.int64)
    bp = np.asarray(base_probs, dtype=np.float64)
    fp = np.asarray(ft_probs, dtype=np.float64)
    real_idx = np.where(y == 0)[0]
    fake_idx = np.where(y == 1)[0]
    if len(real_idx) == 0 or len(fake_idx) == 0:
        return {}

    rng = np.random.default_rng(seed)
    ft_aucs: List[float] = []
    d_aucs: List[float] = []
    ft_recs: List[float] = []
    d_recs: List[float] = []

    for _ in range(max(50, int(n_boot))):
        rs = rng.choice(real_idx, size=len(real_idx), replace=True)
        fs = rng.choice(fake_idx, size=len(fake_idx), replace=True)
        idx = np.concatenate([rs, fs])
        yb = y[idx]
        b_auc = float(roc_auc_score(yb, bp[idx]))
        f_auc = float(roc_auc_score(yb, fp[idx]))
        b_rec = _recall_at_1pct_fpr_fast(yb, bp[idx])
        f_rec = _recall_at_1pct_fpr_fast(yb, fp[idx])
        ft_aucs.append(f_auc)
        d_aucs.append(f_auc - b_auc)
        ft_recs.append(f_rec)
        d_recs.append(f_rec - b_rec)

    def _ci(vals: List[float]) -> List[float]:
        lo, hi = np.percentile(vals, [2.5, 97.5])
        return [round(float(lo), 6), round(float(hi), 6)]

    return {
        "ft_auc_ci95": _ci(ft_aucs),
        "delta_auc_ci95": _ci(d_aucs),
        "ft_recall_1pct_fpr_ci95": _ci(ft_recs),
        "delta_recall_1pct_fpr_ci95": _ci(d_recs),
    }


def fit_and_save_v2_calibrator(
    val_labels: Sequence[int],
    val_probs: Sequence[float],
    calibrator_out: Path,
    checkpoint_path: Path,
    checkpoint_sha256: str,
    model_version: str,
    predictions_csv_path: Path,
    dataset_name: str = "openfake_hardneg_val_heldout",
    calibrator_version: str = "2.1.0",
    registry_entry_id: str = "image@1.1.0-hardneg-finetuned",
    repo_root: Path = REPO_ROOT,
) -> Dict[str, Any]:
    """Fit schema-2.0 TemperatureCalibrator on held-out val predictions and save with LF endings."""
    y = np.asarray(val_labels, dtype=np.int64)
    p = np.clip(np.asarray(val_probs, dtype=np.float64), 1e-7, 1.0 - 1e-7)

    cal = TemperatureCalibrator(temperature=1.0, input_is_probability=True)
    cal.schema_version = "2.0"
    cal.calibrator_version = str(calibrator_version)
    cal.fit(p, y)
    cal_p = cal.predict_proba(p)

    uncal_ece = _compute_ece_10bin(y, p)
    cal_ece = _compute_ece_10bin(y, cal_p)
    uncal_brier = _compute_brier(y, p)
    cal_brier = _compute_brier(y, cal_p)
    uncal_nll = _compute_nll(y, p)
    cal_nll = _compute_nll(y, cal_p)

    cal.metadata.update(
        {
            "num_samples": int(len(y)),
            "source": "heldout_real",
            "calibrator_version": str(calibrator_version),
            "detector_id": "image",
            "registry_entry_id": registry_entry_id,
            "model_version": model_version,
            "checkpoint_path": _to_repo_rel(checkpoint_path, repo_root),
            "checkpoint_sha256": checkpoint_sha256.lower(),
            "adapter_path": None,
            "adapter_sha256": None,
            "dataset": dataset_name,
            "source_predictions_path": _to_repo_rel(predictions_csv_path, repo_root),
            "source_predictions_sha256": (
                _compute_sha256(predictions_csv_path) if predictions_csv_path.is_file() else ""
            ),
            "uncalibrated_ece": uncal_ece,
            "calibrated_ece": cal_ece,
            "uncalibrated_brier": uncal_brier,
            "calibrated_brier": cal_brier,
            "uncalibrated_nll": uncal_nll,
            "calibrated_nll": cal_nll,
            "fitted_at_utc": datetime.now(timezone.utc).isoformat(),
        }
    )

    payload = cal.to_dict()
    calibrator_out = Path(calibrator_out)
    calibrator_out.parent.mkdir(parents=True, exist_ok=True)
    # Write strictly LF bytes so Windows & Linux SHA-256 hashes stay identical.
    with open(calibrator_out, "w", encoding="utf-8", newline="\n") as fh:
        fh.write(json.dumps(payload, indent=2) + "\n")

    loaded = CalibratorRegistry.load_file(calibrator_out)
    probe = float(loaded.predict(0.5))
    cal_sha = _compute_sha256(calibrator_out)

    return {
        "calibrator_path": str(calibrator_out),
        "calibrator_sha256": cal_sha,
        "temperature": float(cal.temperature),
        "probe_0.5": round(probe, 6),
        "uncalibrated_ece": uncal_ece,
        "calibrated_ece": cal_ece,
        "uncalibrated_brier": uncal_brier,
        "calibrated_brier": cal_brier,
        "uncalibrated_nll": uncal_nll,
        "calibrated_nll": cal_nll,
        "num_samples": int(len(y)),
    }


def _load_manifest_rows(csv_path: Path, repo_root: Path) -> List[Dict[str, Any]]:
    csv_path = Path(csv_path)
    if not csv_path.is_file():
        raise FileNotFoundError(f"Evaluation manifest CSV not found: {csv_path}")
    out: List[Dict[str, Any]] = []
    with open(csv_path, "r", encoding="utf-8-sig", newline="") as fh:
        for i, row in enumerate(csv.DictReader(fh)):
            raw_lab = str(row.get("label") or row.get("true_label") or "").strip().lower()
            label = 0 if raw_lab in {"0", "real", "authentic"} else 1
            resolved: Optional[Path] = None
            for key in ("path", "sample_path"):
                val = str(row.get(key) or "").strip()
                if not val:
                    continue
                cand = Path(val)
                if cand.is_absolute() and cand.is_file():
                    resolved = cand
                    break
                for base in (repo_root, csv_path.parent):
                    p = base / cand
                    if p.is_file():
                        resolved = p
                        break
                if resolved is not None:
                    break
            if resolved is None:
                raise FileNotFoundError(f"Missing image file for row {i} in {csv_path}")
            out.append(
                {
                    "sample_id": str(row.get("sample_id") or resolved.stem),
                    "path": resolved,
                    "label": label,
                    "generator": str(row.get("generator") or ("real" if label == 0 else "unknown")).strip().lower(),
                    "source": str(row.get("source") or "").strip(),
                }
            )
    if not out:
        raise ValueError(f"Evaluation manifest CSV is empty: {csv_path}")
    return out


def make_vit_scorer(weights_path: Path, batch_size: int = 32) -> Callable[[List[Image.Image]], List[float]]:
    """Create a batched ViT-Small scoring callable matching `detectors/image/app.py::TRANSFORM`."""
    import timm
    import torch
    import torchvision.transforms as T
    from safetensors.torch import load_file

    device = torch.device("cuda" if torch.cuda.is_available() else "cpu")
    use_fp16 = device.type == "cuda"
    tf = T.Compose([
        T.Resize((384, 384)),
        T.ToTensor(),
        T.Normalize(mean=[0.485, 0.456, 0.406], std=[0.229, 0.224, 0.225]),
    ])

    model = timm.create_model("vit_small_patch16_384", pretrained=False, num_classes=1)
    sd = load_file(str(weights_path), device=str(device))
    clean_sd = {k.replace("vit.", ""): v for k, v in sd.items()}
    model.load_state_dict(clean_sd, strict=False)
    model = (model.half() if use_fp16 else model.float()).to(device).eval()

    def _score(images: List[Image.Image]) -> List[float]:
        scores: List[float] = []
        with torch.no_grad():
            for start in range(0, len(images), max(1, int(batch_size))):
                chunk = images[start : start + batch_size]
                batch = torch.stack([tf(im.convert("RGB")) for im in chunk], dim=0)
                batch = (batch.half() if use_fp16 else batch.float()).to(device)
                logits = model(batch)
                probs = torch.sigmoid(logits.float()).squeeze(-1).cpu().numpy()
                if probs.ndim == 0:
                    probs = np.asarray([float(probs)])
                scores.extend(float(np.clip(x, 0.0, 1.0)) for x in probs)
        return scores

    return _score


def _apply_perturbation(img: Image.Image, pert: str, strength: float, seed: int) -> Image.Image:
    if pert == "clean":
        return img
    if pert == "jpeg":
        return img_jpeg(img, quality=strength, seed=seed)
    if pert == "resize":
        return img_resize(img, scale=strength, seed=seed)
    raise ValueError(f"Unsupported perturbation: {pert!r}")


def _render_report_markdown(results: Dict[str, Any]) -> str:
    prov = results["provenance"]
    cal = results["calibration"]
    slices = results["slices"]
    per_gen = results["per_generator_heldout_clean"]

    def _fmt_pct(x: float) -> str:
        return f"{x * 100:.2f}%"

    def _fmt_pp(a: float, b: float) -> str:
        return f"{(b - a) * 100:+.2f} pp"

    def _fmt_ci(ci: Optional[List[float]], pct: bool = False) -> str:
        if not ci or len(ci) != 2:
            return "—"
        if pct:
            return f"[{ci[0] * 100:+.2f}, {ci[1] * 100:+.2f}] pp"
        return f"[{ci[0]:+.4f}, {ci[1]:+.4f}]"

    lines = [
        "# AEGIS Image ViT-Small Hard-Negative Fine-Tuning — Held-Out OOD Report",
        "",
        f"- **Generated (UTC):** `{results['generated_at']}`",
        f"- **Baseline Checkpoint:** `{prov['baseline_weights_path']}` (`sha256={prov['baseline_weights_sha256'][:16]}...`)",
        f"- **Fine-Tuned Checkpoint:** `{prov['finetuned_weights_path']}` (`sha256={prov['finetuned_weights_sha256'][:16]}...`)",
        f"- **Model Version:** `{prov['model_version']}`",
        f"- **Calibrator (`v2.1.0`):** `{cal['calibrator_path']}` (`T={cal['temperature']:.4f}`, val ECE `{cal['uncalibrated_ece']:.4f} -> {cal['calibrated_ece']:.4f}`)",
        f"- **Raw Prediction CSV:** `{prov['predictions_csv']}`",
        f"- **M3-L11 Prior Web OOD Reference:** `{M3_L11_WEB_RECALL*100:.1f}%` recall, `{M3_L11_WEB_FPR*100:.1f}%` FPR, `{M3_L11_WEB_AUC:.4f}` AUC (`N=200` web images)",
        "",
        "---",
        "",
        "## 1. Headline Before vs. After Table (Held-Out OOD & Clean Sets)",
        "",
        "| Slice | N (R/F) | Metric | Baseline (`1.0.0-commfor`) | Fine-Tuned (`1.1.0`) | Delta | 95% Bootstrap CI |",
        "| :--- | :---: | :--- | :---: | :---: | :---: | :---: |",
    ]

    for key, label in (
        ("heldout_web_reddit_clean", "Held-Out Web OOD (Reddit Clean)"),
        ("heldout_generators_clean", "Held-Out Whole-Generator Clean"),
        ("val_clean", "Seen-Domain Clean Val (Anti-Forgetting)"),
    ):
        if key not in slices:
            continue
        s = slices[key]
        b, f = s["baseline"], s["finetuned"]
        ci = s.get("bootstrap_ci95", {})
        nf = f"{b['n_total']} ({b['n_real']}/{b['n_fake']})"
        lines.append(
            f"| **{label}** | {nf} | **ROC-AUC** | {b['roc_auc']:.4f} | **{f['roc_auc']:.4f}** | {f['roc_auc'] - b['roc_auc']:+.4f} | {_fmt_ci(ci.get('delta_auc_ci95'))} |"
        )
        lines.append(
            f"| **{label}** | {nf} | **Recall @ 1% FPR** | {_fmt_pct(b['recall_at_1pct_fpr'])} | **{_fmt_pct(f['recall_at_1pct_fpr'])}** | {_fmt_pp(b['recall_at_1pct_fpr'], f['recall_at_1pct_fpr'])} | {_fmt_ci(ci.get('delta_recall_1pct_fpr_ci95'), pct=True)} |"
        )
        lines.append(
            f"| **{label}** | {nf} | Real FPR @ τ=0.5 | {_fmt_pct(b['fpr_at_05'])} | {_fmt_pct(f['fpr_at_05'])} | {_fmt_pp(b['fpr_at_05'], f['fpr_at_05'])} | — |"
        )
        lines.append(
            f"| **{label}** | {nf} | Recall @ τ=0.5 | {_fmt_pct(b['recall_at_05'])} | {_fmt_pct(f['recall_at_05'])} | {_fmt_pp(b['recall_at_05'], f['recall_at_05'])} | — |"
        )

    lines.extend(
        [
            "",
            "---",
            "",
            "## 2. Disjoint JPEG & Resize Robustness (Eval Levels Never Seen in Training)",
            "",
            "| Eval Slice | Baseline AUC | Fine-Tuned AUC | Δ AUC | Baseline Rec@1%FPR | Fine-Tuned Rec@1%FPR | Δ Rec@1%FPR | Base FPR@0.5 | FT FPR@0.5 |",
            "| :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: |",
        ]
    )
    for key, s in slices.items():
        if key in ("val_clean", "heldout_generators_clean", "heldout_web_reddit_clean"):
            continue
        b, f = s["baseline"], s["finetuned"]
        lines.append(
            f"| `{key}` | {b['roc_auc']:.4f} | **{f['roc_auc']:.4f}** | {f['roc_auc'] - b['roc_auc']:+.4f} | "
            f"{_fmt_pct(b['recall_at_1pct_fpr'])} | **{_fmt_pct(f['recall_at_1pct_fpr'])}** | "
            f"{_fmt_pp(b['recall_at_1pct_fpr'], f['recall_at_1pct_fpr'])} | {_fmt_pct(b['fpr_at_05'])} | {_fmt_pct(f['fpr_at_05'])} |"
        )

    if per_gen:
        lines.extend(
            [
                "",
                "---",
                "",
                "## 3. Whole-Generator Held-Out Breakdown (Clean vs. Matched Reals)",
                "",
                "| Held-Out Generator | N Fake | Baseline AUC | Fine-Tuned AUC | Δ AUC | Baseline Rec@1%FPR | Fine-Tuned Rec@1%FPR |",
                "| :--- | :---: | :---: | :---: | :---: | :---: | :---: |",
            ]
        )
        for gen_name, g in sorted(per_gen.items()):
            lines.append(
                f"| `{gen_name}` | {g['n_fake']} | {g['baseline_auc']:.4f} | **{g['finetuned_auc']:.4f}** | "
                f"{g['finetuned_auc'] - g['baseline_auc']:+.4f} | {_fmt_pct(g['baseline_recall_1pct_fpr'])} | "
                f"**{_fmt_pct(g['finetuned_recall_1pct_fpr'])}** |"
            )

    lines.extend(
        [
            "",
            "---",
            "",
            "## 4. Held-Out Validation Calibration (`v2.1.0`)",
            "",
            "| Metric | Uncalibrated Fine-Tuned | Temperature-Calibrated (`T=" + f"{cal['temperature']:.4f}" + "`) |",
            "| :--- | :---: | :---: |",
            f"| **ECE (10-bin)** | {cal['uncalibrated_ece']:.4f} | **{cal['calibrated_ece']:.4f}** |",
            f"| **Brier Score** | {cal['uncalibrated_brier']:.4f} | **{cal['calibrated_brier']:.4f}** |",
            f"| **NLL** | {cal['uncalibrated_nll']:.4f} | **{cal['calibrated_nll']:.4f}** |",
            "",
        ]
    )
    return "\n".join(lines)


def evaluate_before_after(
    val_csv: Path,
    heldout_gen_csv: Path,
    heldout_web_csv: Path,
    baseline_weights: Path,
    finetuned_weights: Path,
    model_version: str = "commfor-vit-s-hardneg-v1.1-fp16",
    predictions_csv: Path = REPO_ROOT / "eval" / "reports" / "image_hardneg_before_after_predictions.csv",
    results_json: Path = REPO_ROOT / "eval" / "reports" / "image_hardneg_finetune_results.json",
    report_md: Path = REPO_ROOT / "eval" / "reports" / "image_hardneg_finetune_report.md",
    calibrator_out: Path = REPO_ROOT / "eval" / "calibration" / "checkpoints" / "v2" / "image_temperature_v2.1.0.json",
    jpeg_qualities: Sequence[int] = EVAL_JPEG_QUALITIES,
    resize_scales: Sequence[float] = EVAL_RESIZE_SCALES,
    batch_size: int = 32,
    n_bootstrap: int = 500,
    seed: int = 42,
    curation_audit_json: Optional[Path] = None,
    training_config_json: Optional[Path] = None,
    baseline_scorer: Optional[Callable[[List[Image.Image]], List[float]]] = None,
    finetuned_scorer: Optional[Callable[[List[Image.Image]], List[float]]] = None,
    repo_root: Path = REPO_ROOT,
) -> Dict[str, Any]:
    """Run full before/after OOD evaluation, fit v2.1.0 calibrator, and write CSV/JSON/MD reports."""
    val_rows = _load_manifest_rows(val_csv, repo_root)
    hg_rows = _load_manifest_rows(heldout_gen_csv, repo_root)
    hw_rows = _load_manifest_rows(heldout_web_csv, repo_root)

    base_fn = baseline_scorer or make_vit_scorer(baseline_weights, batch_size=batch_size)
    ft_fn = finetuned_scorer or make_vit_scorer(finetuned_weights, batch_size=batch_size)

    base_sha = _compute_sha256(baseline_weights) if Path(baseline_weights).is_file() else ""
    ft_sha = _compute_sha256(finetuned_weights) if Path(finetuned_weights).is_file() else ""

    slice_plan: List[Tuple[str, str, List[Dict[str, Any]], str, float]] = [
        ("val", "val_clean", val_rows, "clean", 0.0),
        ("heldout_generators", "heldout_generators_clean", hg_rows, "clean", 0.0),
    ]
    for q in jpeg_qualities:
        slice_plan.append(("heldout_generators", f"heldout_generators_jpeg_{int(q)}", hg_rows, "jpeg", float(q)))
    for s in resize_scales:
        slice_plan.append(("heldout_generators", f"heldout_generators_resize_{s}", hg_rows, "resize", float(s)))
    slice_plan.append(("heldout_web_reddit", "heldout_web_reddit_clean", hw_rows, "clean", 0.0))
    if 25 in {int(q) for q in jpeg_qualities}:
        slice_plan.append(("heldout_web_reddit", "heldout_web_reddit_jpeg_25", hw_rows, "jpeg", 25.0))
    if any(abs(float(s) - 0.25) < 1e-6 for s in resize_scales):
        slice_plan.append(("heldout_web_reddit", "heldout_web_reddit_resize_0.25", hw_rows, "resize", 0.25))

    raw_records: List[Dict[str, Any]] = []
    slice_results: Dict[str, Any] = {}
    val_labels_list: List[int] = []
    val_ft_probs: List[float] = []
    hg_clean_records: List[Dict[str, Any]] = []

    # Score val_clean first so we can fit v2.1.0 calibrator before writing final calibrated probs.
    # Process images in chunks of `batch_size` to avoid holding all perturbed PIL images in RAM.
    temp_slice_outputs: Dict[str, Tuple[List[Dict[str, Any]], List[float], List[float]]] = {}
    chunk_sz = max(1, int(batch_size))
    for split_name, slice_name, rows, pert, strength in slice_plan:
        b_probs: List[float] = []
        f_probs: List[float] = []
        for start in range(0, len(rows), chunk_sz):
            batch_rows = rows[start : start + chunk_sz]
            imgs: List[Image.Image] = []
            try:
                for offset, rec in enumerate(batch_rows):
                    with Image.open(rec["path"]) as im:
                        imgs.append(
                            _apply_perturbation(im.convert("RGB"), pert, strength, seed=seed + start + offset)
                        )
                b_probs.extend(base_fn(imgs))
                f_probs.extend(ft_fn(imgs))
            finally:
                for im in imgs:
                    try:
                        im.close()
                    except Exception:
                        pass
                imgs.clear()
        temp_slice_outputs[slice_name] = (rows, b_probs, f_probs)
        print(f"[eval] scored {slice_name} (n={len(rows)})", flush=True)
        gc.collect()
        if slice_name == "val_clean":
            val_labels_list = [int(r["label"]) for r in rows]
            val_ft_probs = list(f_probs)

    predictions_csv = Path(predictions_csv)
    predictions_csv.parent.mkdir(parents=True, exist_ok=True)
    # Write uncalibrated CSV first to compute deterministic source hash? Better: fit calibrator from val first!
    val_preds_tmp = predictions_csv.with_suffix(".val_fit.tmp.csv")
    with open(val_preds_tmp, "w", encoding="utf-8", newline="\n") as fh:
        w = csv.DictWriter(fh, fieldnames=["sample_id", "label", "finetuned_prob"])
        w.writeheader()
        for r, p in zip(val_rows, val_ft_probs):
            w.writerow({"sample_id": r["sample_id"], "label": r["label"], "finetuned_prob": round(float(p), 6)})

    cal_summary = fit_and_save_v2_calibrator(
        val_labels=val_labels_list,
        val_probs=val_ft_probs,
        calibrator_out=calibrator_out,
        checkpoint_path=finetuned_weights,
        checkpoint_sha256=ft_sha,
        model_version=model_version,
        predictions_csv_path=predictions_csv,
        repo_root=repo_root,
    )
    val_preds_tmp.unlink(missing_ok=True)

    loaded_cal = CalibratorRegistry.load_file(calibrator_out)

    for split_name, slice_name, _rows, pert, strength in slice_plan:
        rows, b_probs, f_probs = temp_slice_outputs[slice_name]
        y_true = [int(r["label"]) for r in rows]
        c_probs = [float(loaded_cal.predict(p)) for p in f_probs]

        b_metrics = compute_slice_metrics(y_true, b_probs)
        f_metrics = compute_slice_metrics(y_true, f_probs)
        entry: Dict[str, Any] = {
            "split": split_name,
            "perturbation": pert,
            "strength": strength,
            "baseline": b_metrics,
            "finetuned": f_metrics,
            "delta_auc": round(f_metrics["roc_auc"] - b_metrics["roc_auc"], 6),
            "delta_recall_at_1pct_fpr": round(
                f_metrics["recall_at_1pct_fpr"] - b_metrics["recall_at_1pct_fpr"], 6
            ),
            "delta_fpr_at_05": round(f_metrics["fpr_at_05"] - b_metrics["fpr_at_05"], 6),
        }
        if slice_name in ("val_clean", "heldout_generators_clean", "heldout_web_reddit_clean"):
            entry["bootstrap_ci95"] = bootstrap_metric_delta_ci(
                y_true, b_probs, f_probs, n_boot=n_bootstrap, seed=seed
            )
        slice_results[slice_name] = entry

        for r, bp, fp, cp in zip(rows, b_probs, f_probs, c_probs):
            row_out = {
                "split": split_name,
                "slice_name": slice_name,
                "perturbation": pert,
                "strength": strength,
                "sample_id": r["sample_id"],
                "label": r["label"],
                "generator": r["generator"],
                "source": r["source"],
                "baseline_prob": round(float(bp), 6),
                "finetuned_prob": round(float(fp), 6),
                "finetuned_calibrated_prob": round(float(cp), 6),
            }
            raw_records.append(row_out)
            if slice_name == "heldout_generators_clean":
                hg_clean_records.append(row_out)

    # Write final raw predictions CSV (LF endings)
    with open(predictions_csv, "w", encoding="utf-8", newline="\n") as fh:
        w = csv.DictWriter(fh, fieldnames=PREDICTIONS_CSV_FIELDS)
        w.writeheader()
        w.writerows(raw_records)

    # Update calibrator metadata source_predictions_sha256 to match the final written predictions CSV
    cal_payload = json.loads(Path(calibrator_out).read_text(encoding="utf-8"))
    cal_payload["metadata"]["source_predictions_sha256"] = _compute_sha256(predictions_csv)
    with open(calibrator_out, "w", encoding="utf-8", newline="\n") as fh:
        fh.write(json.dumps(cal_payload, indent=2) + "\n")
    cal_summary["calibrator_sha256"] = _compute_sha256(calibrator_out)

    # Per-generator breakdown on heldout_generators_clean
    real_hg = [r for r in hg_clean_records if int(r["label"]) == 0]
    gens = sorted({str(r["generator"]) for r in hg_clean_records if int(r["label"]) == 1})
    per_generator: Dict[str, Any] = {}
    for g in gens:
        fake_g = [r for r in hg_clean_records if int(r["label"]) == 1 and str(r["generator"]) == g]
        if not fake_g or not real_hg:
            continue
        ys = [0] * len(real_hg) + [1] * len(fake_g)
        bps = [float(r["baseline_prob"]) for r in real_hg + fake_g]
        fps = [float(r["finetuned_prob"]) for r in real_hg + fake_g]
        bm = compute_slice_metrics(ys, bps)
        fm = compute_slice_metrics(ys, fps)
        per_generator[g] = {
            "n_fake": len(fake_g),
            "n_real": len(real_hg),
            "baseline_auc": bm["roc_auc"],
            "finetuned_auc": fm["roc_auc"],
            "baseline_recall_1pct_fpr": bm["recall_at_1pct_fpr"],
            "finetuned_recall_1pct_fpr": fm["recall_at_1pct_fpr"],
        }

    audit_info = (
        json.loads(Path(curation_audit_json).read_text(encoding="utf-8"))
        if curation_audit_json and Path(curation_audit_json).is_file()
        else None
    )
    train_info = (
        json.loads(Path(training_config_json).read_text(encoding="utf-8"))
        if training_config_json and Path(training_config_json).is_file()
        else None
    )

    results: Dict[str, Any] = {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "provenance": {
            "baseline_weights_path": _to_repo_rel(Path(baseline_weights), repo_root),
            "baseline_weights_sha256": base_sha,
            "finetuned_weights_path": _to_repo_rel(Path(finetuned_weights), repo_root),
            "finetuned_weights_sha256": ft_sha,
            "model_version": model_version,
            "predictions_csv": _to_repo_rel(predictions_csv, repo_root),
            "predictions_csv_sha256": _compute_sha256(predictions_csv),
        },
        "m3_l11_reference": {
            "web_recall": M3_L11_WEB_RECALL,
            "web_fpr": M3_L11_WEB_FPR,
            "web_auc": M3_L11_WEB_AUC,
        },
        "calibration": cal_summary,
        "slices": slice_results,
        "per_generator_heldout_clean": per_generator,
        "curation_audit_summary": (
            {
                "status": audit_info.get("status"),
                "counts": audit_info.get("counts"),
                "blocked_train_generators": audit_info.get("blocked_train_generators"),
            }
            if audit_info
            else None
        ),
        "training_summary": (
            {
                "best_epoch": train_info.get("best_epoch"),
                "hyperparameters": train_info.get("hyperparameters"),
                "disjoint_augmentations": train_info.get("disjoint_augmentations"),
            }
            if train_info
            else None
        ),
    }

    results_json = Path(results_json)
    results_json.parent.mkdir(parents=True, exist_ok=True)
    with open(results_json, "w", encoding="utf-8", newline="\n") as fh:
        fh.write(json.dumps(results, indent=2) + "\n")

    report_md = Path(report_md)
    report_md.parent.mkdir(parents=True, exist_ok=True)
    with open(report_md, "w", encoding="utf-8", newline="\n") as fh:
        fh.write(_render_report_markdown(results))

    return results


def _parse_int_list(raw: str) -> List[int]:
    return [int(x.strip()) for x in raw.split(",") if x.strip()]


def _parse_float_list(raw: str) -> List[float]:
    return [float(x.strip()) for x in raw.split(",") if x.strip()]


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        description="Evaluate baseline vs. hard-negative fine-tuned Image ViT-S on held-out OOD splits."
    )
    parser.add_argument("--val-csv", type=Path, required=True)
    parser.add_argument("--heldout-gen-csv", type=Path, required=True)
    parser.add_argument("--heldout-web-csv", type=Path, required=True)
    parser.add_argument(
        "--baseline-weights",
        type=Path,
        default=REPO_ROOT / "detectors" / "image" / "weights" / "model.safetensors",
    )
    parser.add_argument(
        "--finetuned-weights",
        type=Path,
        default=REPO_ROOT / "detectors" / "image" / "weights" / "commfor_vit_s_hardneg_v1.1.safetensors",
    )
    parser.add_argument("--model-version", type=str, default="commfor-vit-s-hardneg-v1.1-fp16")
    parser.add_argument("--curation-audit-json", type=Path, default=None)
    parser.add_argument("--training-config-json", type=Path, default=None)
    parser.add_argument(
        "--predictions-csv",
        type=Path,
        default=REPO_ROOT / "eval" / "reports" / "image_hardneg_before_after_predictions.csv",
    )
    parser.add_argument(
        "--results-json",
        type=Path,
        default=REPO_ROOT / "eval" / "reports" / "image_hardneg_finetune_results.json",
    )
    parser.add_argument(
        "--report-md",
        type=Path,
        default=REPO_ROOT / "eval" / "reports" / "image_hardneg_finetune_report.md",
    )
    parser.add_argument(
        "--calibrator-out",
        type=Path,
        default=REPO_ROOT / "eval" / "calibration" / "checkpoints" / "v2" / "image_temperature_v2.1.0.json",
    )
    parser.add_argument("--jpeg-qualities", type=str, default=",".join(str(x) for x in EVAL_JPEG_QUALITIES))
    parser.add_argument("--resize-scales", type=str, default=",".join(str(x) for x in EVAL_RESIZE_SCALES))
    parser.add_argument("--batch-size", type=int, default=32)
    parser.add_argument("--n-bootstrap", type=int, default=500)
    parser.add_argument("--seed", type=int, default=42)
    args = parser.parse_args(argv)

    results = evaluate_before_after(
        val_csv=args.val_csv,
        heldout_gen_csv=args.heldout_gen_csv,
        heldout_web_csv=args.heldout_web_csv,
        baseline_weights=args.baseline_weights,
        finetuned_weights=args.finetuned_weights,
        model_version=args.model_version,
        predictions_csv=args.predictions_csv,
        results_json=args.results_json,
        report_md=args.report_md,
        calibrator_out=args.calibrator_out,
        jpeg_qualities=_parse_int_list(args.jpeg_qualities),
        resize_scales=_parse_float_list(args.resize_scales),
        batch_size=args.batch_size,
        n_bootstrap=args.n_bootstrap,
        seed=args.seed,
        curation_audit_json=args.curation_audit_json,
        training_config_json=args.training_config_json,
        repo_root=REPO_ROOT,
    )
    print(json.dumps({k: v for k, v in results.items() if k != "slices"}, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
