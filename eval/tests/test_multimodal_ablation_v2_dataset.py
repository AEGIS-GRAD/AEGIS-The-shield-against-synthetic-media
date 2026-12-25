import json
import shutil
import subprocess
import sys
from pathlib import Path

import cv2
import numpy as np

from eval.scripts.prepare_multimodal_ablation_v2_dataset import (
    DEFAULT_AUDIO_DIR,
    build_ablation_v2_dataset,
    compute_sha256,
    create_dark_video,
    create_no_face_video,
    measure_video_optics,
    parse_ffpp_test_ids,
)

REPO_ROOT = Path(__file__).resolve().parents[2]


def _write_bright_mp4(path: Path, brightness: int = 180, duration_sec: float = 4.0, fps: float = 25.0) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    fourcc = cv2.VideoWriter_fourcc(*"mp4v")
    writer = cv2.VideoWriter(str(path), fourcc, fps, (160, 120))
    n_frames = int(round(duration_sec * fps))
    try:
        for i in range(n_frames):
            val = max(0, min(255, brightness + ((i % 10) - 5)))
            frame = np.full((120, 160, 3), (val, val, val), dtype=np.uint8)
            writer.write(frame)
    finally:
        writer.release()
    return path


def _copy_mux(video_in: str, audio_in: str, video_out: str, duration: float, delay: float) -> None:
    del audio_in, duration, delay
    Path(video_out).parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(video_in, video_out)


def test_create_dark_video_hits_low_light_luminance_target(tmp_path: Path):
    src = _write_bright_mp4(tmp_path / "bright.mp4", brightness=185, duration_sec=4.0)
    dst = tmp_path / "dark.mp4"
    measured_lum = create_dark_video(src, dst, duration_sec=4.0, target_lum=20.0)
    optics = measure_video_optics(dst)

    assert measured_lum < 30.0
    assert optics["mean_luminance"] < 40.0
    assert optics["duration_seconds"] >= 3.0


def test_create_no_face_video_and_measure_optics(tmp_path: Path):
    v1 = tmp_path / "nf1.mp4"
    v2 = tmp_path / "nf2.mp4"
    create_no_face_video(v1, duration_sec=4.0, target_fps=25.0, seed=101)
    create_no_face_video(v2, duration_sec=4.0, target_fps=25.0, seed=202)

    o1 = measure_video_optics(v1)
    o2 = measure_video_optics(v2)
    assert o1["duration_seconds"] >= 3.5
    assert o1["mean_luminance"] >= 60.0
    assert o1["width"] == 320 and o1["height"] == 240
    assert compute_sha256(v1) != compute_sha256(v2)
    assert o2["duration_seconds"] >= 3.5


def test_build_ablation_v2_dataset_80_clip_balance_and_integrity(tmp_path: Path):
    reals = [_write_bright_mp4(tmp_path / "src_real" / f"r{i}.mp4", brightness=175 + i * 2) for i in range(4)]
    fakes = [_write_bright_mp4(tmp_path / "src_fake" / f"f{i}.mp4", brightness=165 + i * 2) for i in range(4)]
    bona = sorted(DEFAULT_AUDIO_DIR.glob("bonafide_*.wav"))
    spoof = sorted(DEFAULT_AUDIO_DIR.glob("spoof_*.wav"))
    assert len(bona) == 25 and len(spoof) == 25

    out_dir = tmp_path / "ablation_v2"
    summary = build_ablation_v2_dataset(
        output_dir=out_dir,
        real_video_files=reals,
        fake_video_files=fakes,
        bonafide_audios=bona,
        spoof_audios=spoof,
        duration_sec=4.0,
        seed=42,
        source_name="unit_test_local",
        mux_fn=_copy_mux,
        repo_root=tmp_path,
    )

    assert summary["total_clips"] == 80
    assert summary["n_real"] == 35  # 10 nominal + 5 dubbed_ctrl + 10 low_light + 10 no_face
    assert summary["n_fake"] == 45  # 10 nominal + 10 spoof + 5 desync + 10 low_light + 10 no_face

    manifest_path = out_dir / "manifest.json"
    summary_path = out_dir / "dataset_summary.json"
    assert manifest_path.is_file() and summary_path.is_file()

    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    assert len(manifest) == 80
    assert len({m["video_id"] for m in manifest}) == 80

    assert summary["conditions"]["nominal"]["n_real"] == 10
    assert summary["conditions"]["nominal"]["n_fake"] == 10
    assert summary["conditions"]["dubbed_audio"]["n_real"] == 5
    assert summary["conditions"]["dubbed_audio"]["n_fake"] == 15
    assert summary["conditions"]["low_light"]["n_real"] == 10
    assert summary["conditions"]["low_light"]["n_fake"] == 10
    assert summary["conditions"]["no_face"]["n_real"] == 10
    assert summary["conditions"]["no_face"]["n_fake"] == 10

    desync = [m for m in manifest if m["sub_condition"] == "dubbed_desync_1200ms"]
    assert len(desync) == 5
    assert all(m["audio_delay_sec"] == 1.2 for m in desync)

    for rec in manifest:
        p = Path(rec["path"])
        assert p.is_file()
        assert compute_sha256(p) == rec["sha256"]
        assert rec["duration_seconds"] >= 3.0
        if rec["condition"] == "nominal":
            assert rec["mean_luminance"] >= 40.0
        if rec["condition"] == "low_light":
            assert rec["mean_luminance"] < 30.0


def test_parse_ffpp_test_ids_from_repo_manifest():
    ids = parse_ffpp_test_ids(REPO_ROOT / "eval" / "manifests" / "manifest_ffpp_test.csv")
    assert len(ids) >= 20
    assert all(x.isdigit() and len(x) == 3 for x in ids)
    assert "100" in ids


def test_cli_help_exits_zero():
    proc = subprocess.run(
        [sys.executable, str(REPO_ROOT / "eval" / "scripts" / "prepare_multimodal_ablation_v2_dataset.py"), "--help"],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0
    assert "--source" in proc.stdout
    assert "ffpp_hf" in proc.stdout
