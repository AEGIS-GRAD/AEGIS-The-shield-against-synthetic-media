"""Video hard-negative pool curator (wav2lip, low-light, short-clip) with fail-closed leakage checks."""

from __future__ import annotations

import csv
import shutil
import tempfile
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import cv2
import numpy as np

from eval.hardneg.config import MissingRawDataError, REPO_ROOT, resolve_path
from eval.hardneg.eval_index import ModalityEvalIndex
from eval.hardneg.hashing import (
    compute_image_file_dhash,
    compute_video_dhash,
    extract_video_identities,
    sha256_file,
)
from eval.hardneg.leakage import (
    audit_modality_pool,
    check_candidate_against_eval,
    group_train_val_split,
)
from shared.video_preprocessing import (
    INTERPOLATION_MODE,
    RESIZE_STAGE_SIZE,
    detect_and_crop_face,
)

_VIDEO_EXTS = {".mp4", ".avi", ".mov", ".mkv", ".webm"}
_IMAGE_EXTS = {".png", ".jpg", ".jpeg"}
_FFPP_FAKE_DIRS = {
    "Deepfakes",
    "Face2Face",
    "FaceShifter",
    "FaceSwap",
    "NeuralTextures",
    "DeepFakeDetection",
}

VIDEO_CSV_FIELDS = [
    "sample_id",
    "sample_path",
    "path",
    "modality",
    "label",
    "true_label",
    "method",
    "video_id",
    "split",
    "identity",
    "all_identities",
    "source_video_id",
    "parent_id",
    "generator",
    "hardneg_category",
    "luminance_mean",
    "duration_s",
    "source",
    "license",
    "sha256",
    "dhash",
]


def _probe_video_metrics(video_path: Path) -> Dict[str, float]:
    cap = cv2.VideoCapture(str(video_path))
    if not cap.isOpened():
        cap.release()
        raise ValueError(f"Cannot open video: {video_path}")
    try:
        fps = float(cap.get(cv2.CAP_PROP_FPS) or 25.0)
        if fps <= 0:
            fps = 25.0
        lums: List[float] = []
        count = 0
        while True:
            ok, frame = cap.read()
            if not ok or frame is None:
                break
            if count % 5 == 0:
                lums.append(float(frame.mean()))
            count += 1
        mean_lum = float(np.mean(lums)) if lums else 0.0
        duration_s = count / fps if count > 0 else 0.0
        return {
            "fps": fps,
            "frame_count": float(count),
            "duration_s": round(duration_s, 3),
            "luminance_mean": round(mean_lum, 2),
        }
    finally:
        cap.release()


def create_low_light_clip(
    src_video: Path,
    dst_video: Path,
    target_lum_range: Tuple[float, float] = (15.0, 45.0),
    scale_factor: float = 0.20,
) -> Dict[str, float]:
    """Scale brightness into target dark zone [15, 45] preserving frame structure."""
    dst_video.parent.mkdir(parents=True, exist_ok=True)
    src_metrics = _probe_video_metrics(src_video)
    src_lum = max(src_metrics["luminance_mean"], 1.0)
    lo, hi = float(target_lum_range[0]), float(target_lum_range[1])

    projected = src_lum * scale_factor
    eff_factor = scale_factor
    if projected < lo or projected > hi:
        target_mid = (lo + hi) / 2.0
        eff_factor = max(0.04, min(1.0, target_mid / src_lum))

    cap = cv2.VideoCapture(str(src_video))
    if not cap.isOpened():
        cap.release()
        raise ValueError(f"Cannot open video: {src_video}")

    out = None
    try:
        fps = float(cap.get(cv2.CAP_PROP_FPS) or 25.0)
        if fps <= 0:
            fps = 25.0
        w = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH) or 256)
        h = int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT) or 256)
        fourcc = cv2.VideoWriter_fourcc(*"mp4v")
        out = cv2.VideoWriter(str(dst_video), fourcc, fps, (w, h))
        while True:
            ok, frame = cap.read()
            if not ok or frame is None:
                break
            dark = np.clip(frame.astype(np.float32) * eff_factor, 0.0, 255.0).astype(np.uint8)
            out.write(dark)
    finally:
        cap.release()
        if out is not None:
            out.release()

    return _probe_video_metrics(dst_video)


def create_short_clip(
    src_video: Path,
    dst_video: Path,
    target_duration_s: float = 2.0,
) -> Dict[str, float]:
    """Deterministically trim a video clip to `target_duration_s` seconds."""
    dst_video.parent.mkdir(parents=True, exist_ok=True)
    cap = cv2.VideoCapture(str(src_video))
    if not cap.isOpened():
        cap.release()
        raise ValueError(f"Cannot open video: {src_video}")

    out = None
    try:
        fps = float(cap.get(cv2.CAP_PROP_FPS) or 25.0)
        if fps <= 0:
            fps = 25.0
        w = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH) or 256)
        h = int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT) or 256)
        max_frames = max(1, int(round(fps * target_duration_s)))
        fourcc = cv2.VideoWriter_fourcc(*"mp4v")
        out = cv2.VideoWriter(str(dst_video), fourcc, fps, (w, h))
        written = 0
        while written < max_frames:
            ok, frame = cap.read()
            if not ok or frame is None:
                break
            out.write(frame)
            written += 1
    finally:
        cap.release()
        if out is not None:
            out.release()

    return _probe_video_metrics(dst_video)


def _discover_from_manifest(
    root: Path,
    default_dataset: str,
    default_source: str,
    default_license: str,
) -> List[Dict[str, Any]]:
    candidates: List[Dict[str, Any]] = []
    for name in ("manifest.csv", "labels.csv", "train.csv"):
        mpath = root / name
        if not mpath.is_file():
            continue
        with open(mpath, "r", encoding="utf-8-sig", newline="") as fh:
            for row in csv.DictReader(fh):
                raw_p = Path(row.get("path") or row.get("sample_path") or "")
                p = raw_p if raw_p.is_absolute() else root / raw_p
                if not p.is_file():
                    continue
                raw_lab = str(row.get("label") or row.get("true_label") or "").strip().lower()
                label = 0 if raw_lab in {"0", "real", "authentic"} else 1
                method = (row.get("method") or row.get("generator") or ("real" if label == 0 else default_dataset)).strip()
                ids, src_id = extract_video_identities(p.name, dataset_hint=row.get("dataset") or default_dataset)
                if row.get("identity"):
                    ids = list(dict.fromkeys([row["identity"].strip(), *ids]))
                if row.get("source_video_id"):
                    src_id = row["source_video_id"].strip()
                ext = p.suffix.lower()
                dh = compute_video_dhash(p) if ext in _VIDEO_EXTS else compute_image_file_dhash(p)
                candidates.append(
                    {
                        "src_path": p,
                        "label": label,
                        "method": "real" if label == 0 else method,
                        "generator": "real" if label == 0 else method,
                        "identity": ids[0],
                        "all_identities": "|".join(ids),
                        "source_video_id": src_id,
                        "source": (row.get("source") or default_source).strip(),
                        "license": (row.get("license") or default_license).strip(),
                        "sha256": sha256_file(p),
                        "dhash": dh or "",
                    }
                )
        if candidates:
            return candidates
    return candidates


def _discover_video_folder(
    root: Path,
    default_dataset: str,
    default_method: str,
    default_source: str,
    default_license: str,
    force_label: Optional[int] = None,
) -> List[Dict[str, Any]]:
    manifest_rows = _discover_from_manifest(root, default_dataset, default_source, default_license)
    if manifest_rows:
        return manifest_rows

    candidates: List[Dict[str, Any]] = []
    for p in sorted(root.rglob("*")):
        if not p.is_file():
            continue
        ext = p.suffix.lower()
        if ext not in _VIDEO_EXTS and ext not in _IMAGE_EXTS:
            continue

        parts_lower = [part.lower() for part in p.parts]
        if force_label is not None:
            label = force_label
            method = "real" if label == 0 else default_method
        elif "original" in parts_lower or "real" in parts_lower:
            label = 0
            method = "real"
        else:
            label = 1
            matched_ffpp = next((d for d in _FFPP_FAKE_DIRS if d.lower() in parts_lower), None)
            method = matched_ffpp or (p.parent.name if p.parent != root else default_method)

        ids, src_id = extract_video_identities(p.name, dataset_hint=default_dataset)
        dh = compute_video_dhash(p) if ext in _VIDEO_EXTS else compute_image_file_dhash(p)
        candidates.append(
            {
                "src_path": p,
                "label": label,
                "method": method,
                "generator": method,
                "identity": ids[0],
                "all_identities": "|".join(ids),
                "source_video_id": src_id,
                "source": default_source,
                "license": default_license,
                "sha256": sha256_file(p),
                "dhash": dh or "",
            }
        )
    return candidates


def _write_csv(path: Path, rows: List[Dict[str, Any]], fields: List[str]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", encoding="utf-8", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=fields)
        writer.writeheader()
        for r in rows:
            writer.writerow({k: r.get(k, "") for k in fields})


def _to_repo_rel(path: Path, repo_root: Path) -> str:
    try:
        return path.resolve().relative_to(repo_root.resolve()).as_posix()
    except ValueError:
        return str(path.resolve())


def _extract_clip_frames(
    media_path: Path,
    dst_dir: Path,
    clip_id: str,
    frames_per_clip: int = 4,
) -> List[Path]:
    """Sample frames from a staged clip/image, crop via shared preprocessing, and save 256x256 PNGs."""
    dst_dir.mkdir(parents=True, exist_ok=True)
    saved: List[Path] = []
    ext = media_path.suffix.lower()

    if ext in _IMAGE_EXTS:
        img = cv2.imread(str(media_path), cv2.IMREAD_COLOR)
        if img is None:
            return saved
        cropped = detect_and_crop_face(img, detector=None)
        resized = cv2.resize(cropped, RESIZE_STAGE_SIZE, interpolation=INTERPOLATION_MODE)
        out_p = dst_dir / f"{clip_id}_f00.png"
        cv2.imwrite(str(out_p), resized)
        return [out_p]

    cap = cv2.VideoCapture(str(media_path))
    if not cap.isOpened():
        cap.release()
        return saved
    try:
        total = int(cap.get(cv2.CAP_PROP_FRAME_COUNT) or 0)
        if total <= 0:
            indices = [0]
        elif total <= frames_per_clip:
            indices = list(range(total))
        else:
            indices = sorted(
                {int(round(i * (total - 1) / max(1, frames_per_clip - 1))) for i in range(frames_per_clip)}
            )

        for seq_idx, frame_idx in enumerate(indices):
            cap.set(cv2.CAP_PROP_POS_FRAMES, frame_idx)
            ok, frame = cap.read()
            if not ok or frame is None:
                continue
            cropped = detect_and_crop_face(frame, detector=None)
            resized = cv2.resize(cropped, RESIZE_STAGE_SIZE, interpolation=INTERPOLATION_MODE)
            out_p = dst_dir / f"{clip_id}_f{seq_idx:02d}.png"
            cv2.imwrite(str(out_p), resized)
            saved.append(out_p)
    finally:
        cap.release()
    return saved


def curate_video_pool(
    cfg: Dict[str, Any],
    eval_idx: ModalityEvalIndex,
    output_dir: Optional[Path] = None,
    wav2lip_root: Optional[Path] = None,
    ffpp_root: Optional[Path] = None,
    clean: bool = False,
    repo_root: Path = REPO_ROOT,
) -> Dict[str, Any]:
    """Curate leakage-free video hard-negative pool (wav2lip, low-light, short-clip)."""
    vcfg = cfg["video"]
    near_dup_cfg = cfg.get("near_dup") or {}
    retrain_ok = {str(g).strip().lower() for g in (vcfg.get("identity_isolated_retrain_generators") or [])}

    out_dir = Path(output_dir) if output_dir else resolve_path(vcfg["output_dir"], repo_root)
    w2l_path = Path(wav2lip_root) if wav2lip_root else resolve_path(vcfg["sources"]["df40_wav2lip_root"], repo_root)
    ffpp_path = Path(ffpp_root) if ffpp_root else resolve_path(vcfg["sources"]["ffpp_c23_root"], repo_root)
    celeb_raw = vcfg["sources"].get("celeb_df_v2_root")
    wild_raw = vcfg["sources"].get("wild_deepfake_root")
    celeb_path = resolve_path(celeb_raw, repo_root) if celeb_raw else None
    wild_path = resolve_path(wild_raw, repo_root) if wild_raw else None

    w2l_candidates: List[Dict[str, Any]] = []
    ffpp_candidates: List[Dict[str, Any]] = []

    if w2l_path.exists():
        w2l_candidates = _discover_video_folder(
            w2l_path,
            default_dataset="df40_wav2lip",
            default_method="wav2lip",
            default_source="DF40 wav2lip train partition (external)",
            default_license="DF40 Academic / Non-Commercial Institutional Agreement",
            force_label=1,
        )
    if ffpp_path.exists():
        ffpp_candidates.extend(
            _discover_video_folder(
                ffpp_path,
                default_dataset="ffpp_c23",
                default_method="ffpp_manipulated",
                default_source="FaceForensics++ c23 (external)",
                default_license="FaceForensics++ Custom Non-Commercial Research License (TUM)",
                force_label=None,
            )
        )
    if celeb_path and celeb_path.exists():
        ffpp_candidates.extend(
            _discover_video_folder(
                celeb_path,
                default_dataset="celeb_df_v2",
                default_method="celeb_synthesis",
                default_source="Celeb-DF v2 (external)",
                default_license="Celeb-DF v2 Non-Commercial Research License",
                force_label=None,
            )
        )
    if wild_path and wild_path.exists():
        ffpp_candidates.extend(
            _discover_video_folder(
                wild_path,
                default_dataset="wild_deepfake",
                default_method="wild_synthesis",
                default_source="Wild Deepfake (external)",
                default_license="Wild Deepfake Research Only License",
                force_label=None,
            )
        )

    if not w2l_candidates and not ffpp_candidates:
        raise MissingRawDataError(
            "No raw video datasets found for Task 7 hard-negative curation. "
            f"Checked df40_wav2lip_root={w2l_path}, ffpp_c23_root={ffpp_path}, "
            f"celeb_df_v2_root={celeb_path}, wild_deepfake_root={wild_path}. "
            "Mount or download raw datasets externally per eval/DATA.md before running curation."
        )

    if clean and out_dir.exists():
        shutil.rmtree(out_dir)

    rejected: List[Dict[str, str]] = []

    def filter_clean(items: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        kept: List[Dict[str, Any]] = []
        for item in items:
            reasons = check_candidate_against_eval(item, eval_idx, "video", near_dup_cfg, retrain_ok)
            if reasons:
                rejected.append({"file": item["src_path"].name, "reasons": ";".join(reasons)})
            else:
                kept.append(item)
        return kept

    clean_w2l = filter_clean(w2l_candidates)
    clean_ffpp = filter_clean(ffpp_candidates)

    quotas = vcfg.get("quotas") or {}
    transforms = vcfg.get("transforms") or {}
    lum_range = tuple(transforms.get("low_light_luminance_range") or (15.0, 45.0))
    lum_scales = list(transforms.get("low_light_scale_factors") or [0.14, 0.25])
    short_durs = list(transforms.get("short_clip_durations_s") or [1.0, 2.0, 3.0])

    staged_records: List[Dict[str, Any]] = []
    with tempfile.TemporaryDirectory(prefix="aegis_vid_hardneg_") as tmp_stage:
        tmp_root = Path(tmp_stage)

        # 1. wav2lip samples
        for i, item in enumerate(clean_w2l[: int(quotas.get("wav2lip_max", 200))]):
            sid = f"hn_vid_w2l_{i:04d}"
            ext = item["src_path"].suffix.lower()
            metrics = _probe_video_metrics(item["src_path"]) if ext in _VIDEO_EXTS else {"luminance_mean": 0.0, "duration_s": 0.0}
            staged_records.append(
                {
                    "sample_id": sid,
                    "src_stage_path": item["src_path"],
                    "ext": ext,
                    "modality": "video",
                    "label": 1,
                    "true_label": "fake",
                    "method": "wav2lip",
                    "video_id": sid,
                    "identity": item["identity"],
                    "all_identities": item["all_identities"],
                    "source_video_id": item["source_video_id"],
                    "parent_id": item["source_video_id"],
                    "generator": "wav2lip",
                    "hardneg_category": "wav2lip_lipsync",
                    "luminance_mean": metrics["luminance_mean"],
                    "duration_s": metrics["duration_s"],
                    "source": item["source"],
                    "license": item["license"],
                    "sha256": item["sha256"],
                    "dhash": item["dhash"],
                }
            )

        # 2. Low-light & short-clip hard negatives derived from eval-disjoint FF++ clips
        ffpp_real_videos = [c for c in clean_ffpp if c["label"] == 0 and c["src_path"].suffix.lower() in _VIDEO_EXTS]
        ffpp_fake_videos = [c for c in clean_ffpp if c["label"] == 1 and c["src_path"].suffix.lower() in _VIDEO_EXTS]

        def add_derived_clips(
            pool: List[Dict[str, Any]],
            limit: int,
            category: str,
            mode: str,
        ) -> None:
            for i, item in enumerate(pool[:limit]):
                sid = f"hn_vid_{category}_{i:04d}"
                dst_tmp = tmp_root / f"{sid}.mp4"
                if mode == "low_light":
                    scale = float(lum_scales[i % len(lum_scales)])
                    metrics = create_low_light_clip(item["src_path"], dst_tmp, target_lum_range=lum_range, scale_factor=scale)
                else:
                    dur = float(short_durs[i % len(short_durs)])
                    metrics = create_short_clip(item["src_path"], dst_tmp, target_duration_s=dur)

                derived_rec = {
                    "sample_id": sid,
                    "src_stage_path": dst_tmp,
                    "ext": ".mp4",
                    "modality": "video",
                    "label": item["label"],
                    "true_label": "real" if item["label"] == 0 else "fake",
                    "method": "real" if item["label"] == 0 else item["method"],
                    "video_id": sid,
                    "identity": item["identity"],
                    "all_identities": item["all_identities"],
                    "source_video_id": item["source_video_id"],
                    "parent_id": item["source_video_id"],
                    "generator": item["generator"],
                    "hardneg_category": category,
                    "luminance_mean": metrics["luminance_mean"],
                    "duration_s": metrics["duration_s"],
                    "source": f"{item['source']} [{category}]",
                    "license": item["license"],
                    "sha256": sha256_file(dst_tmp),
                    "dhash": compute_video_dhash(dst_tmp) or "",
                }
                reasons = check_candidate_against_eval(derived_rec, eval_idx, "video", near_dup_cfg, retrain_ok)
                if reasons:
                    rejected.append({"file": sid, "reasons": ";".join(reasons)})
                    continue
                staged_records.append(derived_rec)

        add_derived_clips(ffpp_real_videos, int(quotas.get("low_light_real_max", 100)), "low_light_real", "low_light")
        add_derived_clips(ffpp_fake_videos, int(quotas.get("low_light_fake_max", 100)), "low_light_fake", "low_light")
        add_derived_clips(ffpp_real_videos, int(quotas.get("short_clip_real_max", 100)), "short_clip_real", "short_clip")
        add_derived_clips(ffpp_fake_videos, int(quotas.get("short_clip_fake_max", 100)), "short_clip_fake", "short_clip")

        if not staged_records:
            raise MissingRawDataError(
                "All discovered raw video items were rejected by evaluation-leakage filters or yielded 0 usable clips."
            )

        train_recs, val_recs = group_train_val_split(
            staged_records,
            val_ratio=float(cfg.get("val_ratio", 0.15)),
            seed=int(cfg.get("seed", 42)),
        )

        all_split = train_recs + val_recs
        final_rows: List[Dict[str, Any]] = []
        for rec in all_split:
            cls_dir = "real" if rec["label"] == 0 else "fake"
            dest = out_dir / rec["split"] / cls_dir / f"{rec['sample_id']}{rec['ext']}"
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(rec["src_stage_path"], dest)
            rel_or_abs = _to_repo_rel(dest, repo_root)
            row = {k: rec.get(k, "") for k in VIDEO_CSV_FIELDS}
            row["sample_path"] = rel_or_abs
            row["path"] = str(dest.resolve())
            final_rows.append(row)

    train_rows = [r for r in final_rows if r["split"] == "train"]
    val_rows = [r for r in final_rows if r["split"] == "val"]

    _write_csv(out_dir / "labels.csv", final_rows, VIDEO_CSV_FIELDS)
    _write_csv(out_dir / "train.csv", train_rows, VIDEO_CSV_FIELDS)
    _write_csv(out_dir / "val.csv", val_rows, VIDEO_CSV_FIELDS)

    frame_rows: List[Dict[str, Any]] = []
    if bool(transforms.get("extract_face_frames", True)):
        frames_per_clip = int(transforms.get("frames_per_clip", 4))
        for clip_row in final_rows:
            cls_dir = "real" if clip_row["label"] == 0 else "fake"
            frame_dir = out_dir / "frames" / str(clip_row["split"]) / cls_dir
            extracted = _extract_clip_frames(
                Path(clip_row["path"]),
                frame_dir,
                clip_id=str(clip_row["sample_id"]),
                frames_per_clip=frames_per_clip,
            )
            for f_idx, f_path in enumerate(extracted):
                f_row = dict(clip_row)
                f_row["sample_id"] = f"{clip_row['sample_id']}_f{f_idx:02d}"
                f_row["sample_path"] = _to_repo_rel(f_path, repo_root)
                f_row["path"] = str(f_path.resolve())
                f_row["video_id"] = clip_row["sample_id"]
                f_row["sha256"] = sha256_file(f_path)
                frame_rows.append(f_row)

        _write_csv(out_dir / "frames_labels.csv", frame_rows, VIDEO_CSV_FIELDS)
        _write_csv(out_dir / "frames_train.csv", [r for r in frame_rows if r["split"] == "train"], VIDEO_CSV_FIELDS)
        _write_csv(out_dir / "frames_val.csv", [r for r in frame_rows if r["split"] == "val"], VIDEO_CSV_FIELDS)

    audit = audit_modality_pool(
        final_rows,
        eval_idx=eval_idx,
        modality="video",
        near_dup_cfg=near_dup_cfg,
        allowed_retrain_generators=retrain_ok,
        check_files_exist=True,
        repo_root=repo_root,
    )
    audit["frame_count_extracted"] = len(frame_rows)
    audit["rejected_count"] = len(rejected)
    audit["rejected_samples"] = rejected[:15]
    return audit

