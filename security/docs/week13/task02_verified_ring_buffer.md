# Week 13 · Task 2 — Build the N-Frame Verified Ring Buffer

> **Task Metadata**
> - **Task:** `Week 13 · Task 2` (`M4 · W13 · T2`)
> - **Owner:** Omar Alaa
> - **Completed:** `2026-12-12`
> - **Branch / PR:** `feat/week13-task2-verified-ring-buffer`
> - **Primary Artifacts:** `security/stream_integrity/verified_ring_buffer.py`, `security/gateway/ingestion/quarantine.py`, `security/gateway/ingestion/server.py`, `security/tests/test_verified_ring_buffer.py`, `eval/scripts/benchmark_verified_ring_buffer.py`, `eval/reports/verified_ring_buffer_benchmark.json`

---

## Summary
Implements a thread-safe, fail-closed, cryptographically linked N-frame verified ring buffer (`VerifiedFrameRingBuffer`) that admits only frames passing all four live verification gates (`hash_chain_ok`, `timestamp_ok`, `prnu_ok`, `content_verified=True` + `verdict=="AUTHENTIC"`), integrates it into `StreamQuarantineController` and the live ingestion server (`:8443`), validates tamper-evidence across mutated/reordered/skipped-hash attacks, and benchmarks concurrency at 8 and 16 feeds.

---

## Problem & Threat Context
In Month 4 Task 3, `AuthenticFrameRingBuffer` wrapped a plain Python `deque(maxlen=N)` storing unlinked `BufferedFrame` objects, and `server.py` still pushed `INTEGRITY_ONLY` and `UNCERTAIN` frames into it. That left three gaps:
1. Unverified or partially verified frames could enter the standby loop buffer.
2. In-memory modifications to a stored frame, verification score, or slot ordering could not be detected before serving a quarantined loop.
3. Frame payload memory had no per-feed byte ceiling beyond frame count `N`.

---

## What Was Built
- **Tamper-Evident Ring Buffer Library (`security/stream_integrity/verified_ring_buffer.py`):**
  - Configurable capacity `N` (`AEGIS_RING_BUFFER_SIZE`, fallback `AEGIS_QUARANTINE_LOOP_FRAMES`, default `30`), per-feed byte cap (`AEGIS_RING_BUFFER_MAX_BYTES`, default `16 MiB`), and max content score (`AEGIS_RING_BUFFER_MAX_CONTENT_SCORE`, default `0.5`).
  - Immutable `FrameVerificationResult` + `VerifiedFrameSlot` cryptographically binding `frame_sha256`, `chain_hash`, verification evidence, `prev_slot_hash`, and canonical JSON `slot_hash`.
- **Fail-Closed Quarantine & Ingestion Wiring (`quarantine.py`, `server.py`):**
  - `server.py` now admits frames to `verified_ring_buffer` strictly when `verdict == "AUTHENTIC"` and `content_verified is True`, while keeping AI-warmup (`UNCERTAIN`) display isolated in `_warmup_fallback` so `verified_ring_buffer` stays clean and `INTEGRITY_ONLY` never enters either buffer.
  - `trigger_quarantine()` runs `snapshot(verify=True)` and fails closed to `STANDBY_SAFE_FRAME_BYTES` if `RingBufferTamperError` is raised.
- **Tamper-Evidence Suite & 8/16-Feed Benchmark (`test_verified_ring_buffer.py`, `benchmark_verified_ring_buffer.py`):**
  - 26 unit/integration tests covering fail-closed admission rejections, `FRAME_MUTATED`, `SLOT_REORDERED`, `HASH_LINK_SKIPPED`, `METADATA_TAMPERED`, `CHAIN_ROOT_MISMATCH`, capacity/memory eviction, underfill (`0` and `k < N`), and 16-feed concurrency.

---

## Eviction, Memory Cap & Underfill Policy
1. **Admission Gate (Fail-Closed):** Refuses entry unless `hash_chain_ok`, `timestamp_ok`, `prnu_ok`, and `content_verified` are `True`, `verdict == "AUTHENTIC"`, `0.0 <= content_score < max_content_score`, `chain_hash` is non-empty, `frame_bytes` is non-empty and `<= max_memory_bytes`, and `sequence_number` / `timestamp_ms` advance monotonically.
2. **Eviction Policy & Memory Cap:** FIFO oldest-first eviction triggers whenever `len(slots) >= capacity_n` OR `current_memory_bytes + len(frame_bytes) > max_memory_bytes`. On each eviction, `tail_anchor_hash` advances to `evicted_slot.slot_hash` (initially seeded from `SHA-256("AEGIS_VERIFIED_RING_GENESIS|" + camera_id)`), keeping `tail_anchor_hash -> slot[0] -> ... -> head_slot_hash` continuously verifiable across unbounded wraparounds.
3. **Underfill Behavior (`0` and `k < N`):**
   - `0` verified frames: `snapshot(verify=True)` returns non-blocking `RingBufferSnapshot(slots=(), empty=True, underfilled=True, available=0)`. When quarantined with `0` verified frames, `StreamQuarantineController` falls back to `STANDBY_SAFE_FRAME_BYTES` (or pre-trigger `_warmup_fallback` during rPPG warmup).
   - `k < N` verified frames: returns all `k` chronological verified slots with `empty=False, underfilled=True, available=k`; downstream loopers cycle across those `k` verified frames without blocking or synthesizing dummy bytes.

---

## 8-Feed & 16-Feed Benchmark Results (`32 KiB` frames, `300` frames/feed, `4 MiB`/feed cap)

| Feeds | Window `N` | Aggregate FPS | Per-Feed FPS | Push `p50` / `p95` (ms) | `verify_integrity()` `p95` (ms) | Tracked Buffer RAM | `tracemalloc` Peak Overhead | Integrity Failures |
|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| `8` | `30` | `9,652.06` | `1,206.51` | `0.7446 / 1.6393` | `0.7714` | `7.500 MB` (`cap 32.0 MB`) | `0.245 MB` | `0` |
| `8` | `60` | `9,785.26` | `1,223.16` | `0.7307 / 1.7204` | `1.5514` | `15.000 MB` (`cap 32.0 MB`) | `0.346 MB` | `0` |
| `16` | `30` | `7,778.14` | `486.13` | `1.9516 / 3.8864` | `0.8358` | `15.000 MB` (`cap 64.0 MB`) | `0.468 MB` | `0` |
| `16` | `60` | `9,258.08` | `578.63` | `1.5907 / 3.4737` | `1.8709` | `30.000 MB` (`cap 64.0 MB`) | `0.680 MB` | `0` |

Every 16-feed configuration sustains **486–578 FPS per camera** (~16x–19x above the 30 FPS real-time surveillance target) with sub-2 ms integrity verification and bounded memory.

---

## Verification & Evidence

```bash
pytest security/tests/test_verified_ring_buffer.py security/tests/test_stream_quarantine.py security/tests/test_live_inference_default.py security/tests/test_required_security_ci_gates.py security/tests/test_hash_chain.py -v -rs
python eval/scripts/benchmark_verified_ring_buffer.py
```

### Referenced Code & Artifacts
- [`security/stream_integrity/verified_ring_buffer.py`](../../../security/stream_integrity/verified_ring_buffer.py)
- [`security/gateway/ingestion/quarantine.py`](../../../security/gateway/ingestion/quarantine.py)
- [`security/gateway/ingestion/server.py`](../../../security/gateway/ingestion/server.py)
- [`security/tests/test_verified_ring_buffer.py`](../../../security/tests/test_verified_ring_buffer.py)
- [`eval/scripts/benchmark_verified_ring_buffer.py`](../../../eval/scripts/benchmark_verified_ring_buffer.py)
- [`eval/reports/verified_ring_buffer_benchmark.json`](../../../eval/reports/verified_ring_buffer_benchmark.json)
