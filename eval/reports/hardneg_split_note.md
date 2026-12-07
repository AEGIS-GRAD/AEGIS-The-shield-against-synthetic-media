# AEGIS Task 7 — Hard-Negative Pool Split & Leakage Audit Notes

- **Generated (UTC):** `2026-12-07 16:53:42Z`
- **Mode:** `EVAL_BASELINE_AUDIT_ONLY`
- **Overall Audit Status:** `PASS`
- **Read-Only Eval Immutability:** `INTACT` (40 files verified unchanged)

---

## 1. Protected Read-Only Month 3 Evaluation Inventory

| Modality | Indexed Eval Records | Identities Protected | Source/Parent IDs | Blocked Generators | SHA-256s | dHashes | Missing Optional Paths |
|---|---:|---:|---:|---:|---:|---:|---|
| `video` | 644 | 419 | 1049 | 16 | 15 | 6 | eval/data/video_subset, eval/data/multimodal_ablation_set |
| `image` | 16 | 0 | 13 | 1 | 8 | 8 | eval/data/image_eval/manifest.csv, eval/data/robustness/image_manifest.json, eval/data/image_eval, eval/data/robustness/images |
| `text` | 456 | 0 | 456 | 25 | 448 | 0 | eval/data/text_eval/manifest.jsonl, detectors/text-detector/data/datasets/heldout_test.jsonl, eval/data/robustness/text |

---

## 2. External Raw Source Availability (Fail-Closed Status)

| Modality | Source Key | Configured Path | Status |
|---|---|---|---|
| `video` | `df40_wav2lip_root` | `D:/datasets/DF40/wav2lip_train` | `NOT_MOUNTED_LOCALLY` |
| `video` | `ffpp_c23_root` | `D:/archive/FaceForensics++_C23` | `NOT_MOUNTED_LOCALLY` |
| `video` | `celeb_df_v2_root` | `D:/datasets/Celeb-DF-v2` | `NOT_MOUNTED_LOCALLY` |
| `video` | `wild_deepfake_root` | `D:/datasets/wild-deepfake` | `NOT_MOUNTED_LOCALLY` |
| `image` | `openfake_train_root` | `D:/datasets/OpenFake` | `NOT_MOUNTED_LOCALLY` |
| `image` | `web_hardneg_root` | `D:/datasets/web_hardneg_images` | `NOT_MOUNTED_LOCALLY` |
| `image` | `matched_real_root` | `D:/datasets/matched_real_photos` | `NOT_MOUNTED_LOCALLY` |
| `text` | `mage_train_root` | `D:/datasets/MAGE_train` | `NOT_MOUNTED_LOCALLY` |
| `text` | `human_ood_genres_root` | `D:/datasets/human_ood_genres` | `NOT_MOUNTED_LOCALLY` |
| `text` | `non_native_esl_root` | `D:/datasets/non_native_esl` | `NOT_MOUNTED_LOCALLY` |
| `text` | `candidate_scores_csv` | `—` | `UNCONFIGURED` |

---

## 3. Reproducible Staging & Verification Commands

```bash
# Stage all modalities once external raw roots in eval/config/data_paths.yaml are mounted (fail-closed):
python eval/scripts/curate_hardneg.py --modality all --clean

# Independently verify any staged pool under eval/data/hardneg/:
python eval/scripts/validate_hardneg_pools.py --modality all
```
