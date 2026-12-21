# Edge Hardware Profiling Report: Live Surveillance Path (CSV-Verified)

> **Evaluation Mode:** `[EMULATION - HOST CPU]`  
> **Pipeline Components:** 3D Video Swin-Tiny (`swin3d_t_surveillance_int8.onnx`) + Streaming rPPG (`16`-frame window, stride `8` @ `30` FPS = `266.67` ms budget)  
> **Benchmark Script:** `engine/benchmark/profile_edge_hardware.py`  
> **Measured Frame Source:** `web/public/sample_videos/authentic_feed.mp4`  
> **Measured EER Source:** `eval/reports/surveillance_benchmark_windows.csv` (`N=136` windows)  
> **Raw Tabular Sources:** `engine/benchmark/results_edge_profiling.csv` | `engine/benchmark/results_edge_batch_profiling.csv`

---

## 1. Executive Summary & Evaluation Integrity (`M3-L5` Remediated)

All synthetic random frame tensors (`np.random.randn`, `np.random.randint`) and hardcoded EER constants (`0.052`, `0.055`) have been removed from `engine/benchmark/profile_edge_hardware.py`:
1. **Real Video Frame Profiling:** Latency, throughput, and process RSS memory are measured directly on real decoded frames from `web/public/sample_videos/authentic_feed.mp4`.
2. **CSV-Derived Equal Error Rate:** End-to-end fused pipeline EER (**0.00%**) and standalone spatial AI window EER (**33.04%**) are computed directly from the `N=136` real-byte windows in `eval/reports/surveillance_benchmark_windows.csv`.
3. **Impact of ONNX Graph Kernel Fusion:** Enabling `GraphOptimizationLevel.ORT_ENABLE_ALL` cuts 16-frame sliding-window latency on host CPU from **1002.72 ms** (`RTR = 3.7602`) down to **598.36 ms** (`RTR = 2.2438`, a **40.3%** reduction) and more than doubles batch-16 throughput from **15.2 FPS** to **34.1 FPS** (peaking at **38.9 FPS** at `B=8`). Because 3D Video Swin-Tiny (`33.7 MB` INT8) exceeds the `266.67 ms` 30 FPS stride budget on CPU emulation (`RTR = 2.2438 > 1.0`), GPU / Jetson TensorRT execution is required for 30 FPS real-time deployment.

---

## 2. Measured Pareto Frontier Table

All figures match `engine/benchmark/results_edge_profiling.csv`.

| Configuration | Precision | Kernel Fusion | Clip Latency ($B=1$, ms) | Window Latency (16F, ms) | P95 Window Latency (ms) | Spatial Mean (ms) | rPPG Mean (ms) | Real-Time Ratio (RTR) | Throughput ($B=16$, FPS) | Peak Throughput (FPS) | Peak RAM (MB) | Fused EER (%) | Spatial AI EER (%) | Eval Windows ($N$) | SLA Verdict |
| :--- | :---: | :---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | :---: |
| **Video Swin-Tiny INT8 (Quantized)** | INT8 | Disabled | 1073.65 | 1002.72 | 1015.04 | 973.35 | 29.36 | 3.7602 | 15.2 | 16.6 | 5168.44 | 0.00% | 33.04% | 136 | `FAIL (RTR > 1.0)` |
| **Video Swin-Tiny INT8 + Kernel Fusion (Optimized)** | INT8 | Enabled | 492.28 | 598.36 | 607.83 | 554.27 | 44.08 | 2.2438 | 34.1 | 38.9 | 4049.43 | 0.00% | 33.04% | 136 | `FAIL (RTR > 1.0)` |

---

## 3. Dynamic Batching Sweep ($B \in \{1, 2, 4, 8, 16\}$)

All figures match `engine/benchmark/results_edge_batch_profiling.csv`.

### 3.1 Video Swin-Tiny INT8 + Kernel Fusion (Optimized)

| Batch Size | p50 Latency (ms) | p90 Latency (ms) | p95 Latency (ms) | Mean Latency (ms) | Throughput (FPS) | Latency per Frame (ms) |
| ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 1 | 492.28 | 518.70 | 522.00 | 492.28 | 32.5 | 30.77 |
| 2 | 955.65 | 964.03 | 965.07 | 955.65 | 33.5 | 29.86 |
| 4 | 1841.15 | 1904.32 | 1912.21 | 1841.15 | 34.8 | 28.77 |
| 8 | 3291.36 | 3292.25 | 3292.36 | 3291.36 | 38.9 | 25.71 |
| 16 | 7509.88 | 7612.31 | 7625.12 | 7509.88 | 34.1 | 29.34 |

### 3.2 Video Swin-Tiny INT8 (Quantized, Fusion Disabled)

| Batch Size | p50 Latency (ms) | p90 Latency (ms) | p95 Latency (ms) | Mean Latency (ms) | Throughput (FPS) | Latency per Frame (ms) |
| ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 1 | 1073.65 | 1080.12 | 1080.93 | 1073.65 | 14.9 | 67.10 |
| 2 | 1923.22 | 1945.93 | 1948.76 | 1923.22 | 16.6 | 60.10 |
| 4 | 4259.81 | 4545.37 | 4581.06 | 4259.81 | 15.0 | 66.56 |
| 8 | 8344.66 | 8824.33 | 8884.29 | 8344.66 | 15.3 | 65.19 |
| 16 | 16815.48 | 17568.53 | 17662.66 | 16815.48 | 15.2 | 65.69 |
