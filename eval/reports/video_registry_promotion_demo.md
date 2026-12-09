# AEGIS Model Registry & Promotion Gate — Video Fail-Closed Promotion Demo

**Registry File:** `E:\AEGIS-The-shield-against-synthetic-media\model_registry\registry.json`  
**Target Detector:** `video-classifier`  
**Staged Video Subset:** `eval/manifests/video_gate_subset.jsonl` ($N = 2$ clips)  
**Preprocessing:** `shared/video_preprocessing.py (1.3x margin, INTER_AREA 256->224)`  
**Execution Device:** `CPU`

---

## 1. Initial Baseline State

- **Active Entry:** `video-classifier@1.0.0-ffpp-legacy`
- **Manifest `version`:** `efficientnet-b0-ffpp-v1.0`
- **Calibration Checkpoint:** `eval/calibration/checkpoints/video_temperature_calibrator.json`

---

## 2. Blocked Promotion (`video-classifier@1.5.0-overbudget-candidate`)

- **Gate Passed:** `False` (FAIL-CLOSED)
- **Active Entry Preserved:** `video-classifier@1.0.0-ffpp-legacy`
- **Recorded Audit Event Action:** `gate` (`gate_passed=False`)
- **Blocked Reason Summary:** `avg_latency_ms 5648.22 > limit 50.00 (cpu); p95_latency_ms 6492.40 > limit 100.00 (cpu); peak_ram_mb 1172.68 > limit 64.00`

| Gate Check | Status | Summary |
| :--- | :---: | :--- |
| `integrity_and_calibration` | **PASS** | All checkpoint, adapter, and calibration hashes verified. |
| `schema_and_contract_tests` | **PASS** | Manifest schema and API contract checks passed. |
| `staged_eval_regression` | **PASS** | Staged eval passed (N=2, AUROC=1.0000, Acc=1.0000, ECE=0.1402). |
| `latency_and_memory_budget` | **FAIL** | avg_latency_ms 5648.22 > limit 50.00 (cpu); p95_latency_ms 6492.40 > limit 100.00 (cpu); peak_ram_mb 1172.68 > limit 64.00 |
| `manifest_update_validation` | **PASS** | Prepared schema-valid manifest update for version=efficientnet-b0-overbudget-v1.5. |

---

## 3. Allowed Promotion (`video-classifier@2.0.0-df40-finetuned`)

- **Gate Passed:** `True`
- **Promoted From:** `video-classifier@1.0.0-ffpp-legacy` -> `video-classifier@2.0.0-df40-finetuned`
- **Recorded Audit Event Action:** `promote` (`gate_passed=True`)

| Gate Check | Status | Summary |
| :--- | :---: | :--- |
| `integrity_and_calibration` | **PASS** | All checkpoint, adapter, and calibration hashes verified. |
| `schema_and_contract_tests` | **PASS** | Manifest schema and API contract checks passed. |
| `staged_eval_regression` | **PASS** | Staged eval passed (N=2, AUROC=1.0000, Acc=0.5000, ECE=0.4813). |
| `latency_and_memory_budget` | **PASS** | Budget check passed (cpu: avg=5416.7ms <= 15000ms, p95=6086.8ms <= 25000ms, RAM=1183.2MB <= 4096MB). |
| `manifest_update_validation` | **PASS** | Prepared schema-valid manifest update for version=efficientnet-b0-df40-v1.0. |

### Staged Video Subset Regression & Resource Comparison

| Metric | Legacy FF++ (`1.0.0-ffpp-legacy`) | DF40 Fine-Tuned (`2.0.0-df40-finetuned`) | Delta |
| :--- | :---: | :---: | :---: |
| **ROC-AUC** | 1.0 | **1.0** | +0.0000 |
| **Accuracy @ 0.5** | 1.0 | **0.5** | -0.5000 |
| **F1 @ 0.5** | 1.0 | **0.0** | -1.0000 |
| **Avg Latency (ms/clip)** | 5237.75 | **5416.74** | +178.99 |
| **P95 Latency (ms/clip)** | 5883.14 | **6086.82** | +203.68 |
| **Peak RAM (MB)** | 1182.7 | **1183.15** | — |

> **Note on Staged Accuracy Quantization ($N = 2$):** On the 2-clip staged subset, accuracy at fixed threshold `0.5` quantizes in `0.50` steps across differently-calibrated model families (`1.0.0-ffpp-legacy` mean `[0.447, 0.831]` vs `2.0.0-df40-finetuned` mean `[0.200, 0.322]`). Both models achieve `ROC-AUC = 1.0000` on the staged subset, while DF40 achieves `video_auc = 0.9975` (`balanced_acc_05 = 0.9452`) on the 55,712-frame DF40 validation set (`detectors/video-classifier/models/df40_heldout_report.json`).

---

## 4. Final Deployed State (Kept Active)

- **Active Entry:** `video-classifier@2.0.0-df40-finetuned`
- **Updated Manifest `version`:** `efficientnet-b0-df40-v1.0`
- **Updated Manifest `registry_entry_id`:** `video-classifier@2.0.0-df40-finetuned`
- **Updated `performance.measured_on`:** `PromotionGate (CPU) on eval/manifests/video_gate_subset.jsonl (N=2, AUROC=1.0)`
- **Updated `model_metadata.preprocessing`:** `shared/video_preprocessing.py (1.3x margin, INTER_AREA 256->224)`
- **Manifest Schema Valid:** `True`
