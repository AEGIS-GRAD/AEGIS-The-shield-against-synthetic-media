# Week 10 · Task 6 — Real-Inference Live Load & 60-Min Soak Test (Closes M2-L15)

> **Task Metadata**
> - **Task:** `Week 10 · Task 6` (`M3 · W2 · T6`)
> - **Owner:** Yassine Yasser
> - **Completed:** `2026-11-18`
> - **Commit(s):** `0985c6e PR #98`
> - **Primary Artifacts:** `security/gateway/ingestion/live_inference.py`, `eval/scripts/load_test_live_inference.py`, `eval/reports/live_inference_load_test_report.md`, `eval/reports/live_inference_soak_report.md`

---

## Summary
Replaced Week 7's placeholder AI score with real INT8 Video Swin-Tiny + rPPG live inference inside ingestion, measuring real multi-stream limits and memory leaks.

## Problem & Threat Context
Month 2's 32-feed benchmark returned a stub ai_score=0.10 without executing real neural networks—leaving true end-to-end live capacity unknown (M2-L15).

## What Was Built
- **SharedEdgeModel LiveInferenceStage & Soak Test:** Runs shared ONNX INT8 Video Swin-Tiny (swin3d_t) + StreamingRppgDetector (0.6*spatial + 0.4*rPPG) in ingestion and runs 2/4/8-feed load + 60-min soak tests.
  - *Solves:* Establishes true operational capacity honestly: 2 feeds @ 25 FPS PASS (p95 103.7 ms) vs saturation at >=4 feeds on CPU host.

## How It Works
1. Load single shared onnxruntime session swin3d_t_surveillance_int8.onnx without importing PyTorch.
2. Benchmark 2, 4, and 8 concurrent encrypted feeds @ 25 FPS with full PRNU + hash chains.
3. Run 60-minute continuous soak across 24 reconnect cycles measuring heap growth (+53 MB/h WATCH).

## Engineering Rationale
Tracked compose gap M3-L22 cleanly: default docker-compose ingestion still keeps AEGIS_LIVE_INFERENCE off unless engine weights/modules are copied into the gateway container.

## Key Metrics & Outcomes
| Metric | Measurement |
|---|---|
| `2 feeds @ 25 FPS` | Real CPU live-AI ceiling (PASS) |
| `103.7 ms` | E2E p95 latency at 2 feeds |
| `60 min` | Soak test (24 reconnects, 0 drops) |

## Verification & Evidence

```bash
python eval/scripts/load_test_live_inference.py --tiers 2 4 8 --duration 60
```

**Observed Outcome:** Proved 2 feeds pass <500ms SLA cleanly (p95=103.7 ms) while >=4 feeds saturate CPU (p95=4509.9 ms); 60m soak 0 severed.

### Referenced Code & Config Files
- [`security/gateway/ingestion/live_inference.py`](../../../security/gateway/ingestion/live_inference.py)
- [`eval/scripts/load_test_live_inference.py`](../../../eval/scripts/load_test_live_inference.py)
- [`eval/reports/live_inference_load_test_report.md`](../../../eval/reports/live_inference_load_test_report.md)
- [`eval/reports/live_inference_soak_report.md`](../../../eval/reports/live_inference_soak_report.md)
