"""
Task 6 Verification Suite (22 Test Cases):
  - Grounded sentence-level citation validation & rejection
  - Structured report sections (findings, limitations, dissent, confidence)
  - rPPG optical-quality discounting
  - Text OOD-aware discounting & Stylometry vs. DeBERTa triage
  - Disagreement & LLM fallback enforcement
"""

import pytest
from unittest.mock import patch

from debate.citation_validator import (
    EvidenceGroundTruth,
    validate_grounded_sentences,
)
from debate.grounded_narrative import (
    collect_valid_citation_ids,
    parse_and_validate_llm_structured_narrative,
)
from debate.judge_agent import JudgeAgent
from debate.schemas import JudgeVerdictClass, OperatingConditions


@pytest.fixture
def judge():
    return JudgeAgent(mode="deterministic")


def _vc(conf, job_id="job-t6"):
    return {
        "job_id": job_id, "confidence": conf, "raw_score": conf,
        "latency_ms": 20, "model_version": "efficientnet-b0-v2.1",
        "evidence": {"claim": f"Spatial score {conf:.2f}.", "flags": []},
    }


def _rppg(score, verdict, flags=None, job_id="job-t6"):
    return {
        "job_id": job_id, "confidence": 0.9, "score": score, "raw_score": score,
        "verdict": verdict, "estimated_bpm": 72.0, "input_quality": 1.0,
        "latency_ms": 15, "model_version": "rppg-v1",
        "evidence": {"claim": "Pulse signal analyzed.", "flags": flags or []},
    }


def _text(conf, flags=None, job_id="job-t6", status="ok"):
    return {
        "job_id": job_id, "status": status, "confidence": conf, "raw_score": conf,
        "latency_ms": 50, "model_version": "desklib-v1.01-fp16",
        "evidence": {"claim": f"Desklib score {conf:.2f}.", "flags": flags or []},
    }


# ── Group A: Sentence-Level Citation Grounding (6 tests) ─────────────────────

def test_01_deterministic_narrative_has_all_four_sections(judge):
    report = judge.judge_file({"video-classifier": _vc(0.92), "rppg": _rppg(0.88, "synthetic")}, job_id="job-01")
    sn = report.verdict.structured_narrative
    assert sn is not None
    assert len(sn.findings) >= 2
    assert len(sn.limitations) >= 1
    assert len(sn.dissent) >= 1
    assert len(sn.confidence) >= 1


def test_02_every_deterministic_sentence_passes_citation_validator(judge):
    report = judge.judge_file(
        {"video-classifier": _vc(0.91, job_id="job-02"), "rppg": _rppg(0.12, "authentic", job_id="job-02")},
        job_id="job-02",
    )
    claims = [c for c in report.rounds[0].details["claims"]]
    gt = EvidenceGroundTruth(
        locked_verdict=report.verdict.final_verdict.value,
        calibrated_score=report.verdict.calibrated_score,
        active_detectors={"video-classifier", "rppg"},
        detector_scores={"video-classifier": 0.91, "rppg": 0.12},
        valid_claim_ids={f"clm-{c['detector_id']}-job-02" for c in claims},
        valid_artifact_ids={
            f"verdict-{report.verdict.verdict_id}",
            "cond-job-02",
            f"hash-{report.verdict.evidence_manifest_hash[:16]}",
        },
    )
    res = validate_grounded_sentences(report.verdict.forensic_justification, gt)
    assert res.ok, f"Unexpected violations: {res.violations}"


def test_03_validator_rejects_uncited_sentence():
    gt = EvidenceGroundTruth(
        locked_verdict="SYNTHETIC", calibrated_score=0.90,
        active_detectors={"video-classifier"},
        valid_claim_ids={"clm-video-classifier-j3"},
    )
    res = validate_grounded_sentences("The video looks obviously fake without any citation.", gt)
    assert not res.ok
    assert any(v.code == "UNSUPPORTED_STATEMENT" for v in res.violations)


def test_04_validator_rejects_fabricated_claim_id():
    gt = EvidenceGroundTruth(
        locked_verdict="SYNTHETIC", calibrated_score=0.90,
        active_detectors={"video-classifier"},
        valid_claim_ids={"clm-video-classifier-j4"},
    )
    res = validate_grounded_sentences("Spatial detector flagged face swap [clm-video-classifier-FAKE].", gt)
    assert not res.ok
    assert any(v.code == "UNKNOWN_CITATION_ID" for v in res.violations)


def test_05_validator_accepts_valid_artifact_and_hash_citations():
    gt = EvidenceGroundTruth(
        locked_verdict="SYNTHETIC", calibrated_score=0.90,
        active_detectors={"video-classifier"},
        valid_frame_indices={0},
        valid_claim_ids={"clm-video-classifier-j5"},
        valid_artifact_ids={"art-video-classifier-gradcam0", "hash-abcdef0123456789"},
    )
    text = (
        "Grad-CAM highlighted facial boundary artifacts [art-video-classifier-gradcam0]. "
        "Evidence sealed under manifest [hash-abcdef0123456789]."
    )
    assert validate_grounded_sentences(text, gt).ok is True


def test_06_validator_rejects_empty_narrative():
    gt = EvidenceGroundTruth(locked_verdict="UNCERTAIN", valid_claim_ids={"clm-video-classifier-j6"})
    res = validate_grounded_sentences("   ", gt)
    assert not res.ok
    assert any(v.code == "EMPTY_NARRATIVE" for v in res.violations)


# ── Group B: Degraded rPPG Optical-Quality Discounting (5 tests) ─────────────

def test_07_low_light_rppg_authentic_never_certifies_authentic(judge):
    cond = OperatingConditions(duration_seconds=8.0, mean_luminance=22.0, face_ratio=0.9, optical_flags=["rppg_gate_low_luminance"])
    report = judge.judge_file({"video-classifier": _vc(0.50), "rppg": _rppg(0.08, "authentic")}, conditions=cond, job_id="job-07")
    assert report.verdict.final_verdict != JudgeVerdictClass.AUTHENTIC
    assert any("optical" in s.text.lower() for s in report.verdict.structured_narrative.limitations)


def test_08_low_face_ratio_rppg_synthetic_is_discounted(judge):
    cond = OperatingConditions(duration_seconds=8.0, mean_luminance=120.0, face_ratio=0.25, optical_flags=["rppg_gate_low_face_ratio"])
    report = judge.judge_file({"video-classifier": _vc(0.12), "rppg": _rppg(0.95, "synthetic")}, conditions=cond, job_id="job-08")
    rppg_adj = [a for a in report.verdict.adjudications if a.detector_id == "rppg"]
    assert not rppg_adj or rppg_adj[0].accepted_confidence == 0.50


def test_09_short_duration_rppg_gated_is_coverage_gap(judge):
    cond = OperatingConditions(duration_seconds=1.8, mean_luminance=120.0, face_ratio=0.9, optical_flags=["rppg_gate_short_duration"])
    not_app = {"job_id": "job-09", "status": "not_applicable", "confidence": 0.5, "raw_score": None, "latency_ms": 0, "model_version": "rppg-gate", "evidence": {"claim": "duration < 3.0s", "flags": ["not_applicable", "rppg_gate_short_duration"]}}
    report = judge.judge_file({"video-classifier": _vc(0.48), "rppg": not_app}, conditions=cond, job_id="job-09")
    assert report.verdict.final_verdict != JudgeVerdictClass.AUTHENTIC
    assert any("coverage gap" in s.text.lower() for s in report.verdict.structured_narrative.limitations)


def test_10_optical_gate_narrative_blocks_affirming_heartbeat_citation():
    gt = EvidenceGroundTruth(
        locked_verdict="UNCERTAIN", optical_flags=["rppg_gate_low_luminance"],
        active_detectors={"rppg"}, valid_claim_ids={"clm-rppg-j10"},
    )
    bad = "The rPPG heartbeat confirms an authentic human pulse [clm-rppg-j10]."
    res = validate_grounded_sentences(bad, gt)
    assert not res.ok
    assert any(v.code == "OPTICAL_GATE_NARRATIVE_VIOLATION" for v in res.violations)


def test_11_clean_optics_rppg_not_discounted(judge):
    cond = OperatingConditions(duration_seconds=10.0, mean_luminance=130.0, face_ratio=0.95, optical_flags=[])
    report = judge.judge_file({"video-classifier": _vc(0.10), "rppg": _rppg(0.12, "authentic")}, conditions=cond, job_id="job-11")
    assert report.verdict.final_verdict == JudgeVerdictClass.AUTHENTIC


# ── Group C: Text OOD Discounting & Stylometry vs. DeBERTa (6 tests) ─────────

def test_12_ood_human_text_held_uncertain_not_synthetic(judge):
    report = judge.judge_file({"detector_text": _text(0.84, flags=["ood_human_text", "code_or_technical_domain"])}, job_id="job-12")
    assert report.verdict.final_verdict == JudgeVerdictClass.UNCERTAIN
    assert any("Rule 8D" in (a.discount_reason or "") for a in report.verdict.adjudications)


def test_13_short_text_attenuated_discounted_to_uncertain(judge):
    report = judge.judge_file({"detector_text": _text(0.78, flags=["short_text_attenuated"])}, job_id="job-13")
    assert report.verdict.final_verdict == JudgeVerdictClass.UNCERTAIN


def test_14_text_too_short_is_coverage_gap_integrity_unknown(judge):
    report = judge.judge_file({"detector_text": _text(0.50, flags=["text_too_short", "not_applicable"], status="not_applicable")}, job_id="job-14")
    assert report.verdict.final_verdict == JudgeVerdictClass.INTEGRITY_UNKNOWN


def test_15_chunk_disagreement_prevents_decisive_synthetic(judge):
    report = judge.judge_file({"detector_text": _text(0.76, flags=["chunk_disagreement"])}, job_id="job-15")
    assert report.verdict.final_verdict == JudgeVerdictClass.UNCERTAIN


def test_16_stylometry_vs_moderate_deberta_conflict_yields_uncertain(judge):
    report = judge.judge_file(
        {
            "detector_text": _text(0.68, flags=["stylometry_classifier_divergence"]),
            "text-stylometry": {"job_id": "job-16", "confidence": 0.18, "raw_score": 0.18, "latency_ms": 5, "model_version": "stylo-v1", "evidence": {"claim": "Natural lexical variance.", "flags": []}},
        },
        job_id="job-16",
    )
    assert report.verdict.final_verdict == JudgeVerdictClass.UNCERTAIN


def test_17_corroborated_deberta_plus_stylometry_plus_perplexity_is_synthetic(judge):
    report = judge.judge_file(
        {"detector_text": _text(0.89, flags=["uniform_low_perplexity", "stylometry_synthetic"])},
        job_id="job-17",
    )
    assert report.verdict.final_verdict == JudgeVerdictClass.SYNTHETIC


# ── Group D: Disagreement, Dissent Section & LLM Fallback (5 tests) ──────────

def test_18_face_swap_disagreement_populates_dissent_section(judge):
    report = judge.judge_file({"video-classifier": _vc(0.92), "rppg": _rppg(0.15, "authentic")}, job_id="job-18")
    assert report.verdict.final_verdict == JudgeVerdictClass.SYNTHETIC
    dissent_text = " ".join(s.text for s in report.verdict.structured_narrative.dissent)
    assert "video-classifier" in dissent_text and "rppg" in dissent_text


def test_19_dubbing_disagreement_discounts_syncnet(judge):
    sync = {"job_id": "job-19", "confidence": 0.88, "raw_score": 0.88, "latency_ms": 30, "model_version": "syncnet-v2", "evidence": {"claim": "Lip desync detected.", "flags": ["audio_visual_mismatch"]}}
    report = judge.judge_file({"video-classifier": _vc(0.12), "rppg": _rppg(0.15, "authentic"), "syncnet": sync}, job_id="job-19")
    sync_adj = [a for a in report.verdict.adjudications if a.detector_id == "syncnet"][0]
    assert "Dubbing" in (sync_adj.discount_reason or "")


def test_20_llm_mode_rejects_uncited_llm_narrative_and_falls_back():
    llm_judge = JudgeAgent(mode="llm")
    bad_llm_payload = {
        "forensic_justification": "This video is fake because I think so.",
        "sections": {"findings": ["This video is fake without any citation."]},
    }
    with patch("debate.judge_agent.call_judge_llm", return_value=(bad_llm_payload, "mock-llm", {}, None)):
        report = llm_judge.judge_file({"video-classifier": _vc(0.92), "rppg": _rppg(0.88, "synthetic")}, job_id="job-20")
    assert report.llm_fallback_used is True
    assert report.verdict.structured_narrative is not None
    # Fallback deterministic narrative still has valid citations on every sentence
    assert all(len(s.citations) >= 1 for s in report.verdict.structured_narrative.findings)


def test_21_llm_structured_narrative_accepted_when_fully_grounded():
    gt = EvidenceGroundTruth(
        locked_verdict="SYNTHETIC", calibrated_score=0.91,
        active_detectors={"video-classifier"},
        detector_scores={"video-classifier": 0.91},
        valid_claim_ids={"clm-video-classifier-j21"},
        valid_artifact_ids={"verdict-vrd-21", "cond-j21"},
    )
    payload = {
        "sections": {
            "findings": ["video-classifier scored 0.91 indicating manipulation [clm-video-classifier-j21]."],
            "limitations": ["No environmental limitations triggered [cond-j21]."],
            "dissent": ["No dissent recorded [verdict-vrd-21]."],
            "confidence": ["Final verdict SYNTHETIC with calibrated score 0.91 [verdict-vrd-21]."],
        }
    }
    parsed, res = parse_and_validate_llm_structured_narrative(payload, gt)
    assert res.ok is True and parsed is not None
    assert len(parsed.findings) == 1


def test_22_single_detector_authentic_guard2a_triggers_integrity_unknown(judge):
    not_app = {"job_id": "job-22", "status": "not_applicable", "confidence": 0.5, "raw_score": None, "latency_ms": 0, "model_version": "syncnet-v2", "evidence": {"claim": "No audio track.", "flags": ["not_applicable", "silent_video"]}}
    report = judge.judge_file({"video-classifier": _vc(0.10), "syncnet": not_app}, job_id="job-22")
    assert report.verdict.final_verdict == JudgeVerdictClass.INTEGRITY_UNKNOWN
    assert len(report.guards_applied) >= 1