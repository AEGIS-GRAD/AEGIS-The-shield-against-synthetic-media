"""
judge_bridge.py — Adapter between orchestrator DetectorResult and the debate JudgeAgent.
========================================================================================
Translates the orchestrator's flat List[DetectorResult] into the raw_responses dict
expected by debate.JudgeAgent.judge_file(), then returns a JudgeReport.
This is the ONLY file in orchestrator/ that imports from the debate package.
"""

from __future__ import annotations

import logging
import os
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional

import httpx

from models import DetectorResult, InputMetadata
from rppg_gate import compute_optical_flags
try:
    from mesh_tls import MeshTLSConfigError, client_tls_kwargs, url_allowed
except ImportError:
    from orchestrator.app.mesh_tls import MeshTLSConfigError, client_tls_kwargs, url_allowed

# ---------------------------------------------------------------------------
# Ensure debate package is importable.
# Docker: PYTHONPATH=/app/app:/repo, debate mounted at /repo/debate — no sys.path needed.
# Local dev: __file__ is .../orchestrator/app/judge_bridge.py → parent×3 = repo root.
# ---------------------------------------------------------------------------
_REPO_ROOT = Path(__file__).resolve().parent.parent.parent
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))
# Also honour entries already on PYTHONPATH (set by Docker / CI environment)
for _p in os.environ.get("PYTHONPATH", "").split(os.pathsep):
    if _p and _p not in sys.path:
        sys.path.insert(0, _p)


from debate.judge_agent import JudgeAgent
from debate.schemas import JudgeReport, OperatingConditions

logger = logging.getLogger("aegis.orchestrator.judge_bridge")

# Module-level singleton — JudgeAgent is stateless after __init__ (manifests are cached).
# Mode is read from env var AEGIS_JUDGE_MODE (default: "deterministic").
_JUDGE_MODE = os.environ.get("AEGIS_JUDGE_MODE", "deterministic")
_JUDGE_MITIGATE_POISONING = (
    os.environ.get("AEGIS_JUDGE_MITIGATE_POISONING", "0").strip().lower() in ("1", "true", "yes", "on")
)
_judge: Optional[JudgeAgent] = None


def _get_judge() -> JudgeAgent:
    global _judge
    if _judge is None:
        _judge = JudgeAgent(
            mode=_JUDGE_MODE,
            mitigate_poisoning=_JUDGE_MITIGATE_POISONING,
        )
        logger.info(
            f"JudgeAgent singleton initialised (mode={_JUDGE_MODE}, mitigate_poisoning={_JUDGE_MITIGATE_POISONING})"
        )
    return _judge


def build_raw_responses(results: List[DetectorResult]) -> Dict[str, Optional[Dict[str, Any]]]:
    """
    Converts List[DetectorResult] into the raw_responses dict that
    debate.claim_wrapper.wrap_video_detector_outputs() expects.

    The debate layer only has adapters for the three video-modal detectors.
    Audio-only detectors (e.g. 'aasist') are silently skipped here — they still
    appear in raw_results on the OrchestrationResponse but are not passed to the
    JudgeAgent which would raise ValueError for unknown detector IDs.
    """
    # Detectors the debate/claim_wrapper layer knows how to handle.
    # Any detector NOT in this set is excluded from the judge's input.
    DEBATE_KNOWN_DETECTORS = {
        "video-classifier", "rppg", "syncnet", "aasist",
        # Image and text modality detectors — added in routing task (Week 1).
        "detector_image", "detector_text",
    }

    raw: Dict[str, Optional[Dict[str, Any]]] = {}
    for r in results:
        if r.detector not in DEBATE_KNOWN_DETECTORS:
            logger.debug(
                f"Detector '{r.detector}' has no debate adapter — excluded from JudgeAgent input "
                f"(still present in raw_results on the OrchestrationResponse)."
            )
            continue
        if r.status == "not_applicable":
            flags = (r.evidence.flags if r.evidence else []) or ["not_applicable"]
            raw[r.detector] = {
                "job_id": r.job_id,
                "status": "not_applicable",
                "confidence": 0.5 if r.confidence is None else r.confidence,
                "raw_score": r.raw_score,
                "latency_ms": r.latency_ms,
                "model_version": r.model_version or "unknown-v0",
                "evidence": {
                    "claim": r.evidence.claim if r.evidence else "",
                    "flags": flags,
                },
            }
            continue
        if r.status != "ok" or r.confidence is None:
            raw[r.detector] = None
            continue
        entry: Dict[str, Any] = {
            "job_id": r.job_id,
            "status": r.status,
            "confidence": r.confidence,
            "raw_score": r.raw_score,
            "latency_ms": r.latency_ms,
            "model_version": r.model_version or "unknown-v0",
            "evidence": {
                "claim": r.evidence.claim if r.evidence else "",
                "flags": r.evidence.flags if r.evidence else [],
            },
        }
        # rPPG contract: claim_wrapper reads `score` (= P(synthetic)), NOT `confidence`
        # (which in real rPPG responses means signal quality, not fake-probability).
        # raw_score IS P(synthetic) in DetectorResult, so we expose it as `score` here
        # to satisfy the debate layer's expected schema and suppress the legacy-fallback warning.
        if r.detector == "rppg":

            entry["score"] = r.raw_score  # P(synthetic) — what claim_wrapper._adapt_rppg() reads
        raw[r.detector] = entry
    return raw


def build_operating_conditions(
    metadata: InputMetadata,
    results: Optional[List[DetectorResult]] = None,
) -> OperatingConditions:
    """
    Derives OperatingConditions from InputMetadata (and optional detector results)
    for the JudgeAgent.
    Computes real environmental conditions: duration, audio presence, mean luminance,
    and face presence (resolves M2-L10).
    """
    lum = getattr(metadata, "mean_luminance", None)
    face = getattr(metadata, "face_detected", None)

    # Enrich from detector evidence flags if not directly in metadata
    if results:
        for r in results:
            if not r.evidence:
                continue
            flags = r.evidence.flags or []
            if lum is None:
                if "low_light_attenuation" in flags or "insufficient_lighting" in flags:
                    lum = 25.0
            if face is None:
                if "face_occluded" in flags or "no_face_detected" in flags:
                    face = False
                elif "authentic_frames" in flags or "high_fake_probability" in flags:
                    face = True

    # rPPG optical gate flags, computed from the same thresholds the planner used.
    gate_input = {
        "modality": metadata.modality,
        "mean_luminance": lum,
        "face_detected": face,
        "face_ratio": getattr(metadata, "face_ratio", None),
        "duration_seconds": metadata.duration_seconds,
    }
    optical_flags = compute_optical_flags(gate_input)

    return OperatingConditions(
        duration_seconds=metadata.duration_seconds,
        audio_present=metadata.has_audio,
        mean_luminance=lum,
        face_detected=True if face is None else face,
        face_ratio=getattr(metadata, "face_ratio", None),
        optical_flags=optical_flags,
    )


def run_judge(
    results: List[DetectorResult],
    metadata: InputMetadata,
    job_id: str,
) -> JudgeReport:
    """
    Main entry point called by main.py.
    Dispatches over mTLS to AEGIS_JUDGE_URL when configured; otherwise executes
    JudgeAgent in-process (where outbound LLM calls still enforce LLM TLS policy).
    Returns a full JudgeReport (3-round debate transcript + CourtAdmissibleVerdict).
    """
    raw_responses = build_raw_responses(results)
    conditions = build_operating_conditions(metadata, results=results)
    judge_url = os.environ.get("AEGIS_JUDGE_URL", "").strip()

    if judge_url:
        if not url_allowed("judge", judge_url):
            raise MeshTLSConfigError(
                f"mTLS required for 'judge' service but AEGIS_JUDGE_URL is not https: {judge_url}"
            )
        endpoint = f"{judge_url.rstrip('/')}/judge"
        tls_kwargs = client_tls_kwargs()
        timeout_s = float(os.environ.get("AEGIS_JUDGE_HTTP_TIMEOUT_S", "20.0"))
        logger.info(f"[{job_id}] Calling remote Judge service over mesh: {endpoint}")
        payload = {
            "raw_responses": raw_responses,
            "conditions": conditions.model_dump(),
            "job_id": job_id,
        }
        with httpx.Client(timeout=timeout_s, **tls_kwargs) as client:
            resp = client.post(endpoint, json=payload)
            resp.raise_for_status()
            report = JudgeReport(**resp.json())
    else:
        judge = _get_judge()
        logger.info(f"[{job_id}] Invoking JudgeAgent (mode={_JUDGE_MODE}) on {len(results)} detector results")
        report = judge.judge_file(
            raw_responses=raw_responses,
            conditions=conditions,
            job_id=job_id,
        )

    logger.info(
        f"[{job_id}] JudgeAgent verdict: {report.verdict.final_verdict.value} "
        f"(score={report.verdict.calibrated_score:.4f}, "
        f"mode={report.verdict.arbitration_mode}, "
        f"latency={report.adjudication_latency_ms:.1f}ms)"
    )
    return report
