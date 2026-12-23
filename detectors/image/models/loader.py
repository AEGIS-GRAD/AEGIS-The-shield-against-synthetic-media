"""
Loads Community Forensics ViT-Small model in fp16.
Backbone: ViT-Small / Patch 16 / 384x384 resolution
Weights: detectors/image/weights/model.safetensors
"""

import os
import json
import hashlib
import logging
from pathlib import Path
from typing import Any, Dict, Optional

import torch
import timm
from safetensors.torch import load_file

logger = logging.getLogger(__name__)

MODEL_VERSION = "commfor-model-384-fp16"
COMMFOR_HF_REPO = "OwensLab/commfor-model-384"
COMMFOR_HF_REVISION = "6076002bf0d9dd37537f965ee2f06f826c333b61"
COMMFOR_SAFETENSORS_SHA256 = "b89f36275f3bf5e2b040eee36597a8f19db051bff9a473a9cf7b2466284fb387"
DEFAULT_WEIGHTS_DIR = os.path.join(os.path.dirname(__file__), "..", "weights")


def _verify_sha256(file_path: str, expected_sha256: str) -> None:
    digest = hashlib.sha256()
    with open(file_path, "rb") as handle:
        while True:
            chunk = handle.read(1024 * 1024)
            if not chunk:
                break
            digest.update(chunk)
    actual = digest.hexdigest().lower()
    if actual != expected_sha256.lower():
        raise RuntimeError(
            f"Image model integrity check failed for {file_path}: "
            f"expected {expected_sha256}, got {actual}"
        )


def _find_repo_root() -> Optional[Path]:
    """Locate the repository root when running inside the full AEGIS checkout."""
    try:
        candidate = Path(__file__).resolve().parents[3]
        if (candidate / "model_registry" / "registry.json").is_file():
            return candidate
    except IndexError:
        pass
    return None


def resolve_active_image_artifact(weights_dir: str = DEFAULT_WEIGHTS_DIR) -> Dict[str, Any]:
    """
    Resolve active image detector checkpoint, expected SHA-256, model_version, and calibrator.

    Priority:
      1. Explicit `COMMFOR_CHECKPOINT_PATH` environment override.
      2. Active `"image"` entry in `model_registry/registry.json` (when enabled and present on disk).
      3. Local `weights_dir/model.safetensors` fallback with pinned `COMMFOR_SAFETENSORS_SHA256`.
    """
    env_ckpt = os.getenv("COMMFOR_CHECKPOINT_PATH", "").strip()
    env_sha = os.getenv("COMMFOR_WEIGHTS_SHA256", "").strip().lower()
    env_ver = os.getenv("COMMFOR_MODEL_VERSION", "").strip()
    env_cal = os.getenv("COMMFOR_CALIBRATOR_PATH", "").strip()

    if env_ckpt:
        return {
            "checkpoint_path": env_ckpt,
            "expected_sha256": env_sha or "",
            "model_version": env_ver or MODEL_VERSION,
            "calibrator_path": env_cal or None,
            "registry_entry_id": None,
            "source": "env",
        }

    if os.getenv("AEGIS_USE_MODEL_REGISTRY", "1").strip().lower() not in ("0", "false", "no", "off"):
        repo_root = _find_repo_root()
        if repo_root is not None:
            reg_path = repo_root / "model_registry" / "registry.json"
            try:
                reg_data = json.loads(reg_path.read_text(encoding="utf-8"))
                active_id = (reg_data.get("active") or {}).get("image")
                entry = (reg_data.get("entries") or {}).get(active_id) if active_id else None
                if isinstance(entry, dict):
                    ckpt_info = entry.get("checkpoint") or {}
                    cal_info = entry.get("calibration") or {}
                    raw_ckpt = ckpt_info.get("path", "")
                    ckpt_path = Path(raw_ckpt)
                    if not ckpt_path.is_absolute():
                        ckpt_path = repo_root / ckpt_path
                    if ckpt_path.is_file():
                        raw_cal = cal_info.get("path")
                        cal_resolved: Optional[str] = None
                        if raw_cal:
                            cal_p = Path(raw_cal)
                            cal_resolved = str(cal_p if cal_p.is_absolute() else (repo_root / cal_p))
                        return {
                            "checkpoint_path": str(ckpt_path),
                            "expected_sha256": env_sha or str(ckpt_info.get("sha256", "")).strip().lower(),
                            "model_version": env_ver or str(entry.get("model_version") or MODEL_VERSION),
                            "calibrator_path": env_cal or cal_resolved,
                            "registry_entry_id": str(active_id),
                            "source": "model_registry",
                        }
            except Exception as exc:
                logger.warning(f"Failed to read active image entry from model registry: {exc}")

    return {
        "checkpoint_path": os.path.join(weights_dir, "model.safetensors"),
        "expected_sha256": env_sha or COMMFOR_SAFETENSORS_SHA256,
        "model_version": env_ver or MODEL_VERSION,
        "calibrator_path": env_cal or None,
        "registry_entry_id": None,
        "source": "fallback",
    }


def load_model(
    weights_dir: str = DEFAULT_WEIGHTS_DIR,
    checkpoint_path: Optional[str] = None,
    expected_sha256: Optional[str] = None,
):
    device = torch.device("cuda" if torch.cuda.is_available() else "cpu")
    logger.info(f"Loading Community Forensics model on device: {device}")

    if checkpoint_path is not None:
        resolved_ckpt = checkpoint_path
        resolved_sha = (
            expected_sha256.strip().lower()
            if expected_sha256 is not None
            else os.getenv("COMMFOR_WEIGHTS_SHA256", "").strip().lower()
        )
    else:
        artifact = resolve_active_image_artifact(weights_dir)
        resolved_ckpt = artifact["checkpoint_path"]
        resolved_sha = (
            expected_sha256.strip().lower()
            if expected_sha256 is not None
            else str(artifact.get("expected_sha256") or "").strip().lower()
        )

    if not os.path.exists(resolved_ckpt):
        raise FileNotFoundError(
            f"Weights not found at '{resolved_ckpt}'. "
            "Please download OwensLab/commfor-model-384 into weights/ first."
        )

    if resolved_sha and os.getenv("AEGIS_ALLOW_UNVERIFIED_WEIGHTS", "0") != "1":
        _verify_sha256(resolved_ckpt, resolved_sha)

    # Initialize ViT-Small backbone (num_classes=1 for binary fake logit)
    model = timm.create_model(
        "vit_small_patch16_384",
        pretrained=False,
        num_classes=1
    )

    logger.info(f"Loading weights from: {resolved_ckpt}")
    state_dict = load_file(resolved_ckpt, device=str(device))
    clean_sd = {k.replace("vit.", ""): v for k, v in state_dict.items()}
    model.load_state_dict(clean_sd, strict=False)
    logger.info("Community Forensics weights loaded successfully.")

    # Use fp16 on CUDA for 8 GB GPU VRAM efficiency; float32 on CPU for numerical safety/speed
    if device.type == "cuda":
        model = model.half().to(device).eval()
    else:
        model = model.float().to(device).eval()

    return model, device