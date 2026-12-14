# Week 07 · Task 6 — Multi-Feed 32-Stream Transport Scalability & Load Test

> **Task Metadata**
> - **Task:** `Week 07 · Task 6` (`M2 · W3 · T6`)
> - **Owner:** Omar Alaa
> - **Completed:** `2026-10-17..18`
> - **Commit(s):** `ab8f396 PR #58 + 2a54588 PR #59`
> - **Primary Artifacts:** `eval/scripts/load_test_streaming_pipeline.py`, `eval/reports/streaming_load_test_report.md`, `eval/reports/streaming_load_test_raw.csv`

---

## Summary
Benchmarked concurrent mTLS + hash-chain + PRNU ingestion across 1 to 32 simultaneous camera feeds to measure throughput ceilings.

## Problem & Threat Context
Security checks that look fast on 1 test video could bottleneck sockets or melt CPU when 16–32 cameras stream concurrently.

## What Was Built
- **VirtualCameraFeed Load Harness:** Spawns 1..32 async TLS camera clients streaming chained frames simultaneously against port 8443 and records retention & write latency.
  - *Solves:* Proves transport-layer cryptographic verification scales past 30 simultaneous feeds with sub-millisecond socket overhead.

## How It Works
1. Spawn N parallel VirtualCameraFeed coroutines over real mTLS connections.
2. Measure frames delivered vs dropped, aggregate FPS, and p95 latency across tiers 1..32.
3. Emit raw CSV + markdown scalability report.

## Engineering Rationale
Transport test intentionally used ai_score stub (`0.10`, limitation M2-L15); closed honestly in M3W2T6 (`load_test_live_inference.py`), which proved 2 feeds @ 25 FPS when full INT8 Video Swin-Tiny + rPPG ran on CPU.

## Key Metrics & Outcomes
| Metric | Measurement |
|---|---|
| `32 feeds` | Sustained simultaneously |
| `783.23 FPS` | Aggregate verified throughput |
| `0.09–0.13 ms` | Transport write latency |

## Verification & Evidence

```bash
python eval/scripts/load_test_streaming_pipeline.py --tiers 1 2 4 8 16 32
```

**Observed Outcome:** Sustained 32 concurrent feeds at >=97.9% frame retention and 0 socket drops.

### Referenced Code & Config Files
- [`eval/scripts/load_test_streaming_pipeline.py`](../../../eval/scripts/load_test_streaming_pipeline.py)
- [`eval/reports/streaming_load_test_report.md`](../../../eval/reports/streaming_load_test_report.md)
- [`eval/reports/streaming_load_test_raw.csv`](../../../eval/reports/streaming_load_test_raw.csv)
