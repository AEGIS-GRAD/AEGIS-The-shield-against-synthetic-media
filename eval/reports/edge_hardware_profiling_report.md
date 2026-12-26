# Edge Hardware Profiling Report: Full Live Surveillance Path (`[EMULATION - EDGE CAPPED]`, CSV-Verified)

> **Evaluation Mode:** `[EMULATION - EDGE CAPPED]` (`emulated`)  
> **Container Resource Envelope (Verified via Linux cgroups):** `4.0` vCPUs (`--cpus=4`), `4096.0 MB` RAM (`--memory=4g --memory-swap=4g`, swap disabled)  
> **Full Live Pipeline Components:** Frame Hash-Chaining (`SHA-256`) + Face Detection (`FaceTracker` Haar cascade, `redetect_every=5`) + PRNU Hardware Sensor Fingerprinting (`db4` level-4 DWT + FFT PCE) + 3D Video Swin-Tiny (`swin3d_t_surveillance_int8.onnx`) + Streaming rPPG (`CHROM`, `16`-frame window, stride `8` @ `30` FPS = `266.67` ms budget)  
> **Benchmark Script:** `engine/benchmark/profile_edge_hardware.py` (executed inside `engine/docker/Dockerfile.edge_profile`)  
> **Measured Frame Source:** `web/public/sample_videos/authentic_feed.mp4`  
> **Measured EER Source:** `eval/reports/surveillance_benchmark_windows.csv` (`N=136` windows)  
> **Raw Tabular Sources:** `engine/benchmark/results_edge_profiling.csv` | `engine/benchmark/results_edge_batch_profiling.csv` | `engine/benchmark/results_edge_live_stages.csv`

---

## 1. Executive Summary (`[EMULATION - EDGE CAPPED]`)

All latency, throughput, and RSS memory numbers below were measured inside a strictly resource-capped Linux container (`4.0` vCPUs, `4096.0 MB` RAM, zero swap) on real decoded frames from `web/public/sample_videos/authentic_feed.mp4`, with EER derived strictly from the `N=136` real-byte windows in `eval/reports/surveillance_benchmark_windows.csv`. Because no physical NVIDIA Jetson hardware is attached, **every figure is explicitly labeled `[EMULATION - EDGE CAPPED]` (emulated)**:

1. **Full Live Pipeline Breakdown (Optimized INT8 + Kernel Fusion):**
   - End-to-end window latency (Hash-Chaining + Haar Face Detection + per-frame PRNU + Video Swin-Tiny INT8 + Streaming rPPG) is **769.41 ms** (`p95 = 799.63 ms`, `RTR = 2.8853`, **10.4 FPS** sustainable, Peak RAM **3647.88 MB** inside the `4096.0 MB` cap).
   - **PRNU is the largest non-neural cost:** running `db4` level-4 DWT + FFT PCE on every frame (`8` frames/stride) consumes **241.94 ms** (`90.73%` of the `266.67 ms` stride budget). Switching PRNU to stride-keyframe cadence (`1` frame/stride) drops PRNU to **30.57 ms** (`11.46%` of budget) and cuts full-live latency from **769.41 ms** to **558.03 ms** (`RTR = 2.0926`, **14.34 FPS** sustainable).
   - **Hash-chaining (`18.08 ms`, `6.78%`), Haar face detection (`20.92 ms`, `7.85%`), and streaming rPPG (`1.89 ms`, `0.71%`)** together consume only `15.34%` of the `266.67 ms` budget.
2. **Impact of ONNX Graph Kernel Fusion:** Enabling `GraphOptimizationLevel.ORT_ENABLE_ALL` reduces standalone AI window latency from **981.65 ms** (`RTR = 3.6812`) to **615.82 ms** (`RTR = 2.3093`) and full-live window latency from **1265.95 ms** (`RTR = 4.7473`) to **769.41 ms** (`RTR = 2.8853`), while doubling peak batch throughput from **17.7 FPS** to **35.0 FPS**.
3. **4 GB Edge Memory Boundary Finding:** Under the strict `4096.0 MB` non-swap container cap, `B ∈ {1, 2, 4, 8}` completes cleanly (`Peak RAM = 3647.88–3732.16 MB`), whereas `B = 16` triggers Linux OOM-kill (`> 4096.0 MB`). Live single-stream surveillance operates at `B = 1`, fitting within `4096.0 MB` RAM; real-time 30 FPS (`RTR <= 1.0`) requires Jetson TensorRT / GPU acceleration.

---

## 2. Full Live Pipeline Stage Breakdown (`[EMULATION - EDGE CAPPED]`, Emulated)

All figures trace strictly to `engine/benchmark/results_edge_live_stages.csv` (`4.0` vCPU, `4096.0 MB` RAM cap, stride `8` @ `30` FPS = `266.67 ms` budget).

### 2.1 Video Swin-Tiny INT8 + Kernel Fusion (Optimized)

| Pipeline Stage | Scope | Mean (ms) | p50 (ms) | p95 (ms) | % of 266.67 ms Budget | Real-Time Ratio (RTR) | Peak RAM (MB) | Sustainable FPS | Label |
| :--- | :---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | :---: |
| **1. Frame Hash-Chaining (SHA-256, 8F stride)** | `per_stride` | 18.08 | 16.02 | 22.25 | 6.78% | 0.0678 | 3647.88 | — | `[EMULATION - EDGE CAPPED]` |
| **2. Face Detection (Haar, redetect_every=5)** | `per_stride` | 20.92 | 23.14 | 27.42 | 7.85% | 0.0785 | 3647.88 | — | `[EMULATION - EDGE CAPPED]` |
| **3a. PRNU Extraction + PCE (every frame, 8F)** | `per_stride` | 241.94 | 241.38 | 250.64 | 90.73% | 0.9073 | 3647.88 | — | `[EMULATION - EDGE CAPPED]` |
| **3b. PRNU Extraction + PCE (keyframe, 1F/stride)** | `per_stride` | 30.57 | 30.73 | 31.99 | 11.46% | 0.1146 | 3647.88 | — | `[EMULATION - EDGE CAPPED]` |
| **4. Video Swin-Tiny INT8 Inference (16F)** | `per_window` | 486.56 | 490.33 | 501.57 | 182.46% | 1.8246 | 3647.88 | — | `[EMULATION - EDGE CAPPED]` |
| **5. Streaming rPPG (CHROM, face crops)** | `per_stride` | 1.89 | 1.89 | 2.22 | 0.71% | 0.0071 | 3647.88 | — | `[EMULATION - EDGE CAPPED]` |
| **TOTAL (Full Live, PRNU every=1)** | `full_pipeline` | **769.41** | **777.15** | **799.63** | **288.53%** | **2.8853** | **3647.88** | **10.4** | `[EMULATION - EDGE CAPPED]` |
| **TOTAL (Full Live, PRNU every=8 keyframe)** | `full_pipeline` | **558.03** | **566.49** | **580.97** | **209.26%** | **2.0926** | **3647.88** | **14.34** | `[EMULATION - EDGE CAPPED]` |

### 2.2 Video Swin-Tiny INT8 (Quantized, Fusion Disabled)

| Pipeline Stage | Scope | Mean (ms) | p50 (ms) | p95 (ms) | % of 266.67 ms Budget | Real-Time Ratio (RTR) | Peak RAM (MB) | Sustainable FPS | Label |
| :--- | :---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | :---: |
| **1. Frame Hash-Chaining (SHA-256, 8F stride)** | `per_stride` | 16.20 | 14.86 | 18.50 | 6.07% | 0.0607 | 3732.16 | — | `[EMULATION - EDGE CAPPED]` |
| **2. Face Detection (Haar, redetect_every=5)** | `per_stride` | 20.51 | 21.19 | 28.62 | 7.69% | 0.0769 | 3732.16 | — | `[EMULATION - EDGE CAPPED]` |
| **3a. PRNU Extraction + PCE (every frame, 8F)** | `per_stride` | 242.96 | 237.91 | 258.79 | 91.11% | 0.9111 | 3732.16 | — | `[EMULATION - EDGE CAPPED]` |
| **3b. PRNU Extraction + PCE (keyframe, 1F/stride)** | `per_stride` | 30.48 | 29.49 | 32.41 | 11.43% | 0.1143 | 3732.16 | — | `[EMULATION - EDGE CAPPED]` |
| **4. Video Swin-Tiny INT8 Inference (16F)** | `per_window` | 984.51 | 937.47 | 1088.81 | 369.19% | 3.6919 | 3732.16 | — | `[EMULATION - EDGE CAPPED]` |
| **5. Streaming rPPG (CHROM, face crops)** | `per_stride` | 1.75 | 1.71 | 1.90 | 0.66% | 0.0066 | 3732.16 | — | `[EMULATION - EDGE CAPPED]` |
| **TOTAL (Full Live, PRNU every=1)** | `full_pipeline` | **1265.95** | **1225.36** | **1349.39** | **474.73%** | **4.7473** | **3732.16** | **6.32** | `[EMULATION - EDGE CAPPED]` |
| **TOTAL (Full Live, PRNU every=8 keyframe)** | `full_pipeline` | **1053.45** | **1020.17** | **1148.26** | **395.04%** | **3.9504** | **3732.16** | **7.59** | `[EMULATION - EDGE CAPPED]` |

---

## 3. Pareto Frontier Summary (`[EMULATION - EDGE CAPPED]`, Emulated)

All figures match `engine/benchmark/results_edge_profiling.csv`.

| Configuration | Precision | Kernel Fusion | Clip Latency ($B=1$, ms) | AI Window (16F, ms) | AI P95 (ms) | Full Live Window (ms) | Full Live RTR | Peak Throughput (FPS) | Peak RAM (MB) | Fused EER (%) | Spatial AI EER (%) | Eval Windows ($N$) | Label | SLA Verdict |
| :--- | :---: | :---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | :---: | :---: |
| **Video Swin-Tiny INT8 (Quantized)** | INT8 | Disabled | 980.16 | 981.65 | 995.60 | 1265.95 | 4.7473 | 17.7 | 3712.63 | 0.00% | 33.04% | 136 | `[EMULATION - EDGE CAPPED]` | `FAIL (RTR > 1.0)` |
| **Video Swin-Tiny INT8 + Kernel Fusion (Optimized)** | INT8 | Enabled | 507.31 | 615.82 | 818.24 | 769.41 | 2.8853 | 35.0 | 3647.88 | 0.00% | 33.04% | 136 | `[EMULATION - EDGE CAPPED]` | `FAIL (RTR > 1.0)` |

---

## 4. Dynamic Batching Sweep ($B \in \{1, 2, 4, 8\}$, `[EMULATION - EDGE CAPPED]`)

All figures match `engine/benchmark/results_edge_batch_profiling.csv`. ($B = 16$ omitted because it exceeds the strict `4096.0 MB` non-swap edge memory cap.)

### 4.1 Video Swin-Tiny INT8 + Kernel Fusion (Optimized)

| Batch Size | p50 Latency (ms) | p90 Latency (ms) | p95 Latency (ms) | Mean Latency (ms) | Throughput (FPS) | Latency per Frame (ms) | Label |
| ---: | ---: | ---: | ---: | ---: | ---: | ---: | :---: |
| 1 | 508.55 | 516.03 | 516.96 | 507.31 | 31.5 | 31.71 | `[EMULATION - EDGE CAPPED]` |
| 2 | 927.49 | 992.01 | 1000.08 | 951.51 | 33.6 | 29.73 | `[EMULATION - EDGE CAPPED]` |
| 4 | 1810.53 | 1877.68 | 1886.07 | 1829.64 | 35.0 | 28.59 | `[EMULATION - EDGE CAPPED]` |
| 8 | 3691.37 | 3706.97 | 3708.92 | 3657.97 | 35.0 | 28.58 | `[EMULATION - EDGE CAPPED]` |

### 4.2 Video Swin-Tiny INT8 (Quantized, Fusion Disabled)

| Batch Size | p50 Latency (ms) | p90 Latency (ms) | p95 Latency (ms) | Mean Latency (ms) | Throughput (FPS) | Latency per Frame (ms) | Label |
| ---: | ---: | ---: | ---: | ---: | ---: | ---: | :---: |
| 1 | 963.66 | 1059.19 | 1071.14 | 980.16 | 16.3 | 61.26 | `[EMULATION - EDGE CAPPED]` |
| 2 | 1840.68 | 1990.95 | 2009.73 | 1885.78 | 17.0 | 58.93 | `[EMULATION - EDGE CAPPED]` |
| 4 | 3542.85 | 3737.99 | 3762.38 | 3611.88 | 17.7 | 56.44 | `[EMULATION - EDGE CAPPED]` |
| 8 | 7220.68 | 7778.42 | 7848.14 | 7423.61 | 17.2 | 58.00 | `[EMULATION - EDGE CAPPED]` |
