from __future__ import annotations

import logging
from pathlib import Path
from typing import Dict, List, Optional, Union

import cv2
import numpy as np
import torch

try:
    import onnxruntime as ort
    HAS_ORT = True
except ImportError:
    ort = None
    HAS_ORT = False

from engine.edge_model.build_edge_model import SURVEILLANCE_CLASSES, get_video_swin_tiny_model
from engine.edge_model.export_onnx import CLIP_LEN, FRAME_SIZE, FP32_ONNX_PATH, INT8_ONNX_PATH

logger = logging.getLogger(__name__)


class SlidingWindowDetector:
    """Live surveillance rolling-window tampering detector using Video Swin-Tiny (`swin3d_t`).

    Operates on 16-frame full-scene windows (1, 3, 16, 160, 160) to detect temporal
    surveillance tampering (deletion, insertion, duplication) as well as scene-level anomalies.
    Supports PyTorch FP32/FP16, ONNX FP32, and ONNX INT8 backends.
    """

    def __init__(
        self,
        backend: str = "onnx_int8",
        window_size: int = CLIP_LEN,
        stride: int = 8,
        custom_model_path: Optional[Union[str, Path]] = None,
        device: str = "cpu",
    ):
        self.backend = backend.lower()
        self.window_size = window_size
        self.stride = stride
        self.device = device
        self.buffer: List[np.ndarray] = []

        if self.backend == "pytorch":
            self.model = get_video_swin_tiny_model(checkpoint_path=custom_model_path, device=device)
            self.model.eval()
            self.ort_session = None
        elif self.backend in ("onnx_fp32", "onnx_int8"):
            if not HAS_ORT:
                raise RuntimeError("onnxruntime is required for ONNX backends.")
            default_path = INT8_ONNX_PATH if self.backend == "onnx_int8" else FP32_ONNX_PATH
            onnx_path = Path(custom_model_path or default_path)
            if not onnx_path.exists():
                raise FileNotFoundError(
                    f"Video Swin-Tiny ONNX model not found at {onnx_path}. Run engine.edge_model.export_onnx first."
                )
            providers = (
                ["CUDAExecutionProvider", "CPUExecutionProvider"]
                if device == "cuda"
                else ["CPUExecutionProvider"]
            )
            self.ort_session = ort.InferenceSession(str(onnx_path), providers=providers)
            self.input_name = self.ort_session.get_inputs()[0].name
            self.output_name = self.ort_session.get_outputs()[0].name
            self.model = None
        else:
            raise ValueError(f"Unknown backend '{backend}'. Supported: 'pytorch', 'onnx_fp32', 'onnx_int8'.")

        logger.info(
            "Initialized Video Swin-Tiny SlidingWindowDetector (backend=%s, window_size=%d, stride=%d)",
            self.backend,
            window_size,
            stride,
        )

    def _prepare_clip_tensor(self, frames: List[Union[torch.Tensor, np.ndarray]]) -> np.ndarray:
        """Converts a list of frames (3, H, W) into (1, 3, T=16, 160, 160) float32."""
        np_frames: List[np.ndarray] = []
        for f in frames:
            if isinstance(f, torch.Tensor):
                f = f.detach().cpu().numpy()
            if f.ndim == 3:
                # Resize spatial dims to (FRAME_SIZE, FRAME_SIZE) if needed
                if f.shape[0] == 3 and (f.shape[1] != FRAME_SIZE or f.shape[2] != FRAME_SIZE):
                    hwc = np.transpose(f, (1, 2, 0))
                    hwc = cv2.resize(hwc, (FRAME_SIZE, FRAME_SIZE), interpolation=cv2.INTER_AREA)
                    f = np.transpose(hwc, (2, 0, 1))
                np_frames.append(f.astype(np.float32))

        if not np_frames:
            return np.zeros((1, 3, CLIP_LEN, FRAME_SIZE, FRAME_SIZE), dtype=np.float32)

        if len(np_frames) != CLIP_LEN:
            idxs = np.linspace(0, len(np_frames) - 1, num=CLIP_LEN).round().astype(int)
            np_frames = [np_frames[i] for i in idxs]

        # Stack (T, 3, H, W) -> transpose to (1, 3, T, H, W)
        thwc = np.stack(np_frames, axis=0)
        cthw = np.transpose(thwc, (1, 0, 2, 3))
        return np.expand_dims(cthw, axis=0).astype(np.float32)

    def _predict_clip_probs(self, clip_bcthw: np.ndarray) -> np.ndarray:
        """Runs Video Swin-Tiny on (B, 3, 16, 160, 160) -> (B, 4) class probabilities."""
        if self.backend == "pytorch":
            tensor_input = torch.from_numpy(clip_bcthw).to(self.device)
            with torch.no_grad():
                logits = self.model(tensor_input)
                probs = torch.softmax(logits, dim=1).cpu().numpy()
            return probs
        outputs = self.ort_session.run([self.output_name], {self.input_name: clip_bcthw})[0]
        exp_logits = np.exp(outputs - np.max(outputs, axis=1, keepdims=True))
        return exp_logits / np.sum(exp_logits, axis=1, keepdims=True)

    def predict_window_details(self, frames: List[Union[torch.Tensor, np.ndarray]]) -> Dict[str, Union[float, str, Dict[str, float]]]:
        """Returns tampering probability P(tampered) = 1 - P(original), predicted class, and class probs."""
        if not frames:
            return {"tamper_score": 0.5, "predicted_class": "original", "class_probs": {}}
        clip = self._prepare_clip_tensor(frames)
        probs = self._predict_clip_probs(clip)[0]
        class_probs = {
            SURVEILLANCE_CLASSES[i]: round(float(probs[i]), 4)
            for i in range(min(len(SURVEILLANCE_CLASSES), len(probs)))
        }
        tamper_score = float(max(0.0, min(1.0, 1.0 - float(probs[0]))))
        pred_cls = SURVEILLANCE_CLASSES[int(np.argmax(probs))]
        return {
            "tamper_score": tamper_score,
            "predicted_class": pred_cls,
            "class_probs": class_probs,
        }

    def predict_window(self, frames: List[Union[torch.Tensor, np.ndarray]]) -> float:
        """Emits tampering probability [0.0, 1.0] across a 16-frame rolling window."""
        return float(self.predict_window_details(frames)["tamper_score"])

    def push_frame(self, frame_tensor: Union[torch.Tensor, np.ndarray]) -> Optional[float]:
        """Pushes one preprocessed frame into the rolling buffer and scores every `stride` frames."""
        if isinstance(frame_tensor, torch.Tensor):
            frame_tensor = frame_tensor.detach().cpu().numpy()
        self.buffer.append(frame_tensor)
        if len(self.buffer) >= self.window_size:
            score = self.predict_window(self.buffer[: self.window_size])
            self.buffer = self.buffer[self.stride :]
            return score
        return None
