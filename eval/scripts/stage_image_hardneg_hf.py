#!/usr/bin/env python3
"""
Stream and curate OpenFake image hard negatives with whole-generator holdout
and Task 7 fail-closed leakage auditing.

Splits created under ``--output-dir``:
  - ``train_labels.csv`` & ``train/{real,fake}/``   (balanced 1:1, seen generators only)
  - ``val_labels.csv`` & ``val/{real,fake}/``       (balanced 1:1, seen generators only)
  - ``labels.csv``                                  (combined train + val for Task 7 audit)
  - ``heldout_generators_labels.csv`` & ``heldout_generators/{real,fake}/``
  - ``heldout_web_reddit_labels.csv`` & ``heldout_web_reddit/{real,fake}/``
  - ``curation_audit.json``                         (6-axis Task 7 + cross-split audit proof)

Usage:
  # Inspect generators present in ComplexDataLab/OpenFake without downloading images:
  py -3.12 eval/scripts/stage_image_hardneg_hf.py --list-generators

  # Curate balanced leakage-audited splits (recommended on Colab/Kaggle GPU):
  py -3.12 eval/scripts/stage_image_hardneg_hf.py --clean \
      --output-dir eval/data/hardneg/image_hf \
      --train-per-class 1500 --val-per-class 250 \
      --heldout-gen-per-class 300 --heldout-web-per-class 300
"""

from __future__ import annotations

import argparse
import collections
import copy
import csv
import ctypes
import gc
import json
import random
import shutil
import sys
import time
import urllib.request
from datetime import datetime, timezone
from io import BytesIO
from pathlib import Path
from typing import Any, Callable, Dict, Iterable, List, Optional, Sequence, Set, Tuple, Union

from PIL import Image

REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from eval.hardneg.config import load_hardneg_config, resolve_path  # noqa: E402
from eval.hardneg.eval_index import ModalityEvalIndex, build_protected_eval_index  # noqa: E402
from eval.hardneg.hashing import (  # noqa: E402
    compute_image_dhash,
    compute_image_file_dhash,
    hamming_distance,
    sha256_file,
)
from eval.hardneg.image_curator import IMAGE_CSV_FIELDS  # noqa: E402
from eval.hardneg.leakage import audit_modality_pool, check_candidate_against_eval  # noqa: E402

DEFAULT_DISJOINT_JPEG_QUALITIES: Tuple[int, ...] = (30, 45, 65, 82)
DEFAULT_DISJOINT_RESIZE_SCALES: Tuple[float, ...] = (0.35, 0.60, 0.85)
BLOCKED_EVAL_JPEG_QUALITIES: frozenset[int] = frozenset({25, 40, 50, 60, 75, 90})
BLOCKED_EVAL_RESIZE_SCALES: frozenset[float] = frozenset({0.25, 0.4, 0.5, 0.75})

_NON_GENERATOR_LABELS = frozenset({"", "real", "human", "original", "none", "unknown"})
_TRIVIAL_DHASHES = frozenset({"0" * 16, "f" * 16})
_OPENFAKE_LICENSE = "OpenFake HF dataset (research/non-commercial subsets — verify per generator)"
_OPENFAKE_WANTED_COLUMNS: Tuple[str, ...] = (
    "image",
    "label",
    "model",
    "type",
    "release_date",
    "row_id",
    "image_sha256",
    "license",
)


def _release_memory() -> None:
    """Release Python garbage, PyArrow memory pool buffers, and glibc heap arenas."""
    gc.collect()
    pa_mod = sys.modules.get("pyarrow")
    if pa_mod is not None:
        try:
            pa_mod.default_memory_pool().release_unused()
        except Exception:
            pass
    if sys.platform.startswith("linux"):
        try:
            ctypes.CDLL("libc.so.6").malloc_trim(0)
        except Exception:
            pass


def _rss_mb() -> Optional[float]:
    """Return current process RSS in MB if psutil is available."""
    try:
        import psutil

        return psutil.Process().memory_info().rss / 1e6
    except Exception:
        return None


def validate_disjoint_augmentations(
    jpeg_qualities: Sequence[int],
    resize_scales: Sequence[float],
) -> None:
    """Fail closed if any training augmentation level overlaps evaluation variants."""
    bad_jpeg = sorted(int(q) for q in jpeg_qualities if int(q) in BLOCKED_EVAL_JPEG_QUALITIES)
    if bad_jpeg:
        raise ValueError(
            f"Training JPEG qualities {bad_jpeg} overlap blocked evaluation levels "
            f"{sorted(BLOCKED_EVAL_JPEG_QUALITIES)}"
        )
    bad_resize = [
        float(s)
        for s in resize_scales
        if any(abs(float(s) - ev) < 1e-6 for ev in BLOCKED_EVAL_RESIZE_SCALES)
    ]
    if bad_resize:
        raise ValueError(
            f"Training resize scales {bad_resize} overlap blocked evaluation levels "
            f"{sorted(BLOCKED_EVAL_RESIZE_SCALES)}"
        )


def _norm_gen(value: Any) -> str:
    return str(value or "").strip().lower()


def _parse_label(raw: Any) -> Optional[int]:
    if raw in (0, "0"):
        return 0
    if raw in (1, "1"):
        return 1
    token = str(raw or "").strip().lower()
    if token in {"real", "authentic", "human", "original"}:
        return 0
    if token in {"fake", "synthetic", "ai", "generated"}:
        return 1
    return None


def _coerce_pil_rgb(img_obj: Any) -> Optional[Image.Image]:
    if img_obj is None:
        return None
    try:
        if isinstance(img_obj, Image.Image):
            return img_obj.convert("RGB")
        if isinstance(img_obj, (bytes, bytearray)):
            with Image.open(BytesIO(img_obj)) as im:
                return im.convert("RGB")
        if isinstance(img_obj, dict):
            if img_obj.get("bytes") is not None:
                with Image.open(BytesIO(img_obj["bytes"])) as im:
                    return im.convert("RGB")
            if img_obj.get("path"):
                with Image.open(img_obj["path"]) as im:
                    return im.convert("RGB")
        if isinstance(img_obj, (str, Path)) and Path(img_obj).is_file():
            with Image.open(img_obj) as im:
                return im.convert("RGB")
    except Exception:
        return None
    return None


def normalize_openfake_row(
    row: Dict[str, Any],
    config_name: str,
    split_name: str,
) -> Optional[Dict[str, Any]]:
    """Normalize a single ComplexDataLab/OpenFake record into canonical fields."""
    label = _parse_label(row.get("label"))
    if label is None:
        return None
    img = _coerce_pil_rgb(row.get("image"))
    if img is None:
        return None

    raw_model = _norm_gen(row.get("model"))
    if label == 0:
        generator = "real"
    else:
        generator = raw_model or f"{config_name}_unknown_fake"

    row_id = str(row.get("row_id") or row.get("id") or "").strip()
    orig_sha = str(row.get("image_sha256") or row.get("sha256") or "").strip().lower()
    source_tag = f"ComplexDataLab/OpenFake:{config_name}/{split_name}"
    if label == 0 and raw_model:
        source_tag = f"{source_tag}:{raw_model}"

    return {
        "image": img,
        "label": label,
        "generator": generator,
        "row_id": row_id,
        "orig_sha256": orig_sha,
        "media_type": str(row.get("type") or "image").strip().lower(),
        "release_date": str(row.get("release_date") or "").strip(),
        "source": source_tag,
        "license": str(row.get("license") or _OPENFAKE_LICENSE).strip(),
    }


def _to_repo_rel(path: Path, repo_root: Path) -> str:
    try:
        return path.resolve().relative_to(repo_root.resolve()).as_posix()
    except ValueError:
        return path.as_posix()


def _write_csv(path: Path, rows: List[Dict[str, Any]], fieldnames: Sequence[str]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", encoding="utf-8", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=fieldnames)
        writer.writeheader()
        for row in rows:
            writer.writerow({k: row.get(k, "") for k in fieldnames})


def _index_image_gate_subset(eval_idx: ModalityEvalIndex, repo_root: Path) -> int:
    """Explicitly index tracked gate smoke images in `eval/manifests/image_gate_subset.jsonl`."""
    gate_manifest = repo_root / "eval" / "manifests" / "image_gate_subset.jsonl"
    if not gate_manifest.is_file():
        return 0
    added = 0
    for line in gate_manifest.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        rec = json.loads(line)
        sid = str(rec.get("sample_id") or "").strip()
        if sid:
            eval_idx.source_ids.add(sid)
        sha = str(rec.get("sha256") or "").strip().lower()
        if sha:
            eval_idx.sha256s.add(sha)
        rel = str(rec.get("path") or "").strip()
        if rel:
            img_p = resolve_path(rel, repo_root=repo_root)
            if img_p.is_file():
                eval_idx.sha256s.add(sha256_file(img_p))
                dh = compute_image_file_dhash(img_p)
                if dh and dh not in _TRIVIAL_DHASHES:
                    eval_idx.dhashes.setdefault(dh, sid or img_p.stem)
        added += 1
    return added


def _is_near_dup(dhash: str, seen_dhashes: Sequence[str], max_hamming: int) -> bool:
    if not dhash or dhash in _TRIVIAL_DHASHES:
        return False
    for prev in seen_dhashes:
        if prev and prev not in _TRIVIAL_DHASHES and hamming_distance(dhash, prev) <= max_hamming:
            return True
    return False


def _save_normalized_png(img: Image.Image, dst: Path, max_side: int) -> Tuple[int, int]:
    dst.parent.mkdir(parents=True, exist_ok=True)
    rgb = img.convert("RGB")
    if max(rgb.size) > max_side:
        rgb.thumbnail((max_side, max_side))
    rgb.save(dst, format="PNG")
    return rgb.size


def _collect_split(
    split_name: str,
    iter_specs: Sequence[
        Tuple[Union[Iterable[Dict[str, Any]], Callable[[], Iterable[Dict[str, Any]]]], str, str, Optional[int]]
    ],
    target_per_class: int,
    output_dir: Path,
    repo_root: Path,
    eval_idx: ModalityEvalIndex,
    near_dup_cfg: Dict[str, Any],
    max_hamming: int,
    max_side: int,
    blocked_generators: Set[str],
    global_seen_shas: Set[str],
    global_seen_source_ids: Set[str],
    global_seen_dhashes: List[str],
    max_scan_multiplier: int = 20,
) -> Tuple[List[Dict[str, Any]], Dict[str, int]]:
    """Collect up to ``target_per_class`` balanced real & fake PNGs for one split (low-RAM lazy)."""
    rows: List[Dict[str, Any]] = []
    counts = {0: 0, 1: 0}
    rejects: Dict[str, int] = collections.Counter()
    seq_idx = 0
    max_scan = max(200, target_per_class * 2 * max_scan_multiplier)

    for iter_or_factory, cfg_name, src_split, forced_label in iter_specs:
        if counts[0] >= target_per_class and counts[1] >= target_per_class:
            break
        iterator = iter_or_factory() if callable(iter_or_factory) else iter_or_factory
        scanned = 0
        try:
            for raw_row in iterator:
                if counts[0] >= target_per_class and counts[1] >= target_per_class:
                    break
                scanned += 1
                if scanned > max_scan:
                    break

                # Filter metadata BEFORE decoding image bytes into PIL to keep RAM minimal.
                parsed_lab = _parse_label(raw_row.get("label"))
                if parsed_lab is None:
                    rejects["invalid_row"] += 1
                    continue
                label = int(forced_label if forced_label is not None else parsed_lab)
                if counts[label] >= target_per_class:
                    continue

                raw_model = _norm_gen(raw_row.get("model"))
                gen = "real" if label == 0 else (raw_model or f"{cfg_name}_unknown_fake")
                if label == 1 and gen in blocked_generators:
                    rejects["generator_blocked"] += 1
                    continue

                orig_sha = str(raw_row.get("image_sha256") or raw_row.get("sha256") or "").strip().lower()
                row_id = str(raw_row.get("row_id") or raw_row.get("id") or "").strip()
                if orig_sha and (orig_sha in global_seen_shas or orig_sha in eval_idx.sha256s):
                    rejects["sha256_overlap"] += 1
                    continue
                if row_id and (row_id in global_seen_source_ids or row_id in eval_idx.source_ids):
                    rejects["source_overlap"] += 1
                    continue

                norm = normalize_openfake_row(raw_row, cfg_name, src_split)
                if norm is None:
                    rejects["invalid_row"] += 1
                    continue

                img_obj = norm["image"]
                try:
                    pre_dh = compute_image_dhash(img_obj)
                    if _is_near_dup(pre_dh, global_seen_dhashes, max_hamming):
                        rejects["cross_split_neardup"] += 1
                        continue

                    cls_dir = "real" if label == 0 else "fake"
                    sid = f"hf_{split_name}_{cls_dir}_{seq_idx:05d}"
                    source_id = row_id or sid
                    identity = f"img_id_{source_id}"
                    dst = output_dir / split_name / cls_dir / f"{sid}.png"

                    w, h = _save_normalized_png(img_obj, dst, max_side=max_side)
                finally:
                    try:
                        img_obj.close()
                    except Exception:
                        pass

                file_sha = sha256_file(dst)
                file_dh = compute_image_file_dhash(dst) or pre_dh or ""

                if file_sha in global_seen_shas or _is_near_dup(file_dh, global_seen_dhashes, max_hamming):
                    dst.unlink(missing_ok=True)
                    rejects["post_encode_dup"] += 1
                    continue

                cat_prefix = "matched_real" if label == 0 else f"web_fake_{gen}"
                rec = {
                    "sample_id": sid,
                    "sample_path": _to_repo_rel(dst, repo_root),
                    "path": str(dst.resolve()),
                    "modality": "image",
                    "label": label,
                    "true_label": cls_dir,
                    "split": split_name,
                    "identity": identity,
                    "source_id": source_id,
                    "parent_id": sid,
                    "generator": gen,
                    "hardneg_category": f"{split_name}_{cat_prefix}",
                    "jpeg_quality": "clean",
                    "width": w,
                    "height": h,
                    "source": norm["source"],
                    "license": norm["license"],
                    "sha256": file_sha,
                    "dhash": file_dh,
                }

                eval_reasons = check_candidate_against_eval(
                    rec, eval_idx, "image", near_dup_cfg, set()
                )
                if eval_reasons:
                    dst.unlink(missing_ok=True)
                    rejects[eval_reasons[0].split(":", 1)[0]] += 1
                    continue

                global_seen_shas.add(file_sha)
                if orig_sha:
                    global_seen_shas.add(orig_sha)
                global_seen_source_ids.add(source_id)
                if file_dh and file_dh not in _TRIVIAL_DHASHES:
                    global_seen_dhashes.append(file_dh)

                rows.append(rec)
                counts[label] += 1
                seq_idx += 1

                total_saved = counts[0] + counts[1]
                if total_saved % 100 == 0:
                    _release_memory()
                    rss = _rss_mb()
                    rss_str = f", rss={rss:.0f}MB" if rss is not None else ""
                    print(
                        f"[{split_name}] saved {total_saved}/{target_per_class * 2} "
                        f"(real={counts[0]}, fake={counts[1]}, scanned={scanned}{rss_str})",
                        flush=True,
                    )
        finally:
            try:
                close_fn = getattr(iterator, "close", None)
                if callable(close_fn):
                    close_fn()
            except Exception:
                pass
            del iterator
            _release_memory()

    print(
        f"[{split_name}] done: real={counts[0]}, fake={counts[1]}, rejects={dict(rejects)}",
        flush=True,
    )

    # Enforce strict 1:1 class balance per split by trimming excess from the majority class
    min_count = min(counts[0], counts[1])
    if counts[0] != counts[1]:
        kept: List[Dict[str, Any]] = []
        trimmed_counts = {0: 0, 1: 0}
        for r in rows:
            lab = int(r["label"])
            if trimmed_counts[lab] < min_count:
                kept.append(r)
                trimmed_counts[lab] += 1
            else:
                Path(r["path"]).unlink(missing_ok=True)
        rows = kept

    return rows, dict(rejects)


def _cross_split_overlap_audit(
    splits: Dict[str, List[Dict[str, Any]]],
    max_hamming: int,
) -> Dict[str, Any]:
    names = sorted(splits.keys())
    sha_hits: List[str] = []
    src_hits: List[str] = []
    dhash_hits: List[str] = []
    for i in range(len(names)):
        for j in range(i + 1, len(names)):
            a_name, b_name = names[i], names[j]
            a_shas = {r["sha256"] for r in splits[a_name]}
            b_shas = {r["sha256"] for r in splits[b_name]}
            for h in sorted(a_shas & b_shas):
                sha_hits.append(f"{a_name}<->{b_name}:{h[:12]}")

            a_srcs = {r["source_id"] for r in splits[a_name]}
            b_srcs = {r["source_id"] for r in splits[b_name]}
            for s in sorted(a_srcs & b_srcs):
                src_hits.append(f"{a_name}<->{b_name}:{s}")

            a_dhs = [(r["sample_id"], r["dhash"]) for r in splits[a_name] if r["dhash"] and r["dhash"] not in _TRIVIAL_DHASHES]
            for br in splits[b_name]:
                bdh = br["dhash"]
                if not bdh or bdh in _TRIVIAL_DHASHES:
                    continue
                for asid, adh in a_dhs:
                    if hamming_distance(adh, bdh) <= max_hamming:
                        dhash_hits.append(f"{asid}<->{br['sample_id']}")
                        break

    train_val_gens = {
        _norm_gen(r["generator"])
        for s in ("train", "val")
        for r in splits.get(s, [])
        if int(r["label"]) == 1 and _norm_gen(r["generator"]) not in _NON_GENERATOR_LABELS
    }
    heldout_gens = {
        _norm_gen(r["generator"])
        for r in splits.get("heldout_generators", [])
        if int(r["label"]) == 1 and _norm_gen(r["generator"]) not in _NON_GENERATOR_LABELS
    }
    gen_overlap = sorted(train_val_gens & heldout_gens)

    return {
        "sha256_overlaps": sha_hits,
        "source_id_overlaps": src_hits,
        "dhash_overlaps": dhash_hits,
        "heldout_generator_overlap": gen_overlap,
        "whole_generator_disjoint": len(gen_overlap) == 0,
        "train_val_generators": sorted(train_val_gens),
        "heldout_generators": sorted(heldout_gens),
        "passed": not (sha_hits or src_hits or dhash_hits or gen_overlap),
    }


def curate_from_iterators(
    output_dir: Path,
    train_iter: Union[Iterable[Dict[str, Any]], Callable[[], Iterable[Dict[str, Any]]]],
    val_iter: Union[Iterable[Dict[str, Any]], Callable[[], Iterable[Dict[str, Any]]]],
    heldout_gen_iter: Union[Iterable[Dict[str, Any]], Callable[[], Iterable[Dict[str, Any]]]],
    heldout_web_iter: Union[Iterable[Dict[str, Any]], Callable[[], Iterable[Dict[str, Any]]]],
    civitai_train_iter: Optional[Union[Iterable[Dict[str, Any]], Callable[[], Iterable[Dict[str, Any]]]]] = None,
    train_per_class: int = 1500,
    val_per_class: int = 250,
    heldout_gen_per_class: int = 300,
    heldout_web_per_class: int = 300,
    extra_holdout_generators: Sequence[str] = (),
    jpeg_qualities: Sequence[int] = DEFAULT_DISJOINT_JPEG_QUALITIES,
    resize_scales: Sequence[float] = DEFAULT_DISJOINT_RESIZE_SCALES,
    max_side: int = 768,
    clean: bool = False,
    repo_root: Path = REPO_ROOT,
    cfg: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """Curate balanced, leakage-audited splits from any OpenFake-shaped row iterators."""
    validate_disjoint_augmentations(jpeg_qualities, resize_scales)

    hardneg_cfg = copy.deepcopy(cfg) if cfg is not None else load_hardneg_config()
    near_dup_cfg = hardneg_cfg.get("near_dup") or {}
    max_hamming = int(near_dup_cfg.get("image_dhash_max_hamming", 6))

    eval_index_all = build_protected_eval_index(hardneg_cfg, repo_root=repo_root)
    eval_idx = eval_index_all.image
    gate_indexed = _index_image_gate_subset(eval_idx, repo_root=repo_root)

    out_dir = Path(output_dir)
    if clean and out_dir.exists():
        shutil.rmtree(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)

    global_seen_shas: Set[str] = set()
    global_seen_source_ids: Set[str] = set()
    global_seen_dhashes: List[str] = []

    explicit_blocked = {
        _norm_gen(g)
        for g in list(eval_idx.blocked_generators) + list(extra_holdout_generators)
        if _norm_gen(g) not in _NON_GENERATOR_LABELS
    }

    # 1. Curate evaluation splits FIRST so their generators and fingerprints cannot leak into train/val.
    heldout_gen_rows, rej_hg = _collect_split(
        split_name="heldout_generators",
        iter_specs=[(heldout_gen_iter, "core", "test", None)],
        target_per_class=heldout_gen_per_class,
        output_dir=out_dir,
        repo_root=repo_root,
        eval_idx=eval_idx,
        near_dup_cfg=near_dup_cfg,
        max_hamming=max_hamming,
        max_side=max_side,
        blocked_generators=set(),
        global_seen_shas=global_seen_shas,
        global_seen_source_ids=global_seen_source_ids,
        global_seen_dhashes=global_seen_dhashes,
    )

    heldout_discovered_gens = {
        _norm_gen(r["generator"])
        for r in heldout_gen_rows
        if int(r["label"]) == 1 and _norm_gen(r["generator"]) not in _NON_GENERATOR_LABELS
    }
    blocked_for_train_val = explicit_blocked | heldout_discovered_gens
    eval_idx.blocked_generators.update(blocked_for_train_val)

    heldout_web_rows, rej_hw = _collect_split(
        split_name="heldout_web_reddit",
        iter_specs=[(heldout_web_iter, "reddit", "test", None)],
        target_per_class=heldout_web_per_class,
        output_dir=out_dir,
        repo_root=repo_root,
        eval_idx=eval_idx,
        near_dup_cfg=near_dup_cfg,
        max_hamming=max_hamming,
        max_side=max_side,
        blocked_generators=set(),
        global_seen_shas=global_seen_shas,
        global_seen_source_ids=global_seen_source_ids,
        global_seen_dhashes=global_seen_dhashes,
    )

    # 2. Curate val & train strictly excluding all protected eval sets AND held-out generators/images.
    val_rows, rej_val = _collect_split(
        split_name="val",
        iter_specs=[(val_iter, "core", "validation", None)],
        target_per_class=val_per_class,
        output_dir=out_dir,
        repo_root=repo_root,
        eval_idx=eval_idx,
        near_dup_cfg=near_dup_cfg,
        max_hamming=max_hamming,
        max_side=max_side,
        blocked_generators=blocked_for_train_val,
        global_seen_shas=global_seen_shas,
        global_seen_source_ids=global_seen_source_ids,
        global_seen_dhashes=global_seen_dhashes,
    )

    train_specs: List[Tuple[Iterable[Dict[str, Any]], str, str, Optional[int]]] = [
        (train_iter, "core", "train", None)
    ]
    if civitai_train_iter is not None:
        train_specs.append((civitai_train_iter, "supplement_civitai", "train", 1))

    train_rows, rej_tr = _collect_split(
        split_name="train",
        iter_specs=train_specs,
        target_per_class=train_per_class,
        output_dir=out_dir,
        repo_root=repo_root,
        eval_idx=eval_idx,
        near_dup_cfg=near_dup_cfg,
        max_hamming=max_hamming,
        max_side=max_side,
        blocked_generators=blocked_for_train_val,
        global_seen_shas=global_seen_shas,
        global_seen_source_ids=global_seen_source_ids,
        global_seen_dhashes=global_seen_dhashes,
    )

    train_val_rows = train_rows + val_rows
    _write_csv(out_dir / "labels.csv", train_val_rows, IMAGE_CSV_FIELDS)
    _write_csv(out_dir / "train_labels.csv", train_rows, IMAGE_CSV_FIELDS)
    _write_csv(out_dir / "val_labels.csv", val_rows, IMAGE_CSV_FIELDS)
    _write_csv(out_dir / "heldout_generators_labels.csv", heldout_gen_rows, IMAGE_CSV_FIELDS)
    _write_csv(out_dir / "heldout_web_reddit_labels.csv", heldout_web_rows, IMAGE_CSV_FIELDS)

    task7_audit = audit_modality_pool(
        train_val_rows,
        eval_idx=eval_idx,
        modality="image",
        near_dup_cfg=near_dup_cfg,
        allowed_retrain_generators=set(),
        check_files_exist=True,
        repo_root=repo_root,
    )
    cross_split = _cross_split_overlap_audit(
        {
            "train": train_rows,
            "val": val_rows,
            "heldout_generators": heldout_gen_rows,
            "heldout_web_reddit": heldout_web_rows,
        },
        max_hamming=max_hamming,
    )
    immutability = eval_index_all.verify_immutability()

    splits_nonempty = all(
        len(s) > 0 for s in (train_rows, val_rows, heldout_gen_rows, heldout_web_rows)
    )
    overall_pass = bool(
        task7_audit.get("passed") is True
        and cross_split["passed"]
        and immutability["intact"]
        and splits_nonempty
    )

    report: Dict[str, Any] = {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "status": "PASS" if overall_pass else "FAIL",
        "output_dir": str(out_dir),
        "gate_subset_indexed": gate_indexed,
        "disjoint_augmentations": {
            "train_jpeg_qualities": [int(q) for q in jpeg_qualities],
            "train_resize_scales": [float(s) for s in resize_scales],
            "blocked_eval_jpeg_qualities": sorted(BLOCKED_EVAL_JPEG_QUALITIES),
            "blocked_eval_resize_scales": sorted(BLOCKED_EVAL_RESIZE_SCALES),
        },
        "counts": {
            "train": len(train_rows),
            "val": len(val_rows),
            "heldout_generators": len(heldout_gen_rows),
            "heldout_web_reddit": len(heldout_web_rows),
        },
        "rejections": {
            "heldout_generators": rej_hg,
            "heldout_web_reddit": rej_hw,
            "val": rej_val,
            "train": rej_tr,
        },
        "blocked_train_generators": sorted(blocked_for_train_val),
        "cross_split_audit": cross_split,
        "task7_audit": task7_audit,
        "protected_eval_immutability": immutability,
    }

    audit_path = out_dir / "curation_audit.json"
    audit_path.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")

    if not overall_pass:
        raise RuntimeError(
            f"Hard-negative curation audit FAILED (see {audit_path}): "
            f"task7_passed={task7_audit.get('passed')}, cross_split={cross_split['passed']}, "
            f"immutability={immutability['intact']}, splits_nonempty={splits_nonempty}"
        )
    return report


def list_openfake_generators(repo_id: str = "ComplexDataLab/OpenFake", sample_len: int = 100) -> Dict[str, Any]:
    """Query HF datasets-server preview rows to list generators across OpenFake splits."""
    encoded = urllib.request.quote(repo_id, safe="")
    targets = [
        ("core", "train"),
        ("core", "validation"),
        ("core", "test"),
        ("reddit", "test"),
        ("supplement_civitai", "train"),
    ]
    summary: Dict[str, Any] = {"repo_id": repo_id, "splits": {}}
    for cfg_name, split_name in targets:
        url = (
            f"https://datasets-server.huggingface.co/rows"
            f"?dataset={encoded}&config={cfg_name}&split={split_name}&offset=0&length={sample_len}"
        )
        try:
            with urllib.request.urlopen(url, timeout=20) as resp:
                data = json.loads(resp.read().decode("utf-8"))
            counts = collections.Counter(
                (str(r["row"].get("label")), _norm_gen(r["row"].get("model")))
                for r in data.get("rows", [])
            )
            summary["splits"][f"{cfg_name}/{split_name}"] = {
                "num_rows_total": data.get("num_rows_total"),
                "sample_counts": [
                    {"label": lab, "generator": gen, "count": cnt}
                    for (lab, gen), cnt in counts.most_common(30)
                ],
            }
        except Exception as exc:
            summary["splits"][f"{cfg_name}/{split_name}"] = {"error": str(exc)}
    return summary


def _resolve_openfake_shards(
    repo_id: str,
    config_name: str,
    split_name: str,
    fs: Any,
) -> Tuple[List[str], Optional[str]]:
    """Resolve Parquet shard paths for an OpenFake config/split via HfFileSystem."""
    pattern = f"datasets/{repo_id}/{config_name}/{split_name}-*.parquet"
    shards = sorted(fs.glob(pattern))
    if shards:
        return shards, None

    encoded = urllib.request.quote(repo_id, safe="")
    url = (
        f"https://datasets-server.huggingface.co/parquet"
        f"?dataset={encoded}&config={config_name}&split={split_name}"
    )
    fallback_shards: List[str] = []
    try:
        req = urllib.request.Request(url, headers={"User-Agent": "aegis-openfake-curator/1.0"})
        with urllib.request.urlopen(req, timeout=20) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        for entry in data.get("parquet_files", []):
            if entry.get("config") == config_name and entry.get("split") == split_name:
                filename = str(entry.get("filename") or "").strip()
                if filename:
                    fallback_shards.append(
                        f"datasets/{repo_id}@refs/convert/parquet/{config_name}/{split_name}/{filename}"
                    )
    except Exception as exc:
        raise RuntimeError(
            f"Failed to discover Parquet shards for {repo_id} ({config_name}/{split_name}): {exc}"
        ) from exc

    if fallback_shards:
        return sorted(fallback_shards), "refs/convert/parquet"

    raise RuntimeError(f"No Parquet shards found for {repo_id} ({config_name}/{split_name})")


def _iter_parquet_file_rows(
    file_obj: Any,
    seed: int,
    max_row_groups: Optional[int] = None,
    row_group_indices: Optional[Sequence[int]] = None,
) -> Iterable[Dict[str, Any]]:
    """Yield rows from one Parquet file reading strictly ONE row group at a time."""
    import pyarrow.parquet as pq

    pf = pq.ParquetFile(file_obj)
    available = set(pf.schema_arrow.names)
    wanted_cols = [c for c in _OPENFAKE_WANTED_COLUMNS if c in available]
    if not wanted_cols:
        return

    rng = random.Random(seed)
    if row_group_indices is not None:
        rg_order = list(row_group_indices)
    else:
        rg_order = list(range(pf.metadata.num_row_groups))
        rng.shuffle(rg_order)
        if max_row_groups is not None:
            rg_order = rg_order[: max(0, int(max_row_groups))]

    for rg_idx in rg_order:
        table = None
        cols = None
        try:
            table = pf.read_row_group(rg_idx, columns=wanted_cols, use_threads=False)
            num_rows = table.num_rows
            if num_rows == 0:
                continue
            cols = {name: table.column(name) for name in wanted_cols}
            row_indices = list(range(num_rows))
            rng.shuffle(row_indices)
            for idx in row_indices:
                yield {name: col[idx].as_py() for name, col in cols.items()}
        finally:
            if cols is not None:
                del cols
            if table is not None:
                del table
            _release_memory()


def stream_openfake_split(
    repo_id: str,
    config_name: str,
    split_name: str,
    seed: int = 42,
    buffer_size: int = 64,
) -> Iterable[Dict[str, Any]]:
    """Stream OpenFake Parquet shards via HfFileSystem, one row group in RAM at a time."""
    del buffer_size  # Kept for backwards-compatible signature.
    import pyarrow.parquet as pq
    from huggingface_hub import HfFileSystem

    fs = HfFileSystem()
    shards, revision_note = _resolve_openfake_shards(repo_id, config_name, split_name, fs)
    rng = random.Random(seed)
    shard_order = list(shards)
    rng.shuffle(shard_order)

    rgs_per_shard = 4 if len(shard_order) >= 20 else 12
    rev_str = f" via {revision_note}" if revision_note else ""
    print(
        f"[stream] {repo_id}:{config_name}/{split_name} -> {len(shard_order)} shards{rev_str} "
        f"(pass1={rgs_per_shard} rgs/shard)",
        flush=True,
    )

    def _open_and_iter_shard(
        shard_path: str,
        shard_seed: int,
        rg_slice: Optional[Tuple[Optional[int], Optional[int]]],
    ) -> Iterable[Dict[str, Any]]:
        last_exc: Optional[BaseException] = None
        for attempt in range(3):
            file_obj = None
            try:
                file_obj = fs.open(shard_path, "rb", block_size=2 * 1024 * 1024)
                pf_meta = pq.ParquetFile(file_obj).metadata
                num_rgs = pf_meta.num_row_groups
                rg_rng = random.Random(shard_seed)
                rg_order = list(range(num_rgs))
                rg_rng.shuffle(rg_order)
                start_i, end_i = rg_slice if rg_slice is not None else (None, None)
                selected = rg_order[start_i:end_i]
                if not selected:
                    return
                yield from _iter_parquet_file_rows(
                    file_obj,
                    seed=shard_seed,
                    row_group_indices=selected,
                )
                return
            except GeneratorExit:
                raise
            except Exception as exc:
                last_exc = exc
                if attempt < 2:
                    wait_s = 2 * (attempt + 1)
                    print(
                        f"[stream] retry {attempt + 1}/2 on {shard_path.rsplit('/', 1)[-1]} "
                        f"after error: {exc} (sleep {wait_s}s)",
                        flush=True,
                    )
                    time.sleep(wait_s)
            finally:
                if file_obj is not None:
                    try:
                        file_obj.close()
                    except Exception:
                        pass
                _release_memory()
        if last_exc is not None:
            raise last_exc

    # Pass 1: sample a few shuffled row groups per shard for cross-shard diversity.
    for shard_idx, shard_path in enumerate(shard_order):
        yield from _open_and_iter_shard(
            shard_path,
            shard_seed=seed * 10007 + shard_idx,
            rg_slice=(0, rgs_per_shard),
        )

    # Pass 2: visit remaining row groups only if pass 1 did not satisfy the split quota.
    for shard_idx, shard_path in enumerate(shard_order):
        yield from _open_and_iter_shard(
            shard_path,
            shard_seed=seed * 10007 + shard_idx,
            rg_slice=(rgs_per_shard, None),
        )


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        description="Stage balanced OpenFake image hard-negative splits with whole-generator holdout."
    )
    parser.add_argument("--output-dir", type=Path, default=REPO_ROOT / "eval" / "data" / "hardneg" / "image_hf")
    parser.add_argument("--repo-id", type=str, default="ComplexDataLab/OpenFake")
    parser.add_argument("--train-per-class", type=int, default=1500)
    parser.add_argument("--val-per-class", type=int, default=250)
    parser.add_argument("--heldout-gen-per-class", type=int, default=300)
    parser.add_argument("--heldout-web-per-class", type=int, default=300)
    parser.add_argument(
        "--holdout-generators",
        type=str,
        default="",
        help="Comma-separated extra fake generators to exclude from train/val.",
    )
    parser.add_argument("--include-civitai-train", action="store_true")
    parser.add_argument("--max-side", type=int, default=768)
    parser.add_argument("--seed", type=int, default=42)
    parser.add_argument("--clean", action="store_true")
    parser.add_argument("--list-generators", action="store_true")
    args = parser.parse_args(argv)

    if args.list_generators:
        print(json.dumps(list_openfake_generators(repo_id=args.repo_id), indent=2))
        return 0

    cfg = load_hardneg_config()
    hf_cfg = (cfg.get("image") or {}).get("hf_streaming") or {}
    jpeg_q = [int(q) for q in (hf_cfg.get("train_jpeg_qualities") or DEFAULT_DISJOINT_JPEG_QUALITIES)]
    resize_s = [float(s) for s in (hf_cfg.get("train_resize_scales") or DEFAULT_DISJOINT_RESIZE_SCALES)]

    extra_holdout = [g.strip() for g in args.holdout_generators.split(",") if g.strip()]

    # Construct each HF streaming split lazily one at a time so only one shuffle buffer lives in RAM.
    train_factory = lambda: stream_openfake_split(
        args.repo_id,
        hf_cfg.get("train_config", "core"),
        hf_cfg.get("train_split", "train"),
        seed=args.seed,
    )
    val_factory = lambda: stream_openfake_split(
        args.repo_id,
        hf_cfg.get("val_config", "core"),
        hf_cfg.get("val_split", "validation"),
        seed=args.seed + 1,
    )
    heldout_gen_factory = lambda: stream_openfake_split(
        args.repo_id,
        hf_cfg.get("heldout_generators_config", "core"),
        hf_cfg.get("heldout_generators_split", "test"),
        seed=args.seed + 2,
    )
    heldout_web_factory = lambda: stream_openfake_split(
        args.repo_id,
        hf_cfg.get("heldout_web_config", "reddit"),
        hf_cfg.get("heldout_web_split", "test"),
        seed=args.seed + 3,
    )
    civitai_factory = (
        (lambda: stream_openfake_split(
            args.repo_id,
            hf_cfg.get("civitai_train_config", "supplement_civitai"),
            hf_cfg.get("civitai_train_split", "train"),
            seed=args.seed + 4,
        ))
        if args.include_civitai_train
        else None
    )

    report = curate_from_iterators(
        output_dir=args.output_dir,
        train_iter=train_factory,
        val_iter=val_factory,
        heldout_gen_iter=heldout_gen_factory,
        heldout_web_iter=heldout_web_factory,
        civitai_train_iter=civitai_factory,
        train_per_class=args.train_per_class,
        val_per_class=args.val_per_class,
        heldout_gen_per_class=args.heldout_gen_per_class,
        heldout_web_per_class=args.heldout_web_per_class,
        extra_holdout_generators=extra_holdout,
        jpeg_qualities=jpeg_q,
        resize_scales=resize_s,
        max_side=args.max_side,
        clean=args.clean,
        repo_root=REPO_ROOT,
        cfg=cfg,
    )
    print(json.dumps(report["counts"], indent=2))
    print(f"Audit status: {report['status']} -> {args.output_dir / 'curation_audit.json'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
