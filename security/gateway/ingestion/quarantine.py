"""
AEGIS Attack-Triggered Stream Quarantine & N-Frame Loop
========================================================

Fail-closed quarantine state machine (``NORMAL -> QUARANTINED -> RELEASED``) and
verified-frame ring buffer for live surveillance camera streams.

Security Invariants
-------------------
1. **Zero post-trigger frame leakage:** Once an attack is confirmed
   (``PRNU_SPLICE``, ``HASH_CHAIN_BREAK``, ``REPLAY``, or ``DEEPFAKE_BREACH``),
   the attacker-facing live view is cut instantaneously and replaced by a
   continuous loop of the last ``N`` verified authentic frames frozen in
   ``_loop_snapshot`` prior to the trigger. Post-trigger malicious or live
   frames are NEVER pushed into ``ring_buffer`` and NEVER returned by
   ``next_public_frame()``.
2. **Dual-plane visibility:** ``AttackerFacingFrame.to_public_dict()`` strictly
   omits quarantine state, trigger type, threat classification, vault IDs, and
   SOC flags. ``get_soc_state()`` exposes the full incident state exclusively
   to SOC-authenticated telemetry surfaces.
3. **Forensic sealing & alerting:** Every trigger atomically seals the offending
   frame bytes plus pre-trigger context frames into ``EvidenceVault`` and
   routes a ``P1_CRITICAL`` alert via ``AlertRouter``.
4. **Explicit release rules:** Quarantine only exits to ``RELEASED`` via manual
   SOC clearance (``release_manual``) or—when enabled—after ``release_clean_frames``
   consecutive clean frames, resetting the counter to ``0`` on any anomaly.
5. **Single loop consumer (Month 4 Task 1):** only ``next_public_frame()`` (the
   attacker-facing ``/live/frame`` endpoint) advances the loop cursor, the
   display sequence and the display clock. Ingestion-side calls
   (``record_*``, ``trigger_quarantine``) only peek, so the public plane sees a
   gap-free ``display_seq`` whether or not the camera keeps sending frames.
6. **Consistent re-timestamping:** every public frame, live or looped, is stamped
   from one gateway display clock that never goes backwards, never repeats and
   never mixes in camera timestamps, so a switch into the loop does not show up
   as a jump between camera time and gateway time.
7. **Reconnects never release:** a camera session that starts while the camera
   is quarantined (bridge reconnect, RTSP source restart, attacker reconnect)
   pins the quarantine until a SOC operator releases it. Clean frames from a
   fresh session cannot auto-release it.
8. **Real-time SOC events:** every trigger, re-trigger, reconnect hold and
   release is published to registered listeners (the SSE hub) as a lifecycle
   event that carries the loop status.
"""

from __future__ import annotations

from collections import deque
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from enum import Enum
import hashlib
import logging
import os
import threading
import time
from typing import Any, Callable, Deque, Dict, List, Optional, Tuple

try:
    from security.stream_integrity.verified_ring_buffer import (
        DEFAULT_RING_BUFFER_MAX_BYTES,
        FrameVerificationResult,
        RingBufferTamperError,
        VerifiedFrameRingBuffer,
        VerifiedFrameSlot,
    )
except ImportError:
    from stream_integrity.verified_ring_buffer import (
        DEFAULT_RING_BUFFER_MAX_BYTES,
        FrameVerificationResult,
        RingBufferTamperError,
        VerifiedFrameRingBuffer,
        VerifiedFrameSlot,
    )

logger = logging.getLogger("aegis.ingestion.quarantine")

DEFAULT_LOOP_FRAMES = int(os.environ.get("AEGIS_QUARANTINE_LOOP_FRAMES", "30"))
DEFAULT_RELEASE_CLEAN_FRAMES = int(os.environ.get("AEGIS_QUARANTINE_RELEASE_CLEAN_FRAMES", "30"))
DEFAULT_AUTO_RELEASE = os.environ.get("AEGIS_QUARANTINE_AUTO_RELEASE", "1").strip().lower() in {
    "1",
    "true",
    "yes",
}

STANDBY_SAFE_FRAME_BYTES = b"AEGIS_STANDBY_SAFE_FRAME_NO_VERIFIED_HISTORY"


class QuarantineState(str, Enum):
    NORMAL = "NORMAL"
    QUARANTINED = "QUARANTINED"
    RELEASED = "RELEASED"


class AttackTrigger(str, Enum):
    PRNU_SPLICE = "PRNU_SPLICE"
    HASH_CHAIN_BREAK = "HASH_CHAIN_BREAK"
    REPLAY = "REPLAY"
    DEEPFAKE_BREACH = "DEEPFAKE_BREACH"


class QuarantineEvent(str, Enum):
    """Lifecycle events published to the SOC plane (SSE) in real time."""

    ENTERED = "QUARANTINE_ENTERED"
    RETRIGGERED = "QUARANTINE_RETRIGGERED"
    RECONNECT_HOLD = "QUARANTINE_RECONNECT_HOLD"
    RELEASED = "QUARANTINE_RELEASED"


QuarantineListener = Callable[[Dict[str, Any]], None]


TRIGGER_TO_THREAT_CLASSIFICATION: Dict[AttackTrigger, str] = {
    AttackTrigger.PRNU_SPLICE: "PRNU_SENSOR_MISMATCH",
    AttackTrigger.HASH_CHAIN_BREAK: "CRYPTOGRAPHIC_HASH_MISMATCH",
    AttackTrigger.REPLAY: "STREAM_REPLAY_ATTACK",
    AttackTrigger.DEEPFAKE_BREACH: "NEURAL_FACIAL_SYNTHESIS",
}


def _utc_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


@dataclass(frozen=True)
class BufferedFrame:
    """Single pre-verified authentic camera frame held in the ring buffer."""

    sequence_number: int
    timestamp_ms: int
    frame_bytes: bytes
    frame_sha256: str
    width: Optional[int] = None
    height: Optional[int] = None
    captured_at: float = field(default_factory=time.time)


@dataclass
class AttackerFacingFrame:
    """
    Sanitized frame projection exposed to the live camera viewer / attacker plane.

    NEVER includes quarantine flags, triggers, verdicts, or incident IDs.
    """

    camera_id: str
    frame_bytes: bytes
    width: Optional[int]
    height: Optional[int]
    display_seq: int
    display_timestamp_ms: int

    def to_public_dict(self) -> Dict[str, Any]:
        return {
            "camera_id": self.camera_id,
            "frame_data": self.frame_bytes.hex(),
            "width": self.width,
            "height": self.height,
            "display_seq": self.display_seq,
            "display_timestamp_ms": self.display_timestamp_ms,
        }


@dataclass
class StateTransition:
    """Auditable transition record for SOC telemetry and forensic logs."""

    from_state: str
    to_state: str
    timestamp_utc: str
    reason: str
    trigger_type: Optional[str] = None
    actor: str = "system"
    sequence_number: Optional[int] = None
    vault_incident_id: Optional[str] = None
    alert_id: Optional[str] = None

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


class AuthenticFrameRingBuffer:
    """
    Bounded circular buffer retaining the last N verified authentic frames,
    backed by the cryptographically linked ``VerifiedFrameRingBuffer``.
    """

    def __init__(
        self,
        max_frames: int = DEFAULT_LOOP_FRAMES,
        *,
        camera_id: str = "camera-000",
        max_memory_bytes: int = DEFAULT_RING_BUFFER_MAX_BYTES,
    ):
        if max_frames < 1:
            raise ValueError("max_frames must be >= 1")
        self.max_frames = int(max_frames)
        self.verified = VerifiedFrameRingBuffer(
            camera_id=camera_id,
            capacity_n=self.max_frames,
            max_memory_bytes=max_memory_bytes,
        )

    @staticmethod
    def _to_buffered_frame(slot: VerifiedFrameSlot) -> BufferedFrame:
        return BufferedFrame(
            sequence_number=slot.sequence_number,
            timestamp_ms=slot.timestamp_ms,
            frame_bytes=slot.frame_bytes,
            frame_sha256=slot.frame_sha256,
            width=slot.width,
            height=slot.height,
            captured_at=slot.captured_at,
        )

    def push(
        self,
        frame: BufferedFrame,
        *,
        chain_hash: Optional[str] = None,
        verification: Optional[FrameVerificationResult] = None,
    ) -> bool:
        vr = verification or FrameVerificationResult(
            hash_chain_ok=True,
            timestamp_ok=True,
            prnu_ok=True,
            content_verified=True,
            verdict="AUTHENTIC",
            content_score=0.0,
        )
        res = self.verified.try_push(
            sequence_number=frame.sequence_number,
            timestamp_ms=frame.timestamp_ms,
            frame_bytes=frame.frame_bytes,
            chain_hash=chain_hash or frame.frame_sha256,
            verification=vr,
            width=frame.width,
            height=frame.height,
        )
        return res.accepted

    def snapshot(self) -> Tuple[BufferedFrame, ...]:
        """Returns a tamper-checked immutable snapshot tuple unaffected by future pushes."""
        snap = self.verified.snapshot(verify=True)
        return tuple(self._to_buffered_frame(s) for s in snap.slots)

    def latest(self) -> Optional[BufferedFrame]:
        slot = self.verified.latest()
        return self._to_buffered_frame(slot) if slot is not None else None

    def __len__(self) -> int:
        return len(self.verified)


class StreamQuarantineController:
    """
    Per-camera fail-closed quarantine state machine (NORMAL -> QUARANTINED -> RELEASED).
    """

    def __init__(
        self,
        camera_id: str,
        *,
        n_frames: int = DEFAULT_LOOP_FRAMES,
        release_clean_frames: int = DEFAULT_RELEASE_CLEAN_FRAMES,
        allow_auto_release: bool = DEFAULT_AUTO_RELEASE,
        max_memory_bytes: int = DEFAULT_RING_BUFFER_MAX_BYTES,
        evidence_vault: Optional[Any] = None,
        alert_router: Optional[Any] = None,
    ):
        if n_frames < 1:
            raise ValueError("n_frames must be >= 1")
        if release_clean_frames < 1:
            raise ValueError("release_clean_frames must be >= 1")

        self.camera_id = camera_id
        self.n_frames = int(n_frames)
        self.release_clean_frames = int(release_clean_frames)
        self.allow_auto_release = bool(allow_auto_release)
        self.evidence_vault = evidence_vault
        self.alert_router = alert_router

        self._lock = threading.RLock()
        self.state: QuarantineState = QuarantineState.NORMAL
        self.ring_buffer = AuthenticFrameRingBuffer(
            max_frames=self.n_frames,
            camera_id=camera_id,
            max_memory_bytes=max_memory_bytes,
        )
        self.verified_ring_buffer = self.ring_buffer.verified
        # Separate bounded fallback strictly for rPPG warmup (UNCERTAIN) display frames
        # before any full AUTHENTIC frame exists; never enters verified_ring_buffer.
        self._warmup_fallback: Deque[BufferedFrame] = deque(maxlen=self.n_frames)

        self._loop_snapshot: Tuple[BufferedFrame, ...] = ()
        self._loop_cursor: int = 0
        self._display_seq: int = 0

        self.trigger_type: Optional[AttackTrigger] = None
        self.trigger_seq: Optional[int] = None
        self.triggered_at_utc: Optional[str] = None
        self.consecutive_clean_frames: int = 0

        self.vault_incident_ids: List[str] = []
        self.alert_ids: List[str] = []
        self.transitions: List[StateTransition] = []

        # Public display clock (gateway time only, strictly increasing).
        self._last_display_ts_ms: int = 0
        self._frames_served_in_loop: int = 0
        self._last_dims: Tuple[Optional[int], Optional[int]] = (None, None)

        # Session tracking: a session that starts while quarantined pins the
        # quarantine until manual SOC release (reconnects never release).
        self._active_sessions: Dict[str, float] = {}
        self.release_requires_soc: bool = False
        self.reconnects_during_quarantine: int = 0

        self._listeners: List[QuarantineListener] = []

    # ------------------------------------------------------------------ events
    def add_listener(self, listener: QuarantineListener) -> None:
        with self._lock:
            if listener not in self._listeners:
                self._listeners.append(listener)

    def _emit(self, event: Optional[Dict[str, Any]]) -> None:
        """Delivers a lifecycle event to listeners. Never called while holding the lock."""
        if not event:
            return
        with self._lock:
            listeners = list(self._listeners)
        for listener in listeners:
            try:
                listener(dict(event))
            except Exception as exc:  # a broken listener must never affect quarantine
                logger.warning("Quarantine listener failed for %s: %s", self.camera_id, exc)

    def _loop_status_locked(self) -> Dict[str, Any]:
        quarantined = self.state == QuarantineState.QUARANTINED
        return {
            "state": self.state.value,
            "looping": quarantined,
            "loop_buffer_size": len(self._loop_snapshot) if quarantined else 0,
            "loop_cursor": self._loop_cursor if quarantined else 0,
            "standby_frame": bool(
                quarantined
                and self._loop_snapshot
                and self._loop_snapshot[0].frame_bytes == STANDBY_SAFE_FRAME_BYTES
            ),
            "frames_served_in_loop": self._frames_served_in_loop,
            "display_seq": self._display_seq,
            "consecutive_clean_frames": self.consecutive_clean_frames,
            "release_clean_frames": self.release_clean_frames,
            "auto_release_armed": bool(
                quarantined and self.allow_auto_release and not self.release_requires_soc
            ),
            "release_requires_soc": self.release_requires_soc,
            "active_sessions": len(self._active_sessions),
        }

    def get_loop_status(self) -> Dict[str, Any]:
        """SOC-plane loop status (never exposed on the attacker-facing endpoint)."""
        with self._lock:
            return self._loop_status_locked()

    def _lifecycle_event_locked(self, kind: QuarantineEvent, **fields: Any) -> Dict[str, Any]:
        event = {
            "event": kind.value,
            "timestamp": time.time(),
            "timestamp_utc": _utc_iso(),
            "camera_id": self.camera_id,
            "soc_only": True,
            "quarantine_state": self.state.value,
            "quarantined": self.state == QuarantineState.QUARANTINED,
            "trigger_type": self.trigger_type.value if self.trigger_type else None,
            "trigger_seq": self.trigger_seq,
            "loop": self._loop_status_locked(),
        }
        event.update(fields)
        return event

    # ---------------------------------------------------------------- sessions
    def begin_session(self, session_id: str) -> Dict[str, Any]:
        """Registers a new camera session (connection) for this camera.

        If the camera is already quarantined, this is a reconnect or restart
        during an incident: the clean-frame counter is reset and auto-release
        is disabled until a SOC operator clears the camera.
        """
        event = None
        with self._lock:
            self._active_sessions[str(session_id)] = time.time()
            pinned = False
            if self.state == QuarantineState.QUARANTINED:
                pinned = True
                self.reconnects_during_quarantine += 1
                self.consecutive_clean_frames = 0
                self.release_requires_soc = True
                reason = (
                    "Camera session started while quarantined (reconnect or restart); "
                    "auto-release disabled until SOC clearance"
                )
                self.transitions.append(
                    StateTransition(
                        from_state=QuarantineState.QUARANTINED.value,
                        to_state=QuarantineState.QUARANTINED.value,
                        timestamp_utc=_utc_iso(),
                        reason=reason,
                        trigger_type=self.trigger_type.value if self.trigger_type else None,
                        actor="session_reconnect",
                        sequence_number=self.trigger_seq,
                    )
                )
                event = self._lifecycle_event_locked(
                    QuarantineEvent.RECONNECT_HOLD,
                    from_state=QuarantineState.QUARANTINED.value,
                    reason=reason,
                    actor="session_reconnect",
                    reconnects_during_quarantine=self.reconnects_during_quarantine,
                )
            result = {"quarantined": pinned, "release_requires_soc": self.release_requires_soc}
        self._emit(event)
        return result

    def end_session(self, session_id: str) -> None:
        with self._lock:
            self._active_sessions.pop(str(session_id), None)

    # ------------------------------------------------------------ public plane
    def _next_display_ts_locked(self) -> int:
        now_ms = int(time.time() * 1000)
        if now_ms <= self._last_display_ts_ms:
            now_ms = self._last_display_ts_ms + 1
        self._last_display_ts_ms = now_ms
        return now_ms

    def _standby_frame_locked(self, timestamp_ms: Optional[int] = None) -> BufferedFrame:
        width, height = self._last_dims
        return BufferedFrame(
            sequence_number=0,
            timestamp_ms=int(timestamp_ms if timestamp_ms is not None else time.time() * 1000),
            frame_bytes=STANDBY_SAFE_FRAME_BYTES,
            frame_sha256=hashlib.sha256(STANDBY_SAFE_FRAME_BYTES).hexdigest(),
            width=width,
            height=height,
        )

    def _peek_frame_locked(self, frame: BufferedFrame) -> AttackerFacingFrame:
        """Projection for ingestion-side callers: no cursor, sequence or clock movement."""
        return AttackerFacingFrame(
            camera_id=self.camera_id,
            frame_bytes=frame.frame_bytes,
            width=frame.width,
            height=frame.height,
            display_seq=self._display_seq,
            display_timestamp_ms=self._last_display_ts_ms,
        )

    def _peek_loop_frame_locked(self) -> AttackerFacingFrame:
        if not self._loop_snapshot:
            self._loop_snapshot = (self._standby_frame_locked(),)
        frame = self._loop_snapshot[self._loop_cursor % len(self._loop_snapshot)]
        return self._peek_frame_locked(frame)

    @property
    def is_quarantined(self) -> bool:
        with self._lock:
            return self.state == QuarantineState.QUARANTINED

    def _next_loop_frame_locked(self) -> AttackerFacingFrame:
        """Consumes the next loop frame. Only ``next_public_frame`` may call this."""
        if not self._loop_snapshot:
            self._loop_snapshot = (self._standby_frame_locked(),)
        frame = self._loop_snapshot[self._loop_cursor % len(self._loop_snapshot)]
        self._loop_cursor = (self._loop_cursor + 1) % len(self._loop_snapshot)
        self._display_seq += 1
        self._frames_served_in_loop += 1
        return AttackerFacingFrame(
            camera_id=self.camera_id,
            frame_bytes=frame.frame_bytes,
            width=frame.width,
            height=frame.height,
            display_seq=self._display_seq,
            display_timestamp_ms=self._next_display_ts_locked(),
        )

    def record_warmup_frame(
        self,
        sequence_number: int,
        timestamp_ms: int,
        frame_bytes: bytes,
        *,
        width: Optional[int] = None,
        height: Optional[int] = None,
    ) -> AttackerFacingFrame:
        """
        Records an integrity-verified AI-warmup display frame (UNCERTAIN) when no
        post-warmup AUTHENTIC frame exists yet. Does NOT enter ``verified_ring_buffer``.
        """
        with self._lock:
            if self.state == QuarantineState.QUARANTINED:
                return self._peek_loop_frame_locked()

            raw = bytes(frame_bytes)
            buf_frame = BufferedFrame(
                sequence_number=int(sequence_number),
                timestamp_ms=int(timestamp_ms),
                frame_bytes=raw,
                frame_sha256=hashlib.sha256(raw).hexdigest(),
                width=width,
                height=height,
            )
            self._warmup_fallback.append(buf_frame)
            if width is not None and height is not None:
                self._last_dims = (width, height)
            return self._peek_frame_locked(buf_frame)

    def record_authentic_frame(
        self,
        sequence_number: int,
        timestamp_ms: int,
        frame_bytes: bytes,
        *,
        width: Optional[int] = None,
        height: Optional[int] = None,
        chain_hash: Optional[str] = None,
        verification: Optional[FrameVerificationResult] = None,
    ) -> AttackerFacingFrame:
        """
        Records a frame that passed ALL integrity and AI checks.

        While ``QUARANTINED``, incoming frames are NEVER appended to the loop
        snapshot and NEVER leaked to the attacker-facing output; the frozen
        loop continues playing until release criteria are met.
        """
        release_event = None
        with self._lock:
            if self.state == QuarantineState.QUARANTINED:
                if verification is None or verification.all_checks_passed()[0]:
                    self.consecutive_clean_frames += 1
                loop_frame = self._peek_loop_frame_locked()
                if (
                    self.allow_auto_release
                    and not self.release_requires_soc
                    and self.consecutive_clean_frames >= self.release_clean_frames
                ):
                    prev_state = self.state.value
                    reason = f"Auto-released after {self.release_clean_frames} consecutive clean frames"
                    self.state = QuarantineState.RELEASED
                    self.consecutive_clean_frames = 0
                    self._loop_snapshot = ()
                    self._loop_cursor = 0
                    self.transitions.append(
                        StateTransition(
                            from_state=prev_state,
                            to_state=self.state.value,
                            timestamp_utc=_utc_iso(),
                            reason=reason,
                            trigger_type=self.trigger_type.value if self.trigger_type else None,
                            actor="auto_clean_frames",
                            sequence_number=sequence_number,
                        )
                    )
                    release_event = self._lifecycle_event_locked(
                        QuarantineEvent.RELEASED,
                        from_state=prev_state,
                        reason=reason,
                        actor="auto_clean_frames",
                        sequence_number=int(sequence_number),
                    )
            else:
                loop_frame = None
        if loop_frame is not None:
            self._emit(release_event)
            return loop_frame

        with self._lock:
            if self.state == QuarantineState.QUARANTINED:
                # Re-quarantined between the two lock sections: never record this frame.
                return self._peek_loop_frame_locked()

            raw = bytes(frame_bytes)
            frame_sha = hashlib.sha256(raw).hexdigest()
            buf_frame = BufferedFrame(
                sequence_number=int(sequence_number),
                timestamp_ms=int(timestamp_ms),
                frame_bytes=raw,
                frame_sha256=frame_sha,
                width=width,
                height=height,
            )
            self.ring_buffer.push(
                buf_frame,
                chain_hash=chain_hash or frame_sha,
                verification=verification,
            )
            if width is not None and height is not None:
                self._last_dims = (width, height)
            return self._peek_frame_locked(buf_frame)

    def trigger_quarantine(
        self,
        trigger: AttackTrigger | str,
        sequence_number: int,
        timestamp_ms: int,
        malicious_frame_bytes: bytes,
        *,
        telemetry: Optional[Dict[str, Any]] = None,
        detail: str = "",
        width: Optional[int] = None,
        height: Optional[int] = None,
        client_ip: str = "127.0.0.1",
        forensic_hash: str = "",
        existing_incident_id: Optional[str] = None,
        existing_alert_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        """
        Confirms an attack, freezes the last N verified authentic frames into
        a continuous loop, seals malicious evidence into the vault, and raises
        a P1_CRITICAL SOC alert.
        """
        trig = trigger if isinstance(trigger, AttackTrigger) else AttackTrigger(str(trigger))
        threat_cls = TRIGGER_TO_THREAT_CLASSIFICATION[trig]
        frame_sha = forensic_hash or hashlib.sha256(malicious_frame_bytes).hexdigest()

        with self._lock:
            already_quarantined = self.state == QuarantineState.QUARANTINED
            prev_state = self.state.value
            if not already_quarantined:
                snap: Tuple[BufferedFrame, ...] = ()
                tampered = False
                try:
                    snap = self.ring_buffer.snapshot()
                except RingBufferTamperError as exc:
                    tampered = True
                    logger.critical(
                        "Verified ring buffer tamper detected during quarantine for %s: %s",
                        self.camera_id,
                        exc,
                    )
                if snap:
                    self._loop_snapshot = snap
                elif not tampered and self._warmup_fallback:
                    self._loop_snapshot = tuple(self._warmup_fallback)
                else:
                    if width is not None and height is not None and self._last_dims == (None, None):
                        self._last_dims = (width, height)
                    self._loop_snapshot = (self._standby_frame_locked(int(timestamp_ms)),)
                self._loop_cursor = 0
                self._frames_served_in_loop = 0
                self.state = QuarantineState.QUARANTINED
                self.triggered_at_utc = _utc_iso()
                self.trigger_type = trig
                self.trigger_seq = int(sequence_number)

            self.consecutive_clean_frames = 0
            context_frames = [
                f.frame_bytes for f in self._loop_snapshot[-3:]
                if f.frame_bytes != STANDBY_SAFE_FRAME_BYTES
            ]
            loop_hashes = [f.frame_sha256 for f in self._loop_snapshot]
            loop_size = len(self._loop_snapshot)
            attacker_frame = self._peek_loop_frame_locked()

        # Perform forensic sealing and alert routing outside lock (avoid holding lock over I/O)
        narrative = detail or f"Stream quarantine triggered ({trig.value}) at sequence #{sequence_number}."
        vault_telemetry = dict(telemetry or {})
        vault_telemetry.update(
            {
                "quarantine_state": QuarantineState.QUARANTINED.value,
                "trigger_type": trig.value,
                "loop_buffer_size": loop_size,
                "loop_frame_hashes": loop_hashes[:10],
                "malicious_frame_sha256": frame_sha,
            }
        )

        incident_id: Optional[str] = existing_incident_id
        if incident_id is None and self.evidence_vault is not None:
            try:
                inc = self.evidence_vault.store_incident(
                    camera_id=self.camera_id,
                    threat_type=trig.value,
                    sequence_number=int(sequence_number),
                    timestamp_ms=int(timestamp_ms),
                    primary_frame_bytes=malicious_frame_bytes,
                    telemetry=vault_telemetry,
                    reasoning_narrative=narrative,
                    severity="CRITICAL",
                    context_frames_bytes=context_frames or None,
                    width=width,
                    height=height,
                )
                incident_id = inc.incident_id
            except Exception as exc:
                logger.warning("Quarantine vault store_incident failed for %s: %s", self.camera_id, exc)

        alert_id: Optional[str] = existing_alert_id
        if alert_id is None and existing_incident_id is None and self.alert_router is not None:
            try:
                is_deepfake = trig == AttackTrigger.DEEPFAKE_BREACH
                routed = self.alert_router.build_and_route_alert(
                    verdict="SYNTHETIC" if is_deepfake else "INTEGRITY_UNKNOWN",
                    combined_score=1.0,
                    integrity_ok=is_deepfake,
                    camera_metadata={"camera_id": self.camera_id, "ip_address": client_ip},
                    evidence_bundle={
                        "forensic_hash": frame_sha,
                        "frame_sequence_range": [int(sequence_number), int(sequence_number)],
                        "broken_at_sequence": int(sequence_number),
                        "pce_score": vault_telemetry.get("prnu_pce"),
                        "pce_threshold": vault_telemetry.get("prnu_threshold"),
                        "technical_detail": narrative,
                        "vault_incident_id": incident_id,
                    },
                    threat_classification=threat_cls,
                )
                if isinstance(routed, dict):
                    inner_alert = routed.get("alert")
                    alert_id = routed.get("alert_id") or getattr(inner_alert, "alert_id", None)
                else:
                    alert_id = getattr(routed, "alert_id", None)
            except Exception as exc:
                logger.warning("Quarantine alert routing failed for %s: %s", self.camera_id, exc)

        with self._lock:
            if incident_id and incident_id != "handled":
                self.vault_incident_ids.append(incident_id)
            if alert_id:
                self.alert_ids.append(alert_id)
            lifecycle_event = self._lifecycle_event_locked(
                QuarantineEvent.RETRIGGERED if already_quarantined else QuarantineEvent.ENTERED,
                from_state=prev_state,
                attack_trigger=trig.value,
                threat_classification=threat_cls,
                sequence_number=int(sequence_number),
                incident_id=incident_id if incident_id != "handled" else None,
                alert_id=alert_id,
                malicious_frame_sha256=frame_sha,
                detail=narrative,
            )
            if not already_quarantined:
                self.transitions.append(
                    StateTransition(
                        from_state=prev_state,
                        to_state=QuarantineState.QUARANTINED.value,
                        timestamp_utc=_utc_iso(),
                        reason=narrative,
                        trigger_type=trig.value,
                        actor="quarantine_trigger",
                        sequence_number=int(sequence_number),
                        vault_incident_id=incident_id,
                        alert_id=alert_id,
                    )
                )

        self._emit(lifecycle_event)
        return {
            "state": QuarantineState.QUARANTINED.value,
            "is_quarantined": True,
            "trigger_type": trig.value,
            "threat_classification": threat_cls,
            "incident_id": incident_id,
            "alert_id": alert_id,
            "loop_buffer_size": loop_size,
            "attacker_frame": attacker_frame,
        }

    def next_public_frame(self) -> Optional[AttackerFacingFrame]:
        """
        Returns the next frame visible to the attacker-facing live view.
        While ``QUARANTINED``, strictly loops only over ``_loop_snapshot``.
        """
        with self._lock:
            if self.state == QuarantineState.QUARANTINED:
                return self._next_loop_frame_locked()
            latest = self.ring_buffer.latest()
            if latest is None and self._warmup_fallback:
                latest = self._warmup_fallback[-1]
            if latest is None:
                return None
            self._display_seq += 1
            return AttackerFacingFrame(
                camera_id=self.camera_id,
                frame_bytes=latest.frame_bytes,
                width=latest.width,
                height=latest.height,
                display_seq=self._display_seq,
                display_timestamp_ms=self._next_display_ts_locked(),
            )

    def release_manual(self, operator_id: str, reason: str = "Manual SOC clearance") -> StateTransition:
        """Explicit manual SOC release from QUARANTINED -> RELEASED."""
        with self._lock:
            if self.state != QuarantineState.QUARANTINED:
                raise ValueError(
                    f"Camera '{self.camera_id}' cannot be manually released from state '{self.state.value}'"
                )
            prev_state = self.state.value
            self.state = QuarantineState.RELEASED
            self._loop_snapshot = ()
            self._loop_cursor = 0
            self.consecutive_clean_frames = 0
            self.release_requires_soc = False
            tr = StateTransition(
                from_state=prev_state,
                to_state=self.state.value,
                timestamp_utc=_utc_iso(),
                reason=reason,
                trigger_type=self.trigger_type.value if self.trigger_type else None,
                actor=operator_id or "soc_operator",
                sequence_number=self.trigger_seq,
            )
            self.transitions.append(tr)
            release_event = self._lifecycle_event_locked(
                QuarantineEvent.RELEASED,
                from_state=prev_state,
                reason=reason,
                actor=operator_id or "soc_operator",
            )
        self._emit(release_event)
        return tr

    def get_soc_state(self) -> Dict[str, Any]:
        """SOC-only diagnostic view of the camera's quarantine state machine."""
        with self._lock:
            return {
                "camera_id": self.camera_id,
                "soc_only": True,
                "state": self.state.value,
                "is_quarantined": self.state == QuarantineState.QUARANTINED,
                "trigger_type": self.trigger_type.value if self.trigger_type else None,
                "trigger_seq": self.trigger_seq,
                "triggered_at_utc": self.triggered_at_utc,
                "loop_buffer_size": len(self._loop_snapshot),
                "loop_frame_hashes": [f.frame_sha256 for f in self._loop_snapshot],
                "ring_buffer_size": len(self.ring_buffer),
                "ring_buffer": self.verified_ring_buffer.get_stats(),
                "consecutive_clean_frames": self.consecutive_clean_frames,
                "release_clean_frames": self.release_clean_frames,
                "allow_auto_release": self.allow_auto_release,
                "release_requires_soc": self.release_requires_soc,
                "reconnects_during_quarantine": self.reconnects_during_quarantine,
                "loop": self._loop_status_locked(),
                "vault_incident_ids": list(self.vault_incident_ids),
                "alert_ids": list(self.alert_ids),
                "transitions": [t.to_dict() for t in self.transitions],
            }


class QuarantineRegistry:
    """Thread-safe registry mapping camera_id -> StreamQuarantineController."""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._controllers: Dict[str, StreamQuarantineController] = {}
        self._listeners: List[QuarantineListener] = []

    def add_listener(self, listener: QuarantineListener) -> None:
        """Attaches a lifecycle listener to every current and future controller."""
        with self._lock:
            if listener not in self._listeners:
                self._listeners.append(listener)
            controllers = list(self._controllers.values())
        for ctrl in controllers:
            ctrl.add_listener(listener)

    def get_or_create(
        self,
        camera_id: str,
        *,
        n_frames: Optional[int] = None,
        release_clean_frames: Optional[int] = None,
        allow_auto_release: Optional[bool] = None,
        evidence_vault: Optional[Any] = None,
        alert_router: Optional[Any] = None,
    ) -> StreamQuarantineController:
        with self._lock:
            ctrl = self._controllers.get(camera_id)
            if ctrl is None:
                ctrl = StreamQuarantineController(
                    camera_id,
                    n_frames=n_frames if n_frames is not None else int(os.environ.get("AEGIS_QUARANTINE_LOOP_FRAMES", str(DEFAULT_LOOP_FRAMES))),
                    release_clean_frames=release_clean_frames if release_clean_frames is not None else int(os.environ.get("AEGIS_QUARANTINE_RELEASE_CLEAN_FRAMES", str(DEFAULT_RELEASE_CLEAN_FRAMES))),
                    allow_auto_release=allow_auto_release if allow_auto_release is not None else DEFAULT_AUTO_RELEASE,
                    evidence_vault=evidence_vault,
                    alert_router=alert_router,
                )
                for listener in self._listeners:
                    ctrl.add_listener(listener)
                self._controllers[camera_id] = ctrl
            else:
                if evidence_vault is not None and ctrl.evidence_vault is None:
                    ctrl.evidence_vault = evidence_vault
                if alert_router is not None and ctrl.alert_router is None:
                    ctrl.alert_router = alert_router
            return ctrl

    def get(self, camera_id: str) -> Optional[StreamQuarantineController]:
        with self._lock:
            return self._controllers.get(camera_id)

    def list_soc_states(self) -> Dict[str, Dict[str, Any]]:
        with self._lock:
            return {cid: ctrl.get_soc_state() for cid, ctrl in self._controllers.items()}

    def list_loop_statuses(self) -> Dict[str, Dict[str, Any]]:
        with self._lock:
            controllers = dict(self._controllers)
        return {cid: ctrl.get_loop_status() for cid, ctrl in controllers.items()}

    def reset(self) -> None:
        with self._lock:
            self._controllers.clear()


quarantine_registry = QuarantineRegistry()
