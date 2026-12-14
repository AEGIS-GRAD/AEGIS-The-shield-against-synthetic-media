from pathlib import Path
import numpy as np
import pytest
import torch
import onnxruntime as ort

from engine.edge_model.build_edge_model import DEFAULT_WEIGHTS_PATH, get_video_swin_tiny_model
from engine.edge_model.export_onnx import CLIP_LEN, FRAME_SIZE, FP32_ONNX_PATH, INT8_ONNX_PATH, export_to_onnx, quantize_to_int8


def test_export_and_quantization_files_exist(tmp_path: Path):
    assert INT8_ONNX_PATH.exists(), f"Tracked INT8 ONNX missing at {INT8_ONNX_PATH}"
    assert INT8_ONNX_PATH.stat().st_size > 0

    if FP32_ONNX_PATH.exists():
        assert FP32_ONNX_PATH.stat().st_size > 0
    else:
        exported = export_to_onnx(output_path=tmp_path / "swin3d_t_test_fp32.onnx")
        assert exported.exists()
        assert exported.stat().st_size > 0


def test_onnx_fp32_numerical_consistency(tmp_path: Path):
    model = get_video_swin_tiny_model(device="cpu")
    model.eval()

    if FP32_ONNX_PATH.exists() and DEFAULT_WEIGHTS_PATH.exists():
        fp32_path = FP32_ONNX_PATH
    else:
        # On CI / fresh clones without gitignored best.pt or fp32.onnx, export the exact
        # same initialized model instance so PyTorch and ONNX Runtime share identical weights.
        fp32_path = export_to_onnx(output_path=tmp_path / "swin3d_t_test_fp32.onnx", model=model)

    dummy_tensor = torch.randn(1, 3, CLIP_LEN, FRAME_SIZE, FRAME_SIZE, dtype=torch.float32)
    with torch.no_grad():
        pt_logits = model(dummy_tensor).numpy()

    sess = ort.InferenceSession(str(fp32_path), providers=["CPUExecutionProvider"])
    input_name = sess.get_inputs()[0].name
    ort_logits = sess.run(None, {input_name: dummy_tensor.numpy()})[0]

    np.testing.assert_allclose(pt_logits, ort_logits, rtol=1e-2, atol=1e-3)
