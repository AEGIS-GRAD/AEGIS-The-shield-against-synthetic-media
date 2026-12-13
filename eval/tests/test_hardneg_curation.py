"""Comprehensive unit, adversarial leakage, and CLI integration tests for Task 7 hard-negative curation."""

from __future__ import annotations

import csv
import json
import subprocess
import sys
from pathlib import Path
from typing import Dict, List

import cv2
import numpy as np
import pytest
import yaml
from PIL import Image

from eval.hardneg.config import REPO_ROOT, load_hardneg_config
from eval.hardneg.eval_index import build_protected_eval_index
from eval.hardneg.hashing import (
    compute_image_file_dhash,
    compute_video_dhash,
    extract_video_identities,
    sha256_file,
)
from eval.hardneg.image_curator import curate_image_pool
from eval.hardneg.leakage import audit_modality_pool
from eval.hardneg.text_curator import curate_text_pool
from eval.hardneg.video_curator import curate_video_pool


def _make_patterned_image(path: Path, seed: int, size: tuple[int, int] = (128, 128)) -> None:
    """Create a distinct high-contrast patterned RGB image so dHashes are informative and unique."""
    rng = np.random.default_rng(seed)
    w, h = size
    yy, xx = np.mgrid[0:h, 0:w]
    freq_x = 0.08 + (seed % 7) * 0.03
    freq_y = 0.07 + ((seed * 3) % 5) * 0.04
    phase = (seed * 1.1) % (2 * np.pi)
    base_r = 127 + 90 * np.sin(xx * freq_x + phase) * np.cos(yy * freq_y)
    base_g = 127 + 90 * np.cos((xx + yy) * (freq_x * 0.7) + phase)
    base_b = 127 + 80 * np.sin((xx - yy) * (freq_y * 0.9) - phase)
    arr = np.stack([base_r, base_g, base_b], axis=-1)
    # Add unique block patches so each seed has a distinct gradient layout
    for _ in range(6):
        x0 = int(rng.integers(0, max(1, w - 24)))
        y0 = int(rng.integers(0, max(1, h - 24)))
        color = rng.integers(20, 235, size=(1, 1, 3))
        arr[y0 : y0 + 24, x0 : x0 + 24] = color
    img = Image.fromarray(np.clip(arr, 0, 255).astype(np.uint8), mode="RGB")
    path.parent.mkdir(parents=True, exist_ok=True)
    img.save(path, format="PNG")


def _make_patterned_video(path: Path, seed: int, duration_s: float = 4.2, fps: float = 15.0) -> None:
    """Create a bright patterned MP4 clip with distinct spatial layout per seed."""
    path.parent.mkdir(parents=True, exist_ok=True)
    w, h = 160, 120
    rng = np.random.default_rng(seed)
    fourcc = cv2.VideoWriter_fourcc(*"mp4v")
    out = cv2.VideoWriter(str(path), fourcc, fps, (w, h))
    n_frames = max(4, int(round(duration_s * fps)))
    bg = int(rng.integers(140, 210))
    boxes = [
        (
            int(rng.integers(10, w - 50)),
            int(rng.integers(10, h - 40)),
            int(rng.integers(20, 50)),
            int(rng.integers(20, 40)),
            tuple(int(c) for c in rng.integers(30, 240, size=3)),
        )
        for _ in range(5)
    ]
    try:
        for f_idx in range(n_frames):
            frame = np.full((h, w, 3), bg, dtype=np.uint8)
            shift = (f_idx * 2) % 16
            for bx, by, bw, bh, col in boxes:
                cv2.rectangle(frame, (bx + shift, by), (min(w - 1, bx + shift + bw), min(h - 1, by + bh)), col, -1)
            cv2.circle(frame, (w // 2, h // 2), 24, (190, 170, 150), -1)
            out.write(frame)
    finally:
        out.release()


def _distinct_long_text(seed: int, style_hint: str = "academic") -> str:
    """Generate a deterministic >= 45-word passage with distinct wording per seed."""
    subjects = [
        "hydroelectric turbine cavitation", "stratospheric aerosol scattering",
        "byzantine parchment palimpsests", "intertidal macroinvertebrate surveys",
        "metamaterial acoustic waveguides", "subglacial meltwater kinematics",
        "superconducting fault limiters", "polychromatic phase tomography",
        "archaeobotanical phytolith carbon", "magnetospheric auroral electrojets",
        "ferroelectric domain switching", "alpine permafrost thaw mechanics",
    ]
    methods = [
        "interferometric laser velocimetry", "multi-band spectral deconvolution",
        "bayesian hierarchical regression", "autonomous moored hydrophone arrays",
        "finite-element modal decomposition", "cryogenic SQUID magnetometry",
        "radiocarbon accelerator spectrometry", "coupled fluid-structure simulation",
        "differential scanning calorimetry", "synchrotron micro-diffraction scanning",
        "high-frequency impedance spectroscopy", "borehole inclinometer telemetry",
    ]
    verbs = [
        "quantifies", "illuminates", "constrains", "characterizes", "tracks",
        "isolates", "measures", "reconstructs", "calibrates", "evaluates",
        "resolves", "correlates",
    ]
    locations = [
        "fjord basins", "highland plateaus", "coastal estuaries", "granite caverns",
        "polar ice shelves", "volcanic calderas", "alluvial floodplains", "desert playas",
        "deep ocean trenches", "alpine moraines", "karst aquifers", "boreal peatlands",
    ]
    s = subjects[seed % len(subjects)]
    m = methods[(seed * 5 + 3) % len(methods)]
    v = verbs[(seed * 7 + 1) % len(verbs)]
    loc = locations[(seed * 11 + 2) % len(locations)]
    uniq = f"station_{seed * 17 + 3}"
    return (
        f"Field dossier {seed} written in {style_hint} register {v} {s} via {m} across {loc}. "
        f"Independent technicians deployed sensor {uniq} over cycle {seed * 19 + 5} "
        f"recording non-stationary drift, thermal gradients, pressure ripples, and mineral dust deposition. "
        f"Comparative archives from site alpha-{seed} versus reference bench beta-{seed + 11} "
        f"demonstrate consistent physical conservation laws without relying on synthetic extrapolation."
    )


def _isolated_cfg(tmp_path: Path) -> Dict:
    cfg = load_hardneg_config()
    # Point protected_eval to empty tmp dirs in unit tests unless testing real repo index
    for mod in ("video", "image", "text"):
        cfg[mod]["protected_eval"] = {"manifests": [], "dirs": []}
    return cfg


def test_data_paths_yaml_hardneg_block():
    cfg_path = REPO_ROOT / "eval" / "config" / "data_paths.yaml"
    raw = yaml.safe_load(cfg_path.read_text(encoding="utf-8"))
    for key in ("raw_data_root", "categories", "audio", "task4", "video_generalization", "hardneg"):
        assert key in raw, f"Missing top-level YAML key: {key}"

    hn = load_hardneg_config(cfg_path)
    assert hn["val_ratio"] == pytest.approx(0.15)
    for mod in ("video", "image", "text"):
        assert "sources" in hn[mod]
        assert "quotas" in hn[mod]
        assert "protected_eval" in hn[mod]
    assert "claude-sonnet-4-6" in hn["text"]["blocked_eval_generators"]


def test_data_md_hardneg_documentation():
    content = (REPO_ROOT / "eval" / "DATA.md").read_text(encoding="utf-8")
    for expected in (
        "Hard-Negative Fine-Tuning Pools (Month 4 Task 7)",
        "25.6%",
        "38%",
        "27%",
        "eval/data/hardneg/",
        "curate_hardneg.py",
        "validate_hardneg_pools.py",
        "Non-Commercial",
        "wav2lip",
        "non_native_esl",
    ):
        assert expected in content, f"Missing '{expected}' in eval/DATA.md"


def test_dual_identity_extraction_catches_reverse_swaps():
    ids_ffpp, src_ffpp = extract_video_identities("Face2Face_000_003.mp4", dataset_hint="ffpp")
    assert "ffpp_id_000" in ids_ffpp
    assert "ffpp_id_003" in ids_ffpp
    assert src_ffpp == "ffpp_src_000"

    ids_celeb, src_celeb = extract_video_identities("id4_id12_0001.mp4", dataset_hint="celeb_df_v2")
    assert "celeb_id4" in ids_celeb
    assert "celeb_id12" in ids_celeb
    assert src_celeb == "celeb_src_id4"

    ids_df40, _ = extract_video_identities("wav2lip_042_017_001.mp4", dataset_hint="df40")
    assert "df40_id_042" in ids_df40
    assert "df40_id_017" in ids_df40


def test_video_curation_end_to_end_and_trainer_compatibility(tmp_path):
    cfg = _isolated_cfg(tmp_path)
    w2l_root = tmp_path / "raw_w2l"
    ffpp_root = tmp_path / "raw_ffpp"
    for i in range(4):
        _make_patterned_video(w2l_root / f"wav2lip_{200 + i}_{300 + i}.mp4", seed=10 + i, duration_s=3.5)
        _make_patterned_video(ffpp_root / "original" / f"{400 + i}.mp4", seed=30 + i, duration_s=4.5)
        _make_patterned_video(ffpp_root / "Face2Face" / f"{500 + i}_{600 + i}.mp4", seed=50 + i, duration_s=4.5)

    eval_idx = build_protected_eval_index(cfg, repo_root=REPO_ROOT)
    out_dir = tmp_path / "staged_video"
    audit = curate_video_pool(
        cfg,
        eval_idx.video,
        output_dir=out_dir,
        wav2lip_root=w2l_root,
        ffpp_root=ffpp_root,
        clean=True,
        repo_root=REPO_ROOT,
    )

    assert audit["passed"] is True
    assert audit["train_count"] > 0 and audit["val_count"] > 0
    assert "wav2lip_lipsync" in audit["category_counts"]
    assert "low_light_real" in audit["category_counts"]
    assert "low_light_fake" in audit["category_counts"]
    assert "short_clip_real" in audit["category_counts"]
    assert "short_clip_fake" in audit["category_counts"]
    assert any("wav2lip" in d for d in audit["disclosures"])

    # Verify trainer schema compatibility & actual decoded low-light / short-clip bounds
    rows = list(csv.DictReader((out_dir / "labels.csv").open("r", encoding="utf-8")))
    for r in rows:
        assert Path(r["path"]).is_file()
        assert r["label"] in {"0", "1"}
        if r["label"] == "0":
            assert r["method"] == "real"
        if r["hardneg_category"].startswith("low_light_"):
            assert 14.0 <= float(r["luminance_mean"]) <= 46.0
        if r["hardneg_category"].startswith("short_clip_"):
            assert 0.8 <= float(r["duration_s"]) <= 4.0

    # Verify parent/derived splits never straddle train & val
    train_srcs = {r["source_video_id"] for r in rows if r["split"] == "train"}
    val_srcs = {r["source_video_id"] for r in rows if r["split"] == "val"}
    assert train_srcs.isdisjoint(val_srcs)

    # Verify extracted 256x256 PNG frame manifests directly compatible with finetune_efficientnet_df40.py
    assert audit["frame_count_extracted"] >= len(rows)
    frames_train = out_dir / "frames_train.csv"
    frames_val = out_dir / "frames_val.csv"
    assert frames_train.is_file() and frames_val.is_file()
    f_train_rows = list(csv.DictReader(frames_train.open("r", encoding="utf-8")))
    f_val_rows = list(csv.DictReader(frames_val.open("r", encoding="utf-8")))
    assert len(f_train_rows) > 0 and len(f_val_rows) > 0
    for fr in f_train_rows[:4] + f_val_rows[:4]:
        img_arr = cv2.imread(fr["path"], cv2.IMREAD_COLOR)
        assert img_arr is not None and img_arr.shape == (256, 256, 3)
        assert float(img_arr.mean()) > 0.0
        if fr["label"] == "0":
            assert fr["method"] == "real"
    assert {r["source_video_id"] for r in f_train_rows}.isdisjoint(
        {r["source_video_id"] for r in f_val_rows}
    )


def test_image_curation_matched_reals_jpeg_and_folder_loader(tmp_path):
    cfg = _isolated_cfg(tmp_path)
    cfg["image"]["blocked_eval_generators"] = ["blocked_eval_gen"]

    web_root = tmp_path / "raw_web"
    real_root = tmp_path / "raw_real"
    for i in range(4):
        _make_patterned_image(web_root / "fake" / "flux_train" / f"fake_flux_{i}.png", seed=100 + i)
        _make_patterned_image(real_root / f"photo_real_{i}.png", seed=200 + i)
    # Blocked eval generator sample that must be filtered out automatically
    _make_patterned_image(web_root / "fake" / "blocked_eval_gen" / "fake_blocked.png", seed=999)

    eval_idx = build_protected_eval_index(cfg, repo_root=REPO_ROOT)
    out_dir = tmp_path / "staged_image"
    audit = curate_image_pool(
        cfg,
        eval_idx.image,
        output_dir=out_dir,
        web_root=web_root,
        matched_real_root=real_root,
        clean=True,
        repo_root=REPO_ROOT,
    )

    assert audit["passed"] is True
    assert audit["rejected_count"] >= 1
    assert "blocked_eval_gen" not in audit["generators"]
    assert audit["label_counts"].get(0) == audit["label_counts"].get(1)

    # Check FolderImageDataset compatibility (`{train,val}/{real,fake}/`)
    for split in ("train", "val"):
        assert (out_dir / split / "real").is_dir()
        assert (out_dir / split / "fake").is_dir()

    rows = list(csv.DictReader((out_dir / "labels.csv").open("r", encoding="utf-8")))
    real_qs = sorted(r["jpeg_quality"] for r in rows if r["label"] == "0")
    fake_qs = sorted(r["jpeg_quality"] for r in rows if r["label"] == "1")
    assert real_qs == fake_qs
    assert set(real_qs) == {"clean", "30", "45", "65"}


def test_text_curation_genres_non_native_and_score_priority(tmp_path):
    cfg = _isolated_cfg(tmp_path)
    cfg["text"]["quotas"]["human_ood_max"] = 4

    human_jsonl = tmp_path / "human_ood.jsonl"
    nn_jsonl = tmp_path / "non_native.jsonl"
    mage_csv = tmp_path / "mage_train.csv"
    scores_csv = tmp_path / "scores.csv"

    human_rows = [
        {"id": "h_short", "text": "Too short passage under forty words.", "label": 0, "genre": "news"},
        {"id": "h_easy_0", "text": _distinct_long_text(1, "academic"), "label": 0, "genre": "academic"},
        {"id": "h_hard_1", "text": _distinct_long_text(2, "legal_policy"), "label": 0, "genre": "legal_policy"},
        {"id": "h_hard_2", "text": _distinct_long_text(3, "technical"), "label": 0, "genre": "technical"},
        {"id": "h_easy_3", "text": _distinct_long_text(4, "forum_qa"), "label": 0, "genre": "forum_qa"},
        {"id": "h_hard_4", "text": _distinct_long_text(5, "reviews"), "label": 0, "genre": "reviews"},
    ]
    human_jsonl.write_text("\n".join(json.dumps(r) for r in human_rows) + "\n", encoding="utf-8")

    nn_rows = [
        {"id": f"nn_{i}", "text": _distinct_long_text(20 + i, "esl"), "label": 0, "genre": "non_native_esl"}
        for i in range(4)
    ]
    nn_jsonl.write_text("\n".join(json.dumps(r) for r in nn_rows) + "\n", encoding="utf-8")

    # MAGE convention: "1" = human, "0" = machine; include blocked gpt-4 row that must be rejected
    with open(mage_csv, "w", encoding="utf-8", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=["id", "text", "label", "src", "generator"])
        w.writeheader()
        w.writerow({"id": "m_ai_ok1", "text": _distinct_long_text(40, "ai"), "label": "0", "src": "cmv_machine_llama3", "generator": "llama-3-70b"})
        w.writerow({"id": "m_ai_ok2", "text": _distinct_long_text(41, "ai"), "label": "0", "src": "eli5_machine_mistral", "generator": "mistral-7b"})
        w.writerow({"id": "m_ai_blk", "text": _distinct_long_text(42, "ai"), "label": "0", "src": "news_gpt4", "generator": "gpt-4"})

    with open(scores_csv, "w", encoding="utf-8", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=["sample_id", "score"])
        w.writeheader()
        w.writerow({"sample_id": "h_easy_0", "score": "0.0"})
        w.writerow({"sample_id": "h_hard_1", "score": "0.82"})
        w.writerow({"sample_id": "h_hard_2", "score": "0.64"})
        w.writerow({"sample_id": "h_hard_4", "score": "0.51"})

    eval_idx = build_protected_eval_index(cfg, repo_root=REPO_ROOT)
    out_dir = tmp_path / "staged_text"
    audit = curate_text_pool(
        cfg,
        eval_idx.text,
        output_dir=out_dir,
        human_root=human_jsonl,
        non_native_root=nn_jsonl,
        ai_root=mage_csv,
        scores_csv=scores_csv,
        clean=True,
        repo_root=REPO_ROOT,
    )

    assert audit["passed"] is True
    assert "gpt-4" not in audit["generators"]
    assert "non_native_esl" in audit["genre_counts"]
    assert "human_non_native_fp" in audit["category_counts"]

    staged = [json.loads(l) for l in (out_dir / "labels.jsonl").read_text(encoding="utf-8").splitlines() if l.strip()]
    # All 3 high-FP human samples (>= 0.40) must be prioritized over easy samples under quota=4
    staged_genres = {r["genre"] for r in staged if r["hardneg_category"] == "human_ood_genre_fp"}
    assert {"legal_policy", "technical", "reviews"}.issubset(staged_genres)
    # Short (<40 word) passage excluded
    assert all(r["word_count"] >= 40 for r in staged)
    # Canonical labels (0=human, 1=ai) directly compatible with TextClassificationDataset
    assert all(r["label"] in (0, 1) and isinstance(r["text"], str) for r in staged)
    # Zero baseline score (0.0) must be preserved as float 0.0, not treated as None
    zero_scored = [r for r in staged if r["genre"] == "academic"]
    assert zero_scored and zero_scored[0]["baseline_score"] == 0.0


def test_adversarial_leakage_rejection_all_six_axes(tmp_path):
    cfg = load_hardneg_config()
    eval_idx = build_protected_eval_index(cfg, repo_root=REPO_ROOT)
    near_dup = cfg["near_dup"]

    # Base clean records for each modality
    clean_img_a = tmp_path / "clean_img_a.png"
    clean_img_b = tmp_path / "clean_img_b.png"
    _make_patterned_image(clean_img_a, seed=501)
    _make_patterned_image(clean_img_b, seed=502)

    base_img = [
        {
            "sample_id": "i_tr",
            "sample_path": str(clean_img_a),
            "label": 0,
            "split": "train",
            "identity": "img_id_tr",
            "source_id": "img_src_tr",
            "parent_id": "i_tr",
            "generator": "real",
            "source": "external",
            "license": "CC0",
            "sha256": sha256_file(clean_img_a),
            "dhash": compute_image_file_dhash(clean_img_a),
        },
        {
            "sample_id": "i_va",
            "sample_path": str(clean_img_b),
            "label": 1,
            "split": "val",
            "identity": "img_id_va",
            "source_id": "img_src_va",
            "parent_id": "i_va",
            "generator": "flux_train",
            "source": "external",
            "license": "MIT",
            "sha256": sha256_file(clean_img_b),
            "dhash": compute_image_file_dhash(clean_img_b),
        },
    ]
    assert audit_modality_pool(base_img, eval_idx.image, "image", near_dup, set())["passed"] is True

    # (e) Image near-duplicate leak: re-encode an ACTUAL eval image from eval/datasets/hard_negatives/images/ as JPEG Q30
    eval_img = sorted((REPO_ROOT / "eval" / "datasets" / "hard_negatives" / "images").glob("*.png"))[0]
    reencoded_eval_jpg = tmp_path / "leaked_reencoded.jpg"
    with Image.open(eval_img) as im:
        im.convert("RGB").save(reencoded_eval_jpg, format="JPEG", quality=30)
    assert sha256_file(reencoded_eval_jpg) != sha256_file(eval_img)  # SHA differs, dHash catches it!
    leaked_img = list(base_img) + [
        {**base_img[0], "sample_id": "i_leak_dhash", "sample_path": str(reencoded_eval_jpg),
         "sha256": sha256_file(reencoded_eval_jpg), "dhash": compute_image_file_dhash(reencoded_eval_jpg)}
    ]
    aud_e = audit_modality_pool(leaked_img, eval_idx.image, "image", near_dup, set())
    assert aud_e["passed"] is False and aud_e["overlap_counts"]["eval_neardup"] >= 1

    # (a) Video reverse-swap identity leak (FF++ test has ffpp_id_100; inject 099_100)
    vid_a = tmp_path / "vid_a.mp4"
    vid_b = tmp_path / "vid_b.mp4"
    _make_patterned_video(vid_a, seed=601, duration_s=2.0)
    _make_patterned_video(vid_b, seed=602, duration_s=2.0)
    ids_swap, src_swap = extract_video_identities("Face2Face_099_100.mp4", dataset_hint="ffpp")
    vid_leak_id = [
        {
            "sample_id": "v_leak",
            "sample_path": str(vid_a),
            "label": 1,
            "split": "train",
            "identity": ids_swap[0],
            "all_identities": "|".join(ids_swap),
            "source_video_id": src_swap,
            "parent_id": src_swap,
            "generator": "Face2Face",
            "source": "FF++",
            "license": "NC",
            "sha256": sha256_file(vid_a),
            "dhash": compute_video_dhash(vid_a),
        }
    ]
    aud_a = audit_modality_pool(vid_leak_id, eval_idx.video, "video", near_dup, {"wav2lip"})
    assert aud_a["passed"] is False and aud_a["overlap_counts"]["eval_identity"] >= 1

    # (c) Blocked eval generator leak (`uniface` in video)
    vid_leak_gen = [
        {**vid_leak_id[0], "identity": "ffpp_id_999", "all_identities": "ffpp_id_999",
         "source_video_id": "ffpp_src_999", "parent_id": "ffpp_src_999", "generator": "uniface"}
    ]
    aud_c = audit_modality_pool(vid_leak_gen, eval_idx.video, "video", near_dup, {"wav2lip"})
    assert aud_c["passed"] is False and aud_c["overlap_counts"]["eval_generator"] >= 1

    # (f) Video near-duplicate leak: darken real eval fixture video `clean_baseline.mp4`
    eval_vid = REPO_ROOT / "eval" / "fixtures" / "edge_cases" / "clean_baseline.mp4"
    dark_eval_vid = tmp_path / "dark_eval_leak.mp4"
    cap = cv2.VideoCapture(str(eval_vid))
    out = cv2.VideoWriter(str(dark_eval_vid), cv2.VideoWriter_fourcc(*"mp4v"), 30.0, (320, 240))
    try:
        while True:
            ok, fr = cap.read()
            if not ok or fr is None:
                break
            out.write((fr * 0.25).astype(np.uint8))
    finally:
        cap.release()
        out.release()
    vid_leak_dhash = [
        {**vid_leak_id[0], "sample_path": str(dark_eval_vid), "identity": "ffpp_id_998",
         "all_identities": "ffpp_id_998", "source_video_id": "ffpp_src_998", "parent_id": "ffpp_src_998",
         "sha256": sha256_file(dark_eval_vid), "dhash": compute_video_dhash(dark_eval_vid)}
    ]
    aud_f = audit_modality_pool(vid_leak_dhash, eval_idx.video, "video", near_dup, {"wav2lip"})
    assert aud_f["passed"] is False and aud_f["overlap_counts"]["eval_neardup"] >= 1

    # (g) Text near-duplicate leak from real `eval/data/text/text_eval_manifest.jsonl`
    first_eval_txt = json.loads(
        (REPO_ROOT / "eval" / "data" / "text" / "text_eval_manifest.jsonl").read_text(encoding="utf-8").splitlines()[0]
    )
    edited_eval_text = first_eval_txt["text"][:-15] + " Slightly edited tail."
    txt_leak = [
        {
            "id": "t_leak",
            "sample_id": "t_leak",
            "text": edited_eval_text,
            "label": 1,
            "split": "train",
            "identity": "auth_999",
            "source_id": "src_999",
            "parent_id": "",
            "generator": "llama-3",
            "source": "external",
            "license": "MIT",
            "sha256": "abc",
        }
    ]
    aud_g = audit_modality_pool(txt_leak, eval_idx.text, "text", near_dup, set(), check_files_exist=False)
    assert aud_g["passed"] is False and aud_g["overlap_counts"]["eval_neardup"] >= 1

    # (d) Exact SHA-256 + (b) Eval source overlap + (h) Internal train<->val overlap + (i) Missing provenance
    txt_bad = [
        {
            "id": "t_tr", "sample_id": "t_tr", "text": _distinct_long_text(71),
            "label": 0, "split": "train", "identity": "shared_auth", "source_id": "s1",
            "parent_id": "", "generator": "human", "source": "external", "license": "",
            "sha256": next(iter(eval_idx.text.sha256s)),
        },
        {
            "id": "t_va", "sample_id": "t_va", "text": _distinct_long_text(72),
            "label": 0, "split": "val", "identity": "shared_auth",
            "source_id": first_eval_txt["id"], "parent_id": "", "generator": "human",
            "source": "", "license": "CC0", "sha256": "unique_sha",
        },
    ]
    aud_multi = audit_modality_pool(txt_bad, eval_idx.text, "text", near_dup, set(), check_files_exist=False)
    assert aud_multi["passed"] is False
    assert aud_multi["overlap_counts"]["eval_sha256"] >= 1
    assert aud_multi["overlap_counts"]["eval_source"] >= 1
    assert aud_multi["overlap_counts"]["internal_train_val_identity"] >= 1
    assert aud_multi["provenance_error_count"] >= 2


def test_fail_closed_when_raw_sources_missing(tmp_path):
    missing_dir = tmp_path / "does_not_exist"
    out_dir = tmp_path / "staged_out"
    res = subprocess.run(
        [
            sys.executable,
            str(REPO_ROOT / "eval" / "scripts" / "curate_hardneg.py"),
            "--modality", "image",
            "--output-dir", str(out_dir),
            "--image-web-root", str(missing_dir),
            "--image-real-root", str(missing_dir),
            "--tracked-report", str(tmp_path / "rep.md"),
            "--tracked-audit-json", str(tmp_path / "aud.json"),
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert res.returncode != 0
    assert "FAIL-CLOSED" in res.stderr
    assert not (out_dir / "image" / "labels.csv").exists()


def test_cli_end_to_end_curate_and_validate_subprocesses(tmp_path):
    # Stage tiny valid pools for all 3 modalities in tmp_path
    w2l_root = tmp_path / "raw_w2l"
    ffpp_root = tmp_path / "raw_ffpp"
    for i in range(3):
        _make_patterned_video(w2l_root / f"wav2lip_{800 + i}_{850 + i}.mp4", seed=300 + i, duration_s=3.5)
        _make_patterned_video(ffpp_root / "original" / f"{810 + i}.mp4", seed=320 + i, duration_s=4.5)
        _make_patterned_video(ffpp_root / "Deepfakes" / f"{820 + i}_{860 + i}.mp4", seed=340 + i, duration_s=4.5)

    web_root = tmp_path / "raw_web"
    real_root = tmp_path / "raw_real"
    for i in range(3):
        _make_patterned_image(web_root / "fake" / "sd_train" / f"f_{i}.png", seed=400 + i)
        _make_patterned_image(real_root / f"r_{i}.png", seed=420 + i)

    human_jsonl = tmp_path / "human.jsonl"
    nn_jsonl = tmp_path / "nn.jsonl"
    human_jsonl.write_text(
        "\n".join(json.dumps({"id": f"hu_{i}", "text": _distinct_long_text(500 + i), "label": 0, "genre": "academic"}) for i in range(3)) + "\n",
        encoding="utf-8",
    )
    nn_jsonl.write_text(
        "\n".join(json.dumps({"id": f"esl_{i}", "text": _distinct_long_text(520 + i), "label": 0, "genre": "non_native_esl"}) for i in range(3)) + "\n",
        encoding="utf-8",
    )

    out_dir = tmp_path / "hardneg_out"
    rep_md = tmp_path / "tracked_rep.md"
    rep_json = tmp_path / "tracked_rep.json"

    cur_res = subprocess.run(
        [
            sys.executable,
            str(REPO_ROOT / "eval" / "scripts" / "curate_hardneg.py"),
            "--modality", "all",
            "--clean",
            "--output-dir", str(out_dir),
            "--video-wav2lip-root", str(w2l_root),
            "--video-ffpp-root", str(ffpp_root),
            "--image-web-root", str(web_root),
            "--image-real-root", str(real_root),
            "--text-human-root", str(human_jsonl),
            "--text-non-native-root", str(nn_jsonl),
            "--tracked-report", str(rep_md),
            "--tracked-audit-json", str(rep_json),
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert cur_res.returncode == 0, cur_res.stdout + cur_res.stderr
    assert (out_dir / "split_notes.md").is_file()
    assert (out_dir / "audit_report.json").is_file()
    assert rep_md.is_file()
    audit_data = json.loads(rep_json.read_text(encoding="utf-8"))
    vid_cats = audit_data["modality_audits"]["video"]["category_counts"]
    assert "wav2lip_lipsync" in vid_cats
    assert "low_light_real" in vid_cats and "low_light_fake" in vid_cats
    assert "short_clip_real" in vid_cats and "short_clip_fake" in vid_cats

    # Validate clean pools
    val_ok = subprocess.run(
        [
            sys.executable,
            str(REPO_ROOT / "eval" / "scripts" / "validate_hardneg_pools.py"),
            "--pool-dir", str(out_dir),
            "--modality", "all",
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert val_ok.returncode == 0, val_ok.stdout + val_ok.stderr

    # Inject a real Month 3 eval text into text/labels.jsonl -> validator MUST fail closed (exit 1)
    first_eval_txt = json.loads(
        (REPO_ROOT / "eval" / "data" / "text" / "text_eval_manifest.jsonl").read_text(encoding="utf-8").splitlines()[0]
    )
    txt_labels = out_dir / "text" / "labels.jsonl"
    existing = txt_labels.read_text(encoding="utf-8")
    leaked_row = {
        "id": "leaked_eval", "sample_id": "leaked_eval", "text": first_eval_txt["text"],
        "label": 1, "split": "train", "identity": "auth_x", "source_id": "src_x",
        "parent_id": "", "generator": "llama3", "source": "ext", "license": "MIT", "sha256": "x",
    }
    txt_labels.write_text(existing + json.dumps(leaked_row) + "\n", encoding="utf-8")

    val_fail = subprocess.run(
        [
            sys.executable,
            str(REPO_ROOT / "eval" / "scripts" / "validate_hardneg_pools.py"),
            "--pool-dir", str(out_dir),
            "--modality", "all",
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert val_fail.returncode == 1
    assert "VALIDATION FAILED" in val_fail.stderr


def test_real_month3_eval_sets_remain_untouched(tmp_path):
    cfg = load_hardneg_config()
    eval_idx = build_protected_eval_index(cfg, repo_root=REPO_ROOT)
    assert eval_idx.video.record_count > 0
    assert eval_idx.text.record_count > 0

    res = subprocess.run(
        [
            sys.executable,
            str(REPO_ROOT / "eval" / "scripts" / "curate_hardneg.py"),
            "--audit-eval-only",
            "--tracked-report", str(tmp_path / "audit.md"),
            "--tracked-audit-json", str(tmp_path / "audit.json"),
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert res.returncode == 0, res.stdout + res.stderr
    imm = eval_idx.verify_immutability()
    assert imm["intact"] is True
    assert imm["checked_files"] >= 30

    # Verify contiguous section numbering in audit-only report (## 1., ## 2., ## 3.)
    report_text = (tmp_path / "audit.md").read_text(encoding="utf-8")
    assert "## 1. Protected Read-Only Month 3 Evaluation Inventory" in report_text
    assert "## 2. External Raw Source Availability" in report_text
    assert "## 3. Reproducible Staging & Verification Commands" in report_text
    assert "## 4." not in report_text


def test_existing_subset_scripts_parse_updated_data_paths():
    import eval.scripts.make_audio_subset as mas
    import eval.scripts.make_subset as ms

    cfg_path = REPO_ROOT / "eval" / "config" / "data_paths.yaml"
    assert "hardneg" in ms.load_config(cfg_path)
    assert "audio" in mas.load_config(cfg_path)
