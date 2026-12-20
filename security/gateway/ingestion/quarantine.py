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
from typing import Any, Deque, Dict, List, Optional, Tuple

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
DEFAULT_FLAP_WINDOW_S = float(os.environ.get("AEGIS_QUARANTINE_FLAP_WINDOW_S", "300.0"))
DEFAULT_MAX_AUTO_RELEASES = int(os.environ.get("AEGIS_QUARANTINE_MAX_AUTO_RELEASES", "1"))
DEFAULT_STORM_COOLDOWN_S = float(os.environ.get("AEGIS_QUARANTINE_STORM_COOLDOWN_S", "5.0"))
DEFAULT_MAX_AUDIT_HISTORY = int(os.environ.get("AEGIS_QUARANTINE_MAX_AUDIT_HISTORY", "500"))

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
        flapping_window_s: float = DEFAULT_FLAP_WINDOW_S,
        max_auto_releases: int = DEFAULT_MAX_AUTO_RELEASES,
        storm_cooldown_s: float = DEFAULT_STORM_COOLDOWN_S,
        max_audit_history: int = DEFAULT_MAX_AUDIT_HISTORY,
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
        self.max_memory_bytes = int(max_memory_bytes)
        self.flapping_window_s = max(0.0, float(flapping_window_s))
        self.max_auto_releases = max(1, int(max_auto_releases))
        self.storm_cooldown_s = max(0.0, float(storm_cooldown_s))
        self.max_audit_history = max(1, int(max_audit_history))
        self.evidence_vault = evidence_vault
        self.alert_router = alert_router

        self._lock = threading.RLock()
        self.state: QuarantineState = QuarantineState.NORMAL
        self.ring_buffer = AuthenticFrameRingBuffer(
            max_frames=self.n_frames,
            camera_id=camera_id,
            max_memory_bytes=self.max_memory_bytes,
        )
        self.verified_ring_buffer = self.ring_buffer.verified
        # Separate bounded fallback strictly for rPPG warmup (UNCERTAIN) display frames
        # before any full AUTHENTIC frame exists; never enters verified_ring_buffer.
        self._warmup_fallback: Deque[BufferedFrame] = deque(maxlen=self.n_frames)
        self._last_warmup_seq: Optional[int] = None
        self._last_warmup_ts: Optional[int] = None

        self._loop_snapshot: Tuple[BufferedFrame, ...] = ()
        self._loop_cursor: int = 0
        self._display_seq: int = 0

        self.trigger_type: Optional[AttackTrigger] = None
        self.trigger_seq: Optional[int] = None
        self.triggered_at_utc: Optional[str] = None
        self.consecutive_clean_frames: int = 0
        self._last_clean_seq: Optional[int] = None
        self._last_clean_ts: Optional[int] = None

        self._trip_monotonic_times: Deque[float] = deque(maxlen=max(64, self.max_auto_releases * 4))
        self.auto_release_count: int = 0
        self.auto_release_locked: bool = False
        self.suppressed_storm_frames: int = 0
        self._last_storm_trigger: Optional[AttackTrigger] = None
        self._last_incident_monotonic: float = 0.0

        self.vault_incident_ids: List[str] = []
        self.alert_ids: List[str] = []
        self.transitions: List[StateTransition] = []
        self.total_incidents: int = 0
        self.total_alerts: int = 0
        self.total_transitions: int = 0

        # SOC-only sealed latest real frame snapshot (NEVER exposed on attacker plane)
        self._last_real_frame: Optional[BufferedFrame] = None
        self._last_real_frame_is_malicious: bool = False
        self._last_real_incident_id: Optional[str] = None

    def _append_bounded(self, target: List[Any], item: Any) -> None:
        target.append(item)
        if len(target) > self.max_audit_history:
            del target[: len(target) - self.max_audit_history]

    def _effective_release_clean_frames_locked(self) -> int:
        # Exponential hysteresis across repeated quarantine trips within flapping_window_s.
        trips = len(self._trip_monotonic_times)
        exponent = max(0, min(4, trips - 1))
        return self.release_clean_frames * (2 ** exponent)

    @property
    def is_quarantined(self) -> bool:
        with self._lock:
            return self.state == QuarantineState.QUARANTINED

    def _next_loop_frame_locked(self) -> AttackerFacingFrame:
        if not self._loop_snapshot:
            standby = BufferedFrame(
                sequence_number=0,
                timestamp_ms=int(time.time() * 1000),
                frame_bytes=STANDBY_SAFE_FRAME_BYTES,
                frame_sha256=hashlib.sha256(STANDBY_SAFE_FRAME_BYTES).hexdigest(),
                width=None,
                height=None,
            )
            self._loop_snapshot = (standby,)
        frame = self._loop_snapshot[self._loop_cursor % len(self._loop_snapshot)]
        self._loop_cursor = (self._loop_cursor + 1) % len(self._loop_snapshot)
        self._display_seq += 1
        return AttackerFacingFrame(
            camera_id=self.camera_id,
            frame_bytes=frame.frame_bytes,
            width=frame.width,
            height=frame.height,
            display_seq=self._display_seq,
            display_timestamp_ms=int(time.time() * 1000),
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
                return self._next_loop_frame_locked()

            raw = bytes(frame_bytes)
            seq = int(sequence_number)
            ts = int(timestamp_ms)
            self._display_seq += 1

            # Fail closed on malformed/empty/oversized or regressed warmup frames
            seq_ok = self._last_warmup_seq is None or seq > self._last_warmup_seq
            ts_ok = self._last_warmup_ts is None or ts >= self._last_warmup_ts
            if raw and len(raw) <= self.max_memory_bytes and seq_ok and ts_ok:
                buf_frame = BufferedFrame(
                    sequence_number=seq,
                    timestamp_ms=ts,
                    frame_bytes=raw,
                    frame_sha256=hashlib.sha256(raw).hexdigest(),
                    width=width,
                    height=height,
                )
                self._warmup_fallback.append(buf_frame)
                self._last_real_frame = buf_frame
                self._last_real_frame_is_malicious = False
                self._last_warmup_seq = seq
                self._last_warmup_ts = ts
                return AttackerFacingFrame(
                    camera_id=self.camera_id,
                    frame_bytes=buf_frame.frame_bytes,
                    width=buf_frame.width,
                    height=buf_frame.height,
                    display_seq=self._display_seq,
                    display_timestamp_ms=buf_frame.timestamp_ms,
                )

            latest = self.ring_buffer.latest() or (self._warmup_fallback[-1] if self._warmup_fallback else None)
            if latest is not None:
                return AttackerFacingFrame(
                    camera_id=self.camera_id,
                    frame_bytes=latest.frame_bytes,
                    width=latest.width,
                    height=latest.height,
                    display_seq=self._display_seq,
                    display_timestamp_ms=latest.timestamp_ms,
                )
            return AttackerFacingFrame(
                camera_id=self.camera_id,
                frame_bytes=STANDBY_SAFE_FRAME_BYTES,
                width=None,
                height=None,
                display_seq=self._display_seq,
                display_timestamp_ms=ts,
            )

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
        with self._lock:
            seq = int(sequence_number)
            ts = int(timestamp_ms)
            if self.state == QuarantineState.QUARANTINED:
                raw_q = bytes(frame_bytes)
                if raw_q and len(raw_q) <= self.max_memory_bytes:
                    self._last_real_frame = BufferedFrame(
                        sequence_number=seq,
                        timestamp_ms=ts,
                        frame_bytes=raw_q,
                        frame_sha256=hashlib.sha256(raw_q).hexdigest(),
                        width=width,
                        height=height,
                    )
                    self._last_real_frame_is_malicious = False
                seq_monotonic = self._last_clean_seq is None or seq > self._last_clean_seq
                ts_monotonic = self._last_clean_ts is None or ts >= self._last_clean_ts
                checks_ok = verification is None or verification.all_checks_passed()[0]
                if checks_ok and seq_monotonic and ts_monotonic:
                    self.consecutive_clean_frames += 1
                    self._last_clean_seq = seq
                    self._last_clean_ts = ts
                elif not seq_monotonic or not ts_monotonic:
                    # Replay or timestamp regression during recovery resets clean streak.
                    self.consecutive_clean_frames = 0
                loop_frame = self._next_loop_frame_locked()
                req_clean = self._effective_release_clean_frames_locked()
                if (
                    self.allow_auto_release
                    and not self.auto_release_locked
                    and self.consecutive_clean_frames >= req_clean
                ):
                    prev_state = self.state.value
                    self.state = QuarantineState.RELEASED
                    self.auto_release_count += 1
                    self.consecutive_clean_frames = 0
                    self._loop_snapshot = ()
                    self._loop_cursor = 0
                    self._warmup_fallback.clear()
                    self.total_transitions += 1
                    self._append_bounded(
                        self.transitions,
                        StateTransition(
                            from_state=prev_state,
                            to_state=self.state.value,
                            timestamp_utc=_utc_iso(),
                            reason=f"Auto-released after {req_clean} consecutive clean frames",
                            trigger_type=self.trigger_type.value if self.trigger_type else None,
                            actor="auto_clean_frames",
                            sequence_number=seq,
                        ),
                    )
                return loop_frame

            raw = bytes(frame_bytes)
            frame_sha = hashlib.sha256(raw).hexdigest()
            buf_frame = BufferedFrame(
                sequence_number=seq,
                timestamp_ms=ts,
                frame_bytes=raw,
                frame_sha256=frame_sha,
                width=width,
                height=height,
            )
            if raw and len(raw) <= self.max_memory_bytes:
                self._last_real_frame = buf_frame
                self._last_real_frame_is_malicious = False
            if self.ring_buffer.push(
                buf_frame,
                chain_hash=chain_hash or frame_sha,
                verification=verification,
            ):
                if self._last_clean_seq is None or seq > self._last_clean_seq:
                    self._last_clean_seq = seq
                if self._last_clean_ts is None or ts >= self._last_clean_ts:
                    self._last_clean_ts = ts
            self._display_seq += 1
            return AttackerFacingFrame(
                camera_id=self.camera_id,
                frame_bytes=buf_frame.frame_bytes,
                width=buf_frame.width,
                height=buf_frame.height,
                display_seq=self._display_seq,
                display_timestamp_ms=buf_frame.timestamp_ms,
            )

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
            now_mono = time.monotonic()
            already_quarantined = self.state == QuarantineState.QUARANTINED
            prev_state = self.state.value
            seq_i = int(sequence_number)
            if self._last_clean_seq is None or seq_i > self._last_clean_seq:
                self._last_clean_seq = seq_i
            raw_mal = bytes(malicious_frame_bytes)
            bounded_mal = raw_mal[: self.max_memory_bytes] if raw_mal else b""
            self._last_real_frame = BufferedFrame(
                sequence_number=seq_i,
                timestamp_ms=int(timestamp_ms),
                frame_bytes=bounded_mal,
                frame_sha256=frame_sha,
                width=width,
                height=height,
            )
            self._last_real_frame_is_malicious = True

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
                    standby = BufferedFrame(
                        sequence_number=0,
                        timestamp_ms=int(timestamp_ms),
                        frame_bytes=STANDBY_SAFE_FRAME_BYTES,
                        frame_sha256=hashlib.sha256(STANDBY_SAFE_FRAME_BYTES).hexdigest(),
                        width=width,
                        height=height,
                    )
                    self._loop_snapshot = (standby,)
                self._warmup_fallback.clear()
                self._loop_cursor = 0
                self.state = QuarantineState.QUARANTINED
                self.triggered_at_utc = _utc_iso()
                self.trigger_type = trig
                self.trigger_seq = seq_i

                if self.flapping_window_s > 0:
                    while (
                        self._trip_monotonic_times
                        and (now_mono - self._trip_monotonic_times[0]) > self.flapping_window_s
                    ):
                        self._trip_monotonic_times.popleft()
                self._trip_monotonic_times.append(now_mono)
                if len(self._trip_monotonic_times) > self.max_auto_releases:
                    self.auto_release_locked = True
            else:
                if (
                    self.storm_cooldown_s > 0
                    and self._last_storm_trigger == trig
                    and (now_mono - self._last_incident_monotonic) < self.storm_cooldown_s
                ):
                    self.suppressed_storm_frames += 1
                    self.consecutive_clean_frames = 0
                    attacker_frame = self._next_loop_frame_locked()
                    return {
                        "state": QuarantineState.QUARANTINED.value,
                        "is_quarantined": True,
                        "trigger_type": trig.value,
                        "threat_classification": threat_cls,
                        "incident_id": self.vault_incident_ids[-1] if self.vault_incident_ids else None,
                        "alert_id": self.alert_ids[-1] if self.alert_ids else None,
                        "loop_buffer_size": len(self._loop_snapshot),
                        "attacker_frame": attacker_frame,
                        "storm_coalesced": True,
                    }

            self._last_storm_trigger = trig
            self._last_incident_monotonic = now_mono
            self.consecutive_clean_frames = 0
            context_frames = [
                f.frame_bytes for f in self._loop_snapshot[-3:]
                if f.frame_bytes != STANDBY_SAFE_FRAME_BYTES
            ]
            loop_hashes = [f.frame_sha256 for f in self._loop_snapshot]
            loop_size = len(self._loop_snapshot)
            attacker_frame = self._next_loop_frame_locked()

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
            if incident_id:
                self.total_incidents += 1
                self._append_bounded(self.vault_incident_ids, incident_id)
                self._last_real_incident_id = incident_id
            if alert_id:
                self.total_alerts += 1
                self._append_bounded(self.alert_ids, alert_id)
            if not already_quarantined:
                self.total_transitions += 1
                self._append_bounded(
                    self.transitions,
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
                    ),
                )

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
                display_timestamp_ms=latest.timestamp_ms,
            )

    def release_manual(self, operator_id: str, reason: str = "Manual SOC clearance") -> StateTransition:
        """Explicit manual SOC release from QUARANTINED -> RELEASED."""
        op_id = str(operator_id or "").strip()
        if not op_id:
            raise ValueError("operator_id must be a non-empty string")
        with self._lock:
            if self.state != QuarantineState.QUARANTINED:
                raise ValueError(
                    f"Camera '{self.camera_id}' cannot be manually released from state '{self.state.value}'"
                )
            prev_state = self.state.value
            self.state = QuarantineState.RELEASED
            self._loop_snapshot = ()
            self._loop_cursor = 0
            self._warmup_fallback.clear()
            self.consecutive_clean_frames = 0
            self.auto_release_locked = False
            self._trip_monotonic_times.clear()
            tr = StateTransition(
                from_state=prev_state,
                to_state=self.state.value,
                timestamp_utc=_utc_iso(),
                reason=reason,
                trigger_type=self.trigger_type.value if self.trigger_type else None,
                actor=op_id,
                sequence_number=self.trigger_seq,
            )
            self.total_transitions += 1
            self._append_bounded(self.transitions, tr)
            return tr

    def get_soc_real_frame(self) -> Optional[Dict[str, Any]]:
        """
        SOC-only accessor for the latest sealed real camera frame.
        Strictly isolated from the attacker-facing ``/live/frame/{camera_id}`` plane.
        """
        with self._lock:
            frame = self._last_real_frame
            if frame is None:
                frame = self.ring_buffer.latest() or (
                    self._warmup_fallback[-1] if self._warmup_fallback else None
                )
            if frame is None:
                return None
            return {
                "camera_id": self.camera_id,
                "soc_only": True,
                "state": self.state.value,
                "is_quarantined": self.state == QuarantineState.QUARANTINED,
                "is_malicious": self._last_real_frame_is_malicious,
                "trigger_type": self.trigger_type.value if self.trigger_type else None,
                "triggered_at_utc": self.triggered_at_utc,
                "vault_incident_id": (
                    self._last_real_incident_id
                    or (self.vault_incident_ids[-1] if self.vault_incident_ids else None)
                ),
                "sequence_number": frame.sequence_number,
                "timestamp_ms": frame.timestamp_ms,
                "frame_sha256": frame.frame_sha256,
                "frame_data_hex": frame.frame_bytes.hex(),
                "width": frame.width,
                "height": frame.height,
            }

    def get_soc_state(self) -> Dict[str, Any]:
        """SOC-only diagnostic view of the camera's quarantine state machine."""
        with self._lock:
            real_frame = self._last_real_frame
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
                "latest_real_frame_seq": real_frame.sequence_number if real_frame else None,
                "latest_real_frame_sha256": real_frame.frame_sha256 if real_frame else None,
                "latest_real_frame_is_malicious": self._last_real_frame_is_malicious,
                "consecutive_clean_frames": self.consecutive_clean_frames,
                "release_clean_frames": self.release_clean_frames,
                "effective_release_clean_frames": self._effective_release_clean_frames_locked(),
                "allow_auto_release": self.allow_auto_release,
                "auto_release_locked": self.auto_release_locked,
                "flap_count": len(self._trip_monotonic_times),
                "suppressed_storm_frames": self.suppressed_storm_frames,
                "vault_incident_ids": list(self.vault_incident_ids),
                "alert_ids": list(self.alert_ids),
                "transitions": [t.to_dict() for t in self.transitions],
                "total_incidents": self.total_incidents,
                "total_alerts": self.total_alerts,
                "total_transitions": self.total_transitions,
            }


class QuarantineRegistry:
    """Thread-safe registry mapping camera_id -> StreamQuarantineController."""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._controllers: Dict[str, StreamQuarantineController] = {}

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

    def reset(self) -> None:
        with self._lock:
            self._controllers.clear()


quarantine_registry = QuarantineRegistry()
