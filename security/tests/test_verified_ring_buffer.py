"""
Unit, Tamper-Evidence, Concurrency & Ingestion Integration Tests
for Week 13 Task 2: N-Frame Verified Ring Buffer.
"""

from __future__ import annotations

import asyncio
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
import hashlib
import json
from pathlib import Path
import sys
import types
from typing import List

import numpy as np
import pytest

_REPO_ROOT = Path(__file__).resolve().parents[2]
_SEC_DIR = _REPO_ROOT / "security"
for _p in (str(_REPO_ROOT), str(_SEC_DIR)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from security.forensics.evidence_vault import UnifiedEvidenceVault
from security.gateway.ingestion import server as srv
from security.gateway.ingestion.quarantine import (
    STANDBY_SAFE_FRAME_BYTES,
    AttackTrigger,
    StreamQuarantineController,
    quarantine_registry,
)
from security.incident_response.alert_router import (
    AlertRouter,
    MemoryAlertDestination,
)
from security.stream_integrity.verified_ring_buffer import (
    AdmissionRejection,
    FrameVerificationResult,
    RingBufferTamperError,
    TamperKind,
    VerifiedFrameRingBuffer,
    compute_slot_hash,
)


def _ok_verification(
    *,
    content_score: float = 0.08,
    prnu_pce: float = 92.5,
    combined_score: float = 0.06,
    model_version: str = "video-swin-tiny-surveillance-int8",
) -> FrameVerificationResult:
    return FrameVerificationResult(
        hash_chain_ok=True,
        timestamp_ok=True,
        prnu_ok=True,
        content_verified=True,
        verdict="AUTHENTIC",
        content_score=content_score,
        prnu_pce=prnu_pce,
        combined_score=combined_score,
        model_version=model_version,
    )


def _chain_step(prev_hash: str, raw: bytes) -> str:
    return hashlib.sha256(prev_hash.encode("utf-8") + raw).hexdigest()


def _populate(
    buf: VerifiedFrameRingBuffer,
    count: int,
    *,
    start_seq: int = 1,
    start_ts: int = 1_700_000_000_000,
    payload_size: int = 64,
) -> None:
    cur = hashlib.sha256(b"AEGIS_GENESIS").hexdigest()
    for i in range(count):
        seq = start_seq + i
        ts = start_ts + i * 33
        raw = f"FRAME_{seq:05d}_".encode("utf-8").ljust(payload_size, b"\x41")
        cur = _chain_step(cur, raw)
        buf.push(
            sequence_number=seq,
            timestamp_ms=ts,
            frame_bytes=raw,
            chain_hash=cur,
            verification=_ok_verification(),
            width=64,
            height=48,
        )


# ---------------------------------------------------------------------------
# 1. Fail-Closed Admission Gate Tests
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "bad_kwargs",
    [
        {"hash_chain_ok": False},
        {"timestamp_ok": False},
        {"prnu_ok": False},
        {"content_verified": False},
        {"verdict": "SYNTHETIC"},
        {"verdict": "INTEGRITY_ONLY"},
        {"verdict": "UNCERTAIN"},
        {"verdict": "INTEGRITY_UNKNOWN"},
        {"content_score": None},
        {"content_score": 0.50},
        {"content_score": 0.91},
        {"content_score": -0.01},
        {"content_score": float("nan")},
        {"content_score": float("inf")},
    ],
)
def test_admission_rejects_any_unverified_or_non_authentic_frame(bad_kwargs):
    buf = VerifiedFrameRingBuffer("cam-gate", capacity_n=10)
    base = {
        "hash_chain_ok": True,
        "timestamp_ok": True,
        "prnu_ok": True,
        "content_verified": True,
        "verdict": "AUTHENTIC",
        "content_score": 0.05,
    }
    base.update(bad_kwargs)
    vr = FrameVerificationResult(**base)

    res = buf.try_push(
        sequence_number=1,
        timestamp_ms=1000,
        frame_bytes=b"VALID_BYTES",
        chain_hash="a" * 64,
        verification=vr,
    )
    assert res.accepted is False
    assert res.slot is None
    assert len(buf) == 0
    assert buf.total_rejected == 1

    with pytest.raises(AdmissionRejection):
        buf.push(
            sequence_number=2,
            timestamp_ms=1033,
            frame_bytes=b"VALID_BYTES",
            chain_hash="b" * 64,
            verification=vr,
        )
    assert len(buf) == 0
    assert buf.total_rejected == 2


def test_admission_rejects_invalid_bytes_missing_chain_and_ordering_regressions():
    buf = VerifiedFrameRingBuffer("cam-order", capacity_n=5, max_memory_bytes=128)
    vr = _ok_verification()

    assert buf.try_push(
        sequence_number=1,
        timestamp_ms=1000,
        frame_bytes=b"",
        chain_hash="c" * 64,
        verification=vr,
    ).reason == "empty_frame_bytes"

    assert (
        buf.try_push(
            sequence_number=1,
            timestamp_ms=1000,
            frame_bytes=b"x" * 200,
            chain_hash="c" * 64,
            verification=vr,
        ).reason
        or ""
    ).startswith("frame_exceeds_memory_cap")

    assert buf.try_push(
        sequence_number=1,
        timestamp_ms=1000,
        frame_bytes=b"frame-1",
        chain_hash="   ",
        verification=vr,
    ).reason == "missing_chain_hash"

    # Admit frame seq=10, ts=2000
    assert buf.try_push(
        sequence_number=10,
        timestamp_ms=2000,
        frame_bytes=b"frame-10",
        chain_hash="d" * 64,
        verification=vr,
    ).accepted

    # Duplicate or regressed sequence rejected
    dup = buf.try_push(
        sequence_number=10,
        timestamp_ms=2033,
        frame_bytes=b"frame-10-dup",
        chain_hash="e" * 64,
        verification=vr,
    )
    assert dup.accepted is False
    assert (dup.reason or "").startswith("non_monotonic_sequence")

    # Regressed timestamp rejected
    back_ts = buf.try_push(
        sequence_number=11,
        timestamp_ms=1999,
        frame_bytes=b"frame-11",
        chain_hash="f" * 64,
        verification=vr,
    )
    assert back_ts.accepted is False
    assert (back_ts.reason or "").startswith("timestamp_regressed")
    assert len(buf) == 1


# ---------------------------------------------------------------------------
# 2. Tamper-Evidence Tests (Mutated Frame, Reordered Slot, Skipped Hash, Metadata)
# ---------------------------------------------------------------------------


def test_tamper_mutated_frame_detected_and_blocks_snapshot():
    buf = VerifiedFrameRingBuffer("cam-tamper-frame", capacity_n=6)
    _populate(buf, 6)
    assert buf.verify_integrity().ok is True

    # Mutate 1 byte of frame payload inside slot index 2 without updating hashes
    victim = buf._slots[2]
    mutated_bytes = bytearray(victim.frame_bytes)
    mutated_bytes[0] ^= 0xFF
    buf._slots[2] = replace(victim, frame_bytes=bytes(mutated_bytes))

    chk = buf.verify_integrity()
    assert chk.ok is False
    assert chk.failure_kind == TamperKind.FRAME_MUTATED
    assert chk.failing_position == 2

    with pytest.raises(RingBufferTamperError) as exc_info:
        buf.snapshot(verify=True)
    assert exc_info.value.result.failure_kind == TamperKind.FRAME_MUTATED


def test_tamper_reordered_slots_detected():
    buf = VerifiedFrameRingBuffer("cam-tamper-reorder", capacity_n=6)
    _populate(buf, 5)

    # Swap slot 1 and slot 3
    s1, s3 = buf._slots[1], buf._slots[3]
    buf._slots[1] = s3
    buf._slots[3] = s1

    chk = buf.verify_integrity()
    assert chk.ok is False
    assert chk.failure_kind == TamperKind.SLOT_REORDERED

    with pytest.raises(RingBufferTamperError) as exc_info:
        buf.snapshot(verify=True)
    assert exc_info.value.result.failure_kind == TamperKind.SLOT_REORDERED


def test_tamper_skipped_hash_link_or_dropped_slot_detected():
    buf = VerifiedFrameRingBuffer("cam-tamper-skip", capacity_n=6)
    _populate(buf, 5)

    # Drop middle slot (pos 2) so pos 3 points to the removed slot's hash
    slots = list(buf._slots)
    del slots[2]
    buf._slots.clear()
    buf._slots.extend(slots)

    chk = buf.verify_integrity()
    assert chk.ok is False
    assert chk.failure_kind == TamperKind.HASH_LINK_SKIPPED
    assert chk.failing_position == 2

    with pytest.raises(RingBufferTamperError) as exc_info:
        buf.snapshot(verify=True)
    assert exc_info.value.result.failure_kind == TamperKind.HASH_LINK_SKIPPED


def test_tamper_metadata_or_forged_slot_hash_detected():
    buf = VerifiedFrameRingBuffer("cam-tamper-meta", capacity_n=5)
    _populate(buf, 4)

    # Case A: Alter verification score without updating slot_hash
    s1 = buf._slots[1]
    bad_vr = replace(s1.verification, content_score=0.99)
    buf._slots[1] = replace(s1, verification=bad_vr)
    chk = buf.verify_integrity()
    assert chk.ok is False
    assert chk.failure_kind == TamperKind.METADATA_TAMPERED
    assert chk.failing_position == 1

    # Case B: Attacker even recomputes slot_hash with synthetic verification state -> still caught!
    forged_vr = replace(s1.verification, verdict="SYNTHETIC")
    forged_hash = compute_slot_hash(
        slot_index=s1.slot_index,
        camera_id=s1.camera_id,
        sequence_number=s1.sequence_number,
        timestamp_ms=s1.timestamp_ms,
        frame_sha256=s1.frame_sha256,
        chain_hash=s1.chain_hash,
        verification=forged_vr,
        prev_slot_hash=s1.prev_slot_hash,
    )
    buf._slots[1] = replace(s1, verification=forged_vr, slot_hash=forged_hash)
    chk2 = buf.verify_integrity()
    assert chk2.ok is False
    assert chk2.failure_kind == TamperKind.METADATA_TAMPERED
    assert chk2.failing_position == 1


def test_tamper_head_root_mismatch_detected():
    buf = VerifiedFrameRingBuffer("cam-tamper-root", capacity_n=4)
    _populate(buf, 3)
    buf.head_slot_hash = "0" * 64

    chk = buf.verify_integrity()
    assert chk.ok is False
    assert chk.failure_kind == TamperKind.CHAIN_ROOT_MISMATCH


# ---------------------------------------------------------------------------
# 3. Eviction, Memory Cap & Underfill (< N and 0) Behavior
# ---------------------------------------------------------------------------


def test_fifo_capacity_eviction_preserves_chain_across_wraparound():
    n = 10
    buf = VerifiedFrameRingBuffer("cam-evict-cap", capacity_n=n)
    _populate(buf, 27)

    assert len(buf) == n
    assert buf.total_admitted == 27
    assert buf.total_evicted_capacity == 17
    assert buf.tail_anchor_hash != buf.genesis_hash

    snap = buf.snapshot(verify=True)
    assert snap.available == n
    assert snap.empty is False
    assert snap.underfilled is False
    assert snap.integrity_verified is True
    assert [s.sequence_number for s in snap.slots] == list(range(18, 28))
    assert snap.slots[0].prev_slot_hash == snap.tail_anchor_hash
    assert snap.slots[-1].slot_hash == snap.head_slot_hash


def test_memory_cap_evicts_oldest_and_never_exceeds_budget():
    # Capacity allows 30 frames, but 10_000 B cap only fits 3 x 3_000 B frames
    buf = VerifiedFrameRingBuffer("cam-memcap", capacity_n=30, max_memory_bytes=10_000)
    _populate(buf, 12, payload_size=3000)

    assert buf.current_memory_bytes <= 10_000
    assert buf.current_memory_bytes == 9000
    assert len(buf) == 3
    assert buf.total_evicted_memory == 9
    assert buf.total_evicted_capacity == 0

    snap = buf.snapshot(verify=True)
    assert snap.memory_bytes == 9000
    assert [s.sequence_number for s in snap.slots] == [10, 11, 12]


def test_underfill_zero_and_partial_frames():
    buf = VerifiedFrameRingBuffer("cam-underfill", capacity_n=8)

    # 0 verified frames -> non-blocking empty underfilled snapshot
    snap0 = buf.snapshot(verify=True)
    assert snap0.empty is True
    assert snap0.underfilled is True
    assert snap0.available == 0
    assert snap0.target_n == 8
    assert snap0.slots == ()
    assert snap0.integrity_verified is True
    assert buf.latest() is None

    # k < N (3 < 8) -> returns the 3 verified frames marked underfilled=True
    _populate(buf, 3)
    snap3 = buf.snapshot(verify=True)
    assert snap3.empty is False
    assert snap3.underfilled is True
    assert snap3.available == 3
    assert [s.sequence_number for s in snap3.slots] == [1, 2, 3]

    # Exact N (8 == 8) -> underfilled becomes False
    _populate(buf, 5, start_seq=4, start_ts=1_700_000_000_100)
    snap8 = buf.snapshot(verify=True)
    assert snap8.empty is False
    assert snap8.underfilled is False
    assert snap8.available == 8


# ---------------------------------------------------------------------------
# 4. Concurrent 16-Feed Isolation + Quarantine & Ingestion Integration
# ---------------------------------------------------------------------------


def test_concurrent_16_feeds_isolation_and_integrity():
    feeds = 16
    frames_per_feed = 80
    n = 30
    buffers = [
        VerifiedFrameRingBuffer(f"cam-{i:02d}", capacity_n=n, max_memory_bytes=2 * 1024 * 1024)
        for i in range(feeds)
    ]

    def _run_feed(idx: int) -> None:
        buf = buffers[idx]
        cur = hashlib.sha256(f"FEED_{idx}".encode("utf-8")).hexdigest()
        for seq in range(1, frames_per_feed + 1):
            raw = f"CAM{idx:02d}_SEQ{seq:04d}_".encode("utf-8").ljust(4096, b"\x5a")
            cur = _chain_step(cur, raw)
            buf.push(
                sequence_number=seq,
                timestamp_ms=1_700_000_000_000 + seq * 33,
                frame_bytes=raw,
                chain_hash=cur,
                verification=_ok_verification(),
            )

    with ThreadPoolExecutor(max_workers=feeds) as pool:
        futures = [pool.submit(_run_feed, i) for i in range(feeds)]
        for fut in futures:
            fut.result()

    for idx, buf in enumerate(buffers):
        snap = buf.snapshot(verify=True)
        assert snap.integrity_verified is True
        assert snap.available == n
        assert all(s.camera_id == f"cam-{idx:02d}" for s in snap.slots)
        assert [s.sequence_number for s in snap.slots] == list(range(frames_per_feed - n + 1, frames_per_feed + 1))


def test_quarantine_controller_fails_closed_on_buffer_tamper_and_isolates_soc_stats(tmp_path: Path):
    vault = UnifiedEvidenceVault(vault_dir=tmp_path / "vault")
    dest = MemoryAlertDestination()
    router = AlertRouter(destinations=[dest])
    ctrl = StreamQuarantineController(
        "cam-q-integ",
        n_frames=5,
        evidence_vault=vault,
        alert_router=router,
    )

    # Attempted push with INTEGRITY_ONLY must NOT enter verified_ring_buffer
    ctrl.record_authentic_frame(
        1,
        1000,
        b"UNVERIFIED_CONTENT_FRAME",
        chain_hash="a" * 64,
        verification=FrameVerificationResult(
            hash_chain_ok=True,
            timestamp_ok=True,
            prnu_ok=True,
            content_verified=False,
            verdict="INTEGRITY_ONLY",
            content_score=None,
        ),
    )
    assert len(ctrl.verified_ring_buffer) == 0

    # Push 3 genuine fully verified frames
    for seq in range(2, 5):
        out = ctrl.record_authentic_frame(
            seq,
            1000 + seq * 33,
            f"AUTH_{seq}".encode("utf-8"),
            chain_hash="b" * 64,
            verification=_ok_verification(),
        )
        assert set(out.to_public_dict().keys()) == {
            "camera_id",
            "frame_data",
            "width",
            "height",
            "display_seq",
            "display_timestamp_ms",
        }

    assert len(ctrl.verified_ring_buffer) == 3
    soc = ctrl.get_soc_state()
    assert soc["ring_buffer"]["available"] == 3
    assert soc["ring_buffer"]["underfilled"] is True

    # Tamper a stored frame in-memory before quarantine triggers -> must fail closed to STANDBY
    slot0 = ctrl.verified_ring_buffer._slots[0]
    ctrl.verified_ring_buffer._slots[0] = replace(slot0, frame_bytes=b"EVIL_MUTATED")
    res = ctrl.trigger_quarantine(
        AttackTrigger.PRNU_SPLICE,
        sequence_number=5,
        timestamp_ms=1200,
        malicious_frame_bytes=b"SPLICE",
    )
    assert res["attacker_frame"].frame_bytes == STANDBY_SAFE_FRAME_BYTES


def test_ingestion_server_only_admits_post_warmup_authentic_frames_to_verified_buffer(
    tmp_path: Path, monkeypatch
):
    quarantine_registry.reset()
    vault = UnifiedEvidenceVault(vault_dir=tmp_path / "vault_srv")
    router = AlertRouter(destinations=[MemoryAlertDestination()])

    monkeypatch.setattr(srv, "evidence_vault", vault)
    monkeypatch.setattr(srv, "alert_router", router)
    monkeypatch.setattr(srv, "AEGIS_SECURITY_PROFILE", "prod")
    monkeypatch.setattr(srv, "SESSION_BINDING", "off")
    monkeypatch.setattr(srv, "PRNU_CHECK_INTERVAL", 100000)

    call_n = {"n": 0}

    class _MixedStage:
        model_version = "stub_v1"

        def process(self, frame_bytes, width=None, height=None):
            call_n["n"] += 1
            warming = call_n["n"] <= 3
            return types.SimpleNamespace(
                ai_score=0.09,
                warming_up=warming,
                error=None,
                window_ran=not warming,
                model_ms=1.0,
                total_ms=1.0,
                face_ms=0.2,
                face_detected=True,
                spatial_score=0.09,
                rppg_score=0.09,
                rppg_status="warming_up" if warming else "active",
                model_version="stub_v1",
                to_dict=lambda: {"ai_score": 0.09, "window_ran": not warming},
            )

        def close(self):
            return None

    monkeypatch.setattr(srv, "LIVE_INFERENCE_ENABLED", True)
    monkeypatch.setattr(srv, "LiveInferenceStage", _MixedStage)

    cam_id = "cam-srv-ring-01"
    cur_h = hashlib.sha256(b"AEGIS_GENESIS").hexdigest()
    t0 = 1_700_000_000_000
    lines: List[bytes] = []
    for i in range(1, 7):
        fb = f"LIVE_RING_FRAME_{i:02d}".encode("utf-8")
        cur_h = _chain_step(cur_h, fb)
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

    class _FakeReader:
        def __init__(self, payloads: List[bytes]):
            self._payloads = list(payloads) + [b""]

        async def readline(self) -> bytes:
            return self._payloads.pop(0) if self._payloads else b""

    class _FakeWriter:
        def get_extra_info(self, name: str):
            if name == "peername":
                return ("127.0.0.1", 55444)
            if name == "peercert":
                return {"subject": ((("commonName", cam_id),),), "serialNumber": "11"}
            return None

        def write(self, data: bytes) -> None:
            return None

        async def drain(self) -> None:
            return None

        def close(self) -> None:
            return None

        async def wait_closed(self) -> None:
            return None

    asyncio.run(srv.handle_camera_stream(_FakeReader(lines), _FakeWriter()))

    ctrl = quarantine_registry.get(cam_id)
    assert ctrl is not None
    snap = ctrl.verified_ring_buffer.snapshot(verify=True)
    # Frames 1..3 were warmup (UNCERTAIN, content_verified=False) -> excluded!
    # Frames 4..6 were post-warmup AUTHENTIC -> admitted!
    assert snap.available == 3
    assert [s.sequence_number for s in snap.slots] == [4, 5, 6]
    assert snap.slots[0].verification.model_version == "stub_v1"
    assert snap.integrity_verified is True
