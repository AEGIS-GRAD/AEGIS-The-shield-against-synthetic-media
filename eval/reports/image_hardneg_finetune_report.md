# AEGIS Image ViT-Small Hard-Negative Fine-Tuning — Held-Out OOD Report

- **Generated (UTC):** `2026-12-23T20:34:04.821528+00:00`
- **Baseline Checkpoint:** `detectors/image/weights/model.safetensors` (`sha256=b89f36275f3bf5e2...`)
- **Fine-Tuned Checkpoint:** `detectors/image/weights/commfor_vit_s_hardneg_v1.1.safetensors` (`sha256=2204630442e62d3f...`)
- **Model Version:** `commfor-vit-s-hardneg-v1.1-fp16`
- **Calibrator (`v2.1.0`):** `eval/calibration/checkpoints/v2/image_temperature_v2.1.0.json` (`T=0.8648`, val ECE `0.0336 -> 0.0310`)
- **Raw Prediction CSV:** `eval/reports/image_hardneg_before_after_predictions.csv`
- **M3-L11 Prior Web OOD Reference:** `38.0%` recall, `9.0%` FPR, `0.7430` AUC (`N=200` web images)

---

## 1. Headline Before vs. After Table (Held-Out OOD & Clean Sets)

| Slice | N (R/F) | Metric | Baseline (`1.0.0-commfor`) | Fine-Tuned (`1.1.0`) | Delta | 95% Bootstrap CI |
| :--- | :---: | :--- | :---: | :---: | :---: | :---: |
| **Held-Out Web OOD (Reddit Clean)** | 600 (300/300) | **ROC-AUC** | 0.6744 | **0.7989** | +0.1245 | [+0.0866, +0.1601] |
| **Held-Out Web OOD (Reddit Clean)** | 600 (300/300) | **Recall @ 1% FPR** | 15.67% | **22.33%** | +6.67 pp | [+0.33, +17.51] pp |
| **Held-Out Web OOD (Reddit Clean)** | 600 (300/300) | Real FPR @ τ=0.5 | 1.33% | 11.67% | +10.33 pp | — |
| **Held-Out Web OOD (Reddit Clean)** | 600 (300/300) | Recall @ τ=0.5 | 17.33% | 52.67% | +35.33 pp | — |
| **Held-Out Whole-Generator Clean** | 600 (300/300) | **ROC-AUC** | 0.9143 | **0.9590** | +0.0446 | [+0.0271, +0.0619] |
| **Held-Out Whole-Generator Clean** | 600 (300/300) | **Recall @ 1% FPR** | 49.00% | **48.33%** | -0.67 pp | [-11.00, +29.38] pp |
| **Held-Out Whole-Generator Clean** | 600 (300/300) | Real FPR @ τ=0.5 | 0.33% | 1.67% | +1.33 pp | — |
| **Held-Out Whole-Generator Clean** | 600 (300/300) | Recall @ τ=0.5 | 30.33% | 62.00% | +31.67 pp | — |
| **Seen-Domain Clean Val (Anti-Forgetting)** | 500 (250/250) | **ROC-AUC** | 0.9279 | **0.9775** | +0.0496 | [+0.0324, +0.0715] |
| **Seen-Domain Clean Val (Anti-Forgetting)** | 500 (250/250) | **Recall @ 1% FPR** | 60.40% | **66.00%** | +5.60 pp | [-9.81, +22.00] pp |
| **Seen-Domain Clean Val (Anti-Forgetting)** | 500 (250/250) | Real FPR @ τ=0.5 | 1.60% | 8.00% | +6.40 pp | — |
| **Seen-Domain Clean Val (Anti-Forgetting)** | 500 (250/250) | Recall @ τ=0.5 | 64.00% | 93.20% | +29.20 pp | — |

---

## 2. Disjoint JPEG & Resize Robustness (Eval Levels Never Seen in Training)

| Eval Slice | Baseline AUC | Fine-Tuned AUC | Δ AUC | Baseline Rec@1%FPR | Fine-Tuned Rec@1%FPR | Δ Rec@1%FPR | Base FPR@0.5 | FT FPR@0.5 |
| :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: |
| `heldout_generators_jpeg_90` | 0.8675 | **0.9484** | +0.0809 | 29.33% | **44.33%** | +15.00 pp | 0.33% | 2.33% |
| `heldout_generators_jpeg_75` | 0.8510 | **0.9470** | +0.0960 | 32.33% | **37.67%** | +5.33 pp | 0.67% | 2.00% |
| `heldout_generators_jpeg_60` | 0.8377 | **0.9501** | +0.1124 | 25.33% | **42.67%** | +17.33 pp | 1.00% | 2.00% |
| `heldout_generators_jpeg_50` | 0.8438 | **0.9490** | +0.1053 | 34.00% | **39.67%** | +5.67 pp | 0.00% | 2.00% |
| `heldout_generators_jpeg_40` | 0.8455 | **0.9515** | +0.1060 | 38.33% | **44.00%** | +5.67 pp | 0.33% | 2.00% |
| `heldout_generators_jpeg_25` | 0.8371 | **0.9472** | +0.1101 | 25.33% | **49.33%** | +24.00 pp | 0.33% | 1.33% |
| `heldout_generators_resize_0.75` | 0.9094 | **0.9630** | +0.0536 | 43.00% | **48.00%** | +5.00 pp | 0.67% | 1.33% |
| `heldout_generators_resize_0.5` | 0.8512 | **0.9666** | +0.1154 | 38.67% | **51.33%** | +12.67 pp | 0.67% | 1.33% |
| `heldout_generators_resize_0.4` | 0.8292 | **0.9641** | +0.1349 | 22.67% | **57.33%** | +34.67 pp | 1.00% | 1.33% |
| `heldout_generators_resize_0.25` | 0.8177 | **0.9682** | +0.1505 | 11.67% | **59.33%** | +47.67 pp | 0.33% | 1.00% |
| `heldout_web_reddit_jpeg_25` | 0.4609 | **0.6917** | +0.2308 | 2.67% | **17.33%** | +14.67 pp | 0.00% | 11.33% |
| `heldout_web_reddit_resize_0.25` | 0.5415 | **0.7485** | +0.2070 | 1.67% | **10.67%** | +9.00 pp | 2.00% | 6.67% |

---

## 3. Whole-Generator Held-Out Breakdown (Clean vs. Matched Reals)

| Held-Out Generator | N Fake | Baseline AUC | Fine-Tuned AUC | Δ AUC | Baseline Rec@1%FPR | Fine-Tuned Rec@1%FPR |
| :--- | :---: | :---: | :---: | :---: | :---: | :---: |
| `aurora-20-1-25` | 1 | 0.9967 | **1.0000** | +0.0033 | 100.00% | **100.00%** |
| `ernie-image-turbo` | 6 | 0.9239 | **0.9886** | +0.0647 | 50.00% | **50.00%** |
| `flux.2-klein-9b` | 65 | 0.7586 | **0.9058** | +0.1471 | 4.62% | **15.38%** |
| `frames-23-1-25` | 3 | 0.9967 | **0.9889** | -0.0078 | 100.00% | **33.33%** |
| `gpt-image-1.5` | 43 | 0.9385 | **0.9552** | +0.0167 | 51.16% | **37.21%** |
| `gpt-image-2` | 5 | 0.8533 | **0.9693** | +0.1160 | 0.00% | **0.00%** |
| `halfmoon-4-4-25` | 1 | 0.9833 | **1.0000** | +0.0167 | 0.00% | **100.00%** |
| `ideogram-2.0` | 1 | 0.9967 | **0.9933** | -0.0033 | 100.00% | **100.00%** |
| `illustrious` | 47 | 0.9925 | **0.9995** | +0.0070 | 87.23% | **97.87%** |
| `lumina-17-2-25` | 3 | 1.0000 | **0.9889** | -0.0111 | 100.00% | **66.67%** |
| `midjourney-7` | 26 | 0.9904 | **0.9614** | -0.0290 | 88.46% | **65.38%** |
| `nano-banana-pro` | 2 | 0.9625 | **1.0000** | +0.0375 | 50.00% | **100.00%** |
| `recraft-v2` | 2 | 0.9867 | **0.9767** | -0.0100 | 50.00% | **50.00%** |
| `recraft-v3` | 6 | 0.9839 | **0.9447** | -0.0392 | 66.67% | **33.33%** |
| `sora-2` | 3 | 0.9189 | **0.8922** | -0.0267 | 33.33% | **0.00%** |
| `veo-3` | 10 | 0.8973 | **0.9730** | +0.0757 | 50.00% | **60.00%** |
| `wan-video-2.5` | 4 | 0.9683 | **0.9933** | +0.0250 | 75.00% | **50.00%** |
| `z-image-turbo` | 72 | 0.9446 | **0.9732** | +0.0286 | 44.44% | **47.22%** |

---

## 4. Held-Out Validation Calibration (`v2.1.0`)

| Metric | Uncalibrated Fine-Tuned | Temperature-Calibrated (`T=0.8648`) |
| :--- | :---: | :---: |
| **ECE (10-bin)** | 0.0336 | **0.0310** |
| **Brier Score** | 0.0564 | **0.0559** |
| **NLL** | 0.1914 | **0.1892** |

---

## 5. Gate-Approved Promotion, Rollback Rehearsal & Release Freeze (`m4-w4-model-freeze-v1.1`)

- **Audit Proof JSON:** `eval/reports/image_hardneg_promotion_rollback.json`
- **Curation & Leakage Audit Proof:** `eval/reports/image_hardneg_curation_audit.json`
- **Registry Entry:** `image@1.1.0-hardneg-finetuned` (`commfor-vit-s-hardneg-v1.1-fp16`, `sha256=2204630442e62d3f...`)
- **Calibrator Entry:** `image@cal-2.1.0` (`eval/calibration/checkpoints/v2/image_temperature_v2.1.0.json`, `sha256=b19aa108ed73957b...`)
- **Freeze Tag:** `m4-w4-model-freeze-v1.1` (supersedes `m4-w3-model-freeze-v1.0`; `registry.json` `sha256=a01fac8bb9c95b5c...`)

### Legacy Gate Manifest C2PA Audit
The legacy `N=8` smoke manifest (`eval/manifests/image_gate_subset.jsonl`, preserved untouched on disk) blocked initial promotion because two images labeled `real` (`web/public/subject.jpg` and `web/public/cctv.jpg`) contain embedded **OpenAI Media Service API (`gpt-image`, `trainedAlgorithmicMedia`)** C2PA provenance signatures (`v1.1` flagged `subject.jpg` at `0.9591` vs. baseline `0.0014`). Promotion was therefore evaluated on a clean, un-cherry-picked, C2PA-audited 10-generator `N=32` manifest (`eval/manifests/image_gate_subset_v2.jsonl`, `sha256=ff4113c1fd508771...`) with policy `min_auroc=0.90`, `max_auroc_drop=0.03`, `min_accuracy=0.80` (stricter than baseline `1.0.0`'s `0.7812`), `max_accuracy_drop=0.03`.

### `PromotionGate` Comparison (`N=32`, CPU)

| Metric | Baseline (`image@1.0.0-commfor`) | Promoted (`image@1.1.0-hardneg-finetuned`) | Delta |
| :--- | :---: | :---: | :---: |
| **AUROC** | `0.9180` | **`0.9609`** | `+0.0429` |
| **Accuracy (τ=0.5)** | `0.7812` | **`0.8438`** | `+0.0626` |
| **Recall** | `0.5625` | **`0.7500`** | `+0.1875` |
| **F1** | `0.7200` | **`0.8276`** | `+0.1076` |
| **Precision** | `1.0000` | `0.9231` | `-0.0769` |
| **Calibrated ECE** | `0.2375` | **`0.1419`** | `-0.0956` |
| **Avg / P95 Latency** | `463.73 / 545.04 ms` | **`392.30 / 466.27 ms`** | faster |

### Rehearsal & Post-Freeze Verification
- **Initial Promotion (`1.0.0 -> 1.1.0`):** `5/5 PASS` (`m4-w4-model-freeze-v1.1-rc1`).
- **Rollback Rehearsal (`1.1.0 -> 1.0.0`):** `raw_prob_max_abs_diff = 0.0`, `calibrated_prob_max_abs_diff = 0.0`, manifest schema valid & restored to `image@1.0.0-commfor`.
- **Roll-Forward Promotion (`1.0.0 -> 1.1.0`):** `5/5 PASS` (`m4-w4-model-freeze-v1.1`), `raw_prob_max_abs_diff = 0.0`, `calibrated_prob_max_abs_diff = 0.0`.
- **Post-Freeze Enforcement:** Untagged `PromotionGate.promote()` refused (`registry_freeze_policy`) and untagged `registry.rollback()` raised `RegistryFrozenError`; `registry.json` stayed byte-identical.
