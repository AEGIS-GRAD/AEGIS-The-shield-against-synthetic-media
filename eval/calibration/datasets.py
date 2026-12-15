"""
AEGIS Calibration Module — Real Held-Out Dataset Loaders
======================================================
Loads strictly real held-out predictions/clips (zero synthetic Beta fallbacks)
for each AEGIS detector modality:
  1. Audio (`aasist`, AASIST.pth, class 0 = spoof / class 1 = bonafide)
  2. Video (`video-classifier`, EfficientNet-B0 DF40 1.3x-crop)
  3. Image (`image`, Community Forensics commfor-model-384-fp16)
  4. Text  (`detector_text`, Desklib v1.01 as-is & LoRA candidate)

Every loader fails closed with `CalibrationDataError` when real held-out data or
model weights are missing rather than silently generating synthetic samples.
"""

from __future__ import annotations

import csv
import hashlib
import importlib.util
import json
import logging
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple, Union

import numpy as np

logger = logging.getLogger("aegis.calibration.datasets")

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
CALIBRATION_DATA_DIR = REPO_ROOT / "eval" / "calibration" / "data"
WEIGHTS_SHA256_PATH = REPO_ROOT / "security" / "supply_chain" / "weights_sha256.json"

DEFAULT_AASIST_WEIGHTS_PATH = REPO_ROOT / "detectors" / "aasist" / "AASIST.pth"
DEFAULT_AASIST_WEIGHTS_SHA256 = "51d2d9cf0738172f61e2a384ec50a54a55363240f67c971ed55a92435bc1a1c0"

DEFAULT_VIDEO_CHECKPOINT = (
    REPO_ROOT / "detectors" / "video-classifier" / "models" / "efficientnet_b0_df40_finetuned.pth"
)
DEFAULT_VIDEO_PREDICTIONS_CSV = REPO_ROOT / "eval" / "reports" / "multimodal_ablation_results.csv"

DEFAULT_IMAGE_WEIGHTS = REPO_ROOT / "detectors" / "image" / "weights" / "model.safetensors"
DEFAULT_IMAGE_PREDICTIONS_CSV = REPO_ROOT / "eval" / "reports" / "robustness" / "detector_image_scores.csv"

DEFAULT_TEXT_ASIS_WEIGHTS = (
    REPO_ROOT / "detectors" / "text-detector" / "models" / "desklib-base" / "model.safetensors"
)
DEFAULT_TEXT_ASIS_PREDICTIONS_JSONL = CALIBRATION_DATA_DIR / "detector_text_fit_predictions.jsonl"
DEFAULT_TEXT_LORA_ADAPTER = (
    REPO_ROOT / "detectors" / "text-detector" / "models" / "desklib-finetuned" / "lora_adapter" / "adapter_model.safetensors"
)
DEFAULT_TEXT_LORA_PREDICTIONS_CSV = REPO_ROOT / "eval" / "reports" / "robustness" / "detector_text_scores.csv"


class CalibrationDataError(RuntimeError):
    """Fail-closed error raised when real held-out calibration data or weights are unavailable."""


_SHA256_CACHE: Dict[Path, str] = {}


def _file_sha256(path: Path) -> str:
    resolved = path.resolve()
    if resolved in _SHA256_CACHE:
        return _SHA256_CACHE[resolved]
    digest = hashlib.sha256()
    with resolved.open("rb") as handle:
        while True:
            chunk = handle.read(1024 * 1024)
            if not chunk:
                break
            digest.update(chunk)
    hex_digest = digest.hexdigest().lower()
    _SHA256_CACHE[resolved] = hex_digest
    return hex_digest


def _rel_str(path: Path) -> str:
    try:
        return str(path.resolve().relative_to(REPO_ROOT.resolve())).replace("\\", "/")
    except ValueError:
        return str(path).replace("\\", "/")


def _lookup_weights_manifest_entry(rel_path: str) -> Optional[Dict[str, Any]]:
    if not WEIGHTS_SHA256_PATH.is_file():
        return None
    try:
        payload = json.loads(WEIGHTS_SHA256_PATH.read_text(encoding="utf-8"))
        art = payload.get("artifacts", {}).get(rel_path)
        if isinstance(art, dict) and art.get("sha256"):
            return art
    except Exception:
        return None
    return None


def _resolve_checkpoint_sha256(ckpt_path: Path) -> Optional[str]:
    rel = _rel_str(ckpt_path)
    art = _lookup_weights_manifest_entry(rel)
    if ckpt_path.is_file():
        # Fast path for multi-GB tracked weights pinned in weights_sha256.json when file size matches
        if art and art.get("size_bytes") == ckpt_path.stat().st_size:
            return str(art["sha256"]).lower()
        return _file_sha256(ckpt_path)
    return str(art["sha256"]).lower() if art else None


def _import_isolated(module_name: str, file_path: Path):
    """Loads a Python file under a unique module name to avoid cross-service collisions."""
    if module_name in sys.modules:
        return sys.modules[module_name]
    spec = importlib.util.spec_from_file_location(module_name, str(file_path))
    if spec is None or spec.loader is None:
        raise CalibrationDataError(f"Cannot load module '{module_name}' from {file_path}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[module_name] = module
    spec.loader.exec_module(module)
    return module


def _parse_binary_label(raw: Any) -> int:
    if isinstance(raw, (int, np.integer)):
        return 1 if int(raw) == 1 else 0
    txt = str(raw).strip().lower()
    if txt in {"0", "bonafide", "real", "human", "authentic", "false"}:
        return 0
    if txt in {"1", "spoof", "fake", "ai", "synthetic", "true", "manipulated"}:
        return 1
    raise CalibrationDataError(f"Unrecognized binary label value: {raw!r}")


def _load_predictions_generic(
    path: Path,
    *,
    score_keys: Tuple[str, ...] = ("confidence", "score", "spoof_prob", "raw_score"),
    label_keys: Tuple[str, ...] = ("label", "true_label", "y_true"),
) -> Tuple[np.ndarray, np.ndarray, List[Dict[str, Any]]]:
    if not path.is_file():
        raise CalibrationDataError(f"Predictions file not found: {path}")

    raw_rows: List[Dict[str, Any]] = []
    suffix = path.suffix.lower()
    if suffix == ".csv":
        with path.open("r", encoding="utf-8", newline="") as handle:
            raw_rows = [dict(r) for r in csv.DictReader(handle)]
    elif suffix == ".jsonl":
        with path.open("r", encoding="utf-8") as handle:
            for line in handle:
                if line.strip():
                    raw_rows.append(json.loads(line))
    elif suffix == ".json":
        payload = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(payload, dict):
            raw_rows = list(payload.get("predictions") or payload.get("samples") or [])
        elif isinstance(payload, list):
            raw_rows = list(payload)
    else:
        raise CalibrationDataError(f"Unsupported predictions file extension: {path}")

    scores: List[float] = []
    labels: List[int] = []
    records: List[Dict[str, Any]] = []
    for row in raw_rows:
        score_val = None
        for key in score_keys:
            if row.get(key) is not None and str(row.get(key)).strip() != "":
                score_val = float(row[key])
                break
        label_val = None
        for key in label_keys:
            if row.get(key) is not None and str(row.get(key)).strip() != "":
                label_val = _parse_binary_label(row[key])
                break
        if score_val is None or label_val is None:
            continue
        scores.append(float(np.clip(score_val, 0.0, 1.0)))
        labels.append(label_val)
        records.append(row)

    if len(scores) < 10 or len(set(labels)) < 2:
        raise CalibrationDataError(
            f"Predictions file {path} yielded insufficient balanced data "
            f"(N={len(scores)}, unique_labels={sorted(set(labels))})."
        )
    return np.asarray(scores, dtype=np.float64), np.asarray(labels, dtype=np.int32), records


# ==============================================================================
# 1. AUDIO CALIBRATION DATASET (ASVspoof 2019 LA / AASIST)
# ==============================================================================

def load_audio_calibration_data(
    fixtures_dir: Optional[Union[str, Path]] = None,
    predictions_file: Optional[Union[str, Path]] = None,
    checkpoint_path: Optional[Union[str, Path]] = None,
    use_model_inference: bool = True,
    save_predictions_path: Optional[Union[str, Path]] = None,
) -> Tuple[np.ndarray, np.ndarray, Dict[str, Any]]:
    """
    Loads real held-out AASIST audio calibration scores.

    Class mapping is fixed to ClovaAI AASIST's convention via
    `detectors/aasist/class_mapping.py`:
      - index 0 = spoof (synthetic -> P(Y=1))
      - index 1 = bonafide (genuine -> P(Y=0))
    """
    ckpt = Path(checkpoint_path) if checkpoint_path else DEFAULT_AASIST_WEIGHTS_PATH
    ckpt_sha = _resolve_checkpoint_sha256(ckpt)
    if not ckpt_sha:
        raise CalibrationDataError(f"Missing AASIST weights file: {ckpt}")

    if predictions_file is not None:
        pred_path = Path(predictions_file)
        scores, labels, records = _load_predictions_generic(pred_path)
        return scores, labels, {
            "modality": "audio",
            "detector": "aasist",
            "model_version": "aasist-v1.0",
            "dataset": f"heldout_predictions:{pred_path.name}",
            "source": "heldout_real",
            "checkpoint": _rel_str(ckpt),
            "checkpoint_name": ckpt.name,
            "checkpoint_sha256": ckpt_sha,
            "source_predictions_path": _rel_str(pred_path),
            "source_predictions_sha256": _file_sha256(pred_path),
            "class_index_mapping": {"spoof": 0, "bonafide": 1},
            "total_samples": len(scores),
            "samples": records,
        }

    if not use_model_inference:
        raise CalibrationDataError(
            "Audio calibration requires real model inference or an explicit --predictions-file; "
            "synthetic fallback is disabled."
        )

    audio_dir = Path(fixtures_dir) if fixtures_dir else (REPO_ROOT / "detectors" / "aasist" / "tests" / "fixtures")
    labels_csv = audio_dir / "labels.csv"
    if not labels_csv.is_file():
        raise CalibrationDataError(f"Missing audio held-out labels file: {labels_csv}")
    if not ckpt.is_file():
        raise CalibrationDataError(f"Missing AASIST weights file at {ckpt}")

    if ckpt.resolve() == DEFAULT_AASIST_WEIGHTS_PATH.resolve():
        if ckpt_sha != DEFAULT_AASIST_WEIGHTS_SHA256:
            raise CalibrationDataError(
                f"AASIST weights SHA-256 mismatch: expected {DEFAULT_AASIST_WEIGHTS_SHA256}, got {ckpt_sha}"
            )

    import torch

    aasist_dir = REPO_ROOT / "detectors" / "aasist"
    model_mod = _import_isolated("_aegis_cal_aasist_model", aasist_dir / "models" / "AASIST.py")
    prep_mod = _import_isolated("_aegis_cal_aasist_prep", aasist_dir / "preprocessing.py")
    cmap_mod = _import_isolated("_aegis_cal_aasist_cmap", aasist_dir / "class_mapping.py")

    config = {
        "architecture": "AASIST",
        "nb_samp": 64600,
        "first_conv": 128,
        "filts": [70, [1, 32], [32, 32], [32, 64], [64, 64]],
        "gat_dims": [64, 32],
        "pool_ratios": [0.5, 0.7, 0.5, 0.5],
        "temperatures": [2.0, 2.0, 100.0, 100.0],
    }
    model = model_mod.Model(config)
    state_dict = torch.load(str(ckpt), map_location="cpu", weights_only=True)
    model.load_state_dict(state_dict)
    model.eval()

    scores_list: List[float] = []
    labels_list: List[int] = []
    meta_records: List[Dict[str, Any]] = []

    with labels_csv.open("r", encoding="utf-8", newline="") as handle:
        rows = list(csv.DictReader(handle))

    for row in rows:
        fname = row["filename"].strip()
        clip_path = audio_dir / fname
        if not clip_path.is_file():
            raise CalibrationDataError(f"Missing audio calibration clip referenced by labels.csv: {clip_path}")
        y = _parse_binary_label(row["label"])
        tensor = prep_mod.preprocess_audio(str(clip_path))
        with torch.no_grad():
            _, output = model(tensor)
        spoof_prob, bonafide_prob, spoof_logit = cmap_mod.extract_aasist_probabilities(output)
        scores_list.append(spoof_prob)
        labels_list.append(y)
        meta_records.append(
            {
                "filename": fname,
                "label": y,
                "true_label": row["label"].strip().lower(),
                "attack_type": row.get("attack_type", "unknown"),
                "confidence": round(spoof_prob, 6),
                "bonafide_prob": round(bonafide_prob, 6),
                "raw_score": round(spoof_logit, 6),
                "checkpoint_sha256": ckpt_sha,
            }
        )

    if len(scores_list) < 10 or len(set(labels_list)) < 2:
        raise CalibrationDataError(
            f"Audio calibration fixtures at {audio_dir} yielded insufficient samples (N={len(scores_list)})."
        )

    saved_pred_path: Optional[Path] = None
    if save_predictions_path is not None:
        saved_pred_path = Path(save_predictions_path)
        saved_pred_path.parent.mkdir(parents=True, exist_ok=True)
        with saved_pred_path.open("w", encoding="utf-8") as out_f:
            for rec in meta_records:
                out_f.write(json.dumps(rec) + "\n")

    source_pred_ref = saved_pred_path if saved_pred_path is not None else labels_csv
    return (
        np.asarray(scores_list, dtype=np.float64),
        np.asarray(labels_list, dtype=np.int32),
        {
            "modality": "audio",
            "detector": "aasist",
            "model_version": "aasist-v1.0",
            "dataset": "ASVspoof2019_LA_heldout_fixtures",
            "source": "heldout_real",
            "checkpoint": _rel_str(ckpt),
            "checkpoint_name": ckpt.name,
            "checkpoint_sha256": ckpt_sha,
            "source_predictions_path": _rel_str(source_pred_ref),
            "source_predictions_sha256": _file_sha256(source_pred_ref),
            "class_index_mapping": {
                "spoof": int(cmap_mod.AASIST_SPOOF_CLASS_IDX),
                "bonafide": int(cmap_mod.AASIST_BONAFIDE_CLASS_IDX),
            },
            "total_samples": len(scores_list),
            "samples": meta_records,
        },
    )


# ==============================================================================
# 2. IMAGE CALIBRATION DATASET (Community Forensics commfor-model-384-fp16)
# ==============================================================================

def load_image_calibration_data(
    predictions_file: Optional[Union[str, Path]] = None,
    checkpoint_path: Optional[Union[str, Path]] = None,
) -> Tuple[np.ndarray, np.ndarray, Dict[str, Any]]:
    """
    Loads real held-out image predictions from `commfor-model-384-fp16` (clean split only).
    Never mixes perturbed copies of the same sample_id across folds.
    """
    ckpt = Path(checkpoint_path) if checkpoint_path else DEFAULT_IMAGE_WEIGHTS
    ckpt_sha = _resolve_checkpoint_sha256(ckpt)
    if not ckpt_sha:
        raise CalibrationDataError(f"Could not resolve SHA-256 for image checkpoint: {ckpt}")

    if predictions_file is not None:
        pred_path = Path(predictions_file)
        scores, labels, records = _load_predictions_generic(pred_path)
        dataset_name = f"heldout_predictions:{pred_path.name}"
    else:
        pred_path = DEFAULT_IMAGE_PREDICTIONS_CSV
        if not pred_path.is_file():
            raise CalibrationDataError(f"Missing real image predictions file: {pred_path}")

        scores_list: List[float] = []
        labels_list: List[int] = []
        records = []
        seen_ids = set()
        with pred_path.open("r", encoding="utf-8", newline="") as handle:
            for row in csv.DictReader(handle):
                if str(row.get("perturbation", "")).strip().lower() != "clean":
                    continue
                sid = str(row.get("sample_id", "")).strip()
                if sid and sid in seen_ids:
                    continue
                if sid:
                    seen_ids.add(sid)
                scores_list.append(float(np.clip(float(row["score"]), 0.0, 1.0)))
                labels_list.append(_parse_binary_label(row["label"]))
                records.append(row)

        if len(scores_list) < 10 or len(set(labels_list)) < 2:
            raise CalibrationDataError(
                f"Image clean predictions at {pred_path} insufficient (N={len(scores_list)})."
            )
        scores = np.asarray(scores_list, dtype=np.float64)
        labels = np.asarray(labels_list, dtype=np.int32)
        dataset_name = "web_heldout_clean_commfor_v1"

    return scores, labels, {
        "modality": "image",
        "detector": "image",
        "model_version": "commfor-model-384-fp16",
        "dataset": dataset_name,
        "source": "heldout_real",
        "checkpoint": _rel_str(ckpt),
        "checkpoint_name": ckpt.name,
        "checkpoint_sha256": ckpt_sha,
        "source_predictions_path": _rel_str(pred_path),
        "source_predictions_sha256": _file_sha256(pred_path),
        "total_samples": len(scores),
        "samples": records,
    }


# ==============================================================================
# 3. TEXT CALIBRATION DATASET (Desklib v1.01 As-Is & LoRA Candidate)
# ==============================================================================

def load_text_calibration_data(
    predictions_file: Optional[Union[str, Path]] = None,
    checkpoint_path: Optional[Union[str, Path]] = None,
    variant: str = "asis",
) -> Tuple[np.ndarray, np.ndarray, Dict[str, Any]]:
    """
    Loads real held-out text detector predictions for either:
      - `variant="asis"` (`detector_text@1.0.0-asis`, N=72 MAGE OOD predictions)
      - `variant="lora"` (`detector_text@1.1.0-lora-finetuned`, N=120 clean MAGE OOD predictions)
    """
    norm_variant = variant.strip().lower()
    if norm_variant not in {"asis", "lora"}:
        raise ValueError(f"Unsupported text variant '{variant}'; expected 'asis' or 'lora'.")

    base_ckpt = Path(checkpoint_path) if checkpoint_path else DEFAULT_TEXT_ASIS_WEIGHTS
    ckpt_sha = _resolve_checkpoint_sha256(base_ckpt)
    if not ckpt_sha:
        raise CalibrationDataError(f"Could not resolve SHA-256 for text base checkpoint: {base_ckpt}")

    adapter_sha = _resolve_checkpoint_sha256(DEFAULT_TEXT_LORA_ADAPTER) if norm_variant == "lora" else None

    if predictions_file is not None:
        pred_path = Path(predictions_file)
        scores, labels, records = _load_predictions_generic(pred_path)
        dataset_name = f"heldout_predictions:{pred_path.name}"
    elif norm_variant == "asis":
        pred_path = DEFAULT_TEXT_ASIS_PREDICTIONS_JSONL
        scores, labels, records = _load_predictions_generic(pred_path)
        dataset_name = "mage_ood_heldout_72"
    else:
        pred_path = DEFAULT_TEXT_LORA_PREDICTIONS_CSV
        if not pred_path.is_file():
            raise CalibrationDataError(f"Missing text LoRA robustness scores CSV: {pred_path}")
        scores_list: List[float] = []
        labels_list: List[int] = []
        records = []
        seen_ids = set()
        with pred_path.open("r", encoding="utf-8", newline="") as handle:
            for row in csv.DictReader(handle):
                if str(row.get("perturbation", "")).strip().lower() != "clean":
                    continue
                sid = str(row.get("sample_id", "")).strip()
                if sid and sid in seen_ids:
                    continue
                if sid:
                    seen_ids.add(sid)
                scores_list.append(float(np.clip(float(row["score"]), 0.0, 1.0)))
                labels_list.append(_parse_binary_label(row["label"]))
                records.append(row)
        if len(scores_list) < 10 or len(set(labels_list)) < 2:
            raise CalibrationDataError(
                f"Text LoRA clean predictions at {pred_path} insufficient (N={len(scores_list)})."
            )
        scores = np.asarray(scores_list, dtype=np.float64)
        labels = np.asarray(labels_list, dtype=np.int32)
        dataset_name = "mage_ood_clean_lora_120"

    model_ver = "desklib-v1.01-fp16" if norm_variant == "asis" else "desklib-v1.01-lora-finetuned-fp16"
    meta: Dict[str, Any] = {
        "modality": "text",
        "detector": "detector_text",
        "variant": norm_variant,
        "model_version": model_ver,
        "dataset": dataset_name,
        "source": "heldout_real",
        "checkpoint": _rel_str(base_ckpt),
        "checkpoint_name": base_ckpt.name,
        "checkpoint_sha256": ckpt_sha,
        "source_predictions_path": _rel_str(pred_path),
        "source_predictions_sha256": _file_sha256(pred_path),
        "total_samples": len(scores),
        "samples": records,
    }
    if adapter_sha:
        meta["adapter_path"] = _rel_str(DEFAULT_TEXT_LORA_ADAPTER)
        meta["adapter_sha256"] = adapter_sha
    return scores, labels, meta


# ==============================================================================
# 4. VIDEO CALIBRATION DATASET (EfficientNet-B0 DF40 1.3x-Crop)
# ==============================================================================

def load_video_calibration_data(
    checkpoint_path: Optional[Union[str, Path]] = None,
    predictions_file: Optional[Union[str, Path]] = None,
) -> Tuple[np.ndarray, np.ndarray, Dict[str, Any]]:
    """
    Loads real held-out video classifier scores for a specific checkpoint.

    When using the default `eval/reports/multimodal_ablation_results.csv` DF40
    1.3x-crop evaluation outputs, uses the balanced nominal condition
    (`condition == "nominal"`, N=20: 10 authentic / 10 manipulated face clips),
    since `low_light` and `no_face` degradations are already damped by
    capability manifest `condition_reliability` rules and `dubbed_audio`
    only alters the audio track.
    """
    ckpt = Path(checkpoint_path) if checkpoint_path else DEFAULT_VIDEO_CHECKPOINT
    if not ckpt.is_file():
        raise CalibrationDataError(f"Video checkpoint file not found: {ckpt}")
    ckpt_sha = _file_sha256(ckpt)

    if predictions_file is not None:
        pred_path = Path(predictions_file)
        scores, labels, records = _load_predictions_generic(
            pred_path,
            score_keys=("confidence", "score", "vc_raw", "raw_score"),
            label_keys=("visual_label", "label", "true_label", "y_true"),
        )
        dataset_name = f"heldout_predictions:{pred_path.name}"
    else:
        pred_path = DEFAULT_VIDEO_PREDICTIONS_CSV
        if not pred_path.is_file():
            raise CalibrationDataError(f"Missing real video ablation predictions CSV: {pred_path}")

        scores_list: List[float] = []
        labels_list: List[int] = []
        records = []
        with pred_path.open("r", encoding="utf-8", newline="") as handle:
            for row in csv.DictReader(handle):
                cond = str(row.get("condition", "")).strip().lower()
                if cond != "nominal":
                    continue
                visual_label = _parse_binary_label(row["true_label"])
                raw_score = float(np.clip(float(row["vc_raw"]), 0.0, 1.0))
                scores_list.append(raw_score)
                labels_list.append(visual_label)
                records.append(
                    {
                        "video_id": row.get("video_id"),
                        "condition": cond,
                        "visual_label": visual_label,
                        "vc_raw": raw_score,
                    }
                )

        if len(scores_list) < 10 or len(set(labels_list)) < 2:
            raise CalibrationDataError(
                f"Video predictions at {pred_path} yielded insufficient nominal samples (N={len(scores_list)})."
            )
        scores = np.asarray(scores_list, dtype=np.float64)
        labels = np.asarray(labels_list, dtype=np.int32)
        dataset_name = "multimodal_ablation_df40_nominal_heldout"

    return scores, labels, {
        "modality": "video",
        "detector": "video-classifier",
        "model_version": "efficientnet-b0-df40-v1.0",
        "checkpoint": _rel_str(ckpt),
        "checkpoint_name": ckpt.name,
        "checkpoint_sha256": ckpt_sha,
        "dataset": dataset_name,
        "source": "heldout_real",
        "source_predictions_path": _rel_str(pred_path),
        "source_predictions_sha256": _file_sha256(pred_path),
        "total_samples": len(scores),
        "samples": records,
    }


def get_calibration_dataset(
    modality: str,
    checkpoint_path: Optional[Union[str, Path]] = None,
    predictions_file: Optional[Union[str, Path]] = None,
    variant: str = "asis",
    save_audio_predictions_path: Optional[Union[str, Path]] = None,
) -> Tuple[np.ndarray, np.ndarray, Dict[str, Any]]:
    """Master factory loading real held-out calibration data for any modality."""
    mod = modality.strip().lower()
    if mod == "audio":
        return load_audio_calibration_data(
            predictions_file=predictions_file,
            checkpoint_path=checkpoint_path,
            save_predictions_path=save_audio_predictions_path,
        )
    elif mod == "image":
        return load_image_calibration_data(
            predictions_file=predictions_file,
            checkpoint_path=checkpoint_path,
        )
    elif mod == "text":
        return load_text_calibration_data(
            predictions_file=predictions_file,
            checkpoint_path=checkpoint_path,
            variant=variant,
        )
    elif mod == "text_lora":
        return load_text_calibration_data(
            predictions_file=predictions_file,
            checkpoint_path=checkpoint_path,
            variant="lora",
        )
    elif mod == "video":
        return load_video_calibration_data(
            checkpoint_path=checkpoint_path,
            predictions_file=predictions_file,
        )
    else:
        raise ValueError(
            f"Unknown modality '{modality}'. Expected: 'audio', 'image', 'text', 'text_lora', or 'video'."
        )
