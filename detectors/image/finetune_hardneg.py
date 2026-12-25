#!/usr/bin/env python3
"""
Hard-Negative Fine-Tuning Pipeline for Community Forensics ViT-Small (384x384).

Features:
  - Strictly disjoint, symmetric JPEG/resize/blur/noise training augmentations
    (runtime guard asserts zero overlap with `eval/robustness/perturbations.py`
    and Task 4 eval variants `{75, 50, 0.5}`).
  - Differential AdamW learning rate (backbone vs classification head) +
    linear warmup & cosine decay + label smoothing + gradient clipping.
  - Native FP16 AMP on CUDA (clean FP32 fallback on CPU).
  - Anti-forgetting epoch selection by composite validation score:
      `0.40 * val_aug_recall_at_1pct_fpr + 0.30 * val_aug_auc + 0.30 * val_clean_auc`.
  - Exports loader-compatible `.safetensors` weights (CPU float32 contiguous),
    `training_log.csv`, and `training_config.json` with SHA-256 provenance.
"""

from __future__ import annotations

import argparse
import csv
import hashlib
import io
import json
import logging
import math
import random
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

import numpy as np
import timm
import torch
import torch.nn as nn
import torchvision.transforms as T
from PIL import Image, ImageFilter
from safetensors.torch import load_file, save_file
from torch.utils.data import DataLoader, Dataset

REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)
logger = logging.getLogger("finetune_image_hardneg")

MODEL_NAME = "vit_small_patch16_384"
INPUT_SIZE = (384, 384)
IMAGENET_MEAN = [0.485, 0.456, 0.406]
IMAGENET_STD = [0.229, 0.224, 0.225]
BASE_WEIGHTS_SHA256 = "b89f36275f3bf5e2b040eee36597a8f19db051bff9a473a9cf7b2466284fb387"

# Strictly blocked evaluation perturbation levels (robustness harness + Task 4 eval variants)
BLOCKED_EVAL_JPEG: frozenset[int] = frozenset({25, 40, 50, 60, 75, 90})
BLOCKED_EVAL_RESIZE: frozenset[float] = frozenset({0.25, 0.4, 0.5, 0.75})
BLOCKED_EVAL_BLUR: frozenset[float] = frozenset({0.8, 1.6, 2.4})
BLOCKED_EVAL_NOISE: frozenset[float] = frozenset({4.0, 8.0, 14.0})

# Disjoint training-time augmentation levels (applied symmetrically to reals & fakes)
DEFAULT_TRAIN_JPEG: Tuple[int, ...] = (30, 45, 65, 82)
DEFAULT_TRAIN_RESIZE: Tuple[float, ...] = (0.35, 0.60, 0.85)
DEFAULT_TRAIN_BLUR: Tuple[float, ...] = (0.5, 1.2, 2.0)
DEFAULT_TRAIN_NOISE: Tuple[float, ...] = (2.5, 6.0, 11.0)


def compute_sha256(path: Path, chunk_size: int = 1 << 20) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        while chunk := fh.read(chunk_size):
            h.update(chunk)
    return h.hexdigest().lower()


def _seed_everything(seed: int) -> None:
    random.seed(seed)
    np.random.seed(seed)
    torch.manual_seed(seed)
    if torch.cuda.is_available():
        torch.cuda.manual_seed_all(seed)


def _float_overlaps(values: Sequence[float], blocked: Sequence[float], tol: float = 1e-6) -> List[float]:
    return [float(v) for v in values if any(abs(float(v) - float(b)) < tol for b in blocked)]


def assert_disjoint_train_augmentations(
    jpeg_qualities: Sequence[int] = DEFAULT_TRAIN_JPEG,
    resize_scales: Sequence[float] = DEFAULT_TRAIN_RESIZE,
    blur_sigmas: Sequence[float] = DEFAULT_TRAIN_BLUR,
    noise_sigmas: Sequence[float] = DEFAULT_TRAIN_NOISE,
) -> None:
    """Fail closed if any training augmentation level overlaps evaluation variants."""
    blocked_jpeg = set(BLOCKED_EVAL_JPEG)
    blocked_resize = set(BLOCKED_EVAL_RESIZE)
    blocked_blur = set(BLOCKED_EVAL_BLUR)
    blocked_noise = set(BLOCKED_EVAL_NOISE)

    try:
        from eval.robustness.perturbations import IMAGE_PERTURBATIONS

        blocked_jpeg.update(int(x) for x in IMAGE_PERTURBATIONS.get("jpeg", (None, ()))[1])
        blocked_resize.update(float(x) for x in IMAGE_PERTURBATIONS.get("resize", (None, ()))[1])
        blocked_blur.update(float(x) for x in IMAGE_PERTURBATIONS.get("blur", (None, ()))[1])
        blocked_noise.update(float(x) for x in IMAGE_PERTURBATIONS.get("noise", (None, ()))[1])
    except Exception:
        pass

    bad_jpeg = sorted(int(q) for q in jpeg_qualities if int(q) in blocked_jpeg)
    if bad_jpeg:
        raise ValueError(
            f"Training JPEG qualities {bad_jpeg} overlap blocked eval levels {sorted(blocked_jpeg)}"
        )
    bad_resize = _float_overlaps(resize_scales, sorted(blocked_resize))
    if bad_resize:
        raise ValueError(
            f"Training resize scales {bad_resize} overlap blocked eval levels {sorted(blocked_resize)}"
        )
    bad_blur = _float_overlaps(blur_sigmas, sorted(blocked_blur))
    if bad_blur:
        raise ValueError(
            f"Training blur sigmas {bad_blur} overlap blocked eval levels {sorted(blocked_blur)}"
        )
    bad_noise = _float_overlaps(noise_sigmas, sorted(blocked_noise))
    if bad_noise:
        raise ValueError(
            f"Training noise sigmas {bad_noise} overlap blocked eval levels {sorted(blocked_noise)}"
        )


def _apply_jpeg(img: Image.Image, quality: int) -> Image.Image:
    buf = io.BytesIO()
    img.convert("RGB").save(buf, format="JPEG", quality=int(quality))
    buf.seek(0)
    with Image.open(buf) as out:
        return out.convert("RGB")


def _apply_resize_roundtrip(img: Image.Image, scale: float) -> Image.Image:
    w, h = img.size
    sw = max(32, int(round(w * float(scale))))
    sh = max(32, int(round(h * float(scale))))
    small = img.resize((sw, sh), resample=Image.Resampling.BICUBIC)
    return small.resize((w, h), resample=Image.Resampling.BICUBIC)


def _apply_blur(img: Image.Image, sigma: float) -> Image.Image:
    return img.filter(ImageFilter.GaussianBlur(radius=float(sigma)))


def _apply_noise(img: Image.Image, sigma: float, rng: random.Random) -> Image.Image:
    np_rng = np.random.default_rng(rng.randrange(0, 2**31 - 1))
    arr = np.asarray(img.convert("RGB"), dtype=np.float32)
    arr = arr + np_rng.normal(0.0, float(sigma), arr.shape)
    return Image.fromarray(np.clip(arr, 0, 255).astype(np.uint8), mode="RGB")


def build_eval_tensor_transform() -> T.Compose:
    """Exact preprocessing parity with `detectors/image/app.py::TRANSFORM`."""
    return T.Compose([
        T.Resize(INPUT_SIZE),
        T.ToTensor(),
        T.Normalize(mean=IMAGENET_MEAN, std=IMAGENET_STD),
    ])


class DisjointWebAugment:
    """Symmetric, eval-disjoint web/JPEG/resize/blur/noise training augmentation."""

    def __init__(
        self,
        jpeg_qualities: Sequence[int] = DEFAULT_TRAIN_JPEG,
        resize_scales: Sequence[float] = DEFAULT_TRAIN_RESIZE,
        blur_sigmas: Sequence[float] = DEFAULT_TRAIN_BLUR,
        noise_sigmas: Sequence[float] = DEFAULT_TRAIN_NOISE,
        p_resize: float = 0.50,
        p_jpeg: float = 0.70,
        p_double_jpeg: float = 0.20,
        p_blur: float = 0.15,
        p_noise: float = 0.15,
        p_hflip: float = 0.50,
        seed: Optional[int] = None,
    ) -> None:
        assert_disjoint_train_augmentations(jpeg_qualities, resize_scales, blur_sigmas, noise_sigmas)
        self.jpeg_qualities = tuple(int(q) for q in jpeg_qualities)
        self.resize_scales = tuple(float(s) for s in resize_scales)
        self.blur_sigmas = tuple(float(b) for b in blur_sigmas)
        self.noise_sigmas = tuple(float(n) for n in noise_sigmas)
        self.p_resize = float(p_resize)
        self.p_jpeg = float(p_jpeg)
        self.p_double_jpeg = float(p_double_jpeg)
        self.p_blur = float(p_blur)
        self.p_noise = float(p_noise)
        self.p_hflip = float(p_hflip)
        self._rng = random.Random(seed) if seed is not None else random.Random()
        self._base = build_eval_tensor_transform()

    def __call__(self, img: Image.Image) -> torch.Tensor:
        out = img.convert("RGB")
        if self.resize_scales and self._rng.random() < self.p_resize:
            out = _apply_resize_roundtrip(out, self._rng.choice(self.resize_scales))
        if self.blur_sigmas and self._rng.random() < self.p_blur:
            out = _apply_blur(out, self._rng.choice(self.blur_sigmas))
        if self.noise_sigmas and self._rng.random() < self.p_noise:
            out = _apply_noise(out, self._rng.choice(self.noise_sigmas), self._rng)
        if self.jpeg_qualities and self._rng.random() < self.p_jpeg:
            q1 = self._rng.choice(self.jpeg_qualities)
            out = _apply_jpeg(out, q1)
            if self._rng.random() < self.p_double_jpeg:
                q2 = self._rng.choice(self.jpeg_qualities)
                out = _apply_jpeg(out, q2)
        if self._rng.random() < self.p_hflip:
            out = out.transpose(Image.Transpose.FLIP_LEFT_RIGHT)
        return self._base(out)


class DeterministicValAugment:
    """Deterministic disjoint web degradation for consistent epoch-by-epoch val tracking."""

    def __init__(self, jpeg_quality: int = 45, resize_scale: float = 0.60) -> None:
        assert_disjoint_train_augmentations([jpeg_quality], [resize_scale], (), ())
        self.jpeg_quality = int(jpeg_quality)
        self.resize_scale = float(resize_scale)
        self._base = build_eval_tensor_transform()

    def __call__(self, img: Image.Image) -> torch.Tensor:
        out = img.convert("RGB")
        out = _apply_resize_roundtrip(out, self.resize_scale)
        out = _apply_jpeg(out, self.jpeg_quality)
        return self._base(out)


def _resolve_image_path(row: Dict[str, str], csv_path: Path, repo_root: Path) -> Path:
    for key in ("path", "sample_path"):
        val = str(row.get(key) or "").strip()
        if not val:
            continue
        p = Path(val)
        if p.is_absolute() and p.is_file():
            return p
        for base in (repo_root, csv_path.parent):
            cand = base / p
            if cand.is_file():
                return cand
    raise FileNotFoundError(f"Could not resolve image file for row={row.get('sample_id')} in {csv_path}")


class CSVImageDataset(Dataset):
    """Loads labeled images from `train_labels.csv` / `val_labels.csv`."""

    def __init__(self, csv_path: Path, transform: Any = None, repo_root: Path = REPO_ROOT) -> None:
        self.csv_path = Path(csv_path)
        if not self.csv_path.is_file():
            raise FileNotFoundError(f"Image manifest CSV not found: {self.csv_path}")
        self.transform = transform
        self.samples: List[Tuple[Path, float]] = []

        with open(self.csv_path, "r", encoding="utf-8-sig", newline="") as fh:
            for row in csv.DictReader(fh):
                raw_lab = str(row.get("label") or row.get("true_label") or "").strip().lower()
                if raw_lab in {"0", "real", "authentic"}:
                    lab = 0.0
                elif raw_lab in {"1", "fake", "synthetic"}:
                    lab = 1.0
                else:
                    raise ValueError(f"Invalid label {raw_lab!r} in {self.csv_path}")
                img_path = _resolve_image_path(row, self.csv_path, repo_root)
                self.samples.append((img_path, lab))

        if not self.samples:
            raise ValueError(f"Manifest CSV is empty: {self.csv_path}")
        labels = {int(lab) for _, lab in self.samples}
        if labels != {0, 1}:
            raise ValueError(f"Manifest CSV {self.csv_path} must contain both classes 0 and 1; found {labels}")

    def __len__(self) -> int:
        return len(self.samples)

    def __getitem__(self, idx: int) -> Tuple[torch.Tensor, torch.Tensor]:
        img_path, lab = self.samples[idx]
        with Image.open(img_path) as im:
            rgb = im.convert("RGB")
        tensor = self.transform(rgb) if self.transform is not None else build_eval_tensor_transform()(rgb)
        return tensor, torch.tensor([lab], dtype=torch.float32)


def _roc_curve_and_auc(y: np.ndarray, p: np.ndarray) -> Tuple[np.ndarray, np.ndarray, np.ndarray, float]:
    """Compute exact tie-aware ROC curve and trapezoidal AUC in pure NumPy."""
    desc_idx = np.argsort(p, kind="mergesort")[::-1]
    p_sorted = p[desc_idx]
    y_sorted = y[desc_idx]
    distinct_idx = np.where(np.diff(p_sorted))[0]
    thr_idxs = np.r_[distinct_idx, y_sorted.size - 1]
    tps = np.cumsum(y_sorted == 1)[thr_idxs].astype(np.float64)
    fps = (1 + thr_idxs - tps).astype(np.float64)
    thresholds = p_sorted[thr_idxs]
    tps = np.r_[0.0, tps]
    fps = np.r_[0.0, fps]
    thresholds = np.r_[np.inf, thresholds]
    tpr = tps / tps[-1]
    fpr = fps / fps[-1]
    auc = float(np.sum(np.diff(fpr) * (tpr[:-1] + tpr[1:]) * 0.5))
    return fpr, tpr, thresholds, auc


def compute_binary_metrics(y_true: Sequence[int], probs: Sequence[float]) -> Dict[str, float]:
    """Compute ROC-AUC, Recall @ 1% FPR, Recall/FPR @ 0.5, and balanced accuracy."""
    y = np.asarray(y_true, dtype=np.int64)
    p = np.asarray(probs, dtype=np.float64)
    if len(y) == 0 or len(set(y.tolist())) < 2:
        raise ValueError("Need at least one sample of each class to compute binary metrics.")

    fpr_arr, tpr_arr, thr_arr, auc = _roc_curve_and_auc(y, p)
    valid_idx = np.where(fpr_arr <= 0.01)[0]
    best_i = int(valid_idx[-1]) if len(valid_idx) > 0 else 0
    rec_1pct = float(tpr_arr[best_i])
    thr_1pct = float(thr_arr[best_i]) if np.isfinite(thr_arr[best_i]) else 1.0

    preds_05 = (p >= 0.5).astype(np.int64)
    reals = y == 0
    fakes = y == 1
    fpr_05 = float((preds_05[reals] == 1).mean())
    rec_05 = float((preds_05[fakes] == 1).mean())
    tnr_05 = 1.0 - fpr_05
    bacc_05 = 0.5 * (rec_05 + tnr_05)

    return {
        "roc_auc": round(auc, 6),
        "recall_at_1pct_fpr": round(rec_1pct, 6),
        "threshold_1pct_fpr": round(thr_1pct, 6),
        "fpr_at_05": round(fpr_05, 6),
        "recall_at_05": round(rec_05, 6),
        "balanced_acc_05": round(bacc_05, 6),
    }


def _evaluate_loader(
    model: nn.Module,
    loader: DataLoader,
    device: torch.device,
) -> Dict[str, float]:
    model.eval()
    y_true: List[int] = []
    probs: List[float] = []
    use_amp = device.type == "cuda"
    with torch.no_grad():
        for images, targets in loader:
            images = images.to(device, non_blocking=use_amp)
            with torch.amp.autocast("cuda", dtype=torch.float16, enabled=use_amp):
                logits = model(images)
            batch_probs = torch.sigmoid(logits.float()).squeeze(-1).cpu().numpy()
            if batch_probs.ndim == 0:
                batch_probs = np.asarray([float(batch_probs)])
            probs.extend(float(x) for x in batch_probs)
            y_true.extend(int(x) for x in targets.squeeze(-1).cpu().numpy().reshape(-1))
    return compute_binary_metrics(y_true, probs)


def _save_safetensors_cpu(model: nn.Module, output_path: Path) -> str:
    output_path.parent.mkdir(parents=True, exist_ok=True)
    clean_sd = {k: v.detach().cpu().float().contiguous() for k, v in model.state_dict().items()}
    save_file(clean_sd, str(output_path))
    return compute_sha256(output_path)


def _build_cosine_warmup_scheduler(
    optimizer: torch.optim.Optimizer,
    total_steps: int,
    warmup_steps: int,
) -> torch.optim.lr_scheduler.LambdaLR:
    total_steps = max(1, int(total_steps))
    warmup_steps = max(0, min(int(warmup_steps), total_steps - 1))

    def _lr_lambda(step: int) -> float:
        if warmup_steps > 0 and step < warmup_steps:
            return float(step + 1) / float(warmup_steps)
        progress = float(step - warmup_steps) / float(max(1, total_steps - warmup_steps))
        progress = min(1.0, max(0.0, progress))
        return 0.5 * (1.0 + math.cos(math.pi * progress))

    return torch.optim.lr_scheduler.LambdaLR(optimizer, _lr_lambda)


def _apply_freeze_blocks(model: nn.Module, freeze_blocks: int) -> None:
    if freeze_blocks <= 0:
        return
    if hasattr(model, "patch_embed"):
        for p in model.patch_embed.parameters():
            p.requires_grad = False
    if hasattr(model, "pos_drop"):
        for p in model.pos_drop.parameters():
            p.requires_grad = False
    if hasattr(model, "cls_token") and isinstance(model.cls_token, nn.Parameter):
        model.cls_token.requires_grad = False
    if hasattr(model, "pos_embed") and isinstance(model.pos_embed, nn.Parameter):
        model.pos_embed.requires_grad = False
    if hasattr(model, "blocks"):
        for blk in list(model.blocks)[:freeze_blocks]:
            for p in blk.parameters():
                p.requires_grad = False


def train_hardneg(
    train_csv: Path,
    val_csv: Path,
    weights_path: Path,
    output_path: Path,
    log_csv: Optional[Path] = None,
    config_json: Optional[Path] = None,
    expected_weights_sha256: Optional[str] = None,
    allow_unverified_weights: bool = False,
    epochs: int = 8,
    batch_size: int = 16,
    lr: float = 1.5e-5,
    head_lr_mult: float = 5.0,
    weight_decay: float = 0.01,
    warmup_epochs: float = 1.0,
    label_smoothing: float = 0.05,
    grad_clip: float = 1.0,
    freeze_blocks: int = 0,
    patience: int = 3,
    num_workers: int = 2,
    seed: int = 42,
    jpeg_qualities: Sequence[int] = DEFAULT_TRAIN_JPEG,
    resize_scales: Sequence[float] = DEFAULT_TRAIN_RESIZE,
    blur_sigmas: Sequence[float] = DEFAULT_TRAIN_BLUR,
    noise_sigmas: Sequence[float] = DEFAULT_TRAIN_NOISE,
    repo_root: Path = REPO_ROOT,
) -> Dict[str, Any]:
    """Train ViT-Small on hard-negative web/JPEG images with anti-forgetting selection."""
    assert_disjoint_train_augmentations(jpeg_qualities, resize_scales, blur_sigmas, noise_sigmas)
    _seed_everything(seed)

    weights_path = Path(weights_path)
    output_path = Path(output_path)
    if not weights_path.is_file():
        raise FileNotFoundError(f"Base weights not found: {weights_path}")

    base_sha = compute_sha256(weights_path)
    if not allow_unverified_weights and expected_weights_sha256:
        if base_sha != expected_weights_sha256.strip().lower():
            raise RuntimeError(
                f"Base weights SHA-256 mismatch for {weights_path}: "
                f"expected {expected_weights_sha256}, got {base_sha}"
            )

    device = torch.device("cuda" if torch.cuda.is_available() else "cpu")
    use_amp = device.type == "cuda"
    logger.info(f"Fine-tuning {MODEL_NAME} on device={device} (amp={use_amp}, seed={seed})")

    train_tf = DisjointWebAugment(
        jpeg_qualities=jpeg_qualities,
        resize_scales=resize_scales,
        blur_sigmas=blur_sigmas,
        noise_sigmas=noise_sigmas,
        seed=seed,
    )
    val_clean_tf = build_eval_tensor_transform()
    val_aug_tf = DeterministicValAugment(jpeg_quality=int(jpeg_qualities[1] if len(jpeg_qualities) > 1 else jpeg_qualities[0]),
                                         resize_scale=float(resize_scales[1] if len(resize_scales) > 1 else resize_scales[0]))

    train_ds = CSVImageDataset(train_csv, transform=train_tf, repo_root=repo_root)
    val_clean_ds = CSVImageDataset(val_csv, transform=val_clean_tf, repo_root=repo_root)
    val_aug_ds = CSVImageDataset(val_csv, transform=val_aug_tf, repo_root=repo_root)

    train_loader = DataLoader(
        train_ds,
        batch_size=batch_size,
        shuffle=True,
        num_workers=num_workers,
        pin_memory=use_amp,
    )
    val_clean_loader = DataLoader(
        val_clean_ds,
        batch_size=batch_size,
        shuffle=False,
        num_workers=num_workers,
        pin_memory=use_amp,
    )
    val_aug_loader = DataLoader(
        val_aug_ds,
        batch_size=batch_size,
        shuffle=False,
        num_workers=num_workers,
        pin_memory=use_amp,
    )

    model = timm.create_model(MODEL_NAME, pretrained=False, num_classes=1)
    raw_sd = load_file(str(weights_path), device="cpu")
    clean_sd = {k.replace("vit.", ""): v for k, v in raw_sd.items()}
    model.load_state_dict(clean_sd, strict=False)
    _apply_freeze_blocks(model, freeze_blocks)
    model = model.to(device)

    backbone_params: List[nn.Parameter] = []
    head_params: List[nn.Parameter] = []
    for name, param in model.named_parameters():
        if not param.requires_grad:
            continue
        if name.startswith("head"):
            head_params.append(param)
        else:
            backbone_params.append(param)

    param_groups = []
    if backbone_params:
        param_groups.append({"params": backbone_params, "lr": float(lr)})
    if head_params:
        param_groups.append({"params": head_params, "lr": float(lr) * float(head_lr_mult)})

    optimizer = torch.optim.AdamW(param_groups, weight_decay=float(weight_decay))
    total_steps = max(1, epochs * len(train_loader))
    warmup_steps = int(round(warmup_epochs * len(train_loader)))
    scheduler = _build_cosine_warmup_scheduler(optimizer, total_steps, warmup_steps)
    criterion = nn.BCEWithLogitsLoss()
    scaler = torch.amp.GradScaler("cuda", enabled=use_amp)

    history: List[Dict[str, Any]] = []
    best_composite = -1.0
    best_record: Optional[Dict[str, Any]] = None
    best_sha = ""
    stale_epochs = 0

    for epoch in range(1, epochs + 1):
        model.train()
        running_loss = 0.0
        for images, targets in train_loader:
            images = images.to(device, non_blocking=use_amp)
            targets = targets.to(device, non_blocking=use_amp)
            if label_smoothing > 0.0:
                targets_smooth = targets * (1.0 - float(label_smoothing)) + 0.5 * float(label_smoothing)
            else:
                targets_smooth = targets

            optimizer.zero_grad(set_to_none=True)
            with torch.amp.autocast("cuda", dtype=torch.float16, enabled=use_amp):
                logits = model(images)
                loss = criterion(logits, targets_smooth)

            scaler.scale(loss).backward()
            scaler.unscale_(optimizer)
            torch.nn.utils.clip_grad_norm_(model.parameters(), float(grad_clip))
            scaler.step(optimizer)
            scaler.update()
            scheduler.step()
            running_loss += float(loss.item())

        avg_loss = running_loss / max(1, len(train_loader))
        clean_m = _evaluate_loader(model, val_clean_loader, device)
        aug_m = _evaluate_loader(model, val_aug_loader, device)
        composite = (
            0.40 * aug_m["recall_at_1pct_fpr"]
            + 0.30 * aug_m["roc_auc"]
            + 0.30 * clean_m["roc_auc"]
        )

        row = {
            "epoch": epoch,
            "train_loss": round(avg_loss, 6),
            "val_clean_auc": clean_m["roc_auc"],
            "val_clean_fpr_05": clean_m["fpr_at_05"],
            "val_clean_rec_1pct_fpr": clean_m["recall_at_1pct_fpr"],
            "val_aug_auc": aug_m["roc_auc"],
            "val_aug_fpr_05": aug_m["fpr_at_05"],
            "val_aug_rec_1pct_fpr": aug_m["recall_at_1pct_fpr"],
            "composite_score": round(composite, 6),
            "lr_backbone": round(optimizer.param_groups[0]["lr"], 10),
        }
        history.append(row)
        logger.info(
            f"Epoch {epoch}/{epochs} | loss={avg_loss:.4f} | "
            f"clean_auc={clean_m['roc_auc']:.4f} | aug_auc={aug_m['roc_auc']:.4f} | "
            f"aug_rec@1%FPR={aug_m['recall_at_1pct_fpr']:.4f} | composite={composite:.4f}"
        )

        if composite > best_composite:
            best_composite = composite
            best_record = dict(row)
            best_sha = _save_safetensors_cpu(model, output_path)
            stale_epochs = 0
        else:
            stale_epochs += 1
            if patience > 0 and stale_epochs >= patience:
                logger.info(f"Early stopping at epoch {epoch} (patience={patience}).")
                break

    if best_record is None or not output_path.is_file():
        best_sha = _save_safetensors_cpu(model, output_path)
        best_record = history[-1] if history else {}

    out_dir = output_path.parent
    log_path = Path(log_csv) if log_csv is not None else (out_dir / "training_log.csv")
    cfg_path = Path(config_json) if config_json is not None else (out_dir / "training_config.json")

    log_path.parent.mkdir(parents=True, exist_ok=True)
    if history:
        with open(log_path, "w", encoding="utf-8", newline="") as fh:
            writer = csv.DictWriter(fh, fieldnames=list(history[0].keys()))
            writer.writeheader()
            writer.writerows(history)

    summary = {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "model_name": MODEL_NAME,
        "input_size": list(INPUT_SIZE),
        "device": str(device),
        "amp_fp16": use_amp,
        "base_weights_path": str(weights_path),
        "base_weights_sha256": base_sha,
        "output_weights_path": str(output_path),
        "output_weights_sha256": best_sha,
        "output_weights_size_bytes": int(output_path.stat().st_size),
        "train_csv": str(train_csv),
        "val_csv": str(val_csv),
        "train_samples": len(train_ds),
        "val_samples": len(val_clean_ds),
        "hyperparameters": {
            "epochs": epochs,
            "batch_size": batch_size,
            "lr": lr,
            "head_lr_mult": head_lr_mult,
            "weight_decay": weight_decay,
            "warmup_epochs": warmup_epochs,
            "label_smoothing": label_smoothing,
            "grad_clip": grad_clip,
            "freeze_blocks": freeze_blocks,
            "patience": patience,
            "seed": seed,
        },
        "disjoint_augmentations": {
            "jpeg_qualities": [int(q) for q in jpeg_qualities],
            "resize_scales": [float(s) for s in resize_scales],
            "blur_sigmas": [float(b) for b in blur_sigmas],
            "noise_sigmas": [float(n) for n in noise_sigmas],
            "blocked_eval_jpeg": sorted(BLOCKED_EVAL_JPEG),
            "blocked_eval_resize": sorted(BLOCKED_EVAL_RESIZE),
            "blocked_eval_blur": sorted(BLOCKED_EVAL_BLUR),
            "blocked_eval_noise": sorted(BLOCKED_EVAL_NOISE),
            "symmetric_real_and_fake": True,
        },
        "best_epoch": best_record,
        "log_csv": str(log_path),
    }
    cfg_path.parent.mkdir(parents=True, exist_ok=True)
    cfg_path.write_text(json.dumps(summary, indent=2) + "\n", encoding="utf-8")
    return summary


def _parse_int_list(raw: str) -> List[int]:
    return [int(x.strip()) for x in raw.split(",") if x.strip()]


def _parse_float_list(raw: str) -> List[float]:
    return [float(x.strip()) for x in raw.split(",") if x.strip()]


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        description="Fine-tune Community Forensics ViT-Small on web/JPEG hard negatives (eval-disjoint)."
    )
    parser.add_argument("--train-csv", type=Path, required=True)
    parser.add_argument("--val-csv", type=Path, required=True)
    parser.add_argument(
        "--weights-path",
        type=Path,
        default=REPO_ROOT / "detectors" / "image" / "weights" / "model.safetensors",
    )
    parser.add_argument("--expected-weights-sha256", type=str, default=BASE_WEIGHTS_SHA256)
    parser.add_argument("--allow-unverified-weights", action="store_true")
    parser.add_argument(
        "--output-path",
        type=Path,
        default=REPO_ROOT / "detectors" / "image" / "weights" / "commfor_vit_s_hardneg_v1.1.safetensors",
    )
    parser.add_argument("--log-csv", type=Path, default=None)
    parser.add_argument("--config-json", type=Path, default=None)
    parser.add_argument("--epochs", type=int, default=8)
    parser.add_argument("--batch-size", type=int, default=16)
    parser.add_argument("--lr", type=float, default=1.5e-5)
    parser.add_argument("--head-lr-mult", type=float, default=5.0)
    parser.add_argument("--weight-decay", type=float, default=0.01)
    parser.add_argument("--warmup-epochs", type=float, default=1.0)
    parser.add_argument("--label-smoothing", type=float, default=0.05)
    parser.add_argument("--grad-clip", type=float, default=1.0)
    parser.add_argument("--freeze-blocks", type=int, default=0)
    parser.add_argument("--patience", type=int, default=3)
    parser.add_argument("--num-workers", type=int, default=2)
    parser.add_argument("--seed", type=int, default=42)
    parser.add_argument("--jpeg-qualities", type=str, default=",".join(str(x) for x in DEFAULT_TRAIN_JPEG))
    parser.add_argument("--resize-scales", type=str, default=",".join(str(x) for x in DEFAULT_TRAIN_RESIZE))
    parser.add_argument("--blur-sigmas", type=str, default=",".join(str(x) for x in DEFAULT_TRAIN_BLUR))
    parser.add_argument("--noise-sigmas", type=str, default=",".join(str(x) for x in DEFAULT_TRAIN_NOISE))
    args = parser.parse_args(argv)

    summary = train_hardneg(
        train_csv=args.train_csv,
        val_csv=args.val_csv,
        weights_path=args.weights_path,
        output_path=args.output_path,
        log_csv=args.log_csv,
        config_json=args.config_json,
        expected_weights_sha256=args.expected_weights_sha256,
        allow_unverified_weights=args.allow_unverified_weights,
        epochs=args.epochs,
        batch_size=args.batch_size,
        lr=args.lr,
        head_lr_mult=args.head_lr_mult,
        weight_decay=args.weight_decay,
        warmup_epochs=args.warmup_epochs,
        label_smoothing=args.label_smoothing,
        grad_clip=args.grad_clip,
        freeze_blocks=args.freeze_blocks,
        patience=args.patience,
        num_workers=args.num_workers,
        seed=args.seed,
        jpeg_qualities=_parse_int_list(args.jpeg_qualities),
        resize_scales=_parse_float_list(args.resize_scales),
        blur_sigmas=_parse_float_list(args.blur_sigmas),
        noise_sigmas=_parse_float_list(args.noise_sigmas),
        repo_root=REPO_ROOT,
    )
    print(json.dumps(summary, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
