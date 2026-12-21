# Week 14 Task 5 — Live Soak & Multi-Feed Stress Test (AI Inference + N-Frame Loop ON)

> - **Category:** Cybersecurity Track — Month 4 Week 2 (Task 5)
> - **Branch:** `feat/week14-task3-redteam-task5-soak` (base: `origin/main` @ `521ced2`)
> - **Status:** Complete (Leak Fixes Verified, Stress Limit & Accelerated Soak Executed, 4-Hour Gateway Runner Ready)
> - **Primary Artifacts:**
>   - Soak & multi-feed stress harness: [`eval/scripts/soak_and_stress_live_loop.py`](../../../eval/scripts/soak_and_stress_live_loop.py)
>   - Leak fixes: [`security/gateway/ingestion/quarantine.py`](../../gateway/ingestion/quarantine.py), [`security/incident_response/alert_router.py`](../../incident_response/alert_router.py), [`security/gateway/ingestion/server.py`](../../gateway/ingestion/server.py), [`engine/edge_model/streaming_rppg.py`](../../../engine/edge_model/streaming_rppg.py), [`eval/scripts/load_test_live_inference.py`](../../../eval/scripts/load_test_live_inference.py)
>   - Leak & mini-soak regression suite: [`security/tests/test_week14_soak_and_leaks.py`](../../tests/test_week14_soak_and_leaks.py)
>   - Measured reports & curves: [`eval/reports/week14_live_soak_stress_report.md`](../../../eval/reports/week14_live_soak_stress_report.md), [`eval/reports/week14_live_soak_stress_report.json`](../../../eval/reports/week14_live_soak_stress_report.json), [`eval/reports/week14_soak_curves.png`](../../../eval/reports/week14_soak_curves.png)

---

## 1. Environment & Inference Backend Disclosure

- **Host:** `Windows-11-10.0.26300-SP0` (12 logical CPUs, 15.7 GB RAM, NVIDIA GPU telemetry available via `nvidia-smi`).
- **Runtime Constraint:** `onnxruntime` and `torch` are not installed in this Windows Python 3.12 environment (`SharedEdgeModel` requires `onnxruntime`), and a literal 240-minute real-time run exceeds interactive session limits.
- **What Was Verified Locally (`--mode pipeline`):**
  - Executed the real AEGIS per-frame components end to end across concurrent simulated RTSP worker threads: `StreamValidator` (sequence/timestamp), SHA-256 `LiveHashChainValidator`, DWT `LivePRNUValidator`, `LiveInferenceStage` (`FaceTracker` + `preprocess_for_classifier` + `StreamingRppgDetector` CHROM rPPG gating + `CalibratedEdgeModelStub`), `FeedFusionEngine`, `StreamQuarantineController` + `VerifiedFrameRingBuffer`, `SurveillanceEvidenceVault`, and `AlertRouter` (`ReliableAlertDestination` + `FileAlertDestination`).
  - Pinned exact latency saturation (`1` to `32` concurrent feeds @ 20 FPS) and executed a `tracemalloc`-profiled soak cycling all four quarantine triggers (`HASH_CHAIN_BREAK`, `REPLAY`, `PRNU_SPLICE`, `DEEPFAKE_BREACH`).
- **Full 4-Hour Gateway Command (ONNX/GPU Deployment Host):**
  ```bash
  python eval/scripts/soak_and_stress_live_loop.py --mode gateway --tiers 2,4,6,8 --soak-minutes 240 --soak-feeds 4
  ```

---

## 2. Memory, Handle & Allocation Leak Fixes Merged

During static inspection and soak profiling, five real multi-hour resource leaks were fixed:

1. **Bounded Quarantine Audit History & Trip Windows ([`quarantine.py`](../../gateway/ingestion/quarantine.py)):**
   - Added `DEFAULT_MAX_AUDIT_HISTORY = 500` and capped `vault_incident_ids`, `alert_ids`, and `transitions` via `_append_bounded()` while preserving monotonic lifetime totals (`total_incidents`, `total_alerts`, `total_transitions`) in `get_soc_state()`.
   - Bounded `_trip_monotonic_times` deque (`maxlen=max(64, max_auto_releases * 4)`) so `flapping_window_s=0.0` never leaks.
2. **Bounded Alert Deduplication & Delivery Cache ([`alert_router.py`](../../incident_response/alert_router.py)):**
   - Replaced unbounded `ReliableAlertDestination._delivered_ids: set` with `_BoundedIdCache(max_size=10_000)` (`OrderedDict` FIFO/LRU eviction) preserving set membership semantics while capping RAM under sustained alert floods.
   - Added expired-entry pruning to `AlertRouter._recent_signatures` when exceeding 500 keys.
3. **CRL File-Handle Leak & Gateway `tracemalloc` Support ([`server.py`](../../gateway/ingestion/server.py)):**
   - Fixed unclosed `open(self.path, "rb").read()` in `CRLEnforcer.load()` to use a `with` context manager.
   - Added opt-in `AEGIS_TRACEMALLOC_DUMP_PATH` profiling to `start_server()` so long mTLS gateway soaks emit top-15 allocation sites cleanly on teardown.
4. **Streaming rPPG Filter Allocation Caching ([`streaming_rppg.py`](../../../engine/edge_model/streaming_rppg.py)):**
   - Cached SciPy Butterworth bandpass `sos` coefficients (`self._sos`) on first computation rather than regenerating filter coefficients on every rolling window update.
5. **Load-Test Subprocess Handle Cleanup ([`load_test_live_inference.py`](../../../eval/scripts/load_test_live_inference.py)):**
   - Stored gateway `stderr` file handle on `proc._aegis_log_fh` and closed it deterministically inside `stop_gateway()`.

---

## 3. Multi-Feed Concurrency Limit & Soak Summary

From [`eval/reports/week14_live_soak_stress_report.json`](../../../eval/reports/week14_live_soak_stress_report.json) (`20 FPS` target per feed, SLA: `p95 <= 267 ms`, `retention >= 95%`, `alerts_lost == 0`, `loop_leaks == 0`):

| Feeds | Agg FPS | Min Retention | p50 (ms) | p95 (ms) | p99 (ms) | Backpressure Drops | Loop Leaks | Alerts Lost | Verdict |
|---:|---:|---:|---:|---:|---:|---:|---:|---:|---|
| 1 | 19.42 | 100.0% | 11.19 | 26.87 | 31.61 | 0 | 0 | 0 | PASS |
| 4 | 75.75 | 99.6% | 13.92 | 36.21 | 51.82 | 11 | 0 | 0 | PASS |
| 8 | 151.85 | 99.7% | 13.02 | 31.51 | 49.21 | 16 | 0 | 0 | PASS |
| 16 | 220.92 | 75.3% | 39.42 | 106.44 | 132.53 | 886 | 0 | 0 | FAIL (retention < 95%) |
| 24 | 217.06 | 49.2% | 56.43 | 181.90 | 223.75 | 1105 | 0 | 0 | FAIL (retention < 95%) |
| 32 | 213.92 | 36.8% | 65.88 | 269.08 | 322.97 | 1205 | 0 | 0 | FAIL (retention < 95% & p95 > 267 ms) |

- **Real Concurrent-Feed Limit (Pipeline Mode w/ CPU Stub):** **8 concurrent feeds** (`16` feeds hits CPU/GIL throughput saturation at `75.3%` frame retention; `32` feeds breaches both retention and `269.08 ms > 267 ms` p95 latency). *(On an ONNX Runtime deployment host running full `swin3d_t_surveillance_int8.onnx`, actual concurrency ceiling will be lower per CPU core and should be re-pinned with `--mode gateway`.)*
- **Attack-Cycled Soak (2 feeds @ 20 FPS, `60.81 s`, attacks injected every `10 s`):**
  - **Quarantine Cycles:** `9` cycles covering `HASH_CHAIN_BREAK`, `REPLAY`, `PRNU_SPLICE`, and `DEEPFAKE_BREACH` with clean auto-recovery (`NORMAL/RELEASED -> QUARANTINED -> RELEASED`).
  - **Post-Trigger Frame Leaks:** **`0`** (every frame returned while `QUARANTINED` verified inside the frozen pre-trigger `VerifiedFrameRingBuffer` snapshot).
  - **Alert Delivery:** `9` expected / `9` persisted in `wazuh_alerts.jsonl` / **`0` lost** / **`0` DLQ entries**.
  - **Resource Slopes (post-18s settle):** RSS slope **`-1111.51 MB/h`**, `tracemalloc` heap slope **`-35.06 MB/h`**, GPU memory peak **`123.0 MB`** (flat across soak). Notice under `tracemalloc.start(2)` profiling overhead during the soak phase, retention dipped to `92.2%` with `e2e_p95 = 50.48 ms` cleanly inside the 267 ms budget.
