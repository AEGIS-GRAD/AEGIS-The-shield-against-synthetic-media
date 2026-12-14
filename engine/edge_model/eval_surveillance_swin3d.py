#!/usr/bin/env python3
"""
AEGIS Live Surveillance — Video Swin-Tiny Evaluation & Motion-Residual Duplication Detector
============================================================================================
Evaluates `best.pt` on the untouched leak-free `test` split from `split_manifest.json`:
  - Uses Video Swin-Tiny (`swin3d_t`) sliding 16-frame windows on GPU (FP16) for
    deletion & insertion detection (with 1-vs-2 cut-peak disambiguation).
  - Uses Motion-Residual Temporal Correlation (`corr(|f_t - f_{t-1}|)`) across
    non-adjacent moving windows to catch long-range frame duplication/replay cleanly
    without static-background false alarms.
  - Calibrates thresholds strictly on `val`, then evaluates on untouched `test`.
"""

from __future__ import annotations

import argparse
import json
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import cv2
import numpy as np
import torch
import torch.nn as nn

from train_surveillance_swin3d import (
    CLASS_NAMES,
    IMAGENET_MEAN,
    IMAGENET_STD,
    build_model,
    compute_metrics,
)


def read_sliding_windows_fast(
    video_path: str,
    clip_len: int = 16,
    stride: int = 16,
    frame_size: int = 160,
    max_windows: int = 20,
    dup_grid: int = 32,
) -> Tuple[np.ndarray, np.ndarray, np.ndarray]:
    """
    Reads a video into sliding 16-frame windows:
      - clips_cthw: (W, 3, T, H, W) float32 normalized for Video Swin-Tiny
      - motion_vecs: (W, (T-1)*dup_grid*dup_grid) float32 motion-residual vectors
      - motion_energy: (W,) float32 mean absolute frame-to-frame motion per window
    """
    cap = cv2.VideoCapture(video_path)
    if not cap.isOpened():
        return (
            np.zeros((0, 3, clip_len, frame_size, frame_size), dtype=np.float32),
            np.zeros((0, 1), dtype=np.float32),
            np.zeros((0,), dtype=np.float32),
        )

    frames: List[np.ndarray] = []
    gray_small: List[np.ndarray] = []
    try:
        while True:
            ok, fr = cap.read()
            if not ok or fr is None:
                break
            rgb = cv2.cvtColor(cv2.resize(fr, (frame_size, frame_size)), cv2.COLOR_BGR2RGB)
            g = cv2.cvtColor(cv2.resize(fr, (dup_grid, dup_grid)), cv2.COLOR_BGR2GRAY).astype(np.float32)
            frames.append(rgb)
            gray_small.append(g)
    finally:
        cap.release()

    n = len(frames)
    if n == 0:
        return (
            np.zeros((0, 3, clip_len, frame_size, frame_size), dtype=np.float32),
            np.zeros((0, 1), dtype=np.float32),
            np.zeros((0,), dtype=np.float32),
        )

    if n < clip_len:
        frames = frames + [frames[-1]] * (clip_len - n)
        gray_small = gray_small + [gray_small[-1]] * (clip_len - n)
        starts = [0]
    else:
        starts = list(range(0, n - clip_len + 1, stride))
        if len(starts) > max_windows:
            sel = np.linspace(0, len(starts) - 1, num=max_windows)
            starts = [starts[int(round(i))] for i in sel]

    clips_list: List[np.ndarray] = []
    motion_vecs: List[np.ndarray] = []
    motion_energy: List[float] = []

    for s in starts:
        win = np.stack(frames[s : s + clip_len], axis=0)  # (T, H, W, 3)
        gwin = np.stack(gray_small[s : s + clip_len], axis=0)  # (T, 32, 32)
        mdiff = np.abs(gwin[1:] - gwin[:-1])  # (T-1, 32, 32) — zeroes out static background!
        energy = float(mdiff.mean())
        motion_energy.append(energy)

        # Normalize motion-residual vector for cosine/Pearson matching
        vec = mdiff.reshape(-1)
        norm = float(np.linalg.norm(vec))
        if norm > 1e-6:
            vec = vec / norm
        motion_vecs.append(vec)

        arr = win.astype(np.float32) / 255.0
        arr = np.transpose(arr, (3, 0, 1, 2))  # (3, T, H, W)
        arr = (arr - IMAGENET_MEAN) / IMAGENET_STD
        clips_list.append(arr)

    return (
        np.stack(clips_list, axis=0),
        np.stack(motion_vecs, axis=0),
        np.array(motion_energy, dtype=np.float32),
    )


def compute_motion_residual_duplication_score(
    motion_vecs: np.ndarray,
    motion_energy: np.ndarray,
    min_gap: int = 2,
    min_motion: float = 1.2,
) -> float:
    """
    Compares frame-to-frame motion-residual trajectories (`|f_t - f_{t-1}|`) across
    non-adjacent windows (gap >= 2 windows).
      - Static background vanishes (`|f_t - f_{t-1}| == 0`).
      - Different people/events moving in the same room have low residual correlation (~0.1-0.4).
      - A replayed/duplicated moving shot repeats the exact same pixel motion trajectory (>0.75-0.98).
    """
    w = len(motion_vecs)
    if w <= min_gap:
        return 0.0

    sim = motion_vecs @ motion_vecs.T  # (W, W)
    best = 0.0
    for i in range(w):
        if motion_energy[i] < min_motion:
            continue
        for j in range(i + min_gap, w):
            if motion_energy[j] < min_motion:
                continue
            m_ratio = min(motion_energy[i], motion_energy[j]) / max(motion_energy[i], motion_energy[j], 1e-6)
            if m_ratio < 0.70:
                continue
            s_val = float(sim[i, j])
            if i + 1 < w and j + 1 < w and motion_energy[i + 1] >= min_motion and motion_energy[j + 1] >= min_motion:
                s_val = 0.5 * (s_val + float(sim[i + 1, j + 1]))
            if s_val > best:
                best = s_val
    return float(max(0.0, min(1.0, best)))


def count_separated_cut_peaks(cut_probs: np.ndarray, thresh: float = 0.55) -> int:
    """Counts distinct non-adjacent cut peaks (1 peak -> deletion, >=2 peaks -> insertion)."""
    peaks = 0
    in_peak = False
    for p in cut_probs:
        if p >= thresh and not in_peak:
            peaks += 1
            in_peak = True
        elif p < thresh * 0.7:
            in_peak = False
    return peaks


@torch.no_grad()
def analyze_split(
    model: nn.Module,
    records: List[Dict[str, Any]],
    device: torch.device,
    clip_len: int = 16,
    stride: int = 16,
    frame_size: int = 160,
    batch_size: int = 8,
    max_windows: int = 20,
    decode_workers: int = 1,
) -> Tuple[List[Dict[str, Any]], float]:
    """Safe CPU video decode + batched GPU FP16 Swin3D inference."""
    results: List[Dict[str, Any]] = []
    total_windows = 0
    total_gpu_sec = 0.0

    def _decode(rec: Dict[str, Any]):
        return rec, read_sliding_windows_fast(
            rec["path"],
            clip_len=clip_len,
            stride=stride,
            frame_size=frame_size,
            max_windows=max_windows,
        )

    def _iter_decoded():
        if decode_workers <= 1:
            for rec in records:
                yield _decode(rec)
        else:
            with ThreadPoolExecutor(max_workers=decode_workers) as pool:
                yield from pool.map(_decode, records)

    for idx, (rec, (clips, mvecs, menergy)) in enumerate(_iter_decoded()):
        if len(clips) == 0:
            results.append(
                {
                    "label": int(rec["label"]),
                    "class_name": rec["class_name"],
                    "single_pred": 0,
                    "max_del_prob": 0.0,
                    "max_ins_prob": 0.0,
                    "cut_probs": [],
                    "dup_score": 0.0,
                    "corrupt": True,
                }
            )
            continue

        all_probs: List[np.ndarray] = []
        t0 = time.perf_counter()
        for start in range(0, len(clips), batch_size):
            batch = torch.from_numpy(clips[start : start + batch_size]).to(device, non_blocking=True)
            with torch.amp.autocast("cuda", enabled=(device.type == "cuda")):
                logits = model(batch)
                probs = torch.softmax(logits, dim=1)
            all_probs.append(probs.cpu().numpy())
        if device.type == "cuda":
            torch.cuda.synchronize()
        total_gpu_sec += time.perf_counter() - t0
        total_windows += len(clips)

        probs_mat = np.concatenate(all_probs, axis=0)  # (W, 4)
        center_w = len(probs_mat) // 2
        single_pred = int(probs_mat[center_w].argmax())

        max_del_prob = float(probs_mat[:, 1].max())
        max_ins_prob = float(probs_mat[:, 2].max())
        cut_probs = (probs_mat[:, 1] + probs_mat[:, 2]).tolist()
        dup_score = compute_motion_residual_duplication_score(mvecs, menergy)

        results.append(
            {
                "label": int(rec["label"]),
                "class_name": rec["class_name"],
                "single_pred": single_pred,
                "max_del_prob": max_del_prob,
                "max_ins_prob": max_ins_prob,
                "cut_probs": cut_probs,
                "dup_score": dup_score,
                "corrupt": False,
            }
        )

        if (idx + 1) % 250 == 0 or (idx + 1) == len(records):
            print(f"  Processed {idx + 1}/{len(records)} clips...", flush=True)

    ms_per_window = (total_gpu_sec / max(1, total_windows)) * 1000.0
    return results, ms_per_window


def predict_hybrid(
    rows: List[Dict[str, Any]],
    del_thresh: float,
    ins_thresh: float,
    dup_thresh: float,
    peak_thresh: float = 0.65,
) -> List[int]:
    preds: List[int] = []
    for r in rows:
        if r["corrupt"]:
            preds.append(0)
            continue
        p_del = r["max_del_prob"]
        p_ins = r["max_ins_prob"]
        dup_s = r["dup_score"]
        n_peaks = count_separated_cut_peaks(np.array(r["cut_probs"], dtype=np.float32), thresh=peak_thresh)

        if p_ins >= ins_thresh and p_ins >= p_del:
            preds.append(2)  # insertion
        elif p_del >= del_thresh:
            # 2+ separated cut peaks indicate an inserted segment rather than a single deletion cut
            preds.append(2 if n_peaks >= 2 and p_ins >= 0.25 else 1)
        elif dup_s >= dup_thresh:
            preds.append(3)  # duplication
        else:
            preds.append(0)  # original
    return preds


def calibrate_thresholds_on_val(val_rows: List[Dict[str, Any]]) -> Tuple[float, float, float, Dict[str, Any]]:
    valid_rows = [r for r in val_rows if not r["corrupt"]]
    targets = [r["label"] for r in valid_rows]

    best_f1 = -1.0
    best_cfg = (0.70, 0.50, 0.70)
    best_metrics: Dict[str, Any] = {}

    for del_t in (0.60, 0.70, 0.80, 0.85, 0.90):
        for ins_t in (0.45, 0.55, 0.65, 0.75):
            for dup_t in np.linspace(0.45, 0.95, 26):
                preds = predict_hybrid(valid_rows, del_t, ins_t, float(dup_t))
                m = compute_metrics(preds, targets, num_classes=4)
                if m["macro_f1"] > best_f1:
                    best_f1 = m["macro_f1"]
                    best_cfg = (del_t, ins_t, round(float(dup_t), 4))
                    best_metrics = m

    return best_cfg[0], best_cfg[1], best_cfg[2], best_metrics


def confusion_matrix(preds: List[int], targets: List[int], n: int = 4) -> List[List[int]]:
    cm = [[0] * n for _ in range(n)]
    for p, t in zip(preds, targets):
        cm[t][p] += 1
    return cm


def main() -> None:
    p = argparse.ArgumentParser()
    p.add_argument(
        "--ckpt-dir",
        type=Path,
        default=Path(__file__).resolve().parent / "checkpoints" / "swin3d_surveillance",
    )
    p.add_argument("--checkpoint", type=str, default="best.pt")
    p.add_argument("--stride", type=int, default=16)
    p.add_argument("--max-windows", type=int, default=20)
    args = p.parse_args()

    device = torch.device("cuda" if torch.cuda.is_available() else "cpu")
    ckpt_path = args.ckpt_dir / args.checkpoint
    manifest_path = args.ckpt_dir / "split_manifest.json"

    print(f"[INFO] Loading checkpoint: {ckpt_path} on {device}")
    ckpt = torch.load(ckpt_path, map_location=device, weights_only=True)
    clip_len = int(ckpt.get("clip_len", 16))
    frame_size = int(ckpt.get("frame_size", 160))

    model = build_model(num_classes=4)
    model.load_state_dict(ckpt["model_state_dict"])
    model.to(device).eval()

    splits = json.loads(manifest_path.read_text(encoding="utf-8"))

    print(f"\n[STEP 1] Sliding-window Swin3D + Motion-Residual on VAL ({len(splits['val'])} clips)...")
    val_rows, _ = analyze_split(
        model, splits["val"], device, clip_len=clip_len, stride=args.stride, frame_size=frame_size, max_windows=args.max_windows
    )
    del_t, ins_t, dup_t, val_hybrid_metrics = calibrate_thresholds_on_val(val_rows)
    print(f"[VAL CALIBRATED] del_thresh={del_t}, ins_thresh={ins_t}, dup_thresh={dup_t}")
    print(f"[VAL HYBRID] {val_hybrid_metrics}")

    print(f"\n[STEP 2] Sliding-window Swin3D + Motion-Residual on UNTOUCHED TEST ({len(splits['test'])} clips)...")
    test_rows, test_ms = analyze_split(
        model, splits["test"], device, clip_len=clip_len, stride=args.stride, frame_size=frame_size, max_windows=args.max_windows
    )
    valid_test = [r for r in test_rows if not r["corrupt"]]
    corrupt_count = len(test_rows) - len(valid_test)
    targets = [r["label"] for r in valid_test]

    single_preds = [r["single_pred"] for r in valid_test]
    single_metrics = compute_metrics(single_preds, targets, num_classes=4)

    hybrid_preds = predict_hybrid(valid_test, del_t, ins_t, dup_t)
    hybrid_metrics = compute_metrics(hybrid_preds, targets, num_classes=4)
    hybrid_cm = confusion_matrix(hybrid_preds, targets, n=4)

    report = {
        "checkpoint": str(ckpt_path),
        "epoch": ckpt.get("epoch"),
        "device": torch.cuda.get_device_name(0) if device.type == "cuda" else "cpu",
        "gpu_ms_per_16frame_window": round(test_ms, 2),
        "calibrated_thresholds_from_val": {
            "del_thresh": del_t,
            "ins_thresh": ins_t,
            "dup_thresh": dup_t,
        },
        "val_hybrid_metrics": val_hybrid_metrics,
        "test_clips_evaluated": len(valid_test),
        "test_corrupt_skipped": corrupt_count,
        "test_single_window_baseline": single_metrics,
        "test_hybrid_motion_residual": hybrid_metrics,
        "test_hybrid_confusion_matrix": {
            "labels": CLASS_NAMES,
            "rows_are_true_cols_are_pred": hybrid_cm,
        },
    }

    out_path = args.ckpt_dir / "test_eval_report.json"
    out_path.write_text(json.dumps(report, indent=2), encoding="utf-8")

    print("\n================ FINAL UNTOUCHED TEST SET RESULTS ================")
    print(f"GPU Latency: {test_ms:.2f} ms / 16-frame window (Budget: 266.67 ms)")
    print(f"Test Clips : {len(valid_test)} valid ({corrupt_count} corrupt skipped)")
    print(f"Baseline (Single Window)          : {single_metrics}")
    print(f"Hybrid (+ Motion-Residual Replay) : {hybrid_metrics}")
    print("Confusion Matrix (rows=True, cols=Pred):", CLASS_NAMES)
    for cname, row in zip(CLASS_NAMES, hybrid_cm):
        print(f"  {cname:11s}: {row}")
    print(f"Saved report -> {out_path}")


if __name__ == "__main__":
    main()
