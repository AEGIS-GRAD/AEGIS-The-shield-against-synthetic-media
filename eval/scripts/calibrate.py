#!/usr/bin/env python3
"""
AEGIS Task 4 (M3-L2) — Reusable Detector Calibration & Reliability CLI
======================================================================
Fits Platt scaling, Temperature scaling, and Isotonic regression calibrators
on strictly real held-out predictions (zero synthetic fallbacks), evaluates
before/after ECE, MCE, Brier, and NLL via stratified out-of-fold (OOF) CV,
and saves immutable versioned calibrator artifacts + PNG/PDF reliability curves.

Usage:
    # Refit all modalities (v2.0.0) on real held-out data:
    python eval/scripts/calibrate.py --modality all --method all --calibrator-version 2.0.0

    # One-command recalibration after Tasks 1-3 fine-tuning lands (v2.1.0):
    python eval/scripts/calibrate.py --modality video --predictions-file path/to/heldout_scores.csv \
        --detector-id video-classifier --checkpoint path/to/new_ckpt.pth \
        --registry-entry-id video-classifier@2.1.0 --calibrator-version 2.1.0
"""

from __future__ import annotations

import argparse
import csv
import hashlib
import json
import logging
import os
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import numpy as np

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from eval.calibration import plot_reliability_diagram  # noqa: E402
from eval.calibration.calibrators import (  # noqa: E402
    CALIBRATOR_SCHEMA_VERSION,
    ISOTONIC_MIN_SAMPLES,
    get_calibrator,
    is_isotonic_eligible,
)
from eval.calibration.datasets import (  # noqa: E402
    CalibrationDataError,
    get_calibration_dataset,
)
from eval.calibration.metrics import (  # noqa: E402
    compute_ece,
    evaluate_calibrator_oof,
)

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
    datefmt="%H:%M:%S",
)
logger = logging.getLogger("aegis.calibrate")

DEFAULT_CHECKPOINTS_DIR = REPO_ROOT / "eval" / "calibration" / "checkpoints" / "v2"
DEFAULT_FIGURES_DIR = REPO_ROOT / "eval" / "reports" / "calibration"
DEFAULT_REPORT_PATH = REPO_ROOT / "eval" / "reports" / "calibration_report.md"
DEFAULT_SUMMARY_JSON = DEFAULT_FIGURES_DIR / "calibration_summary_v2.json"

MODALITY_PREFIX_MAP: Dict[str, str] = {
    "audio": "aasist",
    "video": "video_classifier",
    "image": "image",
    "text": "detector_text",
    "text_lora": "detector_text_lora",
}

DEFAULT_REGISTRY_ENTRY_MAP: Dict[str, str] = {
    "audio": "aasist@1.0.0-asvspoof19",
    "video": "video-classifier@2.0.0-df40-finetuned",
    "image": "image@1.0.0-commfor",
    "text": "detector_text@1.0.0-asis",
    "text_lora": "detector_text@1.1.0-lora-finetuned",
}


def _file_sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        while True:
            chunk = handle.read(1024 * 1024)
            if not chunk:
                break
            digest.update(chunk)
    return digest.hexdigest().lower()


def _rel_or_str(path: Path) -> str:
    try:
        return str(path.resolve().relative_to(REPO_ROOT.resolve())).replace("\\", "/")
    except ValueError:
        return str(path).replace("\\", "/")


def _select_recommended_method(methods_dict: Dict[str, Any]) -> Optional[str]:
    """Selects lowest OOF ECE method while preferring polarity-safe behavior around 0.50."""
    candidates: List[Tuple[bool, float, float, str]] = []
    for meth, info in methods_dict.items():
        if info.get("status") != "fitted":
            continue
        neutral_shift = abs(float(info.get("probe_0_50", 0.5)) - 0.5)
        # Prefer methods that keep neutral 0.50 within [0.35, 0.65] (no aggressive polarity bias)
        neutral_violation = neutral_shift > 0.15
        ece_after = float(info["metrics"]["ece"])
        brier_after = float(info["metrics"]["brier_score"])
        candidates.append((neutral_violation, ece_after, brier_after, meth))
    if not candidates:
        return None
    candidates.sort(key=lambda item: (item[0], item[1], item[2]))
    return candidates[0][3]


def _run_calibration_pipeline(
    *,
    modality_label: str,
    detector_id: str,
    prefix: str,
    raw_scores: np.ndarray,
    labels: np.ndarray,
    meta: Dict[str, Any],
    methods: List[str],
    calibrator_version: str,
    registry_entry_id: Optional[str],
    n_bins: int,
    n_folds: int,
    isotonic_min_samples: int,
    force_isotonic: bool,
    checkpoints_dir: Path,
    figures_dir: Path,
) -> Dict[str, Any]:
    uncalib_metrics = compute_ece(raw_scores, labels, n_bins=n_bins)
    logger.info(
        "[%s] Uncalibrated baseline: N=%d, ECE=%.4f, MCE=%.4f, Brier=%.4f, NLL=%.4f",
        modality_label.upper(),
        len(raw_scores),
        uncalib_metrics["ece"],
        uncalib_metrics["mce"],
        uncalib_metrics["brier_score"],
        uncalib_metrics["nll"],
    )

    checkpoints_dir.mkdir(parents=True, exist_ok=True)
    figures_dir.mkdir(parents=True, exist_ok=True)
    fitted_at = datetime.now(timezone.utc).isoformat()

    modality_results: Dict[str, Any] = {
        "modality": modality_label,
        "detector_id": detector_id,
        "registry_entry_id": registry_entry_id,
        "calibrator_version": calibrator_version,
        "meta": {k: v for k, v in meta.items() if k != "samples"},
        "n_samples": int(len(raw_scores)),
        "uncalibrated": uncalib_metrics,
        "methods": {},
        "recommended_method": None,
    }

    for method_name in methods:
        if method_name == "isotonic" and not (
            force_isotonic or is_isotonic_eligible(len(raw_scores), isotonic_min_samples)
        ):
            reason = (
                f"Skipped isotonic regression: N={len(raw_scores)} < minimum {isotonic_min_samples} "
                "samples required to avoid step-function overfitting."
            )
            logger.warning("[%s] %s", modality_label.upper(), reason)
            modality_results["methods"][method_name] = {
                "status": "skipped_insufficient_samples",
                "reason": reason,
            }
            continue

        oof_eval = evaluate_calibrator_oof(
            method_name,
            raw_scores,
            labels,
            n_splits=n_folds,
            n_bins=n_bins,
        )
        comparison = oof_eval["comparison"]
        oof_probs = oof_eval["oof_probs"]
        eval_protocol = oof_eval["eval_protocol"]

        # Fit final production artifact on the full held-out dataset
        calibrator = get_calibrator(method_name)
        calibrator.calibrator_version = calibrator_version
        calibrator.schema_version = CALIBRATOR_SCHEMA_VERSION
        calibrator.fit(raw_scores, labels)
        calibrator.metadata.update(
            {
                "source": str(meta.get("source", "heldout_real")),
                "calibrator_version": calibrator_version,
                "detector_id": detector_id,
                "registry_entry_id": registry_entry_id,
                "model_version": meta.get("model_version"),
                "checkpoint_path": meta.get("checkpoint"),
                "checkpoint_sha256": meta.get("checkpoint_sha256"),
                "adapter_path": meta.get("adapter_path"),
                "adapter_sha256": meta.get("adapter_sha256"),
                "dataset": meta.get("dataset"),
                "source_predictions_path": meta.get("source_predictions_path"),
                "source_predictions_sha256": meta.get("source_predictions_sha256"),
                "eval_protocol": eval_protocol,
                "uncalibrated_ece": comparison["before"]["ece"],
                "calibrated_ece": comparison["after"]["ece"],
                "uncalibrated_brier": comparison["before"]["brier_score"],
                "calibrated_brier": comparison["after"]["brier_score"],
                "uncalibrated_nll": comparison["before"]["nll"],
                "calibrated_nll": comparison["after"]["nll"],
                "fitted_at_utc": fitted_at,
            }
        )

        ckpt_filename = f"{prefix}_{method_name.lower()}_v{calibrator_version}.json"
        ckpt_dest = checkpoints_dir / ckpt_filename
        calibrator.save(ckpt_dest)
        ckpt_sha = _file_sha256(ckpt_dest)

        fig_dest = figures_dir / f"reliability_{prefix}_{method_name.lower()}_v{calibrator_version}.png"
        subtitle = (
            f"N={len(raw_scores)} | {eval_protocol} | v{calibrator_version} | "
            f"ckpt={str(meta.get('checkpoint_sha256') or 'n/a')[:10]}"
        )
        fig_png_str = ""
        fig_pdf_str = ""
        try:
            plot_reliability_diagram(
                before_probs=raw_scores,
                after_probs=oof_probs,
                labels=labels,
                modality=modality_label,
                method=method_name,
                save_path=fig_dest,
                n_bins=n_bins,
                subtitle=subtitle,
            )
            fig_png_str = _rel_or_str(fig_dest)
            fig_pdf_str = _rel_or_str(fig_dest.with_suffix(".pdf"))
        except ImportError:
            logger.warning("matplotlib unavailable; skipped reliability diagram for %s/%s.", modality_label, method_name)

        probes = {
            f"probe_{x:.2f}".replace(".", "_"): round(float(calibrator.predict_proba([x])[0]), 4)
            for x in (0.10, 0.35, 0.50, 0.65, 0.90)
        }

        modality_results["methods"][method_name] = {
            "status": "fitted",
            "eval_protocol": eval_protocol,
            "metrics": comparison["after"],
            "before_metrics": comparison["before"],
            "ece_reduction": comparison["ece_reduction"],
            "ece_reduction_pct": comparison["ece_reduction_pct"],
            "calibrator_path": _rel_or_str(ckpt_dest),
            "calibrator_sha256": ckpt_sha,
            "figure_png": fig_png_str,
            "figure_pdf": fig_pdf_str,
            "probe_0_50": probes["probe_0_50"],
            "probes": probes,
            "params": calibrator.to_dict(),
        }

        logger.info(
            "[%s | %s | %s] ECE: %.4f -> %.4f (%+.1f%%), Brier: %.4f -> %.4f, P(0.50)=%.4f -> %s",
            modality_label.upper(),
            method_name.title(),
            eval_protocol,
            comparison["before"]["ece"],
            comparison["after"]["ece"],
            -comparison["ece_reduction_pct"],
            comparison["before"]["brier_score"],
            comparison["after"]["brier_score"],
            probes["probe_0_50"],
            ckpt_dest.name,
        )

    modality_results["recommended_method"] = _select_recommended_method(modality_results["methods"])
    return modality_results


def calibrate_modality(
    modality: str,
    methods: List[str],
    checkpoint_path: Optional[str] = None,
    predictions_file: Optional[str] = None,
    model_version: Optional[str] = None,
    registry_entry_id: Optional[str] = None,
    calibrator_version: str = "2.0.0",
    n_bins: int = 10,
    n_folds: int = 5,
    isotonic_min_samples: int = ISOTONIC_MIN_SAMPLES,
    force_isotonic: bool = False,
    checkpoints_dir: Path = DEFAULT_CHECKPOINTS_DIR,
    figures_dir: Path = DEFAULT_FIGURES_DIR,
    save_audio_predictions: Optional[Path] = None,
) -> Dict[str, Any]:
    """Fits and evaluates versioned calibrators for a single modality."""
    raw_scores, labels, meta = get_calibration_dataset(
        modality,
        checkpoint_path=checkpoint_path,
        predictions_file=predictions_file,
        save_audio_predictions_path=save_audio_predictions,
    )
    if model_version:
        meta["model_version"] = model_version
    mod_norm = modality.strip().lower()
    prefix = MODALITY_PREFIX_MAP.get(mod_norm, mod_norm.replace("-", "_"))
    detector_id = str(meta.get("detector") or mod_norm)
    entry_id = registry_entry_id or DEFAULT_REGISTRY_ENTRY_MAP.get(mod_norm)

    return _run_calibration_pipeline(
        modality_label=mod_norm,
        detector_id=detector_id,
        prefix=prefix,
        raw_scores=raw_scores,
        labels=labels,
        meta=meta,
        methods=methods,
        calibrator_version=calibrator_version,
        registry_entry_id=entry_id,
        n_bins=n_bins,
        n_folds=n_folds,
        isotonic_min_samples=isotonic_min_samples,
        force_isotonic=force_isotonic,
        checkpoints_dir=checkpoints_dir,
        figures_dir=figures_dir,
    )


def load_predictions_file(path: Path) -> Tuple[np.ndarray, np.ndarray, Dict[str, Any]]:
    """Loads scored predictions from CSV/JSON/JSONL with explicit label validation."""
    from eval.calibration.datasets import _file_sha256 as _sha, _load_predictions_generic

    scores, labels, _ = _load_predictions_generic(path)
    return scores, labels, {
        "source_predictions_path": _rel_or_str(path),
        "source_predictions_sha256": _sha(path),
        "dataset": f"heldout_predictions:{path.name}",
    }


def calibrate_predictions_file(
    predictions_file: Path,
    detector_id: str,
    methods: List[str],
    n_bins: int = 10,
    n_folds: int = 5,
    calibrator_version: str = "2.0.0",
    checkpoint_path: Optional[str] = None,
    model_version: Optional[str] = None,
    registry_entry_id: Optional[str] = None,
    isotonic_min_samples: int = ISOTONIC_MIN_SAMPLES,
    force_isotonic: bool = False,
    checkpoints_dir: Path = DEFAULT_CHECKPOINTS_DIR,
    figures_dir: Path = DEFAULT_FIGURES_DIR,
    source_label: str = "heldout_real",
) -> Dict[str, Any]:
    """Fits OOF-evaluated versioned calibrators directly from a real predictions file."""
    raw_scores, labels, meta = load_predictions_file(predictions_file)
    meta["source"] = source_label
    meta["detector"] = detector_id
    if model_version:
        meta["model_version"] = model_version
    if checkpoint_path:
        ckpt_p = Path(checkpoint_path)
        if not ckpt_p.is_file():
            raise CalibrationDataError(f"Checkpoint not found: {ckpt_p}")
        meta["checkpoint"] = _rel_or_str(ckpt_p)
        meta["checkpoint_sha256"] = _file_sha256(ckpt_p)

    prefix = detector_id.lower().replace("-", "_")
    return _run_calibration_pipeline(
        modality_label=detector_id,
        detector_id=detector_id,
        prefix=prefix,
        raw_scores=raw_scores,
        labels=labels,
        meta=meta,
        methods=methods,
        calibrator_version=calibrator_version,
        registry_entry_id=registry_entry_id,
        n_bins=n_bins,
        n_folds=n_folds,
        isotonic_min_samples=isotonic_min_samples,
        force_isotonic=force_isotonic,
        checkpoints_dir=checkpoints_dir,
        figures_dir=figures_dir,
    )


def build_markdown_report(results: List[Dict[str, Any]], output_path: Path) -> None:
    """Generates an auditable markdown calibration report with OOF metrics and provenance."""
    output_path.parent.mkdir(parents=True, exist_ok=True)
    generated_utc = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%SZ")
    def _rel_from_report(repo_rel_path: str) -> str:
        target = (REPO_ROOT / repo_rel_path).resolve()
        return Path(os.path.relpath(target, output_path.resolve().parent)).as_posix()

    class_map_rel = _rel_from_report("detectors/aasist/class_mapping.py")
    lines: List[str] = [
        "# AEGIS Detector Calibration & Reliability Audit Report (Task 4 / M3-L2)",
        "",
        f"**Generated (UTC):** `{generated_utc}`  ",
        "**Scope:** Real Held-Out Probability Calibration (Temperature Scaling, Platt Scaling, Isotonic Regression where $N \\ge 150$)  ",
        "**Evaluation Protocol:** Strict 5-Fold Stratified Out-of-Fold (OOF) Cross-Validation (fitted artifact uses full held-out split)  ",
        f"**Audio Class Index:** `spoof = 0`, `bonafide = 1` (verified via [class_mapping.py]({class_map_rel}))  ",
        "",
        "---",
        "",
        "## 1. Provenance & Checkpoint Bindings",
        "",
        "| Target | Detector | Registry Entry | Checkpoint SHA-256 | Held-Out Source | $N$ | Calibrator Version | Recommended |",
        "|:---|:---|:---|:---|:---|---:|:---:|:---:|",
    ]

    for mod_res in results:
        meta = mod_res["meta"]
        ckpt_sha = str(meta.get("checkpoint_sha256") or "n/a")[:12]
        rec_meth = mod_res.get("recommended_method") or "n/a"
        lines.append(
            f"| **{mod_res['modality']}** | `{mod_res['detector_id']}` | "
            f"`{mod_res.get('registry_entry_id') or 'n/a'}` | `{ckpt_sha}...` | "
            f"`{meta.get('source_predictions_path') or meta.get('dataset')}` | "
            f"{mod_res['n_samples']} | `v{mod_res['calibrator_version']}` | **{rec_meth}** |"
        )

    lines += [
        "",
        "---",
        "",
        "## 2. Out-of-Fold Calibration Performance (Before vs. After)",
        "",
        "| Modality / Target | Method | Eval Protocol | ECE Before | ECE After | ECE Delta | MCE After | Brier Before | Brier After | NLL Before | NLL After | `P(0.50)` | Artifact |",
        "|:---|:---|:---|:---:|:---:|:---:|:---:|:---:|:---:|:---:|:---:|:---:|:---|",
    ]

    for mod_res in results:
        mod = mod_res["modality"]
        rec_meth = mod_res.get("recommended_method")
        for meth, data in mod_res["methods"].items():
            if data.get("status") != "fitted":
                lines.append(
                    f"| **{mod}** | {meth.title()} | Skipped | — | — | — | — | — | — | — | — | — | {data.get('reason', 'skipped')} |"
                )
                continue
            b = data["before_metrics"]
            a = data["metrics"]
            star = " *(active)*" if meth == rec_meth else ""
            delta = a["ece"] - b["ece"]
            lines.append(
                f"| **{mod}** | **{meth.title()}**{star} | `{data['eval_protocol']}` | "
                f"`{b['ece']:.4f}` | `{a['ece']:.4f}` | `{delta:+.4f}` (`{-data['ece_reduction_pct']:+.1f}%`) | "
                f"`{a['mce']:.4f}` | `{b['brier_score']:.4f}` | `{a['brier_score']:.4f}` | "
                f"`{b['nll']:.4f}` | `{a['nll']:.4f}` | `{data['probe_0_50']:.4f}` | "
                f"`{Path(data['calibrator_path']).name}` |"
            )

    lines += [
        "",
        "---",
        "",
        "## 3. Per-Modality Reliability Curves (Out-of-Fold)",
        "",
    ]

    for mod_res in results:
        mod = mod_res["modality"]
        lines.append(f"### {mod} (`{mod_res['detector_id']}`)")
        lines.append("")
        for meth, data in mod_res["methods"].items():
            if data.get("status") != "fitted":
                lines.append(f"- **{meth.title()}:** {data.get('reason')}")
                continue
            ckpt_rel = data["calibrator_path"].replace("\\", "/")
            fig_rel = data["figure_png"].replace("\\", "/")
            pdf_rel = data["figure_pdf"].replace("\\", "/")
            lines.append(f"#### {meth.title()} Scaling (`{mod}`)")
            lines.append(
                f"- **Calibrator Artifact:** [`{ckpt_rel}`]({_rel_from_report(ckpt_rel)}) "
                f"(SHA-256: `{data['calibrator_sha256'][:16]}...`)"
            )
            if pdf_rel:
                lines.append(f"- **PDF Vector Diagram:** [`{pdf_rel}`]({_rel_from_report(pdf_rel)})")
            if fig_rel:
                lines.append(f"![{mod} {meth.title()} Diagram]({_rel_from_report(fig_rel)})")
            lines.append("")

    lines += [
        "---",
        "",
        "## 4. Reusable Recalibration Workflow (For Tasks 1–3 Checkpoints)",
        "",
        "When fine-tuned checkpoints from Tasks 1–3 merge, refit and version calibrators (`v2.1.0`) in one command:",
        "```bash",
        "# Video (after Task 1 checkpoint lands):",
        "python eval/scripts/calibrate.py --modality video --predictions-file path/to/video_heldout_scores.csv \\",
        "    --checkpoint detectors/video-classifier/models/<new_ckpt>.pth --registry-entry-id video-classifier@2.1.0 \\",
        "    --calibrator-version 2.1.0",
        "",
        "# Image (after Task 2 checkpoint lands):",
        "python eval/scripts/calibrate.py --modality image --predictions-file path/to/image_heldout_scores.csv \\",
        "    --checkpoint detectors/image/weights/<new_ckpt>.safetensors --registry-entry-id image@2.0.0 \\",
        "    --calibrator-version 2.1.0",
        "",
        "# Text (after Task 3 LoRA checkpoint lands):",
        "python eval/scripts/calibrate.py --modality text --predictions-file path/to/text_heldout_scores.csv \\",
        "    --registry-entry-id detector_text@2.0.0 --calibrator-version 2.1.0",
        "```",
        "",
        "*Report generated automatically by `eval/scripts/calibrate.py`.*",
    ]

    output_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    logger.info("Audit report successfully written to: %s", output_path)


def main() -> int:
    parser = argparse.ArgumentParser(description="AEGIS Task 4 — Calibrate Detectors on Real Held-Out Data")
    parser.add_argument(
        "--modality",
        type=str,
        default="all",
        help="Target modality: 'all', 'audio', 'image', 'text', 'text_lora', 'video' or comma-separated (default: all)",
    )
    parser.add_argument(
        "--method",
        type=str,
        default="all",
        help="Calibration method: 'all', 'platt', 'temperature', 'isotonic' or comma-separated",
    )
    parser.add_argument("--checkpoint", type=str, default=None, help="Optional checkpoint path")
    parser.add_argument("--model-version", type=str, default=None, help="Optional model_version override")
    parser.add_argument("--registry-entry-id", type=str, default=None, help="Optional registry entry ID")
    parser.add_argument(
        "--predictions-file",
        type=str,
        default=None,
        help="Optional real scored predictions file (CSV/JSON/JSONL) for held-out calibrator fitting",
    )
    parser.add_argument(
        "--detector-id",
        type=str,
        default=None,
        help="Detector ID prefix when using --predictions-file (e.g., detector_text, video-classifier)",
    )
    parser.add_argument(
        "--source-label",
        type=str,
        default="heldout_real",
        help="Metadata provenance tag stored in calibrator JSON (default: heldout_real)",
    )
    parser.add_argument("--calibrator-version", type=str, default="2.0.0", help="Semantic calibrator version")
    parser.add_argument("--bins", type=int, default=10, help="Number of bins for ECE (default: 10)")
    parser.add_argument("--n-folds", type=int, default=5, help="Stratified OOF CV folds (default: 5)")
    parser.add_argument(
        "--isotonic-min-samples",
        type=int,
        default=ISOTONIC_MIN_SAMPLES,
        help=f"Minimum held-out sample count required for isotonic regression (default: {ISOTONIC_MIN_SAMPLES})",
    )
    parser.add_argument("--force-isotonic", action="store_true", help="Force isotonic fitting below min sample threshold")
    parser.add_argument(
        "--save-audio-predictions",
        type=str,
        default=str(REPO_ROOT / "eval" / "calibration" / "data" / "aasist_heldout_predictions.jsonl"),
        help="Optional path to persist inferred AASIST held-out scores JSONL",
    )
    parser.add_argument("--checkpoints-dir", type=str, default=str(DEFAULT_CHECKPOINTS_DIR))
    parser.add_argument("--figures-dir", type=str, default=str(DEFAULT_FIGURES_DIR))
    parser.add_argument("--report-out", type=str, default=str(DEFAULT_REPORT_PATH))
    parser.add_argument("--summary-out", type=str, default=str(DEFAULT_SUMMARY_JSON))

    args = parser.parse_args()

    if args.method.strip().lower() == "all":
        methods = ["temperature", "platt", "isotonic"]
    else:
        methods = [m.strip().lower() for m in args.method.split(",") if m.strip()]

    checkpoints_dir = Path(args.checkpoints_dir)
    figures_dir = Path(args.figures_dir)
    report_out = Path(args.report_out)
    summary_out = Path(args.summary_out)

    if args.predictions_file:
        det_id = args.detector_id or args.modality
        res = calibrate_predictions_file(
            predictions_file=Path(args.predictions_file),
            detector_id=det_id,
            methods=methods,
            n_bins=args.bins,
            n_folds=args.n_folds,
            calibrator_version=args.calibrator_version,
            checkpoint_path=args.checkpoint,
            model_version=args.model_version,
            registry_entry_id=args.registry_entry_id,
            isotonic_min_samples=args.isotonic_min_samples,
            force_isotonic=args.force_isotonic,
            checkpoints_dir=checkpoints_dir,
            figures_dir=figures_dir,
            source_label=args.source_label,
        )
        summary_out.parent.mkdir(parents=True, exist_ok=True)
        summary_out.write_text(json.dumps({"results": [res]}, indent=2) + "\n", encoding="utf-8")
        build_markdown_report([res], report_out)
        print(json.dumps({"detector_id": det_id, "n_samples": res["n_samples"], "recommended_method": res["recommended_method"]}, indent=2))
        return 0

    if args.modality.strip().lower() == "all":
        modalities = ["audio", "video", "image", "text", "text_lora"]
    else:
        modalities = [m.strip().lower() for m in args.modality.split(",") if m.strip()]

    all_results: List[Dict[str, Any]] = []
    for mod in modalities:
        ckpt = args.checkpoint if len(modalities) == 1 else None
        save_audio_p = Path(args.save_audio_predictions) if (mod == "audio" and args.save_audio_predictions) else None
        res = calibrate_modality(
            modality=mod,
            methods=methods,
            checkpoint_path=ckpt,
            model_version=args.model_version if len(modalities) == 1 else None,
            registry_entry_id=args.registry_entry_id if len(modalities) == 1 else None,
            calibrator_version=args.calibrator_version,
            n_bins=args.bins,
            n_folds=args.n_folds,
            isotonic_min_samples=args.isotonic_min_samples,
            force_isotonic=args.force_isotonic,
            checkpoints_dir=checkpoints_dir,
            figures_dir=figures_dir,
            save_audio_predictions=save_audio_p,
        )
        all_results.append(res)

    summary_out.parent.mkdir(parents=True, exist_ok=True)
    summary_out.write_text(json.dumps({"results": all_results}, indent=2) + "\n", encoding="utf-8")
    build_markdown_report(all_results, report_out)
    logger.info("Summary JSON saved to: %s", summary_out)
    return 0


if __name__ == "__main__":
    sys.exit(main())
