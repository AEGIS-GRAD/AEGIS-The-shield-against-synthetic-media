# AEGIS `v1.0-defense` Release Notes (Release Candidate)

> **Status:** All Month 4 verification gates (AI Task 1 Containerized Smoke & Regression, AI Task 6 `[EMULATION - EDGE CAPPED]` Live Edge Profiling, Dev Task 2 Frozen Web UI QA + Linux Snapshots + Lighthouse, and 6/6 Release Readiness Checks) are **GREEN** on branch `feat/m4-release-validation-suite` (base `main @ 3cecbf9`). Final tag `v1.0-defense` and `main` branch-protection lock (Phase 4B) await final merge approval.

- **Release Tag (Planned):** `v1.0-defense`
- **Model & Calibrator Freeze Tag:** `m4-w4-model-freeze-v1.1` ([docs/MODEL_FREEZE_STATEMENT.md](docs/MODEL_FREEZE_STATEMENT.md))
- **Model Registry SHA-256:** `a01fac8bb9c95b5ca0882355b47827ff6ebab272833ea976fd90451ff93d9bca` (`freeze.frozen = true`)
- **Smoke Manifest SHA-256:** `0c3d10af578bf0a12ad6f0894f592c8ebf44986228584a18e3f340ee69c5e4dc` (`eval/manifests/freeze_smoke_set.json`, `N=52`)
- **Verified (UTC):** `2026-12-26T02:14:47Z`

---

## 1. Frozen Model, Calibrator & Capability Manifest Registry Hashes

All digests verified against `model_registry/registry.json` (`freeze.frozen_active`).

| Modality | Detector | Frozen Entry ID | Checkpoint SHA-256 | Calibrator | Calibrator SHA-256 | Manifest SHA-256 |
| :--- | :--- | :--- | :--- | :---: | :--- | :--- |
| **audio** | `aasist` | `aasist@1.0.0-asvspoof19` | `51d2d9cf0738172f61e2a384ec50a54a55363240f67c971ed55a92435bc1a1c0` | `v2.0.0` | `2add3dab06ca130e6e5aa4ddad0a10a9005c54d4dd741147997d19848a15c081` | `3487a58c99364026836ddaf41fdb7530eef1a3039ce637811c34638c3b911e38` |
| **text** | `detector_text` | `detector_text@1.0.0-asis` | `c024a1704c65f5a4bffeda58745c58fc0ed67d6ca07b158b068a257238815265` | `v2.0.0` | `301bb6aa08061c047b0da9131e3c0c2e7e2867f10438df90bbd34ea6c59ba307` | `b16d0039e89ebe34834cdb7ea191ee03ffaa371503fc71a641d20ec7d4e6b65c` |
| **image** | `image` | `image@1.1.0-hardneg-finetuned` | `2204630442e62d3fce28204f2b333354602956eef2da1734b18fcefad8664371` | `v2.1.0` | `b19aa108ed73957b279307b132d1d01b148eaaece6e2ec113d203a1e2a66fc34` | `2dfacbf48eb51638d939b99978792f4231f7e1592b4983f1a943f83499cefb84` |
| **video** | `video-classifier` | `video-classifier@2.1.0-hardneg-finetuned` | `726aead1aaa748a3e65c1f55e082096fea89a5c65019855a0a9bc0cf043e8a99` | `v2.1.0` | `2da87038744d1e76d415a382f01a18bcf67652fdf866a094615495194d34733f` | `a8bdb205e3d77889a63daa2537d53301a9583026ae1b21069453d8df0ab30ffb` |

---

## 2. Verification Summary

### 2.1 AI Task 1 — Final Containerized Smoke & Regression Benchmark
- **Report & Raw Outputs:** [eval/reports/final_smoke_regression_report.md](eval/reports/final_smoke_regression_report.md) | `eval/reports/final_smoke_regression_results.csv` | `eval/reports/final_smoke_regression_results.json` | `eval/reports/final_smoke_regression_audit_log.jsonl`
- **Container Image Digests Verified (`--mode container`):**
  - `aegis_detector_aasist`: `sha256:b46d189c4185978bfcb13036548e5aa60f045f88b21c376ef1947401051a380c`
  - `aegis_detector_image`: `sha256:e4bc6d3023d6c993d947a0f892f7d48c8158d91f89744003f26108877e73685b`
  - `aegis_detector_text`: `sha256:6b6f257dca10c60f4ffd1905a53bcc734238c8266c84c91a31efa319915051f7`
  - `aegis_detector_video_classifier`: `sha256:71d28284c8a1d608e25fa04648b91dc03f4457a777221c16e87263852b027660`
  - `aegis_detector_rppg`: `sha256:d98a927f5906e5db5e643af1945c1e06f39871ec193b644e19b200858ce5fc0a`
- **Smoke Deviation Results (`N=52` across all 4 frozen modalities — ALL `PASS` within tolerance):**
  - `video-classifier` (`N=2`): AUROC `1.0000` (`+0.0000`), Acc `0.5000` (`+0.0000`), ECE `0.3779` (`-0.0683`), `3767.40 ms` `[CONTAINER CPU]`
  - `image` (`N=32`): AUROC `0.9609` (`+0.0000`), Acc `0.8438` (`+0.0000`), ECE `0.1419` (`+0.0000`), `157.71 ms` `[CONTAINER CPU]`
  - `detector_text` (`N=10`): AUROC `1.0000` (`+0.0000`), Acc `0.9000` (`+0.0000`), ECE `0.1142` (`+0.0001`), `792.68 ms` `[CONTAINER CPU]`
  - `aasist` (`N=8`): AUROC `1.0000` (`+0.0000`), Acc `0.8750` (`+0.0000`), ECE `0.1655` (`+0.0001`), `308.80 ms` `[CONTAINER CPU]`
- **Deterministic Regression Suites (`4/4 PASS`):**
  - `final_edge_case_matrix`: **7/7 PASS** (`EC-01..EC-07`)
  - `court_demo_bundles_offline`: **8/8 ALL AS EXPECTED** (isolated stdlib-only `-I -S` execution)
  - `surveillance_windows_eer`: `N=136`, Fused EER `0.0000`, Spatial EER `0.3304` (`PASS`)
  - `benchmark_traceability_gate`: **`[PASS]`** (`0` violations)

### 2.2 AI Task 6 — Live Edge Inference Profiling (`[EMULATION - EDGE CAPPED]`)
- **Report & Raw CSVs:** [eval/reports/edge_hardware_profiling_report.md](eval/reports/edge_hardware_profiling_report.md) | `engine/benchmark/results_edge_profiling.csv` | `engine/benchmark/results_edge_live_stages.csv` | `engine/benchmark/results_edge_batch_profiling.csv`
- **Verified Container Envelope:** `--cpus=4 --memory=4g --memory-swap=4g` (`4.0` vCPUs, `4096.0 MB` RAM verified via Linux cgroups; every figure explicitly labeled `[EMULATION - EDGE CAPPED]`, emulated).
- **Full Live Pipeline Breakdown (Video Swin-Tiny INT8 + Kernel Fusion, 16F window / stride 8 @ 30 FPS = `266.67 ms` budget):**
  - Frame Hash-Chaining (`SHA-256`, 8F): `18.08 ms` (`6.78%` of budget)
  - Face Detection (`FaceTracker` Haar, `redetect_every=5`): `20.92 ms` (`7.85%`)
  - PRNU Extraction + PCE (`db4` level-4): `241.94 ms` (`every=1`, `90.73%`) / `30.57 ms` (`every=8` keyframe, `11.46%`)
  - Video Swin-Tiny INT8 Inference (16F): `486.56 ms` (`182.46%`)
  - Streaming rPPG (`CHROM`, face crops): `1.89 ms` (`0.71%`)
  - **Full Live Total (`PRNU every=1`):** **`769.41 ms`** (`p95 = 799.63 ms`, `RTR = 2.8853`, `10.4 FPS`, Peak RAM `3647.88 MB`)
  - **Full Live Total (`PRNU every=8` keyframe):** **`558.03 ms`** (`p95 = 580.97 ms`, `RTR = 2.0926`, `14.34 FPS`, Peak RAM `3647.88 MB`)

### 2.3 Development Task 2 (Photo 1) — Frozen Web UI QA Suite (`Next.js 15.5.29`)
- **Playwright Cross-Browser & Mobile E2E:** **265/265 PASS** across Chromium, Firefox, WebKit, Mobile Chrome (Pixel 5), and Mobile Safari (iPhone 12) after fixing 3 issues logged in [web/e2e/reports/fixed-issues.md](web/e2e/reports/fixed-issues.md).
- **axe-core WCAG 2.1 AA:** **0 critical, 0 serious, 0 moderate, 0 minor** across all 10 audited views and states (including `/study`, Sealed Report + Grad-CAM scrubber w/ keyboard controls, and `QUARANTINED` SOC panel) — see [web/e2e/reports/accessibility-report.md](web/e2e/reports/accessibility-report.md).
- **Visual-Regression Snapshots:** **13/13 PASS** on Windows (`*-chromium-win32.png`) and **26/26 PASS** on Linux (`chromium` + `Mobile Chrome` `*-linux.png` verified twice inside `mcr.microsoft.com/playwright:v1.65.1-noble`), enabling strict pixel-diff enforcement in `.github/workflows/ci-web.yml`.
- **Lighthouse Performance Budget:** Real Desktop & Mobile audits recorded in [web/e2e/reports/performance-budget.md](web/e2e/reports/performance-budget.md) (Desktop Perf `87–100`, A11y `98–100`; Mobile Perf `62–98`, A11y `98–100`; documented exceptions `PERF-EXC-01`..`PERF-EXC-03`).
- **Impeccable UI Linter (`impeccable@4.1.0 detect src/`):** **0 issues**.

### 2.4 Security CI 7-Gate Audit & Signed-Off Exceptions
- Prior RC audit archive: [security/docs/week16/task01_7_gate_ci_release_audit.md](security/docs/week16/task01_7_gate_ci_release_audit.md) (`7/7` local gates PASS, `19/19` live GitHub Actions jobs `success` on `main @ b54444e`).
- Signed-off upstream exceptions (0 Critical findings):
  - **`EXC-01`**: `GHSA-rr9w-vmjp-9cg9` (`pillow==13.0.0`, Moderate, no upstream fix, 0 calls to `PIL.ImageMath`).
  - **`EXC-02`**: `postcss<=8.5.22` bundled inside `next@15.5.29` (build-time only over trusted stylesheets; 0 Critical prod npm advisories).

---

## 3. Known Limitations & Accepted Exceptions
- Systematic AI & system limitations (`M1`–`M3`): [docs/LIMITATIONS.md](docs/LIMITATIONS.md)
- Accepted UI performance exceptions (`PERF-EXC-01`..`PERF-EXC-03`): [web/e2e/reports/performance-budget.md](web/e2e/reports/performance-budget.md)
- Compose default note: `docker-compose.yml` still points default env vars for `detector_video_classifier`, `detector_image`, and `detector_text` at pre-freeze paths; frozen `m4-w4-model-freeze-v1.1` overrides were used for container smoke verification and should be aligned in `docker-compose.yml` before production deployment.
- Live surveillance CPU emulation note: 3D Video Swin-Tiny INT8 exceeds the `266.67 ms` 30 FPS stride budget on CPU emulation (`RTR = 2.8853 > 1.0`), confirming GPU/Jetson TensorRT acceleration is required for 30 FPS real-time operation; `B=16` exceeds the strict `4096 MB` non-swap edge memory cap (`B ∈ {1, 2, 4, 8}` fits cleanly).

---

## 4. Post-Freeze Hotfix Policy & Phase 4B Tag/Lock Commands

After `v1.0-defense` is tagged on `main`, **no further feature merges are allowed**. Only documented critical hotfixes (security vulnerability, demo-blocking crash, or verified regression) may be merged via Pull Request with:
1. Written hotfix justification linking the failing test/issue.
2. Passing status on all required CI gates (`Attack Harness Categories`, `Prompt & Payload Injection Suite`, `Gateway Validator Suite`, `Adversarial Robustness Smoke Tests`, `mTLS Connection Audit`, `Benchmark Generator Ban & CSV Traceability Gate`, `Web UI CI`).
3. Release tag bump (`v1.0.1-defense-hotfix`) and updated `RELEASE_NOTES.md`.

```powershell
# Phase 4B — Execute ONLY after all Week 4 PRs are merged & green on main:
git checkout main; git pull origin main
python scripts/verify_release_readiness.py --strict-commit --run-security-gates
git tag -a v1.0-defense -m "AEGIS v1.0-defense — Frozen Graduation Defense Release (m4-w4-model-freeze-v1.1)"
git push origin v1.0-defense
gh release create v1.0-defense --title "AEGIS v1.0-defense" --notes-file RELEASE_NOTES.md

# Verify/lock main branch protection (hotfix-only PRs, enforce_admins=true):
gh api repos/AEGIS-GRAD/AEGIS-The-shield-against-synthetic-media/branches/main/protection
```
