from __future__ import annotations
import logging
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple, Union

import cv2
import numpy as np

try:
    import torch
    HAS_TORCH = True
except Exception:
    torch = None
    HAS_TORCH = False

_REPO_ROOT = Path(__file__).resolve().parent.parent.parent
for _candidate in (str(_REPO_ROOT), "/"):
    if (Path(_candidate) / "shared" / "video_preprocessing.py").is_file() and _candidate not in sys.path:
        sys.path.insert(0, _candidate)
        break

from shared.video_preprocessing import (
    DEFAULT_MARGIN,
    create_face_detector,
    crop_center_square,
    detect_and_crop_face,
    detect_face_crop_with_box,
    preprocess_face_frame,
    resize_and_normalize_crop,
)

logger = logging.getLogger(__name__)


class VideoPreprocessor:
    """Preprocesses video files for EfficientNet / FaceForensics++ frame classification."""

    def __init__(
        self,
        target_size: tuple[int, int] = (224, 224),
        device: Optional[str] = None,
        margin: float = DEFAULT_MARGIN,
    ):
        self.target_size = target_size
        self.margin = margin
        if HAS_TORCH:
            self.device = device or ("cuda" if torch.cuda.is_available() else "cpu")
        else:
            self.device = "cpu"

        self.mtcnn = create_face_detector(device=self.device)

    def extract_frames_with_metadata(
        self, video_path: Union[str, Path], sample_n: int = 10
    ) -> List[Tuple[int, float, np.ndarray]]:
        """Extracts frames with (orig_frame_index, timestamp_sec, rgb_frame) tuples."""
        video_path_str = str(video_path)
        cap = cv2.VideoCapture(video_path_str)

        if not cap.isOpened():
            raise ValueError(f"Could not open video file: {video_path_str}")

        fps = float(cap.get(cv2.CAP_PROP_FPS) or 0.0)
        if fps <= 0.0:
            fps = 30.0

        frames: List[Tuple[int, float, np.ndarray]] = []
        frame_idx = 0

        try:
            while cap.isOpened():
                ret, frame = cap.read()
                if not ret:
                    break

                if frame_idx % sample_n == 0:
                    rgb_frame = cv2.cvtColor(frame, cv2.COLOR_BGR2RGB)
                    ts_sec = round(frame_idx / fps, 3)
                    frames.append((frame_idx, ts_sec, rgb_frame))

                frame_idx += 1
        finally:
            cap.release()

        logger.info(
            f"Extracted {len(frames)} frames from video (sampled every {sample_n} frames, total frames: {frame_idx})."
        )
        return frames

    def extract_frames(self, video_path: Union[str, Path], sample_n: int = 10) -> List[np.ndarray]:
        """Extracts frames from video input file, sampling every N-th frame."""
        return [frame for _, _, frame in self.extract_frames_with_metadata(video_path, sample_n=sample_n)]

    def crop_face(self, frame: np.ndarray) -> np.ndarray:
        """Crops face from frame with 1.3x margin using MTCNN if available, else center square.

        Args:
            frame: RGB numpy image array of shape (H, W, 3).

        Returns:
            Cropped RGB image array.
        """
        return detect_and_crop_face(frame, detector=self.mtcnn, margin=self.margin)

    def _crop_center_square(self, frame: np.ndarray) -> np.ndarray:
        """Fallback center square crop."""
        return crop_center_square(frame)

    def normalize_frame(self, crop_img: np.ndarray) -> Union[torch.Tensor, np.ndarray]:
        """Resizes frame to 256x256 (INTER_AREA), center-crops to target size, and applies ImageNet normalization.

        Args:
            crop_img: RGB image numpy array.

        Returns:
            Normalized PyTorch tensor or NumPy array of shape (3, 224, 224).
        """
        return resize_and_normalize_crop(
            crop_img,
            target_size=self.target_size,
            return_tensor=HAS_TORCH,
        )

    def preprocess_video_with_metadata(
        self, video_path: Union[str, Path], sample_n: int = 10
    ) -> List[Dict[str, Any]]:
        """Runs preprocessing and retains original frames, true frame indices, timestamps, and 1.3x crop boxes."""
        sampled = self.extract_frames_with_metadata(video_path, sample_n=sample_n)
        items: List[Dict[str, Any]] = []

        for sample_idx, (orig_idx, ts_sec, frame_rgb) in enumerate(sampled):
            crop_rgb, crop_bbox = detect_face_crop_with_box(
                frame_rgb, detector=self.mtcnn, margin=self.margin
            )
            tensor = resize_and_normalize_crop(
                crop_rgb, target_size=self.target_size, return_tensor=HAS_TORCH
            )
            items.append(
                {
                    "frame_index": sample_idx,
                    "orig_frame_index": orig_idx,
                    "timestamp_sec": ts_sec,
                    "orig_frame_rgb": frame_rgb,
                    "crop_bbox": crop_bbox,
                    "tensor": tensor,
                }
            )
        return items

    def preprocess_video(self, video_path: Union[str, Path], sample_n: int = 10) -> List[torch.Tensor]:
        """Runs complete preprocessing pipeline: frame extraction -> face crop -> resize & normalize."""
        return [item["tensor"] for item in self.preprocess_video_with_metadata(video_path, sample_n=sample_n)]
