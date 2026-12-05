"""Measures before/after AUC and recall on a held-out slice for 1.3x crop alignment (M3-L8)."""

from __future__ import annotations

import argparse
import csv
import importlib.util
import json
import sys
from pathlib import Path

import cv2
import numpy as np
import torch
from sklearn.metrics import roc_auc_score

REPO_ROOT = Path(__file__).resolve().parents[2]
VC_DIR = REPO_ROOT / "detectors" / "video-classifier"
for p in (str(REPO_ROOT), str(VC_DIR)):
    if p not in sys.path:
        sys.path.insert(0, p)

_infer_spec = importlib.util.spec_from_file_location("vc_infer", VC_DIR / "infer.py")
assert _infer_spec is not None and _infer_spec.loader is not None
_infer_mod = importlib.util.module_from_spec(_infer_spec)
_infer_spec.loader.exec_module(_infer_mod)
load_model = _infer_mod.load_model
predict_frame = _infer_mod.predict_frame
from shared.video_preprocessing import (
    create_face_detector,
    detect_and_crop_face,
    preprocess_face_frame,
)

MEAN = np.array([0.485, 0.456, 0.406], dtype=np.float32).reshape(1, 1, 3)
STD = np.array([0.229, 0.224, 0.225], dtype=np.float32).reshape(1, 1, 3)


def preprocess_legacy_tight(frame_rgb: np.ndarray, detector) -> torch.Tensor:
    """Old inference behavior: margin=1.0, INTER_LINEAR directly to 224x224."""
    crop = detect_and_crop_face(frame_rgb, detector=detector, margin=1.0)
    resized = cv2.resize(crop, (224, 224), interpolation=cv2.INTER_LINEAR)
    norm = (resized.astype(np.float32) / 255.0 - MEAN) / STD
    return torch.from_numpy(np.ascontiguousarray(norm.transpose(2, 0, 1), dtype=np.float32))


def evaluate_slice(manifest_csv: Path, max_samples: int = 500, threshold: float = 0.5):
    model = load_model()
    detector = create_face_detector()

    rows = []
    with open(manifest_csv, "r", encoding="utf-8") as fh:
        for row in csv.DictReader(fh):
            rows.append(row)
            if len(rows) >= max_samples:
                break

    y_true, scores_before, scores_after = [], [], []
    for row in rows:
        bgr = cv2.imread(row["path"], cv2.IMREAD_COLOR)
        if bgr is None:
            continue
        rgb = cv2.cvtColor(bgr, cv2.COLOR_BGR2RGB)
        y_true.append(int(row["label"]))

        t_before = preprocess_legacy_tight(rgb, detector)
        t_after = preprocess_face_frame(rgb, input_format="RGB", detector=detector, return_tensor=True)

        scores_before.append(predict_frame(model, t_before))
        scores_after.append(predict_frame(model, t_after))

    y = np.array(y_true)
    sb = np.array(scores_before)
    sa = np.array(scores_after)

    def _metrics(scores: np.ndarray):
        auc = float(roc_auc_score(y, scores))
        fake_mask = y == 1
        recall = float(np.mean(scores[fake_mask] >= threshold))
        return {"auc": round(auc, 4), "recall_at_threshold": round(recall, 4)}

    report = {
        "n_samples": len(y_true),
        "threshold": threshold,
        "before_tight_crop": _metrics(sb),
        "after_aligned_1_3x": _metrics(sa),
    }
    print(json.dumps(report, indent=2))
    return report


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--manifest", type=Path, required=True, help="CSV with path,label columns")
    parser.add_argument("--max-samples", type=int, default=500)
    parser.add_argument("--threshold", type=float, default=0.5)
    args = parser.parse_args()
    evaluate_slice(args.manifest, args.max_samples, args.threshold)