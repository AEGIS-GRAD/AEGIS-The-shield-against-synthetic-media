from __future__ import annotations

import inspect
import logging
from pathlib import Path
from typing import Optional

import numpy as np
import torch
import onnx
from onnxruntime.quantization import QuantType, quantize_dynamic

from engine.edge_model.build_edge_model import get_video_swin_tiny_model

logger = logging.getLogger(__name__)

MODELS_DIR = Path(__file__).parent
FP32_ONNX_PATH = MODELS_DIR / "swin3d_t_surveillance_fp32.onnx"
INT8_ONNX_PATH = MODELS_DIR / "swin3d_t_surveillance_int8.onnx"

CLIP_LEN = 16
FRAME_SIZE = 160


def export_to_onnx(
    output_path: Path = FP32_ONNX_PATH,
    checkpoint_path: Optional[Path] = None,
    model: Optional[torch.nn.Module] = None,
) -> Path:
    """Exports PyTorch Video Swin-Tiny surveillance model to FP32 ONNX format."""
    if model is None:
        model = get_video_swin_tiny_model(checkpoint_path=checkpoint_path, device="cpu")
    model.eval()
    dummy_input = torch.randn(1, 3, CLIP_LEN, FRAME_SIZE, FRAME_SIZE, dtype=torch.float32)

    output_path.parent.mkdir(parents=True, exist_ok=True)
    logger.info("Exporting Video Swin-Tiny to FP32 ONNX at %s...", output_path)

    export_kwargs = dict(
        export_params=True,
        opset_version=17,
        do_constant_folding=True,
        input_names=["input"],
        output_names=["output"],
        dynamic_axes={"input": {0: "batch_size"}, "output": {0: "batch_size"}},
    )
    if "dynamo" in inspect.signature(torch.onnx.export).parameters:
        export_kwargs["dynamo"] = False

    torch.onnx.export(model, dummy_input, str(output_path), **export_kwargs)

    onnx_model = onnx.load(str(output_path))
    onnx.checker.check_model(onnx_model)
    logger.info("FP32 ONNX Video Swin-Tiny exported and verified at %s", output_path)
    return output_path


def quantize_to_int8(
    input_fp32_path: Path = FP32_ONNX_PATH,
    output_int8_path: Path = INT8_ONNX_PATH,
) -> Path:
    """Quantizes FP32 Video Swin-Tiny ONNX model to INT8 (dynamic quantization for Transformer ops)."""
    if not input_fp32_path.exists():
        export_to_onnx(input_fp32_path)

    logger.info("Quantizing Video Swin-Tiny FP32 ONNX to INT8 at %s...", output_int8_path)
    quantize_dynamic(
        model_input=str(input_fp32_path),
        model_output=str(output_int8_path),
        weight_type=QuantType.QUInt8,
    )
    logger.info("INT8 quantization completed at %s", output_int8_path)
    return output_int8_path


def run_export_pipeline():
    fp32_path = export_to_onnx()
    int8_path = quantize_to_int8(input_fp32_path=fp32_path)
    logger.info("Export pipeline complete!\n  FP32 ONNX: %s\n  INT8 ONNX: %s", fp32_path, int8_path)


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    run_export_pipeline()
