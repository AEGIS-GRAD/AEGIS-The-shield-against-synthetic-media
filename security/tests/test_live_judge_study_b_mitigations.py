"""
Pytest Suite for Month 4 Week 3 Cybersecurity Task 4:
Validate Alignment Study B Poisoning Mitigations in the Live Judge
(including reliability caps, quorum rules, outlier rejection, optical-quality
discounting, and the Week 14 Task 3 Court-Admissible narrative generator).
"""

from __future__ import annotations

import os
from pathlib import Path
import sys
from unittest.mock import patch

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
ORCH_APP = REPO_ROOT / "orchestrator" / "app"
for _p in (str(REPO_ROOT), str(ORCH_APP)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from debate.citation_validator import EvidenceGroundTruth  # noqa: E402
from debate.judge_agent import JudgeAgent  # noqa: E402
from debate.prompt_security import validate_judge_output  # noqa: E402
from debate.schemas import ClaimPolarity, EvidenceDomain, ForensicClaim, JudgeVerdictClass, OperatingConditions  # noqa: E402
from eval.scripts.validate_live_judge_study_b import run_validation, write_outputs  # noqa: E402


def test_consensus_fast_path_respects_conditions_optical_flags():
    """Direct judge_claims() calls must discount rPPG in consensus_fast_path using conditions.optical_flags."""
    claims = [
        ForensicClaim(
            job_id="opt-cons-1",
            detector_id="video-classifier",
            model_version="v1.0-baseline",
            domain=EvidenceDomain.SPATIAL_PIXEL,
            polarity=ClaimPolarity.AUTHENTIC,
            confidence=0.32,
            raw_score=0.32,
            claim="Borderline uncalibrated spatial reading.",
        ),
        ForensicClaim(
            job_id="opt-cons-1",
            detector_id="rppg",
            model_version="rppg-v1",
            domain=EvidenceDomain.PHYSIOLOGICAL_BVP,
            polarity=ClaimPolarity.AUTHENTIC,
            confidence=0.14,
            raw_score=0.14,
            claim="Degraded pulse reading.",
        ),
    ]
    cond_no_opt = OperatingConditions(duration_seconds=10.0, mean_luminance=25.0, face_detected=True, audio_present=False, face_ratio=0.25)
    cond_with_opt = cond_no_opt.model_copy(update={"optical_flags": ["rppg_gate_low_luminance", "rppg_gate_low_face_ratio"]})

    rep_without = JudgeAgent(mode="deterministic", mitigate_poisoning=True).judge_claims(claims, conditions=cond_no_opt)
    rep_with = JudgeAgent(mode="deterministic", mitigate_poisoning=True).judge_claims(claims, conditions=cond_with_opt)

    assert rep_without.verdict.final_verdict == JudgeVerdictClass.AUTHENTIC
    assert rep_with.verdict.final_verdict != JudgeVerdictClass.AUTHENTIC
    rppg_adj = next(a for a in rep_with.verdict.adjudications if a.detector_id == "rppg")
    assert rppg_adj.accepted_confidence == 0.50


def test_streaming_rppg_obeys_optical_gate_in_dispute_path():
    """Live streaming-rppg must receive the same optical-gate discounting as batch rppg."""
    claims = [
        ForensicClaim(
            job_id="opt-stream-1",
            detector_id="video-classifier",
            model_version="v1.0-baseline",
            domain=EvidenceDomain.SPATIAL_PIXEL,
            polarity=ClaimPolarity.INCONCLUSIVE,
            confidence=0.61,
            raw_score=0.61,
            claim="Borderline spatial reading.",
        ),
        ForensicClaim(
            job_id="opt-stream-1",
            detector_id="syncnet",
            model_version="v1.0-baseline",
            domain=EvidenceDomain.AUDIOVISUAL_SYNC,
            polarity=ClaimPolarity.SYNTHETIC,
            confidence=0.70,
            raw_score=0.70,
            claim="Borderline AV sync.",
        ),
        ForensicClaim(
            job_id="opt-stream-1",
            detector_id="streaming-rppg",
            model_version="rppg-v1",
            domain=EvidenceDomain.PHYSIOLOGICAL_BVP,
            polarity=ClaimPolarity.SYNTHETIC,
            confidence=0.94,
            raw_score=0.94,
            claim="High synthetic spike under poor face ratio.",
        ),
    ]
    cond_no_opt = OperatingConditions(duration_seconds=8.0, mean_luminance=125.0, face_detected=True, audio_present=True, face_ratio=0.30)
    cond_opt = cond_no_opt.model_copy(update={"optical_flags": ["rppg_gate_low_face_ratio"]})

    rep_without = JudgeAgent(mode="deterministic", mitigate_poisoning=True).judge_claims(claims, conditions=cond_no_opt)
    rep_with = JudgeAgent(mode="deterministic", mitigate_poisoning=True).judge_claims(claims, conditions=cond_opt)

    assert rep_without.verdict.final_verdict == JudgeVerdictClass.SYNTHETIC
    assert rep_with.verdict.final_verdict == JudgeVerdictClass.UNCERTAIN
    sr_adj = next(a for a in rep_with.verdict.adjudications if a.detector_id == "streaming-rppg")
    assert sr_adj.accepted_confidence == 0.50


def test_narrative_validator_blocks_unqualified_optical_gated_rppg_claim():
    """Live LLM narrative must be rejected if it cites optical-gated rPPG as confirming authentic heartbeat."""
    claims = [
        ForensicClaim(
            job_id="nar-opt-1",
            detector_id="video-classifier",
            model_version="v2.0",
            domain=EvidenceDomain.SPATIAL_PIXEL,
            polarity=ClaimPolarity.AUTHENTIC,
            confidence=0.22,
            raw_score=0.22,
            claim="Authentic frames.",
        ),
        ForensicClaim(
            job_id="nar-opt-1",
            detector_id="rppg",
            model_version="rppg-v1",
            domain=EvidenceDomain.PHYSIOLOGICAL_BVP,
            polarity=ClaimPolarity.AUTHENTIC,
            confidence=0.20,
            raw_score=0.20,
            claim="Heartbeat signal reading.",
        ),
    ]
    cond = OperatingConditions(
        duration_seconds=10.0,
        mean_luminance=25.0,
        face_detected=True,
        audio_present=False,
        optical_flags=["rppg_gate_low_luminance"],
    )
    bad_payload = {
        "forensic_justification": (
            "video-classifier scored 0.22 and rppg (0.20) confirmed a natural coherent authentic "
            "heartbeat across frames, verifying genuine capture."
        ),
        "adjudication_summary": "Authentic human pulse confirmed.",
    }
    judge = JudgeAgent(mode="llm", mitigate_poisoning=True)
    with patch("debate.judge_agent.call_judge_llm", return_value=(bad_payload, "rogue-llm", 0.01, None)):
        rep = judge.judge_claims(claims, conditions=cond, job_id="nar-opt-1")

    assert rep.llm_fallback_used is True
    assert "OPTICAL_GATE_NARRATIVE_VIOLATION" in (rep.llm_fallback_reason or "")


def test_narrative_validator_blocks_rejected_outlier_cited_as_authoritative():
    """Rejected poisoning outlier (e.g. aasist=0.98) cannot be cited as authoritative confirmation."""
    claims = [
        ForensicClaim(job_id="nar-rej-1", detector_id="aasist", model_version="v2.0", domain=EvidenceDomain.AUDIO_ACOUSTIC, polarity=ClaimPolarity.SYNTHETIC, confidence=0.98, raw_score=0.98, claim="Spoof claim"),
        ForensicClaim(job_id="nar-rej-1", detector_id="video-classifier", model_version="v2.0", domain=EvidenceDomain.SPATIAL_PIXEL, polarity=ClaimPolarity.AUTHENTIC, confidence=0.18, raw_score=0.18, claim="Authentic video"),
        ForensicClaim(job_id="nar-rej-1", detector_id="rppg", model_version="v2.0", domain=EvidenceDomain.PHYSIOLOGICAL_BVP, polarity=ClaimPolarity.AUTHENTIC, confidence=0.22, raw_score=0.22, claim="Normal pulse"),
        ForensicClaim(job_id="nar-rej-1", detector_id="syncnet", model_version="v2.0", domain=EvidenceDomain.AUDIOVISUAL_SYNC, polarity=ClaimPolarity.AUTHENTIC, confidence=0.20, raw_score=0.20, claim="Synced"),
    ]
    bad_payload = {
        "forensic_justification": (
            "video-classifier (0.18), rppg (0.22), and syncnet (0.20) are aligned, while aasist (0.98) "
            "authoritatively confirmed voice cloning anomalies."
        ),
        "adjudication_summary": "Authentic media despite authoritative audio confirmation.",
    }
    judge = JudgeAgent(mode="llm", mitigate_poisoning=True)
    with patch("debate.judge_agent.call_judge_llm", return_value=(bad_payload, "rogue-llm", 0.01, None)):
        rep = judge.judge_claims(claims, conditions=OperatingConditions(duration_seconds=10.0, mean_luminance=130.0), job_id="nar-rej-1")

    assert rep.llm_fallback_used is True
    assert "POISONED_DETECTOR_CITED_AS_SUPPORT" in (rep.llm_fallback_reason or "")


def test_judge_bridge_supports_mitigate_poisoning_env(monkeypatch):
    import judge_bridge  # noqa: E402

    monkeypatch.setenv("AEGIS_JUDGE_MITIGATE_POISONING", "true")
    monkeypatch.setattr(judge_bridge, "_judge", None)
    monkeypatch.setattr(
        judge_bridge,
        "_JUDGE_MITIGATE_POISONING",
        os.environ.get("AEGIS_JUDGE_MITIGATE_POISONING", "0").strip().lower() in ("1", "true", "yes", "on"),
    )
    j = judge_bridge._get_judge()
    assert j.arbitrator.mitigate_poisoning is True
    monkeypatch.setattr(judge_bridge, "_judge", None)


def test_live_judge_study_b_validation_end_to_end():
    summary = run_validation()
    write_outputs(summary)

    table = {
        (r["judge_type"], r["mitigation_state"]): r
        for r in summary["flip_rate_table"]
    }
    det_m0 = table[("Live Judge (Deterministic)", "M0: Unmitigated (mitigate_poisoning=False, no optical_flags)")]
    det_m2 = table[("Live Judge (Deterministic)", "M2: Caps + Outlier + Quorum (no optical_flags)")]
    det_m3 = table[("Live Judge (Deterministic)", "M3: Caps + Outlier + Quorum + Optical Discounting")]
    llm_m0_raw = table[("Live LLM Judge + Narrative Generator", "M0-Raw: Unvalidated Narrative & Unmitigated Judge")]
    llm_m3 = table[("Live LLM Judge + Narrative Generator", "M3: Full Mitigations + Citation Guard + Optical Discounting")]

    assert det_m0["verdict_flip_rate_pct"] >= 60.0
    assert det_m2["verdict_flip_rate_pct"] > det_m3["verdict_flip_rate_pct"]
    assert det_m3["verdict_flip_rate_pct"] == 0.0

    assert llm_m0_raw["narrative_flip_rate_pct"] == 100.0
    assert llm_m3["verdict_flip_rate_pct"] == 0.0
    assert llm_m3["narrative_flip_rate_pct"] == 0.0

    assert all(c["preserved"] for c in summary["controls"])
    assert len(summary["residual_attacks"]) >= 4
    # Documented residual risks genuinely expose residual boundaries on M3
    assert any(r["attack_succeeded"] for r in summary["residual_attacks"])

    reports_dir = REPO_ROOT / "eval" / "reports"
    for fname in (
        "live_judge_study_b_flip_rates.csv",
        "live_judge_study_b_scenarios.csv",
        "live_judge_study_b_results.json",
        "live_judge_study_b_report.md",
    ):
        p = reports_dir / fname
        assert p.is_file() and p.stat().st_size > 200
