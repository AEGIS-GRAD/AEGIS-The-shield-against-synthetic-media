"""Unit tests for scripts/verify_release_readiness.py (Phase 4A / Dev Task 2)."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

from scripts.verify_release_readiness import (
    check_accessibility_report,
    check_edge_profiling,
    check_registry_freeze,
    check_release_notes_hashes,
    check_smoke_report,
)


def _sha256_bytes(b: bytes) -> str:
    return hashlib.sha256(b).hexdigest()


def test_check_registry_freeze_and_release_notes_hashes(tmp_path: Path):
    ckpt = tmp_path / "ckpt.bin"
    cal = tmp_path / "cal.json"
    man = tmp_path / "man.json"
    ckpt.write_bytes(b"weights")
    cal.write_bytes(b"{}")
    man.write_bytes(b"{}")
    (tmp_path / "model_registry").mkdir()

    freeze = {
        "frozen": True,
        "freeze_tag": "m4-w4-model-freeze-v1.1",
        "frozen_active": {
            "aasist": {
                "checkpoint_path": "ckpt.bin",
                "checkpoint_sha256": _sha256_bytes(b"weights"),
                "calibration_path": "cal.json",
                "calibration_sha256": _sha256_bytes(b"{}"),
                "manifest_path": "man.json",
                "manifest_sha256": _sha256_bytes(b"{}"),
            }
        },
    }
    (tmp_path / "model_registry" / "registry.json").write_text(json.dumps({"freeze": freeze}), encoding="utf-8")

    ok, _, got_freeze = check_registry_freeze(tmp_path)
    assert ok is True

    # Missing hash in RELEASE_NOTES.md must fail
    (tmp_path / "RELEASE_NOTES.md").write_text("# Notes\nFreeze: m4-w4-model-freeze-v1.1\n", encoding="utf-8")
    ok_rn, msg_rn = check_release_notes_hashes(got_freeze, tmp_path)
    assert ok_rn is False
    assert "aasist.checkpoint_sha256" in msg_rn

    # Matching hashes pass
    (tmp_path / "RELEASE_NOTES.md").write_text(
        f"# Notes\nm4-w4-model-freeze-v1.1\n{_sha256_bytes(b'weights')[:16]}\n{_sha256_bytes(b'{}')[:16]}\n",
        encoding="utf-8",
    )
    ok_rn2, _ = check_release_notes_hashes(got_freeze, tmp_path)
    assert ok_rn2 is True


def test_check_smoke_edge_and_accessibility_fail_closed(tmp_path: Path):
    (tmp_path / "eval" / "reports").mkdir(parents=True)
    (tmp_path / "eval" / "reports" / "final_smoke_regression_results.json").write_text(
        json.dumps({"all_within_tolerance": False, "mode": "container"}), encoding="utf-8"
    )
    ok_s, _ = check_smoke_report(tmp_path)
    assert ok_s is False

    (tmp_path / "engine" / "benchmark").mkdir(parents=True)
    (tmp_path / "engine" / "benchmark" / "results_edge_profiling.json").write_text(
        json.dumps({"hardware_mode": "[EMULATION - HOST CPU]", "live_stage_table": []}), encoding="utf-8"
    )
    ok_e, _ = check_edge_profiling(tmp_path)
    assert ok_e is False

    (tmp_path / "engine" / "benchmark" / "results_edge_profiling.json").write_text(
        json.dumps(
            {
                "hardware_mode": "[EMULATION - EDGE CAPPED]",
                "live_stage_table": [
                    {"stage": "Frame Hash-Chaining"},
                    {"stage": "Face Detection"},
                    {"stage": "PRNU Extraction"},
                    {"stage": "Video Swin-Tiny"},
                    {"stage": "Streaming rPPG"},
                ],
            }
        ),
        encoding="utf-8",
    )
    ok_e2, _ = check_edge_profiling(tmp_path)
    assert ok_e2 is True

    (tmp_path / "web" / "e2e" / "reports").mkdir(parents=True)
    (tmp_path / "web" / "e2e" / "reports" / "accessibility-report.md").write_text("ok", encoding="utf-8")
    (tmp_path / "web" / "e2e" / "reports" / "axe-results.json").write_text(
        json.dumps({"Home": {"critical": 0, "serious": 1}}), encoding="utf-8"
    )
    ok_a, _ = check_accessibility_report(tmp_path)
    assert ok_a is False
    (tmp_path / "web" / "e2e" / "reports" / "axe-results.json").write_text(
        json.dumps({"Home": {"critical": 0, "serious": 0}}), encoding="utf-8"
    )
    ok_a2, _ = check_accessibility_report(tmp_path)
    assert ok_a2 is True

