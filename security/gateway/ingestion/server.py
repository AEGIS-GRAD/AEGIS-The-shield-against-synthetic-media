import asyncio
import logging
import ssl
import json
import tempfile
import os
import sys
import time
import hashlib

from collections import defaultdict
from typing import Dict, Set, Optional, Tuple

logger = logging.getLogger("aegis.ingestion.server")

# Add paths for imports
_security_dir = os.path.abspath(os.path.join(os.path.dirname(__file__), '..', '..'))
_repo_root = os.path.abspath(os.path.join(_security_dir, '..'))
for _p in (_repo_root, _security_dir):
    if _p not in sys.path:
        sys.path.insert(0, _p)
from stream_integrity.stream_validator import StreamValidator
try:
    from security.stream_integrity.verified_ring_buffer import FrameVerificationResult
except ImportError:
    from stream_integrity.verified_ring_buffer import FrameVerificationResult
from fusion.feed_fusion import FeedFusionEngine
from forensics.prnu import (
    LivePRNUValidator,
    get_camera_baseline,
    load_camera_baselines_from_dir,
    register_camera_baseline,
)
try:
    from forensics.evidence_vault import SurveillanceEvidenceVault
    from forensics.secret_policy import InsecureSecretError, resolve_vault_hmac_keys
except ImportError:
    from security.forensics.evidence_vault import SurveillanceEvidenceVault
    from security.forensics.secret_policy import InsecureSecretError, resolve_vault_hmac_keys

# Week 12 drill DR-5 / pen-test: the default vault dir lives inside the read-only
# ./security mount in compose; deployments point AEGIS_VAULT_DIR at a writable volume.
# Month 4 Task 4 (M3-L18): in prod the vault refuses a missing/default/weak signing key.
try:
    evidence_vault = SurveillanceEvidenceVault(vault_dir=os.environ.get("AEGIS_VAULT_DIR") or None)
except InsecureSecretError as _secret_err:
    if __name__ == "__main__":
        print(f"[FATAL] AEGIS ingestion gateway startup refused: {_secret_err}", file=sys.stderr)
        sys.exit(78)  # EX_CONFIG
    raise

try:
    from incident_response.alert_router import (
        AlertRouter,
        FileAlertDestination,
        CameraMetadata,
        EvidenceBundle,
        AEGISAlert,
    )
except ImportError:
    try:
        from security.incident_response.alert_router import (
            AlertRouter,
            FileAlertDestination,
            CameraMetadata,
            EvidenceBundle,
            AEGISAlert,
        )
    except ImportError:
        AlertRouter = None

LOGS_DIR = os.environ.get("AEGIS_ALERT_LOG_DIR") or os.path.abspath(
    os.path.join(os.path.dirname(__file__), '..', '..', 'logs'))
wazuh_file_dest = FileAlertDestination(os.path.join(LOGS_DIR, "wazuh_alerts.jsonl")) if AlertRouter else None


def _build_alert_destination(file_dest):
    """Week 12 drill DR-4: wrap the Wazuh intake file in a disk spool (on a different
    volume, /tmp by default) with backoff retries, so a SIEM/intake outage delays alerts
    instead of losing them. Falls back to the bare file sink if the spool is unusable."""
    if file_dest is None:
        return None
    try:
        try:
            from incident_response.alert_router import ReliableAlertDestination
        except ImportError:
            from security.incident_response.alert_router import ReliableAlertDestination
        spool_root = os.environ.get("AEGIS_ALERT_SPOOL_DIR") or os.path.join(tempfile.gettempdir(), "aegis_alert_spool")
        reliable = ReliableAlertDestination(file_dest, spool_dir=spool_root, max_attempts=20,
                                            base_delay_seconds=1.0, max_delay_seconds=60.0)
        reliable.start_background(interval_seconds=float(os.environ.get("AEGIS_ALERT_SPOOL_FLUSH_S", "2.0")))
        return reliable
    except Exception as spool_err:
        logger.critical(f"Alert spool unavailable ({spool_err}); alerts go straight to {LOGS_DIR}.")
        return file_dest


alert_destination = _build_alert_destination(wazuh_file_dest)
alert_router = AlertRouter(destinations=[alert_destination]) if alert_destination else None

HOST = os.environ.get("AEGIS_INGESTION_HOST", "127.0.0.1")
PORT = int(os.environ.get("AEGIS_INGESTION_PORT", "8443"))

# DoS Hardening Parameters (Configurable via environment variables)
MAX_CONCURRENT_STREAMS = int(os.environ.get("AEGIS_MAX_CONCURRENT_STREAMS", "20"))
MAX_STREAMS_PER_IP = int(os.environ.get("AEGIS_MAX_STREAMS_PER_IP", "5"))
STREAM_IDLE_TIMEOUT = float(os.environ.get("AEGIS_STREAM_IDLE_TIMEOUT", "10.0"))
MAX_STREAM_FPS = float(os.environ.get("AEGIS_MAX_STREAM_FPS", "60.0"))
BURST_CAPACITY = float(os.environ.get("AEGIS_STREAM_BURST_CAPACITY", "30.0"))
# Nominal camera frame rate for the timestamp check; docker-compose sets it to the bridge's rate.
STREAM_EXPECTED_FPS = float(os.environ.get("AEGIS_STREAM_EXPECTED_FPS", "30.0"))

# PRNU Hardware Fingerprinting Parameters
PRNU_PCE_THRESHOLD = float(os.environ.get("AEGIS_PRNU_PCE_THRESHOLD", "50.0"))
PRNU_CHECK_INTERVAL = int(os.environ.get("AEGIS_PRNU_CHECK_INTERVAL", "1"))
PRNU_BOOTSTRAP_FRAMES = int(os.environ.get("AEGIS_PRNU_BOOTSTRAP_FRAMES", "15"))

# Security Profile: "prod" (strict zero-trust enforce) vs "dev" (permissive sandbox for Web/AI teams)
AEGIS_SECURITY_PROFILE = os.environ.get("AEGIS_SECURITY_PROFILE", "prod").lower()

def set_security_profile(profile: str):
    global AEGIS_SECURITY_PROFILE
    AEGIS_SECURITY_PROFILE = profile.lower()

# Live inference stage (Week 13 Task 1, closes M3-L22): default ON so stock
# deployments verify both cryptographic feed integrity and AI content signals.
# When disabled via an explicit, audited override, frames never claim AUTHENTIC.
try:
    from .live_inference import (
        LiveInferenceStage,
        LiveInferenceStatus,
        LiveMetricsSink,
        parse_live_inference_env,
        run_startup_self_test,
    )
except ImportError:
    try:
        from live_inference import (
            LiveInferenceStage,
            LiveInferenceStatus,
            LiveMetricsSink,
            parse_live_inference_env,
            run_startup_self_test,
        )
    except ImportError:
        from security.gateway.ingestion.live_inference import (
            LiveInferenceStage,
            LiveInferenceStatus,
            LiveMetricsSink,
            parse_live_inference_env,
            run_startup_self_test,
        )

_live_inf_cfg = parse_live_inference_env()
LIVE_INFERENCE_ENABLED = _live_inf_cfg.enabled
LIVE_INFERENCE_OVERRIDE_REASON = _live_inf_cfg.override_reason
LIVE_INFERENCE_STATUS: Optional[LiveInferenceStatus] = None

# Session binding / clock-skew enforcement (Week 11 Task 6). "off" keeps the legacy
# protocol for existing clients; "enforce" is required to stop cross-session replay.
SESSION_BINDING = os.environ.get("AEGIS_SESSION_BINDING", "off").lower()
MAX_CLOCK_SKEW_MS = int(os.environ.get("AEGIS_MAX_CLOCK_SKEW_MS", "2000"))
try:
    from transport.session_binding import ClockCheck, new_session_hello
except ImportError:
    from security.transport.session_binding import ClockCheck, new_session_hello
live_metrics = LiveMetricsSink.from_env()

try:
    from .telemetry import telemetry_hub, telemetry_app, TELEMETRY_PORT
except ImportError:
    try:
        from telemetry import telemetry_hub, telemetry_app, TELEMETRY_PORT
    except ImportError:
        from security.gateway.ingestion.telemetry import telemetry_hub, telemetry_app, TELEMETRY_PORT

try:
    from .quarantine import AttackTrigger, quarantine_registry
except ImportError:
    try:
        from quarantine import AttackTrigger, quarantine_registry
    except ImportError:
        from security.gateway.ingestion.quarantine import AttackTrigger, quarantine_registry

QUARANTINE_KEEP_SOCKET = os.environ.get("AEGIS_QUARANTINE_KEEP_SOCKET", "0").strip().lower() in {
    "1",
    "true",
    "yes",
}


class StreamRateLimiter:
    """
    Token-bucket rate limiter for long-lived video streaming connections.
    Protects ingestion CPU and memory against frame-flood / computational exhaustion DoS.
    """
    def __init__(self, max_fps: float = MAX_STREAM_FPS, burst_capacity: float = BURST_CAPACITY):
        self.max_fps = max_fps
        self.burst_capacity = burst_capacity
        self.tokens = burst_capacity
        self.last_update = time.monotonic()

    def allow_frame(self) -> bool:
        now = time.monotonic()
        elapsed = now - self.last_update
        self.last_update = now
        # Replenish tokens based on elapsed time and allowable frame rate
        self.tokens = min(self.burst_capacity, self.tokens + elapsed * self.max_fps)
        if self.tokens >= 1.0:
            self.tokens -= 1.0
            return True
        return False


class StreamConnectionManager:
    """
    Enforces global concurrency caps and per-IP connection limits for live streams.
    Prevents connection pool exhaustion, file descriptor leaks, and Slowloris attacks.
    """
    def __init__(self, max_global_streams: int = MAX_CONCURRENT_STREAMS, max_per_ip: int = MAX_STREAMS_PER_IP):
        self.max_global_streams = max_global_streams
        self.max_per_ip = max_per_ip
        self._lock = asyncio.Lock()
        self.active_streams: Set[str] = set()
        self.streams_by_ip: Dict[str, int] = defaultdict(int)

    async def acquire(self, stream_id: str, client_ip: str) -> Tuple[bool, Optional[str]]:
        async with self._lock:
            if len(self.active_streams) >= self.max_global_streams:
                return False, f"GLOBAL_CAP_EXCEEDED: Active streams ({len(self.active_streams)}) reached limit ({self.max_global_streams})"
            if self.streams_by_ip[client_ip] >= self.max_per_ip:
                return False, f"PER_IP_CAP_EXCEEDED: IP {client_ip} has {self.streams_by_ip[client_ip]} streams (limit is {self.max_per_ip})"
            self.active_streams.add(stream_id)
            self.streams_by_ip[client_ip] += 1
            return True, None

    async def release(self, stream_id: str, client_ip: str):
        async with self._lock:
            self.active_streams.discard(stream_id)
            if client_ip in self.streams_by_ip:
                self.streams_by_ip[client_ip] = max(0, self.streams_by_ip[client_ip] - 1)
                if self.streams_by_ip[client_ip] == 0:
                    del self.streams_by_ip[client_ip]

    def get_stats(self) -> dict:
        return {
            "active_streams": len(self.active_streams),
            "unique_ips": len(self.streams_by_ip),
            "max_global": self.max_global_streams,
            "max_per_ip": self.max_per_ip
        }


# Global connection manager instance
connection_manager = StreamConnectionManager()

# stream_id -> (writer, peer certificate serial hex) for CRL-driven severing
live_connections: Dict[str, Tuple[asyncio.StreamWriter, str]] = {}


class CRLEnforcer:
    """Loads the camera CRL into the gateway TLS context and hot-reloads it.

    A revoked camera is refused at its next handshake, and any session it already
    has open is closed as soon as the new CRL is seen (polling interval
    ``AEGIS_CRL_POLL_S``, default 2 s). If the CRL expires, OpenSSL refuses every
    camera: fail-closed, re-issue the CRL before its nextUpdate.
    """

    def __init__(self, path: str, poll_s: float = 2.0):
        self.path = path
        self.poll_s = poll_s
        self._mtime: Optional[float] = None
        self.revoked_serials: Set[str] = set()

    def load(self, context: ssl.SSLContext) -> bool:
        try:
            mtime = os.path.getmtime(self.path)
        except OSError:
            return False
        if self._mtime == mtime:
            return False
        context.load_verify_locations(cafile=self.path)
        context.verify_flags |= ssl.VERIFY_CRL_CHECK_LEAF
        self._mtime = mtime
        try:
            from cryptography import x509 as _x509

            with open(self.path, "rb") as _crl_fh:
                crl_bytes = _crl_fh.read()
            crl = _x509.load_pem_x509_crl(crl_bytes)
            self.revoked_serials = {f"{r.serial_number:x}" for r in crl}
        except Exception as exc:
            logger.warning(f"CRL parsed by OpenSSL but not by cryptography: {exc}")
        print(f"[AEGIS GATEWAY] CRL loaded from {self.path} ({len(self.revoked_serials)} revoked camera certificates)")
        return True

    async def watch(self, context: ssl.SSLContext) -> None:
        while True:
            await asyncio.sleep(self.poll_s)
            try:
                if self.load(context):
                    for sid, (w, serial) in list(live_connections.items()):
                        if serial and serial in self.revoked_serials:
                            print(f"[!] REVOKED CERTIFICATE: closing live session {sid} (serial {serial})")
                            try:
                                w.close()
                            except Exception:
                                pass
            except Exception as exc:
                logger.error(f"CRL reload failed: {exc}")


class LiveHashChainValidator:
    """
    A live streaming adaptation of the offline FrameHashChain.
    It recalculates the cryptographic chain on the fly.
    """
    def __init__(self, genesis: Optional[str] = None):
        # genesis is session-bound when AEGIS_SESSION_BINDING=enforce (anti cross-session replay)
        self.current_hash = genesis or hashlib.sha256(b"AEGIS_GENESIS").hexdigest()

    def validate_frame(self, frame_bytes: bytes, expected_hash: str) -> bool:
        hasher = hashlib.sha256()
        hasher.update(self.current_hash.encode('utf-8'))
        hasher.update(frame_bytes)
        new_hash = hasher.hexdigest()
        
        if new_hash != expected_hash:
            return False
            
        self.current_hash = new_hash
        return True


async def handle_camera_stream(reader: asyncio.StreamReader, writer: asyncio.StreamWriter):
    """
    Handles a live incoming camera stream with complete DoS protections:
    1. Global & per-IP connection count caps
    2. Idle inactivity timeouts (anti-Slowloris)
    3. Token-bucket frame-rate backpressure
    4. Cryptographic hash-chain and sequence verification
    """
    peer_info = writer.get_extra_info('peername')
    client_ip = peer_info[0] if peer_info else "unknown"
    client_port = peer_info[1] if peer_info else 0
    stream_id = f"{client_ip}:{client_port}"

    # DoS Defense 1: Enforce connection-count caps
    allowed, reject_reason = await connection_manager.acquire(stream_id, client_ip)
    if not allowed:
        print(f"[!] DoS DEFENSE: Shedding load from {stream_id} -> {reject_reason}")
        try:
            reject_msg = json.dumps({"status": "rejected", "error": reject_reason}) + "\n"
            writer.write(reject_msg.encode('utf-8'))
            await writer.drain()
        except Exception:
            pass
        try:
            writer.close()
            await writer.wait_closed()
        except Exception:
            pass
        return

    peer_cert = writer.get_extra_info('peercert')
    camera_id = "Unknown"
    if peer_cert:
        camera_id = dict(x[0] for x in peer_cert.get('subject', [])).get('commonName', 'Unknown')
    print(f"\n[+] SECURE CONNECTION: {camera_id} ({stream_id}) authenticated via mTLS.")

    # Initialize validators and DoS rate limiter for this stream
    stream_validator = StreamValidator(fps=STREAM_EXPECTED_FPS)
    # Session binding (Week 11 Task 6): fresh nonce -> session-bound chain genesis,
    # plus absolute-clock checks, so a recording from another session cannot replay.
    session_genesis_hash = None
    clock_check = None
    if SESSION_BINDING == "enforce":
        hello, session_genesis_hash = new_session_hello(camera_id)
        clock_check = ClockCheck(max_skew_ms=MAX_CLOCK_SKEW_MS)
        try:
            writer.write((json.dumps(hello) + "\n").encode("utf-8"))
            await writer.drain()
        except Exception:
            pass
    peer_serial = (peer_cert or {}).get("serialNumber", "").lower().lstrip("0")
    live_connections[stream_id] = (writer, peer_serial)
    hash_validator = LiveHashChainValidator(genesis=session_genesis_hash)
    prnu_validator = LivePRNUValidator(
        level=2,
        wavelet="db4",
        pce_threshold=PRNU_PCE_THRESHOLD,
        check_interval=PRNU_CHECK_INTERVAL,
        bootstrap_frames=PRNU_BOOTSTRAP_FRAMES,
        target_shape=(240, 320)
    )
    enrolled_base = get_camera_baseline(camera_id)
    if enrolled_base is not None:
        prnu_validator.enroll_baseline(camera_id, enrolled_base)

    rate_limiter = StreamRateLimiter(max_fps=MAX_STREAM_FPS, burst_capacity=BURST_CAPACITY)
    fusion_engine = FeedFusionEngine()
    q_ctrl = quarantine_registry.get_or_create(
        camera_id,
        evidence_vault=evidence_vault,
        alert_router=alert_router,
    )
    inference_stage = None
    inference_init_error = None
    if LIVE_INFERENCE_ENABLED:
        try:
            inference_stage = await asyncio.to_thread(LiveInferenceStage)
        except Exception as inf_err:
            inference_init_error = str(inf_err)
            logger.error(f"Live inference stage unavailable for {camera_id}: {inf_err}")

    try:
        while True:
            # DoS Defense 2: Anti-Slowloris Idle Inactivity Timeout
            try:
                line = await asyncio.wait_for(reader.readline(), timeout=STREAM_IDLE_TIMEOUT)
            except asyncio.TimeoutError:
                print(f"[!] IDLE TIMEOUT: {camera_id} ({stream_id}) inactive for > {STREAM_IDLE_TIMEOUT}s. Dropping connection.")
                break

            if not line:
                break

            # DoS Defense 3: Token-Bucket High-Frequency Flood Limiter
            if not rate_limiter.allow_frame():
                if AEGIS_SECURITY_PROFILE == "prod":
                    print(f"[!] DoS DEFENSE: Frame flood detected on {camera_id} (exceeded {MAX_STREAM_FPS} fps cap). Shedding connection.")
                    await telemetry_hub.broadcast({
                        "timestamp": time.time(),
                        "camera_id": camera_id,
                        "seq": -1,
                        "status": "COMPROMISED",
                        "threat_type": "FRAME_FLOOD",
                        "profile": "prod",
                        "action": "SOCKET_SEVERED",
                        "detail": f"Frame rate exceeded {MAX_STREAM_FPS} FPS cap"
                    })
                    break
                else:
                    print(f"[*] DEV AUDIT: Frame rate alert on {camera_id} (exceeded {MAX_STREAM_FPS} fps cap). Passing through in dev mode.")
                    await telemetry_hub.broadcast({
                        "timestamp": time.time(),
                        "camera_id": camera_id,
                        "seq": -1,
                        "status": "AUDIT_WARNING",
                        "threat_type": "FRAME_FLOOD",
                        "profile": "dev",
                        "action": "AUDIT_LOGGED",
                        "detail": f"Frame rate alert (exceeded {MAX_STREAM_FPS} FPS cap)"
                    })

            t_frame_start = time.perf_counter()
            try:
                payload = json.loads(line.decode('utf-8'))
                seq = payload['sequence_number']
                ts = payload['timestamp_ms']
                frame_hex = payload['frame_data']
                expected_hash = payload['hash']
                
                frame_bytes = bytes.fromhex(frame_hex)
            except Exception as e:
                print(f"[-] Malformed payload from {camera_id}: {e}")
                break

            # 0. Absolute clock check (bound sessions only): camera clock skew or a
            #    time-shifted replay. Integrity failure -> never AUTHENTIC.
            if clock_check is not None:
                skew_ms = clock_check.violation(ts)
                if skew_ms is not None:
                    detail = f"Camera timestamp off by {skew_ms:+d} ms (> {MAX_CLOCK_SKEW_MS} ms) at seq {seq}"
                    action = "SOCKET_SEVERED" if AEGIS_SECURITY_PROFILE == "prod" else "AUDIT_LOGGED"
                    print(f"[!] CLOCK SKEW on {camera_id}: {detail}")
                    await telemetry_hub.broadcast({
                        "timestamp": time.time(), "camera_id": camera_id, "seq": seq,
                        "status": "COMPROMISED" if action == "SOCKET_SEVERED" else "AUDIT_WARNING",
                        "threat_type": "CLOCK_SKEW", "profile": AEGIS_SECURITY_PROFILE,
                        "action": action, "detail": detail, "verdict": "INTEGRITY_UNKNOWN",
                    })
                    if live_metrics.enabled:
                        live_metrics.record(stream_id, {"stream": stream_id, "seq": seq, "event": "CLOCK_SKEW",
                                                        "skew_ms": skew_ms, "camera": camera_id})
                    # Week 12 drill DR-3: skew was cut and shown on the HUD but never reached
                    # the SIEM or the vault. Preserve the frame and route an alert like any
                    # other integrity failure (verdict INTEGRITY_UNKNOWN, never AUTHENTIC).
                    skew_incident_id = None
                    try:
                        inc = await asyncio.to_thread(
                            evidence_vault.store_incident,
                            camera_id=camera_id, threat_type="CLOCK_SKEW", sequence_number=seq,
                            timestamp_ms=ts, primary_frame_bytes=frame_bytes,
                            telemetry={"skew_ms": skew_ms, "max_skew_ms": MAX_CLOCK_SKEW_MS},
                            reasoning_narrative=detail,
                            severity="CRITICAL" if action == "SOCKET_SEVERED" else "WARNING",
                            width=payload.get("width"), height=payload.get("height"),
                        )
                        skew_incident_id = inc.incident_id
                    except Exception as vault_err:
                        logger.warning(f"Vault storage failed for CLOCK_SKEW on {camera_id}: {vault_err}")
                    if alert_router:
                        try:
                            alert_router.build_and_route_alert(
                                verdict="INTEGRITY_UNKNOWN", combined_score=1.0, integrity_ok=False,
                                camera_metadata={"camera_id": camera_id, "ip_address": client_ip},
                                evidence_bundle={
                                    "forensic_hash": expected_hash, "frame_sequence_range": [seq, seq],
                                    "broken_at_sequence": seq, "technical_detail": detail,
                                    "vault_incident_id": skew_incident_id,
                                },
                                threat_classification="STREAM_CLOCK_SKEW",
                            )
                        except Exception as route_err:
                            logger.error(f"Alert routing failed for CLOCK_SKEW on {camera_id}: {route_err}")
                    await asyncio.to_thread(
                        q_ctrl.trigger_quarantine,
                        AttackTrigger.REPLAY,
                        seq,
                        ts,
                        frame_bytes,
                        telemetry={"skew_ms": skew_ms, "max_skew_ms": MAX_CLOCK_SKEW_MS, "threat_type": "CLOCK_SKEW"},
                        detail=detail,
                        width=payload.get("width"),
                        height=payload.get("height"),
                        client_ip=client_ip,
                        forensic_hash=expected_hash,
                        existing_incident_id=skew_incident_id or "handled",
                    )
                    if action == "SOCKET_SEVERED" and not QUARANTINE_KEEP_SOCKET:
                        break
                    continue

            # 1. Validate Timestamp and Sequence (Catch Replay/Drop attacks)
            anomalies = stream_validator.check(seq, ts)
            if anomalies:
                anomaly_details = [f"{a.kind}: {a.detail}" for a in anomalies]
                incident_id = None
                try:
                    inc = await asyncio.to_thread(
                        evidence_vault.store_incident,
                        camera_id=camera_id,
                        threat_type="SEQUENCE_ANOMALY",
                        sequence_number=seq,
                        timestamp_ms=ts,
                        primary_frame_bytes=frame_bytes,
                        telemetry={"anomalies": anomaly_details},
                        reasoning_narrative=f"Sequence anomaly detected: {'; '.join(anomaly_details)}",
                        severity="CRITICAL" if AEGIS_SECURITY_PROFILE == "prod" else "WARNING",
                        width=payload.get("width"),
                        height=payload.get("height"),
                    )
                    incident_id = inc.incident_id
                except Exception as vault_err:
                    logger.warning(f"Vault storage failed for SEQUENCE_ANOMALY on {camera_id}: {vault_err}")
                if alert_router:
                    try:
                        alert_router.build_and_route_alert(
                            verdict="INTEGRITY_UNKNOWN",
                            combined_score=1.0,
                            integrity_ok=False,
                            camera_metadata={"camera_id": camera_id, "ip_address": client_ip if 'client_ip' in locals() else "127.0.0.1"},
                            evidence_bundle={
                                "forensic_hash": expected_hash,
                                "frame_sequence_range": [seq, seq],
                                "broken_at_sequence": seq,
                                "technical_detail": f"Sequence anomaly detected: {'; '.join(anomaly_details)}",
                                "vault_incident_id": incident_id,
                            },
                            threat_classification="STREAM_SEQUENCE_GAP",
                        )
                    except Exception as route_err:
                        pass

                await asyncio.to_thread(
                    q_ctrl.trigger_quarantine,
                    AttackTrigger.REPLAY,
                    seq,
                    ts,
                    frame_bytes,
                    telemetry={"anomalies": anomaly_details, "threat_type": "SEQUENCE_ANOMALY"},
                    detail=f"Sequence anomaly detected: {'; '.join(anomaly_details)}",
                    width=payload.get("width"),
                    height=payload.get("height"),
                    client_ip=client_ip if "client_ip" in locals() else "127.0.0.1",
                    forensic_hash=expected_hash,
                    existing_incident_id=incident_id or "handled",
                )

                if AEGIS_SECURITY_PROFILE == "prod":
                    print(f"[!] INTEGRITY COMPROMISED (Network Attack) on {camera_id}:")
                    for a in anomalies:
                        print(f"    -> {a.kind}: {a.detail}")
                    action_lbl = "STREAM_QUARANTINED" if QUARANTINE_KEEP_SOCKET else "SOCKET_SEVERED"
                    if not QUARANTINE_KEEP_SOCKET:
                        print(f"[*] SEVERING CONNECTION to {camera_id}")
                    await telemetry_hub.broadcast({
                        "timestamp": time.time(),
                        "camera_id": camera_id,
                        "seq": seq,
                        "status": "COMPROMISED",
                        "threat_type": "SEQUENCE_ANOMALY",
                        "profile": "prod",
                        "action": action_lbl,
                        "quarantine_state": q_ctrl.state.value,
                        "quarantined": q_ctrl.is_quarantined,
                        "detail": "; ".join(anomaly_details),
                        "incident_id": incident_id,
                    })
                    if not QUARANTINE_KEEP_SOCKET:
                        break  # Drop connection instantly in prod mode
                    continue
                else:
                    print(f"[*] DEV AUDIT: Sequence anomaly on {camera_id} at seq {seq} ({'; '.join(anomaly_details)}). Passing through in dev mode.")
                    await telemetry_hub.broadcast({
                        "timestamp": time.time(),
                        "camera_id": camera_id,
                        "seq": seq,
                        "status": "AUDIT_WARNING",
                        "threat_type": "SEQUENCE_ANOMALY",
                        "profile": "dev",
                        "action": "AUDIT_LOGGED",
                        "quarantine_state": q_ctrl.state.value,
                        "quarantined": q_ctrl.is_quarantined,
                        "detail": "; ".join(anomaly_details),
                        "incident_id": incident_id,
                    })
                    if QUARANTINE_KEEP_SOCKET:
                        continue
                
            # 2. Validate Cryptographic Hash Chain (Catch Deepfake Splicing)
            if not hash_validator.validate_frame(frame_bytes, expected_hash):
                incident_id = None
                try:
                    inc = await asyncio.to_thread(
                        evidence_vault.store_incident,
                        camera_id=camera_id,
                        threat_type="HASH_CHAIN_BREAK",
                        sequence_number=seq,
                        timestamp_ms=ts,
                        primary_frame_bytes=frame_bytes,
                        telemetry={
                            "expected_hash": expected_hash,
                            "calculated_hash": hash_validator.current_hash,
                        },
                        reasoning_narrative=f"Cryptographic hash chain broken at sequence #{seq}. Calculated hash differs from client expected hash.",
                        severity="CRITICAL" if AEGIS_SECURITY_PROFILE == "prod" else "WARNING",
                        width=payload.get("width"),
                        height=payload.get("height"),
                    )
                    incident_id = inc.incident_id
                except Exception as vault_err:
                    logger.warning(f"Vault storage failed for HASH_CHAIN_BREAK on {camera_id}: {vault_err}")
                if alert_router:
                    try:
                        alert_router.build_and_route_alert(
                            verdict="INTEGRITY_UNKNOWN",
                            combined_score=1.0,
                            integrity_ok=False,
                            camera_metadata={"camera_id": camera_id, "ip_address": client_ip if 'client_ip' in locals() else "127.0.0.1"},
                            evidence_bundle={
                                "forensic_hash": expected_hash,
                                "frame_sequence_range": [seq, seq],
                                "broken_at_sequence": seq,
                                "technical_detail": f"Cryptographic hash chain broken at sequence #{seq}. Expected {expected_hash[:16]}... != calculated {hash_validator.current_hash[:16]}...",
                                "vault_incident_id": incident_id,
                            },
                            threat_classification="CRYPTOGRAPHIC_HASH_MISMATCH",
                        )
                    except Exception as route_err:
                        pass

                await asyncio.to_thread(
                    q_ctrl.trigger_quarantine,
                    AttackTrigger.HASH_CHAIN_BREAK,
                    seq,
                    ts,
                    frame_bytes,
                    telemetry={
                        "expected_hash": expected_hash,
                        "calculated_hash": hash_validator.current_hash,
                    },
                    detail=f"Cryptographic hash chain broken at sequence #{seq}.",
                    width=payload.get("width"),
                    height=payload.get("height"),
                    client_ip=client_ip if "client_ip" in locals() else "127.0.0.1",
                    forensic_hash=expected_hash,
                    existing_incident_id=incident_id or "handled",
                )

                if AEGIS_SECURITY_PROFILE == "prod":
                    print(f"[!] INTEGRITY COMPROMISED (Splicing Attack) on {camera_id}: Hash mismatch at seq {seq}")
                    print(f"[*] Expected Hash: {expected_hash}")
                    print(f"[*] Server Calculated Hash (from client frame): {hash_validator.current_hash}")
                    action_lbl = "STREAM_QUARANTINED" if QUARANTINE_KEEP_SOCKET else "SOCKET_SEVERED"
                    if not QUARANTINE_KEEP_SOCKET:
                        print(f"[*] SEVERING CONNECTION to {camera_id}")
                    await telemetry_hub.broadcast({
                        "timestamp": time.time(),
                        "camera_id": camera_id,
                        "seq": seq,
                        "hash": expected_hash,
                        "calculated_hash": hash_validator.current_hash,
                        "status": "COMPROMISED",
                        "threat_type": "HASH_CHAIN_BREAK",
                        "profile": "prod",
                        "action": action_lbl,
                        "quarantine_state": q_ctrl.state.value,
                        "quarantined": q_ctrl.is_quarantined,
                        "detail": f"Cryptographic hash chain broken at seq {seq}",
                        "incident_id": incident_id,
                    })
                    if not QUARANTINE_KEEP_SOCKET:
                        break  # Drop connection instantly in prod mode
                    continue
                else:
                    print(f"[*] DEV AUDIT: Hash mismatch on {camera_id} at seq {seq}. Passing through in dev mode.")
                    await telemetry_hub.broadcast({
                        "timestamp": time.time(),
                        "camera_id": camera_id,
                        "seq": seq,
                        "hash": expected_hash,
                        "calculated_hash": hash_validator.current_hash,
                        "status": "AUDIT_WARNING",
                        "threat_type": "HASH_CHAIN_BREAK",
                        "profile": "dev",
                        "action": "AUDIT_LOGGED",
                        "quarantine_state": q_ctrl.state.value,
                        "quarantined": q_ctrl.is_quarantined,
                        "detail": f"Cryptographic hash chain broken at seq {seq}",
                        "incident_id": incident_id,
                    })
                    if QUARANTINE_KEEP_SOCKET:
                        continue

            # 3. Validate Physical Sensor PRNU Fingerprint (Catch AI Generative Media & Foreign Sensor Injections)
            width = payload.get('width')
            height = payload.get('height')
            is_prnu_valid, pce, prnu_msg = await asyncio.to_thread(
                prnu_validator.verify_frame, camera_id, frame_bytes, seq, width, height
            )
            if not is_prnu_valid:
                incident_id = None
                try:
                    inc = await asyncio.to_thread(
                        evidence_vault.store_incident,
                        camera_id=camera_id,
                        threat_type="PRNU_SENSOR_MISMATCH",
                        sequence_number=seq,
                        timestamp_ms=ts,
                        primary_frame_bytes=frame_bytes,
                        telemetry={
                            "prnu_pce": round(pce, 2),
                            "prnu_threshold": PRNU_PCE_THRESHOLD,
                            "hash": expected_hash,
                        },
                        reasoning_narrative=f"Hardware PRNU sensor mismatch: {prnu_msg}",
                        severity="CRITICAL" if AEGIS_SECURITY_PROFILE == "prod" else "WARNING",
                        width=width,
                        height=height,
                    )
                    incident_id = inc.incident_id
                except Exception as vault_err:
                    logger.warning(f"Vault storage failed for PRNU_SENSOR_MISMATCH on {camera_id}: {vault_err}")
                if alert_router:
                    try:
                        alert_router.build_and_route_alert(
                            verdict="INTEGRITY_UNKNOWN",
                            combined_score=1.0,
                            integrity_ok=False,
                            camera_metadata={"camera_id": camera_id, "ip_address": client_ip if 'client_ip' in locals() else "127.0.0.1"},
                            evidence_bundle={
                                "forensic_hash": expected_hash,
                                "frame_sequence_range": [seq, seq],
                                "pce_score": round(pce, 2),
                                "pce_threshold": PRNU_PCE_THRESHOLD,
                                "broken_at_sequence": seq,
                                "technical_detail": f"Hardware PRNU sensor mismatch: {prnu_msg}",
                                "vault_incident_id": incident_id,
                            },
                            threat_classification="PRNU_SENSOR_MISMATCH",
                        )
                    except Exception as route_err:
                        pass

                await asyncio.to_thread(
                    q_ctrl.trigger_quarantine,
                    AttackTrigger.PRNU_SPLICE,
                    seq,
                    ts,
                    frame_bytes,
                    telemetry={"prnu_pce": round(pce, 2), "prnu_threshold": PRNU_PCE_THRESHOLD, "hash": expected_hash},
                    detail=f"Hardware PRNU sensor mismatch: {prnu_msg}",
                    width=width,
                    height=height,
                    client_ip=client_ip if "client_ip" in locals() else "127.0.0.1",
                    forensic_hash=expected_hash,
                    existing_incident_id=incident_id or "handled",
                )

                if AEGIS_SECURITY_PROFILE == "prod":
                    print(f"[!] INTEGRITY COMPROMISED (Hardware Sensor Mismatch / PRNU Splice) on {camera_id}:")
                    print(f"    -> {prnu_msg}")
                    action_lbl = "STREAM_QUARANTINED" if QUARANTINE_KEEP_SOCKET else "SOCKET_SEVERED"
                    if not QUARANTINE_KEEP_SOCKET:
                        print(f"[*] SEVERING CONNECTION to {camera_id}")
                    await telemetry_hub.broadcast({
                        "timestamp": time.time(),
                        "camera_id": camera_id,
                        "seq": seq,
                        "hash": expected_hash,
                        "prnu_pce": round(pce, 2),
                        "status": "COMPROMISED",
                        "threat_type": "PRNU_SENSOR_MISMATCH",
                        "profile": "prod",
                        "action": action_lbl,
                        "quarantine_state": q_ctrl.state.value,
                        "quarantined": q_ctrl.is_quarantined,
                        "detail": prnu_msg,
                        "incident_id": incident_id,
                    })
                    if not QUARANTINE_KEEP_SOCKET:
                        break  # Drop connection instantly in prod mode
                    continue
                else:
                    print(f"[*] DEV AUDIT: PRNU sensor mismatch on {camera_id} at seq {seq} (PCE={pce:.2f}). Passing through in dev mode.")
                    await telemetry_hub.broadcast({
                        "timestamp": time.time(),
                        "camera_id": camera_id,
                        "seq": seq,
                        "hash": expected_hash,
                        "prnu_pce": round(pce, 2),
                        "status": "AUDIT_WARNING",
                        "threat_type": "PRNU_SENSOR_MISMATCH",
                        "profile": "dev",
                        "action": "AUDIT_LOGGED",
                        "quarantine_state": q_ctrl.state.value,
                        "quarantined": q_ctrl.is_quarantined,
                        "detail": prnu_msg,
                        "incident_id": incident_id,
                    })
                    if QUARANTINE_KEEP_SOCKET:
                        continue
            else:
                # AI content verification: enabled by default; refuse AUTHENTIC /
                # content_verified=True whenever inference is unloaded, errored, or overridden.
                inference = None
                content_verified = False
                ai_score: Optional[float] = None
                combined_score: Optional[float] = None
                integrity_score = 0.0
                verdict = "INTEGRITY_ONLY"
                ai_source = "disabled_override"
                inf_err_msg: Optional[str] = inference_init_error

                if not LIVE_INFERENCE_ENABLED:
                    reason = LIVE_INFERENCE_OVERRIDE_REASON or "override"
                    detail_msg = f"Frame {seq} integrity verified ONLY (AI inference disabled: {reason})"
                elif inference_stage is None:
                    verdict = "INTEGRITY_UNKNOWN"
                    combined_score = 1.0
                    ai_source = "inference_error"
                    detail_msg = f"Frame {seq} content verification failed: {inf_err_msg or 'model_not_loaded'}"
                else:
                    try:
                        inference = await asyncio.to_thread(inference_stage.process, frame_bytes, width, height)
                        if inference.error:
                            inf_err_msg = inference.error
                            verdict = "INTEGRITY_UNKNOWN"
                            combined_score = 1.0
                            ai_source = "inference_error"
                            detail_msg = f"Frame {seq} content verification failed: {inference.error}"
                        else:
                            fused = fusion_engine.fuse(
                                hash_chain_ok=True,
                                integrity_anomalies=[],
                                prnu_ok=True,
                                prnu_pce=pce if pce > 0 else 100.0,
                                ai_score=inference.ai_score,
                            )
                            ai_score = inference.ai_score
                            combined_score = fused.combined_score
                            integrity_score = fused.integrity_score
                            content_verified = not inference.warming_up
                            verdict = fused.verdict
                            if inference.warming_up and verdict == "AUTHENTIC":
                                verdict = "UNCERTAIN"
                            ai_source = "edge_inference"
                            state_lbl = "content verified" if content_verified else "AI warming up"
                            detail_msg = f"Frame {seq} verified ({state_lbl}, Verdict: {verdict})"
                    except Exception as inf_err:
                        inf_err_msg = str(inf_err)
                        logger.warning(f"Live inference failed on {camera_id} seq {seq}: {inf_err}")
                        verdict = "INTEGRITY_UNKNOWN"
                        combined_score = 1.0
                        ai_source = "inference_error"
                        detail_msg = f"Frame {seq} content verification failed: {inf_err}"

                df_incident_id: Optional[str] = None
                if verdict == "SYNTHETIC":
                    df_res = await asyncio.to_thread(
                        q_ctrl.trigger_quarantine,
                        AttackTrigger.DEEPFAKE_BREACH,
                        seq,
                        ts,
                        frame_bytes,
                        telemetry={
                            "ai_score": ai_score,
                            "combined_score": combined_score,
                            "spatial": inference.spatial_score if inference is not None else None,
                            "rppg": inference.rppg_score if inference is not None else None,
                            "prnu_pce": round(pce, 2) if pce > 0 else 0.0,
                        },
                        detail=f"Deepfake breach detected at seq {seq} (ai_score={ai_score})",
                        width=width,
                        height=height,
                        client_ip=client_ip if "client_ip" in locals() else "127.0.0.1",
                        forensic_hash=expected_hash,
                    )
                    df_incident_id = df_res.get("incident_id")
                elif verdict == "AUTHENTIC" and content_verified:
                    q_ctrl.record_authentic_frame(
                        seq,
                        ts,
                        frame_bytes,
                        width=width,
                        height=height,
                        chain_hash=expected_hash,
                        verification=FrameVerificationResult(
                            hash_chain_ok=True,
                            timestamp_ok=True,
                            prnu_ok=True,
                            content_verified=content_verified,
                            verdict=verdict,
                            content_score=ai_score,
                            prnu_pce=pce if pce > 0 else None,
                            combined_score=combined_score,
                            model_version=getattr(inference, "model_version", None),
                        ),
                    )
                elif verdict == "UNCERTAIN":
                    q_ctrl.record_warmup_frame(
                        seq,
                        ts,
                        frame_bytes,
                        width=width,
                        height=height,
                    )

                proc_ms = (time.perf_counter() - t_frame_start) * 1000.0
                if verdict == "SYNTHETIC":
                    print(f"[!] DEEPFAKE BREACH on {camera_id} at seq {seq} (ai_score={ai_score}, {proc_ms:.1f}ms) -> STREAM_QUARANTINED.")
                elif pce > 0:
                    print(f"[OK] Frame {seq} verified (Cryptographic Hash + Sensor PCE={pce:.2f}, {proc_ms:.1f}ms) from {camera_id}.")
                else:
                    print(f"[OK] Frame {seq} mathematically verified ({proc_ms:.1f}ms) from {camera_id}.")
                if live_metrics.enabled:
                    sent_at = payload.get("sent_at")
                    done_at = time.time()
                    row = {
                        "stream": stream_id,
                        "seq": seq,
                        "done_at": round(done_at, 4),
                        "proc_ms": round(proc_ms, 3),
                        "e2e_ms": round((done_at - float(sent_at)) * 1000.0, 3) if isinstance(sent_at, (int, float)) else None,
                        "ai_score": ai_score,
                        "content_verified": content_verified,
                        "verdict": verdict,
                        "prnu_pce": round(pce, 2),
                    }
                    if inference is not None:
                        row.update({
                            "window_ran": inference.window_ran,
                            "model_ms": inference.model_ms,
                            "infer_ms": inference.total_ms,
                            "face_ms": inference.face_ms,
                            "face": inference.face_detected,
                            "spatial": inference.spatial_score,
                            "rppg": inference.rppg_score,
                            "rppg_status": inference.rppg_status,
                        })
                    live_metrics.record(stream_id, row)
                event_payload = {
                    "timestamp": time.time(),
                    "camera_id": camera_id,
                    "seq": seq,
                    "hash": expected_hash,
                    "prnu_pce": round(pce, 2) if pce > 0 else 0.0,
                    "status": "COMPROMISED" if verdict == "SYNTHETIC" else "VALID",
                    "verdict": verdict,
                    "content_verified": content_verified,
                    "combined_score": combined_score,
                    "integrity_score": integrity_score,
                    "integrity_ok": verdict != "INTEGRITY_UNKNOWN",
                    "profile": AEGIS_SECURITY_PROFILE,
                    "action": "STREAM_QUARANTINED" if verdict == "SYNTHETIC" else "FORWARDED",
                    "quarantine_state": q_ctrl.state.value,
                    "quarantined": q_ctrl.is_quarantined,
                    "detail": detail_msg,
                    "processing_ms": round(proc_ms, 2),
                    "ai_score": ai_score,
                    "ai_source": ai_source,
                    "inference": inference.to_dict() if inference is not None else None,
                }
                if verdict == "SYNTHETIC":
                    event_payload["threat_type"] = "DEEPFAKE_BREACH"
                    event_payload["incident_id"] = df_incident_id
                await telemetry_hub.broadcast(event_payload)
            
    except Exception as e:
        print(f"[-] Connection error with {camera_id}: {e}")
    finally:
        live_connections.pop(stream_id, None)
        if inference_stage is not None:
            inference_stage.close()
        live_metrics.forget(stream_id)
        await connection_manager.release(stream_id, client_ip)
        print(f"[-] Closed connection to {camera_id} ({stream_id}). Active streams remaining: {len(connection_manager.active_streams)}")
        try:
            writer.close()
            await writer.wait_closed()
        except Exception:
            pass


def initialize_live_inference() -> LiveInferenceStatus:
    """Validates live-inference policy and executes fail-loud startup self-test."""
    global LIVE_INFERENCE_ENABLED, LIVE_INFERENCE_OVERRIDE_REASON, LIVE_INFERENCE_STATUS

    cfg = parse_live_inference_env({**os.environ, "AEGIS_SECURITY_PROFILE": AEGIS_SECURITY_PROFILE})
    LIVE_INFERENCE_ENABLED = cfg.enabled
    LIVE_INFERENCE_OVERRIDE_REASON = cfg.override_reason

    if not cfg.config_valid:
        status = LiveInferenceStatus(
            enabled=False,
            loaded=False,
            mode="failed",
            override_reason=cfg.override_reason,
            self_test_passed=False,
            error=cfg.error,
        )
        LIVE_INFERENCE_STATUS = status
        telemetry_hub.set_inference_state(status.to_dict())
        print(f"FATAL: {cfg.error}", file=sys.stderr)
        sys.exit(1)

    if not cfg.enabled:
        status = LiveInferenceStatus(
            enabled=False,
            loaded=False,
            mode="integrity_only_override",
            override_reason=cfg.override_reason,
            self_test_passed=False,
            error=None,
        )
        LIVE_INFERENCE_STATUS = status
        telemetry_hub.set_inference_state(status.to_dict())
        logger.warning(
            "[AUDIT] Live AI inference disabled via explicit override (reason=%s); "
            "gateway will NOT emit AUTHENTIC/content_verified verdicts.",
            cfg.override_reason,
        )
        print(f"[AEGIS GATEWAY] AUDIT OVERRIDE: Live AI inference disabled (reason={cfg.override_reason}); content_verified=False.")
        return status

    try:
        status = run_startup_self_test()
    except Exception as exc:
        status = LiveInferenceStatus(
            enabled=True,
            loaded=False,
            mode="failed",
            model_path=str(os.environ.get("AEGIS_EDGE_MODEL_PATH") or ""),
            self_test_passed=False,
            error=str(exc),
        )
        LIVE_INFERENCE_STATUS = status
        telemetry_hub.set_inference_state(status.to_dict())
        print(f"FATAL: Live AI inference startup self-test failed: {exc}", file=sys.stderr)
        sys.exit(1)

    LIVE_INFERENCE_STATUS = status
    telemetry_hub.set_inference_state(status.to_dict())
    print(
        f"[AEGIS GATEWAY] Live AI Inference ACTIVE: {status.model_version} "
        f"(sha256={status.model_sha256[:12]}..., self_test=PASS)"
    )
    return status


async def start_server():
    dump_path = os.environ.get("AEGIS_TRACEMALLOC_DUMP_PATH", "").strip()
    if dump_path:
        import tracemalloc
        if not tracemalloc.is_tracing():
            tracemalloc.start(10)

    initialize_live_inference()

    cert_dir = os.path.join(os.path.dirname(__file__), '..', '..', 'transport', 'certs')
    server_cert = os.path.join(cert_dir, 'server.crt')
    server_key = os.path.join(cert_dir, 'server.key')
    client_ca = os.path.join(cert_dir, 'ca.crt')

    if not os.path.exists(server_cert):
        print(f"[AEGIS GATEWAY] Certificates not found in {cert_dir}. Auto-generating mTLS PKI...")
        try:
            import subprocess
            gen_script = os.path.abspath(os.path.join(os.path.dirname(__file__), '..', '..', 'transport', 'generate_certs.py'))
            subprocess.run([sys.executable, gen_script], check=True)
        except Exception as cert_err:
            print(f"FATAL: Failed to auto-generate certificates in {cert_dir}: {cert_err}")
            sys.exit(1)

    # Configure mTLS context based on active security profile
    context = ssl.create_default_context(ssl.Purpose.CLIENT_AUTH)
    if AEGIS_SECURITY_PROFILE == "prod":
        context.verify_mode = ssl.CERT_REQUIRED
        # Month 3 pen-test PT3-L01: the design (device_authentication_design.md) specifies
        # mTLS 1.3; create_default_context() alone still negotiates TLS 1.2.
        context.minimum_version = ssl.TLSVersion.TLSv1_3
    else:
        context.verify_mode = ssl.CERT_OPTIONAL

    context.load_cert_chain(certfile=server_cert, keyfile=server_key)
    context.load_verify_locations(cafile=client_ca)
    crl_enforcer = CRLEnforcer(
        os.environ.get("AEGIS_CRL_PATH") or os.path.join(cert_dir, "crl.pem"),
        poll_s=float(os.environ.get("AEGIS_CRL_POLL_S", "2.0")),
    )
    if crl_enforcer.load(context):
        print("[AEGIS GATEWAY] Camera revocation enforced (VERIFY_CRL_CHECK_LEAF).")
    else:
        print("[AEGIS GATEWAY] WARNING: no camera CRL found; revoked cameras would still be accepted.")
    crl_task = asyncio.create_task(crl_enforcer.watch(context))
    print(f"[AEGIS GATEWAY] Session binding: {SESSION_BINDING} (max clock skew {MAX_CLOCK_SKEW_MS} ms)")

    server = await asyncio.start_server(
        handle_camera_stream, HOST, PORT, ssl=context, limit=1024 * 1024 * 10 # 10 MB limit for huge frame payloads
    )

    # Pre-load enrolled camera PRNU baselines
    baselines_dir = os.path.join(os.path.dirname(__file__), '..', '..', 'forensics', 'baselines')
    loaded_count = load_camera_baselines_from_dir(baselines_dir)

    print(f"[AEGIS GATEWAY] Asynchronous Ingestion Server starting on {HOST}:{PORT}")
    print(f"[AEGIS GATEWAY] Security Profile: {AEGIS_SECURITY_PROFILE.upper()} ({'Strict Zero-Trust Enforce' if AEGIS_SECURITY_PROFILE == 'prod' else 'Permissive AI/Web Sandbox'})")
    print(f"[AEGIS GATEWAY] DoS Hardened: Concurrency Cap={MAX_CONCURRENT_STREAMS}, Max/IP={MAX_STREAMS_PER_IP}, Max FPS={MAX_STREAM_FPS}")
    print(f"[AEGIS GATEWAY] PRNU Forensics: PCE Threshold={PRNU_PCE_THRESHOLD}, Check Interval={PRNU_CHECK_INTERVAL}, Enrolled Baselines={loaded_count}")
    print(f"[AEGIS GATEWAY] Ingestion Ready (mTLS mode: {'CERT_REQUIRED' if AEGIS_SECURITY_PROFILE == 'prod' else 'CERT_OPTIONAL'}). Awaiting cameras...")

    # Launch telemetry SSE server on port 8444 concurrently if enabled and uvicorn is available
    telemetry_task = None
    if os.environ.get("AEGIS_DISABLE_TELEMETRY", "0") != "1":
        try:
            import uvicorn
            telemetry_config = uvicorn.Config(
                telemetry_app,
                host=HOST,
                port=TELEMETRY_PORT,
                log_level="warning"
            )
            telemetry_server = uvicorn.Server(telemetry_config)
            print(f"[AEGIS GATEWAY] Live Telemetry SSE Broadcaster active on http://{HOST}:{TELEMETRY_PORT}/telemetry/stream")
            telemetry_task = asyncio.create_task(telemetry_server.serve())
        except Exception as e:
            print(f"[AEGIS GATEWAY] Note: Telemetry SSE server could not be started: {e}")

    async with server:
        try:
            if telemetry_task:
                await asyncio.gather(server.serve_forever(), telemetry_task)
            else:
                await server.serve_forever()
        finally:
            if dump_path:
                try:
                    import tracemalloc
                    if tracemalloc.is_tracing():
                        snap = tracemalloc.take_snapshot()
                        top = [
                            {
                                "file": str(st.traceback[0].filename),
                                "line": st.traceback[0].lineno,
                                "size_kb": round(st.size / 1024.0, 2),
                                "count": st.count,
                            }
                            for st in snap.statistics("lineno")[:15]
                        ]
                        with open(dump_path, "w", encoding="utf-8") as dfh:
                            json.dump({"top_allocations": top}, dfh, indent=2)
                except Exception as tm_err:
                    logger.warning(f"Failed to write tracemalloc snapshot: {tm_err}")


if __name__ == "__main__":
    import argparse
    parser = argparse.ArgumentParser(description="AEGIS Asynchronous Live Ingestion Gateway")
    parser.add_argument(
        "--profile",
        choices=["prod", "dev"],
        default=None,
        help="Security profile: 'prod' (strict zero-trust enforce) or 'dev' (permissive AI/Web sandbox)"
    )
    args, _ = parser.parse_known_args()
    if args.profile:
        set_security_profile(args.profile)

    # Month 4 Task 4: re-check the signing key under the *effective* profile (this
    # server defaults to prod when AEGIS_SECURITY_PROFILE is unset, and --profile may
    # override it after import). Never serve cameras with forgeable evidence signing.
    try:
        _keys = resolve_vault_hmac_keys(
            explicit=evidence_vault.signing_key if AEGIS_SECURITY_PROFILE != "prod" else None,
            vault_dir=evidence_vault.vault_dir,
            profile=AEGIS_SECURITY_PROFILE,
        )
        print(f"[AEGIS GATEWAY] Evidence vault signing key kid={_keys.active_kid}")
    except InsecureSecretError as exc:
        print(f"[FATAL] AEGIS ingestion gateway startup refused: {exc}", file=sys.stderr)
        sys.exit(78)

    try:
        asyncio.run(start_server())
    except KeyboardInterrupt:
        print("\n[AEGIS GATEWAY] Shutting down.")
