# AEGIS Final Model & Calibrator Freeze Statement

**Freeze Tag:** `m4-w4-model-freeze-v1.1` | **Date (UTC):** `2026-12-23` | **Base Commit:** `d3a773f`  
**Previous Freeze Tag:** `m4-w3-model-freeze-v1.0`  
**Registry Artifact:** `model_registry/registry.json` (`sha256=a01fac8bb9c95b5c...`)  
**Pinned Smoke Set:** `eval/manifests/freeze_smoke_set.json` (`sha256=0c3d10af578bf0a1...`)

## 1. Frozen Checkpoints, Calibrators & Capability Manifests

| Modality | Detector | Frozen Registry Entry | Checkpoint SHA-256 (16-hex) | Calibrator Version & SHA-256 | Manifest SHA-256 | Gate AUROC / Lat |
| :--- | :--- | :--- | :--- | :--- | :--- | :---: |
| **video** | `video-classifier` | `video-classifier@2.1.0-hardneg-finetuned` | `726aead1aaa748a3` | `v2.1.0` (`2da87038744d1e76`) | `a8bdb205e3d77889` | `1.0` / `1980.15 ms` |
| **image** | `image` | `image@1.1.0-hardneg-finetuned` | `2204630442e62d3f` | `v2.1.0` (`b19aa108ed73957b`) | `2dfacbf48eb51638` | `0.9609` / `392.30 ms` (CPU, N=32) |
| **text** | `detector_text` | `detector_text@1.0.0-asis` | `c024a1704c65f5a4` | `v2.0.0` (`301bb6aa08061c04`) | `b16d0039e89ebe34` | `1.0` / `159.92 ms` |
| **audio** | `aasist` | `aasist@1.0.0-asvspoof19` | `51d2d9cf0738172f` | `v2.0.0` (`2add3dab06ca130e`) | `3487a58c99364026` | `1.0` / `15.05 ms` |

## 2. Rollback Rehearsal & Smoke-Set Determinism Proof

- **Image (`image`):** Rehearsed full two-version rollback & roll-forward `1.1.0-hardneg-finetuned -> 1.0.0-commfor -> 1.1.0-hardneg-finetuned` on the C2PA-audited `N=32` manifest `eval/manifests/image_gate_subset_v2.jsonl`. Outputs matched identically (`max_abs_diff = 0.0` rollback raw/cal, `0.0` roll-forward raw/cal). Audit proof: [`eval/reports/image_hardneg_promotion_rollback.json`](../eval/reports/image_hardneg_promotion_rollback.json).
- **Video (`video-classifier`):** Rehearsed full rollback `2.1.0-hardneg-finetuned -> 2.0.0-df40-finetuned -> 2.1.0-hardneg-finetuned`. Pinned smoke outputs matched identically (`max_abs_diff = 0.0` rollback, `0.0` roll-forward).
- **Text (`detector_text`):** Rehearsed two-version promotion & rollback `1.0.0-asis -> 1.1.0-lora-finetuned -> 1.0.0-asis`. Restored baseline smoke outputs matched identically (`max_abs_diff = 0.0`).
- **Audio (`aasist`):** Passed all 5 `PromotionGate` checks (including live FastAPI contract tests and atomic capability manifest updates) with deterministic smoke-set repeatability (`max_abs_diff = 0.0`).
- **Prior Freeze Audit Log (`v1.0`):** [`eval/reports/model_freeze_rollback_rehearsal.md`](../eval/reports/model_freeze_rollback_rehearsal.md) and [`eval/reports/model_freeze_rollback_rehearsal.json`](../eval/reports/model_freeze_rollback_rehearsal.json).

### Image Gate Manifest Audit Note (`v1 -> v2`)
- Legacy `eval/manifests/image_gate_subset.jsonl` (`N=8`) is preserved untouched on disk. A C2PA forensic inspection discovered that two files labeled `real` (`web/public/subject.jpg` and `web/public/cctv.jpg`) carry embedded **OpenAI Media Service API (`gpt-image`, `trainedAlgorithmicMedia`)** C2PA provenance signatures (`v1.1` flagged `subject.jpg` at `0.9591` vs. baseline `0.0014`).
- `image@1.1.0-hardneg-finetuned` was therefore gated on a clean, un-cherry-picked, C2PA-audited **10-generator `N=32` manifest** ([`eval/manifests/image_gate_subset_v2.jsonl`](../eval/manifests/image_gate_subset_v2.jsonl), `sha256=ff4113c1fd508771...`) with policy `min_auroc=0.90`, `max_auroc_drop=0.03`, `min_accuracy=0.80` (stricter than baseline `1.0.0`'s `0.7812`), `max_accuracy_drop=0.03`.

## 3. Change-Control & Post-Freeze Gate Policy

1. **No Un-Gated Changes:** `model_registry/registry.json` is locked with `freeze.frozen = true` under tag `m4-w4-model-freeze-v1.1`.
2. **Mandatory Gate + New Tag:** `PromotionGate.promote()` and `ModelRegistry.activate_entry()` fail closed with `RegistryFrozenError` on any mutation that omits a distinct `--new-tag` and a passing 5-check gate run (verified post-freeze: refused promotion and direct rollback left `registry.json` byte-identical at `sha256=a01fac8bb9c95b5c...`).
3. **Downstream Benchmark Baseline:** All Week 4+ evaluations (Multimodal Ablation, Cross-Dataset Generalization, Full-System Benchmark, RQ1/RQ2 Planner Experiments, and Edge Profiling) MUST reference this frozen tag and its SHA-256 digests.
