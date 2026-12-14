# AEGIS Detector Calibration & Reliability Audit Report (Task 4 / M3-L2)

**Generated (UTC):** `2026-12-14 22:40:36Z`  
**Scope:** Real Held-Out Probability Calibration (Temperature Scaling, Platt Scaling, Isotonic Regression where $N \ge 150$)  
**Evaluation Protocol:** Strict 5-Fold Stratified Out-of-Fold (OOF) Cross-Validation (fitted artifact uses full held-out split)  
**Audio Class Index:** `spoof = 0`, `bonafide = 1` (verified via [class_mapping.py](../../detectors/aasist/class_mapping.py))  

---

## 1. Provenance & Checkpoint Bindings

| Target | Detector | Registry Entry | Checkpoint SHA-256 | Held-Out Source | $N$ | Calibrator Version | Recommended |
|:---|:---|:---|:---|:---|---:|:---:|:---:|
| **audio** | `aasist` | `aasist@1.0.0-asvspoof19` | `51d2d9cf0738...` | `eval/calibration/data/aasist_heldout_predictions.jsonl` | 50 | `v2.0.0` | **temperature** |
| **video** | `video-classifier` | `video-classifier@2.0.0-df40-finetuned` | `cc6b8550d1fc...` | `eval/reports/multimodal_ablation_results.csv` | 20 | `v2.0.0` | **temperature** |
| **image** | `image` | `image@1.0.0-commfor` | `b89f36275f3b...` | `eval/reports/robustness/detector_image_scores.csv` | 200 | `v2.0.0` | **temperature** |
| **text** | `detector_text` | `detector_text@1.0.0-asis` | `c024a1704c65...` | `eval/calibration/data/detector_text_fit_predictions.jsonl` | 72 | `v2.0.0` | **temperature** |
| **text_lora** | `detector_text` | `detector_text@1.1.0-lora-finetuned` | `c024a1704c65...` | `eval/reports/robustness/detector_text_scores.csv` | 120 | `v2.0.0` | **temperature** |

---

## 2. Out-of-Fold Calibration Performance (Before vs. After)

| Modality / Target | Method | Eval Protocol | ECE Before | ECE After | ECE Delta | MCE After | Brier Before | Brier After | NLL Before | NLL After | `P(0.50)` | Artifact |
|:---|:---|:---|:---:|:---:|:---:|:---:|:---:|:---:|:---:|:---:|:---:|:---|
| **audio** | **Temperature** *(active)* | `5-fold_stratified_oof` | `0.1007` | `0.1009` | `+0.0002` (`+0.2%`) | `0.8168` | `0.0754` | `0.0693` | `0.2981` | `0.2322` | `0.5000` | `aasist_temperature_v2.0.0.json` |
| **audio** | **Platt** | `5-fold_stratified_oof` | `0.1007` | `0.0608` | `-0.0399` (`-39.6%`) | `0.5553` | `0.0754` | `0.0483` | `0.2981` | `0.1910` | `0.9222` | `aasist_platt_v2.0.0.json` |
| **audio** | Isotonic | Skipped | — | — | — | — | — | — | — | — | — | Skipped isotonic regression: N=50 < minimum 150 samples required to avoid step-function overfitting. |
| **video** | **Temperature** *(active)* | `5-fold_stratified_oof` | `0.1683` | `0.1352` | `-0.0331` (`-19.7%`) | `0.4025` | `0.0777` | `0.0743` | `0.2835` | `1.5003` | `0.5000` | `video_classifier_temperature_v2.0.0.json` |
| **video** | **Platt** | `5-fold_stratified_oof` | `0.1683` | `0.1203` | `-0.0480` (`-28.5%`) | `0.3210` | `0.0777` | `0.0695` | `0.2835` | `0.5737` | `0.1113` | `video_classifier_platt_v2.0.0.json` |
| **video** | Isotonic | Skipped | — | — | — | — | — | — | — | — | — | Skipped isotonic regression: N=20 < minimum 150 samples required to avoid step-function overfitting. |
| **image** | **Temperature** *(active)* | `5-fold_stratified_oof` | `0.3042` | `0.0998` | `-0.2044` (`-67.2%`) | `0.3439` | `0.3145` | `0.2232` | `1.8712` | `0.6415` | `0.5000` | `image_temperature_v2.0.0.json` |
| **image** | **Platt** | `5-fold_stratified_oof` | `0.3042` | `0.0728` | `-0.2314` (`-76.1%`) | `0.2598` | `0.3145` | `0.2100` | `1.8712` | `0.6194` | `0.6535` | `image_platt_v2.0.0.json` |
| **image** | **Isotonic** | `5-fold_stratified_oof` | `0.3042` | `0.0906` | `-0.2136` (`-70.2%`) | `0.5000` | `0.3145` | `0.2203` | `1.8712` | `0.8887` | `0.6667` | `image_isotonic_v2.0.0.json` |
| **text** | **Temperature** *(active)* | `5-fold_stratified_oof` | `0.0823` | `0.0701` | `-0.0122` (`-14.8%`) | `0.6900` | `0.0879` | `0.0892` | `0.2627` | `0.2697` | `0.5000` | `detector_text_temperature_v2.0.0.json` |
| **text** | **Platt** | `5-fold_stratified_oof` | `0.0823` | `0.1067` | `+0.0244` (`+29.6%`) | `0.6966` | `0.0879` | `0.0955` | `0.2627` | `0.2878` | `0.4863` | `detector_text_platt_v2.0.0.json` |
| **text** | Isotonic | Skipped | — | — | — | — | — | — | — | — | — | Skipped isotonic regression: N=72 < minimum 150 samples required to avoid step-function overfitting. |
| **text_lora** | **Temperature** *(active)* | `5-fold_stratified_oof` | `0.1408` | `0.1552` | `+0.0144` (`+10.2%`) | `0.7392` | `0.0834` | `0.0825` | `0.2689` | `0.2611` | `0.5000` | `detector_text_lora_temperature_v2.0.0.json` |
| **text_lora** | **Platt** | `5-fold_stratified_oof` | `0.1408` | `0.0297` | `-0.1111` (`-78.9%`) | `0.6098` | `0.0834` | `0.0290` | `0.2689` | `0.0990` | `0.0296` | `detector_text_lora_platt_v2.0.0.json` |
| **text_lora** | Isotonic | Skipped | — | — | — | — | — | — | — | — | — | Skipped isotonic regression: N=120 < minimum 150 samples required to avoid step-function overfitting. |

---

## 3. Per-Modality Reliability Curves (Out-of-Fold)

### audio (`aasist`)

#### Temperature Scaling (`audio`)
- **Calibrator Artifact:** [`eval/calibration/checkpoints/v2/aasist_temperature_v2.0.0.json`](../calibration/checkpoints/v2/aasist_temperature_v2.0.0.json) (SHA-256: `2add3dab06ca130e...`)
- **PDF Vector Diagram:** [`eval/reports/calibration/reliability_aasist_temperature_v2.0.0.pdf`](calibration/reliability_aasist_temperature_v2.0.0.pdf)
![audio Temperature Diagram](calibration/reliability_aasist_temperature_v2.0.0.png)

#### Platt Scaling (`audio`)
- **Calibrator Artifact:** [`eval/calibration/checkpoints/v2/aasist_platt_v2.0.0.json`](../calibration/checkpoints/v2/aasist_platt_v2.0.0.json) (SHA-256: `5869927fe795f217...`)
- **PDF Vector Diagram:** [`eval/reports/calibration/reliability_aasist_platt_v2.0.0.pdf`](calibration/reliability_aasist_platt_v2.0.0.pdf)
![audio Platt Diagram](calibration/reliability_aasist_platt_v2.0.0.png)

- **Isotonic:** Skipped isotonic regression: N=50 < minimum 150 samples required to avoid step-function overfitting.
### video (`video-classifier`)

#### Temperature Scaling (`video`)
- **Calibrator Artifact:** [`eval/calibration/checkpoints/v2/video_classifier_temperature_v2.0.0.json`](../calibration/checkpoints/v2/video_classifier_temperature_v2.0.0.json) (SHA-256: `483876ce6b7dc67b...`)
- **PDF Vector Diagram:** [`eval/reports/calibration/reliability_video_classifier_temperature_v2.0.0.pdf`](calibration/reliability_video_classifier_temperature_v2.0.0.pdf)
![video Temperature Diagram](calibration/reliability_video_classifier_temperature_v2.0.0.png)

#### Platt Scaling (`video`)
- **Calibrator Artifact:** [`eval/calibration/checkpoints/v2/video_classifier_platt_v2.0.0.json`](../calibration/checkpoints/v2/video_classifier_platt_v2.0.0.json) (SHA-256: `bba2ca59030b5121...`)
- **PDF Vector Diagram:** [`eval/reports/calibration/reliability_video_classifier_platt_v2.0.0.pdf`](calibration/reliability_video_classifier_platt_v2.0.0.pdf)
![video Platt Diagram](calibration/reliability_video_classifier_platt_v2.0.0.png)

- **Isotonic:** Skipped isotonic regression: N=20 < minimum 150 samples required to avoid step-function overfitting.
### image (`image`)

#### Temperature Scaling (`image`)
- **Calibrator Artifact:** [`eval/calibration/checkpoints/v2/image_temperature_v2.0.0.json`](../calibration/checkpoints/v2/image_temperature_v2.0.0.json) (SHA-256: `de3f2a7d130987c0...`)
- **PDF Vector Diagram:** [`eval/reports/calibration/reliability_image_temperature_v2.0.0.pdf`](calibration/reliability_image_temperature_v2.0.0.pdf)
![image Temperature Diagram](calibration/reliability_image_temperature_v2.0.0.png)

#### Platt Scaling (`image`)
- **Calibrator Artifact:** [`eval/calibration/checkpoints/v2/image_platt_v2.0.0.json`](../calibration/checkpoints/v2/image_platt_v2.0.0.json) (SHA-256: `2298bb2e1eb26c85...`)
- **PDF Vector Diagram:** [`eval/reports/calibration/reliability_image_platt_v2.0.0.pdf`](calibration/reliability_image_platt_v2.0.0.pdf)
![image Platt Diagram](calibration/reliability_image_platt_v2.0.0.png)

#### Isotonic Scaling (`image`)
- **Calibrator Artifact:** [`eval/calibration/checkpoints/v2/image_isotonic_v2.0.0.json`](../calibration/checkpoints/v2/image_isotonic_v2.0.0.json) (SHA-256: `6bb6575d4b8b20f7...`)
- **PDF Vector Diagram:** [`eval/reports/calibration/reliability_image_isotonic_v2.0.0.pdf`](calibration/reliability_image_isotonic_v2.0.0.pdf)
![image Isotonic Diagram](calibration/reliability_image_isotonic_v2.0.0.png)

### text (`detector_text`)

#### Temperature Scaling (`text`)
- **Calibrator Artifact:** [`eval/calibration/checkpoints/v2/detector_text_temperature_v2.0.0.json`](../calibration/checkpoints/v2/detector_text_temperature_v2.0.0.json) (SHA-256: `301bb6aa08061c04...`)
- **PDF Vector Diagram:** [`eval/reports/calibration/reliability_detector_text_temperature_v2.0.0.pdf`](calibration/reliability_detector_text_temperature_v2.0.0.pdf)
![text Temperature Diagram](calibration/reliability_detector_text_temperature_v2.0.0.png)

#### Platt Scaling (`text`)
- **Calibrator Artifact:** [`eval/calibration/checkpoints/v2/detector_text_platt_v2.0.0.json`](../calibration/checkpoints/v2/detector_text_platt_v2.0.0.json) (SHA-256: `7a96f69de47201fe...`)
- **PDF Vector Diagram:** [`eval/reports/calibration/reliability_detector_text_platt_v2.0.0.pdf`](calibration/reliability_detector_text_platt_v2.0.0.pdf)
![text Platt Diagram](calibration/reliability_detector_text_platt_v2.0.0.png)

- **Isotonic:** Skipped isotonic regression: N=72 < minimum 150 samples required to avoid step-function overfitting.
### text_lora (`detector_text`)

#### Temperature Scaling (`text_lora`)
- **Calibrator Artifact:** [`eval/calibration/checkpoints/v2/detector_text_lora_temperature_v2.0.0.json`](../calibration/checkpoints/v2/detector_text_lora_temperature_v2.0.0.json) (SHA-256: `2a0cda8c074d976a...`)
- **PDF Vector Diagram:** [`eval/reports/calibration/reliability_detector_text_lora_temperature_v2.0.0.pdf`](calibration/reliability_detector_text_lora_temperature_v2.0.0.pdf)
![text_lora Temperature Diagram](calibration/reliability_detector_text_lora_temperature_v2.0.0.png)

#### Platt Scaling (`text_lora`)
- **Calibrator Artifact:** [`eval/calibration/checkpoints/v2/detector_text_lora_platt_v2.0.0.json`](../calibration/checkpoints/v2/detector_text_lora_platt_v2.0.0.json) (SHA-256: `08ee22dd550a331d...`)
- **PDF Vector Diagram:** [`eval/reports/calibration/reliability_detector_text_lora_platt_v2.0.0.pdf`](calibration/reliability_detector_text_lora_platt_v2.0.0.pdf)
![text_lora Platt Diagram](calibration/reliability_detector_text_lora_platt_v2.0.0.png)

- **Isotonic:** Skipped isotonic regression: N=120 < minimum 150 samples required to avoid step-function overfitting.
---

## 4. Reusable Recalibration Workflow (For Tasks 1–3 Checkpoints)

When fine-tuned checkpoints from Tasks 1–3 merge, refit and version calibrators (`v2.1.0`) in one command:
```bash
# Video (after Task 1 checkpoint lands):
python eval/scripts/calibrate.py --modality video --predictions-file path/to/video_heldout_scores.csv \
    --checkpoint detectors/video-classifier/models/<new_ckpt>.pth --registry-entry-id video-classifier@2.1.0 \
    --calibrator-version 2.1.0

# Image (after Task 2 checkpoint lands):
python eval/scripts/calibrate.py --modality image --predictions-file path/to/image_heldout_scores.csv \
    --checkpoint detectors/image/weights/<new_ckpt>.safetensors --registry-entry-id image@2.0.0 \
    --calibrator-version 2.1.0

# Text (after Task 3 LoRA checkpoint lands):
python eval/scripts/calibrate.py --modality text --predictions-file path/to/text_heldout_scores.csv \
    --registry-entry-id detector_text@2.0.0 --calibrator-version 2.1.0
```

*Report generated automatically by `eval/scripts/calibrate.py`.*
