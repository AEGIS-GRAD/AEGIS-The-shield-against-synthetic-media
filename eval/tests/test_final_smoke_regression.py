"""Unit tests for eval/scripts/run_final_smoke_regression.py (Phase 1 / AI Task 1)."""

from __future__ import annotations

import json
from pathlib import Path
import pytest

from eval.scripts.run_final_smoke_regression import (
    REPO_ROOT,
    SmokeRegressionError,
    TolerancePolicy,
    append_audit_log,
    evaluate_metric_deviation,
    load_week3_baselines,
)
from eval.scripts.verify_benchmark_traceability import scan_python_source_for_banned_patterns


def test_load_week3_baselines_reads_committed_files_and_fails_closed(tmp_path: Path):
    baselines = load_week3_baselines()
    assert set(baselines["smoke"].keys()) == {"video-classifier", "image", "detector_text", "aasist"}
    assert baselines["smoke"]["image"]["n_samples"] == 32
    assert baselines["regression"]["edge_cases"]["total"] == 7
    assert baselines["regression"]["forensic_bundles"]["total"] == 11

    with pytest.raises(SmokeRegressionError, match="missing"):
        load_week3_baselines(freeze_rehearsal_json=tmp_path / "does_not_exist.json")


def test_evaluate_metric_deviation_pass_and_breach():
    policy = TolerancePolicy()
    base = {
        "entry_id": "image@1.1.0-hardneg-finetuned",
        "auroc": 0.9609,
        "accuracy": 0.8438,
        "calibrated_ece": 0.1419,
    }
    good = {
        "n_samples": 32,
        "auroc": 0.9609,
        "accuracy": 0.8438,
        "calibrated_ece": 0.1419,
        "avg_latency_ms": 420.0,
        "p95_latency_ms": 510.0,
        "device_tag": "[CONTAINER CPU]",
        "max_abs_raw_diff": 0.002,
    }
    res_ok = evaluate_metric_deviation(
        detector_name="image",
        baseline=base,
        measured=good,
        policy=policy,
        same_device=False,
    )
    assert res_ok["within_tolerance"] is True
    assert res_ok["status"] == "PASS"
    assert res_ok["breaches"] == []

    bad = {
        "n_samples": 32,
        "auroc": 0.9100,
        "accuracy": 0.7800,
        "calibrated_ece": 0.2100,
        "avg_latency_ms": 2900.0,
        "p95_latency_ms": 4500.0,
        "device_tag": "[CONTAINER CPU]",
        "max_abs_raw_diff": 0.05,
    }
    res_bad = evaluate_metric_deviation(
        detector_name="image",
        baseline=base,
        measured=bad,
        policy=policy,
        same_device=False,
    )
    assert res_bad["within_tolerance"] is False
    assert res_bad["status"] == "BREACH"
    assert len(res_bad["breaches"]) == 6


def test_audit_log_appends_without_overwriting_failed_runs(tmp_path: Path):
    log_path = tmp_path / "audit.jsonl"
    append_audit_log({"run": 1, "all_within_tolerance": False, "breaches": ["AUROC drop"]}, log_path)
    append_audit_log({"run": 2, "all_within_tolerance": True, "breaches": []}, log_path)
    lines = [json.loads(line) for line in log_path.read_text(encoding="utf-8").splitlines()]
    assert len(lines) == 2
    assert lines[0]["all_within_tolerance"] is False
    assert lines[1]["all_within_tolerance"] is True


def test_smoke_script_has_zero_banned_generators_or_numeric_fallbacks():
    script_path = REPO_ROOT / "eval" / "scripts" / "run_final_smoke_regression.py"
    errs = scan_python_source_for_banned_patterns(
        script_path.read_text(encoding="utf-8"),
        rel_path="eval/scripts/run_final_smoke_regression.py",
        strict_benchmark_script=True,
        forbid_numeric_dict_get=True,
    )
    assert errs == []

