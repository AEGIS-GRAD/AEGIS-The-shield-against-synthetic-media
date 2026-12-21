"""
engine/benchmark/profile_edge_hardware.py
=========================================
Edge Hardware Profiler for Live Surveillance Path (Video Swin-Tiny + Streaming rPPG).

All synthetic noise frame generators (`np.random.randn`, `np.random.randint`),
hardcoded EER constants (`expected_eer: 0.052 / 0.055`), and fallback memory/EER
defaults (`256.0 MB`, `0.05`) have been removed (`M3-L5` remediation):
  - Latency, throughput, and resident memory are measured directly on real decoded
    video frames from `web/public/sample_videos/authentic_feed.mp4` (or `--sample-video`).
  - Equal Error Rate (EER) is computed directly from measured per-window scores in
    `eval/reports/surveillance_benchmark_windows.csv` (or `--scores-csv`).
  - Missing sample videos, missing score CSVs, missing ONNX checkpoints, or missing
    `psutil`/`cv2`/`onnxruntime` dependencies fail closed with `EdgeProfilingDataError`.
"""

from __future__ import annotations

import argparse
import csv
import json
import logging
import os
import sys
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

import numpy as np

try:
    import cv2
    HAS_CV2 = True
except ImportError:
    cv2 = None
    HAS_CV2 = False

try:
    import psutil
    HAS_PSUTIL = True
except ImportError:
    psutil = None
    HAS_PSUTIL = False

try:
    import onnxruntime as ort
    HAS_ORT = True
except ImportError:
    ort = None
    HAS_ORT = False

REPO_ROOT = Path(__file__).resolve().parents[2]
ENGINE_DIR = Path(__file__).resolve().parents[1]

for p in [str(REPO_ROOT), str(ENGINE_DIR)]:
    if p not in sys.path:
        sys.path.insert(0, p)

FP32_ONNX_PATH = ENGINE_DIR / "edge_model" / "swin3d_t_surveillance_fp32.onnx"
INT8_ONNX_PATH = ENGINE_DIR / "edge_model" / "swin3d_t_surveillance_int8.onnx"
DEFAULT_SAMPLE_VIDEO = REPO_ROOT / "web" / "public" / "sample_videos" / "authentic_feed.mp4"
DEFAULT_SCORES_CSV = REPO_ROOT / "eval" / "reports" / "surveillance_benchmark_windows.csv"
DEFAULT_OUTPUT_CSV = REPO_ROOT / "engine" / "benchmark" / "results_edge_profiling.csv"
DEFAULT_BATCH_CSV = REPO_ROOT / "engine" / "benchmark" / "results_edge_batch_profiling.csv"
DEFAULT_OUTPUT_JSON = REPO_ROOT / "engine" / "benchmark" / "results_edge_profiling.json"

CLIP_LEN = 16
FRAME_SIZE = 160

from engine.edge_model.streaming_rppg import StreamingRppgDetector

logger = logging.getLogger(__name__)

# Target real-time budget for 16-frame window at stride 8, 30 FPS:
# 8 frames stride / 30 FPS = 266.67 ms
WINDOW_DURATION_MS = (8.0 / 30.0) * 1000.0

_IMAGENET_MEAN = np.array([0.485, 0.456, 0.406], dtype=np.float32).reshape(1, 3, 1, 1)
_IMAGENET_STD = np.array([0.229, 0.224, 0.225], dtype=np.float32).reshape(1, 3, 1, 1)


class EdgeProfilingDataError(ValueError):
    """Fail-closed exception raised when required measured edge profiling inputs are missing."""


def _rel_repo_path(path: Path) -> str:
    try:
        return path.resolve().relative_to(REPO_ROOT.resolve()).as_posix()
    except ValueError:
        return path.as_posix()


def is_jetson_hardware() -> bool:
    """Checks if currently running on a physical NVIDIA Jetson platform."""
    tegra_release = Path("/etc/nv_tegra_release")
    model_file = Path("/proc/device-tree/model")
    if tegra_release.exists():
        return True
    if model_file.exists():
        try:
            content = model_file.read_text().lower()
            if "jetson" in content or "tegra" in content:
                return True
        except Exception:
            pass
    return False


def get_current_memory_mb() -> float:
    """Returns the process resident memory in megabytes. Fails closed if psutil is unavailable."""
    if not HAS_PSUTIL or psutil is None:
        raise EdgeProfilingDataError(
            "psutil is required to measure resident RAM; refusing to emit a hardcoded fallback."
        )
    process = psutil.Process(os.getpid())
    return float(process.memory_info().rss / (1024 * 1024))


def compute_eer(y_true: np.ndarray, y_scores: np.ndarray) -> float:
    """
    Computes Equal Error Rate (EER) between authentic (0) and synthetic/tampered (1) scores.
    Fails closed with `EdgeProfilingDataError` if inputs are empty, mismatched, or single-class.
    """
    yt = np.asarray(y_true, dtype=np.int32).ravel()
    ys = np.asarray(y_scores, dtype=np.float64).ravel()
    if len(yt) == 0 or len(yt) != len(ys):
        raise EdgeProfilingDataError(
            f"compute_eer requires non-empty matching arrays (got len(y_true)={len(yt)}, len(y_scores)={len(ys)})."
        )
    if np.any(np.isnan(ys)):
        raise EdgeProfilingDataError("compute_eer received NaN score values.")
    if set(np.unique(yt).tolist()) != {0, 1}:
        raise EdgeProfilingDataError(
            f"compute_eer requires both authentic (0) and tampered (1) classes; got {sorted(set(yt.tolist()))}."
        )

    thresholds = np.linspace(0.0, 1.0, 1001)
    neg_mask = yt == 0
    pos_mask = yt == 1
    n_neg = int(np.sum(neg_mask))
    n_pos = int(np.sum(pos_mask))

    far_list = []
    frr_list = []
    for th in thresholds:
        preds = (ys >= th).astype(int)
        fp = int(np.sum(preds[neg_mask] == 1))
        fn = int(np.sum(preds[pos_mask] == 0))
        far_list.append(fp / n_neg)
        frr_list.append(fn / n_pos)

    far_arr = np.asarray(far_list, dtype=np.float64)
    frr_arr = np.asarray(frr_list, dtype=np.float64)
    idx = int(np.argmin(np.abs(far_arr - frr_arr)))
    return float((far_arr[idx] + frr_arr[idx]) / 2.0)


def load_measured_eer_from_csv(
    scores_csv: Path = DEFAULT_SCORES_CSV,
) -> Dict[str, Any]:
    """
    Computes measured surveillance EER strictly from raw per-window benchmark CSV outputs.
    Fails closed if `scores_csv` is missing, empty, or lacks required columns.
    """
    csv_path = Path(scores_csv)
    if not csv_path.is_file():
        raise EdgeProfilingDataError(
            f"Measured surveillance window scores CSV not found at {csv_path}. "
            "Run `python eval/scripts/benchmark_surveillance_pipeline.py` first; "
            "hardcoded EER constants have been removed (M3-L5)."
        )

    with csv_path.open("r", encoding="utf-8", newline="") as handle:
        reader = csv.DictReader(handle)
        fieldnames = list(reader.fieldnames or [])
        rows = list(reader)

    if not rows:
        raise EdgeProfilingDataError(f"Measured surveillance window scores CSV is empty: {csv_path}")

    required_cols = {"label", "combined_score", "ai_score", "window_has_tampered_frame"}
    missing_cols = sorted(required_cols - set(fieldnames))
    if missing_cols:
        raise EdgeProfilingDataError(
            f"{csv_path} is missing required columns {missing_cols} (found {fieldnames})."
        )

    y_stream = np.asarray([int(r["label"]) for r in rows], dtype=np.int32)
    combined_scores = np.asarray([float(r["combined_score"]) for r in rows], dtype=np.float64)
    fused_eer = compute_eer(y_stream, combined_scores)

    y_win = np.asarray([int(r["window_has_tampered_frame"]) for r in rows], dtype=np.int32)
    ai_scores = np.asarray([float(r["ai_score"]) for r in rows], dtype=np.float64)
    spatial_ai_eer = compute_eer(y_win, ai_scores)

    return {
        "source_scores_csv": _rel_repo_path(csv_path),
        "n_eval_windows": len(rows),
        "fused_eer": round(fused_eer, 4),
        "spatial_ai_eer": round(spatial_ai_eer, 4),
    }


def load_real_video_frames(
    video_path: Path = DEFAULT_SAMPLE_VIDEO,
    max_frames: int = 160,
    min_frames: int = CLIP_LEN,
) -> List[np.ndarray]:
    """
    Decodes real BGR video frames from a committed video file for deterministic profiling.
    Fails closed if OpenCV or the video file is unavailable or shorter than `min_frames`.
    """
    if not HAS_CV2 or cv2 is None:
        raise EdgeProfilingDataError("opencv-python is required to decode real video frames.")
    vpath = Path(video_path)
    if not vpath.is_file():
        raise EdgeProfilingDataError(
            f"Sample video for edge hardware profiling not found at {vpath}."
        )

    cap = cv2.VideoCapture(str(vpath))
    if not cap.isOpened():
        raise EdgeProfilingDataError(f"Failed to open sample video: {vpath}")

    frames: List[np.ndarray] = []
    try:
        while len(frames) < max_frames:
            ok, frame = cap.read()
            if not ok or frame is None:
                break
            frames.append(frame)
    finally:
        cap.release()

    if len(frames) < min_frames:
        raise EdgeProfilingDataError(
            f"Sample video {vpath} yielded only {len(frames)} frames (< required {min_frames})."
        )
    return frames


class FusedVideoSwinSession:
    """
    ONNX Runtime session for Video Swin-Tiny (swin3d_t) with kernel fusion & graph optimizations.
    """
    def __init__(self, model_path: Path, enable_kernel_fusion: bool = True):
        if not HAS_ORT or ort is None:
            raise EdgeProfilingDataError("onnxruntime is required for edge hardware profiling.")
        if not Path(model_path).is_file():
            raise EdgeProfilingDataError(f"ONNX model checkpoint not found: {model_path}")

        self.model_path = Path(model_path)
        self.enable_kernel_fusion = enable_kernel_fusion
        sess_opt = ort.SessionOptions()
        if enable_kernel_fusion:
            sess_opt.graph_optimization_level = ort.GraphOptimizationLevel.ORT_ENABLE_ALL
            sess_opt.intra_op_num_threads = min(4, os.cpu_count() or 4)
            sess_opt.execution_mode = ort.ExecutionMode.ORT_SEQUENTIAL
        else:
            sess_opt.graph_optimization_level = ort.GraphOptimizationLevel.ORT_DISABLE_ALL
            sess_opt.intra_op_num_threads = 1

        self.session = ort.InferenceSession(str(model_path), sess_opt, providers=["CPUExecutionProvider"])
        self.input_name = self.session.get_inputs()[0].name
        self.output_name = self.session.get_outputs()[0].name

    def run_batch(self, batch_tensor: np.ndarray) -> np.ndarray:
        """Runs forward inference on (B, 3, 16, 160, 160) float32 tensor -> (B,) P(tampered)."""
        outputs = self.session.run([self.output_name], {self.input_name: batch_tensor})[0]
        exp_logits = np.exp(outputs - np.max(outputs, axis=1, keepdims=True))
        probs = exp_logits / np.sum(exp_logits, axis=1, keepdims=True)
        return 1.0 - probs[:, 0]


def fused_preprocess_frames(bgr_frames: Sequence[np.ndarray]) -> np.ndarray:
    """
    Vectorized full-scene BGR->RGB + Resize (160x160) + ImageNet Normalization
    packed as a single spatiotemporal clip tensor (1, 3, T, 160, 160).
    """
    t = len(bgr_frames)
    if t == 0:
        raise EdgeProfilingDataError("fused_preprocess_frames received an empty frame sequence.")
    frames_chw = np.empty((t, 3, FRAME_SIZE, FRAME_SIZE), dtype=np.float32)
    for i, frame in enumerate(bgr_frames):
        if HAS_CV2 and cv2 is not None:
            resized = cv2.resize(frame, (FRAME_SIZE, FRAME_SIZE))
            rgb = cv2.cvtColor(resized, cv2.COLOR_BGR2RGB)
        else:
            h, w = frame.shape[:2]
            y_idx = np.linspace(0, h - 1, FRAME_SIZE).astype(int)
            x_idx = np.linspace(0, w - 1, FRAME_SIZE).astype(int)
            resized = frame[y_idx[:, None], x_idx]
            rgb = resized[..., ::-1]
        chw = rgb.astype(np.float32).transpose(2, 0, 1) / 255.0
        frames_chw[i] = chw

    frames_chw = (frames_chw - _IMAGENET_MEAN) / _IMAGENET_STD
    return np.transpose(frames_chw, (1, 0, 2, 3))[None, ...].astype(np.float32, copy=False)


def _build_real_batch_tensor(frames: Sequence[np.ndarray], batch_size: int) -> np.ndarray:
    """Constructs a (B, 3, CLIP_LEN, FRAME_SIZE, FRAME_SIZE) tensor from real video windows."""
    if len(frames) < CLIP_LEN:
        raise EdgeProfilingDataError(
            f"Need at least {CLIP_LEN} real frames to build clip batch; got {len(frames)}."
        )
    max_start = len(frames) - CLIP_LEN
    clips = []
    for b_idx in range(batch_size):
        start = (b_idx * 4) % (max_start + 1) if max_start > 0 else 0
        clips.append(fused_preprocess_frames(frames[start : start + CLIP_LEN]))
    return np.concatenate(clips, axis=0)


def profile_batch_inference(
    session: FusedVideoSwinSession,
    batch_size: int,
    num_warmup: int = 1,
    num_runs: int = 3,
    frames: Optional[Sequence[np.ndarray]] = None,
    sample_video: Path = DEFAULT_SAMPLE_VIDEO,
) -> Dict[str, float]:
    """
    Profiles Video Swin-Tiny inference latency on real decoded video clips at batch size B.
    """
    real_frames = list(frames) if frames is not None else load_real_video_frames(sample_video)
    real_batch = _build_real_batch_tensor(real_frames, batch_size=batch_size)

    for _ in range(num_warmup):
        session.run_batch(real_batch)

    latencies_ms = []
    for _ in range(num_runs):
        t0 = time.perf_counter()
        session.run_batch(real_batch)
        t1 = time.perf_counter()
        latencies_ms.append((t1 - t0) * 1000.0)

    lat_arr = np.asarray(latencies_ms, dtype=np.float64)
    p50 = float(np.percentile(lat_arr, 50))
    p90 = float(np.percentile(lat_arr, 90))
    p95 = float(np.percentile(lat_arr, 95))
    mean_lat = float(np.mean(lat_arr))
    throughput_fps = float((batch_size * CLIP_LEN) / (mean_lat / 1000.0))

    return {
        "batch_size": batch_size,
        "p50_ms": round(p50, 2),
        "p90_ms": round(p90, 2),
        "p95_ms": round(p95, 2),
        "mean_ms": round(mean_lat, 2),
        "throughput_fps": round(throughput_fps, 1),
        "latency_per_frame_ms": round(mean_lat / (batch_size * CLIP_LEN), 2),
    }


def profile_live_pipeline_window(
    session: FusedVideoSwinSession,
    rppg_detector: StreamingRppgDetector,
    window_size: int = 16,
    stride: int = 8,
    fps: float = 30.0,
    num_runs: int = 5,
    frames: Optional[Sequence[np.ndarray]] = None,
    sample_video: Path = DEFAULT_SAMPLE_VIDEO,
) -> Dict[str, Any]:
    """
    Profiles the operational sliding-window stride on real decoded video frames:
    Every stride (8 frames @ 30 FPS = 266.67 ms temporal stride), a 16-frame window
    is evaluated by Video Swin-Tiny + streaming rPPG.
    """
    real_frames = list(frames) if frames is not None else load_real_video_frames(
        sample_video, min_frames=window_size
    )
    if len(real_frames) < window_size:
        raise EdgeProfilingDataError(
            f"profile_live_pipeline_window requires >= {window_size} real frames; got {len(real_frames)}."
        )

    stride_duration_ms = (stride / fps) * 1000.0
    latencies_ms: List[float] = []
    spatial_latencies_ms: List[float] = []
    rppg_latencies_ms: List[float] = []
    mem_peak = get_current_memory_mb()

    # Warmup on first real window
    warmup_tensor = fused_preprocess_frames(real_frames[:window_size])
    session.run_batch(warmup_tensor)

    max_start = len(real_frames) - window_size
    for run_idx in range(num_runs):
        start_idx = (run_idx * stride) % (max_start + 1) if max_start > 0 else 0
        window_frames = real_frames[start_idx : start_idx + window_size]

        t0 = time.perf_counter()

        # 1. Spatial inference on 16-frame window
        t_spat_0 = time.perf_counter()
        batch_tensor = fused_preprocess_frames(window_frames)
        spatial_scores = session.run_batch(batch_tensor)
        spatial_score = float(np.mean(spatial_scores))
        t_spat_1 = time.perf_counter()
        spatial_latencies_ms.append((t_spat_1 - t_spat_0) * 1000.0)

        # 2. Streaming rPPG update on incoming stride frames
        t_rppg_0 = time.perf_counter()
        rppg_res: Dict[str, Any] = {}
        for frame in window_frames[:stride]:
            mean_rgb = np.mean(frame[:, :, ::-1], axis=(0, 1))
            rppg_res = rppg_detector.process_frame(mean_rgb=mean_rgb, face_detected=True)
        rppg_raw = rppg_res.get("score")
        t_rppg_1 = time.perf_counter()
        rppg_latencies_ms.append((t_rppg_1 - t_rppg_0) * 1000.0)

        # 3. Score fusion (exclude neutral warming_up None score)
        if rppg_raw is not None:
            _ = 0.6 * spatial_score + 0.4 * float(rppg_raw)
        else:
            _ = spatial_score

        t1 = time.perf_counter()
        latencies_ms.append((t1 - t0) * 1000.0)
        mem_peak = max(mem_peak, get_current_memory_mb())

    lat_arr = np.asarray(latencies_ms, dtype=np.float64)
    p50 = float(np.percentile(lat_arr, 50))
    p90 = float(np.percentile(lat_arr, 90))
    p95 = float(np.percentile(lat_arr, 95))
    mean_lat = float(np.mean(lat_arr))
    rtr = mean_lat / stride_duration_ms

    return {
        "window_size": window_size,
        "stride": stride,
        "stride_budget_ms": round(stride_duration_ms, 2),
        "mean_window_latency_ms": round(mean_lat, 2),
        "p50_window_latency_ms": round(p50, 2),
        "p90_window_latency_ms": round(p90, 2),
        "p95_window_latency_ms": round(p95, 2),
        "spatial_mean_ms": round(float(np.mean(spatial_latencies_ms)), 2),
        "rppg_mean_ms": round(float(np.mean(rppg_latencies_ms)), 2),
        "realtime_ratio": round(rtr, 4),
        "realtime_pass": bool(rtr <= 1.0),
        "peak_ram_mb": round(mem_peak, 2),
    }


def run_full_edge_profiling_suite(
    sample_video: Path = DEFAULT_SAMPLE_VIDEO,
    scores_csv: Path = DEFAULT_SCORES_CSV,
    batch_sizes: Sequence[int] = (1, 2, 4, 8, 16),
    num_runs: int = 3,
) -> Dict[str, Any]:
    """
    Executes multi-dimensional profiling sweep on real video frames and measured CSV scores.
    Fails closed if `sample_video`, `scores_csv`, or all ONNX checkpoints are missing.
    """
    if not batch_sizes:
        raise EdgeProfilingDataError("batch_sizes must be non-empty.")

    real_frames = load_real_video_frames(sample_video)
    eer_metrics = load_measured_eer_from_csv(scores_csv)
    sample_video_rel = _rel_repo_path(Path(sample_video))

    is_jetson = is_jetson_hardware()
    mode_label = "[HARDWARE: NVIDIA JETSON]" if is_jetson else "[EMULATION - HOST CPU]"

    results: Dict[str, Any] = {
        "hardware_mode": mode_label,
        "is_emulation": not is_jetson,
        "timestamp": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "source_sample_video": sample_video_rel,
        "source_scores_csv": eer_metrics["source_scores_csv"],
        "n_eval_windows": eer_metrics["n_eval_windows"],
        "configurations": {},
        "pareto_table": [],
        "batch_table": [],
    }

    candidate_configs = [
        {
            "name": "Video Swin-Tiny FP32 (Baseline)",
            "model_path": FP32_ONNX_PATH,
            "kernel_fusion": False,
            "int8": False,
            "optional": True,
        },
        {
            "name": "Video Swin-Tiny INT8 (Quantized)",
            "model_path": INT8_ONNX_PATH,
            "kernel_fusion": False,
            "int8": True,
            "optional": False,
        },
        {
            "name": "Video Swin-Tiny INT8 + Kernel Fusion (Optimized)",
            "model_path": INT8_ONNX_PATH,
            "kernel_fusion": True,
            "int8": True,
            "optional": False,
        },
    ]

    for cfg in candidate_configs:
        cfg_name = cfg["name"]
        model_path = Path(cfg["model_path"])
        fusion = bool(cfg["kernel_fusion"])

        if not model_path.is_file():
            if cfg["optional"]:
                logger.info("Optional FP32 checkpoint %s not present on disk; omitting unmeasured row.", model_path)
                continue
            raise EdgeProfilingDataError(f"Required ONNX checkpoint missing: {model_path}")

        session = FusedVideoSwinSession(model_path=model_path, enable_kernel_fusion=fusion)
        batch_results = []
        for b in batch_sizes:
            b_res = profile_batch_inference(
                session,
                batch_size=int(b),
                num_warmup=1,
                num_runs=num_runs,
                frames=real_frames,
            )
            batch_results.append(b_res)
            results["batch_table"].append(
                {
                    "configuration": cfg_name,
                    "precision": "INT8" if cfg["int8"] else "FP32",
                    "kernel_fusion": "Enabled" if fusion else "Disabled",
                    **b_res,
                    "source_sample_video": sample_video_rel,
                }
            )

        rppg = StreamingRppgDetector(fps=30.0, window_seconds=4.0)
        pipeline_res = profile_live_pipeline_window(
            session,
            rppg,
            window_size=CLIP_LEN,
            num_runs=num_runs,
            frames=real_frames,
        )

        results["configurations"][cfg_name] = {
            "model_checkpoint": _rel_repo_path(model_path),
            "batch_profiling": batch_results,
            "pipeline_profiling": pipeline_res,
            "fused_eer": eer_metrics["fused_eer"],
            "spatial_ai_eer": eer_metrics["spatial_ai_eer"],
            "source_scores_csv": eer_metrics["source_scores_csv"],
            "n_eval_windows": eer_metrics["n_eval_windows"],
        }

        b1_row = next((r for r in batch_results if r["batch_size"] == 1), batch_results[0])
        max_b_row = max(batch_results, key=lambda r: r["batch_size"])
        peak_thru = max(r["throughput_fps"] for r in batch_results)

        results["pareto_table"].append(
            {
                "configuration": cfg_name,
                "precision": "INT8" if cfg["int8"] else "FP32",
                "kernel_fusion": "Enabled" if fusion else "Disabled",
                "latency_b1_ms": b1_row["mean_ms"],
                "window_16f_ms": pipeline_res["mean_window_latency_ms"],
                "p50_window_ms": pipeline_res["p50_window_latency_ms"],
                "p95_window_ms": pipeline_res["p95_window_latency_ms"],
                "spatial_mean_ms": pipeline_res["spatial_mean_ms"],
                "rppg_mean_ms": pipeline_res["rppg_mean_ms"],
                "realtime_ratio": pipeline_res["realtime_ratio"],
                "throughput_b16_fps": max_b_row["throughput_fps"],
                "peak_throughput_fps": peak_thru,
                "peak_ram_mb": pipeline_res["peak_ram_mb"],
                "eer": eer_metrics["fused_eer"],
                "spatial_ai_eer": eer_metrics["spatial_ai_eer"],
                "n_eval_windows": eer_metrics["n_eval_windows"],
                "status": "PASS (RTR <= 1.0)" if pipeline_res["realtime_pass"] else "FAIL (RTR > 1.0)",
                "emulation_tag": mode_label,
                "source_scores_csv": eer_metrics["source_scores_csv"],
                "source_sample_video": sample_video_rel,
            }
        )

    if not results["pareto_table"]:
        raise EdgeProfilingDataError("No ONNX configurations were profiled.")

    return results


def save_results(
    results: Dict[str, Any],
    output_csv: Path = DEFAULT_OUTPUT_CSV,
    output_json: Path = DEFAULT_OUTPUT_JSON,
    output_batch_csv: Path = DEFAULT_BATCH_CSV,
) -> None:
    """Exports structured benchmark outputs to CSV and JSON."""
    output_csv.parent.mkdir(parents=True, exist_ok=True)
    output_json.parent.mkdir(parents=True, exist_ok=True)
    output_batch_csv.parent.mkdir(parents=True, exist_ok=True)

    with output_json.open("w", encoding="utf-8") as handle:
        json.dump(results, handle, indent=2)

    pareto_rows = results.get("pareto_table", [])
    if not pareto_rows:
        raise EdgeProfilingDataError("Cannot export empty pareto_table.")
    with output_csv.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=list(pareto_rows[0].keys()))
        writer.writeheader()
        writer.writerows(pareto_rows)

    batch_rows = results.get("batch_table", [])
    if batch_rows:
        with output_batch_csv.open("w", newline="", encoding="utf-8") as handle:
            b_writer = csv.DictWriter(handle, fieldnames=list(batch_rows[0].keys()))
            b_writer.writeheader()
            b_writer.writerows(batch_rows)


def main() -> None:
    parser = argparse.ArgumentParser(description="Edge Hardware Profiling Suite for Live Path (CSV-backed).")
    parser.add_argument("--sample-video", type=Path, default=DEFAULT_SAMPLE_VIDEO)
    parser.add_argument("--scores-csv", type=Path, default=DEFAULT_SCORES_CSV)
    parser.add_argument("--output-csv", type=Path, default=DEFAULT_OUTPUT_CSV)
    parser.add_argument("--output-batch-csv", type=Path, default=DEFAULT_BATCH_CSV)
    parser.add_argument("--output-json", type=Path, default=DEFAULT_OUTPUT_JSON)
    parser.add_argument("--num-runs", type=int, default=3)
    args = parser.parse_args()

    print("Running Edge Hardware Profiling Suite on real decoded frames & measured window CSV...")
    res = run_full_edge_profiling_suite(
        sample_video=args.sample_video,
        scores_csv=args.scores_csv,
        num_runs=args.num_runs,
    )
    save_results(res, args.output_csv, args.output_json, args.output_batch_csv)

    print("\n================ EDGE HARDWARE PROFILING RESULTS ================")
    print(f"Hardware Environment: {res['hardware_mode']}")
    print(f"Sample Video Source:  {res['source_sample_video']}")
    print(f"EER Scores CSV:       {res['source_scores_csv']} (N={res['n_eval_windows']} windows)")
    print(f"Window Time Budget:   {WINDOW_DURATION_MS:.2f} ms (16 frames, stride 8 @ 30 FPS)\n")
    for row in res["pareto_table"]:
        print(f"[{row['configuration']}]")
        print(f"  Clip Latency (B=1):   {row['latency_b1_ms']} ms")
        print(f"  Window Latency (16F): {row['window_16f_ms']} ms (p95={row['p95_window_ms']} ms)")
        print(f"  Real-Time Ratio:      {row['realtime_ratio']} -> {row['status']}")
        print(f"  Throughput (B=16):    {row['throughput_b16_fps']} FPS (peak={row['peak_throughput_fps']} FPS)")
        print(f"  Fused Pipeline EER:   {row['eer']*100:.2f}% | Spatial AI EER: {row['spatial_ai_eer']*100:.2f}%")
        print(f"  Peak RAM:             {row['peak_ram_mb']} MB")
        print("-----------------------------------------------------------------")


if __name__ == "__main__":
    main()
