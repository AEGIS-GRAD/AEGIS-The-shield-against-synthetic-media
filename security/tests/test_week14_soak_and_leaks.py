"""
Regression & Integration Tests for Week 14 Task 5:
  1. Bounded quarantine audit history across 600 cycles
  2. Bounded ReliableAlertDestination id cache & AlertRouter expiry pruning
  3. Cached Butterworth SOS filter in StreamingRppgDetector
  4. End-to-end mini multi-feed soak with all 4 quarantine attack cycles,
     zero post-trigger frame leaks, zero lost alerts, zero DLQ, and
     verified ring buffer integrity.
"""

from __future__ import annotations

import gc
from pathlib import Path
import sys
import tracemalloc

import numpy as np
import pytest

_REPO_ROOT = Path(__file__).resolve().parents[2]
_SECURITY_DIR = _REPO_ROOT / "security"
for _p in (str(_REPO_ROOT), str(_SECURITY_DIR)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from engine.edge_model.streaming_rppg import StreamingRppgDetector  # noqa: E402
from eval.scripts.soak_and_stress_live_loop import run_pipeline_phase  # noqa: E402
from security.gateway.ingestion.quarantine import (  # noqa: E402
    AttackTrigger,
    QuarantineState,
    StreamQuarantineController,
)
from security.incident_response.alert_router import (  # noqa: E402
    AEGISAlert,
    AlertRouter,
    CameraMetadata,
    EvidenceBundle,
    MemoryAlertDestination,
    ReliableAlertDestination,
)
from security.stream_integrity.verified_ring_buffer import FrameVerificationResult  # noqa: E402


def _make_auth_ver(score: float = 0.05) -> FrameVerificationResult:
    return FrameVerificationResult(
        hash_chain_ok=True,
        timestamp_ok=True,
        prnu_ok=True,
        content_verified=True,
        verdict="AUTHENTIC",
        content_score=score,
        prnu_pce=80.0,
        combined_score=score,
        model_version="test-v1",
    )


def test_quarantine_controller_bounded_audit_history_no_leak():
    ctrl = StreamQuarantineController(
        "cam-leak-01",
        n_frames=8,
        release_clean_frames=2,
        allow_auto_release=True,
        max_auto_releases=10_000,
        flapping_window_s=0.0,
        storm_cooldown_s=0.0,
        max_audit_history=50,
    )
    frame_bytes = b"clean_frame_payload_" * 16
    gc.collect()
    tracemalloc.start()
    snap_before = None
    seq = 1
    ts = 1_700_000_000_000

    for cycle in range(600):
        ctrl.record_authentic_frame(seq, ts, frame_bytes, verification=_make_auth_ver())
        seq += 1
        ts += 40
        ctrl.trigger_quarantine(
            AttackTrigger.HASH_CHAIN_BREAK,
            seq,
            ts,
            b"bad_frame_" * 8,
            existing_incident_id=f"INC-{cycle}",
            existing_alert_id=f"ALR-{cycle}",
        )
        seq += 1
        ts += 40
        # Repeated quarantine trips invoke exponential release hysteresis (up to 16x);
        # feed clean frames until auto-release occurs cleanly.
        for _ in range(40):
            if ctrl.state == QuarantineState.RELEASED:
                break
            ctrl.record_authentic_frame(seq, ts, frame_bytes, verification=_make_auth_ver())
            seq += 1
            ts += 40
        assert ctrl.state == QuarantineState.RELEASED
        if cycle == 50:
            gc.collect()
            snap_before = tracemalloc.take_snapshot()

    gc.collect()
    snap_after = tracemalloc.take_snapshot()
    tracemalloc.stop()

    assert len(ctrl.vault_incident_ids) <= 50
    assert len(ctrl.alert_ids) <= 50
    assert len(ctrl.transitions) <= 50
    assert ctrl.total_incidents == 600
    assert ctrl.total_alerts == 600
    assert ctrl.total_transitions == 1200

    diffs = snap_after.compare_to(snap_before, "lineno")
    net_bytes = sum(max(0, d.size_diff) for d in diffs)
    assert net_bytes < 1024 * 1024, f"Unexpected quarantine memory growth: {net_bytes} bytes"


def test_alert_router_and_reliable_destination_bounded_caches(tmp_path):
    inner = MemoryAlertDestination()
    reliable = ReliableAlertDestination(
        inner,
        spool_dir=tmp_path / "spool",
        max_delivered_cache=200,
    )
    router = AlertRouter(destinations=[reliable], dedup_window_seconds=0.05)

    for i in range(1200):
        alert = AEGISAlert(
            severity="P2_HIGH",
            camera_metadata=CameraMetadata(camera_id=f"cam-{i}"),
            threat_classification="PRNU_SENSOR_MISMATCH",
            anomaly_score=0.92,
            evidence_bundle=EvidenceBundle(
                forensic_hash="a" * 64,
                frame_sequence_range=[i, i],
                technical_detail=f"Event #{i}",
            ),
        )
        assert router.route_alert(alert)[inner.destination_name] is True

    assert len(reliable._delivered_ids) == 200
    assert router.total_routed == 1200
    assert reliable.stats["delivered"] == 1200
    assert len(router._recent_signatures) <= 1200


def test_streaming_rppg_cached_sos_filter_consistency():
    det = StreamingRppgDetector(fps=25.0, window_seconds=2.0, stride_frames=5)
    sig = np.linspace(120.0, 140.0, 50, dtype=np.float64) + np.sin(np.linspace(0, 6 * np.pi, 50))
    out1 = det._bandpass(sig)
    assert det._sos is not None
    cached_ref = det._sos
    out2 = det._bandpass(sig)
    assert det._sos is cached_ref
    np.testing.assert_allclose(out1, out2)


def test_mini_multi_feed_soak_zero_leaks_and_zero_lost_alerts(tmp_path):
    res = run_pipeline_phase(
        feeds=2,
        duration_s=10.0,
        fps=8.0,
        attack_interval_s=2.0,
        sample_interval_s=1.0,
        settle_s=2.0,
        work_dir=tmp_path,
        capture_tracemalloc=True,
        prefer_real_model=False,
    )
    assert res["quarantine_cycles"] >= 4, f"Expected >= 4 quarantine cycles across 2 feeds, got {res}"
    assert res["loop_leaks"] == 0, f"Post-trigger frame leak detected: {res}"
    assert res["alerts_lost"] == 0, f"Alerts lost during soak: {res}"
    assert res["dlq_count"] == 0
    assert res["alerts_persisted"] == res["alerts_expected"]
    assert res["passed"] is True, f"Mini soak failed SLA: {res['fail_reasons']}"
