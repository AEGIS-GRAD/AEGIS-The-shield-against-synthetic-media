"""
AEGIS Week 2 AI Task 1 — Video Classifier Hard-Negative Fine-Tuning
===================================================================
Fine-tunes the EfficientNet-B0 DF40 video classifier on:
  - Hard-negative `wav2lip` lip-sync deepfakes (train-only identities)
  - Low-light hard-negative clips/frames (mean luminance in [15, 45])
  - Replay of original FaceForensics++ real + DF40/FF++ manipulated methods
    to prevent catastrophic forgetting.

Strict Scientific & Security Guarantees
---------------------------------------
1. Identity-disjoint splits: Protected Month 3 evaluation identities
   (`eval/hardneg/eval_index.py`, 378 FF++ IDs) are NEVER used in training
   or validation; they form the strictly held-out unseen `wav2lip`,
   low-light, FF++, and unseen `uniface` evaluation sets.
2. Disjoint augmentation strengths: Every JPEG, resize, blur, and noise
   strength used during training is programmatically verified to be strictly
   disjoint from `eval/robustness/perturbations.py` (`IMAGE_PERTURBATIONS`).
3. Preprocessing parity: Evaluation uses `shared/video_preprocessing.py`
   (`INTER_AREA` 256->224, ImageNet mean/std).
4. Supply-chain safety: Loads and saves pure `state_dict` checkpoints using
   `weights_only=True` exclusively (never `weights_only=False`).
"""

from __future__ import annotations

import argparse
import collections
import concurrent.futures
import csv
import datetime
import hashlib
import json
import logging
import math
import os
import random
import sys
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Set, Tuple

import cv2
import numpy as np
import torch
import torch.nn as nn
from sklearn.metrics import roc_auc_score, roc_curve
from torch.utils.data import DataLoader, Dataset
import torchvision.models as tv_models

REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from shared.video_preprocessing import (  # noqa: E402
    IMAGENET_MEAN as _SHARED_MEAN,
    IMAGENET_STD as _SHARED_STD,
    preprocess_face_frame,
)
from eval.hardneg.config import load_hardneg_config  # noqa: E402
from eval.hardneg.eval_index import build_protected_eval_index  # noqa: E402
from eval.robustness.perturbations import IMAGE_PERTURBATIONS  # noqa: E402

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
    handlers=[logging.StreamHandler(sys.stdout)],
)
log = logging.getLogger("finetune_hardneg_video")

IMAGENET_MEAN = np.array(_SHARED_MEAN, dtype=np.float32).reshape(1, 1, 3)
IMAGENET_STD = np.array(_SHARED_STD, dtype=np.float32).reshape(1, 1, 3)

# ─────────────────────────────────────────────────────────────────────────────
# Strictly Disjoint Training Augmentation Strengths vs. Robustness Harness
# ─────────────────────────────────────────────────────────────────────────────
# Robustness harness strengths:
#   jpeg: {90, 60, 40, 25}  (plus legacy eval variants {75, 50})
#   resize: {0.75, 0.4, 0.25}  (plus legacy {0.5})
#   blur sigma: {0.8, 1.6, 2.4}
#   noise sigma: {4, 8, 14}
#   crop: {0.9, 0.7, 0.5}

TRAIN_JPEG_QUALITIES: Tuple[int, ...] = (32, 46, 56, 72, 84)
TRAIN_RESIZE_SCALES: Tuple[float, ...] = (0.58, 0.68, 0.84)
TRAIN_BLUR_SIGMAS: Tuple[float, ...] = (0.5, 1.2, 2.0)
TRAIN_NOISE_SIGMAS: Tuple[float, ...] = (2.5, 6.0, 11.0)

# Verify disjointness at import time (fail-closed)
assert set(TRAIN_JPEG_QUALITIES).isdisjoint(set(IMAGE_PERTURBATIONS["jpeg"][1]) | {75, 50})
assert set(TRAIN_RESIZE_SCALES).isdisjoint(set(IMAGE_PERTURBATIONS["resize"][1]) | {0.5})
assert set(TRAIN_BLUR_SIGMAS).isdisjoint(set(IMAGE_PERTURBATIONS["blur"][1]))
assert set(TRAIN_NOISE_SIGMAS).isdisjoint(set(IMAGE_PERTURBATIONS["noise"][1]))

REPLAY_FAKE_METHODS: Tuple[str, ...] = (
    "faceswap",
    "simswap",
    "sadtalker",
    "fsgan",
    "blendface",
    "facevid2vid",
    "inswap",
    "e4s",
)

UNSEEN_GENERALIZATION_METHOD = "uniface"


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        while chunk := f.read(1024 * 1024):
            h.update(chunk)
    return h.hexdigest()


def extract_ffpp_identities(dir_name: str) -> Set[str]:
    """Extract 3-digit FF++ identity tokens (e.g. '001' from '001_870' or '001_bLGTrz1Zolk_50015')."""
    ids: Set[str] = set()
    for part in dir_name.split("_"):
        if len(part) == 3 and part.isdigit():
            ids.add(part)
    return ids


def apply_low_light(img_bgr: np.ndarray, target_luma: float, gamma: float = 1.35, noise_sigma: float = 2.0, seed: int = 0) -> np.ndarray:
    """Deterministic low-light transform targeting mean luminance in [15, 45]."""
    img_f = img_bgr.astype(np.float32) / 255.0
    # Apply shadow gamma crush first, then scale luminance into target_luma
    img_g = np.power(np.clip(img_f, 1e-6, 1.0), gamma) * 255.0
    gray = cv2.cvtColor(img_g.astype(np.uint8), cv2.COLOR_BGR2GRAY)
    cur_luma = max(float(np.mean(gray)), 1.0)
    scale = float(target_luma) / cur_luma
    dark = img_g * min(scale, 1.0)
    if noise_sigma > 0.0:
        rng = np.random.default_rng(seed)
        dark = dark + rng.normal(0.0, noise_sigma, dark.shape).astype(np.float32)
    return np.clip(dark, 0.0, 255.0).astype(np.uint8)


def augment_hardneg_disjoint(img_bgr: np.ndarray, rng: random.Random, force_low_light: bool = False) -> np.ndarray:
    """Applies training augmentations strictly disjoint from eval/robustness/perturbations.py."""
    h, w = img_bgr.shape[:2]

    # 1. Horizontal flip (p=0.5)
    if rng.random() < 0.5:
        img_bgr = cv2.flip(img_bgr, 1)

    # 2. Low-light hard-negative augmentation (p=0.35 or forced)
    if force_low_light or rng.random() < 0.35:
        target_luma = rng.uniform(16.0, 44.0)
        gamma = rng.uniform(1.25, 1.65)
        img_bgr = apply_low_light(
            img_bgr,
            target_luma=target_luma,
            gamma=gamma,
            noise_sigma=2.5,
            seed=rng.randint(0, 2**31 - 1),
        )
    elif rng.random() < 0.5:
        # Mild normal-light contrast/brightness jitter
        alpha = rng.uniform(0.82, 1.18)
        beta = rng.uniform(-18.0, 18.0)
        img_bgr = np.clip(img_bgr.astype(np.float32) * alpha + beta, 0, 255).astype(np.uint8)

    # 3. Disjoint JPEG recompression (p=0.45)
    if rng.random() < 0.45:
        q = rng.choice(TRAIN_JPEG_QUALITIES)
        ok, enc = cv2.imencode(".jpg", img_bgr, [int(cv2.IMWRITE_JPEG_QUALITY), q])
        if ok:
            dec = cv2.imdecode(enc, cv2.IMREAD_COLOR)
            if dec is not None:
                img_bgr = dec

    # 4. Disjoint downscale/upscale (p=0.25)
    if rng.random() < 0.25:
        sc = rng.choice(TRAIN_RESIZE_SCALES)
        dw, dh = max(16, int(w * sc)), max(16, int(h * sc))
        down = cv2.resize(img_bgr, (dw, dh), interpolation=cv2.INTER_AREA)
        img_bgr = cv2.resize(down, (w, h), interpolation=cv2.INTER_LINEAR)

    # 5. Disjoint Gaussian blur (p=0.20)
    if rng.random() < 0.20:
        sigma = rng.choice(TRAIN_BLUR_SIGMAS)
        ksize = int(max(3, 2 * math.ceil(2.0 * sigma) + 1))
        img_bgr = cv2.GaussianBlur(img_bgr, (ksize, ksize), sigmaX=sigma)

    # 6. Disjoint Gaussian noise (p=0.20)
    if rng.random() < 0.20:
        sigma = rng.choice(TRAIN_NOISE_SIGMAS)
        np_rng = np.random.default_rng(rng.randint(0, 2**31 - 1))
        noise = np_rng.normal(0.0, sigma, img_bgr.shape).astype(np.float32)
        img_bgr = np.clip(img_bgr.astype(np.float32) + noise, 0, 255).astype(np.uint8)

    return img_bgr


def sample_frames_from_dir(video_dir: Path, max_frames: int) -> List[Path]:
    frames = sorted(video_dir.glob("*.png"))
    if not frames:
        frames = sorted(video_dir.glob("*.jpg"))
    if len(frames) <= max_frames:
        return frames
    idxs = np.linspace(0, len(frames) - 1, max_frames, dtype=int)
    return [frames[int(i)] for i in idxs]


def build_identity_splits(
    ff_real_root: Path,
    df40_root: Path,
    seed: int = 42,
) -> Dict[str, Any]:
    """
    Partition FF++ identities into three strictly disjoint sets:
      - `test_ids`: Protected Month 3 eval identities (378 IDs from eval_index)
      - `train_ids`: 82% of remaining unprotected identities (~510 IDs)
      - `val_ids`:   18% of remaining unprotected identities (~112 IDs)
    """
    cfg = load_hardneg_config()
    protected_idx = build_protected_eval_index(cfg).video
    protected_ffpp_ids: Set[str] = {
        ident.replace("ffpp_id_", "")
        for ident in protected_idx.identities
        if ident.startswith("ffpp_id_")
    }

    all_ff_dirs = sorted(d.name for d in ff_real_root.iterdir() if d.is_dir() and len(d.name) == 3 and d.name.isdigit())
    test_ids = sorted(i for i in all_ff_dirs if i in protected_ffpp_ids)
    free_ids = sorted(i for i in all_ff_dirs if i not in protected_ffpp_ids)

    rng = random.Random(seed)
    rng.shuffle(free_ids)
    n_val = max(60, int(round(len(free_ids) * 0.18)))
    val_ids = sorted(free_ids[:n_val])
    train_ids = sorted(free_ids[n_val:])

    # Hard assertion: zero identity overlap across all three splits
    s_train, s_val, s_test = set(train_ids), set(val_ids), set(test_ids)
    assert s_train.isdisjoint(s_val), "Leakage between train and val IDs!"
    assert s_train.isdisjoint(s_test), "Leakage between train and protected test IDs!"
    assert s_val.isdisjoint(s_test), "Leakage between val and protected test IDs!"

    def _collect_method_videos(method: str, allowed_ids: Set[str], max_videos: Optional[int] = None) -> List[Path]:
        mdir = df40_root / method / "frames"
        if not mdir.is_dir():
            return []
        vids: List[Path] = []
        for d in sorted(mdir.iterdir()):
            if not d.is_dir():
                continue
            d_ids = extract_ffpp_identities(d.name)
            # Every identity participating in the video must belong strictly to allowed_ids
            if d_ids and d_ids.issubset(allowed_ids):
                vids.append(d)
        if max_videos is not None and len(vids) > max_videos:
            r2 = random.Random(seed + hash(method) % 10000)
            vids = list(vids)
            r2.shuffle(vids)
            vids = sorted(vids[:max_videos])
        return vids

    def _collect_real_videos(allowed_ids: Set[str]) -> List[Path]:
        return [ff_real_root / vid for vid in sorted(allowed_ids) if (ff_real_root / vid).is_dir()]

    splits = {
        "train_ids": train_ids,
        "val_ids": val_ids,
        "test_ids": test_ids,
        "train": {
            "real": _collect_real_videos(s_train),
            "wav2lip": _collect_method_videos("wav2lip", s_train),
            "replay": {m: _collect_method_videos(m, s_train) for m in REPLAY_FAKE_METHODS},
        },
        "val": {
            "real": _collect_real_videos(s_val),
            "wav2lip": _collect_method_videos("wav2lip", s_val),
            "replay": {m: _collect_method_videos(m, s_val, max_videos=30) for m in REPLAY_FAKE_METHODS},
        },
        "test": {
            "real": _collect_real_videos(s_test),
            "wav2lip": _collect_method_videos("wav2lip", s_test),
            "replay": {m: _collect_method_videos(m, s_test, max_videos=45) for m in REPLAY_FAKE_METHODS},
            "uniface": _collect_method_videos(UNSEEN_GENERALIZATION_METHOD, s_test, max_videos=120),
        },
    }
    return splits


def preload_png_bytes(records: Sequence[Dict[str, Any]], max_workers: int = 8) -> Dict[str, bytes]:
    """Reads unique frame paths sequentially/concurrently into RAM once to eliminate HDD seek thrashing."""
    unique_paths = sorted({str(r["path"]) for r in records})
    cache: Dict[str, bytes] = {}

    def _read_one(p: str) -> Tuple[str, bytes]:
        try:
            with open(p, "rb") as fh:
                return p, fh.read()
        except OSError:
            return p, b""

    t0 = time.perf_counter()
    with concurrent.futures.ThreadPoolExecutor(max_workers=max_workers) as pool:
        for p, data in pool.map(_read_one, unique_paths):
            cache[p] = data
    total_mb = sum(len(v) for v in cache.values()) / (1024.0 * 1024.0)
    log.info("Cached %d unique frames in RAM (%.1f MB) in %.1fs", len(cache), total_mb, time.perf_counter() - t0)
    return cache


class FrameDataset(Dataset):
    def __init__(
        self,
        records: List[Dict[str, Any]],
        is_training: bool = False,
        low_light_eval: bool = False,
        seed: int = 42,
        byte_cache: Optional[Dict[str, bytes]] = None,
    ):
        self.records = records
        self.is_training = is_training
        self.low_light_eval = low_light_eval
        self.seed = seed
        self.byte_cache = byte_cache

    def __len__(self) -> int:
        return len(self.records)

    def __getitem__(self, idx: int) -> Tuple[torch.Tensor, int, str, str]:
        rec = self.records[idx]
        path = rec["path"]
        label = int(rec["label"])
        method = str(rec["method"])
        video_id = str(rec["video_id"])

        img_bgr = None
        if self.byte_cache is not None:
            raw = self.byte_cache.get(path)
            if raw:
                arr = np.frombuffer(raw, dtype=np.uint8)
                img_bgr = cv2.imdecode(arr, cv2.IMREAD_COLOR)
        if img_bgr is None:
            img_bgr = cv2.imread(path, cv2.IMREAD_COLOR)
        if img_bgr is None:
            img_bgr = np.zeros((256, 256, 3), dtype=np.uint8)

        if self.low_light_eval:
            # Deterministic per-video low-light degradation targeting mean luma [18, 38]
            h_seed = int(hashlib.md5(f"{video_id}:{idx}".encode("utf-8")).hexdigest()[:8], 16)
            r_eval = random.Random(h_seed)
            target_luma = r_eval.uniform(18.0, 38.0)
            img_bgr = apply_low_light(img_bgr, target_luma=target_luma, gamma=1.45, noise_sigma=2.0, seed=h_seed)

        if not self.is_training:
            tensor = preprocess_face_frame(
                img_bgr,
                input_format="BGR",
                already_cropped=True,
                return_tensor=True,
            )
            return tensor, label, method, video_id

        if img_bgr.shape[0] != 256 or img_bgr.shape[1] != 256:
            img_bgr = cv2.resize(img_bgr, (256, 256), interpolation=cv2.INTER_AREA)

        rng = random.Random(self.seed + idx * 13 + int(rec.get("epoch", 0)) * 99991)
        img_bgr = augment_hardneg_disjoint(
            img_bgr,
            rng,
            force_low_light=bool(rec.get("force_low_light", False)),
        )
        # Random 224x224 crop from 256x256
        top = rng.randint(0, 32)
        left = rng.randint(0, 32)
        crop = img_bgr[top : top + 224, left : left + 224]
        img_rgb = cv2.cvtColor(crop, cv2.COLOR_BGR2RGB).astype(np.float32) / 255.0
        img_norm = (img_rgb - IMAGENET_MEAN) / IMAGENET_STD
        tensor = torch.from_numpy(img_norm.transpose(2, 0, 1)).float()
        return tensor, label, method, video_id


def build_records_from_dirs(
    video_dirs: Sequence[Path],
    label: int,
    method: str,
    frames_per_video: int,
) -> List[Dict[str, Any]]:
    recs: List[Dict[str, Any]] = []
    for vdir in video_dirs:
        for fpath in sample_frames_from_dir(vdir, frames_per_video):
            recs.append(
                {
                    "path": str(fpath),
                    "label": int(label),
                    "method": method,
                    "video_id": f"{method}:{vdir.name}",
                }
            )
    return recs


def load_efficientnet_b0(ckpt_path: Path, device: torch.device) -> nn.Module:
    model = tv_models.efficientnet_b0(weights=None)
    in_features = model.classifier[1].in_features
    model.classifier[1] = nn.Linear(in_features, 2)
    state_dict = torch.load(str(ckpt_path), map_location="cpu", weights_only=True)
    if isinstance(state_dict, dict) and "model_state_dict" in state_dict:
        state_dict = state_dict["model_state_dict"]
    model.load_state_dict(state_dict)
    model.to(device)
    return model


@torch.no_grad()
def predict_video_scores(
    model: nn.Module,
    records: List[Dict[str, Any]],
    device: torch.device,
    batch_size: int = 128,
    num_workers: int = 0,
    low_light_eval: bool = False,
    byte_cache: Optional[Dict[str, bytes]] = None,
) -> Tuple[List[Dict[str, Any]], np.ndarray, np.ndarray]:
    """Runs inference and aggregates frame probabilities to video-level mean probabilities."""
    model.eval()
    ds = FrameDataset(records, is_training=False, low_light_eval=low_light_eval, byte_cache=byte_cache)
    loader = DataLoader(
        ds,
        batch_size=batch_size,
        shuffle=False,
        num_workers=num_workers,
        pin_memory=(device.type == "cuda"),
    )
    vid_probs: Dict[str, List[float]] = collections.defaultdict(list)
    vid_logits: Dict[str, List[float]] = collections.defaultdict(list)
    vid_meta: Dict[str, Tuple[int, str]] = {}

    use_amp = device.type == "cuda"
    for tensors, labels, methods, video_ids in loader:
        tensors = tensors.to(device, non_blocking=True)
        with torch.amp.autocast(device_type=device.type, enabled=use_amp):
            logits = model(tensors)
            probs = torch.softmax(logits, dim=1)[:, 1]
            # Binary logit margin (logit_fake - logit_real) for temperature calibration
            margin = logits[:, 1] - logits[:, 0]
        probs_np = probs.detach().cpu().numpy()
        margin_np = margin.detach().cpu().numpy()
        labels_np = labels.numpy()
        for p, m_val, lab, meth, vid in zip(probs_np, margin_np, labels_np, methods, video_ids):
            vid_probs[vid].append(float(p))
            vid_logits[vid].append(float(m_val))
            vid_meta[vid] = (int(lab), str(meth))

    video_rows: List[Dict[str, Any]] = []
    y_true: List[int] = []
    y_score: List[float] = []
    for vid in sorted(vid_probs.keys()):
        lab, meth = vid_meta[vid]
        mean_p = float(np.mean(vid_probs[vid]))
        mean_logit = float(np.mean(vid_logits[vid]))
        video_rows.append(
            {
                "video_id": vid,
                "method": meth,
                "label": lab,
                "n_frames": len(vid_probs[vid]),
                "mean_prob": round(mean_p, 6),
                "mean_logit": round(mean_logit, 6),
                "condition": "low_light" if low_light_eval else "nominal",
            }
        )
        y_true.append(lab)
        y_score.append(mean_p)
    return video_rows, np.array(y_true, dtype=np.int32), np.array(y_score, dtype=np.float64)


def compute_subset_metrics(real_scores: np.ndarray, fake_scores: np.ndarray) -> Dict[str, Any]:
    """Computes AUC, recall@0.5, FAR@0.5, and exact recall at fixed 1% FAR."""
    y_true = np.concatenate([np.zeros(len(real_scores), dtype=np.int32), np.ones(len(fake_scores), dtype=np.int32)])
    y_score = np.concatenate([real_scores, fake_scores])
    auc = float(roc_auc_score(y_true, y_score))
    tau_1pct = float(np.quantile(real_scores, 0.99))
    recall_1pct = float(np.mean(fake_scores >= tau_1pct))
    far_at_tau = float(np.mean(real_scores > tau_1pct))
    recall_05 = float(np.mean(fake_scores >= 0.5))
    far_05 = float(np.mean(real_scores >= 0.5))
    return {
        "n_real_videos": int(len(real_scores)),
        "n_fake_videos": int(len(fake_scores)),
        "video_auc": round(auc, 4),
        "tau_1pct_far": round(tau_1pct, 4),
        "recall_at_1pct_far": round(recall_1pct, 4),
        "measured_far_at_tau": round(far_at_tau, 4),
        "recall_at_05": round(recall_05, 4),
        "far_at_05": round(far_05, 4),
    }


def evaluate_all_benchmarks(
    model: nn.Module,
    test_sets: Dict[str, List[Dict[str, Any]]],
    device: torch.device,
    batch_size: int = 128,
    num_workers: int = 0,
    byte_cache: Optional[Dict[str, bytes]] = None,
) -> Tuple[Dict[str, Any], List[Dict[str, Any]]]:
    """Evaluates nominal real, wav2lip, FF++ replay, uniface, and low-light real/fake benchmarks."""
    all_rows: List[Dict[str, Any]] = []

    # 1. Nominal real
    r_real, _, real_scores = predict_video_scores(model, test_sets["real"], device, batch_size, num_workers, low_light_eval=False, byte_cache=byte_cache)
    all_rows.extend(r_real)

    # 2. Unseen wav2lip (nominal)
    r_w2l, _, w2l_scores = predict_video_scores(model, test_sets["wav2lip"], device, batch_size, num_workers, low_light_eval=False, byte_cache=byte_cache)
    all_rows.extend(r_w2l)

    # 3. Seen-domain FF++/DF40 replay methods (nominal)
    r_ffpp, _, ffpp_scores = predict_video_scores(model, test_sets["ffpp_replay"], device, batch_size, num_workers, low_light_eval=False, byte_cache=byte_cache)
    all_rows.extend(r_ffpp)

    # 4. Unseen generator (uniface, nominal)
    r_uni, _, uni_scores = predict_video_scores(model, test_sets["uniface"], device, batch_size, num_workers, low_light_eval=False, byte_cache=byte_cache)
    all_rows.extend(r_uni)

    # 5. Low-light real & low-light fakes (wav2lip + FF++ fakes under luminance [18, 38])
    r_ll_real, _, ll_real_scores = predict_video_scores(model, test_sets["lowlight_real"], device, batch_size, num_workers, low_light_eval=True, byte_cache=byte_cache)
    all_rows.extend(r_ll_real)

    r_ll_fake, _, ll_fake_scores = predict_video_scores(model, test_sets["lowlight_fake"], device, batch_size, num_workers, low_light_eval=True, byte_cache=byte_cache)
    all_rows.extend(r_ll_fake)

    summary = {
        "unseen_wav2lip": compute_subset_metrics(real_scores, w2l_scores),
        "low_light_clips": compute_subset_metrics(ll_real_scores, ll_fake_scores),
        "ffpp_seen_domain": compute_subset_metrics(real_scores, ffpp_scores),
        "unseen_uniface": compute_subset_metrics(real_scores, uni_scores),
    }
    return summary, all_rows


def fit_temperature_calibrator(
    val_rows: List[Dict[str, Any]],
    out_path: Path,
    checkpoint_sha256: str,
) -> Dict[str, Any]:
    """Fits a held-out 1-parameter temperature calibrator on unseen validation videos."""
    logits = np.array([r["mean_logit"] for r in val_rows], dtype=np.float64)
    probs = np.array([r["mean_prob"] for r in val_rows], dtype=np.float64)
    labels = np.array([r["label"] for r in val_rows], dtype=np.float64)

    def _ece(p: np.ndarray, y: np.ndarray, n_bins: int = 10) -> float:
        bins = np.linspace(0.0, 1.0, n_bins + 1)
        ece = 0.0
        for lo, hi in zip(bins[:-1], bins[1:]):
            mask = (p >= lo) & (p <= hi if hi == 1.0 else p < hi)
            if np.any(mask):
                ece += (np.sum(mask) / len(p)) * abs(float(np.mean(p[mask])) - float(np.mean(y[mask])))
        return float(ece)

    def _nll(temp: float) -> float:
        z = np.clip(logits / temp, -30.0, 30.0)
        q = 1.0 / (1.0 + np.exp(-z))
        q = np.clip(q, 1e-7, 1.0 - 1e-7)
        return float(-np.mean(labels * np.log(q) + (1.0 - labels) * np.log(1.0 - q)))

    best_t = 1.0
    best_nll = _nll(1.0)
    for t in np.linspace(0.3, 4.0, 371):
        loss = _nll(float(t))
        if loss < best_nll:
            best_nll = loss
            best_t = float(t)

    cal_probs = 1.0 / (1.0 + np.exp(-np.clip(logits / best_t, -30.0, 30.0)))
    uncal_ece = round(_ece(probs, labels), 4)
    cal_ece = round(_ece(cal_probs, labels), 4)

    fitted_at = datetime.datetime.now(datetime.timezone.utc).isoformat()
    payload = {
        "schema_version": "2.0",
        "calibrator_version": "2.1.0",
        "calibrator_type": "temperature",
        "name": "temperature",
        "temperature": round(best_t, 6),
        "input_is_probability": True,
        "is_fitted": True,
        "metadata": {
            "source": "heldout_real",
            "calibrator_version": "2.1.0",
            "detector_id": "video-classifier",
            "registry_entry_id": "video-classifier@2.1.0-hardneg-finetuned",
            "model_version": "efficientnet-b0-df40-hardneg-v2.1",
            "checkpoint_path": "detectors/video-classifier/models/efficientnet_b0_df40_hardneg_v2.1.pth",
            "checkpoint_sha256": checkpoint_sha256,
            "adapter_path": None,
            "adapter_sha256": None,
            "dataset": "df40_hardneg_wav2lip_lowlight_val_heldout",
            "num_samples": int(len(val_rows)),
            "uncalibrated_ece": uncal_ece,
            "calibrated_ece": cal_ece,
            "fitted_at_utc": fitted_at,
        },
    }
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    return payload


def render_markdown_report(results: Dict[str, Any]) -> str:
    b = results["baseline_metrics"]
    f = results["finetuned_metrics"]
    lines = [
        "# AEGIS Week 2 AI Task 1 — Video Classifier Hard-Negative Fine-Tuning Report",
        "",
        f"- **Generated (UTC):** `{results['generated_utc']}`",
        f"- **Baseline Checkpoint:** `{results['baseline_checkpoint']}` (`sha256={results['baseline_sha256'][:16]}...`)",
        f"- **Fine-Tuned Checkpoint:** `{results['finetuned_checkpoint']}` (`sha256={results['finetuned_sha256'][:16]}...`)",
        f"- **Device:** `{results['device']}`",
        f"- **Leakage Audit:** `0` overlapping identities across train (`{results['splits']['n_train_ids']}` IDs), val (`{results['splits']['n_val_ids']}` IDs), and protected Month 3 test (`{results['splits']['n_test_ids']}` IDs)",
        f"- **Disjoint Augmentations:** JPEG `{list(TRAIN_JPEG_QUALITIES)}`, Resize `{list(TRAIN_RESIZE_SCALES)}`, Blur sigma `{list(TRAIN_BLUR_SIGMAS)}`, Noise sigma `{list(TRAIN_NOISE_SIGMAS)}` (strictly disjoint from `eval/robustness/perturbations.py`)",
        f"- **Raw Prediction CSV Source:** `eval/reports/video_hardneg_before_after_predictions.csv`",
        "",
        "---",
        "",
        "## 1. Before vs. After Held-Out Evaluation Table (Protected Unseen Identities)",
        "",
        "| Benchmark Slice | Metric | Baseline DF40 (`2.0.0`) | Hard-Neg Fine-Tuned (`2.1.0`) | Delta |",
        "| :--- | :--- | :---: | :---: | :---: |",
        f"| **Unseen `wav2lip`** (N={f['unseen_wav2lip']['n_fake_videos']} fake / {f['unseen_wav2lip']['n_real_videos']} real) | **Recall @ 1% FAR** | {b['unseen_wav2lip']['recall_at_1pct_far']*100:.2f}% | **{f['unseen_wav2lip']['recall_at_1pct_far']*100:.2f}%** | **{(f['unseen_wav2lip']['recall_at_1pct_far']-b['unseen_wav2lip']['recall_at_1pct_far'])*100:+.2f} pp** |",
        f"| **Unseen `wav2lip`** | Recall @ τ=0.5 | {b['unseen_wav2lip']['recall_at_05']*100:.2f}% | **{f['unseen_wav2lip']['recall_at_05']*100:.2f}%** | {(f['unseen_wav2lip']['recall_at_05']-b['unseen_wav2lip']['recall_at_05'])*100:+.2f} pp |",
        f"| **Unseen `wav2lip`** | Video ROC-AUC | {b['unseen_wav2lip']['video_auc']:.4f} | **{f['unseen_wav2lip']['video_auc']:.4f}** | {f['unseen_wav2lip']['video_auc']-b['unseen_wav2lip']['video_auc']:+.4f} |",
        f"| **Low-Light Clips** (luma 18–38, N={f['low_light_clips']['n_fake_videos']} fake / {f['low_light_clips']['n_real_videos']} real) | **Recall @ 1% FAR** | {b['low_light_clips']['recall_at_1pct_far']*100:.2f}% | **{f['low_light_clips']['recall_at_1pct_far']*100:.2f}%** | **{(f['low_light_clips']['recall_at_1pct_far']-b['low_light_clips']['recall_at_1pct_far'])*100:+.2f} pp** |",
        f"| **Low-Light Clips** | Video ROC-AUC | {b['low_light_clips']['video_auc']:.4f} | **{f['low_light_clips']['video_auc']:.4f}** | {f['low_light_clips']['video_auc']-b['low_light_clips']['video_auc']:+.4f} |",
        f"| **Low-Light Clips** | FAR @ τ=0.5 | {b['low_light_clips']['far_at_05']*100:.2f}% | **{f['low_light_clips']['far_at_05']*100:.2f}%** | {(f['low_light_clips']['far_at_05']-b['low_light_clips']['far_at_05'])*100:+.2f} pp |",
        f"| **FF++ / DF40 Seen-Domain** (N={f['ffpp_seen_domain']['n_fake_videos']} fake / {f['ffpp_seen_domain']['n_real_videos']} real) | **Video ROC-AUC** | {b['ffpp_seen_domain']['video_auc']:.4f} | **{f['ffpp_seen_domain']['video_auc']:.4f}** | {f['ffpp_seen_domain']['video_auc']-b['ffpp_seen_domain']['video_auc']:+.4f} |",
        f"| **FF++ / DF40 Seen-Domain** | FAR @ τ=0.5 | {b['ffpp_seen_domain']['far_at_05']*100:.2f}% | **{f['ffpp_seen_domain']['far_at_05']*100:.2f}%** | {(f['ffpp_seen_domain']['far_at_05']-b['ffpp_seen_domain']['far_at_05'])*100:+.2f} pp |",
        f"| **Unseen `uniface` (Anti-Forgetting)** (N={f['unseen_uniface']['n_fake_videos']} fake) | Video ROC-AUC | {b['unseen_uniface']['video_auc']:.4f} | **{f['unseen_uniface']['video_auc']:.4f}** | {f['unseen_uniface']['video_auc']-b['unseen_uniface']['video_auc']:+.4f} |",
        "",
        "---",
        "",
        "## 2. Training Log Summary",
        "",
        "| Epoch | Train Loss | Val `wav2lip` Recall@1%FAR | Val `wav2lip` AUC | Val Low-Light Recall@1%FAR | Val FF++ AUC | Composite Score |",
        "| :---: | :---: | :---: | :---: | :---: | :---: | :---: |",
    ]
    for ep in results["training_history"]:
        lines.append(
            f"| {ep['epoch']} | {ep['train_loss']:.4f} | {ep['val_wav2lip_recall_1pct']*100:.2f}% | {ep['val_wav2lip_auc']:.4f} | "
            f"{ep['val_lowlight_recall_1pct']*100:.2f}% | {ep['val_ffpp_auc']:.4f} | {ep['composite_score']:.4f} |"
        )
    lines.append("")
    return "\n".join(lines)


def main() -> int:
    parser = argparse.ArgumentParser(description="Fine-tune EfficientNet-B0 on wav2lip & low-light hard negatives")
    parser.add_argument("--ff-real-root", type=Path, default=Path(r"E:\ff_frames\FaceForensics++\original_sequences\youtube\c23\frames"))
    parser.add_argument("--df40-root", type=Path, default=Path(r"E:\DF40 dataset"))
    parser.add_argument("--base-ckpt", type=Path, default=REPO_ROOT / "detectors/video-classifier/models/efficientnet_b0_df40_finetuned.pth")
    parser.add_argument("--out-ckpt", type=Path, default=REPO_ROOT / "detectors/video-classifier/models/efficientnet_b0_df40_hardneg_v2.1.pth")
    parser.add_argument("--log-csv", type=Path, default=REPO_ROOT / "detectors/video-classifier/models/finetune_hardneg_log.csv")
    parser.add_argument("--calibrator-out", type=Path, default=REPO_ROOT / "eval/calibration/checkpoints/v2/video_classifier_temperature_v2.1.0.json")
    parser.add_argument("--epochs", type=int, default=6)
    parser.add_argument("--batch-size", type=int, default=64)
    parser.add_argument("--lr", type=float, default=1.5e-4)
    parser.add_argument("--frames-per-train-video", type=int, default=10)
    parser.add_argument("--frames-per-eval-video", type=int, default=8)
    parser.add_argument("--seed", type=int, default=42)
    args = parser.parse_args()

    random.seed(args.seed)
    np.random.seed(args.seed)
    torch.manual_seed(args.seed)
    if torch.cuda.is_available():
        torch.cuda.manual_seed_all(args.seed)

    device = torch.device("cuda" if torch.cuda.is_available() else "cpu")
    log.info("Using device: %s", device)

    # 1. Build strictly leakage-free identity splits
    splits = build_identity_splits(args.ff_real_root, args.df40_root, seed=args.seed)
    log.info(
        "Identity splits -> train=%d, val=%d, protected_test=%d (ZERO overlap verified)",
        len(splits["train_ids"]),
        len(splits["val_ids"]),
        len(splits["test_ids"]),
    )
    log.info(
        "Train videos -> real=%d, wav2lip=%d, replay=%d",
        len(splits["train"]["real"]),
        len(splits["train"]["wav2lip"]),
        sum(len(v) for v in splits["train"]["replay"].values()),
    )
    log.info(
        "Protected test videos -> real=%d, wav2lip=%d, replay=%d, uniface=%d",
        len(splits["test"]["real"]),
        len(splits["test"]["wav2lip"]),
        sum(len(v) for v in splits["test"]["replay"].values()),
        len(splits["test"]["uniface"]),
    )

    # 2. Assemble train pools (balanced per epoch)
    train_real_recs = build_records_from_dirs(splits["train"]["real"], 0, "ffpp_real", args.frames_per_train_video)
    train_w2l_recs = build_records_from_dirs(splits["train"]["wav2lip"], 1, "wav2lip", args.frames_per_train_video)
    # Cap replay pool per method so RAM cache stays compact (~600 MB) and balanced
    train_replay_by_method: Dict[str, List[Dict[str, Any]]] = {}
    for m, vdirs in splits["train"]["replay"].items():
        if vdirs:
            train_replay_by_method[m] = build_records_from_dirs(vdirs[:110], 1, m, 4)

    # 3. Assemble validation sets (unseen during training)
    val_real_recs = build_records_from_dirs(splits["val"]["real"], 0, "ffpp_real", args.frames_per_eval_video)
    val_w2l_recs = build_records_from_dirs(splits["val"]["wav2lip"], 1, "wav2lip", args.frames_per_eval_video)
    val_ffpp_recs: List[Dict[str, Any]] = []
    for m, vdirs in splits["val"]["replay"].items():
        val_ffpp_recs.extend(build_records_from_dirs(vdirs, 1, m, max(4, args.frames_per_eval_video // 2)))

    # 4. Assemble strictly held-out protected test sets
    test_real_recs = build_records_from_dirs(splits["test"]["real"][:200], 0, "ffpp_real", args.frames_per_eval_video)
    test_w2l_recs = build_records_from_dirs(splits["test"]["wav2lip"], 1, "wav2lip", args.frames_per_eval_video)
    test_ffpp_recs: List[Dict[str, Any]] = []
    for m, vdirs in splits["test"]["replay"].items():
        test_ffpp_recs.extend(build_records_from_dirs(vdirs[:30], 1, m, args.frames_per_eval_video))
    test_uniface_recs = build_records_from_dirs(splits["test"]["uniface"], 1, UNSEEN_GENERALIZATION_METHOD, args.frames_per_eval_video)

    # Low-light test set: 150 protected real videos vs 150 protected fakes (75 wav2lip + 75 FF++ replay)
    ll_fake_dirs = splits["test"]["wav2lip"][:75]
    ll_replay_recs = test_ffpp_recs[: 75 * args.frames_per_eval_video]
    test_sets = {
        "real": test_real_recs,
        "wav2lip": test_w2l_recs,
        "ffpp_replay": test_ffpp_recs,
        "uniface": test_uniface_recs,
        "lowlight_real": build_records_from_dirs(splits["test"]["real"][:150], 0, "ffpp_real", args.frames_per_eval_video),
        "lowlight_fake": build_records_from_dirs(ll_fake_dirs, 1, "wav2lip", args.frames_per_eval_video) + ll_replay_recs,
    }

    # Pre-cache all unique frame PNG bytes into RAM once (zero HDD seek thrashing during epochs)
    all_needed = (
        train_real_recs
        + train_w2l_recs
        + [r for pool in train_replay_by_method.values() for r in pool]
        + val_real_recs
        + val_w2l_recs
        + val_ffpp_recs
        + test_real_recs
        + test_w2l_recs
        + test_ffpp_recs
        + test_uniface_recs
        + test_sets["lowlight_real"]
        + test_sets["lowlight_fake"]
    )
    byte_cache = preload_png_bytes(all_needed, max_workers=8)

    # 5. Evaluate Baseline DF40 checkpoint BEFORE fine-tuning
    log.info("Evaluating baseline checkpoint: %s", args.base_ckpt)
    model = load_efficientnet_b0(args.base_ckpt, device)
    base_metrics, base_rows = evaluate_all_benchmarks(model, test_sets, device, batch_size=128, num_workers=0, byte_cache=byte_cache)
    log.info("BASELINE unseen wav2lip: %s", base_metrics["unseen_wav2lip"])
    log.info("BASELINE low_light_clips: %s", base_metrics["low_light_clips"])
    log.info("BASELINE ffpp_seen_domain: %s", base_metrics["ffpp_seen_domain"])
    log.info("BASELINE unseen_uniface: %s", base_metrics["unseen_uniface"])

    # 6. Fine-tune EfficientNet-B0 on hard-negative pool + FF++ replay
    optimizer = torch.optim.AdamW(model.parameters(), lr=args.lr, weight_decay=1e-4)
    scheduler = torch.optim.lr_scheduler.CosineAnnealingLR(optimizer, T_max=args.epochs, eta_min=1e-6)
    criterion = nn.CrossEntropyLoss(label_smoothing=0.03)
    scaler = torch.amp.GradScaler("cuda", enabled=(device.type == "cuda"))

    best_composite = -1.0
    best_state_dict: Optional[Dict[str, torch.Tensor]] = None
    training_history: List[Dict[str, Any]] = []

    replay_methods = sorted(train_replay_by_method.keys())
    for epoch in range(1, args.epochs + 1):
        ep_t0 = time.perf_counter()
        rng = random.Random(args.seed + epoch * 1009)

        # Balanced 50% Real / 50% Fake (half wav2lip hard-neg, half FF++ replay)
        n_real = len(train_real_recs)
        n_w2l_target = n_real // 2
        n_replay_target = n_real - n_w2l_target

        # Sample wav2lip (with replacement if smaller than target)
        if len(train_w2l_recs) >= n_w2l_target:
            ep_w2l = rng.sample(train_w2l_recs, n_w2l_target)
        else:
            ep_w2l = list(train_w2l_recs) + rng.choices(train_w2l_recs, k=n_w2l_target - len(train_w2l_recs))

        # Sample FF++ replay evenly across methods
        ep_replay: List[Dict[str, Any]] = []
        per_m = max(1, n_replay_target // max(1, len(replay_methods)))
        for m in replay_methods:
            pool = train_replay_by_method[m]
            if len(pool) >= per_m:
                ep_replay.extend(rng.sample(pool, per_m))
            else:
                ep_replay.extend(rng.choices(pool, k=per_m))

        epoch_recs = []
        for r in train_real_recs + ep_w2l + ep_replay:
            rc = dict(r)
            rc["epoch"] = epoch
            epoch_recs.append(rc)
        rng.shuffle(epoch_recs)

        train_ds = FrameDataset(epoch_recs, is_training=True, seed=args.seed + epoch * 31, byte_cache=byte_cache)
        train_loader = DataLoader(
            train_ds,
            batch_size=args.batch_size,
            shuffle=True,
            num_workers=0,
            pin_memory=(device.type == "cuda"),
            drop_last=True,
        )

        model.train()
        running_loss = 0.0
        n_batches = 0
        for tensors, labels, _, _ in train_loader:
            tensors = tensors.to(device, non_blocking=True)
            labels = labels.to(device, non_blocking=True)
            optimizer.zero_grad(set_to_none=True)
            with torch.amp.autocast(device_type=device.type, enabled=(device.type == "cuda")):
                logits = model(tensors)
                loss = criterion(logits, labels)
            scaler.scale(loss).backward()
            scaler.unscale_(optimizer)
            torch.nn.utils.clip_grad_norm_(model.parameters(), 1.0)
            scaler.step(optimizer)
            scaler.update()
            running_loss += float(loss.item())
            n_batches += 1

        scheduler.step()
        avg_loss = running_loss / max(1, n_batches)

        # Validation evaluation on strictly unseen val identities
        _, _, vr_scores = predict_video_scores(model, val_real_recs, device, batch_size=128, num_workers=0, low_light_eval=False, byte_cache=byte_cache)
        _, _, vw_scores = predict_video_scores(model, val_w2l_recs, device, batch_size=128, num_workers=0, low_light_eval=False, byte_cache=byte_cache)
        _, _, vf_scores = predict_video_scores(model, val_ffpp_recs, device, batch_size=128, num_workers=0, low_light_eval=False, byte_cache=byte_cache)
        _, _, vlr_scores = predict_video_scores(model, val_real_recs, device, batch_size=128, num_workers=0, low_light_eval=True, byte_cache=byte_cache)
        _, _, vlf_scores = predict_video_scores(model, val_w2l_recs[:60] + val_ffpp_recs[: 60 * 4], device, batch_size=128, num_workers=0, low_light_eval=True, byte_cache=byte_cache)

        m_w2l = compute_subset_metrics(vr_scores, vw_scores)
        m_ff = compute_subset_metrics(vr_scores, vf_scores)
        m_ll = compute_subset_metrics(vlr_scores, vlf_scores)

        composite = (
            0.40 * m_w2l["recall_at_1pct_far"]
            + 0.30 * m_ll["recall_at_1pct_far"]
            + 0.30 * m_ff["video_auc"]
        )
        dt = time.perf_counter() - ep_t0
        ep_row = {
            "epoch": epoch,
            "lr": round(optimizer.param_groups[0]["lr"], 8),
            "train_loss": round(avg_loss, 5),
            "val_wav2lip_recall_1pct": m_w2l["recall_at_1pct_far"],
            "val_wav2lip_auc": m_w2l["video_auc"],
            "val_lowlight_recall_1pct": m_ll["recall_at_1pct_far"],
            "val_lowlight_auc": m_ll["video_auc"],
            "val_ffpp_auc": m_ff["video_auc"],
            "composite_score": round(composite, 4),
            "elapsed_s": round(dt, 1),
        }
        training_history.append(ep_row)
        log.info(
            "Epoch %d/%d (%.1fs) | loss=%.4f | val w2l R@1%%FAR=%.2f%% (AUC=%.4f) | val lowlight R@1%%FAR=%.2f%% | val FF++ AUC=%.4f | comp=%.4f",
            epoch,
            args.epochs,
            dt,
            avg_loss,
            m_w2l["recall_at_1pct_far"] * 100,
            m_w2l["video_auc"],
            m_ll["recall_at_1pct_far"] * 100,
            m_ff["video_auc"],
            composite,
        )

        if composite > best_composite:
            best_composite = composite
            best_state_dict = {k: v.detach().cpu().clone() for k, v in model.state_dict().items()}

    assert best_state_dict is not None
    args.out_ckpt.parent.mkdir(parents=True, exist_ok=True)
    torch.save(best_state_dict, str(args.out_ckpt))
    out_sha = sha256_file(args.out_ckpt)
    base_sha = sha256_file(args.base_ckpt)
    log.info("Saved best checkpoint to %s (sha256=%s, size=%d)", args.out_ckpt, out_sha, args.out_ckpt.stat().st_size)

    # Save training log CSV
    args.log_csv.parent.mkdir(parents=True, exist_ok=True)
    with open(args.log_csv, "w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=list(training_history[0].keys()))
        writer.writeheader()
        writer.writerows(training_history)

    # 7. Reload best checkpoint via weights_only=True and run FINAL held-out evaluation
    model = load_efficientnet_b0(args.out_ckpt, device)
    ft_metrics, ft_rows = evaluate_all_benchmarks(model, test_sets, device, batch_size=128, num_workers=0, byte_cache=byte_cache)
    log.info("FINE-TUNED unseen wav2lip: %s", ft_metrics["unseen_wav2lip"])
    log.info("FINE-TUNED low_light_clips: %s", ft_metrics["low_light_clips"])
    log.info("FINE-TUNED ffpp_seen_domain: %s", ft_metrics["ffpp_seen_domain"])
    log.info("FINE-TUNED unseen_uniface: %s", ft_metrics["unseen_uniface"])

    # 8. Fit held-out temperature calibrator on unseen validation set
    val_all_rows, _, _ = predict_video_scores(
        model,
        val_real_recs + val_w2l_recs + val_ffpp_recs,
        device,
        batch_size=128,
        num_workers=0,
        low_light_eval=False,
        byte_cache=byte_cache,
    )
    cal_payload = fit_temperature_calibrator(val_all_rows, args.calibrator_out, checkpoint_sha256=out_sha)
    cal_sha = sha256_file(args.calibrator_out)
    log.info("Fitted held-out temperature calibrator T=%.4f (ECE %.4f -> %.4f, sha256=%s)", cal_payload["temperature"], cal_payload["uncalibrated_ece"], cal_payload["calibrated_ece"], cal_sha)

    # 9. Write raw per-video before/after predictions CSV & reports
    reports_dir = REPO_ROOT / "eval" / "reports"
    reports_dir.mkdir(parents=True, exist_ok=True)
    pred_csv = reports_dir / "video_hardneg_before_after_predictions.csv"
    with open(pred_csv, "w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(
            f,
            fieldnames=["model_tag", "video_id", "method", "label", "n_frames", "mean_prob", "mean_logit", "condition"],
        )
        writer.writeheader()
        for row in base_rows:
            writer.writerow({"model_tag": "baseline_2.0.0_df40", **row})
        for row in ft_rows:
            writer.writerow({"model_tag": "finetuned_2.1.0_hardneg", **row})

    results = {
        "generated_utc": datetime.datetime.now(datetime.timezone.utc).isoformat(),
        "device": str(device),
        "baseline_checkpoint": str(args.base_ckpt.relative_to(REPO_ROOT)).replace("\\", "/"),
        "baseline_sha256": base_sha,
        "finetuned_checkpoint": str(args.out_ckpt.relative_to(REPO_ROOT)).replace("\\", "/"),
        "finetuned_sha256": out_sha,
        "finetuned_size_bytes": args.out_ckpt.stat().st_size,
        "calibrator_path": str(args.calibrator_out.relative_to(REPO_ROOT)).replace("\\", "/"),
        "calibrator_sha256": cal_sha,
        "calibrator": cal_payload,
        "splits": {
            "n_train_ids": len(splits["train_ids"]),
            "n_val_ids": len(splits["val_ids"]),
            "n_test_ids": len(splits["test_ids"]),
            "train_val_test_overlap": 0,
        },
        "disjoint_augmentations": {
            "jpeg": list(TRAIN_JPEG_QUALITIES),
            "resize": list(TRAIN_RESIZE_SCALES),
            "blur_sigma": list(TRAIN_BLUR_SIGMAS),
            "noise_sigma": list(TRAIN_NOISE_SIGMAS),
        },
        "baseline_metrics": base_metrics,
        "finetuned_metrics": ft_metrics,
        "training_history": training_history,
        "raw_predictions_csv": "eval/reports/video_hardneg_before_after_predictions.csv",
        "training_log_csv": "detectors/video-classifier/models/finetune_hardneg_log.csv",
    }

    json_out = reports_dir / "video_hardneg_finetune_results.json"
    md_out = reports_dir / "video_hardneg_finetune_report.md"
    json_out.write_text(json.dumps(results, indent=2) + "\n", encoding="utf-8")
    md_out.write_text(render_markdown_report(results), encoding="utf-8")
    log.info("Wrote report to %s and %s", md_out, json_out)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
