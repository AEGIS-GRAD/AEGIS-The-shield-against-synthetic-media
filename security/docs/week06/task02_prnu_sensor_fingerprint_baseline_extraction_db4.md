# Week 06 · Task 2 — PRNU Sensor-Fingerprint Baseline Extraction (db4 DWT + PCE)

> **Task Metadata**
> - **Task:** `Week 06 · Task 2` (`M2 · W2 · T2`)
> - **Owner:** Omar Alaa
> - **Completed:** `2026-10-05..06`
> - **Commit(s):** `46333df PR #41`
> - **Primary Artifacts:** `security/forensics/prnu.py`, `security/gateway/validator/app/prnu_extractor.py`, `security/tests/test_prnu.py`

---

## Summary
Built Photo-Response Non-Uniformity noise extraction using 4-level db4 wavelets + Wiener filtering and Peak-to-Correlation Energy (PCE).

## Problem & Threat Context
If an attacker steals a camera's TLS certificate and generates a fresh valid SHA-256 hash chain on pre-recorded footage from a different camera, cryptography alone cannot tell.

## What Was Built
- **PRNUExtractor (prnu.py):** Separates micro-level silicon sensor fixed-pattern noise from scene pixels via 2D DWT + Wiener denoising and checks correlation via FFT PCE (threshold 50.0).
  - *Solves:* Verifies physical hardware provenance independently of digital keys or metadata.

## How It Works
1. Enroll baseline reference fingerprint across N known clean frames from camera.
2. For test frame, decompose with pywt.wavedec2('db4', level=4) and filter local variance.
3. Compute normalized 2D FFT cross-correlation and Peak-to-Correlation Energy (PCE >= 50.0).

## Engineering Rationale
Week 11 real-camera validation (`prnu_real_camera_eval.py`) revealed that web-recompressed footage weakens pure silicon attribution unless un-recompressed footage is tested (honestly tracked in R-07).

## Key Metrics & Outcomes
| Metric | Measurement |
|---|---|
| `6 passed` | test_prnu.py checks |
| `122,884 vs 15.5` | Calibrated auth vs spoof PCE |
| `0.796 ms/fr` | Amortized overhead (interval=10) |

## Verification & Evidence

```bash
pytest security/tests/test_prnu.py -v
```

**Observed Outcome:** 6 passed validating baseline generation, authentic PCE pass, foreign sensor fail, and LivePRNUValidator.

### Referenced Code & Config Files
- [`security/forensics/prnu.py`](../../../security/forensics/prnu.py)
- [`security/gateway/validator/app/prnu_extractor.py`](../../../security/gateway/validator/app/prnu_extractor.py)
- [`security/tests/test_prnu.py`](../../../security/tests/test_prnu.py)
