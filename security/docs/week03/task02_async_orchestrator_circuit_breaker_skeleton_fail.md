# Week 03 · Task 2 — Async Orchestrator Circuit Breaker Skeleton (Fail-Fast Resilience)

> **Task Metadata**
> - **Task:** `Week 03 · Task 2` (`M1 · W3 · T2`)
> - **Owner:** Omar Alaa
> - **Completed:** `2026-09-13..17`
> - **Commit(s):** `474aa46 / 08aebd0 PR #12`
> - **Primary Artifacts:** `orchestrator/app/circuit_breaker.py`, `orchestrator/app/dispatch.py`, `orchestrator/tests/test_circuit_breaker.py`

---

## Summary
Implemented an async CLOSED/OPEN/HALF_OPEN circuit breaker wrapping every orchestrator-to-detector HTTP call.

## Problem & Threat Context
If one GPU detector hangs or crashes, naive timeouts make every user request wait 30 seconds and exhaust FastAPI worker pools.

## What Was Built
- **Async CircuitBreaker Class:** Counts consecutive failures (threshold=3) and slow-latency windows, flipping to OPEN (5s recovery cooldown) then HALF_OPEN probe.
  - *Solves:* Short-circuits dead detectors in milliseconds while keeping unaffected modalities online.

## How It Works
1. Dispatch requests via dispatch.call_all_detectors -> _call_one -> breaker.call_async().
2. Increment failure counter on HTTP error/timeout or sliding latency > threshold.
3. At 3 failures, enter OPEN state and raise CircuitBreakerOpenException cleanly.
4. Export gauge state (0=CLOSED, 1=HALF_OPEN, 2=OPEN) to Prometheus metrics.

## Engineering Rationale
Running circuit state per detector lets video-classifier trip without blocking AASIST audio or Desklib text calls. Re-tested live by killing a real detector HTTP server in M3W4T3 (DR-1).

## Key Metrics & Outcomes
| Metric | Measurement |
|---|---|
| `3 fails` | Trip threshold to OPEN state |
| `< 2 s` | Verified DR-1 tripped rejection |
| `Auto` | HALF_OPEN self-healing probe |

## Verification & Evidence

```bash
python orchestrator/tests/test_circuit_breaker.py
```

**Observed Outcome:** Verifies CLOSED -> OPEN after 3 consecutive errors -> immediate fast-fail -> HALF_OPEN recovery -> CLOSED.

### Referenced Code & Config Files
- [`orchestrator/app/circuit_breaker.py`](../../../orchestrator/app/circuit_breaker.py)
- [`orchestrator/app/dispatch.py`](../../../orchestrator/app/dispatch.py)
- [`orchestrator/tests/test_circuit_breaker.py`](../../../orchestrator/tests/test_circuit_breaker.py)
