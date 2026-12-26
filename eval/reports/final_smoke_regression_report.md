# Final Smoke & Regression Benchmark Report

- **Generated (UTC):** `2026-12-26T02:14:47.256497+00:00`
- **Git Commit:** `3cecbf9870c616a6bc1c9780f39e41a74b3258aa` (`feat/m4-release-validation-suite`, dirty=`True`)
- **Freeze Tag:** `m4-w4-model-freeze-v1.1`
- **Registry SHA-256:** `a01fac8bb9c95b5ca0882355b47827ff6ebab272833ea976fd90451ff93d9bca`
- **Smoke Manifest SHA-256:** `0c3d10af578bf0a12ad6f0894f592c8ebf44986228584a18e3f340ee69c5e4dc` (match=`True`)
- **Execution Mode:** `container`
- **Overall Status:** `PASS`

## 1. Stated Fail-Closed Tolerance Policy

- AUROC drop: `<= 0.005` | Accuracy drop: `<= 0.01` | Calibrated ECE increase: `<= 0.01`
- Per-sample score diff: `<= 0.0001` (same device) / `<= 0.01` (cross device)
- Latency budget (CPU): `avg <= 2500.0 ms`, `p95 <= 4000.0 ms`

## 2. Docker Image Digests

| Container | Image | Image ID | RepoDigests |
| :--- | :--- | :--- | :--- |
| `aegis_detector_aasist` | `gradprojectteccuuuuu-detector_aasist` | `sha256:b46d189c4185978bfcb13036548e5aa60f045f88b21c376ef1947401051a380c` | `gradprojectteccuuuuu-detector_aasist@sha256:b46d189c4185978bfcb13036548e5aa60f045f88b21c376ef1947401051a380c` |
| `aegis_detector_image` | `gradprojectteccuuuuu-detector_image` | `sha256:e4bc6d3023d6c993d947a0f892f7d48c8158d91f89744003f26108877e73685b` | `gradprojectteccuuuuu-detector_image@sha256:e4bc6d3023d6c993d947a0f892f7d48c8158d91f89744003f26108877e73685b` |
| `aegis_detector_rppg` | `gradprojectteccuuuuu-detector_rppg` | `sha256:d98a927f5906e5db5e643af1945c1e06f39871ec193b644e19b200858ce5fc0a` | `gradprojectteccuuuuu-detector_rppg@sha256:d98a927f5906e5db5e643af1945c1e06f39871ec193b644e19b200858ce5fc0a` |
| `aegis_detector_syncnet` | `absent` | `N/A` | `local-build` |
| `aegis_detector_text` | `gradprojectteccuuuuu-detector_text` | `sha256:6b6f257dca10c60f4ffd1905a53bcc734238c8266c84c91a31efa319915051f7` | `gradprojectteccuuuuu-detector_text@sha256:6b6f257dca10c60f4ffd1905a53bcc734238c8266c84c91a31efa319915051f7` |
| `aegis_detector_video_classifier` | `gradprojectteccuuuuu-detector_video_classifier` | `sha256:71d28284c8a1d608e25fa04648b91dc03f4457a777221c16e87263852b027660` | `gradprojectteccuuuuu-detector_video_classifier@sha256:71d28284c8a1d608e25fa04648b91dc03f4457a777221c16e87263852b027660` |
| `aegis_gateway_validator` | `absent` | `N/A` | `local-build` |
| `aegis_live_ingestion_gateway` | `absent` | `N/A` | `local-build` |
| `aegis_orchestrator` | `absent` | `N/A` | `local-build` |
| `aegis_web` | `absent` | `N/A` | `local-build` |

## 3. Smoke Set Deviation Table (All 4 Frozen Modalities)

| Detector | Frozen Entry | N | Baseline AUROC | Measured AUROC | Delta AUROC | Baseline Acc | Measured Acc | Delta Acc | Baseline ECE | Measured ECE | Delta ECE | Avg ms | P95 ms | Device | Status |
| :--- | :--- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | :---: | :---: |
| `video-classifier` | `video-classifier@2.1.0-hardneg-finetuned` | 2 | 1.0000 | 1.0000 | +0.0000 | 0.5000 | 0.5000 | +0.0000 | 0.4462 | 0.3779 | -0.0683 | 3767.40 | 3784.68 | `[CONTAINER CPU]` | `PASS` |
| `image` | `image@1.1.0-hardneg-finetuned` | 32 | 0.9609 | 0.9609 | +0.0000 | 0.8438 | 0.8438 | +0.0000 | 0.1419 | 0.1419 | +0.0000 | 157.71 | 218.98 | `[CONTAINER CPU]` | `PASS` |
| `detector_text` | `detector_text@1.0.0-asis` | 10 | 1.0000 | 1.0000 | +0.0000 | 0.9000 | 0.9000 | +0.0000 | 0.1141 | 0.1142 | +0.0001 | 792.68 | 1236.72 | `[CONTAINER CPU]` | `PASS` |
| `aasist` | `aasist@1.0.0-asvspoof19` | 8 | 1.0000 | 1.0000 | +0.0000 | 0.8750 | 0.8750 | +0.0000 | 0.1654 | 0.1655 | +0.0001 | 308.80 | 320.91 | `[CONTAINER CPU]` | `PASS` |

## 4. Deterministic Regression Suite Verification

| Suite | Expected | Exit Code | Status | Detail |
| :--- | :--- | ---: | :---: | :--- |
| `final_edge_case_matrix` | 7/7 PASS | 0 | `PASS` | `Wrote D:\Grad Projectt eccuuuuu\eval\reports\final_edge_case_matrix.csv and D:\Grad Projectt eccuuuuu\eval\reports\final_edge_case_matrix.md (7/7 PASS)` |
| `court_demo_bundles_offline` | all genuine PASS and tampered FAIL naming tampered artifact | 0 | `PASS` | `Result: ALL AS EXPECTED (8 bundles)` |
| `surveillance_windows_eer` | N=136, fused_eer=0.0000, spatial_eer=0.3304 | 0 | `PASS` | `N=136, fused_eer=0.0000, spatial_eer=0.3304` |
| `benchmark_traceability_gate` | 0 violations | 0 | `PASS` | `[PASS] Zero banned generators detected and every reported benchmark figure verified against raw CSV sources.` |
