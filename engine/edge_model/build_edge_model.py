from __future__ import annotations

import hashlib
import logging
import os
from pathlib import Path
from typing import Optional

import torch
import torch.nn as nn

try:
    from torchvision.models.video import Swin3D_T_Weights, swin3d_t
    HAS_TORCHVISION = True
except Exception as exc:
    swin3d_t = None
    Swin3D_T_Weights = None
    HAS_TORCHVISION = False
    logging.getLogger(__name__).warning(
        "torchvision.models.video could not be loaded (%s). Using pure PyTorch 3D fallback.", exc
    )

logger = logging.getLogger(__name__)

SURVEILLANCE_CLASSES = ["original", "deletion", "insertion", "duplication"]
DEFAULT_WEIGHTS_PATH = Path(__file__).parent / "checkpoints" / "swin3d_surveillance" / "best.pt"


def _verify_weights_sha256(weights_path: Path, expected_sha256: str) -> None:
    digest = hashlib.sha256()
    with weights_path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    actual = digest.hexdigest().lower()
    if actual != expected_sha256.lower():
        raise RuntimeError(
            f"Edge checkpoint SHA-256 mismatch for {weights_path}: "
            f"expected {expected_sha256}, got {actual}"
        )


def get_video_swin_tiny_model(
    checkpoint_path: Optional[str | Path] = None,
    num_classes: int = 4,
    device: Optional[str] = None,
    pretrained_backbone: bool = False,
) -> nn.Module:
    """Builds Video Swin-Tiny (`swin3d_t`) for full-scene surveillance tampering detection.

    Input shape:  (B, 3, 16, 160, 160)
    Output shape: (B, num_classes) -> [original, deletion, insertion, duplication]
    """
    target_device = device or ("cuda" if torch.cuda.is_available() else "cpu")

    if HAS_TORCHVISION and swin3d_t is not None:
        weights = Swin3D_T_Weights.KINETICS400_V1 if pretrained_backbone else None
        model = swin3d_t(weights=weights)
        in_features = model.head.in_features
        model.head = nn.Sequential(
            nn.Dropout(p=0.3),
            nn.Linear(in_features, num_classes),
        )
    else:
        class FallbackVideo3DClassifier(nn.Module):
            def __init__(self, n_cls: int):
                super().__init__()
                self.features = nn.Sequential(
                    nn.Conv3d(3, 16, kernel_size=3, stride=2, padding=1),
                    nn.BatchNorm3d(16),
                    nn.GELU(),
                    nn.AdaptiveAvgPool3d((1, 1, 1)),
                )
                self.head = nn.Sequential(nn.Flatten(), nn.Linear(16, n_cls))

            def forward(self, x: torch.Tensor) -> torch.Tensor:
                return self.head(self.features(x))

        model = FallbackVideo3DClassifier(num_classes)

    weights_file = Path(checkpoint_path or DEFAULT_WEIGHTS_PATH)
    if weights_file.exists():
        expected_sha256 = os.getenv("EDGE_MODEL_SHA256", "").strip().lower()
        if expected_sha256:
            _verify_weights_sha256(weights_file, expected_sha256)
        logger.info("Loading Video Swin-Tiny surveillance checkpoint from %s", weights_file)
        raw = torch.load(weights_file, map_location=target_device, weights_only=True)
        state = raw["model_state_dict"] if isinstance(raw, dict) and "model_state_dict" in raw else raw
        try:
            model.load_state_dict(state, strict=True)
        except Exception as exc:
            logger.warning("Strict load failed (%s); falling back to strict=False.", exc)
            model.load_state_dict(state, strict=False)
    else:
        logger.warning(
            "Checkpoint not found at %s. Using initialized Video Swin-Tiny weights.", weights_file
        )

    model.to(target_device)
    model.eval()
    return model


# Default alias for engine callers
get_edge_model = get_video_swin_tiny_model
