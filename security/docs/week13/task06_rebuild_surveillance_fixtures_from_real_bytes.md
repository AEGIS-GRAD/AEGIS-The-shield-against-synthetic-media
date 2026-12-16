# Week 13 · Task 6 — Rebuild Surveillance Ground-Truth & Judge Fixtures from Real Bytes (M2-L12, M2-L13)

> **Task Metadata**
> - **Task:** `Week 13 · Task 6` (`M4 · W13 · T6`)
> - **Owner:** Yassine Yasser
> - **Completed:** `2026-12-07..13`
> - **Commit(s):** `05a6498 / 9f3c277` (merged via PR `#127` · `5c596b7`)
> - **Primary Artifacts:** `security/stream_integrity/byte_integrity.py`, `security/attacks/generate_attack_streams.py`, `security/forensics/baselines/camera-001.npy`, `security/forensics/baselines/camera-001.provenance.json`, `security/tests/test_fixture_provenance.py`, `live_pipeline/test_fused_surveillance_pipeline.py`

---

## Summary
Replaces synthetic/hard-coded surveillance test constants with fixtures produced from actual camera/video bytes and real sensor residuals (`M2-L12`, `M2-L13`), and enforces a single byte-verified telemetry path (`byte_integrity.py`) so fusion benchmarks and tests compute `hash_chain_ok`, sequence/timestamp anomalies, and PRNU scores solely from decoded bytes rather than scenario labels.

---

## Problem & Threat Context
Earlier surveillance fusion tests/benchmarks inferred `hash_chain_ok` and `prnu_ok` directly from scenario names or hand-crafted mock constants, guaranteeing inflated detection metrics that could still pass on fabricated payloads. True forensic ground-truthing requires real byte-derived captures, genuine sensor PRNU baselines (`camera-001.provenance.json`), and tamper variants produced by physically modifying frames and hash links.

---

## What Was Built
- **Real-Byte Integrity Evaluator (`security/stream_integrity/byte_integrity.py`):**
  - Recomputes `SHA-256(prev_link || raw BGR frame bytes)` (`ChainVerifier`) from decoded frames and compares against `manifest.csv: chain_hash`, checks monotonic timestamps/sequences via `StreamValidator`, and runs `LivePRNUValidator` without reading `is_tampered` or scenario names.
- **Rebuilt Attack-Stream Fixtures & Provenance (`generate_attack_streams.py`, `camera-001.provenance.json`):**
  - Regenerated genuine streams and real-byte tampered captures across all 9 attack-harness categories (`clean`, `splice_*`, `replay_*`, `reorder_*`, `prnu_splice`, `auth_bypass`) plus authentic `camera-001.npy` baseline provenance.
- **Provenance Enforcement Tests (`security/tests/test_fixture_provenance.py`):**
  - Verifies fixture hashes, provenance manifests, and byte-level tamper detection; wired into `.github/workflows/ci-security-gates.yml` (`attack-harness`).

---

### Referenced Code & Artifacts
- [`security/stream_integrity/byte_integrity.py`](../../../security/stream_integrity/byte_integrity.py)
- [`security/attacks/generate_attack_streams.py`](../../../security/attacks/generate_attack_streams.py)
- [`security/forensics/baselines/camera-001.provenance.json`](../../../security/forensics/baselines/camera-001.provenance.json)
- [`security/tests/test_fixture_provenance.py`](../../../security/tests/test_fixture_provenance.py)
- [`live_pipeline/test_fused_surveillance_pipeline.py`](../../../live_pipeline/test_fused_surveillance_pipeline.py)
