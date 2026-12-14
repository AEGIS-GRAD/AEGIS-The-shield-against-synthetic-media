"""
Month 4 · Cybersecurity Task 1 — N-frame quarantine loop, end to end.

One live run per attack vector (splice, replay, chain break) through the real
components, nothing mocked on the path except the AI model:

    RTSP bridge code (bridge.stream_session / ChainedFrameEncoder)
      --mTLS 1.3, camera cert, session binding (enforce)-->
    ingestion gateway (server.handle_camera_stream, prod profile)
      --> StreamQuarantineController --> evidence vault + alert router
      --> telemetry hub --> SSE /telemetry/stream (real HTTP, uvicorn)
    attacker-facing /live/frame/{camera_id} and SOC /telemetry/quarantine (real HTTP)

For each vector the test proves:
  1. the attack triggers quarantine with the right trigger type;
  2. the attacker-facing endpoint loops only pre-trigger verified frames, with a
     gap-free display_seq and a strictly increasing gateway display clock;
  3. the attack frame is sealed in the evidence vault and an alert is routed;
  4. an SSE event (QUARANTINE_ENTERED) reaches the SOC stream in real time, and
     frame events carry the loop status;
  5. a bridge reconnect (new session, fresh chain, clean frames) does NOT release
     quarantine, does not leak its frames, does not advance the loop, and shows
     up on SSE as QUARANTINE_RECONNECT_HOLD;
  6. only a SOC release clears it, and that also reaches SSE (QUARANTINE_RELEASED).

The model is replaced by a fixed-score stub (as in test_stream_quarantine.py) so
the run needs no ONNX weights; every integrity check runs for real.
"""

from __future__ import annotations

import asyncio
import hashlib
import http.client
import importlib.util
import json
import queue
import socket
import ssl
import sys
import threading
import time
import types
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

import numpy as np
import pytest

_REPO_ROOT = Path(__file__).resolve().parents[2]
_SEC_DIR = _REPO_ROOT / "security"
for _p in (str(_REPO_ROOT), str(_SEC_DIR)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

uvicorn = pytest.importorskip("uvicorn")

from security.forensics.evidence_vault import UnifiedEvidenceVault
from security.gateway.ingestion import server as srv
from security.gateway.ingestion import telemetry as tele
from security.gateway.ingestion.quarantine import AttackTrigger, QuarantineState, quarantine_registry
from security.incident_response.alert_router import AlertRouter, MemoryAlertDestination
from security.transport.generate_certs import generate_cert, save_cert

_BRIDGE_PATH = _SEC_DIR / "gateway" / "rtsp_bridge" / "bridge.py"
_spec = importlib.util.spec_from_file_location("aegis_rtsp_bridge_under_test", _BRIDGE_PATH)
bridge = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(bridge)

# Fake SOC token for this test only; the pt3- prefix is in the Gitleaks allowlist.
SOC_TOKEN = "pt3-m4t1-soc-e2e-token"
BRIDGE_FPS = 10.0
W, H = 64, 48
PUBLIC_KEYS = {"camera_id", "frame_data", "width", "height", "display_seq", "display_timestamp_ms"}
CLEAN_FRAMES = 5
RECONNECT_FRAMES = 12
RELEASE_CLEAN_FRAMES = 5  # the reconnect sends more than this: without the pin it would auto-release


# --------------------------------------------------------------------------- PKI
@pytest.fixture(scope="module")
def pki(tmp_path_factory):
    d = tmp_path_factory.mktemp("m4t1_pki")
    ca_key, ca_cert, ca_subject = generate_cert("AEGIS M4T1 Test Root CA", is_ca=True)
    save_cert(str(d), "ca", ca_key, ca_cert)
    gw_key, gw_cert, _ = generate_cert(
        "aegis-gateway", issuer_name=ca_subject, issuer_key=ca_key,
        san_dns_names=["localhost"], san_ips=["127.0.0.1"],
    )
    save_cert(str(d), "server", gw_key, gw_cert)
    cams = {}
    for vector in ("splice", "replay", "chain_break"):
        cn = f"camera-m4t1-{vector.replace('_', '-')}"
        k, c, _ = generate_cert(cn, issuer_name=ca_subject, issuer_key=ca_key, san_dns_names=[cn])
        save_cert(str(d), cn, k, c)
        cams[vector] = cn
    return {"dir": d, "cams": cams}


# ------------------------------------------------------------------ live stack
class _LiveStack:
    """Gateway (:mTLS) and telemetry (HTTP/SSE) on one event loop, as in server.start_server."""

    def __init__(self, pki_dir: Path):
        self.pki_dir = pki_dir
        self.loop = asyncio.new_event_loop()
        self.thread = threading.Thread(target=self.loop.run_forever, daemon=True)
        self.gateway_port = 0
        self.telemetry_port = 0
        self._gateway = None
        self._uvicorn = None
        self._uvicorn_task = None

    def start(self) -> None:
        self.thread.start()
        ctx = ssl.create_default_context(ssl.Purpose.CLIENT_AUTH)
        ctx.verify_mode = ssl.CERT_REQUIRED
        ctx.minimum_version = ssl.TLSVersion.TLSv1_3
        ctx.load_cert_chain(str(self.pki_dir / "server.crt"), str(self.pki_dir / "server.key"))
        ctx.load_verify_locations(cafile=str(self.pki_dir / "ca.crt"))

        async def _boot():
            self._gateway = await asyncio.start_server(
                srv.handle_camera_stream, "127.0.0.1", 0, ssl=ctx, limit=10 * 1024 * 1024
            )
            self.gateway_port = self._gateway.sockets[0].getsockname()[1]
            sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            sock.bind(("127.0.0.1", 0))
            self.telemetry_port = sock.getsockname()[1]
            config = uvicorn.Config(
                tele.telemetry_app, log_level="warning", lifespan="off", timeout_graceful_shutdown=1
            )
            self._uvicorn = uvicorn.Server(config)
            self._uvicorn_task = asyncio.ensure_future(self._uvicorn.serve(sockets=[sock]))

        asyncio.run_coroutine_threadsafe(_boot(), self.loop).result(timeout=15)
        deadline = time.time() + 15
        while time.time() < deadline:
            try:
                status, _ = self.http("GET", "/telemetry/health")
                if status == 200:
                    return
            except OSError:
                pass
            time.sleep(0.05)
        raise RuntimeError("telemetry server did not start")

    def stop(self) -> None:
        async def _shutdown():
            if self._uvicorn is not None:
                self._uvicorn.should_exit = True
                self._uvicorn.force_exit = True
            if self._uvicorn_task is not None:
                try:
                    await asyncio.wait_for(self._uvicorn_task, timeout=5)
                except Exception:
                    pass
            if self._gateway is not None:
                self._gateway.close()

        try:
            asyncio.run_coroutine_threadsafe(_shutdown(), self.loop).result(timeout=10)
        finally:
            self.loop.call_soon_threadsafe(self.loop.stop)
            self.thread.join(timeout=5)

    def http(self, method: str, path: str, body: Optional[dict] = None, headers: Optional[dict] = None):
        conn = http.client.HTTPConnection("127.0.0.1", self.telemetry_port, timeout=10)
        try:
            hdrs = dict(headers or {})
            payload = None
            if body is not None:
                payload = json.dumps(body)
                hdrs["Content-Type"] = "application/json"
            conn.request(method, path, body=payload, headers=hdrs)
            resp = conn.getresponse()
            raw = resp.read()
            return resp.status, (json.loads(raw) if raw else None)
        finally:
            conn.close()


class _SSEClient:
    """Reads /telemetry/stream over a real HTTP connection on a background thread."""

    def __init__(self, port: int):
        self.port = port
        self.events: "queue.Queue[Dict[str, Any]]" = queue.Queue()
        self.seen: List[Dict[str, Any]] = []
        self._sock: Optional[socket.socket] = None
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._connected = threading.Event()

    def start(self) -> None:
        self._thread.start()
        assert self._connected.wait(10), "SSE stream did not connect"

    def _run(self) -> None:
        sock = socket.create_connection(("127.0.0.1", self.port), timeout=30)
        self._sock = sock
        sock.sendall(
            b"GET /telemetry/stream HTTP/1.1\r\nHost: 127.0.0.1\r\nAccept: text/event-stream\r\n\r\n"
        )
        fp = sock.makefile("rb")
        try:
            for raw in fp:
                line = raw.decode("utf-8", "replace").strip()
                if not line.startswith("data: "):
                    continue
                try:
                    event = json.loads(line[len("data: "):])
                except ValueError:
                    continue
                if event.get("event") == "CONNECTED":
                    self._connected.set()
                self.events.put(event)
        except (OSError, ValueError):
            pass

    def wait_for(self, pred: Callable[[Dict[str, Any]], bool], timeout: float = 15.0) -> Dict[str, Any]:
        for event in self.seen:
            if pred(event):
                return event
        deadline = time.time() + timeout
        while time.time() < deadline:
            try:
                event = self.events.get(timeout=0.2)
            except queue.Empty:
                continue
            self.seen.append(event)
            if pred(event):
                return event
        raise AssertionError(f"SSE event not received within {timeout}s; saw {[e.get('event') or e.get('status') for e in self.seen][-20:]}")

    def close(self) -> None:
        if self._sock is not None:
            try:
                self._sock.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
            self._sock.close()


# --------------------------------------------------------------- bridge side
class _BridgeCamera:
    """The real bridge protocol (bridge.py) over real mTLS, with an in-memory frame source."""

    def __init__(self, pki_dir: Path, cn: str, port: int):
        self.pki_dir = pki_dir
        self.cn = cn
        self.port = port
        self.encoder = bridge.ChainedFrameEncoder()  # one clock across reconnects, as in run_bridge
        self.sent_lines: List[bytes] = []

    def connect(self) -> ssl.SSLSocket:
        return bridge.connect_mtls_ingestion(
            "127.0.0.1", self.port,
            self.pki_dir / "ca.crt", self.pki_dir / f"{self.cn}.crt", self.pki_dir / f"{self.cn}.key",
        )

    def stream(self, sock: ssl.SSLSocket, frames: List[bytes]) -> None:
        it = iter(frames)

        class _Recorder:
            def __init__(self, inner, sink):
                self._inner, self._sink = inner, sink

            def sendall(self, data):
                self._sink.append(data)
                return self._inner.sendall(data)

            def __getattr__(self, name):
                return getattr(self._inner, name)

        bridge.stream_session(
            _Recorder(sock, self.sent_lines), lambda: next(it, None),
            width=W, height=H, target_fps=BRIDGE_FPS, encoder=self.encoder,
        )

    def send_raw(self, sock: ssl.SSLSocket, line: bytes) -> None:
        sock.sendall(line)

    def frame_lines(self) -> List[bytes]:
        """Frame lines this bridge sent (the session-binding exchange is not a frame)."""
        return [line for line in self.sent_lines if line.startswith(b'{"sequence_number"')]

    def forged_chain_line(self, frame_bytes: bytes, now_ms: Optional[int] = None) -> bytes:
        """Spliced frame with a hash that does not continue the session chain."""
        payload = {
            "sequence_number": self.encoder.seq,
            "timestamp_ms": self.encoder.next_timestamp_ms(now_ms),
            "frame_data": frame_bytes.hex(),
            "hash": hashlib.sha256(b"forged-chain|" + frame_bytes).hexdigest(),
            "width": W,
            "height": H,
        }
        self.encoder.seq += 1
        return (json.dumps(payload) + "\n").encode("utf-8")

    @staticmethod
    def wait_closed_by_gateway(sock: ssl.SSLSocket, timeout: float = 10.0) -> None:
        sock.settimeout(timeout)
        try:
            while sock.recv(4096):
                pass
        except (OSError, ssl.SSLError):
            pass
        finally:
            sock.close()


class _StubStage:
    """Fixed low AI score: every integrity-clean frame is AUTHENTIC and content-verified."""

    def process(self, frame_bytes, width=None, height=None):
        return types.SimpleNamespace(
            ai_score=0.08, warming_up=False, error=None, window_ran=True, model_ms=1.0,
            total_ms=1.0, face_ms=0.5, face_detected=True, spatial_score=0.08, rppg_score=0.08,
            rppg_status="active", to_dict=lambda: {"ai_score": 0.08},
        )

    def close(self):
        return None


def _sensor_frames(rng: np.random.Generator, base: np.ndarray, n: int) -> List[bytes]:
    return [
        np.clip(base + rng.normal(0.0, 2.0, base.shape), 0, 255).astype(np.uint8).tobytes()
        for _ in range(n)
    ]


def _pull_public(stack: _LiveStack, cam: str, n: int) -> List[Dict[str, Any]]:
    out = []
    for _ in range(n):
        status, body = stack.http("GET", f"/live/frame/{cam}")
        assert status == 200
        assert set(body.keys()) == PUBLIC_KEYS, f"attacker-facing frame leaked SOC fields: {set(body) - PUBLIC_KEYS}"
        out.append(body)
    return out


def _assert_display_plane_consistent(frames: List[Dict[str, Any]], start_seq: Optional[int] = None) -> None:
    seqs = [f["display_seq"] for f in frames]
    stamps = [f["display_timestamp_ms"] for f in frames]
    if start_seq is not None:
        assert seqs[0] == start_seq, f"loop advanced outside the public endpoint: expected {start_seq}, got {seqs[0]}"
    assert seqs == list(range(seqs[0], seqs[0] + len(seqs))), f"display_seq has gaps: {seqs}"
    assert all(b > a for a, b in zip(stamps, stamps[1:])), f"display clock not strictly increasing: {stamps}"
    now_ms = time.time() * 1000
    assert all(abs(now_ms - t) < 60_000 for t in stamps), "public frames must be stamped from the gateway clock"


@pytest.fixture()
def live_stack(pki, monkeypatch, tmp_path):
    quarantine_registry.reset()
    tele.telemetry_hub.history.clear()
    tele.telemetry_hub.control_history.clear()

    vault = UnifiedEvidenceVault(vault_dir=tmp_path / "vault")
    alerts = MemoryAlertDestination()
    monkeypatch.setattr(srv, "evidence_vault", vault)
    monkeypatch.setattr(srv, "alert_router", AlertRouter(destinations=[alerts]))
    monkeypatch.setattr(srv, "AEGIS_SECURITY_PROFILE", "prod")
    monkeypatch.setattr(srv, "SESSION_BINDING", "enforce")
    monkeypatch.setattr(srv, "QUARANTINE_KEEP_SOCKET", False)  # stock compose: the gateway cuts the socket
    monkeypatch.setattr(srv, "STREAM_EXPECTED_FPS", BRIDGE_FPS)
    monkeypatch.setattr(srv, "PRNU_BOOTSTRAP_FRAMES", 3)
    monkeypatch.setattr(srv, "PRNU_CHECK_INTERVAL", 1)
    monkeypatch.setattr(srv, "LIVE_INFERENCE_ENABLED", True)
    monkeypatch.setattr(srv, "LiveInferenceStage", _StubStage)
    monkeypatch.setenv("AEGIS_QUARANTINE_LOOP_FRAMES", "10")
    monkeypatch.setenv("AEGIS_QUARANTINE_RELEASE_CLEAN_FRAMES", str(RELEASE_CLEAN_FRAMES))
    monkeypatch.setenv("AEGIS_SECURITY_PROFILE", "prod")
    monkeypatch.setenv("AEGIS_SOC_TOKEN", SOC_TOKEN)

    stack = _LiveStack(pki["dir"])
    stack.start()
    sse = _SSEClient(stack.telemetry_port)
    sse.start()
    try:
        yield types.SimpleNamespace(stack=stack, sse=sse, vault=vault, alerts=alerts, pki=pki)
    finally:
        sse.close()
        stack.stop()
        quarantine_registry.reset()


EXPECTED = {
    "splice": (AttackTrigger.PRNU_SPLICE, "PRNU_SENSOR_MISMATCH"),
    "replay": (AttackTrigger.REPLAY, "SEQUENCE_ANOMALY"),
    "chain_break": (AttackTrigger.HASH_CHAIN_BREAK, "HASH_CHAIN_BREAK"),
}


@pytest.mark.parametrize("vector", ["splice", "replay", "chain_break"])
def test_attack_quarantines_loops_seals_and_streams_sse_end_to_end(live_stack, vector):
    stack, sse, vault = live_stack.stack, live_stack.sse, live_stack.vault
    cam = live_stack.pki["cams"][vector]
    trigger, vault_threat = EXPECTED[vector]
    rng = np.random.default_rng(2026)
    base = rng.normal(128.0, 22.0, (H, W, 3))
    clean = _sensor_frames(rng, base, CLEAN_FRAMES)
    reconnect_frames = _sensor_frames(rng, base, RECONNECT_FRAMES)
    clean_hex = {f.hex() for f in clean}
    leak_hex = {f.hex() for f in reconnect_frames}

    # ---- Session 1: verified frames, then the attack -------------------------
    camera = _BridgeCamera(live_stack.pki["dir"], cam, stack.gateway_port)
    sock = camera.connect()
    camera.stream(sock, clean)

    # stream_session already slept one frame interval after the last clean frame, so the
    # attack goes out on the bridge's own cadence (next_ts) and only its payload is wrong.
    next_ts = camera.encoder.last_ts_ms + int(1000 / BRIDGE_FPS)
    if vector == "splice":
        attack = np.clip(rng.normal(200.0, 40.0, (H, W, 3)), 0, 255).astype(np.uint8).tobytes()
        camera.send_raw(sock, camera.encoder.encode(attack, W, H, now_ms=next_ts))  # validly chained, foreign sensor
    elif vector == "replay":
        replayed_line = camera.frame_lines()[1]  # frame #2 of this session, re-sent verbatim
        attack = bytes.fromhex(json.loads(replayed_line)["frame_data"])
        camera.send_raw(sock, replayed_line)
    else:
        attack = np.full((H, W, 3), 13, dtype=np.uint8).tobytes()
        camera.send_raw(sock, camera.forged_chain_line(attack, now_ms=next_ts))
    camera.wait_closed_by_gateway(sock)  # prod: the gateway cuts the attacking session

    # ---- SSE: trigger + state change + loop status in real time --------------
    entered = sse.wait_for(lambda e: e.get("event") == "QUARANTINE_ENTERED" and e.get("camera_id") == cam)
    assert entered["trigger_type"] == trigger.value
    assert entered["quarantine_state"] == "QUARANTINED" and entered["from_state"] == "NORMAL"
    assert entered["soc_only"] is True
    assert entered["incident_id"], "SSE event must name the sealed vault incident"
    assert entered["loop"]["looping"] is True
    assert 1 <= entered["loop"]["loop_buffer_size"] <= CLEAN_FRAMES
    assert entered["loop"]["standby_frame"] is False
    frame_events = [e for e in sse.seen if e.get("camera_id") == cam and "seq" in e]
    assert frame_events and all("quarantine_loop" in e for e in frame_events)

    # ---- Vault sealing + alert ------------------------------------------------
    inc = vault.get_incident(entered["incident_id"])
    assert inc is not None and inc.threat_type == vault_threat
    assert vault.get_frame_bytes(inc.primary_frame.blob_relpath) == attack
    assert vault.verify_vault_integrity().is_valid is True
    assert len(live_stack.alerts.received_alerts) >= 1

    # ---- Attacker-facing loop: only pre-trigger frames, consistent clock -----
    first = _pull_public(stack, cam, 12)
    assert {f["frame_data"] for f in first} <= clean_hex, "only pre-trigger verified frames may loop"
    _assert_display_plane_consistent(first)
    last_seq = first[-1]["display_seq"]

    # SOC plane needs the token in prod; the attacker plane never shows SOC state.
    assert stack.http("GET", f"/telemetry/quarantine/{cam}")[0] == 403
    status, soc = stack.http("GET", f"/telemetry/quarantine/{cam}", headers={"X-SOC-Token": SOC_TOKEN})
    assert status == 200 and soc["state"] == "QUARANTINED" and soc["trigger_type"] == trigger.value
    assert entered["incident_id"] in soc["vault_incident_ids"]

    # ---- Session 2: bridge reconnect / camera restart -------------------------
    sock2 = camera.connect()
    camera.stream(sock2, reconnect_frames)
    sock2.close()
    hold = sse.wait_for(lambda e: e.get("event") == "QUARANTINE_RECONNECT_HOLD" and e.get("camera_id") == cam)
    assert hold["quarantine_state"] == "QUARANTINED" and hold["loop"]["release_requires_soc"] is True
    sse.wait_for(lambda e: e.get("camera_id") == cam and e.get("seq") == RECONNECT_FRAMES and e.get("status") == "VALID")

    status, soc = stack.http("GET", f"/telemetry/quarantine/{cam}", headers={"X-SOC-Token": SOC_TOKEN})
    assert soc["state"] == "QUARANTINED", "a reconnect with clean frames must never release quarantine"
    assert soc["loop"]["consecutive_clean_frames"] >= RELEASE_CLEAN_FRAMES  # would have auto-released before
    assert soc["release_requires_soc"] is True and soc["reconnects_during_quarantine"] == 1
    assert not [e for e in sse.seen if e.get("event") == "QUARANTINE_RELEASED" and e.get("camera_id") == cam]

    # Ingestion did not consume the loop: the public plane continues exactly where it was.
    second = _pull_public(stack, cam, 8)
    _assert_display_plane_consistent(second, start_seq=last_seq + 1)
    assert second[0]["display_timestamp_ms"] > first[-1]["display_timestamp_ms"]
    shown = {f["frame_data"] for f in second}
    assert shown <= clean_hex and not (shown & leak_hex), "post-trigger frames leaked to the attacker-facing view"

    # ---- Only SOC clears it, and the SOC UI hears about it ---------------------
    assert stack.http("POST", f"/telemetry/quarantine/{cam}/release", body={"operator_id": "x"})[0] == 403
    status, released = stack.http(
        "POST", f"/telemetry/quarantine/{cam}/release",
        body={"operator_id": "soc-yassin", "reason": "Camera re-verified on site"},
        headers={"X-SOC-Token": SOC_TOKEN},
    )
    assert status == 200 and released["state"] == "RELEASED" and released["release_requires_soc"] is False
    rel = sse.wait_for(lambda e: e.get("event") == "QUARANTINE_RELEASED" and e.get("camera_id") == cam)
    assert rel["actor"] == "soc-yassin" and rel["quarantine_state"] == "RELEASED"
    assert rel["loop"]["looping"] is False
    ctrl = quarantine_registry.get(cam)
    assert ctrl is not None and ctrl.state == QuarantineState.RELEASED
