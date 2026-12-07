"""Image hard-negative pool curator (web-sourced fakes + matched real + symmetric JPEG)."""

from __future__ import annotations

import csv
import json
import shutil
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from PIL import Image

from eval.hardneg.config import MissingRawDataError, REPO_ROOT, resolve_path
from eval.hardneg.eval_index import ModalityEvalIndex
from eval.hardneg.hashing import compute_image_dhash, compute_image_file_dhash, sha256_file
from eval.hardneg.leakage import (
    audit_modality_pool,
    check_candidate_against_eval,
    group_train_val_split,
)

_IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".webp", ".bmp"}

IMAGE_CSV_FIELDS = [
    "sample_id",
    "sample_path",
    "path",
    "modality",
    "label",
    "true_label",
    "split",
    "identity",
    "source_id",
    "parent_id",
    "generator",
    "hardneg_category",
    "jpeg_quality",
    "width",
    "height",
    "source",
    "license",
    "sha256",
    "dhash",
]


def _save_normalized_png(src_path: Path, dst_path: Path, max_side: int) -> Tuple[int, int]:
    dst_path.parent.mkdir(parents=True, exist_ok=True)
    with Image.open(src_path) as img:
        rgb = img.convert("RGB")
        if max(rgb.size) > max_side:
            rgb.thumbnail((max_side, max_side))
        rgb.save(dst_path, format="PNG")
        return rgb.size


def _save_jpeg_variant(src_path: Path, dst_path: Path, quality: int, max_side: int) -> Tuple[int, int]:
    dst_path.parent.mkdir(parents=True, exist_ok=True)
    with Image.open(src_path) as img:
        rgb = img.convert("RGB")
        if max(rgb.size) > max_side:
            rgb.thumbnail((max_side, max_side))
        rgb.save(dst_path, format="JPEG", quality=int(quality))
        return rgb.size


def _discover_image_candidates(
    root: Path,
    default_label: Optional[int],
    default_source: str,
    default_license: str,
    default_generator: str,
) -> List[Dict[str, Any]]:
    """Discover image candidates from manifest.csv, manifest.json, or directory layout."""
    candidates: List[Dict[str, Any]] = []

    for csv_name in ("manifest.csv", "labels.csv"):
        mpath = root / csv_name
        if not mpath.is_file():
            continue
        with open(mpath, "r", encoding="utf-8-sig", newline="") as fh:
            for i, row in enumerate(csv.DictReader(fh)):
                raw_p = Path(row.get("path") or row.get("sample_path") or "")
                p = raw_p if raw_p.is_absolute() else root / raw_p
                if not p.is_file():
                    continue
                raw_lab = str(row.get("label") or row.get("true_label") or "").strip().lower()
                label = 0 if raw_lab in {"0", "real", "authentic"} else 1
                gen = (row.get("generator") or ("real" if label == 0 else default_generator)).strip()
                sid = (row.get("id") or row.get("sample_id") or p.stem or f"img_{i}").strip()
                candidates.append(
                    {
                        "src_path": p,
                        "label": label,
                        "identity": (row.get("identity") or f"img_id_{sid}").strip(),
                        "source_id": (row.get("source_id") or row.get("parent_id") or sid).strip(),
                        "generator": "real" if label == 0 else gen,
                        "source": (row.get("source") or default_source).strip(),
                        "license": (row.get("license") or default_license).strip(),
                        "sha256": sha256_file(p),
                        "dhash": compute_image_file_dhash(p) or "",
                    }
                )
        if candidates:
            return candidates

    jpath = root / "manifest.json"
    if jpath.is_file():
        items = json.loads(jpath.read_text(encoding="utf-8"))
        for i, row in enumerate(items if isinstance(items, list) else items.get("samples", [])):
            raw_p = Path(row.get("path") or "")
            p = raw_p if raw_p.is_absolute() else root / raw_p
            if not p.is_file():
                continue
            raw_lab = str(row.get("label", "1")).strip().lower()
            label = 0 if raw_lab in {"0", "real", "authentic"} else 1
            gen = str(row.get("generator") or ("real" if label == 0 else default_generator)).strip()
            sid = str(row.get("id") or p.stem or f"img_{i}")
            candidates.append(
                {
                    "src_path": p,
                    "label": label,
                    "identity": str(row.get("identity") or f"img_id_{sid}"),
                    "source_id": str(row.get("source_id") or sid),
                    "generator": "real" if label == 0 else gen,
                    "source": str(row.get("source") or default_source),
                    "license": str(row.get("license") or default_license),
                    "sha256": sha256_file(p),
                    "dhash": compute_image_file_dhash(p) or "",
                }
            )
        if candidates:
            return candidates

    for p in sorted(root.rglob("*")):
        if not p.is_file() or p.suffix.lower() not in _IMAGE_EXTS:
            continue
        parts_lower = [part.lower() for part in p.parts]
        if default_label is not None:
            label = default_label
        elif "real" in parts_lower or "authentic" in parts_lower:
            label = 0
        else:
            label = 1

        if label == 0:
            gen = "real"
        else:
            parent_name = p.parent.name
            gen = parent_name if parent_name.lower() not in {"fake", "synthetic", root.name.lower()} else default_generator

        sid = p.stem
        candidates.append(
            {
                "src_path": p,
                "label": label,
                "identity": f"img_id_{sid}",
                "source_id": f"img_src_{sid}",
                "generator": gen,
                "source": default_source,
                "license": default_license,
                "sha256": sha256_file(p),
                "dhash": compute_image_file_dhash(p) or "",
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


def curate_image_pool(
    cfg: Dict[str, Any],
    eval_idx: ModalityEvalIndex,
    output_dir: Optional[Path] = None,
    web_root: Optional[Path] = None,
    matched_real_root: Optional[Path] = None,
    clean: bool = False,
    repo_root: Path = REPO_ROOT,
) -> Dict[str, Any]:
    """Curate leakage-free image hard-negative pool with matched reals & symmetric JPEG."""
    icfg = cfg["image"]
    near_dup_cfg = cfg.get("near_dup") or {}
    out_dir = Path(output_dir) if output_dir else resolve_path(icfg["output_dir"], repo_root)

    web_path = Path(web_root) if web_root else resolve_path(icfg["sources"]["web_hardneg_root"], repo_root)
    real_path = Path(matched_real_root) if matched_real_root else resolve_path(icfg["sources"]["matched_real_root"], repo_root)
    openfake_path = resolve_path(icfg["sources"]["openfake_train_root"], repo_root)

    candidates: List[Dict[str, Any]] = []
    if web_path.exists():
        candidates.extend(
            _discover_image_candidates(
                web_path,
                default_label=None,
                default_source="Web-sourced AI/Real hard-negative pool (external)",
                default_license="Mixed per-source web terms (research only — audit per subset)",
                default_generator="web_diffusion_gan",
            )
        )
    if real_path.exists():
        candidates.extend(
            _discover_image_candidates(
                real_path,
                default_label=0,
                default_source="Matched real photographs (external)",
                default_license="Permissive / CC0 / Research photography",
                default_generator="real",
            )
        )
    if openfake_path.exists() and (not web_path.exists() or not any(c["label"] == 1 for c in candidates)):
        candidates.extend(
            _discover_image_candidates(
                openfake_path,
                default_label=None,
                default_source="OpenFake train partition (external)",
                default_license="OpenFake - verify per-generator terms (non-commercial subsets exist)",
                default_generator="openfake_train",
            )
        )

    if not candidates:
        raise MissingRawDataError(
            "No raw image datasets found for Task 7 hard-negative curation. "
            f"Checked web_hardneg_root={web_path}, matched_real_root={real_path}, "
            f"openfake_train_root={openfake_path}. Provide real external image sources per eval/DATA.md."
        )

    rejected: List[Dict[str, str]] = []
    clean_fakes: List[Dict[str, Any]] = []
    clean_reals: List[Dict[str, Any]] = []
    seen_shas = set()

    for item in candidates:
        if item["sha256"] in seen_shas:
            continue
        reasons = check_candidate_against_eval(item, eval_idx, "image", near_dup_cfg, set())
        if reasons:
            rejected.append({"file": item["src_path"].name, "reasons": ";".join(reasons)})
            continue
        seen_shas.add(item["sha256"])
        if item["label"] == 1:
            clean_fakes.append(item)
        else:
            clean_reals.append(item)

    if not clean_fakes or not clean_reals:
        raise MissingRawDataError(
            "Image hard-negative curation requires both eval-disjoint fake images and matched real photos "
            f"(found fakes={len(clean_fakes)}, reals={len(clean_reals)} after filtering)."
        )

    quotas = icfg.get("quotas") or {}
    transforms = icfg.get("transforms") or {}
    jpeg_qualities = [int(q) for q in (transforms.get("jpeg_qualities") or [30, 45, 65])]
    ratio = float(transforms.get("match_real_to_fake_ratio", 1.0))
    max_side = int(transforms.get("max_side", 1024))

    max_fakes = min(len(clean_fakes), int(quotas.get("web_fake_max", 300)))
    max_reals = min(len(clean_reals), int(quotas.get("matched_real_max", 300)), max(1, int(round(max_fakes * ratio))))
    balanced_count = min(max_fakes, max_reals)
    selected_fakes = clean_fakes[:balanced_count]
    selected_reals = clean_reals[:balanced_count]

    if clean and out_dir.exists():
        shutil.rmtree(out_dir)

    # Group clean parent + JPEG derivatives before assigning train/val splits
    parent_groups: List[Dict[str, Any]] = []
    for idx, item in enumerate(selected_fakes + selected_reals):
        tag = "fake" if item["label"] == 1 else "real"
        pid = f"hn_img_{tag}_{idx:04d}"
        parent_groups.append({"parent_id": pid, "item": item})

    train_groups, val_groups = group_train_val_split(
        [
            {
                "sample_id": g["parent_id"],
                "label": g["item"]["label"],
                "identity": g["item"]["identity"],
                "source_id": g["item"]["source_id"],
                "parent_id": g["parent_id"],
                "_group_ref": g,
            }
            for g in parent_groups
        ],
        val_ratio=float(cfg.get("val_ratio", 0.15)),
        seed=int(cfg.get("seed", 42)),
    )

    final_rows: List[Dict[str, Any]] = []
    for split_rec in train_groups + val_groups:
        split = split_rec["split"]
        grp = split_rec["_group_ref"]
        item = grp["item"]
        pid = grp["parent_id"]
        cls_dir = "real" if item["label"] == 0 else "fake"
        true_label = cls_dir
        base_cat = "matched_real_clean" if item["label"] == 0 else "web_fake_clean"

        # 1. Clean parent image (normalized PNG)
        clean_dst = out_dir / split / cls_dir / f"{pid}.png"
        w, h = _save_normalized_png(item["src_path"], clean_dst, max_side=max_side)
        clean_sha = sha256_file(clean_dst)
        clean_dh = compute_image_file_dhash(clean_dst) or ""
        clean_row = {
            "sample_id": pid,
            "sample_path": _to_repo_rel(clean_dst, repo_root),
            "path": str(clean_dst.resolve()),
            "modality": "image",
            "label": item["label"],
            "true_label": true_label,
            "split": split,
            "identity": item["identity"],
            "source_id": item["source_id"],
            "parent_id": pid,
            "generator": item["generator"],
            "hardneg_category": base_cat,
            "jpeg_quality": "clean",
            "width": w,
            "height": h,
            "source": item["source"],
            "license": item["license"],
            "sha256": clean_sha,
            "dhash": clean_dh,
        }
        if not check_candidate_against_eval(clean_row, eval_idx, "image", near_dup_cfg, set()):
            final_rows.append(clean_row)
        else:
            clean_dst.unlink(missing_ok=True)
            rejected.append({"file": clean_dst.name, "reasons": "post_encode_eval_overlap"})
            continue

        # 2. Symmetric JPEG recompression variants applied equally to fakes & matched reals
        for q in jpeg_qualities:
            var_id = f"{pid}__jpeg{q}"
            var_dst = out_dir / split / cls_dir / f"{var_id}.jpg"
            vw, vh = _save_jpeg_variant(item["src_path"], var_dst, quality=q, max_side=max_side)
            var_cat = f"{'matched_real' if item['label'] == 0 else 'web_fake'}_jpeg{q}"
            var_row = {
                "sample_id": var_id,
                "sample_path": _to_repo_rel(var_dst, repo_root),
                "path": str(var_dst.resolve()),
                "modality": "image",
                "label": item["label"],
                "true_label": true_label,
                "split": split,
                "identity": item["identity"],
                "source_id": item["source_id"],
                "parent_id": pid,
                "generator": item["generator"],
                "hardneg_category": var_cat,
                "jpeg_quality": q,
                "width": vw,
                "height": vh,
                "source": item["source"],
                "license": item["license"],
                "sha256": sha256_file(var_dst),
                "dhash": compute_image_file_dhash(var_dst) or "",
            }
            if check_candidate_against_eval(var_row, eval_idx, "image", near_dup_cfg, set()):
                var_dst.unlink(missing_ok=True)
                rejected.append({"file": var_dst.name, "reasons": "jpeg_variant_eval_overlap"})
                continue
            final_rows.append(var_row)

    train_rows = [r for r in final_rows if r["split"] == "train"]
    val_rows = [r for r in final_rows if r["split"] == "val"]

    _write_csv(out_dir / "labels.csv", final_rows, IMAGE_CSV_FIELDS)
    _write_csv(out_dir / "train_labels.csv", train_rows, IMAGE_CSV_FIELDS)
    _write_csv(out_dir / "val_labels.csv", val_rows, IMAGE_CSV_FIELDS)

    audit = audit_modality_pool(
        final_rows,
        eval_idx=eval_idx,
        modality="image",
        near_dup_cfg=near_dup_cfg,
        allowed_retrain_generators=set(),
        check_files_exist=True,
        repo_root=repo_root,
    )
    audit["rejected_count"] = len(rejected)
    audit["rejected_samples"] = rejected[:15]
    return audit

