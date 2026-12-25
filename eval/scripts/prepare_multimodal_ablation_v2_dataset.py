#!/usr/bin/env python3
"""
prepare_multimodal_ablation_v2_dataset.py
-----------------------------------------
Constructs a balanced, optically verified 80-clip multimodal ablation v2 dataset:
  1. nominal      (20 clips: 10 authentic, 10 deepfake; clean lighting, >= 3.0s)
  2. dubbed_audio (20 clips: 5 authentic controls, 10 spoof-voice dubs, 5 desync 1.2s dubs)
  3. low_light    (20 clips: 10 authentic, 10 deepfake; adaptive target luminance ~20 < 40)
  4. no_face      (20 clips: 10 authentic + 10 spoof audio over varied non-face scenes)

Default video source (`--source ffpp_hf`) downloads individual held-out test MP4s
from ungated HuggingFace `gonnerthetooner/FaceForensics` (prioritizing video IDs in
`eval/manifests/manifest_ffpp_test.csv` to avoid video training identity overlap).
Audio tracks use the 50 tracked WAV files in `detectors/aasist/tests/fixtures/`.

Outputs under `--output-dir` (default `eval/data/multimodal_ablation_v2`):
  - `videos/<video_id>.mp4`
  - `manifest.json`
  - `dataset_summary.json`
"""

from __future__ import annotations

import argparse
import csv
import hashlib
import json
import logging
import os
import random
import shutil
import subprocess
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

import cv2
import numpy as np

REPO_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_OUTPUT_DIR = REPO_ROOT / "eval" / "data" / "multimodal_ablation_v2"
DEFAULT_AUDIO_DIR = REPO_ROOT / "detectors" / "aasist" / "tests" / "fixtures"
DEFAULT_FFPP_TEST_MANIFEST = REPO_ROOT / "eval" / "manifests" / "manifest_ffpp_test.csv"

FFPP_HF_REPO = "gonnerthetooner/FaceForensics"
FFPP_HF_BASE = "faceforensics_c23/FaceForensics++_C23"
FFPP_FAKE_METHODS: Tuple[str, ...] = (
    "Deepfakes",
    "Face2Face",
    "FaceSwap",
    "NeuralTextures",
    "FaceShifter",
)

CELEBDF_HF_REPO = "gonnerthetooner/deepfake_video_data"
CELEBDF_REAL_PREFIX = "celebdf_v2/Celeb-real"
CELEBDF_FAKE_PREFIX = "celebdf_v2/Celeb-synthesis"

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
logger = logging.getLogger("prepare_ablation_v2")


def compute_sha256(path: Path, chunk_size: int = 1 << 20) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as fh:
        while chunk := fh.read(chunk_size):
            digest.update(chunk)
    return digest.hexdigest().lower()


def find_ffmpeg() -> str:
    """Locate an ffmpeg executable in PATH, env vars, common locations, or imageio_ffmpeg."""
    which_path = shutil.which("ffmpeg")
    if which_path:
        return which_path
    env_path = os.getenv("FFMPEG_PATH", "").strip()
    if env_path and os.path.isfile(env_path):
        return env_path
    common = [
        r"C:\ffmpeg\bin\ffmpeg.exe",
        r"C:\Program Files\Softdeluxe\Free Download Manager\ffmpeg.exe",
        "/usr/bin/ffmpeg",
        "/usr/local/bin/ffmpeg",
    ]
    for loc in common:
        if os.path.isfile(loc):
            return loc
    try:
        import imageio_ffmpeg

        exe = imageio_ffmpeg.get_ffmpeg_exe()
        if exe and os.path.isfile(exe):
            return exe
    except Exception:
        pass
    raise RuntimeError("FFmpeg executable not found. Install ffmpeg or imageio-ffmpeg.")


def parse_ffpp_test_ids(manifest_csv: Path = DEFAULT_FFPP_TEST_MANIFEST) -> List[str]:
    """Load unique held-out FaceForensics++ test video IDs (e.g. '100'..'149') from CSV."""
    if not manifest_csv.is_file():
        return []
    ids: List[str] = []
    seen = set()
    with open(manifest_csv, "r", encoding="utf-8", newline="") as fh:
        for row in csv.DictReader(fh):
            src = str(row.get("source_video_id") or "").strip()
            vid = src.replace("ffpp_src_", "").strip()
            if not vid:
                path_str = str(row.get("path") or "").strip()
                if path_str:
                    vid = Path(path_str).stem.split("_")[0]
            if vid and vid.isdigit() and vid not in seen:
                seen.add(vid)
                ids.append(vid.zfill(3))
    return ids


def measure_video_optics(video_path: Path | str, sample_frames: int = 12) -> Dict[str, Any]:
    """Measure real luminance, duration, fps, and dimensions directly from a video file."""
    cap = cv2.VideoCapture(str(video_path))
    if not cap.isOpened():
        raise ValueError(f"Cannot open video for optical measurement: {video_path}")
    try:
        fps = float(cap.get(cv2.CAP_PROP_FPS) or 0.0)
        frame_count = int(cap.get(cv2.CAP_PROP_FRAME_COUNT) or 0)
        width = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH) or 0)
        height = int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT) or 0)

        if frame_count <= 0:
            indices: List[int] = list(range(max(1, sample_frames)))
        elif frame_count <= sample_frames:
            indices = list(range(frame_count))
        else:
            indices = np.linspace(0, frame_count - 1, num=sample_frames, dtype=int).tolist()

        lumas: List[float] = []
        read_count = 0
        if frame_count > 0:
            for idx in indices:
                cap.set(cv2.CAP_PROP_POS_FRAMES, int(idx))
                ret, frame = cap.read()
                if not ret or frame is None:
                    continue
                gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
                lumas.append(float(np.mean(gray)))
                read_count += 1
        else:
            for _ in range(max(1, sample_frames)):
                ret, frame = cap.read()
                if not ret or frame is None:
                    break
                gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
                lumas.append(float(np.mean(gray)))
                read_count += 1

        if frame_count <= 0:
            frame_count = read_count
        duration_s = (frame_count / fps) if fps > 0.0 and frame_count > 0 else 0.0
        mean_lum = float(np.mean(lumas)) if lumas else 0.0

        return {
            "mean_luminance": round(mean_lum, 3),
            "duration_seconds": round(duration_s, 3),
            "fps": round(fps, 3),
            "frame_count": int(frame_count),
            "width": width,
            "height": height,
        }
    finally:
        cap.release()


def create_dark_video(
    input_path: Path | str,
    output_path: Path | str,
    target_fps: float = 25.0,
    duration_sec: float = 4.0,
    target_lum: float = 20.0,
) -> float:
    """Adaptively darken a clip so measured mean luminance lands near `target_lum` (< 30)."""
    src_optics = measure_video_optics(input_path, sample_frames=10)
    src_lum = max(float(src_optics["mean_luminance"]), 1.0)
    scale = float(np.clip(float(target_lum) / src_lum, 0.06, 0.45))

    cap = cv2.VideoCapture(str(input_path))
    if not cap.isOpened():
        raise ValueError(f"Cannot open video: {input_path}")

    out_path = Path(output_path)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    fps = float(cap.get(cv2.CAP_PROP_FPS) or 0.0)
    if fps <= 1.0:
        fps = target_fps
    width = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH)) or 320
    height = int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT)) or 240
    fourcc = cv2.VideoWriter_fourcc(*"mp4v")
    writer = cv2.VideoWriter(str(out_path), fourcc, fps, (width, height))

    max_frames = max(1, int(round(fps * duration_sec)))
    written = 0
    last_dark = None
    try:
        while cap.isOpened() and written < max_frames:
            ret, frame = cap.read()
            if not ret or frame is None:
                break
            dark = np.clip(frame.astype(np.float32) * scale, 0, 255).astype(np.uint8)
            writer.write(dark)
            last_dark = dark
            written += 1
        # Pad with final frame if source clip is slightly shorter than duration_sec
        while written < max_frames and last_dark is not None:
            writer.write(last_dark)
            written += 1
    finally:
        cap.release()
        writer.release()

    if written == 0:
        raise ValueError(f"No frames written when darkening {input_path}")
    return float(measure_video_optics(out_path, sample_frames=10)["mean_luminance"])


def create_no_face_video(
    output_path: Path | str,
    duration_sec: float = 4.0,
    target_fps: float = 25.0,
    seed: int = 42,
) -> None:
    """Generate a deterministic, varied indoor/scenery background clip with no human face."""
    rng = np.random.default_rng(seed)
    out_path = Path(output_path)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    width, height = 320, 240
    total_frames = max(1, int(round(duration_sec * target_fps)))
    fourcc = cv2.VideoWriter_fourcc(*"mp4v")
    writer = cv2.VideoWriter(str(out_path), fourcc, target_fps, (width, height))

    wall_col = tuple(int(c) for c in rng.integers(155, 225, size=3))
    desk_col = tuple(int(c) for c in rng.integers(85, 145, size=3))
    win_col = tuple(int(c) for c in rng.integers(205, 250, size=3))
    accent_col = tuple(int(c) for c in rng.integers(60, 180, size=3))

    desk_y = int(rng.integers(128, 158))
    win_x = int(rng.integers(18, 95))
    box_x = int(rng.integers(125, 200))
    plant_x = int(rng.integers(245, 290))

    base = np.full((height, width, 3), wall_col, dtype=np.uint8)
    cv2.rectangle(base, (0, desk_y), (width, height), desk_col, -1)
    cv2.rectangle(base, (win_x, 22), (win_x + 78, 106), win_col, -1)
    cv2.rectangle(base, (win_x, 22), (win_x + 78, 106), (90, 95, 100), 2)
    cv2.line(base, (win_x + 39, 22), (win_x + 39, 106), (110, 115, 120), 2)
    cv2.rectangle(base, (box_x, desk_y - 12), (box_x + 74, desk_y + 32), (65, 68, 72), -1)
    cv2.rectangle(base, (plant_x - 14, desk_y - 10), (plant_x + 14, desk_y + 24), accent_col, -1)
    cv2.rectangle(base, (plant_x - 20, desk_y - 34), (plant_x + 20, desk_y - 10), (70, 130, 82), -1)

    try:
        for frame_idx in range(total_frames):
            # Subtle lighting flicker & sensor jitter (no facial features)
            shift = int(round(3.0 * np.sin(2.0 * np.pi * frame_idx / max(1, total_frames))))
            noise = rng.integers(-2, 3, size=(height, width, 3), dtype=np.int16)
            frame = np.clip(base.astype(np.int16) + shift + noise, 0, 255).astype(np.uint8)
            writer.write(frame)
    finally:
        writer.release()


def mux_video_audio(
    ffmpeg_bin: str,
    video_in: str,
    audio_in: str,
    video_out: str,
    duration: float = 4.0,
    audio_delay_sec: float = 0.0,
) -> None:
    """Mux video + looped audio to standardized duration so `-shortest` never truncates < 3.0s."""
    Path(video_out).parent.mkdir(parents=True, exist_ok=True)
    dur_str = f"{float(duration):.3f}"
    if audio_delay_sec > 0.0:
        delay_ms = int(round(float(audio_delay_sec) * 1000))
        cmd = [
            ffmpeg_bin, "-y",
            "-stream_loop", "-1", "-i", str(video_in),
            "-stream_loop", "-1", "-i", str(audio_in),
            "-filter_complex", f"[1:a]adelay={delay_ms}|{delay_ms}[delayed]",
            "-map", "0:v:0", "-map", "[delayed]",
            "-t", dur_str,
            "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p",
            "-c:a", "aac", "-ar", "16000", "-ac", "1", "-b:a", "128k",
            str(video_out),
        ]
    else:
        cmd = [
            ffmpeg_bin, "-y",
            "-stream_loop", "-1", "-i", str(video_in),
            "-stream_loop", "-1", "-i", str(audio_in),
            "-map", "0:v:0", "-map", "1:a:0",
            "-t", dur_str,
            "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p",
            "-c:a", "aac", "-ar", "16000", "-ac", "1", "-b:a", "128k",
            str(video_out),
        ]

    res = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    if res.returncode != 0:
        raise RuntimeError(f"FFmpeg mux error ({res.returncode}): {res.stderr[:500]}")


def _download_hf_mp4s(
    repo_id: str,
    candidate_paths: Sequence[str],
    cache_dir: Path,
    limit: int,
    label_tag: str,
) -> List[Path]:
    from huggingface_hub import hf_hub_download

    cache_dir.mkdir(parents=True, exist_ok=True)
    downloaded: List[Path] = []
    for rel_path in candidate_paths:
        if len(downloaded) >= limit:
            break
        try:
            local_p = hf_hub_download(
                repo_id=repo_id,
                filename=rel_path,
                repo_type="dataset",
                local_dir=str(cache_dir),
            )
            p = Path(local_p)
            if p.is_file() and p.stat().st_size > 10_000:
                downloaded.append(p)
                logger.info(f"[{label_tag}] staged {len(downloaded)}/{limit}: {rel_path}")
        except Exception as exc:
            logger.warning(f"[{label_tag}] skip {rel_path}: {exc}")
    if not downloaded:
        raise RuntimeError(f"Could not download any {label_tag} videos from {repo_id}")
    return downloaded


def fetch_ffpp_hf_videos(
    cache_dir: Path,
    n_real: int = 24,
    n_fake: int = 24,
    seed: int = 42,
) -> Tuple[List[Path], List[Path]]:
    """Download held-out test MP4s from ungated `gonnerthetooner/FaceForensics`."""
    from huggingface_hub import HfApi

    api = HfApi()
    rng = random.Random(seed)
    heldout_ids = set(parse_ffpp_test_ids())

    def _list_mp4s(subpath: str) -> List[str]:
        found: List[str] = []
        for item in api.list_repo_tree(FFPP_HF_REPO, path_in_repo=subpath, repo_type="dataset"):
            ip = getattr(item, "path", "")
            sz = int(getattr(item, "size", 0) or 0)
            if ip.lower().endswith(".mp4") and 50_000 <= sz <= 25_000_000:
                found.append(ip)
        return sorted(found)

    real_all = _list_mp4s(f"{FFPP_HF_BASE}/original")
    real_heldout = [p for p in real_all if Path(p).stem in heldout_ids]
    real_other = [p for p in real_all if Path(p).stem not in heldout_ids]
    rng.shuffle(real_heldout)
    rng.shuffle(real_other)
    real_candidates = real_heldout + real_other

    fake_heldout: List[str] = []
    fake_other: List[str] = []
    for method in FFPP_FAKE_METHODS:
        try:
            mp4s = _list_mp4s(f"{FFPP_HF_BASE}/{method}")
        except Exception as exc:
            logger.warning(f"Could not list {method}: {exc}")
            continue
        m_ho = [p for p in mp4s if Path(p).stem.split("_")[0] in heldout_ids]
        m_ot = [p for p in mp4s if Path(p).stem.split("_")[0] not in heldout_ids]
        rng.shuffle(m_ho)
        rng.shuffle(m_ot)
        fake_heldout.extend(m_ho[: max(6, n_fake // len(FFPP_FAKE_METHODS) + 2)])
        fake_other.extend(m_ot[: max(6, n_fake // len(FFPP_FAKE_METHODS) + 2)])

    rng.shuffle(fake_heldout)
    rng.shuffle(fake_other)
    fake_candidates = fake_heldout + fake_other

    reals = _download_hf_mp4s(FFPP_HF_REPO, real_candidates, cache_dir, limit=n_real, label_tag="ffpp_real")
    fakes = _download_hf_mp4s(FFPP_HF_REPO, fake_candidates, cache_dir, limit=n_fake, label_tag="ffpp_fake")
    return reals, fakes


def fetch_celebdf_hf_videos(
    cache_dir: Path,
    n_real: int = 24,
    n_fake: int = 24,
    seed: int = 42,
) -> Tuple[List[Path], List[Path]]:
    """Download talking-face MP4s from ungated `gonnerthetooner/deepfake_video_data` (Celeb-DF v2)."""
    from huggingface_hub import HfApi

    api = HfApi()
    rng = random.Random(seed)

    def _list_mp4s(subpath: str) -> List[str]:
        found: List[str] = []
        for item in api.list_repo_tree(CELEBDF_HF_REPO, path_in_repo=subpath, repo_type="dataset"):
            ip = getattr(item, "path", "")
            sz = int(getattr(item, "size", 0) or 0)
            if ip.lower().endswith(".mp4") and 50_000 <= sz <= 25_000_000:
                found.append(ip)
        rng.shuffle(found)
        return found

    real_candidates = _list_mp4s(CELEBDF_REAL_PREFIX)
    fake_candidates = _list_mp4s(CELEBDF_FAKE_PREFIX)
    reals = _download_hf_mp4s(CELEBDF_HF_REPO, real_candidates, cache_dir, limit=n_real, label_tag="celebdf_real")
    fakes = _download_hf_mp4s(CELEBDF_HF_REPO, fake_candidates, cache_dir, limit=n_fake, label_tag="celebdf_fake")
    return reals, fakes


def _to_repo_rel(path: Path, repo_root: Path) -> str:
    try:
        return path.resolve().relative_to(repo_root.resolve()).as_posix()
    except ValueError:
        return path.as_posix()


def build_ablation_v2_dataset(
    output_dir: Path,
    real_video_files: Sequence[Path],
    fake_video_files: Sequence[Path],
    bonafide_audios: Sequence[Path],
    spoof_audios: Sequence[Path],
    *,
    n_nominal_per_class: int = 10,
    n_dubbed_control: int = 5,
    n_dubbed_spoof: int = 10,
    n_dubbed_desync: int = 5,
    n_lowlight_per_class: int = 10,
    n_noface_per_class: int = 10,
    duration_sec: float = 4.0,
    dark_target_lum: float = 20.0,
    audio_delay_sec: float = 1.2,
    seed: int = 42,
    source_name: str = "ffpp_hf",
    mux_fn: Optional[Callable[[str, str, str, float, float], None]] = None,
    repo_root: Path = REPO_ROOT,
) -> Dict[str, Any]:
    """Assemble balanced, optically verified multimodal ablation v2 clips + manifest."""
    if not real_video_files or not fake_video_files:
        raise ValueError("Both real_video_files and fake_video_files must be non-empty.")
    if not bonafide_audios or not spoof_audios:
        raise ValueError("Both bonafide_audios and spoof_audios must be non-empty.")

    out_dir = Path(output_dir)
    videos_dir = out_dir / "videos"
    videos_dir.mkdir(parents=True, exist_ok=True)

    if mux_fn is None:
        ffmpeg_bin = find_ffmpeg()

        def _default_mux(v_in: str, a_in: str, v_out: str, dur: float, delay: float) -> None:
            mux_video_audio(ffmpeg_bin, v_in, a_in, v_out, duration=dur, audio_delay_sec=delay)

        mux_callable: Callable[[str, str, str, float, float], None] = _default_mux
    else:
        mux_callable = mux_fn

    reals = list(real_video_files)
    fakes = list(fake_video_files)
    bona = list(bonafide_audios)
    spoof = list(spoof_audios)
    rng = random.Random(seed)
    rng.shuffle(reals)
    rng.shuffle(fakes)
    rng.shuffle(bona)
    rng.shuffle(spoof)

    manifest: List[Dict[str, Any]] = []

    def _record_clip(
        video_id: str,
        out_path: Path,
        label: int,
        condition: str,
        sub_condition: str,
        source_video: str,
        source_audio: str,
        delay_s: float,
        description: str,
    ) -> None:
        optics = measure_video_optics(out_path, sample_frames=12)
        manifest.append(
            {
                "video_id": video_id,
                "filename": out_path.name,
                "path": str(out_path.resolve()),
                "rel_path": _to_repo_rel(out_path, repo_root),
                "label": int(label),
                "condition": condition,
                "sub_condition": sub_condition,
                "source_dataset": source_name,
                "source_video": source_video,
                "source_audio": source_audio,
                "audio_delay_sec": float(delay_s),
                "duration_seconds": optics["duration_seconds"],
                "mean_luminance": optics["mean_luminance"],
                "fps": optics["fps"],
                "width": optics["width"],
                "height": optics["height"],
                "sha256": compute_sha256(out_path),
                "size_bytes": int(out_path.stat().st_size),
                "description": description,
            }
        )

    # 1. NOMINAL (10 real + 10 fake)
    for i in range(n_nominal_per_class):
        vid_id = f"nominal_auth_{i + 1:02d}"
        out_p = videos_dir / f"{vid_id}.mp4"
        v_src = reals[i % len(reals)]
        a_src = bona[i % len(bona)]
        mux_callable(str(v_src), str(a_src), str(out_p), duration_sec, 0.0)
        _record_clip(
            vid_id, out_p, 0, "nominal", "nominal_authentic",
            v_src.name, a_src.name, 0.0,
            f"Nominal authentic #{i + 1}: genuine face + bonafide speech",
        )

    for i in range(n_nominal_per_class):
        vid_id = f"nominal_synth_{i + 1:02d}"
        out_p = videos_dir / f"{vid_id}.mp4"
        v_src = fakes[i % len(fakes)]
        a_src = spoof[i % len(spoof)]
        mux_callable(str(v_src), str(a_src), str(out_p), duration_sec, 0.0)
        _record_clip(
            vid_id, out_p, 1, "nominal", "nominal_synthetic",
            v_src.name, a_src.name, 0.0,
            f"Nominal synthetic #{i + 1}: manipulated face + spoof speech",
        )

    # 2. DUBBED AUDIO (5 authentic controls + 10 spoof-voice dubs + 5 desync 1.2s dubs)
    r_offset = n_nominal_per_class
    for i in range(n_dubbed_control):
        vid_id = f"dubbed_ctrl_auth_{i + 1:02d}"
        out_p = videos_dir / f"{vid_id}.mp4"
        v_src = reals[(r_offset + i) % len(reals)]
        a_src = bona[(r_offset + i) % len(bona)]
        mux_callable(str(v_src), str(a_src), str(out_p), duration_sec, 0.0)
        _record_clip(
            vid_id, out_p, 0, "dubbed_audio", "dubbed_control_authentic",
            v_src.name, a_src.name, 0.0,
            f"Dubbed-audio authentic control #{i + 1}: genuine face + in-sync bonafide speech",
        )

    for i in range(n_dubbed_spoof):
        vid_id = f"dubbed_spoof_{i + 1:02d}"
        out_p = videos_dir / f"{vid_id}.mp4"
        v_src = reals[(r_offset + n_dubbed_control + i) % len(reals)]
        a_src = spoof[(r_offset + i) % len(spoof)]
        mux_callable(str(v_src), str(a_src), str(out_p), duration_sec, 0.0)
        _record_clip(
            vid_id, out_p, 1, "dubbed_audio", "dubbed_spoof_voice",
            v_src.name, a_src.name, 0.0,
            f"Dubbed-audio spoof voice #{i + 1}: authentic face + cloned spoof speech",
        )

    for i in range(n_dubbed_desync):
        vid_id = f"dubbed_desync_{i + 1:02d}"
        out_p = videos_dir / f"{vid_id}.mp4"
        v_src = reals[(r_offset + n_dubbed_control + n_dubbed_spoof + i) % len(reals)]
        a_src = bona[(r_offset + n_dubbed_control + i) % len(bona)]
        mux_callable(str(v_src), str(a_src), str(out_p), duration_sec, audio_delay_sec)
        _record_clip(
            vid_id, out_p, 1, "dubbed_audio", "dubbed_desync_1200ms",
            v_src.name, a_src.name, audio_delay_sec,
            f"Dubbed-audio desync #{i + 1}: authentic face + speech delayed by {audio_delay_sec:.1f}s",
        )

    # 3. LOW LIGHT (10 real + 10 fake, adaptive luminance ~20 < 40)
    with tempfile.TemporaryDirectory(prefix="ablation_v2_tmp_") as tmp_dir_str:
        tmp_dir = Path(tmp_dir_str)
        ll_r_off = r_offset + n_dubbed_control + n_dubbed_spoof + n_dubbed_desync
        ll_f_off = n_nominal_per_class

        for i in range(n_lowlight_per_class):
            vid_id = f"lowlight_auth_{i + 1:02d}"
            out_p = videos_dir / f"{vid_id}.mp4"
            v_src = reals[(ll_r_off + i) % len(reals)]
            a_src = bona[(i + 3) % len(bona)]
            tmp_dark = tmp_dir / f"{vid_id}_dark.mp4"
            create_dark_video(v_src, tmp_dark, duration_sec=duration_sec, target_lum=dark_target_lum)
            mux_callable(str(tmp_dark), str(a_src), str(out_p), duration_sec, 0.0)
            _record_clip(
                vid_id, out_p, 0, "low_light", "low_light_authentic",
                v_src.name, a_src.name, 0.0,
                f"Low-light authentic #{i + 1}: darkened real face (target lum={dark_target_lum:.0f}) + bonafide speech",
            )

        for i in range(n_lowlight_per_class):
            vid_id = f"lowlight_synth_{i + 1:02d}"
            out_p = videos_dir / f"{vid_id}.mp4"
            v_src = fakes[(ll_f_off + i) % len(fakes)]
            a_src = spoof[(i + 3) % len(spoof)]
            tmp_dark = tmp_dir / f"{vid_id}_dark.mp4"
            create_dark_video(v_src, tmp_dark, duration_sec=duration_sec, target_lum=dark_target_lum)
            mux_callable(str(tmp_dark), str(a_src), str(out_p), duration_sec, 0.0)
            _record_clip(
                vid_id, out_p, 1, "low_light", "low_light_synthetic",
                v_src.name, a_src.name, 0.0,
                f"Low-light synthetic #{i + 1}: darkened deepfake face (target lum={dark_target_lum:.0f}) + spoof speech",
            )

        # 4. NO FACE (10 authentic + 10 synthetic audio over varied non-face scenes)
        for i in range(n_noface_per_class):
            vid_id = f"noface_auth_{i + 1:02d}"
            out_p = videos_dir / f"{vid_id}.mp4"
            a_src = bona[(i + 7) % len(bona)]
            tmp_nf = tmp_dir / f"{vid_id}_nf.mp4"
            create_no_face_video(tmp_nf, duration_sec=duration_sec, seed=seed + 100 + i)
            mux_callable(str(tmp_nf), str(a_src), str(out_p), duration_sec, 0.0)
            _record_clip(
                vid_id, out_p, 0, "no_face", "no_face_authentic",
                f"generated_scene_{seed + 100 + i}", a_src.name, 0.0,
                f"No-face authentic #{i + 1}: non-face scene + bonafide speech",
            )

        for i in range(n_noface_per_class):
            vid_id = f"noface_synth_{i + 1:02d}"
            out_p = videos_dir / f"{vid_id}.mp4"
            a_src = spoof[(i + 7) % len(spoof)]
            tmp_nf = tmp_dir / f"{vid_id}_nf.mp4"
            create_no_face_video(tmp_nf, duration_sec=duration_sec, seed=seed + 200 + i)
            mux_callable(str(tmp_nf), str(a_src), str(out_p), duration_sec, 0.0)
            _record_clip(
                vid_id, out_p, 1, "no_face", "no_face_synthetic",
                f"generated_scene_{seed + 200 + i}", a_src.name, 0.0,
                f"No-face synthetic #{i + 1}: non-face scene + spoof speech",
            )

    manifest_path = out_dir / "manifest.json"
    manifest_path.write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")

    # Build optical & balance summary
    by_condition: Dict[str, Dict[str, Any]] = {}
    for cond in ("nominal", "dubbed_audio", "low_light", "no_face"):
        sub = [m for m in manifest if m["condition"] == cond]
        lumas = [float(m["mean_luminance"]) for m in sub]
        durs = [float(m["duration_seconds"]) for m in sub]
        by_condition[cond] = {
            "total": len(sub),
            "n_real": sum(1 for m in sub if m["label"] == 0),
            "n_fake": sum(1 for m in sub if m["label"] == 1),
            "lum_min": round(min(lumas), 2) if lumas else 0.0,
            "lum_mean": round(float(np.mean(lumas)), 2) if lumas else 0.0,
            "lum_max": round(max(lumas), 2) if lumas else 0.0,
            "duration_min_s": round(min(durs), 2) if durs else 0.0,
            "duration_mean_s": round(float(np.mean(durs)), 2) if durs else 0.0,
        }

    summary: Dict[str, Any] = {
        "generated_at_utc": datetime.now(timezone.utc).isoformat(),
        "source_dataset": source_name,
        "seed": int(seed),
        "total_clips": len(manifest),
        "n_real": sum(1 for m in manifest if m["label"] == 0),
        "n_fake": sum(1 for m in manifest if m["label"] == 1),
        "target_duration_seconds": float(duration_sec),
        "low_light_target_luminance": float(dark_target_lum),
        "dubbed_audio_delay_seconds": float(audio_delay_sec),
        "conditions": by_condition,
        "manifest_path": str(manifest_path),
    }
    summary_path = out_dir / "dataset_summary.json"
    summary_path.write_text(json.dumps(summary, indent=2) + "\n", encoding="utf-8")
    logger.info(
        f"Staged {summary['total_clips']} clips "
        f"({summary['n_real']} real, {summary['n_fake']} fake) -> {manifest_path}"
    )
    return summary


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        description="Prepare balanced 80-clip multimodal ablation v2 dataset."
    )
    parser.add_argument("--source", choices=("ffpp_hf", "celebdf_hf", "local"), default="ffpp_hf")
    parser.add_argument("--output-dir", type=Path, default=DEFAULT_OUTPUT_DIR)
    parser.add_argument("--audio-dir", type=Path, default=DEFAULT_AUDIO_DIR)
    parser.add_argument("--real-dir", type=Path, default=None, help="Required when --source local")
    parser.add_argument("--fake-dir", type=Path, default=None, help="Required when --source local")
    parser.add_argument("--n-source-real", type=int, default=24)
    parser.add_argument("--n-source-fake", type=int, default=20)
    parser.add_argument("--n-nominal-per-class", type=int, default=10)
    parser.add_argument("--n-dubbed-control", type=int, default=5)
    parser.add_argument("--n-dubbed-spoof", type=int, default=10)
    parser.add_argument("--n-dubbed-desync", type=int, default=5)
    parser.add_argument("--n-lowlight-per-class", type=int, default=10)
    parser.add_argument("--n-noface-per-class", type=int, default=10)
    parser.add_argument("--duration", type=float, default=4.0)
    parser.add_argument("--dark-target-lum", type=float, default=20.0)
    parser.add_argument("--audio-delay-sec", type=float, default=1.2)
    parser.add_argument("--seed", type=int, default=42)
    parser.add_argument("--clean", action="store_true")
    args = parser.parse_args(argv)

    if args.clean and args.output_dir.exists():
        videos_dir = args.output_dir / "videos"
        if videos_dir.exists():
            shutil.rmtree(videos_dir)

    bonafide_audios = sorted(args.audio_dir.glob("bonafide_*.wav"))
    spoof_audios = sorted(args.audio_dir.glob("spoof_*.wav"))
    if not bonafide_audios or not spoof_audios:
        raise FileNotFoundError(f"Missing bonafide_*.wav or spoof_*.wav under {args.audio_dir}")

    cache_dir = args.output_dir / "_raw_cache"
    if args.source == "ffpp_hf":
        reals, fakes = fetch_ffpp_hf_videos(
            cache_dir=cache_dir,
            n_real=args.n_source_real,
            n_fake=args.n_source_fake,
            seed=args.seed,
        )
    elif args.source == "celebdf_hf":
        reals, fakes = fetch_celebdf_hf_videos(
            cache_dir=cache_dir,
            n_real=args.n_source_real,
            n_fake=args.n_source_fake,
            seed=args.seed,
        )
    else:
        if args.real_dir is None or args.fake_dir is None:
            raise ValueError("--real-dir and --fake-dir are required when --source local")
        reals = sorted(args.real_dir.glob("*.mp4"))
        fakes = sorted(args.fake_dir.glob("*.mp4"))

    summary = build_ablation_v2_dataset(
        output_dir=args.output_dir,
        real_video_files=reals,
        fake_video_files=fakes,
        bonafide_audios=bonafide_audios,
        spoof_audios=spoof_audios,
        n_nominal_per_class=args.n_nominal_per_class,
        n_dubbed_control=args.n_dubbed_control,
        n_dubbed_spoof=args.n_dubbed_spoof,
        n_dubbed_desync=args.n_dubbed_desync,
        n_lowlight_per_class=args.n_lowlight_per_class,
        n_noface_per_class=args.n_noface_per_class,
        duration_sec=args.duration,
        dark_target_lum=args.dark_target_lum,
        audio_delay_sec=args.audio_delay_sec,
        seed=args.seed,
        source_name=args.source,
    )
    print(json.dumps(summary, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
