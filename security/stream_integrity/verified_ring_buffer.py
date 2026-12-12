"""
AEGIS N-Frame Verified Ring Buffer (Week 13 Task 2)
=================================================

Bounded, thread-safe, cryptographically linked in-memory ring buffer retaining
the last ``N`` live surveillance frames that passed **all** four verification
gates:

1. Hash-chain link (``hash_chain_ok=True`` + non-empty ``chain_hash``)
2. Timestamp & sequence monotonicity (``timestamp_ok=True`` + increasing seq/ts)
3. Physical PRNU sensor fingerprint (``prnu_ok=True``)
4. Live AI content verification (``content_verified=True``, ``verdict=="AUTHENTIC"``,
   finite ``content_score`` below ``max_content_score``)

Security Invariants
-------------------
- **Fail-closed admission:** Any frame missing even one check or carrying a
  non-AUTHENTIC verdict (e.g., ``INTEGRITY_ONLY``, ``UNCERTAIN``,
  ``INTEGRITY_UNKNOWN``, ``SYNTHETIC``) is refused entry.
- **Linked tamper-evidence:** Every slot computes ``frame_sha256`` over raw
  frame bytes and ``slot_hash`` over canonical JSON binding ``camera_id``,
  ``slot_index``, ``sequence_number``, ``timestamp_ms``, ``frame_sha256``,
  ``chain_hash``, ``verification``, and ``prev_slot_hash``. Modifying a frame
  byte, altering verification metadata, reordering two slots, or dropping/skipping
  a slot breaks ``verify_integrity()`` deterministically.
- **Bounded FIFO eviction with preserved anchor:** Evicting the oldest slot on
  capacity (``> capacity_n``) or memory-cap pressure (``> max_memory_bytes``)
  advances ``tail_anchor_hash = evicted.slot_hash``, keeping the remaining
  retained window continuously verifiable across unbounded wraparounds.
- **Explicit underfill semantics:** When ``0`` or ``k < N`` verified frames
  exist, ``snapshot()`` returns immediately with ``empty=True/False`` and
  ``underfilled=True`` instead of blocking or padding synthetic frames.
"""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass, field
from enum import Enum
import hashlib
import json
import math
import os
import threading
import time
from typing import Any, Deque, Dict, Optional, Tuple


def _env_int(name: str, fallback_names: Tuple[str, ...], default: int) -> int:
    for key in (name, *fallback_names):
        raw = os.environ.get(key)
        if raw is not None and raw.strip() != "":
            return int(raw)
    return default


DEFAULT_RING_BUFFER_CAPACITY: int = _env_int(
    "AEGIS_RING_BUFFER_SIZE",
    ("AEGIS_QUARANTINE_LOOP_FRAMES",),
    30,
)
DEFAULT_RING_BUFFER_MAX_BYTES: int = _env_int(
    "AEGIS_RING_BUFFER_MAX_BYTES",
    (),
    16 * 1024 * 1024,  # 16 MiB per feed cap
)
DEFAULT_MAX_CONTENT_SCORE: float = float(
    os.environ.get("AEGIS_RING_BUFFER_MAX_CONTENT_SCORE", "0.5")
)


class TamperKind(str, Enum):
    FRAME_MUTATED = "FRAME_MUTATED"
    SLOT_REORDERED = "SLOT_REORDERED"
    HASH_LINK_SKIPPED = "HASH_LINK_SKIPPED"
    METADATA_TAMPERED = "METADATA_TAMPERED"
    CHAIN_ROOT_MISMATCH = "CHAIN_ROOT_MISMATCH"


class AdmissionRejection(ValueError):
    """Raised by ``push()`` when a frame fails fail-closed admission rules."""

    def __init__(self, reason: str):
        self.reason = reason
        super().__init__(f"Ring buffer admission rejected: {reason}")


@dataclass(frozen=True)
class IntegrityCheckResult:
    ok: bool
    checked_slots: int
    failure_kind: Optional[TamperKind] = None
    failing_position: Optional[int] = None
    detail: str = "OK"


class RingBufferTamperError(RuntimeError):
    """Raised by ``snapshot(verify=True)`` when in-memory tampering is detected."""

    def __init__(self, result: IntegrityCheckResult):
        self.result = result
        super().__init__(
            f"Ring buffer tamper detected ({result.failure_kind}): {result.detail}"
        )


@dataclass(frozen=True)
class FrameVerificationResult:
    """Verification evidence required before a frame may enter the ring buffer."""

    hash_chain_ok: bool
    timestamp_ok: bool
    prnu_ok: bool
    content_verified: bool
    verdict: str
    content_score: Optional[float] = None
    prnu_pce: Optional[float] = None
    combined_score: Optional[float] = None
    model_version: Optional[str] = None

    def all_checks_passed(
        self, max_content_score: float = DEFAULT_MAX_CONTENT_SCORE
    ) -> Tuple[bool, Optional[str]]:
        if self.hash_chain_ok is not True:
            return False, "hash_chain_failed"
        if self.timestamp_ok is not True:
            return False, "timestamp_failed"
        if self.prnu_ok is not True:
            return False, "prnu_failed"
        if self.content_verified is not True:
            return False, "content_not_verified"
        if self.verdict != "AUTHENTIC":
            return False, f"verdict_not_authentic:{self.verdict}"
        if self.content_score is None:
            return False, "missing_content_score"
        try:
            score = float(self.content_score)
        except (TypeError, ValueError):
            return False, "invalid_content_score"
        if not math.isfinite(score) or score < 0.0 or score >= max_content_score:
            return False, f"content_score_out_of_bounds:{score}"
        return True, None

    def to_canonical_dict(self) -> Dict[str, Any]:
        return {
            "hash_chain_ok": self.hash_chain_ok,
            "timestamp_ok": self.timestamp_ok,
            "prnu_ok": self.prnu_ok,
            "content_verified": self.content_verified,
            "verdict": self.verdict,
            "content_score": (
                round(float(self.content_score), 8)
                if self.content_score is not None and math.isfinite(float(self.content_score))
                else self.content_score
            ),
            "prnu_pce": (
                round(float(self.prnu_pce), 6)
                if self.prnu_pce is not None and math.isfinite(float(self.prnu_pce))
                else self.prnu_pce
            ),
            "combined_score": (
                round(float(self.combined_score), 8)
                if self.combined_score is not None and math.isfinite(float(self.combined_score))
                else self.combined_score
            ),
            "model_version": self.model_version,
        }


def compute_slot_hash(
    *,
    slot_index: int,
    camera_id: str,
    sequence_number: int,
    timestamp_ms: int,
    frame_sha256: str,
    chain_hash: str,
    verification: FrameVerificationResult,
    prev_slot_hash: str,
) -> str:
    payload = {
        "slot_index": slot_index,
        "camera_id": camera_id,
        "sequence_number": sequence_number,
        "timestamp_ms": timestamp_ms,
        "frame_sha256": frame_sha256,
        "chain_hash": chain_hash,
        "verification": verification.to_canonical_dict(),
        "prev_slot_hash": prev_slot_hash,
    }
    encoded = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


@dataclass(frozen=True)
class VerifiedFrameSlot:
    """Cryptographically linked slot storing one fully verified camera frame."""

    slot_index: int
    camera_id: str
    sequence_number: int
    timestamp_ms: int
    frame_bytes: bytes
    frame_sha256: str
    chain_hash: str
    verification: FrameVerificationResult
    prev_slot_hash: str
    slot_hash: str
    width: Optional[int] = None
    height: Optional[int] = None
    captured_at: float = field(default_factory=time.time)

    @property
    def byte_size(self) -> int:
        return len(self.frame_bytes)


@dataclass(frozen=True)
class PushResult:
    accepted: bool
    reason: Optional[str]
    slot: Optional[VerifiedFrameSlot]
    evicted_count: int = 0


@dataclass(frozen=True)
class RingBufferSnapshot:
    camera_id: str
    slots: Tuple[VerifiedFrameSlot, ...]
    target_n: int
    available: int
    empty: bool
    underfilled: bool
    memory_bytes: int
    max_memory_bytes: int
    tail_anchor_hash: str
    head_slot_hash: str
    integrity_verified: bool
    evicted_total: int
    rejected_total: int


class VerifiedFrameRingBuffer:
    """
    Thread-safe bounded ring buffer with linked SHA-256 slots and memory cap.
    """

    def __init__(
        self,
        camera_id: str,
        *,
        capacity_n: Optional[int] = None,
        max_memory_bytes: Optional[int] = None,
        max_content_score: float = DEFAULT_MAX_CONTENT_SCORE,
    ):
        cap = DEFAULT_RING_BUFFER_CAPACITY if capacity_n is None else int(capacity_n)
        mem_cap = (
            DEFAULT_RING_BUFFER_MAX_BYTES
            if max_memory_bytes is None
            else int(max_memory_bytes)
        )
        score_cap = float(max_content_score)

        if not camera_id or not isinstance(camera_id, str):
            raise ValueError("camera_id must be a non-empty string")
        if cap < 1:
            raise ValueError("capacity_n must be >= 1")
        if mem_cap < 1:
            raise ValueError("max_memory_bytes must be >= 1")
        if not (0.0 < score_cap <= 1.0) or not math.isfinite(score_cap):
            raise ValueError("max_content_score must be in (0.0, 1.0]")

        self.camera_id = camera_id
        self.capacity_n = cap
        self.max_memory_bytes = mem_cap
        self.max_content_score = score_cap

        self._lock = threading.RLock()
        self._slots: Deque[VerifiedFrameSlot] = deque()

        self.genesis_hash: str = hashlib.sha256(
            f"AEGIS_VERIFIED_RING_GENESIS|{camera_id}".encode("utf-8")
        ).hexdigest()
        self.tail_anchor_hash: str = self.genesis_hash
        self.head_slot_hash: str = self.genesis_hash

        self.current_memory_bytes: int = 0
        self._next_slot_index: int = 0
        self.last_sequence_number: Optional[int] = None
        self.last_timestamp_ms: Optional[int] = None

        self.total_admitted: int = 0
        self.total_rejected: int = 0
        self.total_evicted_capacity: int = 0
        self.total_evicted_memory: int = 0

    def __len__(self) -> int:
        with self._lock:
            return len(self._slots)

    def _evict_oldest_locked(self) -> VerifiedFrameSlot:
        old = self._slots.popleft()
        self.current_memory_bytes -= old.byte_size
        self.tail_anchor_hash = old.slot_hash
        return old

    def try_push(
        self,
        *,
        sequence_number: int,
        timestamp_ms: int,
        frame_bytes: bytes,
        chain_hash: str,
        verification: FrameVerificationResult,
        width: Optional[int] = None,
        height: Optional[int] = None,
    ) -> PushResult:
        """
        Attempts to admit a verified frame into the ring buffer.

        Returns ``PushResult(accepted=False, ...)`` without modifying buffer
        state if any admission gate fails.
        """
        with self._lock:
            if not isinstance(frame_bytes, (bytes, bytearray, memoryview)):
                self.total_rejected += 1
                return PushResult(False, "invalid_frame_type", None, 0)

            raw = bytes(frame_bytes)
            frame_len = len(raw)
            if frame_len == 0:
                self.total_rejected += 1
                return PushResult(False, "empty_frame_bytes", None, 0)

            if frame_len > self.max_memory_bytes:
                self.total_rejected += 1
                return PushResult(
                    False,
                    f"frame_exceeds_memory_cap:{frame_len}>{self.max_memory_bytes}",
                    None,
                    0,
                )

            if not isinstance(chain_hash, str) or not chain_hash.strip():
                self.total_rejected += 1
                return PushResult(False, "missing_chain_hash", None, 0)

            if not isinstance(verification, FrameVerificationResult):
                # Guard against dual sys.path aliasing (security.stream_integrity vs stream_integrity)
                required = ("hash_chain_ok", "timestamp_ok", "prnu_ok", "content_verified", "verdict", "all_checks_passed", "to_canonical_dict")
                if all(hasattr(verification, attr) for attr in required):
                    verification = FrameVerificationResult(
                        hash_chain_ok=verification.hash_chain_ok,
                        timestamp_ok=verification.timestamp_ok,
                        prnu_ok=verification.prnu_ok,
                        content_verified=verification.content_verified,
                        verdict=verification.verdict,
                        content_score=getattr(verification, "content_score", None),
                        prnu_pce=getattr(verification, "prnu_pce", None),
                        combined_score=getattr(verification, "combined_score", None),
                        model_version=getattr(verification, "model_version", None),
                    )
                else:
                    self.total_rejected += 1
                    return PushResult(False, "invalid_verification_type", None, 0)

            checks_ok, fail_reason = verification.all_checks_passed(self.max_content_score)
            if not checks_ok:
                self.total_rejected += 1
                return PushResult(False, fail_reason, None, 0)

            seq = int(sequence_number)
            ts = int(timestamp_ms)
            if self.last_sequence_number is not None and seq <= self.last_sequence_number:
                self.total_rejected += 1
                return PushResult(
                    False,
                    f"non_monotonic_sequence:{seq}<={self.last_sequence_number}",
                    None,
                    0,
                )

            if self.last_timestamp_ms is not None and ts < self.last_timestamp_ms:
                self.total_rejected += 1
                return PushResult(
                    False,
                    f"timestamp_regressed:{ts}<{self.last_timestamp_ms}",
                    None,
                    0,
                )

            evicted = 0
            while len(self._slots) >= self.capacity_n:
                self._evict_oldest_locked()
                self.total_evicted_capacity += 1
                evicted += 1

            while self._slots and (self.current_memory_bytes + frame_len > self.max_memory_bytes):
                self._evict_oldest_locked()
                self.total_evicted_memory += 1
                evicted += 1

            frame_sha256 = hashlib.sha256(raw).hexdigest()
            slot_index = self._next_slot_index
            prev_hash = self.head_slot_hash
            slot_hash = compute_slot_hash(
                slot_index=slot_index,
                camera_id=self.camera_id,
                sequence_number=seq,
                timestamp_ms=ts,
                frame_sha256=frame_sha256,
                chain_hash=chain_hash,
                verification=verification,
                prev_slot_hash=prev_hash,
            )

            slot = VerifiedFrameSlot(
                slot_index=slot_index,
                camera_id=self.camera_id,
                sequence_number=seq,
                timestamp_ms=ts,
                frame_bytes=raw,
                frame_sha256=frame_sha256,
                chain_hash=chain_hash,
                verification=verification,
                prev_slot_hash=prev_hash,
                slot_hash=slot_hash,
                width=width,
                height=height,
            )

            self._slots.append(slot)
            self.head_slot_hash = slot_hash
            self.current_memory_bytes += frame_len
            self._next_slot_index += 1
            self.last_sequence_number = seq
            self.last_timestamp_ms = ts
            self.total_admitted += 1

            return PushResult(True, None, slot, evicted)

    def push(
        self,
        *,
        sequence_number: int,
        timestamp_ms: int,
        frame_bytes: bytes,
        chain_hash: str,
        verification: FrameVerificationResult,
        width: Optional[int] = None,
        height: Optional[int] = None,
    ) -> VerifiedFrameSlot:
        """Strict version of ``try_push()`` raising ``AdmissionRejection`` on failure."""
        res = self.try_push(
            sequence_number=sequence_number,
            timestamp_ms=timestamp_ms,
            frame_bytes=frame_bytes,
            chain_hash=chain_hash,
            verification=verification,
            width=width,
            height=height,
        )
        if not res.accepted or res.slot is None:
            raise AdmissionRejection(res.reason or "unknown_rejection")
        return res.slot

    def verify_integrity(self) -> IntegrityCheckResult:
        """
        Recomputes every frame hash, slot link, monotonic index, and verification
        binding across all retained slots.
        """
        with self._lock:
            slots = list(self._slots)
            n = len(slots)
            if n == 0:
                if self.tail_anchor_hash != self.head_slot_hash:
                    return IntegrityCheckResult(
                        ok=False,
                        checked_slots=0,
                        failure_kind=TamperKind.CHAIN_ROOT_MISMATCH,
                        failing_position=None,
                        detail="Empty buffer anchor/head hashes diverged",
                    )
                return IntegrityCheckResult(ok=True, checked_slots=0)

            for pos, slot in enumerate(slots):
                actual_frame_hash = hashlib.sha256(slot.frame_bytes).hexdigest()
                if actual_frame_hash != slot.frame_sha256:
                    return IntegrityCheckResult(
                        ok=False,
                        checked_slots=pos + 1,
                        failure_kind=TamperKind.FRAME_MUTATED,
                        failing_position=pos,
                        detail=(
                            f"Frame byte digest mismatch at pos={pos} "
                            f"(slot_index={slot.slot_index}, seq={slot.sequence_number})"
                        ),
                    )

                expected_prev = (
                    self.tail_anchor_hash if pos == 0 else slots[pos - 1].slot_hash
                )
                if slot.prev_slot_hash != expected_prev:
                    reordered = (
                        (
                            pos > 0
                            and (
                                slot.slot_index <= slots[pos - 1].slot_index
                                or slot.sequence_number <= slots[pos - 1].sequence_number
                            )
                        )
                        or (
                            pos + 1 < n
                            and (
                                slot.slot_index >= slots[pos + 1].slot_index
                                or slot.sequence_number >= slots[pos + 1].sequence_number
                            )
                        )
                    )
                    kind = (
                        TamperKind.SLOT_REORDERED
                        if reordered
                        else TamperKind.HASH_LINK_SKIPPED
                    )
                    return IntegrityCheckResult(
                        ok=False,
                        checked_slots=pos + 1,
                        failure_kind=kind,
                        failing_position=pos,
                        detail=(
                            f"{kind.value} at pos={pos} "
                            f"(slot_index={slot.slot_index}, seq={slot.sequence_number})"
                        ),
                    )

                if pos > 0:
                    prev_slot = slots[pos - 1]
                    if (
                        slot.slot_index <= prev_slot.slot_index
                        or slot.sequence_number <= prev_slot.sequence_number
                    ):
                        return IntegrityCheckResult(
                            ok=False,
                            checked_slots=pos + 1,
                            failure_kind=TamperKind.SLOT_REORDERED,
                            failing_position=pos,
                            detail=(
                                f"Out-of-order slot at pos={pos}: "
                                f"slot_index {slot.slot_index} <= {prev_slot.slot_index}"
                            ),
                        )
                    if slot.slot_index != prev_slot.slot_index + 1:
                        return IntegrityCheckResult(
                            ok=False,
                            checked_slots=pos + 1,
                            failure_kind=TamperKind.HASH_LINK_SKIPPED,
                            failing_position=pos,
                            detail=(
                                f"Skipped slot_index between {prev_slot.slot_index} "
                                f"and {slot.slot_index} at pos={pos}"
                            ),
                        )

                expected_slot_hash = compute_slot_hash(
                    slot_index=slot.slot_index,
                    camera_id=slot.camera_id,
                    sequence_number=slot.sequence_number,
                    timestamp_ms=slot.timestamp_ms,
                    frame_sha256=slot.frame_sha256,
                    chain_hash=slot.chain_hash,
                    verification=slot.verification,
                    prev_slot_hash=slot.prev_slot_hash,
                )
                if expected_slot_hash != slot.slot_hash:
                    return IntegrityCheckResult(
                        ok=False,
                        checked_slots=pos + 1,
                        failure_kind=TamperKind.METADATA_TAMPERED,
                        failing_position=pos,
                        detail=(
                            f"Slot metadata hash mismatch at pos={pos} "
                            f"(slot_index={slot.slot_index})"
                        ),
                    )

                checks_ok, reason = slot.verification.all_checks_passed(
                    self.max_content_score
                )
                if not checks_ok:
                    return IntegrityCheckResult(
                        ok=False,
                        checked_slots=pos + 1,
                        failure_kind=TamperKind.METADATA_TAMPERED,
                        failing_position=pos,
                        detail=(
                            f"Unverified slot state inside buffer at pos={pos}: {reason}"
                        ),
                    )

            if slots[-1].slot_hash != self.head_slot_hash:
                return IntegrityCheckResult(
                    ok=False,
                    checked_slots=n,
                    failure_kind=TamperKind.CHAIN_ROOT_MISMATCH,
                    failing_position=n - 1,
                    detail="Tail slot_hash does not match head_slot_hash",
                )

            return IntegrityCheckResult(ok=True, checked_slots=n)

    def snapshot(self, *, verify: bool = True) -> RingBufferSnapshot:
        """
        Returns an immutable ``RingBufferSnapshot``.

        Underfill behavior:
        - ``0`` frames -> ``empty=True, underfilled=True, available=0, slots=()``
        - ``k < N`` frames -> ``empty=False, underfilled=True, available=k``
        """
        with self._lock:
            verified_ok = False
            if verify:
                chk = self.verify_integrity()
                if not chk.ok:
                    raise RingBufferTamperError(chk)
                verified_ok = True

            slots_tuple = tuple(self._slots)
            available = len(slots_tuple)
            return RingBufferSnapshot(
                camera_id=self.camera_id,
                slots=slots_tuple,
                target_n=self.capacity_n,
                available=available,
                empty=(available == 0),
                underfilled=(available < self.capacity_n),
                memory_bytes=self.current_memory_bytes,
                max_memory_bytes=self.max_memory_bytes,
                tail_anchor_hash=self.tail_anchor_hash,
                head_slot_hash=self.head_slot_hash,
                integrity_verified=verified_ok,
                evicted_total=self.total_evicted_capacity + self.total_evicted_memory,
                rejected_total=self.total_rejected,
            )

    def latest(self) -> Optional[VerifiedFrameSlot]:
        with self._lock:
            return self._slots[-1] if self._slots else None

    def get_stats(self) -> Dict[str, Any]:
        with self._lock:
            available = len(self._slots)
            return {
                "camera_id": self.camera_id,
                "capacity_n": self.capacity_n,
                "available": available,
                "empty": available == 0,
                "underfilled": available < self.capacity_n,
                "memory_bytes": self.current_memory_bytes,
                "max_memory_bytes": self.max_memory_bytes,
                "total_admitted": self.total_admitted,
                "total_rejected": self.total_rejected,
                "total_evicted_capacity": self.total_evicted_capacity,
                "total_evicted_memory": self.total_evicted_memory,
                "head_slot_hash": self.head_slot_hash,
                "tail_anchor_hash": self.tail_anchor_hash,
            }
