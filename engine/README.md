# AEGIS Engine — Full-Scene Video Swin-Tiny Surveillance Model & Optimization

The `engine` package provides the live surveillance tampering detection capability and ONNX / INT8 optimization pipeline for AEGIS, powered by **Video Swin-Tiny (`swin3d_t`)**.

## Modules

- `edge_model/build_edge_model.py` — Video Swin-Tiny (`swin3d_t`) full-scene surveillance tampering classifier initialization and weight management (4 classes: `original`, `deletion`, `insertion`, `duplication`).
- `edge_model/train_surveillance_swin3d.py` — Leak-free GPU FP16 fine-tuning script with mid-epoch `Ctrl+C` resumable checkpointing.
- `edge_model/eval_surveillance_swin3d.py` — Sliding-window Video Swin-Tiny + Motion-Residual duplication evaluation harness.
- `edge_model/export_onnx.py` — PyTorch to ONNX export + dynamic INT8 quantization for `swin3d_t`.
- `edge_model/sliding_window.py` — Real-time 16-frame rolling-window detector for live surveillance streams.
- `benchmark/run_benchmark.py` — Latency & accuracy benchmark comparing PyTorch vs ONNX FP32 vs ONNX INT8.

## Usage

```bash
# Export and Quantize Video Swin-Tiny Surveillance Model
python -m engine.edge_model.export_onnx

# Run Latency & Accuracy Benchmark
python -m engine.benchmark.run_benchmark
```
