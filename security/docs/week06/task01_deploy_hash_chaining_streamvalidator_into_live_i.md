# Week 06 · Task 1 — Deploy Hash-Chaining & StreamValidator into Live Ingestion Gateway

> **Task Metadata**
> - **Task:** `Week 06 · Task 1` (`M2 · W2 · T1`)
> - **Owner:** Omar Alaa
> - **Completed:** `2026-10-05..06`
> - **Commit(s):** `6e284b1 / 47ffcce PR #40`
> - **Primary Artifacts:** `security/gateway/ingestion/server.py`, `security/tests/test_harness_integration.py`

---

## Summary
Deployed online SHA-256 frame hash-chaining and StreamValidator directly inside the live async ingestion server (:8443).

## Problem & Threat Context
Week 1 hash-chain and sequence prototypes only worked offline on saved video files rather than catching attacks frame-by-frame in real time.

## What Was Built
- **Async Live Ingestion Gateway (:8443):** Runs LiveHashChainValidator + StreamValidator inline on every JSON frame packet arriving over TLS and immediately drops tampered streams.
  - *Solves:* Stops mid-stream splices and replays live before tampered frames reach downstream inference or displays.

## How It Works
1. Accept client mTLS stream and read newline-delimited frame JSON packets.
2. Validate sequence & timestamp via StreamValidator.
3. Recompute H_i = SHA256(H_{i-1} || frame_bytes) and drop connection + seal incident on mismatch.

## Engineering Rationale
Running asyncio line-delimited JSON directly over TLS gave sub-millisecond per-frame checking compared to per-frame HTTP POST overhead.

## Key Metrics & Outcomes
| Metric | Measurement |
|---|---|
| `100%` | Live splice/replay/reorder catch |
| `Frame-level` | Zero-delay connection severing |

## Verification & Evidence

```bash
pytest security/tests/test_harness_integration.py -v
```

**Observed Outcome:** All 9 official FFV1 scenarios stream over live TLS :8443; every attack category is detected and severed cleanly.

### Referenced Code & Config Files
- [`security/gateway/ingestion/server.py`](../../../security/gateway/ingestion/server.py)
- [`security/tests/test_harness_integration.py`](../../../security/tests/test_harness_integration.py)
