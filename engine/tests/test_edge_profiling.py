"""
engine/tests/test_edge_profiling.py
===================================
Unit and Integration Tests for Edge Hardware Profiler & Fail-Closed CSV Traceability (M3-L5).

Verifies:
1. Environment detection & emulation tagging.
2. Exact EER calculation and fail-closed behaviour on empty or single-class inputs.
3. Measured EER loading from `eval/reports/surveillance_benchmark_windows.csv` and fail-closed errors when missing.
4. Real video frame loading from `web/public/sample_videos/authentic_feed.mp4` and fail-closed errors when missing.
5. Batch and sliding-window profiling on real decoded frames.
"""

from __future__ import annotations

from pathlib import Path
import numpy as np
import pytest

from engine.benchmark.profile_edge_hardware import (
    CLIP_LEN,
    DEFAULT_SAMPLE_VIDEO,
    DEFAULT_SCORES_CSV,
    EdgeProfilingDataError,
    FRAME_SIZE,
    FusedVideoSwinSession,
    INT8_ONNX_PATH,
    WINDOW_DURATION_MS,
    compute_eer,
    fused_preprocess_frames,
    is_jetson_hardware,
    load_measured_eer_from_csv,
    load_real_video_frames,
    profile_batch_inference,
    profile_live_pipeline_window,
)
from engine.edge_model.streaming_rppg import StreamingRppgDetector


def test_is_jetson_hardware_detection():
    """Verify hardware probe returns boolean without raising errors."""
    is_jetson = is_jetson_hardware()
    assert isinstance(is_jetson, bool)


def test_compute_eer_exact_and_fail_closed():
    """Verify EER calculation on separable/random scores and fail-closed errors on invalid inputs."""
    y_true = np.array([0] * 50 + [1] * 50)
    y_scores_clean = np.array([0.1] * 50 + [0.9] * 50)
    eer_clean = compute_eer(y_true, y_scores_clean)
    assert eer_clean == pytest.approx(0.0, abs=1e-4)

    y_scores_rand = np.random.RandomState(42).uniform(0, 1, 100)
    eer_rand = compute_eer(y_true, y_scores_rand)
    assert 0.35 <= eer_rand <= 0.65

    with pytest.raises(EdgeProfilingDataError):
        compute_eer(np.array([]), np.array([]))

    with pytest.raises(EdgeProfilingDataError):
        compute_eer(np.array([0, 0, 0]), np.array([0.1, 0.2, 0.3]))


def test_load_measured_eer_from_csv_and_fail_closed(tmp_path):
    """Verify measured EER reads strictly from CSV and fails closed when missing."""
    assert DEFAULT_SCORES_CSV.is_file()
    eer_info = load_measured_eer_from_csv(DEFAULT_SCORES_CSV)
    assert eer_info["source_scores_csv"] == "eval/reports/surveillance_benchmark_windows.csv"
    assert eer_info["n_eval_windows"] > 0
    assert 0.0 <= eer_info["fused_eer"] <= 1.0
    assert 0.0 <= eer_info["spatial_ai_eer"] <= 1.0

    with pytest.raises(EdgeProfilingDataError, match="not found"):
        load_measured_eer_from_csv(tmp_path / "missing_windows.csv")


def test_load_real_video_frames_and_fail_closed(tmp_path):
    """Verify real frames decode from committed video and fail closed on missing video."""
    frames = load_real_video_frames(DEFAULT_SAMPLE_VIDEO, max_frames=24, min_frames=CLIP_LEN)
    assert len(frames) >= CLIP_LEN
    assert frames[0].ndim == 3 and frames[0].shape[2] == 3

    with pytest.raises(EdgeProfilingDataError, match="not found"):
        load_real_video_frames(tmp_path / "missing_feed.mp4")


def test_fused_session_initialization():
    """Verify FusedVideoSwinSession loads and scores real preprocessed video clips."""
    assert INT8_ONNX_PATH.exists(), f"INT8 ONNX model missing at {INT8_ONNX_PATH}"
    sess_fused = FusedVideoSwinSession(INT8_ONNX_PATH, enable_kernel_fusion=True)
    assert sess_fused.session is not None

    frames = load_real_video_frames(DEFAULT_SAMPLE_VIDEO, max_frames=20, min_frames=CLIP_LEN)
    clip = fused_preprocess_frames(frames[:CLIP_LEN])
    batch = np.concatenate([clip, clip], axis=0)
    scores = sess_fused.run_batch(batch)
    assert scores.shape == (2,)
    assert np.all(scores >= 0.0) and np.all(scores <= 1.0)


def test_dynamic_batching_profiling():
    """Verify batch profiling runs on real video frames and returns valid latency/throughput."""
    sess = FusedVideoSwinSession(INT8_ONNX_PATH, enable_kernel_fusion=True)
    frames = load_real_video_frames(DEFAULT_SAMPLE_VIDEO, max_frames=24, min_frames=CLIP_LEN)
    res_b1 = profile_batch_inference(sess, batch_size=1, num_warmup=1, num_runs=1, frames=frames)
    res_b2 = profile_batch_inference(sess, batch_size=2, num_warmup=1, num_runs=1, frames=frames)

    assert res_b1["batch_size"] == 1
    assert res_b2["batch_size"] == 2
    assert res_b1["mean_ms"] > 0.0
    assert res_b2["mean_ms"] > 0.0
    assert res_b1["throughput_fps"] > 0.0
    assert res_b2["throughput_fps"] > 0.0


def test_live_pipeline_window_realtime_bound():
    """Verify INT8 + Kernel Fusion pipeline profiles cleanly on real video frames with valid RTR metrics."""
    sess = FusedVideoSwinSession(INT8_ONNX_PATH, enable_kernel_fusion=True)
    rppg = StreamingRppgDetector(fps=30.0, window_seconds=4.0)
    frames = load_real_video_frames(DEFAULT_SAMPLE_VIDEO, max_frames=32, min_frames=CLIP_LEN)

    res = profile_live_pipeline_window(sess, rppg, window_size=16, stride=8, fps=30.0, num_runs=2, frames=frames)

    assert "mean_window_latency_ms" in res
    assert "realtime_ratio" in res
    assert res["stride_budget_ms"] == round(WINDOW_DURATION_MS, 2)
    assert res["mean_window_latency_ms"] > 0.0
    assert res["realtime_ratio"] > 0.0
    assert res["peak_ram_mb"] > 0.0
