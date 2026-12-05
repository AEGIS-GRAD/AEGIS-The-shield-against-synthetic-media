"""
rppg_gate.py — Condition-aware rPPG gating (Month 3, Task 2)
=============================================================
rPPG returned neutral or broken scores on 27/60 ablation clips because it was
dispatched on inputs whose optics cannot carry a pulse signal. This module
computes optical-quality flags from the actual input metadata and decides,
deterministically, whether rPPG is applicable.

Thresholds (any one violated -> rPPG is skipped, returned as not_applicable):
  - mean_luminance < 40.0   (0-255 scale)
  - face_ratio     < 0.5    (fraction of sampled frames with a detected face;
                             face_detected=False is treated as face_ratio=0)
  - duration       < 3.0 s

The same flags are forwarded to the Judge (OperatingConditions.optical_flags)
so any rPPG claim that still arrives under degraded optics is discounted, and a
skipped rPPG is never read as a vote for authentic.
"""

from __future__ import annotations

from typing import Any, List, Optional, Tuple

RPPG_MIN_LUMINANCE = 40.0
RPPG_MIN_FACE_RATIO = 0.5
RPPG_MIN_DURATION_S = 3.0

FLAG_LOW_LUMINANCE = "rppg_gate_low_luminance"
FLAG_LOW_FACE_RATIO = "rppg_gate_low_face_ratio"
FLAG_SHORT_DURATION = "rppg_gate_short_duration"

RPPG_GATE_FLAGS = (FLAG_LOW_LUMINANCE, FLAG_LOW_FACE_RATIO, FLAG_SHORT_DURATION)

RPPG_DETECTORS = ("rppg", "streaming-rppg")


def _get(metadata: Any, key: str, default: Any = None) -> Any:
    if isinstance(metadata, dict):
        return metadata.get(key, default)
    return getattr(metadata, key, default)


def effective_face_ratio(metadata: Any) -> Optional[float]:
    """face_ratio if measured; 0.0 if face_detected is explicitly False; else None."""
    ratio = _get(metadata, "face_ratio")
    if ratio is not None:
        return float(ratio)
    if _get(metadata, "face_detected") is False:
        return 0.0
    return None


def compute_optical_flags(metadata: Any) -> List[str]:
    """Returns the rPPG optical-quality flags violated by this input (empty = OK).

    Only visual (video) inputs are gated; unknown measurements never trigger a flag.
    """
    if _get(metadata, "modality") not in (None, "video"):
        return []
    flags: List[str] = []
    lum = _get(metadata, "mean_luminance")
    if lum is not None and float(lum) < RPPG_MIN_LUMINANCE:
        flags.append(FLAG_LOW_LUMINANCE)
    ratio = effective_face_ratio(metadata)
    if ratio is not None and ratio < RPPG_MIN_FACE_RATIO:
        flags.append(FLAG_LOW_FACE_RATIO)
    dur = _get(metadata, "duration_seconds")
    if dur is not None and float(dur) < RPPG_MIN_DURATION_S:
        flags.append(FLAG_SHORT_DURATION)
    return flags


def gate_reason(metadata: Any, flags: List[str]) -> str:
    parts = []
    if FLAG_LOW_LUMINANCE in flags:
        parts.append(f"mean_luminance={_get(metadata, 'mean_luminance')} < {RPPG_MIN_LUMINANCE}")
    if FLAG_LOW_FACE_RATIO in flags:
        parts.append(f"face_ratio={effective_face_ratio(metadata)} < {RPPG_MIN_FACE_RATIO}")
    if FLAG_SHORT_DURATION in flags:
        parts.append(f"duration={_get(metadata, 'duration_seconds')}s < {RPPG_MIN_DURATION_S}s")
    return "rPPG optical gate: " + "; ".join(parts) + " (returns not_applicable)"


def evaluate_rppg_gate(metadata: Any) -> Tuple[bool, Optional[str], List[str]]:
    """Returns (applicable, reason_if_skipped, flags)."""
    flags = compute_optical_flags(metadata)
    if not flags:
        return True, None, []
    return False, gate_reason(metadata, flags), flags


def make_not_applicable_result(detector: str, reason: str, flags: List[str], job_id: Optional[str] = None):
    """Builds the DetectorResult reported for a gated (skipped) rPPG detector."""
    try:
        from models import DetectorEvidence, DetectorResult
    except ImportError:  # pragma: no cover
        from orchestrator.app.models import DetectorEvidence, DetectorResult
    return DetectorResult(
        detector=detector,
        status="not_applicable",
        job_id=job_id,
        confidence=None,
        raw_score=None,
        latency_ms=0,
        model_version="rppg-gate",
        evidence=DetectorEvidence(claim=reason, flags=["not_applicable", *flags]),
        error=None,
    )
