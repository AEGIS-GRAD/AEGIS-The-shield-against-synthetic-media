# AEGIS AI Interactive Defense Walkthrough — Rehearsal Log

- **Rehearsed (UTC):** `2026-12-25T19:50:56.878247+00:00`
- **Mode:** `rehearsal` | **Device:** `CUDA`
- **Slow-Model Fallback Threshold:** `8.0 s`
- **Pre-Staged Manifest:** `demo/defense_walkthrough/manifest.json` (`sha256=688daa163adae1ff...`)

## 1. Measured Rehearsal Timings

| Segment | Component | Measured Time (ms) | Status |
| :--- | :--- | ---: | :---: |
| Case 1.1 | Two-stage orchestration + rPPG optical gate | 3828.51 | PASS |
| Case 1.2 | Frozen Video Classifier (`v2.1`) + Grad-CAM overlay | 440.89 | PASS |
| Case 1.3 | 3-Round Judge debate + grounded citation check | 8.39 | PASS |
| Case 1.4 | Offline court bundle verify (`aegis_verify.py`) | 238.13 | PASS |
| Case 2 | Hard cases (`EC-01`, `EC-05`, `EC-07`) escalation | 4.82 | PASS |
| Fallback | Slow-model pre-staged snapshot load + SHA-256 check | 23.15 | PASS |

## 2. Verified Outcomes

- **Case 1 (`demo/defense_walkthrough/inputs/case1_faceswap_synthetic.mp4`):** raw=0.993972, calibrated=0.998992, peak_frame=9 (0.99904), Judge=**SYNTHETIC** (`citations_valid=True`), Court Bundle=`VERIFIED`.
- **Case 2A (`EC-01` Low-Light Video):** `optical_flags=['rppg_gate_low_luminance']` -> **INTEGRITY_UNKNOWN**.
- **Case 2B (`EC-05` OOD Human Text):** Rule 8d -> **UNCERTAIN** (`score=0.6202`).
- **Case 2C (`EC-07` Conflicting Bundle):** `drivers=['audio']` -> **UNCERTAIN** (`score=0.91`).
- **Slow-Model Fallback Branch:** Verified (`sha256_matched=True`, load time `23.15 ms`).
