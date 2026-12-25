# Multimodal Ablation Study v2 — Real Frozen Models & Optical rPPG Gating

- **Generated (UTC):** 2026-12-25T18:40:15.392977+00:00
- **Dataset:** `80` clips (`35` real, `45` fake)
- **Frozen Video Entry:** `video-classifier@2.1.0-hardneg-finetuned` (calibrator `eval/calibration/checkpoints/v2/video_classifier_temperature_v2.1.0.json`)
- **Frozen Audio Entry:** `aasist@1.0.0-asvspoof19` (calibrator `eval/calibration/checkpoints/v2/aasist_temperature_v2.0.0.json`)
- **Production Tiered Weights (`capability_manifests/*.json`):** video-classifier `1.5`, aasist `1.2`, syncnet `1.2`, rppg `0.45` (secondary_proxy, cannot solely certify SYNTHETIC)
- **Raw CSV:** `eval/reports/multimodal_ablation_v2_results.csv`

## 1. rPPG Optical Gating Impact vs. Month 3 Baseline

| Metric | Month 3 Baseline | Month 4 (Before Gating) | Month 4 (After Gating) |
| --- | ---: | ---: | ---: |
| Invalid rPPG outputs | 27/60 (45.0%) | 13/80 (16.2%) | 0/39 dispatched (0.0% of all clips) |
| Deterministically skipped (`not_applicable`, 0 ms) | N/A | 0/80 (0.0%) | 41/80 (51.2%) |

### Invalid / Gated rPPG Breakdown by Condition

| Condition | N | Ungated Invalid | Gate-Skipped (`not_applicable`) | Post-Gate Invalid | Month 3 Invalid |
| --- | ---: | ---: | ---: | ---: | ---: |
| `nominal` | 20 | 0 | 1 | 0 | 2 |
| `dubbed_audio` | 20 | 0 | 0 | 0 | 0 |
| `low_light` | 20 | 5 | 20 | 0 | 15 |
| `no_face` | 20 | 8 | 20 | 0 | 10 |

## 2. Overall Ablation Results (Gated, Production Tiered Fusion)

| Combination | DR@0.5 (95% CI) | FAR@0.5 (95% CI) | DR@0.65 | FAR@0.65 | AUC | Bal. Acc | Mean ms | p95 ms |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| `C1_video_alone` | 55.6% [41.2%, 69.1%] | 45.7% [30.5%, 61.8%] | 26.7% | 5.7% | 0.5771 | 54.9% | 738.5 | 1638.6 |
| `C2_video_rppg` | 60.0% [45.5%, 73.0%] | 48.6% [33.0%, 64.4%] | 26.7% | 5.7% | 0.5803 | 55.7% | 1041.6 | 2343.3 |
| `C3_video_syncnet` | 73.3% [59.0%, 84.0%] | 71.4% [54.9%, 83.7%] | 37.8% | 14.3% | 0.5937 | 50.9% | 1736.9 | 4288.6 |
| `C4_video_audio` | 80.0% [66.2%, 89.1%] | 5.7% [1.6%, 18.6%] | 68.9% | 2.9% | 0.9302 | 87.1% | 871.1 | 1773.8 |
| `C5_video_rppg_syncnet` | 73.3% [59.0%, 84.0%] | 71.4% [54.9%, 83.7%] | 37.8% | 14.3% | 0.5956 | 50.9% | 2040.0 | 4950.8 |
| `C6_video_rppg_audio` | 80.0% [66.2%, 89.1%] | 5.7% [1.6%, 18.6%] | 68.9% | 2.9% | 0.9327 | 87.1% | 1174.3 | 2463.9 |
| `C7_video_syncnet_audio` | 84.4% [71.2%, 92.2%] | 8.6% [3.0%, 22.4%] | 73.3% | 5.7% | 0.9314 | 87.9% | 1869.6 | 4409.2 |
| `C8_all_four` | 84.4% [71.2%, 92.2%] | 11.4% [4.5%, 25.9%] | 73.3% | 5.7% | 0.9314 | 86.5% | 2172.7 | 5071.5 |

## 3. Gated vs. Ungated rPPG Comparison

| Combination | DR@0.5 | FAR@0.5 | AUC | Mean ms | Latency Delta vs Gated |
| --- | ---: | ---: | ---: | ---: | ---: |
| `C2_video_rppg` (gated) | 60.0% | 48.6% | 0.5803 | 1041.6 | 0.0 ms |
| `C2_ungated_video_rppg` (ungated) | 60.0% | 48.6% | 0.5514 | 1304.2 | +262.6 ms |
| `C8_all_four` (gated) | 84.4% | 11.4% | 0.9314 | 2172.7 | 0.0 ms |
| `C8_ungated_all_four` (ungated) | 84.4% | 11.4% | 0.9302 | 2435.3 | +262.6 ms |

## 4. Month 4 vs. Month 3 Overall Delta

| Combination | M3 DR@0.5 | M4 DR@0.5 | ΔDR | M3 FAR@0.5 | M4 FAR@0.5 | ΔFAR | M3 AUC | M4 AUC |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| `C1_video_alone` | 71.0% | 55.6% | -15.5 pp | 54.5% | 45.7% | -8.8 pp | 0.6292 | 0.5771 |
| `C2_video_rppg` | 73.7% | 60.0% | -13.7 pp | 54.5% | 48.6% | -6.0 pp | 0.6005 | 0.5803 |
| `C3_video_syncnet` | 73.7% | 73.3% | -0.4 pp | 59.1% | 71.4% | +12.3 pp | 0.5915 | 0.5937 |
| `C4_video_audio` | 76.3% | 80.0% | +3.7 pp | 4.5% | 5.7% | +1.2 pp | 0.8911 | 0.9302 |
| `C5_video_rppg_syncnet` | 76.3% | 73.3% | -3.0 pp | 68.2% | 71.4% | +3.3 pp | 0.6005 | 0.5956 |
| `C6_video_rppg_audio` | 79.0% | 80.0% | +1.1 pp | 4.5% | 5.7% | +1.2 pp | 0.9139 | 0.9327 |
| `C7_video_syncnet_audio` | 89.5% | 84.4% | -5.0 pp | 9.1% | 8.6% | -0.5 pp | 0.9312 | 0.9314 |
| `C8_all_four` | 92.1% | 84.4% | -7.7 pp | 9.1% | 11.4% | +2.3 pp | 0.9462 | 0.9314 |

## 5. Per-Condition Ablation Breakdown

### Condition: `nominal`

| Combination | N (R/F) | DR@0.5 | FAR@0.5 | AUC | Uncertain | Mean ms |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| `C1_video_alone` | 20 (10/10) | 100.0% | 30.0% | 0.9700 | 45.0% | 992.6 |
| `C2_video_rppg` | 20 (10/10) | 100.0% | 40.0% | 0.9700 | 45.0% | 1602.8 |
| `C3_video_syncnet` | 20 (10/10) | 100.0% | 100.0% | 0.9700 | 30.0% | 2756.0 |
| `C4_video_audio` | 20 (10/10) | 100.0% | 10.0% | 1.0000 | 10.0% | 1126.0 |
| `C5_video_rppg_syncnet` | 20 (10/10) | 100.0% | 100.0% | 0.9700 | 30.0% | 3366.2 |
| `C6_video_rppg_audio` | 20 (10/10) | 100.0% | 10.0% | 1.0000 | 15.0% | 1736.2 |
| `C7_video_syncnet_audio` | 20 (10/10) | 100.0% | 20.0% | 0.9900 | 45.0% | 2889.3 |
| `C8_all_four` | 20 (10/10) | 100.0% | 30.0% | 0.9900 | 45.0% | 3499.6 |

### Condition: `dubbed_audio`

| Combination | N (R/F) | DR@0.5 | FAR@0.5 | AUC | Uncertain | Mean ms |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| `C1_video_alone` | 20 (5/15) | 13.3% | 40.0% | 0.4133 | 40.0% | 1058.9 |
| `C2_video_rppg` | 20 (5/15) | 26.7% | 40.0% | 0.4133 | 40.0% | 1661.2 |
| `C3_video_syncnet` | 20 (5/15) | 60.0% | 60.0% | 0.5467 | 70.0% | 2937.2 |
| `C4_video_audio` | 20 (5/15) | 53.3% | 20.0% | 0.6933 | 10.0% | 1185.2 |
| `C5_video_rppg_syncnet` | 20 (5/15) | 60.0% | 60.0% | 0.5600 | 75.0% | 3539.6 |
| `C6_video_rppg_audio` | 20 (5/15) | 53.3% | 20.0% | 0.6933 | 15.0% | 1787.6 |
| `C7_video_syncnet_audio` | 20 (5/15) | 66.7% | 20.0% | 0.7467 | 50.0% | 3063.6 |
| `C8_all_four` | 20 (5/15) | 66.7% | 20.0% | 0.7333 | 50.0% | 3665.9 |

### Condition: `dubbed_attacks_only`

| Combination | N (R/F) | DR@0.5 | FAR@0.5 | AUC | Uncertain | Mean ms |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| `C1_video_alone` | 15 (0/15) | 13.3% | 0.0% | N/A | 46.7% | 1004.0 |
| `C2_video_rppg` | 15 (0/15) | 26.7% | 0.0% | N/A | 46.7% | 1528.8 |
| `C3_video_syncnet` | 15 (0/15) | 60.0% | 0.0% | N/A | 73.3% | 2731.7 |
| `C4_video_audio` | 15 (0/15) | 53.3% | 0.0% | N/A | 6.7% | 1131.7 |
| `C5_video_rppg_syncnet` | 15 (0/15) | 60.0% | 0.0% | N/A | 73.3% | 3256.5 |
| `C6_video_rppg_audio` | 15 (0/15) | 53.3% | 0.0% | N/A | 13.3% | 1656.5 |
| `C7_video_syncnet_audio` | 15 (0/15) | 66.7% | 0.0% | N/A | 46.7% | 2859.3 |
| `C8_all_four` | 15 (0/15) | 66.7% | 0.0% | N/A | 46.7% | 3384.1 |

### Condition: `low_light`

| Combination | N (R/F) | DR@0.5 | FAR@0.5 | AUC | Uncertain | Mean ms |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| `C1_video_alone` | 20 (10/10) | 30.0% | 10.0% | 0.6300 | 45.0% | 902.4 |
| `C2_video_rppg` | 20 (10/10) | 30.0% | 10.0% | 0.6300 | 45.0% | 902.4 |
| `C3_video_syncnet` | 20 (10/10) | 40.0% | 20.0% | 0.5900 | 50.0% | 1254.4 |
| `C4_video_audio` | 20 (10/10) | 90.0% | 0.0% | 1.0000 | 15.0% | 1038.1 |
| `C5_video_rppg_syncnet` | 20 (10/10) | 40.0% | 20.0% | 0.5900 | 50.0% | 1254.4 |
| `C6_video_rppg_audio` | 20 (10/10) | 90.0% | 0.0% | 1.0000 | 15.0% | 1038.1 |
| `C7_video_syncnet_audio` | 20 (10/10) | 90.0% | 0.0% | 1.0000 | 15.0% | 1390.2 |
| `C8_all_four` | 20 (10/10) | 90.0% | 0.0% | 1.0000 | 15.0% | 1390.2 |

### Condition: `no_face`

| Combination | N (R/F) | DR@0.5 | FAR@0.5 | AUC | Uncertain | Mean ms |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| `C1_video_alone` | 20 (10/10) | 100.0% | 100.0% | 0.5000 | 100.0% | 0.0 |
| `C2_video_rppg` | 20 (10/10) | 100.0% | 100.0% | 0.5000 | 100.0% | 0.0 |
| `C3_video_syncnet` | 20 (10/10) | 100.0% | 100.0% | 0.5000 | 100.0% | 0.0 |
| `C4_video_audio` | 20 (10/10) | 90.0% | 0.0% | 0.9900 | 10.0% | 135.2 |
| `C5_video_rppg_syncnet` | 20 (10/10) | 100.0% | 100.0% | 0.5000 | 100.0% | 0.0 |
| `C6_video_rppg_audio` | 20 (10/10) | 90.0% | 0.0% | 0.9900 | 10.0% | 135.2 |
| `C7_video_syncnet_audio` | 20 (10/10) | 90.0% | 0.0% | 0.9900 | 10.0% | 135.2 |
| `C8_all_four` | 20 (10/10) | 90.0% | 0.0% | 0.9900 | 10.0% | 135.2 |

## 6. Production Deterministic JudgeAgent Cross-Check (`C8`)

- **Evaluated clips:** 80 | **DR@0.5:** 80.0% | **FAR@0.5:** 8.6% | **AUC:** 0.9133 | **Uncertain rate:** 3.8%

## 7. Which Signals Earn Their Cost (Data-Driven Summary)

- **rPPG (`C2 - C1`):** ΔDR `+4.4 pp`, ΔFAR `+2.9 pp`, ΔAUC `+0.0032`, added mean latency `+303.1 ms`.
- **SyncNet (`C3 - C1`):** ΔDR `+17.8 pp`, ΔFAR `+25.7 pp`, ΔAUC `+0.0166`, added mean latency `+998.4 ms`.
- **AASIST Audio (`C4 - C1`):** ΔDR `+24.4 pp`, ΔFAR `-40.0 pp`, ΔAUC `+0.3531`, added mean latency `+132.6 ms`.
- **SyncNet + AASIST (`C7 - C1`):** ΔDR `+28.9 pp`, ΔFAR `-37.1 pp`, ΔAUC `+0.3543`, added mean latency `+1131.1 ms`.
- **All 4 Gated (`C8 - C1`):** ΔDR `+28.9 pp`, ΔFAR `-34.3 pp`, ΔAUC `+0.3543`, added mean latency `+1434.2 ms`.
