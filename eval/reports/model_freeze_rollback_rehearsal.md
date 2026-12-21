# AEGIS Model & Calibrator Freeze — Promotion Gate & Rollback Rehearsal Log

- **Generated (UTC):** `2026-12-21T20:40:10.262471+00:00`
- **Freeze Tag:** `m4-w3-model-freeze-v1.0`
- **Git Commit (Base):** `998175d`
- **Pinned Smoke Manifest:** `eval/manifests/freeze_smoke_set.json` (`sha256=d0ada0e7fee82b80...`)
- **Post-Freeze Registry SHA-256:** `d5cf6624082fd77ebee9b510cdf23cbc50f3d739eccf154c58a4c87671e65994`
- **Full Verification (`verify_all`):** `True`

---

## 1. Final Promotion Gate Runs (All 4 Modalities)

| Modality | Frozen Entry ID | Model Version | Calibrator | Gate Checks | N | AUROC | Acc | Cal ECE | Avg Lat (ms) | Device |
| :--- | :--- | :--- | :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: |
| **video** | `video-classifier@2.1.0-hardneg-finetuned` | `efficientnet-b0-df40-hardneg-v2.1` | `2.1.0` | **5/5 PASS** | 2 | 1.0 | 0.5 | 0.4462 | 1980.15 | `CUDA` |
| **image** | `image@1.0.0-commfor` | `commfor-model-384-fp16` | `2.0.0` | **5/5 PASS** | 8 | 1.0 | 1.0 | 0.3266 | 22.93 | `CUDA` |
| **text** | `detector_text@1.0.0-asis` | `desklib-v1.01-fp16` | `2.0.0` | **5/5 PASS** | 10 | 1.0 | 0.9 | 0.1141 | 159.92 | `CUDA` |
| **audio** | `aasist@1.0.0-asvspoof19` | `aasist-v1.0` | `2.0.0` | **5/5 PASS** | 8 | 1.0 | 0.875 | 0.1654 | 15.05 | `CUDA` |

---

## 2. Rollback & Roll-Forward Rehearsal (Pinned Smoke-Set Output Parity)

| Detector | Rehearsal Type | Active -> Rollback -> Restored | Rollback Output Parity (`max_abs_diff`) | Roll-Forward / Repeat Parity (`max_abs_diff`) | Manifest Schema Valid | Status |
| :--- | :--- | :--- | :---: | :---: | :---: | :---: |
| `video-classifier` | Two-version rollback & roll-forward | `2.1.0 -> 2.0.0 -> 2.1.0` | raw=0.0, cal=0.0 (IDENTICAL) | raw=0.0, cal=0.0 (IDENTICAL) | `True` | **PASS** |
| `detector_text` | Two-version promote & rollback restore | `1.0.0-asis -> 1.1.0-lora -> 1.0.0-asis` | raw=0.0, cal=0.0 (IDENTICAL) | raw=0.0, cal=0.0 (IDENTICAL) | `True` | **PASS** |
| `image` | Single-checkpoint deterministic smoke parity | `1.0.0-commfor (Run 1 == Run 2)` | N/A (single checkpoint) | raw=0.0, cal=0.0 (IDENTICAL) | `True` | **PASS** |
| `aasist` | Single-checkpoint deterministic smoke parity | `1.0.0-asvspoof19 (Run 1 == Run 2)` | N/A (single checkpoint) | raw=0.0, cal=0.0 (IDENTICAL) | `True` | **PASS** |

---

## 3. Post-Freeze Fail-Closed Enforcement Check

- **Attempted Un-Tagged Promotion:** `detector_text@1.1.0-lora-finetuned` (no `new_tag` supplied)
- **Promotion Gate Refused:** `True` (`failed_checks=['registry_freeze_policy']`)
- **Direct `activate_entry` Raised `RegistryFrozenError`:** `True`
- **`registry.json` Byte-Identical After Refused Call:** `True` (`sha256=d5cf6624082fd77e...`)
