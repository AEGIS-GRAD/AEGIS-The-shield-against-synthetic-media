"""Offline unit tests for eval/scripts/run_multimodal_ablation_v2.py (CPU, zero ffmpeg)."""

from __future__ import annotations

import csv
import inspect
import json
import subprocess
import sys
from pathlib import Path
from typing import Any, Dict, List

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from eval.scripts import run_multimodal_ablation_v2 as ablation_v2


def test_frozen_registry_and_v2_calibrators_resolve():
    cfg = ablation_v2.load_frozen_registry_config()
    vc = cfg["video-classifier"]
    aa = cfg["aasist"]

    assert vc["entry_id"] == "video-classifier@2.1.0-hardneg-finetuned"
    assert vc["calibration_path"].name == "video_classifier_temperature_v2.1.0.json"
    assert vc["checkpoint_path"].is_file()
    assert vc["calibration_path"].is_file()

    assert aa["entry_id"] == "aasist@1.0.0-asvspoof19"
    assert aa["calibration_path"].name == "aasist_temperature_v2.0.0.json"
    assert aa["checkpoint_path"].is_file()
    assert aa["calibration_path"].is_file()

    vc_cal = ablation_v2.load_v2_calibrator(vc["calibration_path"], expected_sha256=vc["calibration_sha256"])
    aa_cal = ablation_v2.load_v2_calibrator(aa["calibration_path"], expected_sha256=aa["calibration_sha256"])
    assert vc_cal.is_placeholder_synthetic is False
    assert aa_cal.is_placeholder_synthetic is False
    assert 0.0 <= vc_cal.predict(0.75) <= 1.0
    assert 0.0 <= aa_cal.predict(0.75) <= 1.0


def test_rppg_optical_gate_blocks_degraded_optics_without_condition_label():
    # Clean optics -> allowed
    ok, reason, flags = ablation_v2.apply_rppg_optical_gate(
        {"modality": "video", "mean_luminance": 120.0, "face_ratio": 1.0, "duration_seconds": 4.0}
    )
    assert ok is True
    assert reason is None
    assert flags == []

    # Low luminance (< 40.0) -> blocked
    ok, reason, flags = ablation_v2.apply_rppg_optical_gate(
        {"modality": "video", "mean_luminance": 20.0, "face_ratio": 1.0, "duration_seconds": 4.0}
    )
    assert ok is False
    assert "rppg_gate_low_luminance" in flags
    assert reason and "mean_luminance" in reason

    # Low face ratio (< 0.5) -> blocked
    ok, _, flags = ablation_v2.apply_rppg_optical_gate(
        {"modality": "video", "mean_luminance": 120.0, "face_ratio": 0.0, "duration_seconds": 4.0}
    )
    assert ok is False
    assert "rppg_gate_low_face_ratio" in flags

    # Short duration (< 3.0s) -> blocked
    ok, _, flags = ablation_v2.apply_rppg_optical_gate(
        {"modality": "video", "mean_luminance": 120.0, "face_ratio": 1.0, "duration_seconds": 1.8}
    )
    assert ok is False
    assert "rppg_gate_short_duration" in flags


def test_tiered_fusion_uses_manifest_weights_and_rules_and_secondary_cap():
    manifests = ablation_v2.load_capability_manifests()
    assert manifests["video-classifier"]["base_reliability_weight"] == pytest.approx(1.5)
    assert manifests["rppg"]["base_reliability_weight"] == pytest.approx(0.45)
    assert manifests["syncnet"]["base_reliability_weight"] == pytest.approx(1.2)
    assert manifests["aasist"]["base_reliability_weight"] == pytest.approx(1.2)
    assert manifests["rppg"]["cannot_solely_certify_synthetic"] is True

    # Secondary-only cap: no primary detector usable, rPPG claims 0.95 -> capped below SYNTHETIC
    no_face_optics = {"modality": "video", "mean_luminance": 110.0, "face_ratio": 0.0, "duration_seconds": 4.0, "has_audio": True}
    raw_secondary_only = {
        "video_classifier": {"status": "no_face", "raw_score": None, "calibrated_score": None, "latency_ms": 10},
        "rppg": {"status": "ok", "raw_score": 0.95, "calibrated_score": 0.95, "bpm": 72.0, "latency_ms": 50},
    }
    res_sec = ablation_v2.fuse_combination_tiered(raw_secondary_only, ["video_classifier", "rppg"], no_face_optics, manifests)
    assert res_sec["num_primary_usable"] == 0
    assert res_sec["score"] <= 0.6499
    assert res_sec["verdict"] != "SYNTHETIC"
    assert "cannot_solely_certify_synthetic" in res_sec["applied_rules"]

    # Rule 5 voice clone override vs authentic control
    clean_optics = {"modality": "video", "mean_luminance": 120.0, "face_ratio": 1.0, "duration_seconds": 4.0, "has_audio": True}
    raw_dub_spoof = {
        "video_classifier": {"status": "ok", "raw_score": 0.05, "calibrated_score": 0.05, "latency_ms": 100},
        "aasist": {"status": "ok", "raw_score": 0.95, "calibrated_score": 0.95, "latency_ms": 20},
    }
    res_dub_spoof = ablation_v2.fuse_combination_tiered(raw_dub_spoof, ["video_classifier", "aasist"], clean_optics, manifests)
    assert res_dub_spoof["score"] >= 0.65
    assert res_dub_spoof["verdict"] == "SYNTHETIC"
    assert "rule_5_voice_clone" in res_dub_spoof["applied_rules"]

    raw_dub_ctrl = {
        "video_classifier": {"status": "ok", "raw_score": 0.05, "calibrated_score": 0.05, "latency_ms": 100},
        "aasist": {"status": "ok", "raw_score": 0.05, "calibrated_score": 0.05, "latency_ms": 20},
    }
    res_dub_ctrl = ablation_v2.fuse_combination_tiered(raw_dub_ctrl, ["video_classifier", "aasist"], clean_optics, manifests)
    assert res_dub_ctrl["score"] <= 0.35
    assert res_dub_ctrl["verdict"] == "AUTHENTIC"

    # Gated rPPG contributes 0 ms latency and 0 weight
    dark_optics = {"modality": "video", "mean_luminance": 20.0, "face_ratio": 1.0, "duration_seconds": 4.0, "has_audio": True}
    raw_gated = {
        "video_classifier": {"status": "ok", "raw_score": 0.80, "calibrated_score": 0.80, "latency_ms": 100},
        "rppg": {
            "status": "not_applicable",
            "raw_score": None,
            "calibrated_score": None,
            "bpm": 0.0,
            "latency_ms": 0,
            "optical_flags": ["rppg_gate_low_luminance"],
        },
        "syncnet": {"status": "ok", "raw_score": 0.70, "calibrated_score": 0.70, "latency_ms": 200},
        "aasist": {"status": "ok", "raw_score": 0.90, "calibrated_score": 0.90, "latency_ms": 25},
    }
    res_c7 = ablation_v2.fuse_combination_tiered(raw_gated, ablation_v2.COMBINATION_SPECS["C7_video_syncnet_audio"], dark_optics, manifests)
    res_c8 = ablation_v2.fuse_combination_tiered(raw_gated, ablation_v2.COMBINATION_SPECS["C8_all_four"], dark_optics, manifests)
    assert res_c8["latency_ms"] == res_c7["latency_ms"]
    assert res_c8["score"] == res_c7["score"]


def test_month3_baseline_loader_reproduces_27_of_60_invalid_rppg():
    m3 = ablation_v2.load_month3_baseline()
    assert m3 is not None
    assert m3["n_total"] == 60
    assert m3["invalid_rppg_count"] == 27
    assert m3["invalid_by_condition"] == {
        "nominal": 2,
        "no_face": 10,
        "dubbed_audio": 0,
        "low_light": 15,
    }


class _DeterministicMockSuite:
    """Mock suite implementing evaluate_sample(video_path, measure_ungated_rppg=True) with NO condition arg."""

    def __init__(self, clip_specs: Dict[str, Dict[str, Any]]):
        self._specs = clip_specs

    def evaluate_sample(self, video_path: str, measure_ungated_rppg: bool = True) -> Dict[str, Any]:
        spec = self._specs[Path(video_path).name]
        optics = dict(spec["optics"])
        applicable, reason, flags = ablation_v2.apply_rppg_optical_gate(optics)
        ungated = dict(spec["rppg_ungated"])
        if not applicable:
            gated = {
                "status": "not_applicable",
                "raw_score": None,
                "calibrated_score": None,
                "bpm": 0.0,
                "latency_ms": 0,
                "optical_flags": list(flags),
                "gate_reason": reason,
            }
        else:
            gated = dict(ungated)
        out: Dict[str, Any] = {
            "optics": optics,
            "optics_lat_ms": 5,
            "video_classifier": dict(spec["video_classifier"]),
            "rppg": gated,
            "syncnet": dict(spec["syncnet"]),
            "aasist": dict(spec["aasist"]),
        }
        if measure_ungated_rppg:
            out["rppg_ungated"] = ungated
        return out


def test_end_to_end_ablation_runner_with_mock_suite_and_traceable_report(tmp_path: Path):
    # Ensure evaluate_sample signature on the real suite never accepts 'condition'
    sig = inspect.signature(ablation_v2.MultimodalDetectorSuiteV2.evaluate_sample)
    assert "condition" not in sig.parameters

    def _clip(fname: str, cond: str, sub: str, label: int, lum: float, face: float, vc_s: float, aa_s: float, sy_s: float, rp_status: str, rp_s: float, rp_bpm: float):
        return (
            {
                "video_id": fname.replace(".mp4", ""),
                "filename": fname,
                "path": str(tmp_path / fname),
                "condition": cond,
                "sub_condition": sub,
                "label": label,
            },
            {
                "optics": {
                    "modality": "video",
                    "mean_luminance": lum,
                    "face_ratio": face,
                    "face_detected": face > 0.0,
                    "duration_seconds": 4.0,
                    "has_audio": True,
                },
                "video_classifier": {
                    "status": "ok" if face > 0.0 else "no_face",
                    "raw_score": vc_s if face > 0.0 else None,
                    "calibrated_score": vc_s if face > 0.0 else None,
                    "latency_ms": 120 if face > 0.0 else 5,
                },
                "rppg_ungated": {
                    "status": rp_status,
                    "raw_score": rp_s,
                    "calibrated_score": rp_s,
                    "bpm": rp_bpm,
                    "latency_ms": 80,
                },
                "syncnet": {
                    "status": "ok" if face > 0.0 else "no_face_roi",
                    "raw_score": sy_s if face > 0.0 else None,
                    "calibrated_score": sy_s if face > 0.0 else None,
                    "offset": 0,
                    "latency_ms": 150 if face > 0.0 else 5,
                },
                "aasist": {
                    "status": "ok",
                    "raw_score": aa_s,
                    "calibrated_score": aa_s,
                    "latency_ms": 20,
                },
            },
        )

    entries = [
        _clip("nom_r1.mp4", "nominal", "nominal_authentic", 0, 120.0, 1.0, 0.12, 0.04, 0.18, "ok", 0.25, 72.0),
        _clip("nom_r2.mp4", "nominal", "nominal_authentic", 0, 115.0, 1.0, 0.15, 0.06, 0.22, "ok", 0.50, 0.0),
        _clip("nom_f1.mp4", "nominal", "nominal_synthetic", 1, 118.0, 1.0, 0.90, 0.95, 0.85, "ok", 0.72, 68.0),
        _clip("nom_f2.mp4", "nominal", "nominal_synthetic", 1, 122.0, 1.0, 0.88, 0.92, 0.80, "ok", 0.68, 74.0),
        _clip("dub_ctrl.mp4", "dubbed_audio", "dubbed_control_authentic", 0, 110.0, 1.0, 0.08, 0.05, 0.15, "ok", 0.20, 70.0),
        _clip("dub_spoof.mp4", "dubbed_audio", "dubbed_spoof_voice", 1, 112.0, 1.0, 0.06, 0.96, 0.30, "ok", 0.22, 71.0),
        _clip("dub_desync.mp4", "dubbed_audio", "dubbed_desync_1200ms", 1, 108.0, 1.0, 0.10, 0.08, 0.92, "ok", 0.25, 69.0),
        _clip("ll_r1.mp4", "low_light", "low_light_authentic", 0, 20.0, 1.0, 0.30, 0.05, 0.40, "guardrail_triggered", 0.50, 0.0),
        _clip("ll_f1.mp4", "low_light", "low_light_synthetic", 1, 22.0, 1.0, 0.85, 0.94, 0.60, "guardrail_triggered", 0.50, 0.0),
        _clip("nf_r1.mp4", "no_face", "no_face_authentic", 0, 95.0, 0.0, 0.50, 0.04, 0.50, "guardrail_triggered", 0.50, 0.0),
        _clip("nf_f1.mp4", "no_face", "no_face_synthetic", 1, 90.0, 0.0, 0.50, 0.96, 0.50, "guardrail_triggered", 0.50, 0.0),
        _clip("nf_f2.mp4", "no_face", "no_face_synthetic", 1, 88.0, 0.0, 0.50, 0.93, 0.50, "guardrail_triggered", 0.50, 0.0),
    ]

    manifest_items: List[Dict[str, Any]] = [m for m, _ in entries]
    clip_specs: Dict[str, Dict[str, Any]] = {m["filename"]: s for m, s in entries}
    manifest_path = tmp_path / "manifest.json"
    manifest_path.write_text(json.dumps(manifest_items, indent=2), encoding="utf-8")

    csv_out = tmp_path / "multimodal_ablation_v2_results.csv"
    json_out = tmp_path / "multimodal_ablation_v2_summary.json"
    report_out = tmp_path / "multimodal_ablation_v2_report.md"

    summary = ablation_v2.run_ablation_v2(
        manifest_path=manifest_path,
        csv_out=csv_out,
        json_out=json_out,
        report_out=report_out,
        suite=_DeterministicMockSuite(clip_specs),
    )

    assert csv_out.is_file()
    assert json_out.is_file()
    assert report_out.is_file()

    # Verify rPPG gating stats
    rg = summary["rppg_gating"]
    assert rg["invalid_before_gating"] == 6  # 1 nominal zero-BPM + 2 low_light + 3 no_face
    assert rg["gated_skipped"] == 5          # 2 low_light + 3 no_face
    assert rg["invalid_after_gating"] == 1   # only nominal zero-BPM passed gate
    assert rg["invalid_before_gating"] > rg["invalid_after_gating"]

    # Verify JudgeAgent cross-check columns exist in CSV
    with open(csv_out, "r", encoding="utf-8", newline="") as handle:
        csv_rows = list(csv.DictReader(handle))
    assert len(csv_rows) == 12
    assert "C8_judge_score" in csv_rows[0]
    assert "C8_judge_verdict" in csv_rows[0]
    assert "C2_ungated_video_rppg_score" in csv_rows[0]

    # Verify report text traces directly to computed summary
    report_text = report_out.read_text(encoding="utf-8")
    assert "6/12 (50.0%)" in report_text
    assert "5/12 (41.7%)" in report_text
    assert "1/7 dispatched" in report_text
    assert "27/60 (45.0%)" in report_text
    assert "C8_all_four" in report_text
    assert "dubbed_attacks_only" in report_text


def test_verify_sha256_handles_json_eol_and_stays_strict_for_binary(tmp_path: Path):
    src = REPO_ROOT / "eval" / "calibration" / "checkpoints" / "v2" / "aasist_temperature_v2.0.0.json"
    expected_crlf_sha = "2add3dab06ca130e6e5aa4ddad0a10a9005c54d4dd741147997d19848a15c081"

    lf_copy = tmp_path / "aasist_temperature_v2.0.0_lf.json"
    lf_bytes = src.read_bytes().replace(b"\r\n", b"\n")
    lf_copy.write_bytes(lf_bytes)

    # JSON calibrator loader accepts cross-OS LF vs CRLF match
    cal = ablation_v2.load_v2_calibrator(lf_copy, expected_sha256=expected_crlf_sha)
    assert cal.calibrator_version == "2.0.0"

    # Strict default (used for binary checkpoints) still rejects raw-byte mismatch
    with pytest.raises(RuntimeError, match="SHA-256 integrity mismatch"):
        ablation_v2.verify_sha256(lf_copy, expected_crlf_sha)

    # Tampered JSON content is rejected even with EOL normalization enabled
    tampered = tmp_path / "aasist_tampered.json"
    tampered.write_bytes(lf_bytes.replace(b"2.0788519969055845", b"2.0788519969055846"))
    with pytest.raises(RuntimeError, match="SHA-256 integrity mismatch"):
        ablation_v2.load_v2_calibrator(tampered, expected_sha256=expected_crlf_sha)


def test_cli_help_exits_zero():
    proc = subprocess.run(
        [sys.executable, str(REPO_ROOT / "eval" / "scripts" / "run_multimodal_ablation_v2.py"), "--help"],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        check=False,
    )
    assert proc.returncode == 0
    assert "Multimodal Ablation Study v2" in proc.stdout
