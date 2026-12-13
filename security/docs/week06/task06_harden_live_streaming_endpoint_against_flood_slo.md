# Week 06 · Task 6 — Harden Live Streaming Endpoint Against Flood & Slowloris DoS

> **Task Metadata**
> - **Task:** `Week 06 · Task 6` (`M2 · W2 · T6`)
> - **Owner:** Yassine Yasser
> - **Completed:** `2026-10-10`
> - **Commit(s):** `5a168b1 PR #48`
> - **Primary Artifacts:** `security/gateway/ingestion/server.py`, `security/tests/test_stream_dos_hardening.py`

---

## Summary
Added global & per-IP socket limits, per-camera token-bucket FPS throttling, idle Slowloris timeouts, and 10 MB frame caps.

## Problem & Threat Context
A compromised camera or spoofed client flooding 5,000 FPS, opening hundreds of silent connections, or sending 1 GB JSON lines crashes ingestion.

## What Was Built
- **StreamConnectionManager & StreamRateLimiter:** Enforces MAX_CONCURRENT_STREAMS=20, MAX_STREAMS_PER_IP=5, 10s idle timeout, 60 FPS token bucket (burst 30), and 10 MB line ceiling.
  - *Solves:* Sheds flood traffic cleanly while keeping healthy parallel camera feeds uninterrupted.

## How It Works
1. Acquire per-IP & global connection slot via asyncio lock on TLS connect.
2. Wrap socket readline in asyncio.wait_for(..., timeout=10.0) & max 10 MB.
3. Consume token from per-stream token bucket (60 FPS refill, burst 30) on every frame.

## Engineering Rationale
Testing under live attack vector L08 in Week 12 confirmed an abusive flood camera drops cleanly while healthy concurrent cameras continue unharmed.

## Key Metrics & Outcomes
| Metric | Measurement |
|---|---|
| `5 passed` | test_stream_dos_hardening.py |
| `20 / 5` | Global / per-IP stream caps |
| `10s / 10 MB` | Idle timeout & line limit |

## Verification & Evidence

```bash
pytest security/tests/test_stream_dos_hardening.py -v
```

**Observed Outcome:** 5 passed verifying flood FPS shedding, IP/global slot caps, Slowloris disconnect, and 12 MB line rejection.

### Referenced Code & Config Files
- [`security/gateway/ingestion/server.py`](../../../security/gateway/ingestion/server.py)
- [`security/tests/test_stream_dos_hardening.py`](../../../security/tests/test_stream_dos_hardening.py)
