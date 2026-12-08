# Week 10 · Task 4 — Automated Real-Camera RTSP-to-mTLS Ingestion Bridge

> **Task Metadata**
> - **Task:** `Week 10 · Task 4` (`M3 · W2 · T4`)
> - **Owner:** hassanen
> - **Completed:** `2026-11-15`
> - **Commit(s):** `18d4faf PR #84`
> - **Primary Artifacts:** `security/gateway/rtsp_bridge/bridge.py`, `security/gateway/rtsp_bridge/Dockerfile`, `docker-compose.yml`

---

## Summary
Built a containerized bridge connecting standard commercial RTSP cameras / MediaMTX streams directly into AEGIS's mTLS :8443 ingestion gateway.

## Problem & Threat Context
Standard IP cameras speak plain RTSP/RTP and don't natively compute AEGIS's per-frame SHA-256 hash chain or speak our mTLS :8443 JSON framing protocol.

## What Was Built
- **aegis_rtsp_bridge Sidecar:** Decodes RTSP via TCP-forced FFmpeg/OpenCV, negotiates session_hello genesis nonces, chains SHA-256 frame hashes, and streams over mTLS to ingestion.
  - *Solves:* Lets real commercial cameras and simulated MediaMTX camera feeds plug into protected ingestion in one command.

## How It Works
1. Wait until CA & camera cert/key are provisioned at /certs.
2. Open RTSP feed with OPENCV_FFMPEG_CAPTURE_OPTIONS=rtsp_transport;tcp.
3. Perform mTLS connect + session_hello genesis negotiation -> hash-chain every captured frame at target FPS.

## Engineering Rationale
Running the bridge as an edge sidecar leaves unmodified camera firmware untouched while wrapping legacy RTSP inside cryptographic transport and chaining.

## Key Metrics & Outcomes
| Metric | Measurement |
|---|---|
| `1 command` | docker compose --profile live up |
| `v1 binding` | Upgraded with session nonces in M3W3T6 |

## Verification & Evidence

```bash
docker compose --profile live up -d mediamtx ingestion rtsp_bridge
```

**Observed Outcome:** Bridges live RTSP feeds seamlessly through mTLS, StreamValidator, Hash Chain, and PRNU verification.

### Referenced Code & Config Files
- [`security/gateway/rtsp_bridge/bridge.py`](../../../security/gateway/rtsp_bridge/bridge.py)
- [`security/gateway/rtsp_bridge/Dockerfile`](../../../security/gateway/rtsp_bridge/Dockerfile)
- [`docker-compose.yml`](../../../docker-compose.yml)
