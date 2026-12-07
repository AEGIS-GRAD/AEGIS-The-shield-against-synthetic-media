# Week 05 · Task 3 — Implement Recursive SHA-256 Frame Hash-Chaining Prototype

> **Task Metadata**
> - **Task:** `Week 05 · Task 3` (`M2 · W1 · T3`)
> - **Owner:** Omar Alaa
> - **Completed:** `2026-09-28`
> - **Commit(s):** `08f759b / 2273ac9 PR #28`
> - **Primary Artifacts:** `security/forensics/hash_chain.py`, `security/tests/test_hash_chain.py`

---

## Summary
Built FrameHashChain linking each video frame's SHA-256 digest to the previous frame's hash so any splice, drop, or reorder breaks the chain.

## Problem & Threat Context
An attacker who rewrites sequence numbers and timestamps smoothly passes StreamValidator checks after replacing or deleting frames.

## What Was Built
- **FrameHashChain (hash_chain.py):** Computes H_i = SHA256(H_{i-1} || frame_bytes) from a genesis hash across video frames.
  - *Solves:* Catches single dropped, inserted, modified, or swapped frames instantaneously and pinpoints the exact frame index.

## How It Works
1. Initialize current_hash from session genesis hash.
2. Hash UTF-8 previous digest concatenated with raw frame bytes.
3. Verify each arriving frame reproduces expected chain hash at exact frame index.

## Engineering Rationale
Prototype originally used static SHA256('AEGIS_GENESIS'), which meant two sessions started identically—M3W3T6 fixed that with nonce-bound session_hello genesis.

## Key Metrics & Outcomes
| Metric | Measurement |
|---|---|
| `2 passed` | test_hash_chain.py assertions |
| `0.0058 ms` | Measured hash latency per frame |
| `Exact frame` | Pinpoints dropped frame #5 |

## Verification & Evidence

```bash
pytest security/tests/test_hash_chain.py -v
```

**Observed Outcome:** 2 passed (happy path clean stream + exact anomaly detection on dropped frame #5).

### Referenced Code & Config Files
- [`security/forensics/hash_chain.py`](../../../security/forensics/hash_chain.py)
- [`security/tests/test_hash_chain.py`](../../../security/tests/test_hash_chain.py)
