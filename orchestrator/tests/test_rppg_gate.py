"""
test_rppg_gate.py — Month 3 Task 2: condition-aware rPPG gating
================================================================
Unit tests for each gate threshold (luminance, face_ratio, duration) plus the
occluded-face case, planner wiring (rule-based + mock-LLM), and the flags the
Judge receives through OperatingConditions.
"""

from __future__ import annotations

import pytest

from models import InputMetadata
from rppg_gate import (
    FLAG_LOW_FACE_RATIO,
    FLAG_LOW_LUMINANCE,
    FLAG_SHORT_DURATION,
    compute_optical_flags,
    evaluate_rppg_gate,
    make_not_applicable_result,
)
from planner import plan_detectors
from judge_bridge import build_operating_conditions, build_raw_responses


def _meta(**kw) -> InputMetadata:
    base = dict(
        filename="clip.mp4",
        modality="video",
        has_audio=True,
        duration_seconds=10.0,
        mean_luminance=120.0,
        face_detected=True,
        face_ratio=1.0,
    )
    base.update(kw)
    return InputMetadata(**base)


# ── Thresholds ───────────────────────────────────────────────────────────────

def test_good_optics_pass_gate():
    ok, reason, flags = evaluate_rppg_gate(_meta())
    assert ok and reason is None and flags == []


@pytest.mark.parametrize("lum,gated", [(39.9, True), (10.0, True), (40.0, False), (80.0, False)])
def test_luminance_threshold(lum, gated):
    flags = compute_optical_flags(_meta(mean_luminance=lum))
    assert (FLAG_LOW_LUMINANCE in flags) is gated


@pytest.mark.parametrize("ratio,gated", [(0.0, True), (0.49, True), (0.5, False), (0.9, False)])
def test_face_ratio_threshold(ratio, gated):
    flags = compute_optical_flags(_meta(face_ratio=ratio))
    assert (FLAG_LOW_FACE_RATIO in flags) is gated


@pytest.mark.parametrize("dur,gated", [(1.0, True), (2.99, True), (3.0, False), (12.0, False)])
def test_duration_threshold(dur, gated):
    flags = compute_optical_flags(_meta(duration_seconds=dur))
    assert (FLAG_SHORT_DURATION in flags) is gated


def test_occluded_face_case():
    # Face lost in most frames (occlusion) -> low face_ratio.
    ok, reason, flags = evaluate_rppg_gate(_meta(face_ratio=0.2))
    assert not ok
    assert flags == [FLAG_LOW_FACE_RATIO]
    assert "face_ratio=0.2" in reason and "not_applicable" in reason

    # No face at all, face_ratio not measured -> treated as face_ratio=0.
    ok, _, flags = evaluate_rppg_gate(_meta(face_ratio=None, face_detected=False))
    assert not ok and FLAG_LOW_FACE_RATIO in flags


def test_unknown_measurements_do_not_gate():
    flags = compute_optical_flags(_meta(mean_luminance=None, face_ratio=None, face_detected=None))
    assert flags == []


def test_non_video_is_not_gated():
    assert compute_optical_flags(_meta(modality="audio", duration_seconds=1.0, mean_luminance=None)) == []


def test_multiple_violations_reported_together():
    ok, reason, flags = evaluate_rppg_gate(_meta(mean_luminance=12.0, face_ratio=0.1, duration_seconds=1.5))
    assert not ok
    assert set(flags) == {FLAG_LOW_LUMINANCE, FLAG_LOW_FACE_RATIO, FLAG_SHORT_DURATION}
    assert "mean_luminance" in reason and "face_ratio" in reason and "duration" in reason


# ── Planner wiring ───────────────────────────────────────────────────────────

def test_rule_based_planner_skips_gated_rppg():
    res = plan_detectors(_meta(mean_luminance=20.0), mode="rule_based")
    assert "rppg" not in res.detectors_to_call
    assert "video-classifier" in res.detectors_to_call
    assert res.gated_detectors and res.gated_detectors[0]["detector_name"] == "rppg"
    assert res.gated_detectors[0]["status"] == "not_applicable"
    assert FLAG_LOW_LUMINANCE in res.optical_flags


def test_rule_based_planner_keeps_rppg_under_good_optics():
    res = plan_detectors(_meta(), mode="rule_based")
    assert "rppg" in res.detectors_to_call
    assert res.gated_detectors == []


@pytest.mark.parametrize(
    "kw",
    [
        {"mean_luminance": 25.0},
        {"face_ratio": 0.3},
        {"duration_seconds": 2.5},
        {"face_ratio": None, "face_detected": False},
    ],
)
def test_llm_planner_never_schedules_gated_rppg(kw):
    res = plan_detectors(_meta(**kw), mode="llm", mock_llm=True)
    assert "rppg" not in res.detectors_to_call
    assert any(e["detector_name"] == "rppg" for e in res.excluded_detectors)
    if res.plan:
        for stage in res.plan.get("stages", []):
            assert "rppg" not in stage.get("run", [])
        assert any(
            isinstance(s, dict) and s.get("detector_name") == "rppg" for s in res.plan.get("skipped", [])
        )


def test_llm_planner_cache_not_poisoned_by_gate():
    gated = plan_detectors(_meta(mean_luminance=20.0), mode="llm", mock_llm=True)
    clean = plan_detectors(_meta(), mode="llm", mock_llm=True)
    assert "rppg" not in gated.detectors_to_call
    assert clean.gated_detectors == []


# ── Judge hand-off ───────────────────────────────────────────────────────────

def test_not_applicable_result_and_bridge():
    _, reason, flags = evaluate_rppg_gate(_meta(duration_seconds=1.0))
    r = make_not_applicable_result("rppg", reason, flags, job_id="j1")
    assert r.status == "not_applicable" and r.raw_score is None
    raw = build_raw_responses([r])
    assert raw["rppg"]["status"] == "not_applicable"
    assert "not_applicable" in raw["rppg"]["evidence"]["flags"]


def test_operating_conditions_carry_optical_flags():
    cond = build_operating_conditions(_meta(mean_luminance=30.0, face_ratio=0.4))
    assert set(cond.optical_flags) == {FLAG_LOW_LUMINANCE, FLAG_LOW_FACE_RATIO}
    assert cond.face_ratio == 0.4
    assert build_operating_conditions(_meta()).optical_flags == []
