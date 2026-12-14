"""
AEGIS Week 13 Task 2 — 8-Feed & 16-Feed Memory and Throughput Benchmark
for ``VerifiedFrameRingBuffer``.

Runs concurrent camera streams (8 feeds and 16 feeds) across realistic
surveillance JPEG frame sizes (32 KB) and measures:
- Aggregate throughput (FPS) and per-feed sustained FPS vs 30 FPS real-time target
- Per-push admission + SHA-256 linking latency (p50, p95, p99 in ms)
- Full-chain ``verify_integrity()`` latency (p50, p95 in ms)
- Tracked per-feed & total ring-buffer bytes vs configured cap + ``tracemalloc`` peak heap

Usage:
    python eval/scripts/benchmark_verified_ring_buffer.py
"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import statistics
import sys
import time
import tracemalloc
from typing import Any, Dict, List

REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from security.stream_integrity.verified_ring_buffer import (  # noqa: E402
    FrameVerificationResult,
    VerifiedFrameRingBuffer,
)

DEFAULT_REPORT_PATH = REPO_ROOT / "eval" / "reports" / "verified_ring_buffer_benchmark.json"


def _percentile(values: List[float], pct: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    idx = min(len(ordered) - 1, max(0, int((pct / 100.0) * (len(ordered) - 1))))
    return ordered[idx]


def run_scenario(
    *,
    num_feeds: int,
    capacity_n: int,
    frames_per_feed: int,
    frame_size_bytes: int,
    max_memory_bytes_per_feed: int,
) -> Dict[str, Any]:
    buffers = [
        VerifiedFrameRingBuffer(
            camera_id=f"bench-cam-{i:02d}",
            capacity_n=capacity_n,
            max_memory_bytes=max_memory_bytes_per_feed,
        )
        for i in range(num_feeds)
    ]

    # Pre-build deterministic 32 KB payloads so benchmark measures buffer overhead,
    # not Python random-byte generation.
    sample_payloads = [
        (prefix * ((frame_size_bytes // len(prefix)) + 1))[:frame_size_bytes]
        for k in range(32)
        for prefix in (f"BENCH_FRAME_{k:04d}|".encode("utf-8"),)
    ]
    verification = FrameVerificationResult(
        hash_chain_ok=True,
        timestamp_ok=True,
        prnu_ok=True,
        content_verified=True,
        verdict="AUTHENTIC",
        content_score=0.07,
        prnu_pce=88.4,
        combined_score=0.05,
        model_version="video-swin-tiny-surveillance-int8",
    )

    def _feed_worker(feed_idx: int) -> Dict[str, Any]:
        buf = buffers[feed_idx]
        cur_hash = hashlib.sha256(f"GENESIS_{feed_idx}".encode("utf-8")).hexdigest()
        push_lat_ms: List[float] = []
        t0 = time.perf_counter()
        for seq in range(1, frames_per_feed + 1):
            raw = sample_payloads[seq % len(sample_payloads)]
            t_start = time.perf_counter()
            res = buf.try_push(
                sequence_number=seq,
                timestamp_ms=1_700_000_000_000 + seq * 33,
                frame_bytes=raw,
                chain_hash=cur_hash,
                verification=verification,
                width=640,
                height=480,
            )
            push_lat_ms.append((time.perf_counter() - t_start) * 1000.0)
            if not res.accepted:
                raise AssertionError(f"Unexpected rejection on feed {feed_idx} seq {seq}: {res.reason}")
            cur_hash = res.slot.slot_hash
        elapsed_s = time.perf_counter() - t0
        return {"elapsed_s": elapsed_s, "push_lat_ms": push_lat_ms}

    tracemalloc.start()
    wall_start = time.perf_counter()
    with ThreadPoolExecutor(max_workers=num_feeds) as pool:
        worker_results = list(pool.map(_feed_worker, range(num_feeds)))
    wall_elapsed_s = time.perf_counter() - wall_start
    _, peak_heap_bytes = tracemalloc.get_traced_memory()
    tracemalloc.stop()

    all_push_ms: List[float] = []
    for wr in worker_results:
        all_push_ms.extend(wr["push_lat_ms"])

    verify_ms: List[float] = []
    tracked_buffer_bytes = 0
    evicted_total = 0
    integrity_failures = 0

    for buf in buffers:
        tv0 = time.perf_counter()
        chk = buf.verify_integrity()
        verify_ms.append((time.perf_counter() - tv0) * 1000.0)
        if not chk.ok:
            integrity_failures += 1
        tracked_buffer_bytes += buf.current_memory_bytes
        evicted_total += buf.total_evicted_capacity + buf.total_evicted_memory

    total_frames = num_feeds * frames_per_feed
    agg_fps = total_frames / wall_elapsed_s if wall_elapsed_s > 0 else 0.0
    per_feed_fps = agg_fps / num_feeds

    return {
        "num_feeds": num_feeds,
        "capacity_n": capacity_n,
        "frames_per_feed": frames_per_feed,
        "total_frames_processed": total_frames,
        "frame_size_bytes": frame_size_bytes,
        "max_memory_mb_per_feed": round(max_memory_bytes_per_feed / (1024 * 1024), 3),
        "wall_elapsed_s": round(wall_elapsed_s, 4),
        "aggregate_fps": round(agg_fps, 2),
        "per_feed_fps": round(per_feed_fps, 2),
        "push_latency_ms": {
            "mean": round(statistics.mean(all_push_ms), 4),
            "p50": round(_percentile(all_push_ms, 50), 4),
            "p95": round(_percentile(all_push_ms, 95), 4),
            "p99": round(_percentile(all_push_ms, 99), 4),
        },
        "verify_integrity_ms": {
            "mean": round(statistics.mean(verify_ms), 4),
            "p50": round(_percentile(verify_ms, 50), 4),
            "p95": round(_percentile(verify_ms, 95), 4),
        },
        "tracked_buffer_mb": round(tracked_buffer_bytes / (1024 * 1024), 3),
        "configured_total_cap_mb": round((num_feeds * max_memory_bytes_per_feed) / (1024 * 1024), 3),
        "peak_tracemalloc_mb": round(peak_heap_bytes / (1024 * 1024), 3),
        "evicted_total": evicted_total,
        "integrity_failures": integrity_failures,
    }


def main() -> None:
    scenarios = [
        {"num_feeds": 8, "capacity_n": 30, "frames_per_feed": 300, "frame_size_bytes": 32 * 1024, "max_memory_bytes_per_feed": 4 * 1024 * 1024},
        {"num_feeds": 8, "capacity_n": 60, "frames_per_feed": 300, "frame_size_bytes": 32 * 1024, "max_memory_bytes_per_feed": 4 * 1024 * 1024},
        {"num_feeds": 16, "capacity_n": 30, "frames_per_feed": 300, "frame_size_bytes": 32 * 1024, "max_memory_bytes_per_feed": 4 * 1024 * 1024},
        {"num_feeds": 16, "capacity_n": 60, "frames_per_feed": 300, "frame_size_bytes": 32 * 1024, "max_memory_bytes_per_feed": 4 * 1024 * 1024},
    ]

    results = [run_scenario(**cfg) for cfg in scenarios]
    report = {
        "benchmark": "verified_ring_buffer_8_and_16_feeds",
        "generated_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "python_version": sys.version.split()[0],
        "scenarios": results,
    }

    DEFAULT_REPORT_PATH.parent.mkdir(parents=True, exist_ok=True)
    DEFAULT_REPORT_PATH.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")

    print("=== AEGIS N-Frame Verified Ring Buffer Benchmark (8 & 16 Feeds) ===")
    for row in results:
        print(
            f"Feeds={row['num_feeds']:2d} N={row['capacity_n']:2d} | "
            f"AggFPS={row['aggregate_fps']:9.1f} | PerFeedFPS={row['per_feed_fps']:7.1f} | "
            f"Push p50/p95={row['push_latency_ms']['p50']:.4f}/{row['push_latency_ms']['p95']:.4f} ms | "
            f"Verify p95={row['verify_integrity_ms']['p95']:.4f} ms | "
            f"BufMem={row['tracked_buffer_mb']:.3f} MB | PeakHeap={row['peak_tracemalloc_mb']:.3f} MB | "
            f"Failures={row['integrity_failures']}"
        )
    print(f"Saved JSON report: {DEFAULT_REPORT_PATH}")


if __name__ == "__main__":
    main()
