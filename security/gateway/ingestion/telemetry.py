"""
AEGIS SecDevOps — Ingestion Telemetry & Attack Injection Service
─────────────────────────────────────────────────────────────────
Provides a real-time Server-Sent Events (SSE) telemetry stream on port 8444
and an on-demand attack injection API for live red-team demonstrations.

Key Endpoints:
  • GET /telemetry/stream : Native SSE stream for frontend HUD (hashes, PCE, verdicts).
  • GET /telemetry/health : Probes telemetry service status and client counts.
  • GET /telemetry/recent : Returns ring-buffer of the last 50 processed frames.
  • POST /telemetry/inject: Triggers attack streams for live advisor demonstrations.
"""

import asyncio
import collections
import hashlib
import json
import logging
import os
import socket
import ssl
import struct
import subprocess
import sys
import time
import zlib
from typing import Any, Dict, List, Optional, Set

import hmac

from fastapi import FastAPI, Header, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, StreamingResponse
from pydantic import BaseModel, Field

try:
    from prometheus_client import Counter, Gauge, Histogram, make_asgi_app
    HAS_PROMETHEUS = True
except ImportError:
    HAS_PROMETHEUS = False

try:
    from .quarantine import AttackTrigger, quarantine_registry
except ImportError:
    try:
        from quarantine import AttackTrigger, quarantine_registry
    except ImportError:
        from security.gateway.ingestion.quarantine import AttackTrigger, quarantine_registry

try:
    from security.stream_integrity.verified_ring_buffer import FrameVerificationResult
except ImportError:
    try:
        from stream_integrity.verified_ring_buffer import FrameVerificationResult
    except ImportError:
        FrameVerificationResult = None  # type: ignore[misc, assignment]

logger = logging.getLogger("aegis.ingestion.telemetry")

TELEMETRY_PORT = int(os.environ.get("AEGIS_TELEMETRY_PORT", "8444"))
TELEMETRY_HOST = os.environ.get("AEGIS_TELEMETRY_HOST", "0.0.0.0")

if HAS_PROMETHEUS:
    INGESTION_FRAMES_TOTAL = Counter(
        "aegis_ingestion_frames_total",
        "Total video frames ingested from surveillance cameras",
        ["camera_id"],
    )
    INGESTION_BREACHES_TOTAL = Counter(
        "aegis_ingestion_breaches_total",
        "Total security breaches and tampering events detected during ingestion",
        ["camera_id", "threat_type"],
    )
    INGESTION_ACTIVE_STREAMS = Gauge(
        "aegis_ingestion_active_streams",
        "Number of active camera feeds currently connected via mTLS",
    )
    INGESTION_PRNU_PCE = Gauge(
        "aegis_ingestion_prnu_pce",
        "Latest PRNU Peak-to-Correlation Energy value observed per camera",
        ["camera_id"],
    )
    FUSION_VERDICTS_TOTAL = Counter(
        "aegis_fusion_verdicts_total",
        "Total feed fusion verdicts issued",
        ["camera_id", "verdict"],
    )
    FUSION_COMBINED_SCORE = Gauge(
        "aegis_fusion_combined_score",
        "Latest combined fusion score per camera feed",
        ["camera_id"],
    )
    ALERTS_ROUTED_TOTAL = Counter(
        "aegis_alerts_routed_total",
        "Total SIEM/SOC alerts dispatched by the incident response router",
        ["severity", "threat_classification"],
    )
    ALERTS_DELIVERY_TOTAL = Counter(
        "aegis_alerts_delivery_total",
        "Status of alert deliveries across configured destinations",
        ["destination", "status"],
    )
    ALERTS_DLQ_SIZE = Gauge(
        "aegis_alerts_dlq_size",
        "Current number of alerts waiting in Dead-Letter Queue",
    )
    metrics_app = make_asgi_app()
else:
    INGESTION_FRAMES_TOTAL = None
    INGESTION_BREACHES_TOTAL = None
    INGESTION_ACTIVE_STREAMS = None
    INGESTION_PRNU_PCE = None
    FUSION_VERDICTS_TOTAL = None
    FUSION_COMBINED_SCORE = None
    ALERTS_ROUTED_TOTAL = None
    ALERTS_DELIVERY_TOTAL = None
    ALERTS_DLQ_SIZE = None
    metrics_app = None


class QuarantineReleaseRequest(BaseModel):
    operator_id: str = Field(default="soc-operator", min_length=1, max_length=128)
    reason: str = Field(default="Manual SOC clearance", min_length=1, max_length=512)


class AttackInjectRequest(BaseModel):
    attack_type: str = Field(
        default="prnu_splice",
        description="Attack vector: prnu_splice, hash_chain_break (or hash_break), replay (or timestamp_replay/sequence_drop), deepfake_breach"
    )
    camera_id: str = Field(default="camera-001", description="Target camera identifier")
    frames: int = Field(default=30, ge=1, le=300, description="Number of attack frames to inject")


_ATTACK_TRIGGER_ALIASES: Dict[str, AttackTrigger] = {
    "prnu_splice": AttackTrigger.PRNU_SPLICE,
    "prnu_tampering": AttackTrigger.PRNU_SPLICE,
    "hash_chain_break": AttackTrigger.HASH_CHAIN_BREAK,
    "hash_break": AttackTrigger.HASH_CHAIN_BREAK,
    "hash_mismatch": AttackTrigger.HASH_CHAIN_BREAK,
    "replay": AttackTrigger.REPLAY,
    "timestamp_replay": AttackTrigger.REPLAY,
    "sequence_drop": AttackTrigger.REPLAY,
    "framerate_flood": AttackTrigger.REPLAY,
    "deepfake_breach": AttackTrigger.DEEPFAKE_BREACH,
    "deepfake": AttackTrigger.DEEPFAKE_BREACH,
}


def _resolve_attack_trigger(attack_type: str) -> AttackTrigger:
    key = str(attack_type or "prnu_splice").strip().lower()
    return _ATTACK_TRIGGER_ALIASES.get(key, AttackTrigger.PRNU_SPLICE)


def _make_diagnostic_png(width: int, height: int, rgb: tuple[int, int, int], stripe_rgb: tuple[int, int, int], phase: int = 0) -> bytes:
    """Pure-stdlib valid PNG frame builder for synthetic live-profile demo frames."""
    def _chunk(tag: bytes, data: bytes) -> bytes:
        crc = zlib.crc32(tag + data) & 0xFFFFFFFF
        return struct.pack("!I", len(data)) + tag + data + struct.pack("!I", crc)

    rows = bytearray()
    r0, g0, b0 = rgb
    r1, g1, b1 = stripe_rgb
    bar_x = (phase * 11) % max(width, 1)
    for y in range(height):
        rows.append(0)  # filter type 0 (None)
        band = ((y // 8) + phase) % 2 == 0
        for x in range(width):
            if abs(x - bar_x) < 4 or (band and (x % 16) < 2):
                rows.extend((r1, g1, b1))
            else:
                rows.extend((r0, g0, b0))
    ihdr = struct.pack("!IIBBBBB", width, height, 8, 2, 0, 0, 0)
    idat = zlib.compress(bytes(rows), level=6)
    return (
        b"\x89PNG\r\n\x1a\n"
        + _chunk(b"IHDR", ihdr)
        + _chunk(b"IDAT", idat)
        + _chunk(b"IEND", b"")
    )


class IngestionTelemetryHub:
    """
    In-memory asynchronous event hub connecting the mTLS ingestion server
    with browser SSE clients and forensic audit logs.
    """
    def __init__(self, max_history: int = 50):
        self.max_history = max_history
        self.history: collections.deque = collections.deque(maxlen=max_history)
        self.subscribers: Set[asyncio.Queue] = set()
        self._lock = asyncio.Lock()
        self.total_frames_processed = 0
        self.total_breaches_detected = 0
        self.inference_state: Dict[str, Any] = {
            "enabled": True,
            "loaded": False,
            "mode": "initializing",
            "model_version": None,
            "model_sha256": None,
            "override_reason": None,
            "self_test_passed": False,
            "error": None,
        }

    def set_inference_state(self, state: Dict[str, Any]) -> None:
        self.inference_state = dict(state)

    def get_inference_state(self) -> Dict[str, Any]:
        return dict(self.inference_state)

    async def broadcast(self, event: Dict[str, Any]):
        """Publish an event to all connected SSE clients and the history buffer."""
        async with self._lock:
            self.total_frames_processed += 1
            cam_id = str(event.get("camera_id", "camera-001"))
            if HAS_PROMETHEUS and INGESTION_FRAMES_TOTAL:
                INGESTION_FRAMES_TOTAL.labels(camera_id=cam_id).inc()

            if event.get("status") in ("COMPROMISED", "AUDIT_WARNING"):
                self.total_breaches_detected += 1
                threat = str(event.get("threat_type", "UNKNOWN_BREACH"))
                if HAS_PROMETHEUS and INGESTION_BREACHES_TOTAL:
                    INGESTION_BREACHES_TOTAL.labels(camera_id=cam_id, threat_type=threat).inc()

            if HAS_PROMETHEUS:
                if "pce" in event and INGESTION_PRNU_PCE:
                    try:
                        INGESTION_PRNU_PCE.labels(camera_id=cam_id).set(float(event["pce"]))
                    except (ValueError, TypeError):
                        pass
                if "fusion_verdict" in event and FUSION_VERDICTS_TOTAL:
                    FUSION_VERDICTS_TOTAL.labels(camera_id=cam_id, verdict=str(event["fusion_verdict"])).inc()
                if "combined_score" in event and FUSION_COMBINED_SCORE:
                    try:
                        FUSION_COMBINED_SCORE.labels(camera_id=cam_id).set(float(event["combined_score"]))
                    except (ValueError, TypeError):
                        pass

            self.history.append(event)
            dead_queues = []
            for queue in self.subscribers:
                try:
                    if queue.full():
                        queue.get_nowait()
                    queue.put_nowait(event)
                except Exception:
                    dead_queues.append(queue)
            for dead in dead_queues:
                self.subscribers.discard(dead)

    def broadcast_sync(self, event: Dict[str, Any]):
        """Synchronous wrapper for thread-safe event publishing."""
        try:
            loop = asyncio.get_running_loop()
            loop.create_task(self.broadcast(event))
        except RuntimeError:
            pass

    async def subscribe(self) -> asyncio.Queue:
        """Register a new SSE client queue."""
        queue: asyncio.Queue = asyncio.Queue(maxsize=100)
        async with self._lock:
            self.subscribers.add(queue)
        return queue

    async def unsubscribe(self, queue: asyncio.Queue):
        """Remove a disconnected client queue."""
        async with self._lock:
            self.subscribers.discard(queue)

    def get_stats(self) -> Dict[str, Any]:
        return {
            "active_clients": len(self.subscribers),
            "buffered_events": len(self.history),
            "total_frames_processed": self.total_frames_processed,
            "total_breaches_detected": self.total_breaches_detected,
        }


# Global singleton hub
telemetry_hub = IngestionTelemetryHub()

# FastAPI application for telemetry and attack injection
telemetry_app = FastAPI(
    title="AEGIS Ingestion Telemetry & Attack Service",
    description="Live SSE telemetry and demonstration attack injection endpoint",
    version="1.0.0"
)

telemetry_app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

if HAS_PROMETHEUS and metrics_app is not None:
    telemetry_app.mount("/metrics", metrics_app)


@telemetry_app.get("/telemetry/health")
async def health():
    profile = os.environ.get("AEGIS_SECURITY_PROFILE", "dev").lower()
    stats = telemetry_hub.get_stats()
    inf_state = telemetry_hub.get_inference_state()
    overall = "degraded" if inf_state.get("mode") == "failed" else "healthy"
    return {
        "status": overall,
        "service": "aegis-ingestion-telemetry",
        "profile": profile,
        "live_inference": inf_state,
        **stats
    }


@telemetry_app.get("/telemetry/recent")
async def recent_events():
    return JSONResponse(content=list(telemetry_hub.history))


def _soc_authorized(token: Optional[str]) -> bool:
    """Authorizes SOC-only quarantine inspection and manual release endpoints."""
    if os.environ.get("AEGIS_SECURITY_PROFILE", "dev").lower() != "prod":
        return True
    expected = os.environ.get("AEGIS_SOC_TOKEN") or os.environ.get("INTERNAL_API_KEY", "")
    return bool(expected) and bool(token) and hmac.compare_digest(token.encode("utf-8"), expected.encode("utf-8"))


@telemetry_app.get("/live/frame/{camera_id}")
async def public_live_frame(camera_id: str):
    """
    Attacker-facing / public live frame feed.
    Strictly returns only frame pixels and display sequence/timestamp metadata —
    NEVER exposes quarantine flags, triggers, or SOC incident details.
    """
    ctrl = quarantine_registry.get(camera_id)
    if ctrl is None:
        raise HTTPException(status_code=404, detail=f"No live feed for camera '{camera_id}'.")
    frame = ctrl.next_public_frame()
    if frame is None:
        raise HTTPException(status_code=404, detail=f"No frames available for camera '{camera_id}'.")
    return JSONResponse(content=frame.to_public_dict())


@telemetry_app.get("/telemetry/quarantine")
async def list_quarantine_states(x_soc_token: Optional[str] = Header(None, alias="X-SOC-Token")):
    """SOC-only overview of quarantine states across all monitored cameras."""
    if not _soc_authorized(x_soc_token):
        raise HTTPException(status_code=403, detail="SOC authorization required.")
    return JSONResponse(content={"cameras": quarantine_registry.list_soc_states()})


@telemetry_app.get("/telemetry/quarantine/{camera_id}")
async def get_camera_quarantine_state(
    camera_id: str,
    x_soc_token: Optional[str] = Header(None, alias="X-SOC-Token"),
):
    """SOC-only quarantine state detail for a single camera."""
    if not _soc_authorized(x_soc_token):
        raise HTTPException(status_code=403, detail="SOC authorization required.")
    ctrl = quarantine_registry.get(camera_id)
    if ctrl is None:
        raise HTTPException(status_code=404, detail=f"Camera '{camera_id}' has no registered quarantine controller.")
    return JSONResponse(content=ctrl.get_soc_state())


@telemetry_app.get("/telemetry/quarantine/{camera_id}/real-frame")
async def get_camera_soc_real_frame(
    camera_id: str,
    x_soc_token: Optional[str] = Header(None, alias="X-SOC-Token"),
):
    """SOC-only sealed real camera frame for side-by-side comparison against the attacker loop."""
    if not _soc_authorized(x_soc_token):
        raise HTTPException(status_code=403, detail="SOC authorization required.")
    ctrl = quarantine_registry.get(camera_id)
    if ctrl is None:
        raise HTTPException(status_code=404, detail=f"Camera '{camera_id}' has no registered quarantine controller.")
    frame = ctrl.get_soc_real_frame()
    if frame is None:
        raise HTTPException(status_code=404, detail=f"No sealed real frame available for camera '{camera_id}'.")
    return JSONResponse(content=frame)


@telemetry_app.post("/telemetry/quarantine/{camera_id}/release")
async def release_camera_quarantine(
    camera_id: str,
    body: QuarantineReleaseRequest,
    x_soc_token: Optional[str] = Header(None, alias="X-SOC-Token"),
):
    """SOC-only manual release from QUARANTINED -> RELEASED."""
    if not _soc_authorized(x_soc_token):
        raise HTTPException(status_code=403, detail="SOC authorization required.")
    ctrl = quarantine_registry.get(camera_id)
    if ctrl is None:
        raise HTTPException(status_code=404, detail=f"Camera '{camera_id}' has no registered quarantine controller.")
    try:
        tr = ctrl.release_manual(body.operator_id, reason=body.reason)
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc))
    soc_state = ctrl.get_soc_state()
    await telemetry_hub.broadcast(
        {
            "event": "QUARANTINE_RELEASED",
            "timestamp": time.time(),
            "camera_id": camera_id,
            "seq": tr.sequence_number,
            "status": "RELEASED",
            "quarantine_state": soc_state["state"],
            "trigger_type": soc_state["trigger_type"],
            "triggered_at_utc": soc_state["triggered_at_utc"],
            "ring_buffer": soc_state["ring_buffer"],
            "soc_state": soc_state,
            "operator_id": body.operator_id,
            "reason": body.reason,
            "detail": f"Manual SOC release by {body.operator_id}: {body.reason}",
        }
    )
    return JSONResponse(content=soc_state)


@telemetry_app.get("/telemetry/stream")
async def stream_telemetry(request: Request):
    """
    Server-Sent Events endpoint streaming live sequence numbers,
    SHA-256 hashes, PRNU PCE scores, and verdict status to the frontend HUD.
    """
    queue = await telemetry_hub.subscribe()

    async def event_generator():
        try:
            # Yield initial connection confirmation with current profile
            profile = os.environ.get("AEGIS_SECURITY_PROFILE", "dev").lower()
            initial_payload = {
                "event": "CONNECTED",
                "timestamp": time.time(),
                "profile": profile,
                "live_inference": telemetry_hub.get_inference_state(),
                "quarantine_cameras": quarantine_registry.list_soc_states(),
                "message": f"AEGIS Ingestion Telemetry attached. Active profile: {profile.upper()}."
            }
            yield f"data: {json.dumps(initial_payload)}\n\n"

            # Stream recent historical events so UI populates immediately
            for past_event in list(telemetry_hub.history):
                yield f"data: {json.dumps(past_event)}\n\n"

            # Continuously stream real-time verification events
            while True:
                if await request.is_disconnected():
                    break
                try:
                    event = await asyncio.wait_for(queue.get(), timeout=10.0)
                    yield f"data: {json.dumps(event)}\n\n"
                except asyncio.TimeoutError:
                    # Structured heartbeat so browser EventSource can distinguish live vs stale feeds
                    heartbeat = {
                        "event": "HEARTBEAT",
                        "timestamp": time.time(),
                        "quarantine_cameras": quarantine_registry.list_soc_states(),
                    }
                    yield f"data: {json.dumps(heartbeat)}\n\n"
        finally:
            await telemetry_hub.unsubscribe(queue)

    return StreamingResponse(
        event_generator(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "Access-Control-Allow-Origin": "*",
            "X-Accel-Buffering": "no",
        }
    )


def _inject_allowed(token: Optional[str]) -> bool:
    """Month 3 pen-test PT3-L09: in prod this endpoint lets anyone on the network fake
    COMPROMISED events on the SOC dashboard and drive the camera certificate. It is
    disabled unless the request carries AEGIS_TELEMETRY_INJECT_TOKEN, or an operator
    explicitly enables it for a supervised demo (AEGIS_TELEMETRY_INJECT_ENABLED=1)."""
    if os.environ.get("AEGIS_SECURITY_PROFILE", "dev").lower() != "prod":
        return True
    if os.environ.get("AEGIS_TELEMETRY_INJECT_ENABLED", "0").strip().lower() in {"1", "true", "yes"}:
        return True
    expected = os.environ.get("AEGIS_TELEMETRY_INJECT_TOKEN", "")
    return bool(expected) and bool(token) and hmac.compare_digest(token.encode(), expected.encode())


@telemetry_app.post("/telemetry/inject")
async def inject_attack(
    body: AttackInjectRequest,
    x_inject_token: Optional[str] = Header(None, alias="X-Inject-Token"),
):
    """
    Executes an attack injection against the live Ingestion Gateway (8443)
    and broadcasts the adversarial breach event across the telemetry stream (8444).
    """
    if not _inject_allowed(x_inject_token):
        raise HTTPException(status_code=403, detail="Attack injection is disabled in the prod profile.")
    profile = os.environ.get("AEGIS_SECURITY_PROFILE", "dev").lower()
    repo_root = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..", ".."))
    cert_dir = os.path.join(repo_root, "security", "transport", "certs")
    client_cert = os.path.join(cert_dir, "client.crt")
    client_key = os.path.join(cert_dir, "client.key")
    ca_cert = os.path.join(cert_dir, "ca.crt")

    mtls_success = False
    mtls_detail = ""

    # Attempt real mTLS attack injection against 127.0.0.1:8443 if certs exist
    if os.path.exists(client_cert) and os.path.exists(client_key) and os.path.exists(ca_cert):
        def _send_mtls_attack():
            try:
                ctx = ssl.create_default_context(ssl.Purpose.SERVER_AUTH, cafile=ca_cert)
                ctx.load_cert_chain(certfile=client_cert, keyfile=client_key)
                ctx.check_hostname = False
                with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
                    s.settimeout(2.0)
                    with ctx.wrap_socket(s, server_hostname="127.0.0.1") as conn:
                        conn.connect(("127.0.0.1", 8443))
                        genesis = hashlib.sha256(b"AEGIS_GENESIS").hexdigest()
                        # Normal frame
                        h1 = hashlib.sha256(genesis.encode('utf-8') + b"INIT_FRAME").hexdigest()
                        conn.sendall((json.dumps({"sequence_number": 1, "timestamp_ms": int(time.time() * 1000), "frame_data": b"INIT_FRAME".hex(), "hash": h1}) + "\n").encode('utf-8'))
                        time.sleep(0.05)
                        # Attack frame
                        f2 = {
                            "sequence_number": 2,
                            "timestamp_ms": int(time.time() * 1000) + 33,
                            "frame_data": b"TAMPERED_DEEPFAKE_FRAME".hex(),
                            "hash": "tampered_hash_adversarial_breach"
                        }
                        conn.sendall((json.dumps(f2) + "\n").encode('utf-8'))
                        time.sleep(0.05)
                return True, "Live attack payload transmitted via mTLS to 127.0.0.1:8443"
            except Exception as e:
                return False, f"mTLS transmission: {e}"

        try:
            mtls_success, mtls_detail = await asyncio.to_thread(_send_mtls_attack)
        except Exception as e:
            mtls_detail = f"mTLS dispatch error: {e}"

    # Trigger the StreamQuarantineController for all four attack vectors so the
    # SOC UI can inspect state, N-frame verified loop, sealed real frame, and history.
    trig = _resolve_attack_trigger(body.attack_type)
    ctrl = quarantine_registry.get_or_create(body.camera_id)
    now_ms = int(time.time() * 1000)

    # Seed verified pre-attack frames if the ring buffer has not yet received live frames
    if len(ctrl.ring_buffer) == 0 and not ctrl.is_quarantined:
        seed_count = min(max(3, min(ctrl.n_frames, 8)), ctrl.n_frames)
        base_seq = (ctrl._last_clean_seq or 0) + 1
        ok_ver = (
            FrameVerificationResult(
                hash_chain_ok=True,
                timestamp_ok=True,
                prnu_ok=True,
                content_verified=True,
                verdict="AUTHENTIC",
                content_score=0.04,
            )
            if FrameVerificationResult is not None
            else None
        )
        for idx in range(seed_count):
            clean_png = _make_diagnostic_png(
                160, 90, (16, 46, 38), (52, 211, 153), phase=idx + 1
            )
            ctrl.record_authentic_frame(
                sequence_number=base_seq + idx,
                timestamp_ms=now_ms - (seed_count - idx) * 100,
                frame_bytes=clean_png,
                width=160,
                height=90,
                chain_hash=hashlib.sha256(f"{body.camera_id}:clean:{base_seq + idx}".encode("utf-8")).hexdigest(),
                verification=ok_ver,
            )

    attack_seq = (ctrl._last_clean_seq or 0) + 1
    palette_by_trigger = {
        AttackTrigger.PRNU_SPLICE: ((74, 18, 28), (248, 113, 113)),
        AttackTrigger.HASH_CHAIN_BREAK: ((78, 36, 12), (251, 146, 60)),
        AttackTrigger.REPLAY: ((66, 46, 10), (250, 204, 21)),
        AttackTrigger.DEEPFAKE_BREACH: ((68, 16, 68), (232, 121, 249)),
    }
    bg_rgb, fg_rgb = palette_by_trigger[trig]
    malicious_png = _make_diagnostic_png(160, 90, bg_rgb, fg_rgb, phase=attack_seq)
    detail_msg = (
        f"Adversarial stream injection: {trig.value} ({body.frames} frames)"
        + (f" - {mtls_detail}" if mtls_detail else "")
    )
    q_result = ctrl.trigger_quarantine(
        trig,
        sequence_number=attack_seq,
        timestamp_ms=now_ms,
        malicious_frame_bytes=malicious_png,
        width=160,
        height=90,
        telemetry={
            "prnu_pce": 14.2 if trig == AttackTrigger.PRNU_SPLICE else 64.5,
            "prnu_threshold": 50.0,
            "ai_score": 0.94 if trig == AttackTrigger.DEEPFAKE_BREACH else 0.12,
            "injected_frames": body.frames,
        },
        detail=detail_msg,
    )
    soc_state = ctrl.get_soc_state()

    # Preserve legacy threat_type taxonomy expected by gateway tests while exposing trigger_type for SOC UI
    legacy_threat_type_map = {
        AttackTrigger.PRNU_SPLICE: "PRNU_TAMPERING",
        AttackTrigger.HASH_CHAIN_BREAK: "HASH_MISMATCH",
        AttackTrigger.REPLAY: "REPLAY",
        AttackTrigger.DEEPFAKE_BREACH: "DEEPFAKE_BREACH",
    }

    # Broadcast event directly to telemetry hub so SSE clients update immediately
    event = {
        "event": "QUARANTINE_TRIGGERED",
        "timestamp": time.time(),
        "camera_id": body.camera_id,
        "seq": attack_seq,
        "status": "COMPROMISED" if profile == "prod" else "AUDIT_WARNING",
        "threat_type": legacy_threat_type_map[trig],
        "trigger_type": trig.value,
        "quarantine_state": soc_state["state"],
        "triggered_at_utc": soc_state["triggered_at_utc"],
        "ring_buffer": soc_state["ring_buffer"],
        "soc_state": soc_state,
        "profile": profile,
        "action": "QUARANTINE_LOOP_ENGAGED",
        "hash": hashlib.sha256(malicious_png).hexdigest()[:16],
        "prnu_pce": 14.2 if trig == AttackTrigger.PRNU_SPLICE else 64.5,
        "detail": detail_msg,
    }
    await telemetry_hub.broadcast(event)

    return {
        "status": "attack_dispatched",
        "attack_type": body.attack_type,
        "trigger_type": trig.value,
        "camera_id": body.camera_id,
        "frames": body.frames,
        "profile": profile,
        "mtls_dispatched": mtls_success,
        "detail": mtls_detail,
        "quarantine": {
            "state": q_result["state"],
            "trigger_type": q_result["trigger_type"],
            "loop_buffer_size": q_result["loop_buffer_size"],
            "incident_id": q_result.get("incident_id"),
            "alert_id": q_result.get("alert_id"),
        },
        "soc_state": soc_state,
        "event": event,
    }
