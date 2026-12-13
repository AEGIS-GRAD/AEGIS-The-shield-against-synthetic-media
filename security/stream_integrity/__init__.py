"""AEGIS stream integrity validators and tamper-evident ring buffer."""

from .stream_validator import (
    DUPLICATE,
    GAP,
    OUT_OF_ORDER,
    TIMESTAMP_JUMP,
    TIMESTAMP_REGRESSION,
    Anomaly,
    StreamValidator,
)
from .verified_ring_buffer import (
    DEFAULT_MAX_CONTENT_SCORE,
    DEFAULT_RING_BUFFER_CAPACITY,
    DEFAULT_RING_BUFFER_MAX_BYTES,
    AdmissionRejection,
    FrameVerificationResult,
    IntegrityCheckResult,
    PushResult,
    RingBufferSnapshot,
    RingBufferTamperError,
    TamperKind,
    VerifiedFrameRingBuffer,
    VerifiedFrameSlot,
    compute_slot_hash,
)

__all__ = [
    "AdmissionRejection",
    "Anomaly",
    "DEFAULT_MAX_CONTENT_SCORE",
    "DEFAULT_RING_BUFFER_CAPACITY",
    "DEFAULT_RING_BUFFER_MAX_BYTES",
    "DUPLICATE",
    "FrameVerificationResult",
    "GAP",
    "IntegrityCheckResult",
    "OUT_OF_ORDER",
    "PushResult",
    "RingBufferSnapshot",
    "RingBufferTamperError",
    "StreamValidator",
    "TIMESTAMP_JUMP",
    "TIMESTAMP_REGRESSION",
    "TamperKind",
    "VerifiedFrameRingBuffer",
    "VerifiedFrameSlot",
    "compute_slot_hash",
]
