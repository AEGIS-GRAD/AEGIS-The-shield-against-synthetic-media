"""Tests for Week 13 Task 1: default-ON live-stream AI inference, startup self-test,
fail-closed behavior when unloaded, SOC telemetry surfacing, and audited overrides.
"""

from __future__ import annotations

import hashlib
import json
import os
import socket
import ssl
import subprocess
import sys
import time
from pathlib import Path

import cv2
import httpx
import numpy as np
import pytest
import yaml

REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from security.gateway.ingestion.live_inference import (  # noqa: E402
    DEFAULT_EDGE_MODEL,
    SharedEdgeModel,
    parse_live_inference_env,
    run_startup_self_test,
)
from security.tests.gateway_env import gateway_env  # noqa: E402
from security.transport.generate_certs import generate_all_service_certs  # noqa: E402
from security.transport.session_binding import client_genesis, read_session_hello  # noqa: E402

SERVER_SCRIPT = REPO_ROOT / "security" / "gateway" / "ingestion" / "server.py"
CERT_DIR = REPO_ROOT / "security" / "transport" / "certs"


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _encode_png_frame(seed: int) -> bytes:
    img = np.full((48, 64, 3), 128 + (seed % 30), dtype=np.uint8)
    ok, buf = cv2.imencode(".png", img)
    assert ok
    return buf.tobytes()


def test_parse_live_inference_defaults_to_enabled():
    cfg = parse_live_inference_env({})
    assert cfg.enabled is True
    assert cfg.config_valid is True
    assert cfg.override_reason is None


def test_parse_live_inference_audited_override_policy():
    bad = parse_live_inference_env({"AEGIS_LIVE_INFERENCE": "0", "AEGIS_SECURITY_PROFILE": "prod"})
    assert bad.config_valid is False
    assert bad.error is not None

    ok = parse_live_inference_env({
        "AEGIS_LIVE_INFERENCE": "0",
        "AEGIS_SECURITY_PROFILE": "prod",
        "AEGIS_LIVE_INFERENCE_OVERRIDE_REASON": "constrained_2core_host",
    })
    assert ok.config_valid is True
    assert ok.enabled is False
    assert ok.override_reason == "constrained_2core_host"


def test_startup_self_test_passes_and_fails_loudly(tmp_path: Path):
    SharedEdgeModel.reset_shared()
    status = run_startup_self_test()
    assert status.enabled is True
    assert status.loaded is True
    assert status.mode == "active"
    assert status.self_test_passed is True
    assert status.model_sha256 is not None

    with pytest.raises(FileNotFoundError):
        run_startup_self_test(model_path=tmp_path / "missing.onnx", verify_hash=False)

    corrupt = tmp_path / "corrupt.onnx"
    corrupt.write_bytes(b"not-a-valid-onnx-protobuf")
    with pytest.raises(Exception):
        run_startup_self_test(model_path=corrupt, verify_hash=False)
    SharedEdgeModel.reset_shared()


def test_server_exits_loudly_when_model_missing_or_override_unaudited(tmp_path: Path):
    if not (CERT_DIR / "server.crt").exists():
        generate_all_service_certs(str(CERT_DIR))

    base_env = gateway_env()
    base_env.pop("AEGIS_LIVE_INFERENCE", None)
    base_env["AEGIS_INGESTION_PORT"] = str(_free_port())
    base_env["AEGIS_DISABLE_TELEMETRY"] = "1"
    base_env["AEGIS_VAULT_DIR"] = str(tmp_path / "vault")
    base_env["AEGIS_ALERT_LOG_DIR"] = str(tmp_path / "alerts")

    env_missing = dict(base_env)
    env_missing["AEGIS_EDGE_MODEL_PATH"] = str(tmp_path / "does_not_exist.onnx")
    res_missing = subprocess.run(
        [sys.executable, str(SERVER_SCRIPT)],
        env=env_missing,
        cwd=str(REPO_ROOT),
        capture_output=True,
        text=True,
        timeout=20,
    )
    assert res_missing.returncode != 0
    assert "FATAL" in res_missing.stderr

    env_bad_override = dict(base_env)
    env_bad_override["AEGIS_LIVE_INFERENCE"] = "0"
    env_bad_override["AEGIS_SECURITY_PROFILE"] = "prod"
    env_bad_override.pop("AEGIS_LIVE_INFERENCE_OVERRIDE_REASON", None)
    res_bad = subprocess.run(
        [sys.executable, str(SERVER_SCRIPT)],
        env=env_bad_override,
        cwd=str(REPO_ROOT),
        capture_output=True,
        text=True,
        timeout=20,
    )
    assert res_bad.returncode != 0
    assert "FATAL" in res_bad.stderr


def _boot_server(tmp_path: Path, extra_env: dict[str, str]):
    if not (CERT_DIR / "server.crt").exists():
        generate_all_service_certs(str(CERT_DIR))
    ing_port = _free_port()
    tele_port = _free_port()
    metrics_path = tmp_path / f"metrics_{ing_port}.jsonl"
    log_fh = open(tmp_path / f"srv_{ing_port}.log", "w", encoding="utf-8")

    env = gateway_env()
    env.pop("AEGIS_LIVE_INFERENCE", None)
    env.pop("AEGIS_LIVE_INFERENCE_OVERRIDE_REASON", None)
    env.update({
        "AEGIS_SECURITY_PROFILE": "prod",
        "AEGIS_INGESTION_HOST": "127.0.0.1",
        "AEGIS_INGESTION_PORT": str(ing_port),
        "AEGIS_TELEMETRY_PORT": str(tele_port),
        "AEGIS_DISABLE_TELEMETRY": "0",
        "AEGIS_SESSION_BINDING": "enforce",
        "AEGIS_PRNU_CHECK_INTERVAL": "100000",
        "AEGIS_LIVE_METRICS_PATH": str(metrics_path),
        "AEGIS_VAULT_DIR": str(tmp_path / f"vault_{ing_port}"),
        "AEGIS_ALERT_LOG_DIR": str(tmp_path / f"alerts_{ing_port}"),
        **extra_env,
    })
    proc = subprocess.Popen(
        [sys.executable, str(SERVER_SCRIPT)],
        env=env,
        cwd=str(REPO_ROOT),
        stdout=log_fh,
        stderr=subprocess.STDOUT,
    )

    health_data = None
    deadline = time.time() + 30
    while time.time() < deadline:
        try:
            r = httpx.get(f"http://127.0.0.1:{tele_port}/telemetry/health", timeout=0.5)
            if r.status_code == 200:
                health_data = r.json()
                break
        except Exception:
            time.sleep(0.25)
    if health_data is None:
        proc.kill()
        log_fh.close()
        raise RuntimeError(f"Ingestion server did not expose /telemetry/health in time:\n{(tmp_path / f'srv_{ing_port}.log').read_text()}")
    return proc, ing_port, tele_port, metrics_path, health_data, log_fh


def _send_mtls_frames(ing_port: int, count: int) -> None:
    ctx = ssl.create_default_context(ssl.Purpose.SERVER_AUTH, cafile=str(CERT_DIR / "ca.crt"))
    ctx.load_cert_chain(certfile=str(CERT_DIR / "client.crt"), keyfile=str(CERT_DIR / "client.key"))
    ctx.check_hostname = False
    raw = socket.create_connection(("127.0.0.1", ing_port), timeout=10)
    with ctx.wrap_socket(raw, server_hostname="127.0.0.1") as s:
        hello = read_session_hello(s)
        h = client_genesis(hello)
        t0 = int(time.time() * 1000)
        for i in range(1, count + 1):
            frame = _encode_png_frame(i)
            h = hashlib.sha256(h.encode("utf-8") + frame).hexdigest()
            msg = json.dumps({
                "sequence_number": i,
                "timestamp_ms": t0 + i * 40,
                "frame_data": frame.hex(),
                "hash": h,
                "width": 64,
                "height": 48,
            })
            s.sendall((msg + "\n").encode("utf-8"))
            time.sleep(0.02)
    time.sleep(0.8)


def test_stock_default_on_live_inference_e2e(tmp_path: Path):
    proc, ing_port, tele_port, metrics_path, health, log_fh = _boot_server(tmp_path, {})
    try:
        li = health["live_inference"]
        assert li["enabled"] is True
        assert li["loaded"] is True
        assert li["self_test_passed"] is True
        assert li["mode"] == "active"

        _send_mtls_frames(ing_port, count=18)

        recent = []
        poll_deadline = time.time() + 8.0
        while time.time() < poll_deadline:
            recent = httpx.get(f"http://127.0.0.1:{tele_port}/telemetry/recent", timeout=2.0).json()
            if len(recent) >= 18:
                break
            time.sleep(0.25)
        assert len(recent) >= 18
        assert recent[0]["content_verified"] is False
        assert recent[0]["verdict"] != "AUTHENTIC"

        post_warmup = [ev for ev in recent if ev.get("seq", 0) >= 16]
        assert post_warmup, "Expected frames after 16-frame warmup window"
        assert any((ev.get("inference") or {}).get("window_ran") for ev in post_warmup)
        assert all(ev.get("ai_source") == "edge_inference" for ev in post_warmup)
        assert all(ev.get("content_verified") is True for ev in post_warmup)

        rows = [json.loads(line) for line in metrics_path.read_text(encoding="utf-8").splitlines() if line.strip()]
        assert any(row.get("content_verified") is True and row.get("window_ran") is True for row in rows)
    finally:
        proc.kill()
        proc.wait(timeout=10)
        log_fh.close()


def test_audited_override_refuses_content_verified(tmp_path: Path):
    proc, ing_port, tele_port, _, health, log_fh = _boot_server(
        tmp_path,
        {
            "AEGIS_LIVE_INFERENCE": "0",
            "AEGIS_LIVE_INFERENCE_OVERRIDE_REASON": "constrained_2core_host",
        },
    )
    try:
        li = health["live_inference"]
        assert li["enabled"] is False
        assert li["loaded"] is False
        assert li["mode"] == "integrity_only_override"
        assert li["override_reason"] == "constrained_2core_host"

        _send_mtls_frames(ing_port, count=3)

        recent = httpx.get(f"http://127.0.0.1:{tele_port}/telemetry/recent", timeout=2.0).json()
        assert len(recent) == 3
        for ev in recent:
            assert ev["content_verified"] is False
            assert ev["ai_source"] == "disabled_override"
            assert ev["ai_score"] is None
            assert ev["verdict"] == "INTEGRITY_ONLY"
            assert ev["verdict"] != "AUTHENTIC"
    finally:
        proc.kill()
        proc.wait(timeout=10)
        log_fh.close()


def test_compose_and_dockerfile_enable_live_inference_by_default():
    compose = yaml.safe_load((REPO_ROOT / "docker-compose.yml").read_text(encoding="utf-8"))
    ingestion = compose["services"]["ingestion"]
    assert "live" in ingestion["profiles"]
    assert any("./engine/edge_model:/app/engine/edge_model:ro" in v for v in ingestion["volumes"])
    assert any("AEGIS_LIVE_INFERENCE=${AEGIS_LIVE_INFERENCE:-1}" in e for e in ingestion["environment"])

    dockerfile = (REPO_ROOT / "security" / "gateway" / "ingestion" / "Dockerfile").read_text(encoding="utf-8")
    assert "swin3d_t_surveillance_int8.onnx" in dockerfile
    assert "streaming_rppg.py" in dockerfile
    assert "AEGIS_LIVE_INFERENCE=1" in dockerfile

    reqs = (REPO_ROOT / "security" / "gateway" / "ingestion" / "requirements.txt").read_text(encoding="utf-8")
    assert "onnxruntime==" in reqs
    assert "scipy==" in reqs
    assert DEFAULT_EDGE_MODEL.is_file()
