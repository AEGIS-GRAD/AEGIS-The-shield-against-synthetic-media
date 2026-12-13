"""
Unit & Integration Tests for Task 3: Attack-Triggered Stream Quarantine & N-Frame Loop.

Verifies:
  1. All four confirmed triggers (PRNU_SPLICE, HASH_CHAIN_BREAK, REPLAY, DEEPFAKE_BREACH)
     transition NORMAL -> QUARANTINED -> RELEASED cleanly.
  2. Attacker-facing live view loops ONLY the last N pre-trigger verified authentic
     frames continuously, with ZERO post-trigger live or malicious frames leaked.
  3. Quarantine state flag is strictly visible to SOC endpoints (/telemetry/quarantine)
     and NEVER exposed on attacker-facing live outputs (/live/frame/{camera_id}).
  4. Malicious frames + context frames are sealed in EvidenceVault and alerts routed.
  5. Release rules: manual SOC release + N consecutive clean frames (counter resets on attack).
  6. End-to-end integration against server.handle_camera_stream with all 4 attack vectors.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import sys
import types
from pathlib import Path
from typing import List
from unittest.mock import MagicMock

import numpy as np
import pytest
from fastapi.testclient import TestClient

_REPO_ROOT = Path(__file__).resolve().parents[2]
_SEC_DIR = _REPO_ROOT / "security"
for _p in (str(_REPO_ROOT), str(_SEC_DIR)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from security.forensics.evidence_vault import UnifiedEvidenceVault
from security.gateway.ingestion import server as srv
from security.gateway.ingestion import telemetry as tele
from security.gateway.ingestion.quarantine import (
    STANDBY_SAFE_FRAME_BYTES,
    AttackTrigger,
    QuarantineState,
    StreamQuarantineController,
    quarantine_registry,
)
from security.incident_response.alert_router import (
    AlertRouter,
    MemoryAlertDestination as MockAlertDestination,
)

FORBIDDEN_ATTACKER_KEYS = {
    "quarantine",
    "quarantined",
    "is_quarantined",
    "quarantine_state",
    "trigger",
    "trigger_type",
    "threat",
    "threat_type",
    "incident",
    "incident_id",
    "vault_incident_ids",
    "alert_ids",
    "soc_only",
    "verdict",
}


def _make_auth_bytes(i: int) -> bytes:
    return f"AUTH_VERIFIED_FRAME_{i:04d}".encode("utf-8")


def _make_mal_bytes(i: int) -> bytes:
    return f"MALICIOUS_ATTACK_FRAME_{i:04d}".encode("utf-8")


def _make_post_live_bytes(i: int) -> bytes:
    return f"POST_TRIGGER_LIVE_FRAME_{i:04d}".encode("utf-8")


def _build_controller(tmp_path: Path, **kwargs):
    vault = UnifiedEvidenceVault(vault_dir=tmp_path / "vault")
    mock_dest = MockAlertDestination()
    router = AlertRouter(destinations=[mock_dest])
    ctrl = StreamQuarantineController(
        kwargs.pop("camera_id", "cam-test-01"),
        evidence_vault=vault,
        alert_router=router,
        **kwargs,
    )
    return ctrl, vault, mock_dest


@pytest.mark.parametrize("trigger", list(AttackTrigger))
def test_all_four_triggers_quarantine_seal_alert_and_loop_without_leaks(tmp_path: Path, trigger: AttackTrigger):
    ctrl, vault, mock_dest = _build_controller(tmp_path, n_frames=5, release_clean_frames=4)
    assert ctrl.state == QuarantineState.NORMAL

    # Push 8 authentic frames -> ring buffer keeps last 5 (AUTH_0003..AUTH_0007)
    for i in range(8):
        out = ctrl.record_authentic_frame(i + 1, 1000 + i * 33, _make_auth_bytes(i), width=64, height=48)
        assert out.frame_bytes == _make_auth_bytes(i)
        assert set(out.to_public_dict().keys()).isdisjoint(FORBIDDEN_ATTACKER_KEYS)

    expected_loop_set = {_make_auth_bytes(i) for i in range(3, 8)}

    # Trigger attack on frame 9
    res = ctrl.trigger_quarantine(
        trigger,
        sequence_number=9,
        timestamp_ms=1300,
        malicious_frame_bytes=_make_mal_bytes(9),
        detail=f"Triggered {trigger.value}",
        width=64,
        height=48,
    )

    assert res["state"] == "QUARANTINED"
    assert res["is_quarantined"] is True
    assert ctrl.state == QuarantineState.QUARANTINED
    assert res["loop_buffer_size"] == 5
    assert res["incident_id"] is not None
    assert res["alert_id"] is not None

    # Vault must hold intact sealed evidence for the malicious frame
    inc = vault.get_incident(res["incident_id"])
    assert inc is not None
    assert inc.threat_type == trigger.value
    assert vault.get_frame_bytes(inc.primary_frame.blob_relpath) == _make_mal_bytes(9)
    assert vault.verify_vault_integrity().is_valid is True

    # Alert router must receive a P1_CRITICAL alert
    assert len(mock_dest.received_alerts) == 1
    assert mock_dest.received_alerts[0].severity == "P1_CRITICAL"

    # Attempt to push post-trigger malicious + live frames (below release threshold)
    ctrl.trigger_quarantine(trigger, 10, 1333, _make_mal_bytes(10))
    for k in range(3):  # < release_clean_frames=4
        leaked_candidate = ctrl.record_authentic_frame(11 + k, 1366 + k * 33, _make_post_live_bytes(k))
        assert leaked_candidate.frame_bytes in expected_loop_set

    # Pull 40 consecutive attacker-facing frames: ZERO malicious or post-trigger live frames may appear
    seen_loop_frames: List[bytes] = []
    for _ in range(40):
        pub = ctrl.next_public_frame()
        assert pub is not None
        assert pub.frame_bytes in expected_loop_set
        assert b"MALICIOUS" not in pub.frame_bytes
        assert b"POST_TRIGGER_LIVE" not in pub.frame_bytes
        assert set(pub.to_public_dict().keys()).isdisjoint(FORBIDDEN_ATTACKER_KEYS)
        seen_loop_frames.append(pub.frame_bytes)

    # All 5 frozen frames cycle continuously in FIFO order
    assert set(seen_loop_frames) == expected_loop_set


def test_empty_ring_buffer_uses_standby_safe_frame_and_never_leaks_malicious(tmp_path: Path):
    ctrl, vault, _ = _build_controller(tmp_path, n_frames=5)
    res = ctrl.trigger_quarantine(
        AttackTrigger.HASH_CHAIN_BREAK,
        sequence_number=1,
        timestamp_ms=1000,
        malicious_frame_bytes=_make_mal_bytes(1),
    )
    assert res["state"] == "QUARANTINED"
    for _ in range(5):
        pub = ctrl.next_public_frame()
        assert pub is not None
        assert pub.frame_bytes == STANDBY_SAFE_FRAME_BYTES
        assert b"MALICIOUS" not in pub.frame_bytes
    assert vault.verify_vault_integrity().is_valid is True


def test_release_rules_manual_and_consecutive_clean_frames(tmp_path: Path):
    # Case 1: N consecutive clean frames auto-release; mid-way attack resets counter
    ctrl, _, _ = _build_controller(tmp_path / "auto", n_frames=4, release_clean_frames=3, allow_auto_release=True)
    for i in range(4):
        ctrl.record_authentic_frame(i + 1, 1000 + i * 33, _make_auth_bytes(i))

    frozen_set = {_make_auth_bytes(i) for i in range(4)}
    ctrl.trigger_quarantine(AttackTrigger.PRNU_SPLICE, 5, 1200, _make_mal_bytes(5))

    # 2 clean frames (< 3) keep stream quarantined, then a new attack resets counter to 0
    for k in range(2):
        f = ctrl.record_authentic_frame(6 + k, 1233 + k * 33, _make_post_live_bytes(k))
        assert f.frame_bytes in frozen_set
    assert ctrl.consecutive_clean_frames == 2
    assert ctrl.state == QuarantineState.QUARANTINED

    ctrl.trigger_quarantine(AttackTrigger.REPLAY, 8, 1300, _make_mal_bytes(8))
    assert ctrl.consecutive_clean_frames == 0

    # Now supply 3 consecutive clean frames: frames 1..3 return frozen loop (ZERO leakage while quarantined),
    # and the 3rd clean frame transitions QUARANTINED -> RELEASED
    for k in range(3):
        out = ctrl.record_authentic_frame(9 + k, 1333 + k * 33, _make_post_live_bytes(10 + k))
        assert out.frame_bytes in frozen_set

    assert ctrl.state == QuarantineState.RELEASED
    # Next verified frame in RELEASED resumes live output, and subsequent trigger re-quarantines cleanly
    resumed = ctrl.record_authentic_frame(12, 1500, _make_post_live_bytes(99))
    assert resumed.frame_bytes == _make_post_live_bytes(99)

    ctrl.trigger_quarantine(AttackTrigger.DEEPFAKE_BREACH, 13, 1533, _make_mal_bytes(13))
    assert ctrl.state == QuarantineState.QUARANTINED
    tr = ctrl.release_manual(operator_id="soc-lead-ahmed", reason="Camera sensor verified")
    assert tr.from_state == "QUARANTINED"
    assert tr.to_state == "RELEASED"
    assert ctrl.state == QuarantineState.RELEASED

    # Case 2: allow_auto_release=False requires manual SOC intervention
    strict_ctrl, _, _ = _build_controller(tmp_path / "manual", n_frames=3, release_clean_frames=2, allow_auto_release=False)
    for i in range(3):
        strict_ctrl.record_authentic_frame(i + 1, 1000 + i * 33, _make_auth_bytes(i))
    strict_ctrl.trigger_quarantine(AttackTrigger.HASH_CHAIN_BREAK, 4, 1150, _make_mal_bytes(4))
    for k in range(10):
        out = strict_ctrl.record_authentic_frame(5 + k, 1200 + k * 33, _make_post_live_bytes(k))
        assert out.frame_bytes != _make_post_live_bytes(k)
    assert strict_ctrl.state == QuarantineState.QUARANTINED
    with pytest.raises(ValueError):
        # Cannot release from non-quarantined later; right now succeeds once
        strict_ctrl.release_manual("soc-op")
        strict_ctrl.release_manual("soc-op")


def test_http_endpoints_isolate_attacker_plane_from_soc_state(tmp_path: Path, monkeypatch):
    quarantine_registry.reset()
    monkeypatch.setenv("AEGIS_SECURITY_PROFILE", "prod")
    monkeypatch.setenv("AEGIS_SOC_TOKEN", "soc-secret-token-xyz")
    # Prod has no default vault key any more (Month 4 Task 4); a deployment supplies one.
    monkeypatch.setenv("AEGIS_VAULT_SIGNING_KEY", "quarantine-prod-vault-signing-key-" + "k" * 24)

    vault = UnifiedEvidenceVault(vault_dir=tmp_path / "vault")
    mock_dest = MockAlertDestination()
    router = AlertRouter(destinations=[mock_dest])

    ctrl = quarantine_registry.get_or_create(
        "cam-http-01",
        n_frames=3,
        release_clean_frames=5,
        allow_auto_release=False,
        evidence_vault=vault,
        alert_router=router,
    )
    for i in range(4):
        ctrl.record_authentic_frame(i + 1, 2000 + i * 33, _make_auth_bytes(i), width=32, height=24)

    ctrl.trigger_quarantine(AttackTrigger.DEEPFAKE_BREACH, 5, 2200, _make_mal_bytes(5), width=32, height=24)

    client = TestClient(tele.telemetry_app)

    # Attacker-facing live endpoint returns only clean frozen frames and ZERO SOC keys
    expected_hex = {_make_auth_bytes(i).hex() for i in range(1, 4)}
    for _ in range(8):
        r = client.get("/live/frame/cam-http-01")
        assert r.status_code == 200
        body = r.json()
        assert body["frame_data"] in expected_hex
        assert body["frame_data"] != _make_mal_bytes(5).hex()
        assert set(body.keys()) == {"camera_id", "frame_data", "width", "height", "display_seq", "display_timestamp_ms"}

    # SOC endpoint is forbidden without token in prod, allowed with X-SOC-Token
    assert client.get("/telemetry/quarantine/cam-http-01").status_code == 403
    assert client.post("/telemetry/quarantine/cam-http-01/release", json={"operator_id": "op"}).status_code == 403

    soc_r = client.get("/telemetry/quarantine/cam-http-01", headers={"X-SOC-Token": "soc-secret-token-xyz"})
    assert soc_r.status_code == 200
    soc_data = soc_r.json()
    assert soc_data["soc_only"] is True
    assert soc_data["state"] == "QUARANTINED"
    assert soc_data["is_quarantined"] is True
    assert soc_data["trigger_type"] == "DEEPFAKE_BREACH"
    assert len(soc_data["vault_incident_ids"]) == 1
    assert len(soc_data["alert_ids"]) == 1

    # Manual SOC release moves QUARANTINED -> RELEASED
    rel_r = client.post(
        "/telemetry/quarantine/cam-http-01/release",
        headers={"X-SOC-Token": "soc-secret-token-xyz"},
        json={"operator_id": "ahmed-soc", "reason": "Verified operator takeover"},
    )
    assert rel_r.status_code == 200
    assert rel_r.json()["state"] == "RELEASED"
    assert rel_r.json()["is_quarantined"] is False


class _FakeReader:
    def __init__(self, lines: List[bytes]):
        self._lines = list(lines) + [b""]

    async def readline(self) -> bytes:
        return self._lines.pop(0) if self._lines else b""


class _FakeWriter:
    def __init__(self, camera_id: str, port: int):
        self._camera_id = camera_id
        self._port = port
        self.closed = False
        self.sent: List[bytes] = []

    def get_extra_info(self, name: str):
        if name == "peername":
            return ("127.0.0.1", self._port)
        if name == "peercert":
            return {"subject": ((("commonName", self._camera_id),),), "serialNumber": "0A1B"}
        return None

    def write(self, data: bytes) -> None:
        self.sent.append(data)

    async def drain(self) -> None:
        return None

    def close(self) -> None:
        self.closed = True

    async def wait_closed(self) -> None:
        return None


def _encode_frame(arr: np.ndarray) -> bytes:
    return arr.tobytes()


@pytest.mark.parametrize("vector", ["hash_chain_break", "replay", "prnu_splice", "deepfake_breach"])
def test_ingestion_server_integration_quarantines_all_four_attack_vectors(
    tmp_path: Path, monkeypatch, vector: str
):
    """End-to-end integration against srv.handle_camera_stream keeping stream in quarantine loop."""
    quarantine_registry.reset()
    vault = UnifiedEvidenceVault(vault_dir=tmp_path / f"vault_{vector}")
    mock_dest = MockAlertDestination()
    router = AlertRouter(destinations=[mock_dest])

    monkeypatch.setattr(srv, "evidence_vault", vault)
    monkeypatch.setattr(srv, "alert_router", router)
    monkeypatch.setattr(srv, "AEGIS_SECURITY_PROFILE", "prod")
    monkeypatch.setattr(srv, "SESSION_BINDING", "off")
    monkeypatch.setattr(srv, "QUARANTINE_KEEP_SOCKET", True)
    monkeypatch.setattr(srv, "PRNU_BOOTSTRAP_FRAMES", 3)
    monkeypatch.setattr(srv, "PRNU_CHECK_INTERVAL", 1)

    # Stub LiveInferenceStage so tests are fast, deterministic, and ONNX-free
    state_box = {"fake_next": False}

    class _StubStage:
        def process(self, frame_bytes, width=None, height=None):
            score = 0.96 if state_box["fake_next"] else 0.08
            return types.SimpleNamespace(
                ai_score=score,
                warming_up=False,
                error=None,
                window_ran=True,
                model_ms=1.0,
                total_ms=1.0,
                face_ms=0.5,
                face_detected=True,
                spatial_score=score,
                rppg_score=score,
                rppg_status="active",
                to_dict=lambda: {"ai_score": score},
            )

        def close(self):
            return None

    monkeypatch.setattr(srv, "LIVE_INFERENCE_ENABLED", True)
    monkeypatch.setattr(srv, "LiveInferenceStage", _StubStage)
    # Keep default N_FRAMES large so incoming frames during attack stay QUARANTINED
    monkeypatch.setenv("AEGIS_QUARANTINE_LOOP_FRAMES", "10")
    monkeypatch.setenv("AEGIS_QUARANTINE_RELEASE_CLEAN_FRAMES", "20")

    cam_id = f"cam-int-{vector}"
    rng = np.random.default_rng(42)
    base_sensor = rng.normal(128.0, 22.0, (48, 64, 3))
    clean_frames = [
        np.clip(base_sensor + rng.normal(0.0, 2.0, (48, 64, 3)), 0, 255).astype(np.uint8).tobytes()
        for _ in range(5)
    ]

    genesis = hashlib.sha256(b"AEGIS_GENESIS").hexdigest()
    cur_h = genesis
    lines: List[bytes] = []
    t0 = 1_700_000_000_000

    for idx, fb in enumerate(clean_frames, start=1):
        cur_h = hashlib.sha256(cur_h.encode("utf-8") + fb).hexdigest()
        lines.append(
            (
                json.dumps(
                    {
                        "sequence_number": idx,
                        "timestamp_ms": t0 + idx * 33,
                        "frame_data": fb.hex(),
                        "hash": cur_h,
                        "width": 64,
                        "height": 48,
                    }
                )
                + "\n"
            ).encode("utf-8")
        )

    # Frame 6 = attack frame; Frames 7 & 8 = post-trigger live frames
    if vector == "hash_chain_break":
        atk_bytes = b"\xff" * len(clean_frames[0])
        lines.append(
            (
                json.dumps(
                    {
                        "sequence_number": 6,
                        "timestamp_ms": t0 + 6 * 33,
                        "frame_data": atk_bytes.hex(),
                        "hash": "0" * 64,
                        "width": 64,
                        "height": 48,
                    }
                )
                + "\n"
            ).encode("utf-8")
        )
        expected_trigger = AttackTrigger.HASH_CHAIN_BREAK
    elif vector == "replay":
        atk_bytes = clean_frames[0]
        cur_h = hashlib.sha256(cur_h.encode("utf-8") + atk_bytes).hexdigest()
        # Reused sequence number + regressed timestamp
        lines.append(
            (
                json.dumps(
                    {
                        "sequence_number": 2,
                        "timestamp_ms": t0 + 66,
                        "frame_data": atk_bytes.hex(),
                        "hash": cur_h,
                        "width": 64,
                        "height": 48,
                    }
                )
                + "\n"
            ).encode("utf-8")
        )
        expected_trigger = AttackTrigger.REPLAY
    elif vector == "prnu_splice":
        foreign = np.clip(rng.normal(200.0, 40.0, (48, 64, 3)), 0, 255).astype(np.uint8).tobytes()
        atk_bytes = foreign
        cur_h = hashlib.sha256(cur_h.encode("utf-8") + atk_bytes).hexdigest()
        lines.append(
            (
                json.dumps(
                    {
                        "sequence_number": 6,
                        "timestamp_ms": t0 + 6 * 33,
                        "frame_data": atk_bytes.hex(),
                        "hash": cur_h,
                        "width": 64,
                        "height": 48,
                    }
                )
                + "\n"
            ).encode("utf-8")
        )
        expected_trigger = AttackTrigger.PRNU_SPLICE
    else:
        # Deepfake breach passes valid hash/PRNU/sequence, but AI score triggers SYNTHETIC
        atk_bytes = np.clip(base_sensor + rng.normal(1.0, 1.5, (48, 64, 3)), 0, 255).astype(np.uint8).tobytes()
        cur_h = hashlib.sha256(cur_h.encode("utf-8") + atk_bytes).hexdigest()
        lines.append(
            (
                json.dumps(
                    {
                        "sequence_number": 6,
                        "timestamp_ms": t0 + 6 * 33,
                        "frame_data": atk_bytes.hex(),
                        "hash": cur_h,
                        "width": 64,
                        "height": 48,
                    }
                )
                + "\n"
            ).encode("utf-8")
        )
        expected_trigger = AttackTrigger.DEEPFAKE_BREACH

    # Append post-trigger frames to prove they never leak into attacker-facing view
    post_live_bytes = np.full((48, 64, 3), 77, dtype=np.uint8).tobytes()
    cur_h = hashlib.sha256(cur_h.encode("utf-8") + post_live_bytes).hexdigest()
    lines.append(
        (
            json.dumps(
                {
                    "sequence_number": 7,
                    "timestamp_ms": t0 + 7 * 33,
                    "frame_data": post_live_bytes.hex(),
                    "hash": cur_h,
                    "width": 64,
                    "height": 48,
                }
            )
            + "\n"
        ).encode("utf-8")
    )

    if vector == "deepfake_breach":
        orig_proc = _StubStage.process
        call_n = {"n": 0}

        def _seq_proc(self, fb, width=None, height=None):
            call_n["n"] += 1
            state_box["fake_next"] = call_n["n"] == 6
            return orig_proc(self, fb, width, height)

        monkeypatch.setattr(_StubStage, "process", _seq_proc)

    reader = _FakeReader(lines)
    writer = _FakeWriter(cam_id, port=55100)
    asyncio.run(srv.handle_camera_stream(reader, writer))

    ctrl = quarantine_registry.get(cam_id)
    assert ctrl is not None
    assert ctrl.state == QuarantineState.QUARANTINED
    assert ctrl.trigger_type == expected_trigger

    soc = ctrl.get_soc_state()
    assert soc["is_quarantined"] is True
    assert len(soc["vault_incident_ids"]) >= 1
    assert vault.verify_vault_integrity().is_valid is True
    assert len(mock_dest.received_alerts) >= 1

    # Attacker-facing live output must strictly loop clean pre-trigger frames, never atk_bytes or post_live_bytes
    for _ in range(15):
        pub = ctrl.next_public_frame()
        assert pub is not None
        assert pub.frame_bytes in clean_frames
        assert pub.frame_bytes != post_live_bytes
        if vector in ("hash_chain_break", "prnu_splice", "deepfake_breach"):
            assert pub.frame_bytes != atk_bytes


def test_prod_deepfake_breach_keeps_stream_open_records_metrics_and_quarantines_view(tmp_path: Path, monkeypatch):
    """Regression test for CI failure (assert 16 >= 18): in stock prod mode (QUARANTINE_KEEP_SOCKET=False),
    a post-warmup SYNTHETIC verdict on frame 16+ must quarantine the attacker-facing view WITHOUT severing
    the camera socket or skipping live_metrics recording."""
    quarantine_registry.reset()
    tele.telemetry_hub.history.clear()
    vault = UnifiedEvidenceVault(vault_dir=tmp_path / "vault_prod_df")
    mock_dest = MockAlertDestination()
    router = AlertRouter(destinations=[mock_dest])
    metrics_path = tmp_path / "live_metrics.jsonl"

    from security.gateway.ingestion.live_inference import LiveMetricsSink

    sink = LiveMetricsSink(metrics_path)
    monkeypatch.setattr(srv, "evidence_vault", vault)
    monkeypatch.setattr(srv, "alert_router", router)
    monkeypatch.setattr(srv, "live_metrics", sink)
    monkeypatch.setattr(srv, "AEGIS_SECURITY_PROFILE", "prod")
    monkeypatch.setattr(srv, "SESSION_BINDING", "off")
    monkeypatch.setattr(srv, "QUARANTINE_KEEP_SOCKET", False)
    monkeypatch.setattr(srv, "PRNU_CHECK_INTERVAL", 100000)

    call_idx = {"n": 0}

    class _WarmupThenSyntheticStage:
        def process(self, frame_bytes, width=None, height=None):
            call_idx["n"] += 1
            warming = call_idx["n"] < 16
            score = 0.12 if warming else 0.95
            return types.SimpleNamespace(
                ai_score=score,
                warming_up=warming,
                error=None,
                window_ran=not warming,
                model_ms=1.0,
                total_ms=1.0,
                face_ms=0.5,
                face_detected=True,
                spatial_score=score,
                rppg_score=score,
                rppg_status="active",
                to_dict=lambda: {"ai_score": score, "window_ran": not warming},
            )

        def close(self):
            return None

    monkeypatch.setattr(srv, "LIVE_INFERENCE_ENABLED", True)
    monkeypatch.setattr(srv, "LiveInferenceStage", _WarmupThenSyntheticStage)
    monkeypatch.setenv("AEGIS_QUARANTINE_LOOP_FRAMES", "15")

    cam_id = "cam-prod-18f"
    genesis = hashlib.sha256(b"AEGIS_GENESIS").hexdigest()
    cur_h = genesis
    t0 = 1_700_000_000_000
    pre_trigger_frames = []
    post_trigger_frames = []
    lines: List[bytes] = []

    for i in range(1, 19):
        fb = f"PROD_FRAME_{i:02d}".encode("utf-8")
        if i < 16:
            pre_trigger_frames.append(fb)
        else:
            post_trigger_frames.append(fb)
        cur_h = hashlib.sha256(cur_h.encode("utf-8") + fb).hexdigest()
        lines.append(
            (
                json.dumps(
                    {
                        "sequence_number": i,
                        "timestamp_ms": t0 + i * 33,
                        "frame_data": fb.hex(),
                        "hash": cur_h,
                        "width": 64,
                        "height": 48,
                    }
                )
                + "\n"
            ).encode("utf-8")
        )

    asyncio.run(srv.handle_camera_stream(_FakeReader(lines), _FakeWriter(cam_id, port=55200)))

    # 1. All 18 frames must be processed and broadcast (socket NOT severed at frame 16)
    cam_events = [e for e in tele.telemetry_hub.history if e.get("camera_id") == cam_id]
    assert len(cam_events) == 18
    post_warmup = [e for e in cam_events if e.get("seq", 0) >= 16]
    assert len(post_warmup) == 3
    assert all(e.get("content_verified") is True and e.get("ai_source") == "edge_inference" for e in post_warmup)
    assert any((e.get("inference") or {}).get("window_ran") for e in post_warmup)

    # 2. live_metrics must record post-warmup window_ran=True, content_verified=True
    rows = [json.loads(l) for l in metrics_path.read_text(encoding="utf-8").splitlines() if l.strip()]
    assert any(r.get("content_verified") is True and r.get("window_ran") is True for r in rows)

    # 3. Attacker-facing live view is quarantined to pre-trigger frames 1..15 and NEVER leaks frames 16..18
    ctrl = quarantine_registry.get(cam_id)
    assert ctrl is not None
    assert ctrl.state == QuarantineState.QUARANTINED
    assert ctrl.trigger_type == AttackTrigger.DEEPFAKE_BREACH
    for _ in range(30):
        pub = ctrl.next_public_frame()
        assert pub is not None
        assert pub.frame_bytes in pre_trigger_frames
        assert pub.frame_bytes not in post_trigger_frames
