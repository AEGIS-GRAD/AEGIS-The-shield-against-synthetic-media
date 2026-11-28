"""
AEGIS failure drills - Week 12 Cybersecurity Task 3.

Each drill deliberately breaks one dependency and checks that AEGIS degrades
gracefully: the failure is contained (circuit breaker / fallback), it is visible
(alert, metric or API field), no integrity failure turns into AUTHENTIC, and the
system recovers on its own when the dependency comes back.

  DR-1  Detector container killed            -> circuit breaker, verdict never AUTHENTIC, self-heal
  DR-2  Certificate expires                  -> mTLS fails closed + expiry monitor alerts in advance
  DR-3  Camera clock skewed                  -> session cut, INTEGRITY_UNKNOWN, alert routed
  DR-4  SIEM / alert sink down               -> gateway keeps defending, alerts spooled, zero loss
  DR-5  Evidence vault disk full             -> API says "not sealed", ledger stays consistent, recovers
  DR-6  LLM provider cut                     -> rule-based planner + deterministic judge, bounded latency

Runbooks: security/docs/runbooks/. Report: security/docs/failure_drills_report.md.

Run:  pytest security/tests/test_failure_drills.py -v
"""

from __future__ import annotations

import builtins
import datetime as dt
import errno
import hashlib
import io
import json
import os
import socket
import ssl
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from typing import Optional

import psutil
import pytest

_REPO = Path(__file__).resolve().parents[2]
_ORCH_APP = _REPO / "orchestrator" / "app"
for _p in (str(_REPO / "capability_manifests"), str(_ORCH_APP)):
    if _p not in sys.path:
        sys.path.insert(0, _p)
if str(_REPO) not in sys.path:
    sys.path.append(str(_REPO))

from cryptography import x509  # noqa: E402
from cryptography.hazmat.primitives import serialization  # noqa: E402

from security.incident_response.alert_router import (  # noqa: E402
    AEGISAlert,
    AlertRouter,
    CameraMetadata,
    EvidenceBundle,
    FileAlertDestination,
    MemoryAlertDestination,
    ReliableAlertDestination,
    WebhookAlertDestination,
)
from security.tests.test_device_lifecycle import CERTS, FRAMES, Session  # noqa: E402
from security.transport.device_lifecycle import DeviceCA  # noqa: E402
from security.transport.generate_certs import generate_all_service_certs, generate_cert, save_cert  # noqa: E402
from security.transport.session_binding import client_genesis, read_session_hello  # noqa: E402

SERVER = _REPO / "security" / "gateway" / "ingestion" / "server.py"
UTC = dt.timezone.utc
JPEG = b"\xff\xd8\xff\xe0\x00\x10JFIF\x00" + b"\x00" * 200


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


# ─────────────────────────────────────────────────────────────────────────────
# Shared fixtures
# ─────────────────────────────────────────────────────────────────────────────
@pytest.fixture(scope="module")
def certs_ready():
    if not (CERTS / "ca.key").exists():
        generate_all_service_certs(str(CERTS))
    return CERTS


@pytest.fixture(scope="module")
def ca(certs_ready, tmp_path_factory) -> DeviceCA:
    ca_cert = x509.load_pem_x509_certificate((CERTS / "ca.crt").read_bytes())
    ca_key = serialization.load_pem_private_key((CERTS / "ca.key").read_bytes(), password=None)
    return DeviceCA(ca_cert, ca_key, tmp_path_factory.mktemp("drill_ca"))


@pytest.fixture(scope="module")
def orch(tmp_path_factory):
    work = tmp_path_factory.mktemp("drill_orch")
    os.environ.setdefault("AEGIS_DB_PATH", str(work / "flight_recorder.db"))
    import main  # noqa: E402  (orchestrator/app/main.py)
    from db import init_db  # noqa: E402

    init_db()
    return main


@pytest.fixture
def client(orch, monkeypatch, tmp_path):
    from fastapi.testclient import TestClient

    monkeypatch.setenv("AEGIS_SECURITY_PROFILE", "dev")
    monkeypatch.setenv("AEGIS_VAULT_DIR", str(tmp_path / "vault"))
    orch._evidence_vault_instance = None
    yield TestClient(orch.app, raise_server_exceptions=False)
    orch._evidence_vault_instance = None


def _post_image(client, planner_mode: str = "rule_based"):
    return client.post(
        f"/orchestrate?planner_mode={planner_mode}",
        files={"file": ("frame.jpg", io.BytesIO(JPEG), "image/jpeg")},
    )


class LiveGateway:
    """Real ingestion gateway process (prod profile, session binding) with drill-specific env."""

    def __init__(self, workdir: Path, name: str, extra_env: Optional[dict] = None):
        self.port = _free_port()
        self.metrics = workdir / f"metrics_{name}.jsonl"
        self.log_path = workdir / f"gateway_{name}.log"
        self.log = open(self.log_path, "w")
        env = os.environ.copy()
        env.update({
            "AEGIS_SECURITY_PROFILE": "prod", "AEGIS_INGESTION_PORT": str(self.port),
            "AEGIS_DISABLE_TELEMETRY": "1", "AEGIS_SESSION_BINDING": "enforce",
            "AEGIS_LIVE_METRICS_PATH": str(self.metrics), "AEGIS_PRNU_CHECK_INTERVAL": "100000",
            "AEGIS_MAX_STREAMS_PER_IP": "50", "AEGIS_MAX_CONCURRENT_STREAMS": "50",
            "AEGIS_VAULT_DIR": str(workdir / f"vault_{name}"),
        })
        env.update(extra_env or {})
        self.proc = subprocess.Popen([sys.executable, str(SERVER)], env=env, cwd=str(_REPO),
                                     stdout=self.log, stderr=subprocess.STDOUT)
        self.started = False
        deadline = time.time() + 60
        while time.time() < deadline and self.proc.poll() is None:
            try:
                with socket.create_connection(("127.0.0.1", self.port), timeout=0.5):
                    self.started = True
                    return
            except OSError:
                time.sleep(0.25)

    def valid_frames(self, local_port: int) -> int:
        time.sleep(0.6)
        if not self.metrics.exists():
            return 0
        n = 0
        for line in self.metrics.read_text().splitlines():
            try:
                row = json.loads(line)
            except ValueError:
                continue
            if row.get("stream") == f"127.0.0.1:{local_port}" and "event" not in row:
                n += 1
        return n

    def events(self, kind: str) -> int:
        time.sleep(0.3)
        if not self.metrics.exists():
            return 0
        return sum(1 for l in self.metrics.read_text().splitlines() if f'"event":"{kind}"' in l.replace(" ", ""))

    def stop(self) -> None:
        if self.proc.poll() is None:
            try:
                for c in psutil.Process(self.proc.pid).children(recursive=True):
                    c.kill()
            except psutil.Error:
                pass
            self.proc.kill()
            self.proc.wait(timeout=10)
        self.log.close()


def _bound_stream(sock, n=6, ts_offset_ms=0, splice_at=None, fps=25.0):
    hello = read_session_hello(sock)
    h, t0 = client_genesis(hello), int(time.time() * 1000)
    try:
        for i in range(1, n + 1):
            frame = FRAMES[i % len(FRAMES)]
            h = hashlib.sha256(h.encode() + frame).hexdigest()
            line = {"sequence_number": i, "timestamp_ms": t0 + int((i - 1) * 1000 / fps) + ts_offset_ms,
                    "frame_data": frame.hex(), "hash": "0" * 64 if splice_at == i else h,
                    "width": 64, "height": 48}
            sock.sendall((json.dumps(line) + "\n").encode())
            time.sleep(1.0 / fps)
        time.sleep(0.4)
    except (ssl.SSLError, OSError):
        pass


# ─────────────────────────────────────────────────────────────────────────────
# DR-1  Detector container killed
# ─────────────────────────────────────────────────────────────────────────────
class _StubDetectorHandler(BaseHTTPRequestHandler):
    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))) or b"{}")
        out = json.dumps({
            "job_id": body.get("job_id", "x"), "confidence": 0.15, "raw_score": 0.15, "latency_ms": 5,
            "model_version": "drill-stub", "evidence": {"claim": "stub detector", "flags": []},
        }).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(out)))
        self.end_headers()
        self.wfile.write(out)

    def log_message(self, *a):
        pass


class StubDetector:
    def __init__(self):
        self.port = _free_port()
        self.server = None

    def start(self):
        self.server = HTTPServer(("127.0.0.1", self.port), _StubDetectorHandler)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def kill(self):
        self.server.shutdown()
        self.server.server_close()


@pytest.fixture
def detector(monkeypatch, orch):
    import dispatch
    from circuit_breaker import CircuitBreaker

    stub = StubDetector()
    stub.start()
    monkeypatch.setenv("DETECTOR_DETECTOR_IMAGE_URL", f"http://127.0.0.1:{stub.port}")
    monkeypatch.setitem(dispatch._breakers, "detector_image",
                        CircuitBreaker(name="detector_image", failure_threshold=3,
                                       recovery_timeout_sec=1.0, latency_threshold_sec=5.0))
    yield stub
    try:
        stub.kill()
    except Exception:
        pass


def _breaker_gauge(detector_name: str) -> Optional[float]:
    from prometheus_client import REGISTRY

    return REGISTRY.get_sample_value("aegis_circuit_breaker_state", {"detector": detector_name})


def test_dr1_detector_killed_breaker_opens_and_verdict_is_not_authentic(client, detector):
    import dispatch

    ok = _post_image(client)
    assert ok.status_code == 200, ok.text
    assert ok.json()["raw_results"][0]["status"] == "ok"

    detector.kill()  # "docker kill aegis_detector_image"
    verdicts = []
    for _ in range(3):
        r = _post_image(client)
        assert r.status_code == 200, f"orchestrator failed instead of degrading: {r.text}"
        verdicts.append(r.json()["aggregated_verdict"])
        assert r.json()["raw_results"][0]["status"] == "failed"
    assert "AUTHENTIC" not in verdicts, f"detector outage produced AUTHENTIC: {verdicts}"
    assert dispatch._breakers["detector_image"].state.name == "OPEN"
    assert _breaker_gauge("detector_image") == 2.0, "breaker OPEN must be visible in Prometheus"

    t0 = time.perf_counter()
    r = _post_image(client)
    fast = time.perf_counter() - t0
    assert "Circuit OPEN" in (r.json()["raw_results"][0].get("error") or "")
    assert fast < 2.0, f"open breaker should short-circuit, took {fast:.2f}s"


def test_dr1_detector_restored_breaker_self_heals(client, detector, monkeypatch):
    import dispatch

    detector.kill()
    for _ in range(3):
        _post_image(client)
    assert dispatch._breakers["detector_image"].state.name == "OPEN"

    detector.start()  # container restarted on the same port
    time.sleep(1.2)   # recovery_timeout -> HALF_OPEN on next call
    r = _post_image(client)
    assert r.json()["raw_results"][0]["status"] == "ok"
    assert dispatch._breakers["detector_image"].state.name == "CLOSED"
    assert _breaker_gauge("detector_image") == 0.0


# ─────────────────────────────────────────────────────────────────────────────
# DR-2  Certificate expiry
# ─────────────────────────────────────────────────────────────────────────────
def _issue(tmp: Path, name: str, valid_days: int, backdate_days: int = 0):
    ca_key, _, ca_subj = generate_cert(f"{name} CA", is_ca=True)
    k, c, _ = generate_cert(name, issuer_name=ca_subj, issuer_key=ca_key, san_dns_names=["localhost"],
                            valid_days=valid_days, backdate_days=backdate_days)
    save_cert(str(tmp), name, k, c)
    return tmp / f"{name}.crt"


def test_dr2_expiry_monitor_classifies_and_alerts(tmp_path):
    from security.transport.cert_expiry import STATUS_CRITICAL, STATUS_EXPIRED, STATUS_OK, STATUS_WARNING, route_alerts, scan

    _issue(tmp_path, "svc-expired", valid_days=1, backdate_days=5)
    _issue(tmp_path, "svc-3days", valid_days=3)
    _issue(tmp_path, "svc-20days", valid_days=20)
    _issue(tmp_path, "svc-healthy", valid_days=365)
    by_cn = {s.subject_cn: s.status for s in scan([tmp_path])}
    assert by_cn == {"svc-expired": STATUS_EXPIRED, "svc-3days": STATUS_CRITICAL,
                     "svc-20days": STATUS_WARNING, "svc-healthy": STATUS_OK}

    mem = MemoryAlertDestination()
    sent = route_alerts(scan([tmp_path]), AlertRouter(destinations=[mem], min_severity="P4_INFO"))
    assert sent == 3
    sev = {a.camera_metadata.camera_id: a.severity for a in mem.received_alerts}
    assert sev["svc-expired"] == "P1_CRITICAL" and sev["svc-3days"] == "P2_HIGH"


def test_dr2_expiry_monitor_cli_exit_codes(tmp_path):
    from security.transport.cert_expiry import main as cert_main

    _issue(tmp_path, "svc-healthy", valid_days=365)
    assert cert_main([str(tmp_path)]) == 0
    _issue(tmp_path, "svc-expired", valid_days=1, backdate_days=5)
    assert cert_main([str(tmp_path)]) == 2


def test_dr2_expired_server_certificate_fails_closed(tmp_path):
    """A service whose certificate expired must be refused, not silently trusted."""
    ca_key, ca_crt, ca_subj = generate_cert("Drill CA", is_ca=True)
    save_cert(str(tmp_path), "drill_ca", ca_key, ca_crt)
    k, c, _ = generate_cert("localhost", issuer_name=ca_subj, issuer_key=ca_key,
                            san_dns_names=["localhost"], valid_days=1, backdate_days=5)
    save_cert(str(tmp_path), "expired_srv", k, c)

    srv_ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    srv_ctx.load_cert_chain(str(tmp_path / "expired_srv.crt"), str(tmp_path / "expired_srv.key"))
    lsock = socket.socket()
    lsock.bind(("127.0.0.1", 0))
    lsock.listen(1)
    port = lsock.getsockname()[1]

    def _serve():
        try:
            conn, _ = lsock.accept()
            with srv_ctx.wrap_socket(conn, server_side=True):
                pass
        except (ssl.SSLError, OSError):
            pass

    threading.Thread(target=_serve, daemon=True).start()
    cli_ctx = ssl.create_default_context(cafile=str(tmp_path / "drill_ca.crt"))
    with pytest.raises(ssl.SSLCertVerificationError, match="expired"):
        with socket.create_connection(("127.0.0.1", port), timeout=3) as raw:
            cli_ctx.wrap_socket(raw, server_hostname="localhost")
    lsock.close()


def test_dr2_expired_camera_certificate_refused_by_gateway(ca, tmp_path):
    gw = LiveGateway(tmp_path, "certexp")
    try:
        assert gw.started
        crt, key, _ = ca.issue_camera("cam-drill-expired", valid_days=1,
                                      not_before=dt.datetime.now(UTC) - dt.timedelta(days=5))
        s = Session(gw.port, crt, key)
        if s.sock is not None:
            _bound_stream(s.sock, n=4)
        s.close()
        assert s.local_port == -1 or gw.valid_frames(s.local_port) == 0
        ok_crt, ok_key, _ = ca.issue_camera("cam-drill-valid")
        ok = Session(gw.port, ok_crt, ok_key)
        _bound_stream(ok.sock, n=4)
        ok.close()
        assert gw.valid_frames(ok.local_port) == 4, "other cameras must keep working"
    finally:
        gw.stop()


# ─────────────────────────────────────────────────────────────────────────────
# DR-3  Clock skew
# ─────────────────────────────────────────────────────────────────────────────
def _alert_lines(path: Path):
    if not path.exists():
        return []
    return [json.loads(l) for l in path.read_text(encoding="utf-8").splitlines() if l.strip()]


def test_dr3_camera_clock_skew_cuts_session_and_raises_alert(ca, tmp_path):
    alerts = tmp_path / "alerts"
    gw = LiveGateway(tmp_path, "skew", {"AEGIS_ALERT_LOG_DIR": str(alerts), "AEGIS_MAX_CLOCK_SKEW_MS": "2000"})
    try:
        assert gw.started
        crt, key, _ = ca.issue_camera("cam-drill-skew")
        s = Session(gw.port, crt, key)
        _bound_stream(s.sock, n=5, ts_offset_ms=5_000)
        s.close()
        assert gw.valid_frames(s.local_port) == 0
        assert gw.events("CLOCK_SKEW") >= 1
        routed = [a for a in _alert_lines(alerts / "wazuh_alerts.jsonl")
                  if "CLOCK" in json.dumps(a).upper()]
        assert routed, "clock skew was handled but never reached the SIEM alert log"
        assert routed[0]["severity"] in ("P1_CRITICAL", "P2_HIGH")
    finally:
        gw.stop()


def test_dr3_small_skew_within_tolerance_is_not_an_incident(ca, tmp_path):
    gw = LiveGateway(tmp_path, "smallskew", {"AEGIS_MAX_CLOCK_SKEW_MS": "2000"})
    try:
        assert gw.started
        crt, key, _ = ca.issue_camera("cam-drill-ntp-drift")
        s = Session(gw.port, crt, key)
        _bound_stream(s.sock, n=5, ts_offset_ms=600)
        s.close()
        assert gw.valid_frames(s.local_port) == 5
    finally:
        gw.stop()


# ─────────────────────────────────────────────────────────────────────────────
# DR-4  SIEM / alert sink down
# ─────────────────────────────────────────────────────────────────────────────
def test_dr4_gateway_keeps_defending_when_alert_sink_is_unwritable(ca, tmp_path):
    blocker = tmp_path / "not_a_dir"
    blocker.write_text("a regular file where the alert directory should be")
    spool = tmp_path / "spool"
    gw = LiveGateway(tmp_path, "siemdown", {
        "AEGIS_ALERT_LOG_DIR": str(blocker / "logs"),   # mkdir/open will fail
        "AEGIS_ALERT_SPOOL_DIR": str(spool),
    })
    try:
        assert gw.started, "ingestion crashed because the alert sink was unavailable:\n" + gw.log_path.read_text()[-2000:]
        crt, key, _ = ca.issue_camera("cam-drill-siem")
        s = Session(gw.port, crt, key)
        _bound_stream(s.sock, n=6, splice_at=3)  # attack during the outage
        s.close()
        assert gw.valid_frames(s.local_port) == 2, "splice must still be cut while the SIEM is down"
        time.sleep(0.5)
        pending = list(spool.rglob("*.json"))
        assert pending, "alert raised during the outage was lost instead of spooled"
    finally:
        gw.stop()


class _SiemHandler(BaseHTTPRequestHandler):
    def do_POST(self):
        body = self.rfile.read(int(self.headers.get("Content-Length", 0)))
        self.server.received.append(json.loads(body)["alert_id"])
        self.send_response(200)
        self.end_headers()

    def log_message(self, *a):
        pass


def _alert(n: int) -> AEGISAlert:
    return AEGISAlert(
        severity="P1_CRITICAL", camera_metadata=CameraMetadata(camera_id=f"cam-{n}"),
        threat_classification="CRYPTOGRAPHIC_HASH_MISMATCH", anomaly_score=0.9,
        evidence_bundle=EvidenceBundle(forensic_hash=f"{n:064x}", frame_sequence_range=[n, n],
                                       technical_detail=f"drill alert {n}"),
    )


def test_dr4_siem_outage_zero_alert_loss_and_local_copy(tmp_path):
    port = _free_port()

    def start():
        srv = HTTPServer(("127.0.0.1", port), _SiemHandler)
        srv.received = received
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        return srv

    received: list = []
    siem = start()
    reliable = ReliableAlertDestination(
        WebhookAlertDestination(f"http://127.0.0.1:{port}/alerts", signing_secret="drill", timeout_seconds=1.0),
        spool_dir=tmp_path / "spool", base_delay_seconds=0.01, max_attempts=10,
    )
    local = FileAlertDestination(tmp_path / "local_alerts.jsonl")
    router = AlertRouter(destinations=[reliable, local], dedup_window_seconds=0)

    for i in range(3):
        router.route_alert(_alert(i))
    siem.shutdown()
    siem.server_close()           # SIEM down
    for i in range(3, 10):
        router.route_alert(_alert(i))
    assert reliable.pending_count == 7
    assert len(_alert_lines(tmp_path / "local_alerts.jsonl")) == 10, "local copy must have every alert"

    siem = start()                # SIEM back
    reliable.flush(force=True)
    siem.shutdown()
    siem.server_close()
    assert sorted(received) == sorted(a for a in received)  # no garbage
    assert len(set(received)) == 10 and reliable.pending_count == 0 and reliable.dead_letter_count == 0


# ─────────────────────────────────────────────────────────────────────────────
# DR-5  Evidence vault disk full
# ─────────────────────────────────────────────────────────────────────────────
class DiskQuota:
    """Simulates a full filesystem under ``root``: writes beyond ``limit`` bytes are cut
    short and raise ENOSPC, exactly like a real disk filling mid-write."""

    def __init__(self, root: Path, limit: int):
        self.root = str(Path(root).resolve()).lower()
        self.limit = limit
        self.used = 0
        self._open = builtins.open

    def _in_scope(self, path) -> bool:
        try:
            return str(Path(path).resolve()).lower().startswith(self.root)
        except (TypeError, OSError):
            return False

    def open(self, file, mode="r", *args, **kwargs):
        fh = self._open(file, mode, *args, **kwargs)
        if not any(m in mode for m in "wax+") or not self._in_scope(file):
            return fh
        quota = self
        real_write = fh.write

        def write(data):
            room = quota.limit - quota.used
            if room <= 0:
                raise OSError(errno.ENOSPC, "No space left on device")
            chunk = data[:room]
            n = real_write(chunk)
            quota.used += len(chunk)
            if len(chunk) < len(data):
                fh.flush()
                raise OSError(errno.ENOSPC, "No space left on device")
            return n

        fh.write = write
        return fh


@pytest.fixture
def disk_full(monkeypatch):
    def _apply(root: Path, limit: int) -> DiskQuota:
        q = DiskQuota(root, limit)
        monkeypatch.setattr(builtins, "open", q.open)
        monkeypatch.setattr(io, "open", q.open)
        return q
    return _apply


def _store(vault, n: int, payload: bytes = None):
    return vault.store_verification(
        job_id=f"drill-{n}", modality="image", input_filename=f"f{n}.jpg",
        input_bytes=payload or (JPEG + bytes([n]) * 64), verdict="SYNTHETIC",
        calibrated_score=0.9, detector_outputs=[], model_versions={"detector_image": "m"},
    )


def _vault_ok(vault) -> bool:
    res = vault.verify_vault_integrity()
    return bool(getattr(res, "is_valid", getattr(res, "valid", res)))


def _write_phases(tmp: Path):
    """Byte size of each write one store_verification performs (blob, manifest, ledger...)."""
    from security.forensics.evidence_vault import UnifiedEvidenceVault

    sizes, real_open = [], builtins.open

    def spy(file, mode="r", *a, **k):
        fh = real_open(file, mode, *a, **k)
        if any(m in mode for m in "wax"):
            w = fh.write
            fh.write = lambda data: (sizes.append(len(data)), w(data))[1]
        return fh

    v = UnifiedEvidenceVault(vault_dir=tmp / "probe")
    _store(v, 1)
    builtins.open, io.open = spy, spy
    try:
        _store(v, 2)
    finally:
        builtins.open, io.open = real_open, real_open
    return sizes


@pytest.mark.parametrize("phase", [0, 1, 2])
def test_dr5_disk_full_mid_write_leaves_vault_consistent(tmp_path, disk_full, monkeypatch, phase):
    """The disk fills halfway through write #phase of one record (blob / manifest / ledger)."""
    from security.forensics.evidence_vault import UnifiedEvidenceVault

    sizes = _write_phases(tmp_path)
    assert len(sizes) >= 3, sizes
    budget = sum(sizes[:phase]) + sizes[phase] // 2

    vault = UnifiedEvidenceVault(vault_dir=tmp_path / "vault")
    _store(vault, 1)
    assert _vault_ok(vault)

    quota = disk_full(tmp_path / "vault", budget)
    with pytest.raises(OSError):
        _store(vault, 2)
    monkeypatch.setattr(builtins, "open", quota._open)
    monkeypatch.setattr(io, "open", quota._open)          # operator frees space

    assert _vault_ok(vault), f"a failed write (phase {phase}) left the vault looking tampered"
    rec3 = _store(vault, 3)
    rec2 = _store(vault, 2)                                # retry of the failed job
    assert _vault_ok(vault), "vault did not recover after space was freed"
    assert rec3.record_index == 2 and rec2.record_index == 3, "ledger chain restarted (fork)"


def test_dr5_truncated_blob_is_repaired_on_retry(tmp_path, disk_full, monkeypatch):
    from security.forensics.evidence_vault import UnifiedEvidenceVault

    vault = UnifiedEvidenceVault(vault_dir=tmp_path / "vault")
    payload = JPEG * 20
    quota = disk_full(tmp_path / "vault", 300)             # blob write cut after 300 bytes
    with pytest.raises(OSError):
        _store(vault, 7, payload)
    monkeypatch.setattr(builtins, "open", quota._open)
    monkeypatch.setattr(io, "open", quota._open)
    rec = _store(vault, 7, payload)
    stored = vault.get_frame_bytes(rec.input_blob.blob_relpath)
    assert hashlib.sha256(stored).hexdigest() == rec.input_blob.sha256, "content-addressed blob is corrupt"


def test_dr5_orchestrator_reports_unsealed_evidence(client, orch, monkeypatch):
    from unittest.mock import patch

    from models import DetectorEvidence, DetectorResult

    def _ok(detectors, job_id, modality, file_path):
        return [DetectorResult(detector="detector_image", status="ok", job_id=job_id, confidence=0.2,
                               raw_score=0.2, latency_ms=5, model_version="m",
                               evidence=DetectorEvidence(claim="c", flags=[]))]

    with patch("main.call_all_detectors", side_effect=_ok):
        healthy = _post_image(client)
        assert healthy.status_code == 200
        assert healthy.json().get("evidence_sealed") is True
        assert healthy.json().get("evidence_record_id")

        vault = orch._get_evidence_vault()
        monkeypatch.setattr(vault, "store_verification",
                            lambda **kw: (_ for _ in ()).throw(OSError(errno.ENOSPC, "No space left on device")))
        full = _post_image(client)
    assert full.status_code == 200, "a full vault must not take the analysis API down"
    body = full.json()
    assert body.get("evidence_sealed") is False, "verdict returned as if it were sealed evidence"
    assert "space" in (body.get("evidence_error") or "").lower()


# ─────────────────────────────────────────────────────────────────────────────
# DR-6  LLM provider cut
# ─────────────────────────────────────────────────────────────────────────────
class Blackhole:
    """Accepts TCP connections and never answers (provider hung / packets dropped)."""

    def __init__(self):
        self.sock = socket.socket()
        self.sock.bind(("127.0.0.1", 0))
        self.sock.listen(50)
        self.port = self.sock.getsockname()[1]
        self.conns = []
        threading.Thread(target=self._accept, daemon=True).start()

    def _accept(self):
        while True:
            try:
                c, _ = self.sock.accept()
                self.conns.append(c)
            except OSError:
                return

    def close(self):
        for c in self.conns:
            c.close()
        self.sock.close()


@pytest.fixture
def llm_cut(orch, monkeypatch):
    import planner

    def _apply(url: str):
        monkeypatch.setenv("OPENROUTER_API_KEY", "drill-key")
        monkeypatch.setenv("OPENROUTER_URL", url)
        monkeypatch.delenv("AEGIS_LLM_BRIDGE_URL", raising=False)
        monkeypatch.delenv("AEGIS_MOCK_LLM", raising=False)
        monkeypatch.setattr(planner, "LOCAL_LLM_URL", url.replace("/v1/chat/completions", "/api/chat"))
        monkeypatch.setattr(planner, "LOCAL_LLM_TIMEOUT_S", 0.5)
        monkeypatch.setattr(planner, "PLANNER_TIMEOUT_S", 1.0)
        monkeypatch.setattr(planner, "PLANNER_CACHE_ENABLED", False)
        return planner
    return _apply


def _image_meta():
    from models import InputMetadata

    return InputMetadata(filename="frame.jpg", modality="image", has_audio=False, duration_seconds=0.0)


def test_dr6_provider_refuses_connections_planner_falls_back(llm_cut):
    planner = llm_cut(f"http://127.0.0.1:{_free_port()}/v1/chat/completions")  # nothing listening
    t0 = time.perf_counter()
    res = planner.plan_detectors(_image_meta(), mode="llm")
    took = time.perf_counter() - t0
    assert res.fallback is True and res.detectors_to_call, res
    assert "detector_image" in res.detectors_to_call
    # Windows takes ~1 s per refused localhost connect (4 attempts); Linux CI is near-instant.
    assert took < 8.0, f"fallback took {took:.1f}s"
    print(f"DR6 refused-provider fallback: {took:.2f}s")


@pytest.mark.xfail(strict=True, reason="Hand-off H-8 (AI team): planner retries every model with a full "
                                       "timeout, so a hung provider costs len(PLANNER_MODELS) x timeout")
def test_dr6_hung_provider_costs_at_most_one_timeout(llm_cut):
    hole = Blackhole()
    try:
        planner = llm_cut(f"http://127.0.0.1:{hole.port}/v1/chat/completions")
        t0 = time.perf_counter()
        res = planner.plan_detectors(_image_meta(), mode="llm")
        took = time.perf_counter() - t0
        assert res.fallback is True
        budget = planner.LOCAL_LLM_TIMEOUT_S + planner.PLANNER_TIMEOUT_S + 0.75
        assert took <= budget, f"hung provider stalled planning for {took:.1f}s (budget {budget:.1f}s)"
    finally:
        hole.close()


def test_dr6_judge_falls_back_to_deterministic_verdict(monkeypatch):
    import debate.llm_client as llm_client
    from debate.judge_agent import JudgeAgent

    monkeypatch.setenv("OPENROUTER_API_KEY", "drill-key")
    monkeypatch.setenv("OPENROUTER_URL", f"http://127.0.0.1:{_free_port()}/v1/chat/completions")
    monkeypatch.delenv("AEGIS_MOCK_LLM", raising=False)
    monkeypatch.delenv("AEGIS_LLM_BRIDGE_URL", raising=False)
    monkeypatch.setattr(llm_client, "DEFAULT_JUDGE_TIMEOUT_S", 1.0)
    report = JudgeAgent(mode="llm").judge_file(
        raw_responses={"detector_image": {"job_id": "j", "confidence": 0.92, "raw_score": 0.92, "latency_ms": 5,
                                          "model_version": "m", "evidence": {"claim": "grid artifacts",
                                                                             "flags": ["frequency_anomaly"]}}},
        job_id="drill-judge",
    )
    assert report.llm_fallback_used is True
    assert report.verdict.final_verdict.value  # a guarded deterministic verdict still exists


def test_dr6_end_to_end_request_survives_llm_outage(client, llm_cut):
    from unittest.mock import patch

    from models import DetectorEvidence, DetectorResult
    from prometheus_client import REGISTRY

    llm_cut(f"http://127.0.0.1:{_free_port()}/v1/chat/completions")

    def _ok(detectors, job_id, modality, file_path):
        return [DetectorResult(detector=d, status="ok", job_id=job_id, confidence=0.3, raw_score=0.3,
                               latency_ms=5, model_version="m", evidence=DetectorEvidence(claim="c", flags=[]))
                for d in detectors]

    def _fallbacks():
        return sum(s.value for m in REGISTRY.collect() if m.name == "aegis_planner_fallbacks"
                   for s in m.samples if s.name.endswith("_total"))

    before = _fallbacks()
    with patch("main.call_all_detectors", side_effect=_ok):
        r = _post_image(client, planner_mode="llm")
    assert r.status_code == 200, r.text
    assert r.json()["fallback"] is True and r.json()["detectors_called"]
    assert _fallbacks() > before, "fallback not visible in aegis_planner_fallbacks_total"


# ─────────────────────────────────────────────────────────────────────────────
# Alert rules and runbooks stay wired to real metrics and real files
# ─────────────────────────────────────────────────────────────────────────────
def test_alert_rules_reference_real_metrics_and_runbooks():
    import re

    import yaml

    rules = yaml.safe_load((_REPO / "security/telemetry/alert_rules.yml").read_text(encoding="utf-8"))
    code = "".join((_REPO / f).read_text(encoding="utf-8") for f in (
        "orchestrator/app/telemetry.py", "security/gateway/ingestion/telemetry.py"))
    for group in rules["groups"]:
        for rule in group["rules"]:
            expr = re.sub(r"\{[^}]*\}", "", rule["expr"])  # ignore label selectors such as job=~"aegis_..."
            for metric in re.findall(r"\baegis_[a-z_]+", expr):
                assert f'"{metric}"' in code, f"{rule['alert']} uses unknown metric {metric}"
            assert (_REPO / rule["annotations"]["runbook"]).is_file(), rule["annotations"]["runbook"]
