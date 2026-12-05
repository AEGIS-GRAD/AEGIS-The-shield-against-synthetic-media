"""
Regression and edge-case tests for flag-dominant bundle fusion (M3-L16) and
per-item verdict attribution in /orchestrate/bundle.
"""

from __future__ import annotations

import io
from unittest.mock import AsyncMock, patch

import pytest
from fastapi.testclient import TestClient

from orchestrator.app import main as orch_main
from orchestrator.app.aggregate import AggregateOutcome
from orchestrator.app.bundle_agreement import compute_agreement
from orchestrator.app.bundle_fusion import (
    AUTHENTIC_THRESHOLD,
    SYNTHETIC_THRESHOLD,
    fuse_bundle,
)
from orchestrator.app.models import DetectorEvidence, DetectorResult


def _res(
    detector: str,
    confidence: float | None,
    claim: str = "",
    flags: list[str] | None = None,
    status: str = "ok",
    error: str | None = None,
) -> DetectorResult:
    return DetectorResult(
        detector=detector,
        status=status,
        confidence=confidence if status == "ok" else None,
        raw_score=confidence if status == "ok" else None,
        latency_ms=10,
        model_version="test-v1",
        evidence=DetectorEvidence(claim=claim, flags=flags or []) if (claim or flags) else None,
        error=error,
    )


# ── 1. 1 flagged item out of N items (N = 2..8) never returns AUTHENTIC ──────

@pytest.mark.parametrize("n_items", [2, 3, 4, 5, 6, 7, 8])
def test_one_flagged_item_out_of_n_never_returns_authentic(n_items: int):
    """For every bundle size N in 2..8, 1 flagged item among N-1 clean items must NEVER return AUTHENTIC."""
    modality_results = {
        f"item_{i}": [_res(f"detector_{i}", 0.02, "Clean media", ["authentic_frames"])]
        for i in range(1, n_items)
    }
    modality_results[f"item_{n_items}"] = [
        _res(f"detector_{n_items}", 0.85, "Manipulated item", ["high_confidence_synthetic"])
    ]

    fusion = fuse_bundle(f"bundle-1-of-{n_items}", modality_results)
    agreement = compute_agreement(fusion)

    assert fusion.bundle_verdict != AggregateOutcome.AUTHENTIC.value
    assert fusion.bundle_verdict in (
        AggregateOutcome.UNCERTAIN.value,
        AggregateOutcome.SYNTHETIC.value,
    )
    assert fusion.bundle_score > AUTHENTIC_THRESHOLD
    assert fusion.verdict_drivers == [f"item_{n_items}"]
    assert agreement.state in ("disagree", "partial")


# ── 2. Original M3-L16 failure case reproductions ────────────────────────────

def test_m3_l16_reproduction_clean_video_flagged_text():
    """M3-L16 case 1: Video 0.02 + Text 0.90 (weighted avg 0.3261) must NOT return AUTHENTIC."""
    modality_results = {
        "video": [_res("video-classifier", 0.02, "Authentic frames", ["authentic_frames"])],
        "text": [_res("detector_text", 0.90, "LLM generated text", ["stylometry_synthetic"])],
    }

    fusion = fuse_bundle("m3-l16-video-text", modality_results)
    agreement = compute_agreement(fusion)

    assert fusion.weighted_average_score <= AUTHENTIC_THRESHOLD
    assert fusion.bundle_verdict == AggregateOutcome.UNCERTAIN.value
    assert fusion.bundle_score >= SYNTHETIC_THRESHOLD
    assert agreement.state == "disagree"
    assert fusion.verdict_drivers == ["text"]


def test_m3_l16_reproduction_clean_video_flagged_audio():
    """M3-L16 case 2: Video 0.02 + Audio 0.80 (weighted avg 0.3320) must NOT return AUTHENTIC."""
    modality_results = {
        "video": [_res("video-classifier", 0.02, "Authentic frames", ["authentic_frames"])],
        "audio": [_res("aasist", 0.80, "Spoofed voice detected", ["voice_cloning_suspected"])],
    }

    fusion = fuse_bundle("m3-l16-video-audio", modality_results)
    agreement = compute_agreement(fusion)

    assert fusion.weighted_average_score <= AUTHENTIC_THRESHOLD
    assert fusion.bundle_verdict == AggregateOutcome.UNCERTAIN.value
    assert fusion.bundle_score >= SYNTHETIC_THRESHOLD
    assert agreement.state == "disagree"
    assert fusion.verdict_drivers == ["audio"]


# ── 3. Hard integrity flag propagation even when raw scores are low/clean ────

@pytest.mark.parametrize(
    "hard_flag",
    [
        "hash_chain_broken",
        "prnu_mismatch",
        "tampering_detected",
        "metadata_tampered",
        "integrity_failure",
        "frame_injection",
    ],
)
def test_hard_integrity_flag_escalates_clean_scores(hard_flag: str):
    """A hard integrity flag must force non-AUTHENTIC even when every raw score is <= 0.05."""
    modality_results = {
        "video": [_res("video-classifier", 0.03, "Low pixel score", [hard_flag])],
        "audio": [_res("aasist", 0.04, "Clean speech", ["bonafide_speech"])],
        "image": [_res("detector_image", 0.02, "Clean image")],
    }

    fusion = fuse_bundle(f"hard-flag-{hard_flag}", modality_results)
    agreement = compute_agreement(fusion)

    assert fusion.bundle_verdict == AggregateOutcome.UNCERTAIN.value
    assert fusion.bundle_score > AUTHENTIC_THRESHOLD
    assert fusion.verdict_drivers == ["video"]
    assert agreement.state != "agree_authentic"

    video_attr = next(a for a in fusion.item_attributions if a.item_id == "video")
    assert video_attr.drove_verdict is True
    assert hard_flag in video_attr.hard_integrity_flags
    assert any(hard_flag in r for r in video_attr.reasons)


def test_hard_integrity_flag_on_failed_detector_still_blocks_authentic():
    """Even if a detector errored out, an attached hard integrity flag must block AUTHENTIC."""
    modality_results = {
        "video": [_res("video-classifier", None, "Hash chain failed", ["hash_chain_broken"], status="failed", error="integrity abort")],
        "audio": [_res("aasist", 0.04, "Clean speech", ["bonafide_speech"])],
    }

    fusion = fuse_bundle("failed-with-flag", modality_results)

    assert fusion.bundle_verdict == AggregateOutcome.UNCERTAIN.value
    assert fusion.verdict_drivers == ["video"]


def test_positive_clean_flags_do_not_false_trigger():
    """Benign/positive AEGIS flags must NOT prevent AUTHENTIC when scores are clean."""
    modality_results = {
        "video": [_res("video-classifier", 0.05, "Clean video", ["authentic_frames", "integrity_ok"])],
        "audio": [_res("aasist", 0.06, "Clean speech", ["bonafide_speech"])],
        "text": [_res("detector_text", 0.08, "Human prose", ["likely_human_authored", "natural_burstiness"])],
    }

    fusion = fuse_bundle("clean-positive-flags", modality_results)
    agreement = compute_agreement(fusion)

    assert fusion.bundle_verdict == AggregateOutcome.AUTHENTIC.value
    assert agreement.state == "agree_authentic"
    assert all(not a.hard_integrity_flags for a in fusion.item_attributions)


# ── 4. Conflicting modalities (video vs audio) ───────────────────────────────

def test_conflicting_modalities_clean_video_flagged_audio():
    """Clean video + flagged audio -> UNCERTAIN with audio attributed and disagreement preserved."""
    modality_results = {
        "video": [_res("video-classifier", 0.05, "No visual tampering", ["authentic_frames"])],
        "audio": [_res("aasist", 0.88, "Synthetic voice clone", ["high_spoof_confidence"])],
    }

    fusion = fuse_bundle("conflict-v-real-a-fake", modality_results)
    agreement = compute_agreement(fusion)

    assert fusion.bundle_verdict == AggregateOutcome.UNCERTAIN.value
    assert agreement.state == "disagree"
    assert agreement.fake_votes == 1
    assert agreement.real_votes == 1
    assert "audio" in agreement.conflicting_modalities
    assert fusion.verdict_drivers == ["audio"]


def test_conflicting_modalities_flagged_video_clean_audio():
    """Flagged video + clean audio -> UNCERTAIN with video attributed and disagreement preserved."""
    modality_results = {
        "video": [_res("video-classifier", 0.91, "Face-swap boundary artifacts", ["face_swap_detected"])],
        "audio": [_res("aasist", 0.06, "Bonafide human voice", ["bonafide_speech"])],
    }

    fusion = fuse_bundle("conflict-v-fake-a-real", modality_results)
    agreement = compute_agreement(fusion)

    assert fusion.bundle_verdict == AggregateOutcome.UNCERTAIN.value
    assert agreement.state == "disagree"
    assert "video" in agreement.conflicting_modalities
    assert fusion.verdict_drivers == ["video"]


# ── 5. UNCERTAIN propagation (all-UNCERTAIN & mixed AUTHENTIC + UNCERTAIN) ───

def test_all_uncertain_bundle_returns_uncertain():
    """All-UNCERTAIN bundle must return UNCERTAIN and attribute all uncertain items."""
    modality_results = {
        "video": [_res("video-classifier", 0.45, "Borderline frames", ["borderline_frames"])],
        "audio": [_res("aasist", 0.52, "Ambiguous acoustic cue")],
        "text": [_res("detector_text", 0.48, "Uncertain authorship", ["uncertain_authorship_band"])],
    }

    fusion = fuse_bundle("all-uncertain", modality_results)
    agreement = compute_agreement(fusion)

    assert fusion.bundle_verdict == AggregateOutcome.UNCERTAIN.value
    assert fusion.verdict_drivers == ["video", "audio", "text"]
    assert agreement.state == "disagree"
    assert set(agreement.conflicting_modalities) == {"video", "audio", "text"}


def test_mixed_authentic_and_uncertain_propagates_upward():
    """3 clean AUTHENTIC items + 1 UNCERTAIN item must propagate UNCERTAIN upward."""
    modality_results = {
        "video": [_res("video-classifier", 0.04, "Clean video")],
        "image": [_res("detector_image", 0.05, "Clean image")],
        "audio": [_res("aasist", 0.06, "Clean audio")],
        "text": [_res("detector_text", 0.42, "Slightly elevated AI likelihood")],
    }

    fusion = fuse_bundle("mixed-auth-uncertain", modality_results)
    agreement = compute_agreement(fusion)

    assert fusion.weighted_average_score <= AUTHENTIC_THRESHOLD
    assert fusion.bundle_verdict == AggregateOutcome.UNCERTAIN.value
    assert fusion.verdict_drivers == ["text"]
    assert agreement.state == "partial"
    assert "text" in agreement.conflicting_modalities


# ── 6. All-AUTHENTIC & All-SYNTHETIC & Majority-SYNTHETIC bundles ────────────

def test_all_authentic_bundle_returns_authentic():
    """Bundle returns AUTHENTIC ONLY when every item is AUTHENTIC with zero hard integrity flags."""
    modality_results = {
        "video": [_res("video-classifier", 0.05, "Clean frames", ["authentic_frames"])],
        "image": [_res("detector_image", 0.08, "Natural sensor noise")],
        "audio": [_res("aasist", 0.04, "Bonafide speech", ["bonafide_speech"])],
        "text": [_res("detector_text", 0.12, "Human prose", ["likely_human_authored"])],
    }

    fusion = fuse_bundle("all-authentic", modality_results)
    agreement = compute_agreement(fusion)

    assert fusion.bundle_verdict == AggregateOutcome.AUTHENTIC.value
    assert fusion.bundle_score <= AUTHENTIC_THRESHOLD
    assert agreement.state == "agree_authentic"
    assert agreement.real_votes == 4
    assert agreement.fake_votes == 0
    assert all(not a.threshold_breached for a in fusion.item_attributions)
    assert all(not a.hard_integrity_flags for a in fusion.item_attributions)


def test_all_synthetic_bundle_returns_synthetic():
    """All-SYNTHETIC bundle returns SYNTHETIC with all items driving."""
    modality_results = {
        "image": [_res("detector_image", 0.92, "GAN grid", ["frequency_anomaly"])],
        "text": [_res("detector_text", 0.89, "LLM stylometry", ["stylometry_synthetic"])],
    }

    fusion = fuse_bundle("all-synthetic", modality_results)
    agreement = compute_agreement(fusion)

    assert fusion.bundle_verdict == AggregateOutcome.SYNTHETIC.value
    assert fusion.bundle_score >= SYNTHETIC_THRESHOLD
    assert agreement.state == "agree_synthetic"
    assert fusion.verdict_drivers == ["image", "text"]


def test_majority_synthetic_partial_agreement_returns_synthetic():
    """3 of 4 modalities SYNTHETIC + 1 AUTHENTIC -> SYNTHETIC with 3 synthetic drivers."""
    modality_results = {
        "image": [_res("detector_image", 0.88, "GAN artifacts", ["frequency_anomaly"])],
        "video": [_res("video-classifier", 0.91, "Face-swap", ["face_swap_detected"])],
        "audio": [_res("aasist", 0.84, "Cloned voice", ["synthetic_voice"])],
        "text": [_res("detector_text", 0.10, "Human caption")],
    }

    fusion = fuse_bundle("partial-3-of-4-synth", modality_results)
    agreement = compute_agreement(fusion)

    assert fusion.bundle_verdict == AggregateOutcome.SYNTHETIC.value
    assert agreement.state == "partial"
    assert agreement.conflicting_modalities == ["text"]
    assert fusion.verdict_drivers == ["image", "video", "audio"]


# ── 7. Multi-detector item, custom thresholds, NO_RESULTS edge cases ─────────

def test_secondary_detector_breach_and_flags_not_lost_within_modality():
    """Within a single multi-detector item, a secondary detector breach or flag must not be diluted."""
    modality_results = {
        "video": [
            _res("video-classifier", 0.02, "Clean spatial frames", ["authentic_frames"]),
            _res("rppg", 0.72, "Flat BVP pulse", ["atypical_heart_rate", "tampering_detected"]),
        ],
        "audio": [_res("aasist", 0.05, "Clean speech", ["bonafide_speech"])],
    }

    fusion = fuse_bundle("multi-det-video", modality_results)

    assert fusion.bundle_verdict == AggregateOutcome.UNCERTAIN.value
    assert fusion.verdict_drivers == ["video"]
    video_score = next(m for m in fusion.modality_scores if m.modality == "video")
    assert "tampering_detected" in video_score.flags
    assert "tampering_detected" in video_score.hard_integrity_flags
    assert video_score.threshold_breached is True


def test_custom_calibrated_threshold_breach_blocks_authentic():
    """Item exceeding its custom calibrated threshold forces UNCERTAIN even if <= 0.35."""
    modality_results = {
        "video": [_res("video-classifier", 0.05, "Clean")],
        "audio": [_res("aasist", 0.30, "Elevated under calibrated audio threshold")],
    }

    fusion = fuse_bundle(
        "custom-calibrated",
        modality_results,
        calibrated_thresholds={"audio": 0.25},
    )

    assert fusion.bundle_verdict == AggregateOutcome.UNCERTAIN.value
    assert fusion.verdict_drivers == ["audio"]
    audio_attr = next(a for a in fusion.item_attributions if a.item_id == "audio")
    assert audio_attr.threshold_breached is True
    assert audio_attr.authentic_threshold == 0.25


def test_partial_no_results_prevents_authentic():
    """1 AUTHENTIC item + 1 failed NO_RESULTS item must NOT return AUTHENTIC."""
    modality_results = {
        "video": [_res("video-classifier", 0.04, "Clean video")],
        "audio": [_res("aasist", None, "", status="failed", error="timeout")],
    }

    fusion = fuse_bundle("partial-no-results", modality_results)

    assert fusion.bundle_verdict == AggregateOutcome.UNCERTAIN.value
    assert fusion.verdict_drivers == ["audio"]


def test_all_no_results_returns_no_results():
    """All items failing returns NO_RESULTS and insufficient agreement."""
    modality_results = {
        "video": [_res("video-classifier", None, "", status="failed", error="down")],
        "audio": [_res("aasist", None, "", status="failed", error="down")],
    }

    fusion = fuse_bundle("all-failed", modality_results)
    agreement = compute_agreement(fusion)

    assert fusion.bundle_verdict == AggregateOutcome.NO_RESULTS.value
    assert agreement.state == "insufficient"


# ── 8. Per-item attribution accuracy ─────────────────────────────────────────

def test_per_item_attribution_accurately_names_multiple_drivers():
    """Per-item attribution identifies exact driving items, scores, breaches, and integrity flags."""
    modality_results = {
        "video": [_res("video-classifier", 0.04, "Clean frames", ["authentic_frames"])],
        "image": [_res("detector_image", 0.78, "GAN grid", ["frequency_anomaly"])],
        "audio": [_res("aasist", 0.10, "Low score with broken hash", ["hash_chain_broken"])],
        "text": [_res("detector_text", 0.05, "Clean text", ["likely_human_authored"])],
    }

    fusion = fuse_bundle("attribution-check", modality_results)

    assert fusion.bundle_verdict == AggregateOutcome.UNCERTAIN.value
    assert fusion.verdict_drivers == ["image", "audio"]
    assert "image" in fusion.attribution_summary
    assert "audio" in fusion.attribution_summary

    by_id = {a.item_id: a for a in fusion.item_attributions}
    assert by_id["video"].drove_verdict is False
    assert by_id["text"].drove_verdict is False

    assert by_id["image"].drove_verdict is True
    assert by_id["image"].threshold_breached is True
    assert by_id["image"].breach_type == "synthetic_threshold"
    assert by_id["image"].score == pytest.approx(0.78, abs=1e-4)

    assert by_id["audio"].drove_verdict is True
    assert by_id["audio"].threshold_breached is False
    assert by_id["audio"].hard_integrity_flags == ["hash_chain_broken"]
    assert any("hash_chain_broken" in r for r in by_id["audio"].reasons)


# ── 9. End-to-end /orchestrate/bundle HTTP endpoint verification ─────────────

def test_orchestrate_bundle_endpoint_flag_dominant_and_attribution_e2e():
    """POST /orchestrate/bundle enforces flag-dominant fusion, preserves cross_modal_agreement, and returns attribution."""
    client = TestClient(orch_main.app)

    fake_routed = {
        "video": [_res("video-classifier", 0.02, "Clean frames", ["authentic_frames"])],
        "text": [_res("detector_text", 0.90, "Synthetic LLM text", ["stylometry_synthetic"])],
    }

    with patch.object(orch_main, "route_bundle", new=AsyncMock(return_value=fake_routed)):
        resp = client.post(
            "/orchestrate/bundle",
            data={"bundle_id": "m3-l16-e2e", "text": "Synthetic caption sample for bundle verification."},
            files={"video": ("clip.mp4", io.BytesIO(b"\x00\x00\x00\x18ftypmp42"), "video/mp4")},
        )

    assert resp.status_code == 200, resp.text
    body = resp.json()

    assert body["bundle_verdict"] == "UNCERTAIN"
    assert body["bundle_score"] > AUTHENTIC_THRESHOLD
    assert body["fusion_rule"] == "flag_dominant"
    assert body["verdict_drivers"] == ["text"]
    assert "text" in body["attribution_summary"]

    # Cross-modal agreement view preserved intact
    cma = body["cross_modal_agreement"]
    assert cma["state"] == "disagree"
    assert cma["fake_votes"] == 1
    assert cma["real_votes"] == 1
    assert "text" in cma["conflicting_modalities"] or "video" in cma["conflicting_modalities"]

    # Per-item attribution present on both item_attributions and per_modality
    attrs = {a["item_id"]: a for a in body["item_attributions"]}
    assert attrs["text"]["drove_verdict"] is True
    assert attrs["text"]["threshold_breached"] is True
    assert attrs["video"]["drove_verdict"] is False
