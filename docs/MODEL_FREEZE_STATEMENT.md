# AEGIS Final Model & Calibrator Freeze Statement

**Freeze Tag:** `m4-w3-model-freeze-v1.0` | **Date (UTC):** `2026-12-21` | **Base Commit:** `998175d`  
**Registry Artifact:** `model_registry/registry.json` (`sha256=d5cf6624082fd77e...`)  
**Pinned Smoke Set:** `eval/manifests/freeze_smoke_set.json` (`sha256=d0ada0e7fee82b80...`)

## 1. Frozen Checkpoints, Calibrators & Capability Manifests

| Modality | Detector | Frozen Registry Entry | Checkpoint SHA-256 (16-hex) | Calibrator Version & SHA-256 | Manifest SHA-256 | Gate AUROC / Lat |
| :--- | :--- | :--- | :--- | :--- | :--- | :---: |
| **video** | `video-classifier` | `video-classifier@2.1.0-hardneg-finetuned` | `726aead1aaa748a3` | `v2.1.0` (`2da87038744d1e76`) | `a8bdb205e3d77889` | `1.0` / `1980.15 ms` |
| **image** | `image` | `image@1.0.0-commfor` | `b89f36275f3bf5e2` | `v2.0.0` (`de3f2a7d130987c0`) | `232bffcfb6f2f3b5` | `1.0` / `22.93 ms` |
| **text** | `detector_text` | `detector_text@1.0.0-asis` | `c024a1704c65f5a4` | `v2.0.0` (`301bb6aa08061c04`) | `b16d0039e89ebe34` | `1.0` / `159.92 ms` |
| **audio** | `aasist` | `aasist@1.0.0-asvspoof19` | `51d2d9cf0738172f` | `v2.0.0` (`2add3dab06ca130e`) | `3487a58c99364026` | `1.0` / `15.05 ms` |

## 2. Rollback Rehearsal & Smoke-Set Determinism Proof

- **Video (`video-classifier`):** Rehearsed full rollback `2.1.0-hardneg-finetuned -> 2.0.0-df40-finetuned -> 2.1.0-hardneg-finetuned`. Pinned smoke outputs matched identically (`max_abs_diff = 0.0` rollback, `0.0` roll-forward).
- **Text (`detector_text`):** Rehearsed two-version promotion & rollback `1.0.0-asis -> 1.1.0-lora-finetuned -> 1.0.0-asis`. Restored baseline smoke outputs matched identically (`max_abs_diff = 0.0`).
- **Image (`image`) & Audio (`aasist`):** Both single-checkpoint frozen entries passed all 5 `PromotionGate` checks (including live FastAPI contract tests and atomic capability manifest updates) with deterministic smoke-set repeatability (`max_abs_diff = 0.0` image, `0.0` audio).
- **Full Audit Log:** [`eval/reports/model_freeze_rollback_rehearsal.md`](../eval/reports/model_freeze_rollback_rehearsal.md) and [`eval/reports/model_freeze_rollback_rehearsal.json`](../eval/reports/model_freeze_rollback_rehearsal.json).

## 3. Change-Control & Post-Freeze Gate Policy

1. **No Un-Gated Changes:** `model_registry/registry.json` is locked with `freeze.frozen = true` under tag `m4-w3-model-freeze-v1.0`.
2. **Mandatory Gate + New Tag:** `PromotionGate.promote()` and `ModelRegistry.activate_entry()` fail closed with `RegistryFrozenError` on any mutation that omits a distinct `--new-tag` and a passing 5-check gate run (verified post-freeze: refused promotion left `registry.json` byte-identical).
3. **Downstream Benchmark Baseline:** All Week 3–4 evaluations (Multimodal Ablation, Cross-Dataset Generalization, Full-System Benchmark, RQ1/RQ2 Planner Experiments, and Edge Profiling) MUST reference this frozen tag and its SHA-256 digests.
