"""Pixel-parity tests ensuring training/eval, live inference, edge pipeline, and Grad-CAM produce identical tensors."""

from __future__ import annotations

import sys
from pathlib import Path

import cv2
import numpy as np
import torch

REPO_ROOT = Path(__file__).resolve().parents[3]
VC_DIR = Path(__file__).resolve().parents[1]
for p in (str(REPO_ROOT), str(VC_DIR)):
    if p not in sys.path:
        sys.path.insert(0, p)

from preprocess import VideoPreprocessor
from shared.video_preprocessing import DEFAULT_MARGIN, preprocess_face_frame


class _StubDetector:
    """Deterministic MTCNN stub returning a fixed bounding box."""

    def __init__(self, box):
        self._box = np.array([box], dtype=np.float32)

    def detect(self, frame):
        return self._box, np.array([0.99], dtype=np.float32)


def test_pixel_parity_training_eval_vs_live_inference(tmp_path):
    """Identical frame fed through DF40 eval path and VideoPreprocessor must yield pixel-identical tensors."""
    rng = np.random.default_rng(123)
    frame_rgb = rng.integers(0, 256, size=(480, 640, 3), dtype=np.uint8)
    box = (180.0, 90.0, 340.0, 250.0)

    vp = VideoPreprocessor(target_size=(224, 224))
    vp.mtcnn = _StubDetector(box)
    live_crop_rgb = vp.crop_face(frame_rgb)
    live_tensor = vp.normalize_frame(live_crop_rgb)

    crop_path = tmp_path / "df40_crop.png"
    cv2.imwrite(str(crop_path), cv2.cvtColor(live_crop_rgb, cv2.COLOR_RGB2BGR))
    loaded_bgr = cv2.imread(str(crop_path), cv2.IMREAD_COLOR)
    eval_tensor = preprocess_face_frame(
        loaded_bgr,
        input_format="BGR",
        already_cropped=True,
        return_tensor=True,
    )

    assert live_tensor.shape == (3, 224, 224)
    assert torch.equal(live_tensor, eval_tensor)


def test_pixel_parity_live_pipeline_vs_gradcam_input():
    """LiveSurveillancePipeline (BGR + face_box) and Grad-CAM/API (RGB + detector) must match bit-for-bit."""
    rng = np.random.default_rng(456)
    frame_rgb = rng.integers(0, 256, size=(360, 480, 3), dtype=np.uint8)
    frame_bgr = cv2.cvtColor(frame_rgb, cv2.COLOR_RGB2BGR)
    box = (120, 60, 260, 200)

    edge_arr = preprocess_face_frame(
        frame_bgr,
        input_format="BGR",
        face_box=box,
        margin=DEFAULT_MARGIN,
        return_tensor=False,
    )
    api_tensor = preprocess_face_frame(
        frame_rgb,
        input_format="RGB",
        detector=_StubDetector(box),
        margin=DEFAULT_MARGIN,
        return_tensor=True,
    )

    assert np.array_equal(edge_arr, api_tensor.numpy())