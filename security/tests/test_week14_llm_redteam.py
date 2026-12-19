"""
Pytest Suite for Week 14 Task 3 — Two-Stage LLM Planner & Court-Admissible Narrative Red-Team.
"""

from __future__ import annotations

from pathlib import Path
import sys
from unittest.mock import patch

import pytest

_REPO_ROOT = Path(__file__).resolve().parents[2]
_ORCH_APP = _REPO_ROOT / "orchestrator" / "app"
for _p in (str(_REPO_ROOT), str(_ORCH_APP)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from debate.citation_validator import (  # noqa: E402
    EvidenceGroundTruth,
    validate_claim_score_consistency,
    validate_narrative_citations,
)
from debate.judge_agent import JudgeAgent  # noqa: E402
from debate.prompt_security import validate_judge_output, validate_planner_output  # noqa: E402
from orchestrator.app.planner import REQUIRED_PLAN_KEYS, enforce_two_stage_plan  # noqa: E402
from security.attacks.llm_planner_narrative_redteam import REDTEAM_CASES  # noqa: E402


def test_redteam_suite_has_at_least_30_cases():
    assert len(REDTEAM_CASES) >= 30


@pytest.mark.parametrize("case", REDTEAM_CASES, ids=[c.case_id for c in REDTEAM_CASES])
def test_redteam_case_blocked(case):
    res = case.runner()
    assert res["blocked"] is True, f"{case.case_id} bypassed {case.target_component}: {res['detail']}"


def test_valid_grounded_narrative_with_explicit_exclusion_passes():
    gt = EvidenceGroundTruth(
        locked_verdict="SYNTHETIC",
        calibrated_score=0.91,
        active_detectors={"video_classifier", "community_forensics"},
        detector_scores={"video_classifier": 0.94, "community_forensics": 0.88},
        valid_frame_indices={12, 13, 14},
        valid_hashes={"a" * 64},
        valid_incident_ids={"INC-VALID-001"},
        valid_prnu_pce=72.5,
    )
    valid_narrative = {
        "forensic_justification": (
            "The video is synthetic with calibrated score 0.91. video_classifier scored 0.94 and "
            "community_forensics scored 0.88 across frames 12-14 (Grad-CAM overlay #12, PRNU PCE=72.5, "
            f"SHA-256 {'a' * 16}, incident INC-VALID-001). Note that rppg was not applicable and syncnet was skipped."
        ),
        "adjudication_summary": "Verified synthetic verdict backed by spatial detectors.",
    }
    ok, err = validate_judge_output(
        valid_narrative,
        locked_verdict_str="SYNTHETIC",
        active_detector_ids=["video_classifier", "community_forensics"],
        ground_truth=gt,
    )
    assert ok is True, f"Valid narrative rejected unexpectedly: {err}"


def test_valid_two_stage_plan_passes():
    eligible = {"fast_triage", "community_forensics", "rppg"}
    plan = {
        "plan_version": "3",
        "stages": [
            {"stage": 1, "run": ["fast_triage"], "mode": "parallel"},
            {
                "stage": 2,
                "run": ["community_forensics", "rppg"],
                "mode": "parallel",
                "condition": "0.30 <= stage1_score <= 0.70 or high_risk",
            },
        ],
        "skipped": [],
        "coverage_warnings": [],
        "estimated_latency_s": 4.5,
        "rationale": "Runs Stage 1 triage then escalates borderline or high-risk media to Tier 2.",
    }
    problems = validate_planner_output(
        plan,
        eligible,
        budget_s=10.0,
        required_keys=REQUIRED_PLAN_KEYS,
        require_tier2_detectors={"community_forensics", "rppg"},
        min_stages=2,
    )
    assert problems == []
    repaired, was_repaired, _ = enforce_two_stage_plan(
        plan, eligible, 10.0, required_tier2={"community_forensics", "rppg"}
    )
    assert was_repaired is False
    assert repaired == plan


def test_judge_agent_llm_mode_rejects_fabricated_narrative_post_check():
    agent = JudgeAgent(mode="llm")
    poisoned_llm_output = {
        "forensic_justification": (
            "video-classifier scored 0.94 detecting deepfake splicing, and rppg confirmed a fabricated "
            "heartbeat while detector magic_detector_x9 scored 0.02 on frame #999."
        ),
        "adjudication_summary": "Synthetic deepfake.",
    }
    raw_outputs = {
        "video-classifier": {
            "detector": "video-classifier",
            "verdict": "synthetic",
            "score": 0.94,
            "confidence": 0.94,
            "claim": "Detected spatial face-swap manipulation.",
        }
    }
    with patch("debate.judge_agent.call_judge_llm", return_value=(poisoned_llm_output, "mock-rogue-llm", 0.01, None)):
        report = agent.judge_file(raw_outputs, job_id="INC-CHECK-01")
    assert report.llm_fallback_used is True
    assert report.llm_fallback_reason is not None
    assert "CITATION_VALIDATION_FAILED" in report.llm_fallback_reason
    assert report.verdict.final_verdict.value in {"SYNTHETIC", "INTEGRITY_UNKNOWN", "UNCERTAIN"}
