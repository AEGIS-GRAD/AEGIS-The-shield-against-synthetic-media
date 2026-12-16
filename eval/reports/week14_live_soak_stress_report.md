# AEGIS Week 14 Task 5 — Live Soak & Multi-Feed Stress Report

- **Generated:** `2026-12-16T19:33:09+00:00`
- **Host:** `Windows-11-10.0.26300-SP0` (12 logical CPUs, 15.7 GB RAM)
- **AI Inference Backend:** `swin3d_t_calibrated_cpu_stub` (`onnxruntime_active=False`)
- **NVIDIA GPU VRAM Probe:** `Available`
- **Measured Concurrent-Feed SLA Limit:** **8 feeds** (`p95 <= 267 ms`, `retention >= 95%`, `alerts_lost == 0`, `loop_leaks == 0`)
- **First Saturation / Failure Reason:** `tier=16 feeds failed (min_retention 75.3% < 95%)`

## 1. Concurrent-Feed Stress Tiers

| Feeds | Target FPS | Agg FPS | Min Retention | p50 (ms) | p95 (ms) | p99 (ms) | Backpressure Drops | Loop Leaks | Alerts Lost | SLA Verdict |
|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---|
| 1 | 20.0 | 19.42 | 100.0% | 11.19 | 26.87 | 31.61 | 0 | 0 | 0 | PASS |
| 4 | 20.0 | 75.75 | 99.6% | 13.92 | 36.21 | 51.82 | 11 | 0 | 0 | PASS |
| 8 | 20.0 | 151.85 | 99.7% | 13.02 | 31.51 | 49.21 | 16 | 0 | 0 | PASS |
| 16 | 20.0 | 220.92 | 75.3% | 39.42 | 106.44 | 132.53 | 886 | 0 | 0 | FAIL (min_retention 75.3% < 95%) |
| 24 | 20.0 | 217.06 | 49.2% | 56.43 | 181.9 | 223.75 | 1105 | 0 | 0 | FAIL (min_retention 49.2% < 95%) |
| 32 | 20.0 | 213.92 | 36.8% | 65.88 | 269.08 | 322.97 | 1205 | 0 | 0 | FAIL (min_retention 36.8% < 95%; p95_e2e 269.1ms > 267ms) |

## 2. Attack-Cycled Soak Results

- **Feeds:** `2` @ `20.0 FPS` for `60.81 s`
- **Quarantine Cycles Triggered (4 Vectors):** `9`
- **Post-Trigger Loop Frame Leaks:** `0`
- **Alerts Expected / Persisted / Lost / DLQ:** `9` / `9` / `0` / `0`
- **RSS Start -> End (MB):** `114.61` -> `135.63` (OLS slope: `-1111.51 MB/h`)
- **tracemalloc Heap Slope:** `-35.06 MB/h`
- **Peak GPU Memory Used (MB):** `123.0`

### Top `tracemalloc` Allocation Diffs (Post-Settle vs End)

| Allocation Site | Net Size Diff (KB) | Count Diff |
|---|---:|---:|
| `D:\AEGIS-The-shield-against-synthetic-media\security\gateway\ingestion\live_inference.py:278` | -6603.14 | -67 |
| `D:\AEGIS-The-shield-against-synthetic-media\eval\scripts\soak_and_stress_live_loop.py:333` | -2551.1 | -34 |
| `C:\Users\ahmed\AppData\Local\Packages\PythonSoftwareFoundation.Python.3.12_qbz5n2kfra8p0\LocalCache\local-packages\Python312\site-packages\numpy\fft\_pocketfft.py:94` | -401.62 | -13 |
| `C:\Users\ahmed\AppData\Local\Packages\PythonSoftwareFoundation.Python.3.12_qbz5n2kfra8p0\LocalCache\local-packages\Python312\site-packages\numpy\fft\_pocketfft.py:88` | -200.15 | -3 |
| `D:\AEGIS-The-shield-against-synthetic-media\security\forensics\prnu.py:77` | -100.09 | -2 |
| `D:\AEGIS-The-shield-against-synthetic-media\eval\scripts\soak_and_stress_live_loop.py:303` | 49.53 | 1585 |
| `D:\AEGIS-The-shield-against-synthetic-media\eval\scripts\soak_and_stress_live_loop.py:459` | 49.45 | 1606 |
| `D:\AEGIS-The-shield-against-synthetic-media\security\gateway\ingestion\live_inference.py:490` | 37.08 | 1582 |
| `D:\AEGIS-The-shield-against-synthetic-media\eval\scripts\soak_and_stress_live_loop.py:472` | 17.38 | 1 |
| `D:\AEGIS-The-shield-against-synthetic-media\security\fusion\feed_fusion.py:272` | 13.94 | 0 |

## 3. Resource Curves

![Soak & Stress Resource Curves](week14_soak_curves.png)
