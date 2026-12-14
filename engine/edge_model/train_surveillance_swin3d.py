#!/usr/bin/env python3
"""
AEGIS Live Surveillance — Video Swin-Tiny (swin3d_t) Fine-Tuning Script
=======================================================================
Fine-tunes torchvision's Kinetics-400 pretrained `swin3d_t` on full-scene
surveillance tampering videos (4 classes: original, deletion, insertion,
duplication), with:
  - Leak-free grouping by base video ID across degraded folders
    (blurring, brightness, compress, noise)
  - Boundary-aware 16-frame temporal window sampling
  - Balanced class sampling + weighted Cross-Entropy for class imbalance
  - RTX 4060 (8 GB VRAM) FP16 mixed precision + gradient accumulation
  - Per-epoch checkpoints (`epoch_XXX.pt`), `best.pt`, periodic mid-epoch
    `latest.pt`, and clean `Ctrl+C` (`SIGINT`) interrupt saving + auto-resume.

Usage:
  # Verify everything works on GPU in ~15s (does NOT run full training):
  D:\Gpu-shit\nasa\Scripts\python.exe engine\edge_model\train_surveillance_swin3d.py --dry-run

  # Run full training (press Ctrl+C anytime; re-run the exact same command to resume):
  D:\Gpu-shit\nasa\Scripts\python.exe engine\edge_model\train_surveillance_swin3d.py
"""

from __future__ import annotations

import argparse
import json
import math
import os
import random
import re
import signal
import sys
import time
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

import cv2
import numpy as np
import torch
import torch.nn as nn
from torch.utils.data import DataLoader, Dataset, Sampler
from torchvision.models.video import Swin3D_T_Weights, swin3d_t

CLASS_NAMES = ["original", "deletion", "insertion", "duplication"]
CLASS_TO_IDX = {name: i for i, name in enumerate(CLASS_NAMES)}
VIDEO_EXTS = {".avi", ".mp4", ".mov", ".mkv", ".mpg", ".mpeg"}

# Base video counts per class in E:\surveillance dataset (from creation code)
# Used to map degraded copies back to their exact source video ID (prevents leakage).
BASE_COUNT_BY_CLASS = {
    "original": 100,
    "deletion": 420,
    "insertion": 287,
    "duplication": 10,
}

IMAGENET_MEAN = np.array([0.485, 0.456, 0.406], dtype=np.float32).reshape(3, 1, 1, 1)
IMAGENET_STD = np.array([0.229, 0.224, 0.225], dtype=np.float32).reshape(3, 1, 1, 1)


def _extract_numeric_id(filename: str) -> Optional[int]:
    m = re.search(r"(\d+)", Path(filename).stem)
    return int(m.group(1)) if m else None


def discover_dataset(dataset_root: Path) -> List[Dict[str, Any]]:
    """Scans E:\\surveillance dataset and assigns leak-free group keys."""
    records: List[Dict[str, Any]] = []
    for cls_name in CLASS_NAMES:
        cls_dir = dataset_root / cls_name
        if not cls_dir.is_dir():
            print(f"[WARN] Missing class directory: {cls_dir}")
            continue
        base_n = BASE_COUNT_BY_CLASS.get(cls_name, 100)
        for root, _, files in os.walk(cls_dir):
            root_path = Path(root)
            rel_dir = root_path.relative_to(cls_dir).as_posix()
            # Skip any Results folders (those only contain SSIM PNG plots)
            if "results" in rel_dir.lower():
                continue
            for fname in sorted(files):
                fpath = root_path / fname
                if fpath.suffix.lower() not in VIDEO_EXTS:
                    continue
                num_id = _extract_numeric_id(fname)
                is_degraded = any(
                    tag in rel_dir.lower()
                    for tag in ("blurring", "brightness", "compress", "noise", "overlapp")
                )
                if num_id is not None:
                    base_id = ((num_id - 1) % base_n) + 1 if is_degraded else num_id
                    group_key = f"{cls_name}_base_{base_id}"
                else:
                    group_key = f"{cls_name}_file_{fpath.stem}"

                records.append(
                    {
                        "path": str(fpath),
                        "label": CLASS_TO_IDX[cls_name],
                        "class_name": cls_name,
                        "subfolder": rel_dir,
                        "group_key": group_key,
                    }
                )
    return records


def discover_inpainting_dataset(inpainting_root: Path, inpainting_idx: int) -> List[Dict[str, Any]]:
    """Scans an optional Option-B inpainting dataset directory.

    Expected layout:
      inpainting_root/
        original/    -> clean matching clips (label 0, 'original')
        inpainting/  -> object-removed / inpainted clips (label inpainting_idx, 'inpainting')
    """
    records: List[Dict[str, Any]] = []
    mapping = [("original", 0), ("inpainting", inpainting_idx)]
    for cls_name, cls_idx in mapping:
        cls_dir = inpainting_root / cls_name
        if not cls_dir.is_dir():
            print(f"[WARN] Missing inpainting subdirectory: {cls_dir}")
            continue
        for root, _, files in os.walk(cls_dir):
            root_path = Path(root)
            rel_dir = root_path.relative_to(cls_dir).as_posix()
            for fname in sorted(files):
                fpath = root_path / fname
                if fpath.suffix.lower() not in VIDEO_EXTS:
                    continue
                records.append(
                    {
                        "path": str(fpath),
                        "label": cls_idx,
                        "class_name": cls_name,
                        "subfolder": f"inpainting_ext/{rel_dir}",
                        "group_key": f"inp_{cls_name}_{fpath.stem}",
                    }
                )
    return records


def build_leak_free_splits(
    records: List[Dict[str, Any]],
    val_ratio: float = 0.15,
    test_ratio: float = 0.15,
    seed: int = 42,
) -> Dict[str, List[Dict[str, Any]]]:
    """Splits records into train/val/test stratified by class & grouped by base video ID."""
    rng = random.Random(seed)
    by_class_groups: Dict[int, Dict[str, List[Dict[str, Any]]]] = defaultdict(lambda: defaultdict(list))
    for rec in records:
        by_class_groups[rec["label"]][rec["group_key"]].append(rec)

    splits: Dict[str, List[Dict[str, Any]]] = {"train": [], "val": [], "test": []}
    for label, group_map in sorted(by_class_groups.items()):
        groups = sorted(group_map.keys())
        rng.shuffle(groups)
        n = len(groups)
        n_test = max(1, int(round(n * test_ratio))) if n >= 3 else 0
        n_val = max(1, int(round(n * val_ratio))) if n >= 2 else 0
        n_train = max(1, n - n_val - n_test)
        # Re-adjust if small class (e.g. duplication has 10 base videos -> 6 train, 2 val, 2 test)
        if n_train + n_val + n_test > n:
            n_test = max(1, n - n_train - n_val)

        train_g = groups[:n_train]
        val_g = groups[n_train : n_train + n_val]
        test_g = groups[n_train + n_val :]

        for g in train_g:
            splits["train"].extend(group_map[g])
        for g in val_g:
            splits["val"].extend(group_map[g])
        for g in test_g:
            splits["test"].extend(group_map[g])

    return splits


def _choose_frame_indices(
    total_frames: int,
    clip_len: int,
    class_name: str,
    is_train: bool,
    rng: random.Random,
) -> List[int]:
    """
    Boundary-aware 16-frame window selection:
      - deletion: centered around N//2 (creation code deletes at round(N/2))
      - insertion: centered around splice boundary (frame 100 or 150 from ins.m)
      - duplication: strided temporal view across the clip to expose repeats
      - original: random window during train, center window during val/test
    """
    if total_frames <= 0:
        return [0] * clip_len
    if total_frames <= clip_len:
        return [min(i, total_frames - 1) for i in range(clip_len)]

    max_start = total_frames - clip_len
    jitter = rng.randint(-6, 6) if is_train else 0

    if class_name == "deletion":
        center = total_frames // 2
        start = max(0, min(max_start, center - clip_len // 2 + jitter))
        return [start + i for i in range(clip_len)]

    if class_name == "insertion":
        # Choose start boundary (~100) or end boundary (~150) of inserted 50-frame segment
        anchor = (100 if rng.random() < 0.5 else 150) if is_train else 100
        anchor = min(anchor, total_frames - 1)
        start = max(0, min(max_start, anchor - clip_len // 2 + jitter))
        return [start + i for i in range(clip_len)]

    if class_name == "duplication":
        # Uniformly strided 16 frames across the video so repeated segments are visible
        if is_train and rng.random() < 0.4:
            start = rng.randint(0, max_start)
            return [start + i for i in range(clip_len)]
        lin = np.linspace(0, total_frames - 1, num=clip_len)
        return [int(round(x)) for x in lin]

    # original
    if is_train:
        start = rng.randint(0, max_start)
    else:
        start = max_start // 2
    return [start + i for i in range(clip_len)]


def read_clip_frames(
    video_path: str,
    clip_len: int,
    frame_size: int,
    class_name: str,
    is_train: bool,
    rng: random.Random,
) -> np.ndarray:
    """Reads `clip_len` RGB frames resized to (frame_size, frame_size) -> shape (T, H, W, 3) uint8."""
    cap = cv2.VideoCapture(video_path)
    if not cap.isOpened():
        return np.zeros((clip_len, frame_size, frame_size, 3), dtype=np.uint8)

    try:
        total = int(cap.get(cv2.CAP_PROP_FRAME_COUNT) or 0)
        if total <= 0:
            # Fallback: read sequentially up to clip_len * 4
            buf = []
            while len(buf) < clip_len * 4:
                ok, fr = cap.read()
                if not ok:
                    break
                buf.append(cv2.cvtColor(cv2.resize(fr, (frame_size, frame_size)), cv2.COLOR_BGR2RGB))
            if not buf:
                return np.zeros((clip_len, frame_size, frame_size, 3), dtype=np.uint8)
            idxs = _choose_frame_indices(len(buf), clip_len, class_name, is_train, rng)
            return np.stack([buf[i] for i in idxs], axis=0)

        idxs = _choose_frame_indices(total, clip_len, class_name, is_train, rng)
        frames: List[np.ndarray] = []
        last_valid: Optional[np.ndarray] = None

        # Optimize sequential reads if indices are contiguous
        is_contiguous = all(idxs[k + 1] == idxs[k] + 1 for k in range(len(idxs) - 1))
        if is_contiguous:
            cap.set(cv2.CAP_PROP_POS_FRAMES, idxs[0])
            for _ in range(clip_len):
                ok, fr = cap.read()
                if ok and fr is not None:
                    rgb = cv2.cvtColor(cv2.resize(fr, (frame_size, frame_size)), cv2.COLOR_BGR2RGB)
                    last_valid = rgb
                    frames.append(rgb)
                else:
                    frames.append(
                        last_valid.copy()
                        if last_valid is not None
                        else np.zeros((frame_size, frame_size, 3), dtype=np.uint8)
                    )
        else:
            for idx in idxs:
                cap.set(cv2.CAP_PROP_POS_FRAMES, idx)
                ok, fr = cap.read()
                if ok and fr is not None:
                    rgb = cv2.cvtColor(cv2.resize(fr, (frame_size, frame_size)), cv2.COLOR_BGR2RGB)
                    last_valid = rgb
                    frames.append(rgb)
                else:
                    frames.append(
                        last_valid.copy()
                        if last_valid is not None
                        else np.zeros((frame_size, frame_size, 3), dtype=np.uint8)
                    )
        return np.stack(frames, axis=0)
    finally:
        cap.release()


class SurveillanceClipDataset(Dataset):
    def __init__(
        self,
        records: List[Dict[str, Any]],
        clip_len: int = 16,
        frame_size: int = 160,
        is_train: bool = True,
        seed: int = 42,
    ):
        self.records = records
        self.clip_len = clip_len
        self.frame_size = frame_size
        self.is_train = is_train
        self.seed = seed

    def __len__(self) -> int:
        return len(self.records)

    def __getitem__(self, idx: int) -> Tuple[torch.Tensor, int]:
        rec = self.records[idx]
        rng = random.Random() if self.is_train else random.Random(self.seed + idx)
        clip = read_clip_frames(
            rec["path"],
            clip_len=self.clip_len,
            frame_size=self.frame_size,
            class_name=rec["class_name"],
            is_train=self.is_train,
            rng=rng,
        )  # (T, H, W, 3) uint8

        # Camera-agnostic spatial augmentations (consistent across all T frames in clip)
        if self.is_train:
            if rng.random() < 0.5:
                clip = clip[:, :, ::-1, :].copy()
            # Mild brightness / contrast jitter
            if rng.random() < 0.5:
                alpha = rng.uniform(0.85, 1.15)
                beta = rng.uniform(-15.0, 15.0)
                clip = np.clip(clip.astype(np.float32) * alpha + beta, 0, 255).astype(np.uint8)

        # Convert to (C, T, H, W) float32 normalized for Kinetics-400 Swin3D
        arr = clip.astype(np.float32) / 255.0
        arr = np.transpose(arr, (3, 0, 1, 2))  # (3, T, H, W)
        arr = (arr - IMAGENET_MEAN) / IMAGENET_STD
        return torch.from_numpy(np.ascontiguousarray(arr)), int(rec["label"])


class ResumableIndexSampler(Sampler[int]):
    """Deterministic sampler that can skip already-processed samples mid-epoch on resume."""

    def __init__(self, indices: Sequence[int], start_offset: int = 0):
        self.indices = list(indices)
        self.start_offset = max(0, min(len(self.indices), int(start_offset)))

    def __iter__(self):
        return iter(self.indices[self.start_offset :])

    def __len__(self) -> int:
        return max(0, len(self.indices) - self.start_offset)


def make_balanced_epoch_indices(
    records: List[Dict[str, Any]],
    epoch: int,
    seed: int,
    max_per_class: Optional[int] = None,
) -> List[int]:
    """
    Creates a class-balanced shuffled index list for one epoch so rare classes
    (e.g. duplication) get equal representation alongside insertion/deletion.
    """
    rng = random.Random(seed + epoch * 1009)
    by_cls: Dict[int, List[int]] = defaultdict(list)
    for i, r in enumerate(records):
        by_cls[r["label"]].append(i)

    target_per_cls = max(len(v) for v in by_cls.values())
    if max_per_class is not None:
        target_per_cls = min(target_per_cls, max_per_class)

    epoch_indices: List[int] = []
    for cls_id, idxs in sorted(by_cls.items()):
        if not idxs:
            continue
        if len(idxs) >= target_per_cls:
            chosen = rng.sample(idxs, target_per_cls)
        else:
            reps = target_per_cls // len(idxs)
            rem = target_per_cls % len(idxs)
            chosen = idxs * reps + rng.sample(idxs, rem)
        epoch_indices.extend(chosen)

    rng.shuffle(epoch_indices)
    return epoch_indices


def build_model(num_classes: int = 4, dropout: float = 0.3) -> nn.Module:
    model = swin3d_t(weights=Swin3D_T_Weights.KINETICS400_V1)
    in_features = model.head.in_features
    model.head = nn.Sequential(
        nn.Dropout(p=dropout),
        nn.Linear(in_features, num_classes),
    )
    return model


def atomic_torch_save(payload: Dict[str, Any], path: Path) -> None:
    """Writes checkpoint atomically via .tmp + os.replace to prevent corruption on Ctrl+C."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = path.with_suffix(path.suffix + ".tmp")
    torch.save(payload, tmp_path)
    os.replace(tmp_path, path)


def compute_metrics(preds: List[int], targets: List[int], num_classes: int = 4) -> Dict[str, Any]:
    total = len(targets)
    acc = sum(int(p == t) for p, t in zip(preds, targets)) / max(1, total)
    per_class_f1: Dict[str, float] = {}
    f1s: List[float] = []
    for c in range(num_classes):
        tp = sum(1 for p, t in zip(preds, targets) if p == c and t == c)
        fp = sum(1 for p, t in zip(preds, targets) if p == c and t != c)
        fn = sum(1 for p, t in zip(preds, targets) if p != c and t == c)
        prec = tp / (tp + fp) if (tp + fp) > 0 else 0.0
        rec = tp / (tp + fn) if (tp + fn) > 0 else 0.0
        f1 = (2 * prec * rec / (prec + rec)) if (prec + rec) > 0 else 0.0
        per_class_f1[CLASS_NAMES[c]] = round(f1, 4)
        f1s.append(f1)
    macro_f1 = sum(f1s) / max(1, len(f1s))
    # Binary tampered metrics (class 0 = original, classes 1..3 = tampered)
    bin_tp = sum(1 for p, t in zip(preds, targets) if p != 0 and t != 0)
    bin_tn = sum(1 for p, t in zip(preds, targets) if p == 0 and t == 0)
    bin_acc = (bin_tp + bin_tn) / max(1, total)
    return {
        "accuracy": round(acc, 4),
        "macro_f1": round(macro_f1, 4),
        "binary_tamper_acc": round(bin_acc, 4),
        "per_class_f1": per_class_f1,
    }


@torch.no_grad()
def evaluate(
    model: nn.Module,
    loader: DataLoader,
    criterion: nn.Module,
    device: torch.device,
    use_amp: bool,
    max_batches: Optional[int] = None,
) -> Tuple[float, Dict[str, Any]]:
    model.eval()
    total_loss = 0.0
    n_samples = 0
    all_preds: List[int] = []
    all_targets: List[int] = []

    for b_idx, (clips, labels) in enumerate(loader):
        if max_batches is not None and b_idx >= max_batches:
            break
        clips = clips.to(device, non_blocking=True)
        labels = labels.to(device, non_blocking=True)
        with torch.amp.autocast("cuda", enabled=use_amp):
            logits = model(clips)
            loss = criterion(logits, labels)
        bs = labels.size(0)
        total_loss += float(loss.item()) * bs
        n_samples += bs
        preds = logits.argmax(dim=1).cpu().tolist()
        all_preds.extend(preds)
        all_targets.extend(labels.cpu().tolist())

    avg_loss = total_loss / max(1, n_samples)
    metrics = compute_metrics(all_preds, all_targets, num_classes=len(CLASS_NAMES))
    return avg_loss, metrics


def parse_args() -> argparse.Namespace:
    p = argparse.ArgumentParser(description="Fine-tune Video Swin-Tiny on surveillance tampering dataset.")
    p.add_argument("--dataset-root", type=Path, default=Path(r"E:\surveillance dataset"))
    p.add_argument(
        "--output-dir",
        type=Path,
        default=Path(__file__).resolve().parent / "checkpoints" / "swin3d_surveillance",
    )
    p.add_argument("--epochs", type=int, default=15)
    p.add_argument("--batch-size", type=int, default=4, help="Micro-batch size (4 uses ~3.8GB VRAM on 8GB RTX 4060)")
    p.add_argument("--grad-accum", type=int, default=4, help="Gradient accumulation steps (effective batch = 16)")
    p.add_argument("--clip-len", type=int, default=16)
    p.add_argument("--frame-size", type=int, default=160)
    p.add_argument("--lr-backbone", type=float, default=3e-5)
    p.add_argument("--lr-head", type=float, default=3e-4)
    p.add_argument("--weight-decay", type=float, default=1e-2)
    p.add_argument("--max-per-class", type=int, default=1200, help="Balanced samples per class per epoch")
    p.add_argument("--num-workers", type=int, default=4)
    p.add_argument("--save-every-steps", type=int, default=50, help="Save mid-epoch resumable latest.pt every N batches")
    p.add_argument("--seed", type=int, default=42)
    p.add_argument("--no-resume", action="store_true", help="Ignore existing latest.pt and start fresh")
    p.add_argument("--resume-from", type=Path, default=None, help="Explicit checkpoint path to resume from")
    p.add_argument(
        "--inpainting-root",
        type=Path,
        default=None,
        help="Optional Option-B folder containing `original/` and `inpainting/` subdirectories (e.g. DAVIS/ProPainter) to train 5-class model.",
    )
    p.add_argument(
        "--init-backbone",
        type=Path,
        default=None,
        help="Optional 4-class checkpoint (e.g. best.pt) to warm-start Swin3D backbone when expanding to 5 classes.",
    )
    p.add_argument(
        "--keep-last-k",
        type=int,
        default=2,
        help="Keep only the most recent K epoch_XXX.pt files to prevent filling disk (default: 2; 0=keep all).",
    )
    p.add_argument(
        "--dry-run",
        action="store_true",
        help="Run a fast 2-batch GPU sanity check + checkpoint save/reload test, then exit.",
    )
    return p.parse_args()


def main() -> None:
    args = parse_args()
    torch.manual_seed(args.seed)
    np.random.seed(args.seed)
    random.seed(args.seed)

    device = torch.device("cuda" if torch.cuda.is_available() else "cpu")
    use_amp = device.type == "cuda"
    print(f"[INFO] Device: {device}" + (f" ({torch.cuda.get_device_name(0)})" if use_amp else " (CPU)"))

    args.output_dir.mkdir(parents=True, exist_ok=True)
    split_manifest_path = args.output_dir / "split_manifest.json"
    latest_ckpt_path = args.output_dir / "latest.pt"
    best_ckpt_path = args.output_dir / "best.pt"

    active_class_names = list(CLASS_NAMES)
    if args.inpainting_root is not None:
        if "inpainting" not in active_class_names:
            active_class_names.append("inpainting")

    # 1. Load or create leak-free split manifest
    if split_manifest_path.exists() and not args.no_resume:
        print(f"[INFO] Loading existing leak-free split manifest: {split_manifest_path}")
        splits = json.loads(split_manifest_path.read_text(encoding="utf-8"))
        present_classes = {r["class_name"] for s in splits.values() for r in s}
        if "inpainting" in present_classes and "inpainting" not in active_class_names:
            active_class_names.append("inpainting")
    else:
        print(f"[INFO] Scanning dataset: {args.dataset_root}")
        records = discover_dataset(args.dataset_root)
        if args.inpainting_root is not None:
            inp_idx = active_class_names.index("inpainting")
            inp_records = discover_inpainting_dataset(args.inpainting_root, inpainting_idx=inp_idx)
            print(f"[INFO] Discovered {len(inp_records)} clips from --inpainting-root ({args.inpainting_root})")
            records.extend(inp_records)
        if not records:
            raise SystemExit(f"[ERROR] No videos found under {args.dataset_root}")
        splits = build_leak_free_splits(records, seed=args.seed)
        split_manifest_path.write_text(json.dumps(splits, indent=2), encoding="utf-8")
        print(f"[INFO] Saved leak-free split manifest to {split_manifest_path}")

    for split_name in ("train", "val", "test"):
        counts = Counter(r["class_name"] for r in splits[split_name])
        print(f"  {split_name:5s}: {len(splits[split_name]):5d} clips -> {dict(counts)}")

    train_ds = SurveillanceClipDataset(
        splits["train"], clip_len=args.clip_len, frame_size=args.frame_size, is_train=True, seed=args.seed
    )
    val_ds = SurveillanceClipDataset(
        splits["val"], clip_len=args.clip_len, frame_size=args.frame_size, is_train=False, seed=args.seed
    )

    val_loader = DataLoader(
        val_ds,
        batch_size=args.batch_size,
        shuffle=False,
        num_workers=0 if args.dry_run else args.num_workers,
        pin_memory=use_amp,
    )

    # 2. Build model, optimizer, scheduler, scaler
    print(f"[INFO] Loading Video Swin-Tiny ({len(active_class_names)} classes: {active_class_names})...")
    model = build_model(num_classes=len(active_class_names)).to(device)
    if args.init_backbone is not None and args.init_backbone.exists():
        print(f"[INFO] Warm-starting Swin3D backbone from {args.init_backbone}")
        init_ckpt = torch.load(args.init_backbone, map_location="cpu", weights_only=True)
        src_state = init_ckpt.get("model_state_dict", init_ckpt) if isinstance(init_ckpt, dict) else init_ckpt
        filtered = {k: v for k, v in src_state.items() if not k.startswith("head.")}
        missing, unexpected = model.load_state_dict(filtered, strict=False)
        print(f"  [WARM-START] Loaded {len(filtered)} backbone tensors (fresh head: {missing}, unexpected: {unexpected})")

    backbone_params = [p for n, p in model.named_parameters() if not n.startswith("head.")]
    head_params = [p for n, p in model.named_parameters() if n.startswith("head.")]
    optimizer = torch.optim.AdamW(
        [
            {"params": backbone_params, "lr": args.lr_backbone},
            {"params": head_params, "lr": args.lr_head},
        ],
        weight_decay=args.weight_decay,
    )
    scheduler = torch.optim.lr_scheduler.CosineAnnealingLR(
        optimizer, T_max=max(1, args.epochs), eta_min=1e-6
    )
    scaler = torch.amp.GradScaler("cuda", enabled=use_amp)
    criterion = nn.CrossEntropyLoss(label_smoothing=0.05)

    # 3. Auto-resume state if checkpoint exists
    start_epoch = 1
    resume_sample_offset = 0
    resumed_epoch_indices: Optional[List[int]] = None
    global_step = 0
    best_val_f1 = -1.0
    history: List[Dict[str, Any]] = []

    ckpt_to_load: Optional[Path] = None
    if args.resume_from is not None:
        ckpt_to_load = args.resume_from
    elif not args.no_resume and latest_ckpt_path.exists():
        ckpt_to_load = latest_ckpt_path

    if ckpt_to_load is not None and ckpt_to_load.exists():
        print(f"[RESUME] Loading checkpoint: {ckpt_to_load}")
        ckpt = torch.load(ckpt_to_load, map_location=device, weights_only=True)
        model.load_state_dict(ckpt["model_state_dict"])
        optimizer.load_state_dict(ckpt["optimizer_state_dict"])
        scheduler.load_state_dict(ckpt["scheduler_state_dict"])
        if use_amp and "scaler_state_dict" in ckpt:
            scaler.load_state_dict(ckpt["scaler_state_dict"])
        global_step = int(ckpt.get("global_step", 0))
        best_val_f1 = float(ckpt.get("best_val_f1", -1.0))
        history = list(ckpt.get("history", []))

        if ckpt.get("epoch_completed", False):
            start_epoch = int(ckpt["epoch"]) + 1
            resume_sample_offset = 0
            resumed_epoch_indices = None
            print(f"[RESUME] Epoch {ckpt['epoch']} was completed. Starting at Epoch {start_epoch}.")
        else:
            start_epoch = int(ckpt["epoch"])
            resume_sample_offset = int(ckpt.get("sample_offset", 0))
            resumed_epoch_indices = ckpt.get("epoch_indices")
            print(
                f"[RESUME] Resuming MID-EPOCH at Epoch {start_epoch}, "
                f"sample_offset={resume_sample_offset}, global_step={global_step}"
            )

    # 4. Graceful Ctrl+C (SIGINT) handler
    interrupted = {"flag": False}

    def _handle_sigint(signum, frame):
        if not interrupted["flag"]:
            print("\n[INTERRUPT] Ctrl+C detected! Finishing current batch and saving resumable checkpoint...")
            interrupted["flag"] = True
        else:
            print("\n[INTERRUPT] Second Ctrl+C — exiting immediately.")
            sys.exit(130)

    signal.signal(signal.SIGINT, _handle_sigint)

    def _make_ckpt_payload(
        epoch: int,
        sample_offset: int,
        epoch_indices: List[int],
        epoch_completed: bool,
        val_metrics: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        return {
            "epoch": epoch,
            "epoch_completed": epoch_completed,
            "sample_offset": sample_offset,
            "epoch_indices": epoch_indices if not epoch_completed else None,
            "global_step": global_step,
            "best_val_f1": best_val_f1,
            "class_names": active_class_names,
            "clip_len": args.clip_len,
            "frame_size": args.frame_size,
            "val_metrics": val_metrics,
            "history": history,
            "model_state_dict": model.state_dict(),
            "optimizer_state_dict": optimizer.state_dict(),
            "scheduler_state_dict": scheduler.state_dict(),
            "scaler_state_dict": scaler.state_dict(),
        }

    # 5. Dry-run verification mode (2 train batches + 1 val batch + save/reload check)
    if args.dry_run:
        print("\n[DRY-RUN] Running 2 GPU training batches + 1 val batch + checkpoint save/reload test...")
        dry_indices = make_balanced_epoch_indices(splits["train"], epoch=1, seed=args.seed, max_per_class=8)
        dry_loader = DataLoader(
            train_ds,
            batch_size=args.batch_size,
            sampler=ResumableIndexSampler(dry_indices, start_offset=0),
            num_workers=0,
            pin_memory=use_amp,
        )
        model.train()
        optimizer.zero_grad(set_to_none=True)
        for b_idx, (clips, labels) in enumerate(dry_loader):
            if b_idx >= 2:
                break
            clips = clips.to(device, non_blocking=True)
            labels = labels.to(device, non_blocking=True)
            with torch.amp.autocast("cuda", enabled=use_amp):
                logits = model(clips)
                loss = criterion(logits, labels)
            scaler.scale(loss).backward()
            scaler.step(optimizer)
            scaler.update()
            optimizer.zero_grad(set_to_none=True)
            print(f"  [DRY-RUN] Train batch {b_idx + 1}/2: shape={tuple(clips.shape)}, loss={loss.item():.4f}")

        val_loss, val_metrics = evaluate(model, val_loader, criterion, device, use_amp, max_batches=1)
        print(f"  [DRY-RUN] Val batch 1/1: loss={val_loss:.4f}, metrics={val_metrics}")

        dry_ckpt = args.output_dir / "_dry_run_test.pt"
        atomic_torch_save(_make_ckpt_payload(1, args.batch_size * 2, dry_indices, False, val_metrics), dry_ckpt)
        reloaded = torch.load(dry_ckpt, map_location="cpu", weights_only=True)
        assert reloaded["epoch"] == 1 and reloaded["sample_offset"] == args.batch_size * 2
        dry_ckpt.unlink(missing_ok=True)
        if use_amp:
            peak_mb = torch.cuda.max_memory_allocated() / (1024 * 1024)
            print(f"  [DRY-RUN] Peak GPU VRAM used: {peak_mb:.1f} MB")
        print("[DRY-RUN] SUCCESS! Script, GPU FP16, dataset loader, and mid-epoch checkpoint resume verified.")
        return

    # 6. Main training loop
    if start_epoch > args.epochs:
        print(f"[INFO] Training already completed up to epoch {args.epochs}. Nothing to do.")
        return

    for epoch in range(start_epoch, args.epochs + 1):
        t0 = time.time()
        if resumed_epoch_indices is not None and epoch == start_epoch:
            epoch_indices = resumed_epoch_indices
            sample_offset = resume_sample_offset
            resumed_epoch_indices = None
            resume_sample_offset = 0
        else:
            epoch_indices = make_balanced_epoch_indices(
                splits["train"], epoch=epoch, seed=args.seed, max_per_class=args.max_per_class
            )
            sample_offset = 0

        total_samples = len(epoch_indices)
        total_batches = math.ceil(total_samples / args.batch_size)
        start_batch = sample_offset // args.batch_size

        sampler = ResumableIndexSampler(epoch_indices, start_offset=sample_offset)
        train_loader = DataLoader(
            train_ds,
            batch_size=args.batch_size,
            sampler=sampler,
            num_workers=args.num_workers,
            pin_memory=use_amp,
            persistent_workers=args.num_workers > 0,
        )

        model.train()
        optimizer.zero_grad(set_to_none=True)
        running_loss = 0.0
        seen_in_epoch = 0

        print(
            f"\n=== Epoch {epoch}/{args.epochs} "
            f"(samples {sample_offset}/{total_samples}, batch {start_batch}/{total_batches}) ==="
        )

        for local_b, (clips, labels) in enumerate(train_loader):
            batch_num = start_batch + local_b + 1
            clips = clips.to(device, non_blocking=True)
            labels = labels.to(device, non_blocking=True)

            with torch.amp.autocast("cuda", enabled=use_amp):
                logits = model(clips)
                loss = criterion(logits, labels) / args.grad_accum

            scaler.scale(loss).backward()

            bs = labels.size(0)
            running_loss += float(loss.item() * args.grad_accum) * bs
            seen_in_epoch += bs
            sample_offset += bs

            if (local_b + 1) % args.grad_accum == 0 or batch_num == total_batches:
                scaler.unscale_(optimizer)
                torch.nn.utils.clip_grad_norm_(model.parameters(), max_norm=1.0)
                scaler.step(optimizer)
                scaler.update()
                optimizer.zero_grad(set_to_none=True)
                global_step += 1

            if batch_num % 20 == 0 or batch_num == total_batches:
                avg_loss = running_loss / max(1, seen_in_epoch)
                elapsed = time.time() - t0
                print(
                    f"  Epoch {epoch} [{batch_num:4d}/{total_batches:4d}] "
                    f"loss={avg_loss:.4f} step={global_step} elapsed={elapsed:.1f}s",
                    flush=True,
                )

            if args.save_every_steps > 0 and batch_num % args.save_every_steps == 0:
                atomic_torch_save(
                    _make_ckpt_payload(epoch, sample_offset, epoch_indices, epoch_completed=False),
                    latest_ckpt_path,
                )
                print(f"  [CKPT] Mid-epoch checkpoint saved -> {latest_ckpt_path.name} (sample {sample_offset}/{total_samples})")

            if interrupted["flag"]:
                atomic_torch_save(
                    _make_ckpt_payload(epoch, sample_offset, epoch_indices, epoch_completed=False),
                    latest_ckpt_path,
                )
                print(
                    f"[SAVED] Interrupted safely at Epoch {epoch}, sample {sample_offset}/{total_samples}. "
                    f"Re-run the same command to resume from this exact spot."
                )
                return

        # End of epoch: step scheduler, evaluate, and save epoch_XXX.pt + latest.pt + best.pt
        scheduler.step()
        train_loss = running_loss / max(1, seen_in_epoch)
        val_loss, val_metrics = evaluate(model, val_loader, criterion, device, use_amp)
        epoch_time = time.time() - t0

        summary = {
            "epoch": epoch,
            "train_loss": round(train_loss, 4),
            "val_loss": round(val_loss, 4),
            **val_metrics,
            "seconds": round(epoch_time, 1),
        }
        history.append(summary)
        print(
            f"[EPOCH {epoch} DONE] train_loss={train_loss:.4f} val_loss={val_loss:.4f} "
            f"val_acc={val_metrics['accuracy']:.4f} val_macro_f1={val_metrics['macro_f1']:.4f} "
            f"binary_tamper_acc={val_metrics['binary_tamper_acc']:.4f} "
            f"per_class_f1={val_metrics['per_class_f1']} ({epoch_time:.1f}s)"
        )

        payload = _make_ckpt_payload(epoch, total_samples, epoch_indices, epoch_completed=True, val_metrics=val_metrics)
        epoch_ckpt_path = args.output_dir / f"epoch_{epoch:03d}.pt"
        atomic_torch_save(payload, epoch_ckpt_path)
        atomic_torch_save(payload, latest_ckpt_path)
        print(f"  [CKPT] Saved {epoch_ckpt_path.name} & updated {latest_ckpt_path.name}")

        if args.keep_last_k > 0:
            old_ckpts = sorted(args.output_dir.glob("epoch_*.pt"))
            for stale in old_ckpts[: max(0, len(old_ckpts) - args.keep_last_k)]:
                try:
                    stale.unlink()
                except OSError:
                    pass

        if val_metrics["macro_f1"] > best_val_f1:
            best_val_f1 = val_metrics["macro_f1"]
            payload["best_val_f1"] = best_val_f1
            atomic_torch_save(payload, best_ckpt_path)
            print(f"  [BEST] New best val_macro_f1={best_val_f1:.4f} -> saved {best_ckpt_path.name}")

        (args.output_dir / "training_history.json").write_text(
            json.dumps(history, indent=2), encoding="utf-8"
        )

    print(f"\n[COMPLETE] Finished {args.epochs} epochs. Best val_macro_f1={best_val_f1:.4f} ({best_ckpt_path})")


if __name__ == "__main__":
    main()
