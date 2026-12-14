# Week 13 · Task 1 — Enable Live-Stream AI Inference by Default (M3-L22)

> **Task Metadata**
> - **Task:** `Week 13 · Task 1` (`M4 · W13 · T1`)
> - **Owner:** Omar Alaa
> - **Completed:** `2026-12-07`
> - **Commit(s):** `156d52e`
> - **Primary Artifacts:** `security/gateway/ingestion/live_inference.py`, `security/gateway/ingestion/server.py`, `security/gateway/ingestion/telemetry.py`, `security/gateway/ingestion/Dockerfile`, `security/gateway/ingestion/requirements.txt`, `docker-compose.yml`, `web/src/components/SurveillanceMonitor.jsx`, `security/tests/test_live_inference_default.py`

---

## Summary
Flips Video Swin-Tiny (swin3d_t) INT8 + Streaming rPPG inference to ON by default across ingestion, Docker, Compose, and CI, with a fail-loud startup self-test and explicit audited overrides.

## Problem & Threat Context
Live-stream AI inference defaulted to OFF (ai_score=0.10 placeholder), causing stock live deployments to broadcast VALID/AUTHENTIC verdicts without running Video Swin-Tiny or rPPG and lacking engine/edge_model inside the ingestion container.

## What Was Built
- **Default-ON Startup Self-Test & Override Policy:** Adds parse_live_inference_env() (default '1') and run_startup_self_test() validating swin3d_t_surveillance_int8.onnx SHA-256, running a (1,3,224,224) forward pass, verifying StreamingRppgDetector + scipy, and exiting FATAL on missing/tampered weights or unaudited prod overrides.
  - *Solves:* Prevents silent fail-open deployments where unloaded AI yields AUTHENTIC verdicts.
- **Fail-Closed Frame Handling & Telemetry/SOC Surfacing:** Removes ai_score=0.10 fallback; emits INTEGRITY_ONLY / UNCERTAIN / INTEGRITY_UNKNOWN with content_verified=False when AI is overridden, warming up, or errored; exposes live_inference state on /telemetry/health, SSE CONNECTED, and SurveillanceMonitor.jsx.
  - *Solves:* Operators immediately see whether live AI is ACTIVE, OVERRIDE, or UNLOADED.
- **Docker, Compose & CI Gate Packaging:** Pins onnxruntime==1.32.0 and scipy==1.17.1 in ingestion/requirements.txt, bundles engine/edge_model in Dockerfile and docker-compose.yml (AEGIS_LIVE_INFERENCE:-1), and gates test_live_inference_default.py in ci-security-gates.yml.
  - *Solves:* Stock docker compose --profile live up executes live AI out of the box.

## How It Works
1. At boot (before binding :8443), server.py calls initialize_live_inference() using parse_live_inference_env().
2. If enabled, run_startup_self_test() verifies weight SHA-256 against weights_sha256.json, executes a dummy ONNX pass, checks scipy/rPPG, and constructs LiveInferenceStage; errors exit 1 with FATAL.
3. Per frame after integrity + PRNU checks, verified frames enter LiveInferenceStage via asyncio.to_thread(); warmup frames clamp AUTHENTIC -> UNCERTAIN with content_verified=False.
4. Explicit AEGIS_LIVE_INFERENCE=0 requires AEGIS_LIVE_INFERENCE_OVERRIDE_REASON in prod and emits INTEGRITY_ONLY (never AUTHENTIC).

## Engineering Rationale
Defaulting ON with a fail-loud startup self-test guarantees stock live deployments either run verified AI models or explicitly announce INTEGRITY_ONLY.

## Key Metrics & Outcomes
| Metric | Measurement |
|---|---|
| `ON (1)` | Default AEGIS_LIVE_INFERENCE |
| `7 / 7` | New task tests passing |
| `0.10 gone` | Silent placeholder removed |

## Verification & Evidence

```bash
pytest security/tests/test_live_ingestion.py security/tests/test_required_security_ci_gates.py security/tests/test_live_inference_default.py -v
```

**Observed Outcome:** 13 passed in 33.02s covering startup self-test failure, audited override, default-ON mTLS E2E frames, and Compose/Dockerfile packaging.

### Referenced Code & Config Files
- [`security/gateway/ingestion/live_inference.py`](../../../security/gateway/ingestion/live_inference.py)
- [`security/gateway/ingestion/server.py`](../../../security/gateway/ingestion/server.py)
- [`security/gateway/ingestion/telemetry.py`](../../../security/gateway/ingestion/telemetry.py)
- [`security/gateway/ingestion/Dockerfile`](../../../security/gateway/ingestion/Dockerfile)
- [`security/gateway/ingestion/requirements.txt`](../../../security/gateway/ingestion/requirements.txt)
- [`docker-compose.yml`](../../../docker-compose.yml)
- [`web/src/components/SurveillanceMonitor.jsx`](../../../web/src/components/SurveillanceMonitor.jsx)
