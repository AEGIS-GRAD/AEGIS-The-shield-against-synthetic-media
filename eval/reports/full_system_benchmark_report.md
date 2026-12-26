# AEGIS Full-System Unified Benchmark Report (CSV-Verified)

> **Deliverable:** Full-System Benchmark Across All Modalities & Live Path (`M3-L1` & `M3-L5` Remediated)  
> **Raw Summary Artifacts:** `eval/reports/full_system_benchmark_raw.csv` | `eval/reports/full_system_benchmark_results.json`  
> **Traceability Gate:** `eval/scripts/verify_benchmark_traceability.py` (CI-enforced)  
> **Evaluation Integrity Policy:** Every numeric figure in this report is computed directly from committed raw CSV measurements. All synthetic score generators (`M3-L1`), synthetic text fallbacks, and hardcoded benchmark constants (`M3-L5`) have been removed. Unmeasured latency and memory columns in score-only CSVs are explicitly reported as `N/A` rather than invented.

---

## 1. Evaluation Formulation

Forensic media verification is evaluated under two operational regimes:
1. **Nominal Decision Threshold ($\tau = 0.50$):** Standard binary boundary dividing authentic ($< 0.50$) from synthetic ($\ge 0.50$).
2. **Strict Forensic Threshold ($\tau = 0.65$ with Abstention Band $[0.35, 0.65]$):** Predictions inside $[0.35, 0.65]$ map to **`INTEGRITY_UNKNOWN` / `UNCERTAIN`** (abstention). Decisive accuracy is evaluated strictly on non-abstained predictions ($< 0.35$ or $> 0.65$).

---

## 2. Master Full-System Benchmark Table

Every figure below traces directly to `eval/reports/full_system_benchmark_raw.csv` and its underlying per-sample raw CSV source.

| Modality | Deployed Detector & Checkpoint | Test Size ($N$) | Nominal Accuracy | Balanced Accuracy | ROC-AUC | Abstention Rate | Decisive Accuracy | ECE | Brier Score | Mean Latency (ms) | P95 Latency (ms) | Peak RAM (MB) | Throughput (samples/s) | Raw CSV Source |
| :--- | :--- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | :--- |
| **Video** | EfficientNet-B0 (`efficientnet_b0_df40_finetuned.pth`) | 60 | 61.67% | 58.25% | 0.6453 | 20.00% | 66.67% | 0.2903 | 0.3186 | 1188.48 | 2458.95 | N/A | 0.84 | `eval/reports/multimodal_ablation_results.csv` |
| **Audio** | AASIST (`weights/AASIST.pth`) | 60 | 85.00% | 88.16% | 0.9605 | 0.00% | 85.00% | 0.1505 | 0.1500 | 63.62 | 78.00 | N/A | 15.72 | `eval/reports/multimodal_ablation_results.csv` |
| **Image** | ViT-Small (`image@1.0.0-commfor`) | 200 | 64.50% | 64.50% | 0.7430 | 2.00% | 64.80% | 0.3042 | 0.3145 | N/A | N/A | N/A | N/A | `eval/reports/robustness/detector_image_scores.csv` |
| **Text** | DeBERTa-v3 LoRA (`detector_text@1.1.0-lora-finetuned`) | 120 | 86.67% | 86.67% | 0.9958 | 9.17% | 89.91% | 0.1408 | 0.0834 | N/A | N/A | N/A | N/A | `eval/reports/robustness/detector_text_scores.csv` |
| **Multimodal Fused** | Tiered Reliability Fusion (`C8`) | 60 | 91.67% | 91.51% | 0.9462 | 35.00% | 94.87% | 0.1658 | 0.1093 | 3735.53 | 8352.95 | N/A | 0.27 | `eval/reports/multimodal_ablation_results.csv` |
| **Forensic Bundles** | Role 7 Verifier (`aegis_verify.py`) | 11 | 100.00% | 100.00% | 1.0000 | 0.00% | 100.00% | 0.0000 | 0.0000 | 7.48 | 9.66 | 39.23 | 133.67 | `eval/reports/forensic_bundles_benchmark_raw.csv` |
| **Live Surveillance** | Video Swin-Tiny INT8 Fused + Stream Integrity | 136 | 100.00% | 100.00% | 1.0000 | 0.00% | 100.00% | 0.0453 | 0.0055 | 615.82 | 818.24 | 3647.88 | 35.00 | `eval/reports/surveillance_benchmark_windows.csv` + `engine/benchmark/results_edge_profiling.csv` |

---

## 3. Month 2 vs. Month 3 Movement (Strictly CSV-Derived)

All Month 2 baseline figures are audited directly from `eval/reports/month2_vs_month1_full_benchmark_raw.csv` (and `C1_video_alone_lat_ms` from `eval/reports/multimodal_ablation_results.csv`).

| Evaluation Track | Month 2 Baseline | Month 3 Benchmark | Movement ($\Delta$) | Direction | Raw CSV Sources |
| :--- | :---: | :---: | :---: | :---: | :--- |
| **Video Standalone (Stress Suite)** | 85.7% | 66.7% | -19.0% | `REGRESSED` | `eval/reports/month2_vs_month1_full_benchmark_raw.csv`; `eval/reports/multimodal_ablation_results.csv` |
| **Multimodal Fused Pipeline (C8)** | 85.7% | 91.5% | +5.8% | `IMPROVED` | `eval/reports/month2_vs_month1_full_benchmark_raw.csv`; `eval/reports/multimodal_ablation_results.csv` |
| **File Path Abstention Rate** | 65.0% | 20.0% | -45.0% | `IMPROVED` | `eval/reports/month2_vs_month1_full_benchmark_raw.csv`; `eval/reports/multimodal_ablation_results.csv` |
| **Decisive False-Authentics (Fused C8)** | 0 | 1 | +1 | `REGRESSED` | `eval/reports/month2_vs_month1_full_benchmark_raw.csv`; `eval/reports/multimodal_ablation_results.csv` |
| **Live Stream Tamper Window Accuracy** | 100.0% | 100.0% | 0.0% | `MAINTAINED` | `eval/reports/month2_vs_month1_full_benchmark_raw.csv`; `eval/reports/surveillance_benchmark_windows.csv` |
| **Live Pipeline Real-Time Ratio (RTR)** | 0.1770 | 2.3093 | +2.1323 | `REGRESSED` | `eval/reports/month2_vs_month1_full_benchmark_raw.csv`; `engine/benchmark/results_edge_profiling.csv` |
| **Multimodal Compute Overhead** | 1188.5 ms | 3735.5 ms | +2547.0 ms | `REGRESSED` | `eval/reports/multimodal_ablation_results.csv` |
| **Text Modality (DeBERTa-v3 LoRA OOD)** | N/A | 86.7% | N/A | `EXPANDED` | `eval/reports/robustness/detector_text_scores.csv` |
| **Image Modality (ViT-Small Web OOD)** | N/A | 64.5% | N/A | `EXPANDED` | `eval/reports/robustness/detector_image_scores.csv` |
| **Forensic Evidence Bundles (Role 7)** | N/A | 100.0% | N/A | `EXPANDED` | `eval/reports/forensic_bundles_benchmark_raw.csv` |

---

## 4. Key Empirical Findings

1. **Image OOD Reality (`M3-L1` Remediated):** Replacing the synthetic Beta distribution generator with the `N=200` clean web OOD predictions in `eval/reports/robustness/detector_image_scores.csv` yields **64.50% balanced accuracy** (`38.0%` synthetic recall, `9.0%` FPR) and **0.7430 ROC-AUC**, honestly reflecting web domain shift prior to hard-negative fine-tuning.
2. **Multimodal Fusion (`C8`):** Across the `N=60` multimodal stress clips (`eval/reports/multimodal_ablation_results.csv`), condition-modulated fusion lifts balanced accuracy from **58.25%** (video alone) to **91.51%** (`0.9462` AUC, `1` decisive false-authentic, `1` decisive false-synthetic), at an average sequential compute latency of **3735.53 ms** vs. **1188.48 ms** for standalone video.
3. **Live Surveillance Integrity & Edge-Capped Emulation Cost (`M3-L5` Remediated):** Across all `N=136` real-byte sliding windows (`eval/reports/surveillance_benchmark_windows.csv`), tiered feed-integrity fusion achieves **100.00% window accuracy** (`1.0000` AUC, `0.0453` ECE, `0.0055` Brier). Replacing Month 2's lightweight MobileNetV3 with 3D Video Swin-Tiny (`swin3d_t_surveillance_int8.onnx`) + streaming rPPG inside a strictly capped container (`4.0` vCPU, `4096 MB` RAM, `[EMULATION - EDGE CAPPED]`) yields an AI window latency of **615.82 ms** (`RTR = 2.3093 > 1.0`) and a full live-path latency (including SHA-256 hash-chaining, Haar face detection, and per-frame PRNU) of **769.41 ms** (`RTR = 2.8853`), confirming GPU/TensorRT acceleration is required for 30 FPS real-time operation.
