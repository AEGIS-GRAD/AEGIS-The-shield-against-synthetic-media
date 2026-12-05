"""
bundle_fusion.py
================
Fuses per-modality / per-item detector results into a single BundleFusionResult
using strictly flag-dominant bundle fusion (resolving M3-L16).

Strategy:
  1. Evaluate each item's detector results against calibrated thresholds and
     hard integrity flags (never dropping flags from secondary detectors).
  2. Enforce strict flag-dominant bundle verdict rules:
       - Any single item above its calibrated threshold, or carrying a hard
         integrity flag, forces the bundle verdict to at least UNCERTAIN or
         SYNTHETIC (never AUTHENTIC).
       - UNCERTAIN propagates upward: AUTHENTIC + UNCERTAIN cannot be AUTHENTIC.
       - AUTHENTIC is returned ONLY when every item in the bundle is AUTHENTIC
         within calibrated thresholds and carries zero hard integrity flags.
  3. Attach explicit per-item attribution identifying which item(s) drove the
     final bundle verdict, including scores, threshold breaches, and flags.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any, Dict, FrozenSet, List, Optional, Sequence, Tuple

try:
    from models import DetectorResult
    from aggregate import aggregate_results, AggregateOutcome
except ImportError:
    from orchestrator.app.models import DetectorResult
    from orchestrator.app.aggregate import aggregate_results, AggregateOutcome

# Weights for each modality in reference weighted-average scoring.
MODALITY_WEIGHTS: Dict[str, float] = {
    "video": 1.5,   # highest — visual manipulation is primary threat
    "image": 1.2,
    "audio": 1.0,
    "text":  0.8,   # text alone is less conclusive for synthetic media
}

SYNTHETIC_THRESHOLD = 0.65
AUTHENTIC_THRESHOLD = 0.35

# Hard integrity, tampering, provenance, and forensic manipulation flags.
# Any item carrying one of these flags cannot be certified AUTHENTIC regardless
# of its raw numerical score.
HARD_INTEGRITY_FLAGS: FrozenSet[str] = frozenset({
    # Cryptographic, stream, provenance, and metadata integrity failures
    "integrity_failure",
    "integrity_unknown",
    "integrity_violation",
    "integrity_breach",
    "integrity_compromised",
    "hard_integrity_flag",
    "hash_chain_broken",
    "hash_chain_failure",
    "hash_mismatch",
    "broken_hash_chain",
    "prnu_mismatch",
    "prnu_foreign_sensor",
    "foreign_sensor",
    "sequence_gap",
    "timestamp_anomaly",
    "timestamp_regression",
    "frame_replay",
    "replay_attack",
    "frame_injection",
    "tampering_detected",
    "tamper_detected",
    "metadata_tampered",
    "metadata_forged",
    "exif_tampered",
    "forged_metadata",
    "signature_invalid",
    "unauthenticated_source",
    "provenance_missing",
    "provenance_mismatch",
    "adversarial_unicode_stripped",
    "prompt_injection",
    "metadata_injection",
    # Hard detector manipulation / spoof / synthetic indicators
    "high_confidence_synthetic",
    "high_fake_probability",
    "face_swap_detected",
    "face_swap",
    "high_spoof_confidence",
    "voice_cloning_suspected",
    "graph_spectral_anomaly",
    "synthetic_voice",
    "frequency_anomaly",
    "audio_visual_mismatch",
    "stylometry_synthetic",
    "high_ai_probability",
    "uniform_low_perplexity",
})

_POSITIVE_FLAG_SUFFIXES = ("_ok", "_verified", "_intact", "_clean", "_valid")
_HARD_INTEGRITY_TOKENS = (
    "integrity_fail",
    "integrity_broken",
    "integrity_error",
    "integrity_violat",
    "integrity_breach",
    "integrity_compromis",
    "integrity_unknown",
    "hash_chain_broken",
    "hash_chain_fail",
    "hash_mismatch",
    "prnu_mismatch",
    "prnu_fail",
    "tamper",
    "forged",
    "frame_injection",
    "frame_replay",
    "replay_attack",
    "spoof_detected",
    "deepfake_detected",
    "manipulation_detected",
)


def is_hard_integrity_flag(flag: str) -> bool:
    """Return True if *flag* represents a hard integrity or manipulation violation."""
    norm = (flag or "").strip().lower()
    if not norm:
        return False
    if norm in HARD_INTEGRITY_FLAGS:
        return True
    if norm.startswith("no_") or norm.endswith(_POSITIVE_FLAG_SUFFIXES):
        return False
    return any(tok in norm for tok in _HARD_INTEGRITY_TOKENS)


def extract_hard_integrity_flags(flags: Sequence[str]) -> List[str]:
    """Return deduplicated hard integrity flags from *flags* preserving order."""
    seen = set()
    hard: List[str] = []
    for f in flags:
        if f not in seen and is_hard_integrity_flag(f):
            seen.add(f)
            hard.append(f)
    return hard


def _dedupe_flags(results: Sequence[DetectorResult]) -> List[str]:
    """Collect and deduplicate evidence flags across all detector results."""
    seen = set()
    collected: List[str] = []
    for r in results:
        if r.evidence and r.evidence.flags:
            for flag in r.evidence.flags:
                if flag not in seen:
                    seen.add(flag)
                    collected.append(flag)
    return collected


@dataclass
class ModalityScore:
    modality: str
    detector: str
    score: float          # 0.0 = AUTHENTIC … 1.0 = SYNTHETIC
    verdict: str          # AUTHENTIC | SYNTHETIC | UNCERTAIN | NO_RESULTS
    claim: str            # human-readable evidence claim
    flags: List[str] = field(default_factory=list)
    threshold_breached: bool = False
    breach_type: Optional[str] = None
    hard_integrity_flags: List[str] = field(default_factory=list)
    drove_verdict: bool = False
    attribution_reasons: List[str] = field(default_factory=list)


@dataclass
class ItemAttribution:
    item_id: str
    detector: str
    score: float
    verdict: str
    authentic_threshold: float
    synthetic_threshold: float
    threshold_breached: bool
    breach_type: Optional[str] = None
    hard_integrity_flags: List[str] = field(default_factory=list)
    all_flags: List[str] = field(default_factory=list)
    drove_verdict: bool = False
    reasons: List[str] = field(default_factory=list)

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


@dataclass
class BundleFusionResult:
    bundle_id: str
    bundle_score: float              # flag-dominant risk score (not diluted by averaging)
    bundle_verdict: str              # AUTHENTIC | SYNTHETIC | UNCERTAIN | NO_RESULTS
    modality_scores: List[ModalityScore] = field(default_factory=list)
    num_modalities: int = 0
    fusion_rule: str = "flag_dominant"
    weighted_average_score: float = 0.0
    verdict_drivers: List[str] = field(default_factory=list)
    item_attributions: List[ItemAttribution] = field(default_factory=list)
    attribution_summary: str = ""


def _resolve_thresholds(
    item_id: str,
    authentic_threshold: float,
    synthetic_threshold: float,
    item_thresholds: Optional[Dict[str, Tuple[float, float]]],
    calibrated_thresholds: Optional[Dict[str, float]],
) -> Tuple[float, float]:
    """Resolve (authentic_threshold, synthetic_threshold) for a bundle item."""
    if item_thresholds and item_id in item_thresholds:
        auth_t, synth_t = item_thresholds[item_id]
        return float(auth_t), float(synth_t)
    if calibrated_thresholds and item_id in calibrated_thresholds:
        cal_t = float(calibrated_thresholds[item_id])
        return cal_t, max(cal_t, float(synthetic_threshold))
    return float(authentic_threshold), float(synthetic_threshold)


def fuse_bundle(
    bundle_id: str,
    modality_results: Dict[str, List[DetectorResult]],
    item_thresholds: Optional[Dict[str, Tuple[float, float]]] = None,
    calibrated_thresholds: Optional[Dict[str, float]] = None,
    synthetic_threshold: float = SYNTHETIC_THRESHOLD,
    authentic_threshold: float = AUTHENTIC_THRESHOLD,
) -> BundleFusionResult:
    """
    Fuse per-item/modality DetectorResult lists into a BundleFusionResult
    using strictly flag-dominant rules.

    Args:
        bundle_id: The unique bundle identifier.
        modality_results: dict of item/modality -> list of DetectorResult
                          (output of bundle_router.route_bundle).
        item_thresholds: Optional per-item (authentic_threshold, synthetic_threshold) overrides.
        calibrated_thresholds: Optional per-item calibrated clean ceiling overrides.
        synthetic_threshold: Default threshold >= which item is SYNTHETIC (0.65).
        authentic_threshold: Default threshold <= which item is AUTHENTIC (0.35).
    """
    modality_scores: List[ModalityScore] = []
    item_attributions: List[ItemAttribution] = []
    weighted_score_sum = 0.0
    weight_sum = 0.0

    for item_id, results in modality_results.items():
        auth_t, synth_t = _resolve_thresholds(
            item_id, authentic_threshold, synthetic_threshold,
            item_thresholds, calibrated_thresholds,
        )
        agg_score, base_verdict = aggregate_results(results)

        claims = [
            r.evidence.claim for r in results
            if r.status == "ok" and r.evidence and r.evidence.claim
        ]
        claim = claims[0] if claims else ""
        flags = _dedupe_flags(results)
        hard_flags = extract_hard_integrity_flags(flags)

        usable = [r for r in results if r.status == "ok" and r.confidence is not None]
        detector_names = [r.detector for r in results] or ["unknown"]
        detector_label = results[0].detector if len(results) == 1 else ", ".join(detector_names)

        # Detect any individual detector breaching threshold inside a multi-detector item
        breaching_detectors = [
            r for r in usable if r.confidence > auth_t
        ]
        max_usable_score = max((r.confidence for r in usable), default=agg_score)

        # Effective item score & verdict: a breaching sub-detector cannot be averaged away
        item_score = agg_score
        if breaching_detectors and max_usable_score > item_score:
            item_score = round(max_usable_score, 4)

        reasons: List[str] = []
        threshold_breached = False
        breach_type: Optional[str] = None

        if base_verdict == AggregateOutcome.NO_RESULTS.value:
            item_verdict = AggregateOutcome.NO_RESULTS.value
            if hard_flags:
                # Even if detectors reported failure, a hard integrity flag must escalate
                item_verdict = AggregateOutcome.UNCERTAIN.value
                reasons.extend(f"hard_integrity_flag:{hf}" for hf in hard_flags)
            else:
                reasons.append("no_detector_results")
        else:
            if item_score >= synth_t:
                item_verdict = AggregateOutcome.SYNTHETIC.value
                threshold_breached = True
                breach_type = "synthetic_threshold"
                reasons.append(f"score_above_synthetic_threshold ({item_score:.4f} >= {synth_t:.2f})")
            elif item_score > auth_t:
                item_verdict = AggregateOutcome.UNCERTAIN.value
                threshold_breached = True
                breach_type = "uncertain_band"
                reasons.append(f"score_above_authentic_threshold ({item_score:.4f} > {auth_t:.2f})")
            else:
                item_verdict = AggregateOutcome.AUTHENTIC.value

            for r in breaching_detectors:
                if len(usable) > 1:
                    if r.confidence >= synth_t:
                        reasons.append(
                            f"detector_synthetic_threshold:{r.detector} ({r.confidence:.4f} >= {synth_t:.2f})"
                        )
                    else:
                        reasons.append(
                            f"detector_authentic_threshold:{r.detector} ({r.confidence:.4f} > {auth_t:.2f})"
                        )

            if hard_flags:
                reasons.extend(f"hard_integrity_flag:{hf}" for hf in hard_flags)
                if item_verdict == AggregateOutcome.AUTHENTIC.value:
                    item_verdict = AggregateOutcome.UNCERTAIN.value

        # Deduplicate reasons while preserving order
        reasons = list(dict.fromkeys(reasons))

        mod_score = ModalityScore(
            modality=item_id,
            detector=detector_label,
            score=item_score,
            verdict=item_verdict,
            claim=claim,
            flags=flags,
            threshold_breached=threshold_breached,
            breach_type=breach_type,
            hard_integrity_flags=hard_flags,
            drove_verdict=False,
            attribution_reasons=reasons,
        )
        modality_scores.append(mod_score)

        item_attributions.append(ItemAttribution(
            item_id=item_id,
            detector=detector_label,
            score=item_score,
            verdict=item_verdict,
            authentic_threshold=auth_t,
            synthetic_threshold=synth_t,
            threshold_breached=threshold_breached,
            breach_type=breach_type,
            hard_integrity_flags=hard_flags,
            all_flags=flags,
            drove_verdict=False,
            reasons=reasons,
        ))

        if base_verdict != AggregateOutcome.NO_RESULTS.value:
            w = MODALITY_WEIGHTS.get(item_id, 1.0)
            weighted_score_sum += agg_score * w
            weight_sum += w

    weighted_avg = round(weighted_score_sum / weight_sum, 4) if weight_sum > 0 else 0.0

    if not modality_scores:
        return BundleFusionResult(
            bundle_id=bundle_id,
            bundle_score=0.0,
            bundle_verdict=AggregateOutcome.NO_RESULTS.value,
            modality_scores=[],
            num_modalities=0,
            fusion_rule="flag_dominant",
            weighted_average_score=0.0,
            verdict_drivers=[],
            item_attributions=[],
            attribution_summary="No bundle items or detector results provided.",
        )

    valid_items = [m for m in modality_scores if m.verdict != AggregateOutcome.NO_RESULTS.value]
    no_result_items = [m for m in modality_scores if m.verdict == AggregateOutcome.NO_RESULTS.value]

    if not valid_items:
        # All items had NO_RESULTS and no hard flags escalated them
        driver_ids = [m.modality for m in no_result_items]
        for m, a in zip(modality_scores, item_attributions):
            m.drove_verdict = True
            a.drove_verdict = True
        return BundleFusionResult(
            bundle_id=bundle_id,
            bundle_score=0.0,
            bundle_verdict=AggregateOutcome.NO_RESULTS.value,
            modality_scores=modality_scores,
            num_modalities=len(modality_scores),
            fusion_rule="flag_dominant",
            weighted_average_score=0.0,
            verdict_drivers=driver_ids,
            item_attributions=item_attributions,
            attribution_summary=f"All items ({driver_ids}) failed or returned no detector results.",
        )

    synth_items = [m for m in valid_items if m.verdict == AggregateOutcome.SYNTHETIC.value]
    uncertain_items = [m for m in valid_items if m.verdict == AggregateOutcome.UNCERTAIN.value]
    auth_items = [m for m in valid_items if m.verdict == AggregateOutcome.AUTHENTIC.value]
    flagged_items = [
        m for m in valid_items
        if m.threshold_breached or m.hard_integrity_flags or m.verdict != AggregateOutcome.AUTHENTIC.value
    ]

    # Flag-dominant verdict resolution
    if not flagged_items and not no_result_items:
        # Every single item in the bundle is AUTHENTIC with zero hard integrity flags
        bundle_verdict = AggregateOutcome.AUTHENTIC.value
        bundle_score = weighted_avg
        driver_ids = [m.modality for m in auth_items]
        for m, a in zip(modality_scores, item_attributions):
            clean_reason = (
                f"within_authentic_threshold ({m.score:.4f} <= {a.authentic_threshold:.2f})"
            )
            m.drove_verdict = True
            m.attribution_reasons = [clean_reason, "no_hard_integrity_flags"]
            a.drove_verdict = True
            a.reasons = list(m.attribution_reasons)
        attribution_summary = (
            f"All {len(auth_items)} item(s) ({driver_ids}) scored within calibrated "
            "authentic thresholds with no hard integrity flags."
        )
    elif synth_items and not auth_items:
        # Unanimous SYNTHETIC, or SYNTHETIC + UNCERTAIN/NO_RESULTS with no AUTHENTIC claim
        bundle_verdict = AggregateOutcome.SYNTHETIC.value
        bundle_score = round(max(m.score for m in synth_items), 4)
        driver_set = {m.modality for m in synth_items}
        # Also include any hard-flagged uncertain items as contributing drivers
        for m in uncertain_items:
            if m.hard_integrity_flags:
                driver_set.add(m.modality)
        driver_ids = [m.modality for m in modality_scores if m.modality in driver_set]
        for m, a in zip(modality_scores, item_attributions):
            is_driver = m.modality in driver_set
            m.drove_verdict = is_driver
            a.drove_verdict = is_driver
        attribution_summary = (
            f"Bundle verdict SYNTHETIC driven by {driver_ids} "
            f"(no authentic items present)."
        )
    elif synth_items and (len(synth_items) / len(valid_items)) >= 0.75 and not no_result_items:
        # Strong majority (>= 75%) SYNTHETIC with minority AUTHENTIC/UNCERTAIN
        bundle_verdict = AggregateOutcome.SYNTHETIC.value
        bundle_score = round(max(m.score for m in synth_items), 4)
        driver_ids = [m.modality for m in synth_items]
        driver_set = set(driver_ids)
        for m, a in zip(modality_scores, item_attributions):
            is_driver = m.modality in driver_set
            m.drove_verdict = is_driver
            a.drove_verdict = is_driver
        attribution_summary = (
            f"Bundle verdict SYNTHETIC driven by majority ({len(synth_items)}/{len(valid_items)}) "
            f"synthetic item(s): {driver_ids}."
        )
    else:
        # Conflicting modalities (e.g. 1+ SYNTHETIC alongside AUTHENTIC),
        # UNCERTAIN items mixed with AUTHENTIC, all-UNCERTAIN, hard integrity flags,
        # or unverified NO_RESULTS alongside AUTHENTIC -> UNCERTAIN (never AUTHENTIC).
        bundle_verdict = AggregateOutcome.UNCERTAIN.value
        max_flagged_score = max((m.score for m in flagged_items), default=0.0)
        # Ensure escalated bundle_score never sits inside the clean AUTHENTIC band
        escalation_floor = round(authentic_threshold + 0.15, 4)
        bundle_score = round(max(max_flagged_score, escalation_floor), 4)

        driver_items = flagged_items if flagged_items else no_result_items
        driver_ids = [m.modality for m in driver_items]
        driver_set = set(driver_ids)
        for m, a in zip(modality_scores, item_attributions):
            is_driver = m.modality in driver_set
            m.drove_verdict = is_driver
            a.drove_verdict = is_driver

        detail_parts = []
        for a in item_attributions:
            if a.drove_verdict:
                detail_parts.append(f"{a.item_id} (score={a.score:.4f}, reasons={a.reasons})")
        attribution_summary = (
            f"Bundle verdict escalated to UNCERTAIN (flag-dominant rule); "
            f"driven by {driver_ids}: {'; '.join(detail_parts)}."
        )

    return BundleFusionResult(
        bundle_id=bundle_id,
        bundle_score=bundle_score,
        bundle_verdict=bundle_verdict,
        modality_scores=modality_scores,
        num_modalities=len(modality_scores),
        fusion_rule="flag_dominant",
        weighted_average_score=weighted_avg,
        verdict_drivers=driver_ids,
        item_attributions=item_attributions,
        attribution_summary=attribution_summary,
    )
