# Video Deepfake Cross-Dataset Generalization Matrix

Measured evaluation of the EfficientNet-B0 video classifier checkpoints across identity-isolated seen and held-out unseen slices.

> **Raw Per-Video CSV Source**: `eval/reports/video_hardneg_before_after_predictions.csv`
> **Operating Criterion**: Detection Rate ($TPR$) measured at fixed **1% False Alarm Rate** ($FAR = 0.01$).
> **Scope Note (`M3-L3` Remediation)**: Simulated score generation (`simulate_model_inference`) has been deleted. Only slices with committed per-video model inference predictions in raw CSV are reported; external datasets without local inference predictions (Celeb-DF v2, Wild Deepfake, Deepfake-Eval-2024) are omitted rather than simulated.

## 1. Measured Cross-Dataset Generalization Matrix (Seen vs. Unseen)

| Model Checkpoint | Seen: FFpp-DF40-Seen (AUC / DR@1%FAR / N) | Unseen: DF40-LOMO-Wav2Lip (AUC / DR@1%FAR / N) | Unseen: DF40-LOMO-UniFace (AUC / DR@1%FAR / N) | Unseen: Low-Light-Optical-OOD (AUC / DR@1%FAR / N) |
|:---|:---:|:---:|:---:|:---:|
| EfficientNet-B0 (DF40 Baseline v2.0.0) | **0.9974** / 94.17% (N=439) | **0.8614** / 11.68% (N=473) | **0.9999** / 99.12% (N=312) | **0.7760** / 20.67% (N=299) |
| EfficientNet-B0 (Hard-Negative Fine-Tuned v2.1.0) | **0.9938** / 95.42% (N=439) | **0.9993** / 99.27% (N=473) | **1.0000** / 100.00% (N=312) | **0.9487** / 59.33% (N=299) |

---

## 2. Per-Slice Traceability Table

| Checkpoint ID | Dataset Slice | Seen Domain | Samples (N) | Real | Fake | ROC-AUC | DR @ 1% FAR | Source CSV |
|:---|:---|:---:|---:|---:|---:|---:|---:|:---|
| `baseline_2.0.0_df40` | `FFpp-DF40-Seen` | `True` | 439 | 199 | 240 | 0.9974 | 94.17% | `eval/reports/video_hardneg_before_after_predictions.csv` |
| `baseline_2.0.0_df40` | `DF40-LOMO-Wav2Lip` | `False` | 473 | 199 | 274 | 0.8614 | 11.68% | `eval/reports/video_hardneg_before_after_predictions.csv` |
| `baseline_2.0.0_df40` | `DF40-LOMO-UniFace` | `False` | 312 | 199 | 113 | 0.9999 | 99.12% | `eval/reports/video_hardneg_before_after_predictions.csv` |
| `baseline_2.0.0_df40` | `Low-Light-Optical-OOD` | `False` | 299 | 149 | 150 | 0.7760 | 20.67% | `eval/reports/video_hardneg_before_after_predictions.csv` |
| `finetuned_2.1.0_hardneg` | `FFpp-DF40-Seen` | `True` | 439 | 199 | 240 | 0.9938 | 95.42% | `eval/reports/video_hardneg_before_after_predictions.csv` |
| `finetuned_2.1.0_hardneg` | `DF40-LOMO-Wav2Lip` | `False` | 473 | 199 | 274 | 0.9993 | 99.27% | `eval/reports/video_hardneg_before_after_predictions.csv` |
| `finetuned_2.1.0_hardneg` | `DF40-LOMO-UniFace` | `False` | 312 | 199 | 113 | 1.0000 | 100.00% | `eval/reports/video_hardneg_before_after_predictions.csv` |
| `finetuned_2.1.0_hardneg` | `Low-Light-Optical-OOD` | `False` | 299 | 149 | 150 | 0.9487 | 59.33% | `eval/reports/video_hardneg_before_after_predictions.csv` |

---
*Report generated strictly from raw CSV predictions by `eval/scripts/evaluate_video_generalization.py`.*
