"""
Month 3 Task 2 — Judge-side rPPG optical-gate discounting.

Checks that:
  * a skipped (not_applicable) rPPG becomes a coverage gap, never a vote,
  * an authentic rPPG reading under degraded optics is never read as authentic,
  * a synthetic rPPG reading under degraded optics is discounted,
  * the Judge cross-examination and LLM prompt carry the gate.
"""

import pytest

from debate.claim_wrapper import wrap_detector_response
from debate.judge_agent import JudgeAgent
from debate.schemas import ClaimPolarity, JudgeVerdictClass, OperatingConditions


DEGRADED = OperatingConditions(
    duration_seconds=10.0,
    mean_luminance=25.0,
    face_detected=True,
    audio_present=False,
    face_ratio=0.9,
    optical_flags=["rppg_gate_low_luminance"],
)
CLEAN = OperatingConditions(
    duration_seconds=10.0, mean_luminance=120.0, face_detected=True, audio_present=False, face_ratio=1.0
)


def _rppg(score, verdict):
    return {
        "job_id": "job-gate",
        "confidence": 0.9,
        "score": score,
        "raw_score": score,
        "verdict": verdict,
        "estimated_bpm": 72.0,
        "input_quality": 1.0,
        "latency_ms": 10,
        "model_version": "rppg-v1",
        "evidence": {"claim": "pulse analysis", "flags": []},
    }


def _vc(conf):
    return {
        "job_id": "job-gate",
        "confidence": conf,
        "raw_score": conf,
        "latency_ms": 10,
        "model_version": "effnet",
        "evidence": {"claim": "frame analysis", "flags": []},
    }


def _not_applicable_rppg():
    return {
        "job_id": "job-gate",
        "status": "not_applicable",
        "confidence": 0.5,
        "raw_score": None,
        "latency_ms": 0,
        "model_version": "rppg-gate",
        "evidence": {
            "claim": "rPPG optical gate: mean_luminance=25.0 < 40.0 (returns not_applicable)",
            "flags": ["not_applicable", "rppg_gate_low_luminance"],
        },
    }


@pytest.fixture
def judge():
    return JudgeAgent(mode="deterministic")


def test_skipped_rppg_is_coverage_gap():
    c = wrap_detector_response("rppg", _not_applicable_rppg(), DEGRADED)
    assert c.polarity == ClaimPolarity.NOT_APPLICABLE
    assert c.coverage_gap is True
    assert c.effective_confidence == 0.5


def test_authentic_rppg_under_degraded_optics_is_not_authentic():
    c = wrap_detector_response("rppg", _rppg(0.10, "authentic"), DEGRADED)
    assert c.polarity == ClaimPolarity.INCONCLUSIVE
    assert c.coverage_gap is True
    assert "rppg_degraded_optics" in c.flags


def test_authentic_rppg_under_clean_optics_unchanged():
    c = wrap_detector_response("rppg", _rppg(0.10, "authentic"), CLEAN)
    assert c.polarity == ClaimPolarity.AUTHENTIC
    assert c.coverage_gap is False


def test_synthetic_rppg_under_degraded_optics_is_attenuated():
    c = wrap_detector_response("rppg", _rppg(0.90, "synthetic"), DEGRADED)
    assert c.polarity == ClaimPolarity.SYNTHETIC
    assert c.attenuation_factors.luminance_factor <= 0.3
    assert c.effective_confidence < 0.65


def test_skipped_rppg_never_votes_authentic(judge):
    # Only a borderline video-classifier + a skipped rPPG: must not certify AUTHENTIC on rPPG's account.
    report = judge.judge_file(
        raw_responses={"video-classifier": _vc(0.5), "rppg": _not_applicable_rppg()},
        conditions=DEGRADED,
        job_id="job-gate",
    )
    assert report.verdict.final_verdict != JudgeVerdictClass.AUTHENTIC
    for adj in report.verdict.adjudications:
        assert adj.detector_id != "rppg"


def test_degraded_authentic_rppg_does_not_carry_authentic_verdict(judge):
    report = judge.judge_file(
        raw_responses={"video-classifier": _vc(0.5), "rppg": _rppg(0.05, "authentic")},
        conditions=DEGRADED,
        job_id="job-gate",
    )
    assert report.verdict.final_verdict != JudgeVerdictClass.AUTHENTIC


def test_degraded_synthetic_rppg_is_discounted_in_adjudication(judge):
    report = judge.judge_file(
        raw_responses={"video-classifier": _vc(0.10), "rppg": _rppg(0.95, "synthetic")},
        conditions=DEGRADED,
        job_id="job-gate",
    )
    rppg_adj = [a for a in report.verdict.adjudications if a.detector_id == "rppg"]
    if rppg_adj:
        assert rppg_adj[0].accepted_confidence == 0.5
        assert rppg_adj[0].discount_reason is not None


def test_cross_examination_reports_optical_gate(judge):
    c = wrap_detector_response("rppg", _rppg(0.9, "synthetic"), DEGRADED)
    findings = judge.cross_examine([c], DEGRADED)
    assert any("optical gate" in f.finding.lower() for f in findings)
    assert not any("optical gate" in f.finding.lower() for f in judge.cross_examine([c], CLEAN))


def test_judge_prompt_contains_gate_rule():
    import inspect
    from debate import judge_prompt

    assert "rPPG optical gate" in inspect.getsource(judge_prompt.build_judge_prompt)
