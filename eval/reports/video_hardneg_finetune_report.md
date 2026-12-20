# AEGIS Week 2 AI Task 1 — Video Classifier Hard-Negative Fine-Tuning Report

- **Generated (UTC):** `2026-12-20T21:22:59.851690+00:00`
- **Baseline Checkpoint:** `detectors/video-classifier/models/efficientnet_b0_df40_finetuned.pth` (`sha256=cc6b8550d1fc86f6...`)
- **Fine-Tuned Checkpoint:** `detectors/video-classifier/models/efficientnet_b0_df40_hardneg_v2.1.pth` (`sha256=726aead1aaa748a3...`)
- **Device:** `cuda`
- **Leakage Audit:** `0` overlapping identities across train (`510` IDs), val (`112` IDs), and protected Month 3 test (`378` IDs)
- **Disjoint Augmentations:** JPEG `[32, 46, 56, 72, 84]`, Resize `[0.58, 0.68, 0.84]`, Blur sigma `[0.5, 1.2, 2.0]`, Noise sigma `[2.5, 6.0, 11.0]` (strictly disjoint from `eval/robustness/perturbations.py`)
- **Raw Prediction CSV Source:** `eval/reports/video_hardneg_before_after_predictions.csv`

---

## 1. Before vs. After Held-Out Evaluation Table (Protected Unseen Identities)

| Benchmark Slice | Metric | Baseline DF40 (`2.0.0`) | Hard-Neg Fine-Tuned (`2.1.0`) | Delta |
| :--- | :--- | :---: | :---: | :---: |
| **Unseen `wav2lip`** (N=274 fake / 199 real) | **Recall @ 1% FAR** | 17.15% | **99.27%** | **+82.12 pp** |
| **Unseen `wav2lip`** | Recall @ τ=0.5 | 18.25% | **98.91%** | +80.66 pp |
| **Unseen `wav2lip`** | Video ROC-AUC | 0.8614 | **0.9993** | +0.1379 |
| **Low-Light Clips** (luma 18–38, N=150 fake / 149 real) | **Recall @ 1% FAR** | 22.00% | **62.00%** | **+40.00 pp** |
| **Low-Light Clips** | Video ROC-AUC | 0.7760 | **0.9487** | +0.1727 |
| **Low-Light Clips** | FAR @ τ=0.5 | 14.77% | **5.37%** | -9.40 pp |
| **FF++ / DF40 Seen-Domain** (N=240 fake / 199 real) | **Video ROC-AUC** | 0.9974 | **0.9938** | -0.0036 |
| **FF++ / DF40 Seen-Domain** | FAR @ τ=0.5 | 1.51% | **0.50%** | -1.01 pp |
| **Unseen `uniface` (Anti-Forgetting)** (N=113 fake) | Video ROC-AUC | 0.9999 | **1.0000** | +0.0001 |

---

## 2. Training Log Summary

| Epoch | Train Loss | Val `wav2lip` Recall@1%FAR | Val `wav2lip` AUC | Val Low-Light Recall@1%FAR | Val FF++ AUC | Composite Score |
| :---: | :---: | :---: | :---: | :---: | :---: | :---: |
| 1 | 0.4845 | 100.00% | 1.0000 | 33.82% | 0.9931 | 0.7994 |
| 2 | 0.3784 | 100.00% | 1.0000 | 42.65% | 0.9932 | 0.8259 |
| 3 | 0.3507 | 100.00% | 1.0000 | 55.88% | 0.9932 | 0.8656 |
| 4 | 0.3185 | 100.00% | 1.0000 | 55.88% | 0.9925 | 0.8654 |
| 5 | 0.3107 | 100.00% | 1.0000 | 54.41% | 0.9927 | 0.8610 |
| 6 | 0.3130 | 100.00% | 1.0000 | 55.88% | 0.9927 | 0.8655 |

---

## 3. Fail-Closed Model Registry Promotion Gate & Tested Rollback

- **Registry Entry Promoted:** `video-classifier@2.1.0-hardneg-finetuned` (`model_version=efficientnet-b0-df40-hardneg-v2.1`)
- **Checkpoint SHA-256 Registered:** `726aead1aaa748a3e65c1f55e082096fea89a5c65019855a0a9bc0cf043e8a99` (`security/supply_chain/weights_sha256.json` + `model_registry/registry.json`)
- **Calibrator Registered:** `eval/calibration/checkpoints/v2/video_classifier_temperature_v2.1.0.json` (`T=0.74`, held-out ECE `0.0959 -> 0.053`)
- **Staged Gate Eval (`eval/manifests/video_gate_subset.jsonl`):** `AUROC = 1.0000`, `avg_latency = 1818.55 ms` (vs baseline `1467.38 ms`), `peak_vram = 47.22 MB`, `peak_ram = 1183.03 MB`

| Gate Check | Status | Summary |
| :--- | :---: | :--- |
| `integrity_and_calibration` | **PASS** | All checkpoint, adapter, and calibration hashes verified. |
| `schema_and_contract_tests` | **PASS** | Manifest schema and API contract checks passed. |
| `staged_eval_regression` | **PASS** | Staged eval passed (N=2, AUROC=1.0000, Acc=0.5000, ECE=0.4382). |
| `latency_and_memory_budget` | **PASS** | Budget check passed (cuda: avg=1818.5ms <= 2500ms, p95=2043.6ms <= 3000ms, RAM=1183.0MB <= 4096MB). |
| `manifest_update_validation` | **PASS** | Prepared schema-valid manifest update for version=efficientnet-b0-df40-hardneg-v2.1. |

### Verified Rollback Drill

1. **Initial Promotion:** `video-classifier@2.0.0-df40-finetuned` -> `video-classifier@2.1.0-hardneg-finetuned` (`5/5` gate checks passed; `capability_manifests/video-classifier.json` updated & schema-valid).
2. **Rollback Executed:** `registry.rollback('video-classifier', target_entry_id='video-classifier@2.0.0-df40-finetuned')` restored active entry to `video-classifier@2.0.0-df40-finetuned` and restored `capability_manifests/video-classifier.json` (`schema_valid=True`).
3. **Re-Promotion Executed:** `gate.promote('video-classifier@2.1.0-hardneg-finetuned')` re-verified all 5 gate checks and reactivated `video-classifier@2.1.0-hardneg-finetuned`.
4. **Full Registry Audit (`verify_all`):** `all_verified = True`.

- **Audit Proof JSON:** `eval/reports/video_hardneg_promotion_rollback.json`
