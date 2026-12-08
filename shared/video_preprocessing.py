"""Canonical 1.3x face-crop preprocessing shared across training, eval, live inference, and Grad-CAM."""

from __future__ import annotations

import logging
from typing import Optional, Tuple, Union

import cv2
import numpy as np

try:
    import torch
    HAS_TORCH = True
except ImportError:
    torch = None  # type: ignore[assignment]
    HAS_TORCH = False

try:
    from facenet_pytorch import MTCNN
    HAS_MTCNN = True
except ImportError:
    MTCNN = None  # type: ignore[assignment]
    HAS_MTCNN = False

logger = logging.getLogger(__name__)

# Canonical constants (must match DF40 training in finetune_efficientnet_df40.py)
DEFAULT_MARGIN: float = 1.3
RESIZE_STAGE_SIZE: Tuple[int, int] = (256, 256)
FINAL_CROP_SIZE: Tuple[int, int] = (224, 224)
INTERPOLATION_MODE: int = cv2.INTER_AREA
IMAGENET_MEAN: Tuple[float, float, float] = (0.485, 0.456, 0.406)
IMAGENET_STD: Tuple[float, float, float] = (0.229, 0.224, 0.225)

_MEAN_ARR = np.array(IMAGENET_MEAN, dtype=np.float32).reshape(1, 1, 3)
_STD_ARR = np.array(IMAGENET_STD, dtype=np.float32).reshape(1, 1, 3)


def create_face_detector(device: Optional[str] = None):
    """Creates a canonical MTCNN face detector if facenet-pytorch is installed."""
    if not HAS_MTCNN:
        return None
    resolved_device = device or ("cuda" if (HAS_TORCH and torch.cuda.is_available()) else "cpu")
    try:
        return MTCNN(keep_all=False, select_largest=True, device=resolved_device)
    except Exception as exc:
        logger.warning("Failed to initialize MTCNN detector: %s", exc)
        return None


def expand_box_with_margin(
    box: Tuple[float, float, float, float],
    frame_shape: Tuple[int, int],
    margin: float = DEFAULT_MARGIN,
    make_square: bool = True,
) -> Tuple[int, int, int, int]:
    """Expands (x1, y1, x2, y2) around its center by `margin` (default 1.3x), clamped to frame bounds."""
    h, w = frame_shape[:2]
    x1, y1, x2, y2 = [float(v) for v in box]
    bw = max(1.0, x2 - x1)
    bh = max(1.0, y2 - y1)
    cx = (x1 + x2) / 2.0
    cy = (y1 + y2) / 2.0

    if make_square:
        side = max(bw, bh) * margin
        half_w = half_h = side / 2.0
    else:
        half_w = (bw * margin) / 2.0
        half_h = (bh * margin) / 2.0

    nx1 = max(0, int(round(cx - half_w)))
    ny1 = max(0, int(round(cy - half_h)))
    nx2 = min(w, int(round(cx + half_w)))
    ny2 = min(h, int(round(cy + half_h)))

    if nx2 <= nx1 or ny2 <= ny1:
        return 0, 0, w, h
    return nx1, ny1, nx2, ny2


def crop_center_square(frame: np.ndarray) -> np.ndarray:
    """Fallback center-square crop when no face box is available."""
    h, w = frame.shape[:2]
    crop_dim = min(h, w)
    start_x = (w - crop_dim) // 2
    start_y = (h - crop_dim) // 2
    return frame[start_y : start_y + crop_dim, start_x : start_x + crop_dim]


def detect_face_crop_with_box(
    frame: np.ndarray,
    detector=None,
    face_box: Optional[Tuple[float, float, float, float]] = None,
    margin: float = DEFAULT_MARGIN,
) -> Tuple[np.ndarray, Tuple[int, int, int, int]]:
    """Crops face using `face_box` or `detector` (MTCNN) with `margin` (1.3x), returning (crop_rgb, (x1, y1, x2, y2))."""
    h, w = frame.shape[:2]
    if face_box is not None:
        x1, y1, x2, y2 = expand_box_with_margin(face_box, (h, w), margin=margin)
        return frame[y1:y2, x1:x2], (x1, y1, x2, y2)

    if detector is not None:
        try:
            boxes, _ = detector.detect(frame)
            if boxes is not None and len(boxes) > 0:
                x1, y1, x2, y2 = expand_box_with_margin(
                    tuple(boxes[0]), (h, w), margin=margin
                )
                return frame[y1:y2, x1:x2], (x1, y1, x2, y2)
        except Exception as exc:
            logger.debug("Face detector failed (%s); falling back to center square.", exc)

    crop_dim = min(h, w)
    start_x = (w - crop_dim) // 2
    start_y = (h - crop_dim) // 2
    bbox = (start_x, start_y, start_x + crop_dim, start_y + crop_dim)
    return frame[bbox[1] : bbox[3], bbox[0] : bbox[2]], bbox


def detect_and_crop_face(
    frame: np.ndarray,
    detector=None,
    face_box: Optional[Tuple[float, float, float, float]] = None,
    margin: float = DEFAULT_MARGIN,
) -> np.ndarray:
    """Crops face using explicit `face_box` or `detector` (MTCNN) with `margin` (1.3x), else center square."""
    crop, _ = detect_face_crop_with_box(
        frame, detector=detector, face_box=face_box, margin=margin
    )
    return crop


def resize_and_normalize_crop(
    crop_rgb: np.ndarray,
    resize_size: Tuple[int, int] = RESIZE_STAGE_SIZE,
    target_size: Tuple[int, int] = FINAL_CROP_SIZE,
    interpolation: int = INTERPOLATION_MODE,
    return_tensor: bool = True,
) -> Union["torch.Tensor", np.ndarray]:
    """Resizes RGB crop to 256x256 (INTER_AREA), center-crops to 224x224, and ImageNet-normalizes."""
    if crop_rgb.shape[:2] != (resize_size[1], resize_size[0]):
        resized = cv2.resize(crop_rgb, resize_size, interpolation=interpolation)
    else:
        resized = crop_rgb

    th, tw = target_size[1], target_size[0]
    rh, rw = resized.shape[:2]
    top = max(0, (rh - th) // 2)
    left = max(0, (rw - tw) // 2)
    cropped = resized[top : top + th, left : left + tw]

    rgb_f = cropped.astype(np.float32) / 255.0
    normed = (rgb_f - _MEAN_ARR) / _STD_ARR
    chw = np.ascontiguousarray(normed.transpose(2, 0, 1), dtype=np.float32)

    if return_tensor and HAS_TORCH:
        return torch.from_numpy(chw)
    return chw


def preprocess_face_frame(
    frame: np.ndarray,
    *,
    input_format: str = "RGB",
    detector=None,
    face_box: Optional[Tuple[float, float, float, float]] = None,
    margin: float = DEFAULT_MARGIN,
    already_cropped: bool = False,
    return_tensor: bool = True,
) -> Union["torch.Tensor", np.ndarray]:
    """Single shared preprocessing entrypoint for training-eval, live inference, and Grad-CAM."""
    if input_format.upper() == "BGR":
        frame_rgb = cv2.cvtColor(frame, cv2.COLOR_BGR2RGB)
    elif input_format.upper() == "RGB":
        frame_rgb = frame
    else:
        raise ValueError(f"Unsupported input_format: {input_format!r}")

    if already_cropped:
        crop_rgb = frame_rgb
    else:
        crop_rgb = detect_and_crop_face(
            frame_rgb, detector=detector, face_box=face_box, margin=margin
        )

    return resize_and_normalize_crop(crop_rgb, return_tensor=return_tensor)