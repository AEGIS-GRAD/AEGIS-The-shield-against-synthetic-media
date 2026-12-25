
"""
eval/scripts/run_video_checkpoint_inference.py
==============================================
Runs REAL per-video inference for the original and frozen EfficientNet-B0
checkpoints across target cross-dataset manifests. Never fabricates scores:
missing datasets are recorded as UNOBTAINED in dataset_access_status.json.
"""

from __future__ import annotations

import argparse
import csv
import importlib.util
import json
import sys
from pathlib import Path
from typing import Any, Callable, Dict, List

import torch

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
VC_DIR = REPO_ROOT / "detectors" / "video-classifier"
for _p in (str(REPO_ROOT), str(VC_DIR)):
    if _p not in sys.path:
        sys.path.insert(0, _p)


def _load_vc_module(module_name: str, file_path: Path) -> Any:
    spec = importlib.util.spec_from_file_location(module_name, file_path)
    if spec is None or spec.loader is None:
        raise ImportError(f"Could not load module '{module_name}' from {file_path}")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


_vc_infer = _load_vc_module("vc_infer", VC_DIR / "infer.py")
_vc_preprocess = _load_vc_module("vc_preprocess", VC_DIR / "preprocess.py")

load_model: Callable[..., Any] = _vc_infer.load_model
predict_frame: Callable[..., float] = _vc_infer.predict_frame
VideoPreprocessor: Any = _vc_preprocess.VideoPreprocessor

CHECKPOINTS: Dict[str, Path] = {
    "original_ffpp_v1.0": VC_DIR / "models" / "ffpp_legacy_baseline" / "efficientnet_b0_ffpp_finetuned.pth",
    "baseline_2.0.0_df40": VC_DIR / "models" / "efficientnet_b0_df40_finetuned.pth",
    "finetuned_2.1.0_hardneg": VC_DIR / "models" / "efficientnet_b0_df40_hardneg_v2.1.pth",
}

TARGET_MANIFESTS: Dict[str, Path] = {
    "Celeb-DF-v2": REPO_ROOT / "eval" / "manifests" / "manifest_celeb_df_v2.csv",
    "Wild-Deepfake": REPO_ROOT / "eval" / "manifests" / "manifest_wild_deepfake.csv",
    "DF40-LOMO": REPO_ROOT / "eval" / "manifests" / "manifest_df40_lomo.csv",
    "Deepfake-Eval-2024": REPO_ROOT / "eval" / "manifests" / "manifest_deepfake_eval_2024.csv",
}


def check_manifest_availability(manifest_path: Path, data_root: Path) -> tuple[bool, int, int]:
    if not manifest_path.is_file():
        return False, 0, 0
    with manifest_path.open("r", encoding="utf-8", newline="") as f:
        rows = list(csv.DictReader(f))
    found = sum(1 for r in rows if (data_root / r["path"]).is_file())
    return found > 0, found, len(rows)


def run_inference(
    data_root: Path,
    output_csv: Path,
    status_json: Path,
    sample_frames: int = 8,
    device: str = "cpu",
) -> None:
    access_status: Dict[str, dict] = {}
    output_rows: List[dict] = []

    preprocessor = VideoPreprocessor(device=device)

    for ds_name, m_path in TARGET_MANIFESTS.items():
        available, found, total = check_manifest_availability(m_path, data_root)
        if not available:
            access_status[ds_name] = {
                "status": "UNOBTAINED",
                "manifest": str(m_path.relative_to(REPO_ROOT).as_posix()),
                "files_found": found,
                "manifest_rows": total,
                "reason": "Raw video files not present locally; flagged UNOBTAINED (not simulated).",
            }
            continue

        access_status[ds_name] = {
            "status": "MEASURED",
            "manifest": str(m_path.relative_to(REPO_ROOT).as_posix()),
            "files_found": found,
            "manifest_rows": total,
        }
        with m_path.open("r", encoding="utf-8", newline="") as f:
            rows = list(csv.DictReader(f))

        for tag, ckpt_path in CHECKPOINTS.items():
            if not ckpt_path.is_file():
                continue
            model = load_model(checkpoint_path=ckpt_path, device=device)
            for row in rows:
                vid_path = data_root / row["path"]
                if not vid_path.is_file():
                    continue
                tensors = preprocessor.preprocess_video(vid_path, sample_n=sample_frames)
                if not tensors:
                    continue
                probs = [predict_frame(model, t, device=device) for t in tensors]
                mean_prob = float(sum(probs) / len(probs))
                output_rows.append({
                    "model_tag": tag,
                    "dataset": ds_name,
                    "is_seen": row.get("is_seen", "false"),
                    "video_id": row.get("sample_id", vid_path.stem),
                    "identity": row.get("identity", "unknown"),
                    "source_video_id": row.get("source_video_id", "unknown"),
                    "method": row.get("method", "unknown"),
                    "label": 1 if str(row.get("label", "")).lower() in ("1", "fake") else 0,
                    "n_frames": len(tensors),
                    "mean_prob": round(mean_prob, 6),
                    "condition": "nominal",
                })

    status_json.parent.mkdir(parents=True, exist_ok=True)
    status_json.write_text(json.dumps(access_status, indent=2), encoding="utf-8")

    if output_rows:
        output_csv.parent.mkdir(parents=True, exist_ok=True)
        with output_csv.open("w", encoding="utf-8", newline="") as f:
            writer = csv.DictWriter(f, fieldnames=list(output_rows[0].keys()))
            writer.writeheader()
            writer.writerows(output_rows)
        print(f"Wrote {len(output_rows)} measured predictions to {output_csv}")
    else:
        print(f"No external raw videos staged under {data_root}; logged UNOBTAINED status to {status_json}")


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("--data-root", type=Path, default=REPO_ROOT)
    p.add_argument("--output-csv", type=Path, default=REPO_ROOT / "eval" / "reports" / "external_video_predictions.csv")
    p.add_argument("--status-json", type=Path, default=REPO_ROOT / "eval" / "reports" / "video_dataset_access_status.json")
    p.add_argument("--device", default="cuda" if torch.cuda.is_available() else "cpu")
    args = p.parse_args()
    run_inference(args.data_root, args.output_csv, args.status_json, device=args.device)