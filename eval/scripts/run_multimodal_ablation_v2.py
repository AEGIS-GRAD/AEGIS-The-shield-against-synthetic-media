#!/usr/bin/env python3
"""
run_multimodal_ablation_v2.py
-----------------------------
Month 4 Week 3 Multimodal Ablation Study (real frozen models + optical rPPG gating).

Key upgrades over Month 3's run_multimodal_ablation.py:
  1. Resolves active frozen checkpoints and v2 held-out calibrators directly
     from model_registry/registry.json with SHA-256 verification.
  2. Measures real per-clip optical metadata (mean_luminance, face_ratio,
     duration_seconds, has_audio) directly from media — zero ground-truth
     condition labels are passed into inference, gating, or fusion.
  3. Invokes orchestrator/app/rppg_gate.py::evaluate_rppg_gate() so optically
     ineligible clips return status="not_applicable" with 0 ms latency and
     0.0 weight instead of noisy neutral/zero-BPM readings.
  4. Uses production tiered manifest weights and rules loaded from
     capability_manifests/*.json (1.5 / 0.45 / 1.2 / 1.2), enforces
     cannot_solely_certify_synthetic for secondary_proxy (rPPG), and optionally
     cross-checks C8 against the production deterministic JudgeAgent.
  5. Writes fresh Month 4 outputs (leaving Month 3 reports untouched):
       - eval/reports/multimodal_ablation_v2_results.csv
       - eval/reports/multimodal_ablation_v2_summary.json
       - eval/reports/multimodal_ablation_v2_report.md
"""
from __future__ import annotations

import argparse
import csv
import hashlib
import importlib.util
import json
import logging
import math
import os
import shutil
import subprocess
import sys
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

import numpy as np

REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from debate.calibration import CalibratorRegistry, LoadedCalibrator
from orchestrator.app.rppg_gate import evaluate_rppg_gate

DEFAULT_REGISTRY_PATH = REPO_ROOT / "model_registry" / "registry.json"
DEFAULT_MANIFESTS_DIR = REPO_ROOT / "capability_manifests"
DEFAULT_DATASET_MANIFEST = REPO_ROOT / "eval" / "data" / "multimodal_ablation_v2_set" / "manifest.json"
REPORTS_DIR = REPO_ROOT / "eval" / "reports"
DEFAULT_CSV_OUT = REPORTS_DIR / "multimodal_ablation_v2_results.csv"
DEFAULT_JSON_OUT = REPORTS_DIR / "multimodal_ablation_v2_summary.json"
DEFAULT_REPORT_OUT = REPORTS_DIR / "multimodal_ablation_v2_report.md"
DEFAULT_MONTH3_CSV = REPORTS_DIR / "multimodal_ablation_results.csv"

DETECTOR_MANIFEST_MAP: Dict[str, str] = {
    "video_classifier": "video-classifier",
    "rppg": "rppg",
    "rppg_ungated": "rppg",
    "syncnet": "syncnet",
    "aasist": "aasist",
}

COMBINATION_SPECS: Dict[str, List[str]] = {
    "C1_video_alone": ["video_classifier"],
    "C2_video_rppg": ["video_classifier", "rppg"],
    "C3_video_syncnet": ["video_classifier", "syncnet"],
    "C4_video_audio": ["video_classifier", "aasist"],
    "C5_video_rppg_syncnet": ["video_classifier", "rppg", "syncnet"],
    "C6_video_rppg_audio": ["video_classifier", "rppg", "aasist"],
    "C7_video_syncnet_audio": ["video_classifier", "syncnet", "aasist"],
    "C8_all_four": ["video_classifier", "rppg", "syncnet", "aasist"],
}

UNGATED_COMPARISON_SPECS: Dict[str, List[str]] = {
    "C2_ungated_video_rppg": ["video_classifier", "rppg_ungated"],
    "C8_ungated_all_four": ["video_classifier", "rppg_ungated", "syncnet", "aasist"],
}

SYNTHETIC_THRESHOLD = 0.65
AUTHENTIC_THRESHOLD = 0.35
RPPG_MIN_VALID_BPM = 40.0
RPPG_MAX_VALID_BPM = 180.0
SECONDARY_SYNTHETIC_CAP = 0.6499

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
logger = logging.getLogger("multimodal_ablation_v2")


# ==============================================================================
# Provenance, Registry, Manifest, and Calibrator Loaders
# ==============================================================================
def load_module_from_path(module_name: str, file_path: Path):
    """Dynamically imports a detector module without namespace collisions."""
    spec = importlib.util.spec_from_file_location(module_name, str(file_path))
    if spec is None or spec.loader is None:
        raise ImportError(f"Cannot load module {module_name} from {file_path}")
    mod = importlib.util.module_from_spec(spec)
    sys.modules[module_name] = mod
    spec.loader.exec_module(mod)
    return mod


def compute_sha256(file_path: Path) -> str:
    digest = hashlib.sha256()
    with open(file_path, "rb") as handle:
        while True:
            chunk = handle.read(1024 * 1024)
            if not chunk:
                break
            digest.update(chunk)
    return digest.hexdigest().lower()


def verify_sha256(
    file_path: Path,
    expected_sha256: str,
    *,
    allow_eol_normalization: bool = False,
) -> str:
    """Fail-closed SHA-256 verification for model checkpoints and calibrators."""
    if not file_path.is_file():
        raise FileNotFoundError(f"Required artifact not found: {file_path}")
    actual = compute_sha256(file_path)
    expected = expected_sha256.strip().lower()
    if actual == expected:
        return actual
    if allow_eol_normalization:
        raw = file_path.read_bytes()
        lf_bytes = raw.replace(b"\r\n", b"\n")
        lf_sha = hashlib.sha256(lf_bytes).hexdigest().lower()
        crlf_sha = hashlib.sha256(lf_bytes.replace(b"\n", b"\r\n")).hexdigest().lower()
        if expected in (lf_sha, crlf_sha):
            logger.info(
                "SHA-256 matched %s after cross-OS Git EOL normalization (raw=%s..., expected=%s...)",
                file_path.name,
                actual[:12],
                expected[:12],
            )
            return expected
    raise RuntimeError(
        f"SHA-256 integrity mismatch for {file_path}: expected {expected}, got {actual}"
    )


def load_frozen_registry_config(
    registry_path: Path = DEFAULT_REGISTRY_PATH,
    repo_root: Path = REPO_ROOT,
) -> Dict[str, Dict[str, Any]]:
    """Loads active frozen video-classifier and aasist specs from model_registry/registry.json."""
    if not registry_path.is_file():
        raise FileNotFoundError(f"Model registry not found: {registry_path}")
    data = json.loads(registry_path.read_text(encoding="utf-8"))
    active = data.get("active") or {}
    entries = data.get("entries") or {}

    resolved: Dict[str, Dict[str, Any]] = {}
    for det_name in ("video-classifier", "aasist"):
        entry_id = active.get(det_name)
        if not entry_id or entry_id not in entries:
            raise KeyError(f"Active registry entry missing for '{det_name}' in {registry_path}")
        entry = entries[entry_id]
        ckpt = entry.get("checkpoint") or {}
        cal = entry.get("calibration") or {}
        ckpt_rel = str(ckpt.get("path") or "")
        cal_rel = str(cal.get("path") or "")
        if not ckpt_rel or not cal_rel:
            raise ValueError(f"Registry entry '{entry_id}' lacks checkpoint.path or calibration.path")
        resolved[det_name] = {
            "entry_id": entry_id,
            "detector_name": det_name,
            "version": entry.get("version"),
            "model_version": str(entry.get("model_version") or ""),
            "checkpoint_path": repo_root / ckpt_rel,
            "checkpoint_rel_path": ckpt_rel,
            "checkpoint_sha256": str(ckpt.get("sha256") or ""),
            "calibration_path": repo_root / cal_rel,
            "calibration_rel_path": cal_rel,
            "calibration_sha256": str(cal.get("sha256") or ""),
            "calibration_version": str(cal.get("version") or ""),
            "calibration_type": str(cal.get("calibrator_type") or ""),
            "load_config": dict(ckpt.get("load_config") or {}),
        }
    return resolved


def load_capability_manifests(
    manifests_dir: Path = DEFAULT_MANIFESTS_DIR,
) -> Dict[str, Dict[str, Any]]:
    """Loads production capability manifests for the 4 video ablation detectors."""
    required = ("video-classifier", "rppg", "syncnet", "aasist")
    manifests: Dict[str, Dict[str, Any]] = {}
    for name in required:
        path = manifests_dir / f"{name}.json"
        if not path.is_file():
            raise FileNotFoundError(f"Capability manifest not found: {path}")
        data = json.loads(path.read_text(encoding="utf-8"))
        manifests[name] = {
            "detector_name": str(data.get("detector_name") or name),
            "version": str(data.get("version") or ""),
            "authority_tier": str(data.get("authority_tier") or "primary"),
            "base_reliability_weight": float(data["base_reliability_weight"]),
            "cannot_solely_certify_synthetic": bool(
                data.get(
                    "cannot_solely_certify_synthetic",
                    data.get("authority_tier") == "secondary_proxy",
                )
            ),
            "condition_reliability": dict(data.get("condition_reliability") or {}),
        }
    return manifests


def load_v2_calibrator(
    cal_path: Path,
    expected_sha256: Optional[str] = None,
) -> LoadedCalibrator:
    """Loads a held-out v2 calibrator JSON via CalibratorRegistry and rejects placeholders."""
    if expected_sha256:
        verify_sha256(cal_path, expected_sha256, allow_eol_normalization=True)
    cal = CalibratorRegistry.load_file(cal_path)
    if cal.is_placeholder_synthetic:
        raise ValueError(f"Refusing to load synthetic placeholder calibrator: {cal_path}")
    return cal


# ==============================================================================
# Real Optical Measurement & rPPG Optical Gate
# ==============================================================================
def _probe_has_audio(video_path: Path) -> Optional[bool]:
    """Probes whether the container has an audio stream via ffprobe if available."""
    ffprobe_bin = shutil.which("ffprobe")
    if not ffprobe_bin:
        return None
    cmd = [
        ffprobe_bin,
        "-v",
        "error",
        "-select_streams",
        "a",
        "-show_entries",
        "stream=index",
        "-of",
        "csv=p=0",
        str(video_path),
    ]
    try:
        res = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, timeout=10, check=False)
        if res.returncode != 0:
            return None
        return bool(res.stdout.strip())
    except Exception:
        return None


def _detect_face_in_rgb(
    frame_rgb: np.ndarray,
    face_detector: Any = None,
    haar_cascade: Any = None,
) -> bool:
    """Returns True if at least one face bounding box is detected in frame_rgb."""
    if face_detector is not None and hasattr(face_detector, "detect"):
        try:
            boxes, _ = face_detector.detect(frame_rgb)
            return boxes is not None and len(boxes) > 0
        except Exception:
            pass
    if haar_cascade is not None:
        try:
            import cv2

            gray = cv2.cvtColor(frame_rgb, cv2.COLOR_RGB2GRAY)
            faces = haar_cascade.detectMultiScale(gray, scaleFactor=1.1, minNeighbors=4, minSize=(36, 36))
            return faces is not None and len(faces) > 0
        except Exception:
            return False
    return False


def measure_clip_optics(
    video_path: Path,
    face_detector: Any = None,
    sample_frames: int = 12,
    has_audio: Optional[bool] = None,
) -> Dict[str, Any]:
    """Measures real clip optical properties without consulting any ground-truth label."""
    import cv2

    cap = cv2.VideoCapture(str(video_path))
    if not cap.isOpened():
        raise ValueError(f"Could not open video file for optical measurement: {video_path}")

    haar_cascade = None
    if face_detector is None:
        cascade_path = Path(cv2.data.haarcascades) / "haarcascade_frontalface_default.xml"
        if cascade_path.is_file():
            cascade = cv2.CascadeClassifier(str(cascade_path))
            if not cascade.empty():
                haar_cascade = cascade

    try:
        fps = float(cap.get(cv2.CAP_PROP_FPS) or 0.0)
        if fps <= 0.0:
            fps = 30.0
        total_frames = int(cap.get(cv2.CAP_PROP_FRAME_COUNT) or 0)
        duration_seconds = round(total_frames / fps, 4) if total_frames > 0 else 0.0

        n_samples = max(1, int(sample_frames))
        if total_frames > 0:
            target_indices = sorted(
                {int(round(i * max(total_frames - 1, 0) / max(n_samples - 1, 1))) for i in range(n_samples)}
            )
        else:
            target_indices = list(range(n_samples))

        lumas: List[float] = []
        face_hits = 0
        frames_read = 0

        for idx in target_indices:
            if total_frames > 0:
                cap.set(cv2.CAP_PROP_POS_FRAMES, idx)
            ok, frame_bgr = cap.read()
            if not ok or frame_bgr is None:
                continue
            gray = cv2.cvtColor(frame_bgr, cv2.COLOR_BGR2GRAY)
            lumas.append(float(np.mean(gray)))
            frame_rgb = cv2.cvtColor(frame_bgr, cv2.COLOR_BGR2RGB)
            if _detect_face_in_rgb(frame_rgb, face_detector=face_detector, haar_cascade=haar_cascade):
                face_hits += 1
            frames_read += 1

        if duration_seconds <= 0.0 and frames_read > 0:
            duration_seconds = round(frames_read / fps, 4)
    finally:
        cap.release()

    mean_luminance = round(float(np.mean(lumas)), 3) if lumas else 0.0
    face_ratio = round(face_hits / frames_read, 4) if frames_read > 0 else 0.0
    audio_flag = has_audio if has_audio is not None else _probe_has_audio(Path(video_path))

    return {
        "modality": "video",
        "mean_luminance": mean_luminance,
        "face_ratio": face_ratio,
        "face_detected": face_ratio > 0.0,
        "duration_seconds": duration_seconds,
        "fps": round(fps, 3),
        "frame_count": total_frames if total_frames > 0 else frames_read,
        "sampled_frames": frames_read,
        "has_audio": audio_flag,
    }


def apply_rppg_optical_gate(optics: Dict[str, Any]) -> Tuple[bool, Optional[str], List[str]]:
    """Delegates deterministically to orchestrator/app/rppg_gate.py::evaluate_rppg_gate."""
    return evaluate_rppg_gate(optics)


def is_rppg_output_invalid(rppg_res: Dict[str, Any]) -> bool:
    """Returns True when an executed rPPG result is invalid/broken/neutral-zero-BPM."""
    status = str(rppg_res.get("status") or "")
    if status != "ok":
        return True
    raw_score = rppg_res.get("raw_score")
    if raw_score is None:
        return True
    try:
        score_f = float(raw_score)
        bpm_f = float(rppg_res.get("bpm", 0.0))
    except (TypeError, ValueError):
        return True
    if math.isnan(score_f) or math.isnan(bpm_f):
        return True
    if abs(score_f - 0.5) < 1e-6 and bpm_f == 0.0:
        return True
    if bpm_f <= 0.0 or bpm_f < RPPG_MIN_VALID_BPM or bpm_f > RPPG_MAX_VALID_BPM:
        return True
    return False


def classify_rppg_outcome(
    gated_res: Dict[str, Any],
    ungated_res: Optional[Dict[str, Any]] = None,
) -> Dict[str, bool]:
    """Separates pre-gate invalid readings, gate-skipped clips, and post-gate invalid readings."""
    gated_skipped = str(gated_res.get("status") or "") == "not_applicable"
    post_gate_invalid = (not gated_skipped) and is_rppg_output_invalid(gated_res)
    if ungated_res is not None:
        ungated_invalid = is_rppg_output_invalid(ungated_res)
    else:
        ungated_invalid = post_gate_invalid
    return {
        "ungated_invalid": bool(ungated_invalid),
        "gated_skipped": bool(gated_skipped),
        "post_gate_invalid": bool(post_gate_invalid),
    }


# ==============================================================================
# Production Tiered Manifest Fusion & Optional JudgeAgent Cross-Check
# ==============================================================================
def _shrink_toward_neutral(prob: float, factor: float) -> float:
    f = max(0.0, min(1.0, float(factor)))
    return max(0.0, min(1.0, 0.5 + (float(prob) - 0.5) * f))


def _clamp01(value: float) -> float:
    return max(0.0, min(1.0, float(value)))


def compute_detector_effective_weight(
    detector_key: str,
    det_res: Dict[str, Any],
    optics: Dict[str, Any],
    manifests: Dict[str, Dict[str, Any]],
) -> Tuple[float, float, str, bool]:
    """Computes (effective_weight, adjusted_score, authority_tier, cannot_solely_certify)."""
    manifest_key = DETECTOR_MANIFEST_MAP.get(detector_key, detector_key)
    manifest = manifests[manifest_key]
    authority_tier = str(manifest["authority_tier"])
    base_weight = float(manifest["base_reliability_weight"])
    cannot_sole = bool(manifest["cannot_solely_certify_synthetic"])
    rules: Dict[str, Any] = manifest.get("condition_reliability") or {}

    status = str(det_res.get("status") or "")
    raw_cal = det_res.get("calibrated_score")
    if status != "ok" or raw_cal is None:
        return 0.0, 0.5, authority_tier, cannot_sole

    score = _clamp01(float(raw_cal))
    lum = optics.get("mean_luminance")
    dur = optics.get("duration_seconds")
    face_ratio = optics.get("face_ratio")
    if face_ratio is None and optics.get("face_detected") is False:
        face_ratio = 0.0
    has_audio = optics.get("has_audio")

    weight_mult = 1.0
    conf_damp = 1.0

    if manifest_key == "video-classifier":
        if face_ratio is not None and float(face_ratio) <= 0.0:
            return 0.0, 0.5, authority_tier, cannot_sole
        if lum is not None:
            lum_f = float(lum)
            if lum_f < 18.0:
                r = rules.get("severe_dark_lum_lt_18") or {}
                weight_mult *= float(r.get("weight_multiplier", 0.35))
                conf_damp = min(conf_damp, float(r.get("confidence_damping", 0.5)))
            elif lum_f < 40.0:
                r = rules.get("low_light_lum_lt_40") or {}
                weight_mult *= float(r.get("weight_multiplier", 0.65))
                conf_damp = min(conf_damp, float(r.get("confidence_damping", 0.8)))
        if dur is not None and float(dur) < 2.0:
            r = rules.get("short_clip_lt_2s") or {}
            weight_mult *= float(r.get("weight_multiplier", 0.55))
            conf_damp = min(conf_damp, float(r.get("confidence_damping", 0.7)))

    elif manifest_key == "aasist":
        # Acoustic detector: invariant to lighting and face presence.
        if has_audio is False:
            return 0.0, 0.5, authority_tier, cannot_sole
        if dur is not None:
            dur_f = float(dur)
            if dur_f < 1.0:
                return 0.0, 0.5, authority_tier, cannot_sole
            if dur_f < 2.0:
                r = rules.get("short_audio_1s_to_2s") or {}
                weight_mult *= float(r.get("weight_multiplier", 0.5))
                conf_damp = min(conf_damp, float(r.get("confidence_damping", 0.8)))

    elif manifest_key == "syncnet":
        if face_ratio is not None and float(face_ratio) <= 0.0:
            return 0.0, 0.5, authority_tier, cannot_sole
        if has_audio is False:
            return 0.0, 0.5, authority_tier, cannot_sole
        if lum is not None:
            lum_f = float(lum)
            if lum_f < 18.0:
                return 0.0, 0.5, authority_tier, cannot_sole
            if lum_f < 40.0:
                weight_mult *= 0.5
                conf_damp = min(conf_damp, 0.75)

    elif manifest_key == "rppg":
        if dur is not None and float(dur) < 2.0:
            return 0.0, 0.5, authority_tier, cannot_sole
        nominal_r = rules.get("nominal") or {}
        conf_damp = float(nominal_r.get("confidence_damping", 0.9))
        if lum is not None:
            lum_f = float(lum)
            if lum_f < 18.0:
                r = rules.get("severe_dark_lum_lt_18") or {}
                weight_mult *= float(r.get("weight_multiplier", 0.15))
                conf_damp = min(conf_damp, float(r.get("confidence_damping", 0.15)))
            elif lum_f < 40.0:
                r = rules.get("dim_light_18_to_40") or {}
                weight_mult *= float(r.get("weight_multiplier", 0.45))
                conf_damp = min(conf_damp, float(r.get("confidence_damping", 0.35)))
        if dur is not None and 2.0 <= float(dur) < 5.0:
            r = rules.get("marginal_duration_2s_to_5s") or {}
            weight_mult *= float(r.get("weight_multiplier", 0.55))
            conf_damp = min(conf_damp, float(r.get("confidence_damping", 0.6)))
        bpm_val = float(det_res.get("bpm", 0.0) or 0.0)
        if bpm_val < RPPG_MIN_VALID_BPM or bpm_val > RPPG_MAX_VALID_BPM:
            r = rules.get("invalid_or_zero_bpm") or {}
            weight_mult *= float(r.get("weight_multiplier", 0.35))
            conf_damp = min(conf_damp, float(r.get("confidence_damping", 0.3)))

    effective_weight = base_weight * weight_mult
    adjusted_score = _shrink_toward_neutral(score, conf_damp)
    return effective_weight, adjusted_score, authority_tier, cannot_sole


def fuse_combination_tiered(
    raw_results: Dict[str, Any],
    combo_detectors: Sequence[str],
    optics: Dict[str, Any],
    manifests: Dict[str, Dict[str, Any]],
) -> Dict[str, Any]:
    """Tiered manifest fusion with AEGIS Precedence Rules 3, 5, and 6."""
    active_info: Dict[str, Dict[str, Any]] = {}
    total_latency = 0

    for det_key in combo_detectors:
        res = raw_results.get(det_key)
        if res is None:
            continue
        total_latency += int(res.get("latency_ms", 0) or 0)
        eff_w, adj_s, tier, cannot_sole = compute_detector_effective_weight(
            det_key, res, optics, manifests
        )
        if eff_w > 0.0 and str(res.get("status") or "") == "ok":
            active_info[det_key] = {
                "weight": eff_w,
                "score": adj_s,
                "tier": tier,
                "cannot_sole": cannot_sole,
            }

    # Precedence Rule 3: Face-Swap Pulse Preservation
    rppg_key = "rppg" if "rppg" in active_info else ("rppg_ungated" if "rppg_ungated" in active_info else None)
    vc_info = active_info.get("video_classifier")
    aa_info = active_info.get("aasist")
    rp_info = active_info.get(rppg_key) if rppg_key else None

    applied_rules: List[str] = []
    if vc_info and rp_info and vc_info["score"] >= 0.70 and rp_info["score"] <= 0.35:
        rp_info["weight"] *= 0.20
        applied_rules.append("rule_3_face_swap")

    # Precedence Rule 5: Synthetic Voice / Audio Clone Injection
    if aa_info and aa_info["score"] >= 0.70:
        if vc_info and vc_info["score"] <= 0.35:
            vc_info["weight"] *= 0.25
            applied_rules.append("rule_5_voice_clone")
            if rp_info and rp_info["score"] <= 0.35:
                rp_info["weight"] *= 0.25

    # Precedence Rule 6: Visual Tampering Over Authentic Audio
    if vc_info and aa_info and vc_info["score"] >= 0.70 and aa_info["score"] <= 0.35:
        aa_info["weight"] *= 0.25
        applied_rules.append("rule_6_visual_tampering")

    total_weight = sum(info["weight"] for info in active_info.values())
    primary_usable = sum(1 for info in active_info.values() if info["tier"] == "primary")
    secondary_only = primary_usable == 0 and len(active_info) > 0 and all(
        info["cannot_sole"] for info in active_info.values()
    )

    if total_weight > 0.0:
        fused_score = sum(info["score"] * info["weight"] for info in active_info.values()) / total_weight
    else:
        fused_score = 0.5

    fused_score = _clamp01(fused_score)
    if secondary_only and fused_score > SECONDARY_SYNTHETIC_CAP:
        fused_score = SECONDARY_SYNTHETIC_CAP
        applied_rules.append("cannot_solely_certify_synthetic")

    if fused_score >= SYNTHETIC_THRESHOLD:
        verdict = "SYNTHETIC"
    elif fused_score <= AUTHENTIC_THRESHOLD:
        verdict = "AUTHENTIC"
    else:
        verdict = "UNCERTAIN"

    return {
        "score": round(fused_score, 4),
        "verdict": verdict,
        "latency_ms": total_latency,
        "num_usable_detectors": len(active_info),
        "num_primary_usable": primary_usable,
        "applied_rules": applied_rules,
    }


def evaluate_with_production_judge(
    raw_results: Dict[str, Any],
    optics: Dict[str, Any],
    clip_id: str,
    judge_agent: Any,
    registry_config: Optional[Dict[str, Dict[str, Any]]] = None,
) -> Dict[str, Any]:
    """Cross-checks the C8 gated combination using the production deterministic JudgeAgent."""
    from debate.schemas import OperatingConditions

    vc_mv = (
        registry_config["video-classifier"]["model_version"]
        if registry_config and "video-classifier" in registry_config
        else "efficientnet-b0-df40-hardneg-v2.1"
    )
    aa_mv = (
        registry_config["aasist"]["model_version"]
        if registry_config and "aasist" in registry_config
        else "aasist-v1.0"
    )

    raw_payloads: Dict[str, Optional[Dict[str, Any]]] = {}

    vc = raw_results.get("video_classifier") or {}
    if vc.get("status") == "ok" and vc.get("raw_score") is not None:
        raw_payloads["video-classifier"] = {
            "job_id": clip_id,
            "confidence": float(vc["raw_score"]),
            "raw_score": float(vc["raw_score"]),
            "latency_ms": int(vc.get("latency_ms", 0)),
            "model_version": vc_mv,
            "evidence": {"claim": "DF40 v2.1 spatial frame analysis", "flags": []},
        }
    else:
        raw_payloads["video-classifier"] = None

    rp = raw_results.get("rppg") or {}
    rp_flags = list(rp.get("optical_flags") or [])
    if rp.get("status") == "not_applicable":
        raw_payloads["rppg"] = {
            "job_id": clip_id,
            "status": "not_applicable",
            "confidence": 0.5,
            "raw_score": None,
            "latency_ms": 0,
            "model_version": "rppg-gate",
            "evidence": {
                "claim": str(rp.get("gate_reason") or "rPPG optical gate skipped"),
                "flags": ["not_applicable", *rp_flags],
            },
        }
    elif rp.get("status") == "ok" and rp.get("raw_score") is not None:
        rp_score = float(rp["raw_score"])
        rp_verdict = "synthetic" if rp_score >= 0.65 else ("authentic" if rp_score <= 0.35 else "inconclusive")
        raw_payloads["rppg"] = {
            "job_id": clip_id,
            "confidence": round(abs(rp_score - 0.5) * 2.0, 4),
            "score": rp_score,
            "raw_score": rp_score,
            "verdict": rp_verdict,
            "estimated_bpm": float(rp.get("bpm", 0.0)),
            "input_quality": 1.0,
            "latency_ms": int(rp.get("latency_ms", 0)),
            "model_version": "rppg-toolbox-physnet-v1",
            "evidence": {"claim": "CHROM physiological pulse analysis", "flags": []},
        }
    else:
        raw_payloads["rppg"] = None

    sy = raw_results.get("syncnet") or {}
    if sy.get("status") == "ok" and sy.get("raw_score") is not None:
        raw_payloads["syncnet"] = {
            "job_id": clip_id,
            "confidence": float(sy["raw_score"]),
            "raw_score": float(sy["raw_score"]),
            "latency_ms": int(sy.get("latency_ms", 0)),
            "model_version": "syncnet-v1",
            "evidence": {"claim": "SyncNet lip-sync offset analysis", "flags": []},
        }
    else:
        raw_payloads["syncnet"] = None

    aa = raw_results.get("aasist") or {}
    if aa.get("status") == "ok" and aa.get("raw_score") is not None:
        raw_payloads["aasist"] = {
            "job_id": clip_id,
            "confidence": float(aa["raw_score"]),
            "raw_score": float(aa["raw_score"]),
            "latency_ms": int(aa.get("latency_ms", 0)),
            "model_version": aa_mv,
            "evidence": {"claim": "AASIST spectro-temporal audio analysis", "flags": []},
        }
    else:
        raw_payloads["aasist"] = None

    _, _, computed_flags = apply_rppg_optical_gate(optics)
    optical_flags = rp_flags if rp.get("status") == "not_applicable" else computed_flags
    conditions = OperatingConditions(
        duration_seconds=optics.get("duration_seconds"),
        mean_luminance=optics.get("mean_luminance"),
        face_detected=bool(optics.get("face_detected", True)),
        audio_present=bool(optics.get("has_audio", True)) if optics.get("has_audio") is not None else True,
        face_ratio=optics.get("face_ratio"),
        optical_flags=optical_flags,
    )
    report = judge_agent.judge_file(raw_responses=raw_payloads, conditions=conditions, job_id=clip_id)
    return {
        "score": round(float(report.verdict.calibrated_score), 4),
        "verdict": str(report.verdict.final_verdict.value),
        "mode": str(report.verdict.arbitration_mode),
    }


# ==============================================================================
# Real Detector Suite (Lazy-Loaded for GPU/Colab Execution)
# ==============================================================================
class MultimodalDetectorSuiteV2:
    """Runs the 4 frozen real detectors using measured optical gating and v2 calibrators."""

    def __init__(
        self,
        device: Optional[str] = None,
        registry_path: Path = DEFAULT_REGISTRY_PATH,
        manifests_dir: Path = DEFAULT_MANIFESTS_DIR,
    ):
        import torch

        self.torch = torch
        self.device = torch.device(device or ("cuda" if torch.cuda.is_available() else "cpu"))
        logger.info("Initializing MultimodalDetectorSuiteV2 on device: %s", self.device)

        self.registry_config = load_frozen_registry_config(registry_path=registry_path, repo_root=REPO_ROOT)
        self.manifests = load_capability_manifests(manifests_dir=manifests_dir)

        # 1. Frozen Video Classifier (from model_registry/registry.json)
        vc_cfg = self.registry_config["video-classifier"]
        verify_sha256(vc_cfg["checkpoint_path"], vc_cfg["checkpoint_sha256"])
        vc_dir = REPO_ROOT / "detectors" / "video-classifier"
        self.vc_infer = load_module_from_path("vc_infer_v2", vc_dir / "infer.py")
        self.vc_prep_mod = load_module_from_path("vc_prep_v2", vc_dir / "preprocess.py")
        self.video_model = self.vc_infer.load_model(
            checkpoint_path=vc_cfg["checkpoint_path"],
            device=str(self.device),
        )
        self.video_preprocessor = self.vc_prep_mod.VideoPreprocessor(
            target_size=(224, 224),
            device=str(self.device),
        )
        self.video_calibrator = load_v2_calibrator(
            vc_cfg["calibration_path"], expected_sha256=vc_cfg["calibration_sha256"]
        )

        # 2. Frozen AASIST Audio Classifier (from model_registry/registry.json)
        aa_cfg = self.registry_config["aasist"]
        verify_sha256(aa_cfg["checkpoint_path"], aa_cfg["checkpoint_sha256"])
        aasist_dir = REPO_ROOT / "detectors" / "aasist"
        if str(aasist_dir) not in sys.path:
            sys.path.insert(0, str(aasist_dir))
        self.aasist_arch = load_module_from_path("aasist_arch_v2", aasist_dir / "models" / "AASIST.py")
        self.aasist_prep = load_module_from_path("aasist_prep_v2", aasist_dir / "preprocessing.py")
        self.aasist_cls = load_module_from_path("aasist_cls_v2", aasist_dir / "class_mapping.py")
        aasist_config = {
            "architecture": "AASIST",
            "nb_samp": 64600,
            "first_conv": 128,
            "filts": [70, [1, 32], [32, 32], [32, 64], [64, 64]],
            "gat_dims": [64, 32],
            "pool_ratios": [0.5, 0.7, 0.5, 0.5],
            "temperatures": [2.0, 2.0, 100.0, 100.0],
        }
        self.aasist_model = self.aasist_arch.Model(aasist_config)
        self.aasist_model.load_state_dict(
            torch.load(str(aa_cfg["checkpoint_path"]), map_location=self.device, weights_only=True)
        )
        self.aasist_model.to(self.device)
        self.aasist_model.eval()
        self.audio_calibrator = load_v2_calibrator(
            aa_cfg["calibration_path"], expected_sha256=aa_cfg["calibration_sha256"]
        )

        # 3. SyncNet Lip-Sync Classifier
        sync_dir = REPO_ROOT / "detectors" / "syncnet"
        if str(sync_dir) not in sys.path:
            sys.path.insert(0, str(sync_dir))
        self.sync_prep_mod = load_module_from_path("sync_prep_v2", sync_dir / "preprocess.py")
        self.sync_infer_mod = load_module_from_path("sync_infer_v2", sync_dir / "infer.py")
        self.sync_prep = self.sync_prep_mod.SyncNetPreprocessor(device=self.device)
        self.sync_infer = self.sync_infer_mod.SyncNetInference(device=self.device)
        self.ffmpeg_bin = self.sync_prep_mod.find_ffmpeg_path()

        # 4. rPPG Pulse Extraction
        rppg_dir = REPO_ROOT / "detectors" / "rppg"
        self.rppg_prep_mod = load_module_from_path("rppg_prep_v2", rppg_dir / "preprocess.py")
        self.rppg_ext_mod = load_module_from_path("rppg_ext_v2", rppg_dir / "rppg_extract.py")
        self.rppg_prep = self.rppg_prep_mod.RppgPreprocessor()

    def run_video_classifier(self, video_path: str, optics: Dict[str, Any]) -> Dict[str, Any]:
        t0 = time.perf_counter()
        try:
            if float(optics.get("face_ratio", 0.0)) <= 0.0:
                lat = int((time.perf_counter() - t0) * 1000)
                return {"status": "no_face", "raw_score": None, "calibrated_score": None, "latency_ms": lat}

            raw_frames = self.video_preprocessor.extract_frames(video_path, sample_n=8)
            if not raw_frames:
                lat = int((time.perf_counter() - t0) * 1000)
                return {"status": "failed", "raw_score": None, "calibrated_score": None, "latency_ms": lat}

            scores: List[float] = []
            for frame in raw_frames:
                crop = self.video_preprocessor.crop_face(frame)
                norm_tensor = self.video_preprocessor.normalize_frame(crop)
                if not hasattr(norm_tensor, "to"):
                    norm_tensor = self.torch.from_numpy(norm_tensor)
                norm_tensor = norm_tensor.to(self.device)
                scores.append(float(self.vc_infer.predict_frame(self.video_model, norm_tensor)))

            raw_score = _clamp01(float(self.vc_infer.aggregate_scores(scores)))
            cal_score = _clamp01(float(self.video_calibrator.predict(raw_score)))
            lat = int((time.perf_counter() - t0) * 1000)
            return {"status": "ok", "raw_score": raw_score, "calibrated_score": cal_score, "latency_ms": lat}
        except Exception as exc:
            lat = int((time.perf_counter() - t0) * 1000)
            logger.warning("Video classifier failed on %s: %s", video_path, exc)
            return {"status": "failed", "raw_score": None, "calibrated_score": None, "latency_ms": lat}

    def _run_rppg_core(self, video_path: str, optics: Dict[str, Any]) -> Dict[str, Any]:
        t0 = time.perf_counter()
        try:
            rgb_signals, fps, meta = self.rppg_prep.preprocess_video(video_path)
            if meta.get("guardrail_triggered", False):
                lat = int((time.perf_counter() - t0) * 1000)
                return {
                    "status": "guardrail_triggered",
                    "raw_score": 0.5,
                    "calibrated_score": 0.5,
                    "bpm": 0.0,
                    "latency_ms": lat,
                    "optical_flags": [],
                    "gate_reason": None,
                }
            lum = optics.get("mean_luminance")
            lum_factor = float(meta.get("luminance_confidence_factor", 1.0))
            denoise = (lum is not None and float(lum) < 40.0) or lum_factor < 1.0
            pulse = self.rppg_ext_mod.extract_pulse_signal(rgb_signals, fps, denoise=denoise)
            try:
                bpm = float(self.rppg_ext_mod.estimate_heart_rate(pulse, fps))
            except Exception:
                bpm = 0.0
            quality = float(self.rppg_ext_mod.signal_quality_score(pulse, fps=fps))
            raw_score = _clamp01(1.0 - quality)
            lat = int((time.perf_counter() - t0) * 1000)
            return {
                "status": "ok",
                "raw_score": raw_score,
                "calibrated_score": raw_score,
                "bpm": bpm,
                "latency_ms": lat,
                "optical_flags": [],
                "gate_reason": None,
            }
        except Exception as exc:
            lat = int((time.perf_counter() - t0) * 1000)
            logger.warning("rPPG failed on %s: %s", video_path, exc)
            return {
                "status": "failed",
                "raw_score": 0.5,
                "calibrated_score": 0.5,
                "bpm": 0.0,
                "latency_ms": lat,
                "optical_flags": [],
                "gate_reason": None,
            }

    def run_syncnet(self, video_path: str, optics: Dict[str, Any]) -> Dict[str, Any]:
        t0 = time.perf_counter()
        try:
            if float(optics.get("face_ratio", 0.0)) <= 0.0:
                lat = int((time.perf_counter() - t0) * 1000)
                return {"status": "no_face_roi", "raw_score": None, "calibrated_score": None, "offset": 0, "latency_ms": lat}
            if float(optics.get("mean_luminance", 255.0)) < 18.0:
                lat = int((time.perf_counter() - t0) * 1000)
                return {"status": "not_applicable", "raw_score": None, "calibrated_score": None, "offset": 0, "latency_ms": lat}
            if optics.get("has_audio") is False:
                lat = int((time.perf_counter() - t0) * 1000)
                return {"status": "not_applicable", "raw_score": None, "calibrated_score": None, "offset": 0, "latency_ms": lat}

            vid_seqs, aud_seqs, has_audio = self.sync_prep.preprocess(video_path)
            if not has_audio or not vid_seqs or not aud_seqs:
                lat = int((time.perf_counter() - t0) * 1000)
                return {"status": "not_applicable", "raw_score": None, "calibrated_score": None, "offset": 0, "latency_ms": lat}

            conf, raw_offset, _ = self.sync_infer.score_video(vid_seqs, aud_seqs, has_audio)
            raw_score = _clamp01(float(conf))
            lat = int((time.perf_counter() - t0) * 1000)
            return {
                "status": "ok",
                "raw_score": raw_score,
                "calibrated_score": raw_score,
                "offset": int(raw_offset),
                "latency_ms": lat,
            }
        except Exception as exc:
            lat = int((time.perf_counter() - t0) * 1000)
            logger.warning("SyncNet failed on %s: %s", video_path, exc)
            return {"status": "failed", "raw_score": None, "calibrated_score": None, "offset": 0, "latency_ms": lat}

    def run_aasist(self, video_path: str) -> Dict[str, Any]:
        t0 = time.perf_counter()
        tmp_wav = tempfile.mktemp(suffix=".wav")
        try:
            cmd = [
                self.ffmpeg_bin,
                "-y",
                "-i",
                str(video_path),
                "-vn",
                "-acodec",
                "pcm_s16le",
                "-ar",
                "16000",
                "-ac",
                "1",
                tmp_wav,
            ]
            res = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, check=False)
            if res.returncode != 0 or not os.path.exists(tmp_wav) or os.path.getsize(tmp_wav) < 44:
                lat = int((time.perf_counter() - t0) * 1000)
                return {"status": "no_audio_stream", "raw_score": None, "calibrated_score": None, "latency_ms": lat}

            audio_tensor = self.aasist_prep.preprocess_audio(tmp_wav)
            with self.torch.no_grad():
                _, out = self.aasist_model(audio_tensor.to(self.device))
                spoof_prob, _, _ = self.aasist_cls.extract_aasist_probabilities(out)

            raw_score = _clamp01(float(spoof_prob))
            cal_score = _clamp01(float(self.audio_calibrator.predict(raw_score)))
            lat = int((time.perf_counter() - t0) * 1000)
            return {"status": "ok", "raw_score": raw_score, "calibrated_score": cal_score, "latency_ms": lat}
        except Exception as exc:
            lat = int((time.perf_counter() - t0) * 1000)
            logger.warning("AASIST failed on %s: %s", video_path, exc)
            return {"status": "failed", "raw_score": None, "calibrated_score": None, "latency_ms": lat}
        finally:
            if os.path.exists(tmp_wav):
                try:
                    os.remove(tmp_wav)
                except Exception:
                    pass

    def evaluate_sample(self, video_path: str, measure_ungated_rppg: bool = True) -> Dict[str, Any]:
        """Evaluates all detectors on video_path using measured optics (no condition label!)."""
        t_opt = time.perf_counter()
        optics = measure_clip_optics(Path(video_path), face_detector=self.video_preprocessor.mtcnn)
        optics_lat_ms = int((time.perf_counter() - t_opt) * 1000)

        vc_res = self.run_video_classifier(video_path, optics)
        sync_res = self.run_syncnet(video_path, optics)
        aasist_res = self.run_aasist(video_path)

        if optics.get("has_audio") is None:
            optics["has_audio"] = aasist_res.get("status") == "ok"

        applicable, gate_reason, flags = apply_rppg_optical_gate(optics)
        if not applicable:
            rppg_gated = {
                "status": "not_applicable",
                "raw_score": None,
                "calibrated_score": None,
                "bpm": 0.0,
                "latency_ms": 0,
                "optical_flags": list(flags),
                "gate_reason": gate_reason,
            }
            rppg_ungated = self._run_rppg_core(video_path, optics) if measure_ungated_rppg else None
        else:
            rppg_gated = self._run_rppg_core(video_path, optics)
            rppg_ungated = dict(rppg_gated) if measure_ungated_rppg else None

        out: Dict[str, Any] = {
            "optics": optics,
            "optics_lat_ms": optics_lat_ms,
            "video_classifier": vc_res,
            "rppg": rppg_gated,
            "syncnet": sync_res,
            "aasist": aasist_res,
        }
        if rppg_ungated is not None:
            out["rppg_ungated"] = rppg_ungated
        return out


# ==============================================================================
# Analytical Metrics & Month 3 Baseline Loader
# ==============================================================================
def _wilson_ci(successes: int, total: int, z: float = 1.959963984540054) -> Tuple[float, float]:
    """Analytical 95% Wilson score confidence interval for a binomial proportion."""
    if total <= 0:
        return (0.0, 0.0)
    p = successes / total
    denom = 1.0 + (z * z) / total
    center = (p + (z * z) / (2.0 * total)) / denom
    half = (z * math.sqrt((p * (1.0 - p) + (z * z) / (4.0 * total)) / total)) / denom
    return (round(max(0.0, center - half), 4), round(min(1.0, center + half), 4))


def _roc_auc(labels: Sequence[int], scores: Sequence[float]) -> Optional[float]:
    """Pure-NumPy tie-aware Mann-Whitney U ROC-AUC (returns None for single-class slices)."""
    y = np.asarray(labels, dtype=np.int64)
    s = np.asarray(scores, dtype=np.float64)
    n_pos = int(np.sum(y == 1))
    n_neg = int(np.sum(y == 0))
    if n_pos == 0 or n_neg == 0:
        return None
    order = np.argsort(s, kind="mergesort")
    s_sorted = s[order]
    y_sorted = y[order]

    ranks = np.empty(len(s_sorted), dtype=np.float64)
    i = 0
    while i < len(s_sorted):
        j = i
        while j + 1 < len(s_sorted) and s_sorted[j + 1] == s_sorted[i]:
            j += 1
        avg_rank = 0.5 * (i + j) + 1.0
        ranks[i : j + 1] = avg_rank
        i = j + 1

    pos_rank_sum = float(np.sum(ranks[y_sorted == 1]))
    auc = (pos_rank_sum - n_pos * (n_pos + 1) / 2.0) / (n_pos * n_neg)
    return round(float(auc), 4)


def compute_slice_metrics(rows: Sequence[Dict[str, Any]], combo_key: str) -> Dict[str, Any]:
    """Computes DR, FAR, Wilson 95% CIs, AUC, uncertain rate, and latency for a slice."""
    n_total = len(rows)
    if n_total == 0:
        return {
            "n_total": 0,
            "n_fake": 0,
            "n_real": 0,
            "detection_rate_05": 0.0,
            "dr_05_ci95": [0.0, 0.0],
            "far_05": 0.0,
            "far_05_ci95": [0.0, 0.0],
            "detection_rate_065": 0.0,
            "far_065": 0.0,
            "auc": None,
            "balanced_acc": 0.0,
            "uncertain_rate": 0.0,
            "mean_latency_ms": 0.0,
            "p95_latency_ms": 0.0,
        }

    labels = [int(r["true_label"]) for r in rows]
    scores = [float(r[f"{combo_key}_score"]) for r in rows]
    verdicts = [str(r[f"{combo_key}_verdict"]) for r in rows]
    lats = [float(r.get(f"{combo_key}_lat_ms", 0.0) or 0.0) for r in rows]

    fake_scores = [s for s, y in zip(scores, labels) if y == 1]
    real_scores = [s for s, y in zip(scores, labels) if y == 0]
    n_fake = len(fake_scores)
    n_real = len(real_scores)

    tp_05 = sum(1 for s in fake_scores if s >= 0.5)
    fp_05 = sum(1 for s in real_scores if s >= 0.5)
    tp_065 = sum(1 for s in fake_scores if s >= SYNTHETIC_THRESHOLD)
    fp_065 = sum(1 for s in real_scores if s >= SYNTHETIC_THRESHOLD)

    dr_05 = tp_05 / n_fake if n_fake else 0.0
    far_05 = fp_05 / n_real if n_real else 0.0
    dr_065 = tp_065 / n_fake if n_fake else 0.0
    far_065 = fp_065 / n_real if n_real else 0.0
    bal_acc = 0.5 * (dr_05 + (1.0 - far_05)) if (n_fake and n_real) else 0.0
    uncertain_rate = sum(1 for v in verdicts if v == "UNCERTAIN") / n_total

    return {
        "n_total": n_total,
        "n_fake": n_fake,
        "n_real": n_real,
        "detection_rate_05": round(dr_05, 4),
        "dr_05_ci95": list(_wilson_ci(tp_05, n_fake)),
        "far_05": round(far_05, 4),
        "far_05_ci95": list(_wilson_ci(fp_05, n_real)),
        "detection_rate_065": round(dr_065, 4),
        "far_065": round(far_065, 4),
        "auc": _roc_auc(labels, scores),
        "balanced_acc": round(bal_acc, 4),
        "uncertain_rate": round(uncertain_rate, 4),
        "mean_latency_ms": round(float(np.mean(lats)), 1),
        "p95_latency_ms": round(float(np.percentile(lats, 95)), 1),
    }


def load_month3_baseline(csv_path: Path = DEFAULT_MONTH3_CSV) -> Optional[Dict[str, Any]]:
    """Dynamically reads Month 3's raw ablation CSV for side-by-side comparison."""
    if not csv_path.is_file():
        return None
    with open(csv_path, "r", encoding="utf-8", newline="") as handle:
        rows = list(csv.DictReader(handle))
    if not rows:
        return None

    invalid_by_cond: Dict[str, int] = {}
    invalid_total = 0
    for row in rows:
        cond = str(row.get("condition") or "unknown")
        invalid_by_cond.setdefault(cond, 0)
        try:
            rppg_raw = float(row["rppg_raw"])
            rppg_bpm = float(row["rppg_bpm"])
            is_invalid = abs(rppg_raw - 0.5) < 1e-6 and rppg_bpm == 0.0
        except (KeyError, TypeError, ValueError):
            is_invalid = True
        if is_invalid:
            invalid_total += 1
            invalid_by_cond[cond] += 1

    combos_overall: Dict[str, Dict[str, Any]] = {}
    for combo_key in COMBINATION_SPECS:
        if f"{combo_key}_score" in rows[0]:
            combos_overall[combo_key] = compute_slice_metrics(rows, combo_key)

    return {
        "csv_path": str(csv_path),
        "n_total": len(rows),
        "invalid_rppg_count": invalid_total,
        "invalid_rppg_rate": round(invalid_total / len(rows), 4),
        "invalid_by_condition": invalid_by_cond,
        "overall_metrics": combos_overall,
    }


# ==============================================================================
# Dynamic Markdown Report Generator (Zero Hardcoded Figures)
# ==============================================================================
def _fmt_pct(val: Optional[float]) -> str:
    return "N/A" if val is None else f"{val * 100.0:.1f}%"


def _fmt_auc(val: Optional[float]) -> str:
    return "N/A" if val is None else f"{val:.4f}"


def _fmt_delta_pct(new_val: float, old_val: Optional[float]) -> str:
    if old_val is None:
        return "N/A"
    delta = (new_val - old_val) * 100.0
    return f"{delta:+.1f} pp"


def generate_markdown_report(summary: Dict[str, Any]) -> str:
    """Renders a fully traceable Markdown report strictly from the computed summary dict."""
    lines: List[str] = []
    n_total = summary["dataset"]["n_total"]
    n_real = summary["dataset"]["n_real"]
    n_fake = summary["dataset"]["n_fake"]
    rppg_g = summary["rppg_gating"]
    m3 = summary.get("month3_baseline")
    overall = summary["metrics"]["overall"]

    lines.append("# Multimodal Ablation Study v2 — Real Frozen Models & Optical rPPG Gating")
    lines.append("")
    lines.append(f"- **Generated (UTC):** {summary['generated_at_utc']}")
    lines.append(f"- **Dataset:** `{n_total}` clips (`{n_real}` real, `{n_fake}` fake)")
    lines.append(
        f"- **Frozen Video Entry:** `{summary['provenance']['video-classifier']['entry_id']}` "
        f"(calibrator `{summary['provenance']['video-classifier']['calibration_rel_path']}`)"
    )
    lines.append(
        f"- **Frozen Audio Entry:** `{summary['provenance']['aasist']['entry_id']}` "
        f"(calibrator `{summary['provenance']['aasist']['calibration_rel_path']}`)"
    )
    mw = summary["manifest_weights"]
    lines.append(
        f"- **Production Tiered Weights (`capability_manifests/*.json`):** "
        f"video-classifier `{mw['video-classifier']}`, aasist `{mw['aasist']}`, "
        f"syncnet `{mw['syncnet']}`, rppg `{mw['rppg']}` (secondary_proxy, cannot solely certify SYNTHETIC)"
    )
    lines.append(f"- **Raw CSV:** `{summary['outputs']['csv']}`")
    lines.append("")

    # 1. Invalid rPPG Before vs After Optical Gating
    lines.append("## 1. rPPG Optical Gating Impact vs. Month 3 Baseline")
    lines.append("")
    lines.append("| Metric | Month 3 Baseline | Month 4 (Before Gating) | Month 4 (After Gating) |")
    lines.append("| --- | ---: | ---: | ---: |")
    m3_inv = f"{m3['invalid_rppg_count']}/{m3['n_total']} ({_fmt_pct(m3['invalid_rppg_rate'])})" if m3 else "N/A"
    m4_pre = (
        f"{rppg_g['invalid_before_gating']}/{n_total} "
        f"({_fmt_pct(rppg_g['invalid_before_gating_rate'])})"
    )
    m4_post = (
        f"{rppg_g['invalid_after_gating']}/{rppg_g['dispatched_after_gating']} dispatched "
        f"({_fmt_pct(rppg_g['invalid_after_gating_rate_of_total'])} of all clips)"
    )
    lines.append(f"| Invalid rPPG outputs | {m3_inv} | {m4_pre} | {m4_post} |")
    lines.append(
        f"| Deterministically skipped (`not_applicable`, 0 ms) | N/A | 0/{n_total} (0.0%) | "
        f"{rppg_g['gated_skipped']}/{n_total} ({_fmt_pct(rppg_g['gated_skipped_rate'])}) |"
    )
    lines.append("")
    lines.append("### Invalid / Gated rPPG Breakdown by Condition")
    lines.append("")
    lines.append("| Condition | N | Ungated Invalid | Gate-Skipped (`not_applicable`) | Post-Gate Invalid | Month 3 Invalid |")
    lines.append("| --- | ---: | ---: | ---: | ---: | ---: |")
    for cond, info in rppg_g["by_condition"].items():
        m3_c = str(m3["invalid_by_condition"].get(cond, "N/A")) if m3 else "N/A"
        lines.append(
            f"| `{cond}` | {info['n_total']} | {info['ungated_invalid']} | "
            f"{info['gated_skipped']} | {info['post_gate_invalid']} | {m3_c} |"
        )
    lines.append("")

    # 2. Overall 8-Combination Ablation Table
    lines.append("## 2. Overall Ablation Results (Gated, Production Tiered Fusion)")
    lines.append("")
    lines.append(
        "| Combination | DR@0.5 (95% CI) | FAR@0.5 (95% CI) | DR@0.65 | FAR@0.65 | AUC | Bal. Acc | Mean ms | p95 ms |"
    )
    lines.append("| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |")
    for combo_key in COMBINATION_SPECS:
        m = overall[combo_key]
        dr_ci = f"[{m['dr_05_ci95'][0]*100:.1f}%, {m['dr_05_ci95'][1]*100:.1f}%]"
        far_ci = f"[{m['far_05_ci95'][0]*100:.1f}%, {m['far_05_ci95'][1]*100:.1f}%]"
        lines.append(
            f"| `{combo_key}` | {_fmt_pct(m['detection_rate_05'])} {dr_ci} | "
            f"{_fmt_pct(m['far_05'])} {far_ci} | {_fmt_pct(m['detection_rate_065'])} | "
            f"{_fmt_pct(m['far_065'])} | {_fmt_auc(m['auc'])} | {_fmt_pct(m['balanced_acc'])} | "
            f"{m['mean_latency_ms']:.1f} | {m['p95_latency_ms']:.1f} |"
        )
    lines.append("")

    # 3. Gated vs Ungated rPPG Comparison (if measured)
    ungated_keys = [k for k in UNGATED_COMPARISON_SPECS if k in overall]
    if ungated_keys:
        lines.append("## 3. Gated vs. Ungated rPPG Comparison")
        lines.append("")
        lines.append("| Combination | DR@0.5 | FAR@0.5 | AUC | Mean ms | Latency Delta vs Gated |")
        lines.append("| --- | ---: | ---: | ---: | ---: | ---: |")
        for ug_key, gated_pair in (
            ("C2_ungated_video_rppg", "C2_video_rppg"),
            ("C8_ungated_all_four", "C8_all_four"),
        ):
            if ug_key not in overall:
                continue
            ug = overall[ug_key]
            gd = overall[gated_pair]
            lines.append(
                f"| `{gated_pair}` (gated) | {_fmt_pct(gd['detection_rate_05'])} | "
                f"{_fmt_pct(gd['far_05'])} | {_fmt_auc(gd['auc'])} | {gd['mean_latency_ms']:.1f} | 0.0 ms |"
            )
            lines.append(
                f"| `{ug_key}` (ungated) | {_fmt_pct(ug['detection_rate_05'])} | "
                f"{_fmt_pct(ug['far_05'])} | {_fmt_auc(ug['auc'])} | {ug['mean_latency_ms']:.1f} | "
                f"{ug['mean_latency_ms'] - gd['mean_latency_ms']:+.1f} ms |"
            )
        lines.append("")

    # 4. Month 4 vs Month 3 Overall Comparison
    if m3:
        lines.append("## 4. Month 4 vs. Month 3 Overall Delta")
        lines.append("")
        lines.append("| Combination | M3 DR@0.5 | M4 DR@0.5 | ΔDR | M3 FAR@0.5 | M4 FAR@0.5 | ΔFAR | M3 AUC | M4 AUC |")
        lines.append("| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |")
        for combo_key in COMBINATION_SPECS:
            m4m = overall[combo_key]
            m3m = m3["overall_metrics"].get(combo_key)
            if not m3m:
                continue
            lines.append(
                f"| `{combo_key}` | {_fmt_pct(m3m['detection_rate_05'])} | {_fmt_pct(m4m['detection_rate_05'])} | "
                f"{_fmt_delta_pct(m4m['detection_rate_05'], m3m['detection_rate_05'])} | "
                f"{_fmt_pct(m3m['far_05'])} | {_fmt_pct(m4m['far_05'])} | "
                f"{_fmt_delta_pct(m4m['far_05'], m3m['far_05'])} | "
                f"{_fmt_auc(m3m['auc'])} | {_fmt_auc(m4m['auc'])} |"
            )
        lines.append("")

    # 5. Per-Condition Results
    lines.append("## 5. Per-Condition Ablation Breakdown")
    lines.append("")
    for slice_name in ("nominal", "dubbed_audio", "dubbed_attacks_only", "low_light", "no_face"):
        s_metrics = summary["metrics"].get(slice_name)
        if not s_metrics:
            continue
        lines.append(f"### Condition: `{slice_name}`")
        lines.append("")
        lines.append("| Combination | N (R/F) | DR@0.5 | FAR@0.5 | AUC | Uncertain | Mean ms |")
        lines.append("| --- | ---: | ---: | ---: | ---: | ---: | ---: |")
        for combo_key in COMBINATION_SPECS:
            m = s_metrics[combo_key]
            lines.append(
                f"| `{combo_key}` | {m['n_total']} ({m['n_real']}/{m['n_fake']}) | "
                f"{_fmt_pct(m['detection_rate_05'])} | {_fmt_pct(m['far_05'])} | "
                f"{_fmt_auc(m['auc'])} | {_fmt_pct(m['uncertain_rate'])} | {m['mean_latency_ms']:.1f} |"
            )
        lines.append("")

    # 6. Production Judge Cross-Check
    if summary.get("judge_crosscheck"):
        jc = summary["judge_crosscheck"]
        lines.append("## 6. Production Deterministic JudgeAgent Cross-Check (`C8`)")
        lines.append("")
        lines.append(
            f"- **Evaluated clips:** {jc['n_total']} | **DR@0.5:** {_fmt_pct(jc['detection_rate_05'])} | "
            f"**FAR@0.5:** {_fmt_pct(jc['far_05'])} | **AUC:** {_fmt_auc(jc['auc'])} | "
            f"**Uncertain rate:** {_fmt_pct(jc['uncertain_rate'])}"
        )
        lines.append("")

    # 7. Data-Driven "Which Signals Earn Their Cost" Finding
    lines.append("## 7. Which Signals Earn Their Cost (Data-Driven Summary)")
    lines.append("")
    c1 = overall["C1_video_alone"]
    for label, combo_key in (
        ("rPPG (`C2 - C1`)", "C2_video_rppg"),
        ("SyncNet (`C3 - C1`)", "C3_video_syncnet"),
        ("AASIST Audio (`C4 - C1`)", "C4_video_audio"),
        ("SyncNet + AASIST (`C7 - C1`)", "C7_video_syncnet_audio"),
        ("All 4 Gated (`C8 - C1`)", "C8_all_four"),
    ):
        cm = overall[combo_key]
        d_dr = (cm["detection_rate_05"] - c1["detection_rate_05"]) * 100.0
        d_far = (cm["far_05"] - c1["far_05"]) * 100.0
        d_lat = cm["mean_latency_ms"] - c1["mean_latency_ms"]
        d_auc = (
            f"{cm['auc'] - c1['auc']:+.4f}"
            if cm["auc"] is not None and c1["auc"] is not None
            else "N/A"
        )
        lines.append(
            f"- **{label}:** ΔDR `{d_dr:+.1f} pp`, ΔFAR `{d_far:+.1f} pp`, "
            f"ΔAUC `{d_auc}`, added mean latency `{d_lat:+.1f} ms`."
        )
    lines.append("")
    return "\n".join(lines)


# ==============================================================================
# Main Ablation Runner
# ==============================================================================
def run_ablation_v2(
    manifest_path: Path = DEFAULT_DATASET_MANIFEST,
    *,
    csv_out: Path = DEFAULT_CSV_OUT,
    json_out: Path = DEFAULT_JSON_OUT,
    report_out: Path = DEFAULT_REPORT_OUT,
    month3_csv: Path = DEFAULT_MONTH3_CSV,
    registry_path: Path = DEFAULT_REGISTRY_PATH,
    manifests_dir: Path = DEFAULT_MANIFESTS_DIR,
    limit: Optional[int] = None,
    measure_ungated_rppg: bool = True,
    enable_judge_crosscheck: bool = True,
    device: Optional[str] = None,
    suite: Any = None,
) -> Dict[str, Any]:
    """Runs the full Month 4 multimodal ablation study and writes CSV, JSON, and MD outputs."""
    if not manifest_path.is_file():
        raise FileNotFoundError(
            f"Dataset manifest not found at {manifest_path}. "
            "Run eval/scripts/prepare_multimodal_ablation_v2_dataset.py first."
        )

    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    if limit is not None:
        manifest = manifest[:limit]
    if not manifest:
        raise ValueError(f"Empty dataset manifest: {manifest_path}")

    registry_cfg = load_frozen_registry_config(registry_path=registry_path, repo_root=REPO_ROOT)
    cap_manifests = load_capability_manifests(manifests_dir=manifests_dir)

    if suite is None:
        suite = MultimodalDetectorSuiteV2(
            device=device,
            registry_path=registry_path,
            manifests_dir=manifests_dir,
        )

    judge_agent = None
    if enable_judge_crosscheck:
        from debate.judge_agent import JudgeAgent

        judge_agent = JudgeAgent(
            mode="deterministic",
            manifests_dir=manifests_dir,
            apply_calibrated_video_checkpoint=True,
        )

    all_rows: List[Dict[str, Any]] = []
    t_start = time.perf_counter()

    for idx, item in enumerate(manifest):
        vid_id = str(item["video_id"])
        vpath = str(item["path"])
        cond = str(item["condition"])
        sub_cond = str(item.get("sub_condition") or cond)
        true_label = int(item["label"])

        # Crucially: evaluate_sample receives ONLY video_path (zero condition leakage!).
        det_out = suite.evaluate_sample(vpath, measure_ungated_rppg=measure_ungated_rppg)
        optics = dict(det_out.get("optics") or {})
        vc = det_out["video_classifier"]
        rp = det_out["rppg"]
        rp_ug = det_out.get("rppg_ungated")
        sy = det_out["syncnet"]
        aa = det_out["aasist"]

        rp_class = classify_rppg_outcome(rp, rp_ug)
        _, _, gate_flags = apply_rppg_optical_gate(optics)

        row: Dict[str, Any] = {
            "video_id": vid_id,
            "filename": item.get("filename", Path(vpath).name),
            "condition": cond,
            "sub_condition": sub_cond,
            "true_label": true_label,
            "measured_luminance": optics.get("mean_luminance"),
            "measured_face_ratio": optics.get("face_ratio"),
            "measured_duration_s": optics.get("duration_seconds"),
            "measured_has_audio": optics.get("has_audio"),
            "optics_lat_ms": int(det_out.get("optics_lat_ms", 0) or 0),
            "vc_status": vc.get("status"),
            "vc_raw": vc.get("raw_score"),
            "vc_cal": vc.get("calibrated_score"),
            "vc_lat_ms": int(vc.get("latency_ms", 0) or 0),
            "rppg_status": rp.get("status"),
            "rppg_raw": rp.get("raw_score"),
            "rppg_cal": rp.get("calibrated_score"),
            "rppg_bpm": rp.get("bpm", 0.0),
            "rppg_lat_ms": int(rp.get("latency_ms", 0) or 0),
            "rppg_optical_flags": ";".join(rp.get("optical_flags") or gate_flags),
            "rppg_gated_skipped": int(rp_class["gated_skipped"]),
            "rppg_post_gate_invalid": int(rp_class["post_gate_invalid"]),
            "rppg_ungated_status": rp_ug.get("status") if rp_ug is not None else "",
            "rppg_ungated_raw": rp_ug.get("raw_score") if rp_ug is not None else None,
            "rppg_ungated_bpm": rp_ug.get("bpm", 0.0) if rp_ug is not None else None,
            "rppg_ungated_lat_ms": int(rp_ug.get("latency_ms", 0) or 0) if rp_ug is not None else 0,
            "rppg_ungated_invalid": int(rp_class["ungated_invalid"]),
            "sync_status": sy.get("status"),
            "sync_raw": sy.get("raw_score"),
            "sync_cal": sy.get("calibrated_score"),
            "sync_offset": sy.get("offset", 0),
            "sync_lat_ms": int(sy.get("latency_ms", 0) or 0),
            "aasist_status": aa.get("status"),
            "aasist_raw": aa.get("raw_score"),
            "aasist_cal": aa.get("calibrated_score"),
            "aasist_lat_ms": int(aa.get("latency_ms", 0) or 0),
        }

        for combo_name, det_keys in COMBINATION_SPECS.items():
            fused = fuse_combination_tiered(det_out, det_keys, optics, cap_manifests)
            row[f"{combo_name}_score"] = fused["score"]
            row[f"{combo_name}_verdict"] = fused["verdict"]
            row[f"{combo_name}_lat_ms"] = fused["latency_ms"]

        if measure_ungated_rppg and rp_ug is not None:
            for combo_name, det_keys in UNGATED_COMPARISON_SPECS.items():
                fused = fuse_combination_tiered(det_out, det_keys, optics, cap_manifests)
                row[f"{combo_name}_score"] = fused["score"]
                row[f"{combo_name}_verdict"] = fused["verdict"]
                row[f"{combo_name}_lat_ms"] = fused["latency_ms"]

        if judge_agent is not None:
            jc = evaluate_with_production_judge(det_out, optics, vid_id, judge_agent, registry_cfg)
            row["C8_judge_score"] = jc["score"]
            row["C8_judge_verdict"] = jc["verdict"]
            row["C8_judge_lat_ms"] = row["C8_all_four_lat_ms"]

        all_rows.append(row)
        logger.info(
            "[%02d/%02d] %s | lum=%.1f face=%.2f rppg=%s | C8=%.3f (%s)",
            idx + 1,
            len(manifest),
            vid_id,
            float(optics.get("mean_luminance") or 0.0),
            float(optics.get("face_ratio") or 0.0),
            rp.get("status"),
            row["C8_all_four_score"],
            row["C8_all_four_verdict"],
        )

    total_runtime_s = round(time.perf_counter() - t_start, 2)

    csv_out.parent.mkdir(parents=True, exist_ok=True)
    with open(csv_out, "w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=list(all_rows[0].keys()))
        writer.writeheader()
        writer.writerows(all_rows)

    # Aggregate slice metrics
    slices: Dict[str, List[Dict[str, Any]]] = {
        "overall": all_rows,
        "nominal": [r for r in all_rows if r["condition"] == "nominal"],
        "dubbed_audio": [r for r in all_rows if r["condition"] == "dubbed_audio"],
        "dubbed_attacks_only": [r for r in all_rows if r["condition"] == "dubbed_audio" and r["true_label"] == 1],
        "low_light": [r for r in all_rows if r["condition"] == "low_light"],
        "no_face": [r for r in all_rows if r["condition"] == "no_face"],
    }
    combo_keys_for_summary = list(COMBINATION_SPECS.keys())
    if measure_ungated_rppg and "C2_ungated_video_rppg_score" in all_rows[0]:
        combo_keys_for_summary.extend(UNGATED_COMPARISON_SPECS.keys())

    metrics_by_slice: Dict[str, Dict[str, Any]] = {}
    for s_name, s_rows in slices.items():
        if not s_rows:
            continue
        metrics_by_slice[s_name] = {
            ck: compute_slice_metrics(s_rows, ck) for ck in combo_keys_for_summary if f"{ck}_score" in s_rows[0]
        }

    # Aggregate rPPG gating counts
    n_total = len(all_rows)
    ungated_inv = sum(int(r["rppg_ungated_invalid"]) for r in all_rows)
    gated_skip = sum(int(r["rppg_gated_skipped"]) for r in all_rows)
    post_inv = sum(int(r["rppg_post_gate_invalid"]) for r in all_rows)
    dispatched = n_total - gated_skip

    by_cond_rppg: Dict[str, Dict[str, int]] = {}
    for cond in ("nominal", "dubbed_audio", "low_light", "no_face"):
        sub = [r for r in all_rows if r["condition"] == cond]
        if not sub:
            continue
        by_cond_rppg[cond] = {
            "n_total": len(sub),
            "ungated_invalid": sum(int(r["rppg_ungated_invalid"]) for r in sub),
            "gated_skipped": sum(int(r["rppg_gated_skipped"]) for r in sub),
            "post_gate_invalid": sum(int(r["rppg_post_gate_invalid"]) for r in sub),
        }

    judge_summary = (
        compute_slice_metrics(all_rows, "C8_judge")
        if judge_agent is not None and "C8_judge_score" in all_rows[0]
        else None
    )

    m3_baseline = load_month3_baseline(month3_csv)

    summary: Dict[str, Any] = {
        "schema_version": "2.0",
        "generated_at_utc": datetime.now(timezone.utc).isoformat(),
        "total_runtime_seconds": total_runtime_s,
        "dataset": {
            "manifest_path": str(manifest_path),
            "n_total": n_total,
            "n_real": sum(1 for r in all_rows if r["true_label"] == 0),
            "n_fake": sum(1 for r in all_rows if r["true_label"] == 1),
        },
        "provenance": {
            name: {
                "entry_id": cfg["entry_id"],
                "model_version": cfg["model_version"],
                "checkpoint_rel_path": cfg["checkpoint_rel_path"],
                "checkpoint_sha256": cfg["checkpoint_sha256"],
                "calibration_rel_path": cfg["calibration_rel_path"],
                "calibration_sha256": cfg["calibration_sha256"],
                "calibration_version": cfg["calibration_version"],
            }
            for name, cfg in registry_cfg.items()
        },
        "manifest_weights": {
            name: cfg["base_reliability_weight"] for name, cfg in cap_manifests.items()
        },
        "rppg_gating": {
            "measure_ungated_rppg": bool(measure_ungated_rppg),
            "invalid_before_gating": ungated_inv,
            "invalid_before_gating_rate": round(ungated_inv / n_total, 4),
            "gated_skipped": gated_skip,
            "gated_skipped_rate": round(gated_skip / n_total, 4),
            "dispatched_after_gating": dispatched,
            "invalid_after_gating": post_inv,
            "invalid_after_gating_rate_of_total": round(post_inv / n_total, 4),
            "invalid_after_gating_rate_of_dispatched": round(post_inv / dispatched, 4) if dispatched else 0.0,
            "by_condition": by_cond_rppg,
        },
        "metrics": metrics_by_slice,
        "judge_crosscheck": judge_summary,
        "month3_baseline": m3_baseline,
        "outputs": {
            "csv": str(csv_out),
            "json": str(json_out),
            "report_md": str(report_out),
        },
    }

    json_out.parent.mkdir(parents=True, exist_ok=True)
    json_out.write_text(json.dumps(summary, indent=2) + "\n", encoding="utf-8")

    report_md = generate_markdown_report(summary)
    report_out.parent.mkdir(parents=True, exist_ok=True)
    report_out.write_text(report_md, encoding="utf-8")

    logger.info("Wrote CSV: %s | JSON: %s | Report: %s", csv_out, json_out, report_out)
    return summary


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        description="Run Month 4 Week 3 Multimodal Ablation Study v2 (real frozen models + optical rPPG gating)."
    )
    parser.add_argument("--manifest", type=Path, default=DEFAULT_DATASET_MANIFEST)
    parser.add_argument("--csv-out", type=Path, default=DEFAULT_CSV_OUT)
    parser.add_argument("--json-out", type=Path, default=DEFAULT_JSON_OUT)
    parser.add_argument("--report-out", type=Path, default=DEFAULT_REPORT_OUT)
    parser.add_argument("--month3-csv", type=Path, default=DEFAULT_MONTH3_CSV)
    parser.add_argument("--limit", type=int, default=None)
    parser.add_argument("--no-measure-ungated-rppg", action="store_true")
    parser.add_argument("--no-judge-crosscheck", action="store_true")
    parser.add_argument("--device", type=str, default=None)
    args = parser.parse_args(argv)

    run_ablation_v2(
        manifest_path=args.manifest,
        csv_out=args.csv_out,
        json_out=args.json_out,
        report_out=args.report_out,
        month3_csv=args.month3_csv,
        limit=args.limit,
        measure_ungated_rppg=not args.no_measure_ungated_rppg,
        enable_judge_crosscheck=not args.no_judge_crosscheck,
        device=args.device,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
