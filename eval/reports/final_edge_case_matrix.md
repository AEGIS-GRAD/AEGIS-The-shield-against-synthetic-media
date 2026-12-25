# AEGIS Final Edge-Case Stress Verification Matrix

| ID | Edge Case | Gating / Rule | Expected | Actual | Score | Citations | Wording | Status |
|:---|:---|:---|:---|:---|---:|:---:|:---:|:---:|
| `EC-01` | Low-light rPPG gating (lum=20) | `rppg_gate_low_luminance` | INTEGRITY_UNKNOWN/UNCERTAIN | **INTEGRITY_UNKNOWN** | 0.5 | True | True | **PASS** |
| `EC-02` | Dubbed audio (SyncNet desync + authentic visual/audio) | `none` | AUTHENTIC/UNCERTAIN | **AUTHENTIC** | 0.1693 | True | True | **PASS** |
| `EC-03` | Short clip (duration=1.5s) | `rppg_gate_short_duration` | INTEGRITY_UNKNOWN/UNCERTAIN | **INTEGRITY_UNKNOWN** | 0.5 | True | True | **PASS** |
| `EC-04` | No-face video (face_ratio=0.0) | `rppg_gate_low_face_ratio` | INTEGRITY_UNKNOWN/UNCERTAIN | **INTEGRITY_UNKNOWN** | 0.5 | True | True | **PASS** |
| `EC-05` | OOD human text (code/technical + stylometry divergence) | `none` | AUTHENTIC/UNCERTAIN | **UNCERTAIN** | 0.6202 | True | True | **PASS** |
| `EC-06` | Web/JPEG image (EXIF stripped + isolated FFT) | `none` | AUTHENTIC/UNCERTAIN | **AUTHENTIC** | 0.1092 | True | True | **PASS** |
| `EC-07` | Bundle with conflicting modalities (Authentic img+txt, Synthetic audio) | `flag_dominant_fusion` | SYNTHETIC/UNCERTAIN | **UNCERTAIN** | 0.91 | True | True | **PASS** |
