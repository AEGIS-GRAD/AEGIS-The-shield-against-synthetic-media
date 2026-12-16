# Week 14 · Task 2 — Red-Team & Pen-Test the N-Frame Quarantine Loop

> **Task Metadata**
> - **Task:** `Week 14 · Task 2` (`M4 · W14 · T2`)
> - **Owner:** Omar Alaa
> - **Completed:** `2026-12-15`
> - **Branch / PR:** `feat/m4-w2-cyber-t2-quarantine-pentest`
> - **Primary Artifacts:** `security/attacks/quarantine_loop_pentest.py`, `security/tests/test_quarantine_loop_pentest.py`, `security/gateway/ingestion/quarantine.py`, `security/forensics/prnu.py`, `eval/reports/quarantine_pentest_report.json`

---

## Summary
Executes a **26-vector adversarial red-team campaign** across six attack classes directly against the N-frame quarantine loop, `VerifiedFrameRingBuffer`, `LivePRNUValidator`, live ingestion `server.py`, and `telemetry.py`; exposes and remediates **8 real vulnerabilities** (sub-threshold PRNU splice drift, malformed JPEG `NON_IMAGE_PAYLOAD` bypass, PRNU bootstrap poisoning, replayed clean-frame auto-release spoofing, unvalidated warmup fallback retention, blank `operator_id` manual release, trigger-flapping DoS auto-release cycling, and 50× post-quarantine vault/SIEM alert amplification); and verifies **26/26 blocked (0 bypassed)** post-hardening.

---

## Problem & Threat Context
Even with Week 13's `VerifiedFrameRingBuffer` (`61e22c7`) and `StreamQuarantineController` (`2af1704`) merged on `main`, running our 26-vector red-team harness directly against unhardened `main` (`2346373`) proved **8 real bypasses/DoS exposures** (`17/26` initially blocked, `9` failing baseline checks):
1. **`QLP-01` (Sub-threshold blended PRNU splice):** Crafted splices hovering just above `50.0` (`PCE = 53.78`) slipped past single-frame thresholding for 5 consecutive frames even after healthy `> 200` PCE history.
2. **`QLP-03` (Malformed JPEG bypass):** Truncated/corrupted JPEG headers (`\xff\xd8\xff...`) caused `cv2.imdecode` to return `None`, falling through to `(True, -1.0, "NON_IMAGE_PAYLOAD")`.
3. **`QLP-04` (Bootstrap poisoning):** Mixing foreign-sensor frames into the un-enrolled `1..N` bootstrap window silently baked a poisoned camera baseline (`BASELINE_ESTABLISHED`).
4. **`QLP-07` (Clean replay recovery spoof):** Replaying earlier authentic `seq=2` frames while `QUARANTINED` incremented `consecutive_clean_frames` to reach auto-release (`state=RELEASED`).
5. **`QLP-12` (Warmup fallback hygiene):** `_warmup_fallback` accepted regressed `seq`/`ts` and empty payloads, and retained stale warmup frames after `release_manual()`.
6. **`QLP-19` (Blank operator ID):** `release_manual("   ")` transitioned state with whitespace-only actor attribution.
7. **`QLP-23` (Trigger-flapping DoS):** Alternating attack -> clean-quota cycles repeated auto-release 5/5 times without hysteresis or manual lockout (`auto_releases=5, locked=False`).
8. **`QLP-24` (Post-trigger storm amplification):** 50 malicious frames sent while already `QUARANTINED` produced `50` vault incidents and `50` SIEM alerts (`suppressed=0`).

*(Vector `QLP-09` baseline check was refined to inspect payload bytes + `total_rejected` rather than `seq=2` existence from pre-quarantine frames.)*

---

## What Was Built & Hardened

| Vector Range | Category | Remediation Implemented | File(s) |
|---|---|---|---|
| `QLP-01` | Sub-threshold PRNU | Added `healthy_pce_ema` tracking and low-margin streak detection (`low_margin_ratio=1.25`, `low_margin_streak=3` when healthy EMA `>= 2 * threshold`). | [`security/forensics/prnu.py`](../../../security/forensics/prnu.py) |
| `QLP-03` | Corrupt image PRNU | Added `_looks_like_corrupt_image()` failing closed (`MALFORMED_IMAGE_PAYLOAD`) on undecodable image magic headers (`JPEG`/`PNG`/`WebP`/`BMP`) or explicit-dimension payloads `>= 32 B`, preserving short mock string compatibility. | [`security/forensics/prnu.py`](../../../security/forensics/prnu.py) |
| `QLP-04` | Bootstrap poisoning | Validates pairwise + leave-one-out residual PCE consistency across all bootstrap frames before enrolling a baseline (`BASELINE_POISONED` on mismatch). | [`security/forensics/prnu.py`](../../../security/forensics/prnu.py) |
| `QLP-07` | Replay recovery spoof | Tracks monotonic `_last_clean_seq` & `_last_clean_ts` during `QUARANTINED` recovery and resets `consecutive_clean_frames = 0` on any replay/regression. | [`security/gateway/ingestion/quarantine.py`](../../../security/gateway/ingestion/quarantine.py) |
| `QLP-12` | Warmup boundary | Rejects empty, oversized, or non-monotonic frames in `record_warmup_frame()` and clears `_warmup_fallback` on quarantine trigger and release. | [`security/gateway/ingestion/quarantine.py`](../../../security/gateway/ingestion/quarantine.py) |
| `QLP-19` | Release attribution | Requires non-empty stripped `operator_id` in `release_manual()` (`ValueError` otherwise). | [`security/gateway/ingestion/quarantine.py`](../../../security/gateway/ingestion/quarantine.py) |
| `QLP-23` | Flapping DoS | Added sliding `flapping_window_s` (`300s`), exponential clean-frame multiplier, and `max_auto_releases` (`1`) lockout (`auto_release_locked=True` until `release_manual()`). | [`security/gateway/ingestion/quarantine.py`](../../../security/gateway/ingestion/quarantine.py) |
| `QLP-24` | Storm amplification | Coalesces identical post-trigger hits within `storm_cooldown_s` (`5.0s`), incrementing `suppressed_storm_frames` while still sealing escalated trigger types. | [`security/gateway/ingestion/quarantine.py`](../../../security/gateway/ingestion/quarantine.py) |

---

## Full 26-Vector Pen-Test Matrix (`26 / 26 Blocked` Post-Hardening)

| ID | Category | Attack Vector | Post-Fix Status | Observed Result |
|---|---|---|---|---|
| `QLP-01` | `A:PRNU` | Sub-threshold blended PRNU splice (`PCE=53.78`) | **BLOCKED** | Caught on 3rd consecutive low-margin frame |
| `QLP-02` | `A:PRNU` | PRNU interval-skip splice window | **BLOCKED** | Default `PRNU_CHECK_INTERVAL=1` |
| `QLP-03` | `A:PRNU` | Malformed JPEG header (`NON_IMAGE_PAYLOAD` bypass) | **BLOCKED** | Rejected as `MALFORMED_IMAGE_PAYLOAD` |
| `QLP-04` | `A:PRNU` | Mixed-sensor bootstrap poisoning | **BLOCKED** | Rejected (`BASELINE_POISONED`, `enrolled=False`) |
| `QLP-05` | `A:PRNU` | Hard foreign-sensor PRNU splice | **BLOCKED** | Immediate `QUARANTINED`, clean frame looped |
| `QLP-06` | `B:Replay` | Same-session reused `seq` replay | **BLOCKED** | Rejected (`non_monotonic_sequence`) |
| `QLP-07` | `B:Replay` | Replayed clean frames during `QUARANTINED` | **BLOCKED** | Clean streak stays `0`, remains `QUARANTINED` |
| `QLP-08` | `B:Replay` | Cross-session nonce replay | **BLOCKED** | Distinct per-session genesis hashes |
| `QLP-09` | `B:Replay` | Post-`RELEASED` forged-chain replay | **BLOCKED** | Rejected by `VerifiedFrameRingBuffer` |
| `QLP-10` | `C:Boundary` | Trigger frame `T` leakage probe | **BLOCKED** | Zero leakage in return or public loop |
| `QLP-11` | `C:Boundary` | Post-trigger live frames `T+1..T+10` | **BLOCKED** | Excluded from loop & ring buffer (`leaks=[]`) |
| `QLP-12` | `C:Boundary` | Warmup fallback regression & post-release retention | **BLOCKED** | Non-monotonic ignored; cleared on release |
| `QLP-13` | `C:Boundary` | `INTEGRITY_ONLY`, `UNCERTAIN`, `SYNTHETIC` push | **BLOCKED** | `0` admitted to `verified_ring_buffer` |
| `QLP-14` | `D:Chain/TS` | Single-bit frame mutation vs carried hash | **BLOCKED** | Live hash chain breaks (`validate=False`) |
| `QLP-15` | `D:Chain/TS` | Timestamp stall (`delta=0`) & `+10s` clock skew | **BLOCKED** | Caught by `StreamValidator` & `ClockCheck` |
| `QLP-16` | `D:Chain/TS` | In-memory slot `frame_bytes` mutation | **BLOCKED** | Fails closed to `STANDBY_SAFE_FRAME_BYTES` |
| `QLP-17` | `D:Chain/TS` | In-memory slot swap / reorder / skipped link | **BLOCKED** | `RingBufferTamperError` on `snapshot()` |
| `QLP-18` | `D:Chain/TS` | Forged `slot_hash` with `SYNTHETIC` verdict | **BLOCKED** | Caught as `TamperKind.METADATA_TAMPERED` |
| `QLP-19` | `E:Release/Auth` | Unauth/wrong `X-SOC-Token` & blank `operator_id` | **BLOCKED** | HTTP `403`, `ValueError` on blank actor |
| `QLP-20` | `E:Release/Auth` | `allow_auto_release=False` across 50 clean frames | **BLOCKED** | Remains `QUARANTINED` |
| `QLP-21` | `E:Release/Auth` | TCP disconnect & mTLS reconnect reset attempt | **BLOCKED** | Reconnect inherits `QUARANTINED` state |
| `QLP-22` | `E:Release/Auth` | Public `/live/frame/{id}` SOC field probe | **BLOCKED** | Strictly 6 public frame keys only |
| `QLP-23` | `F:DoS/Race` | 5-cycle trigger-flapping DoS | **BLOCKED** | Locks `auto_release_locked=True` after 1 auto-release |
| `QLP-24` | `F:DoS/Race` | 50-frame post-trigger vault/SIEM storm | **BLOCKED** | `vault_incidents=1, alerts=1, suppressed=49` |
| `QLP-25` | `F:DoS/Race` | Multi-thread trigger/reader concurrency race | **BLOCKED** | `0` errors, `0` leaks |
| `QLP-26` | `F:DoS/Race` | Oversized frame & memory cap exhaustion | **BLOCKED** | Oversized rejected; buffer stays `<= 4096 B` |

---

## Verification & Evidence

```bash
python security/attacks/quarantine_loop_pentest.py --json-out eval/reports/quarantine_pentest_report.json
pytest security/tests/test_quarantine_loop_pentest.py security/tests/test_stream_quarantine.py security/tests/test_verified_ring_buffer.py security/tests/test_prnu.py security/tests/test_required_security_ci_gates.py -v -rs
```

### Referenced Code & Artifacts
- [`security/attacks/quarantine_loop_pentest.py`](../../../security/attacks/quarantine_loop_pentest.py)
- [`security/tests/test_quarantine_loop_pentest.py`](../../../security/tests/test_quarantine_loop_pentest.py)
- [`security/gateway/ingestion/quarantine.py`](../../../security/gateway/ingestion/quarantine.py)
- [`security/forensics/prnu.py`](../../../security/forensics/prnu.py)
- [`security/tests/test_prnu.py`](../../../security/tests/test_prnu.py)
- [`eval/reports/quarantine_pentest_report.json`](../../../eval/reports/quarantine_pentest_report.json)
