"""Read-only Month 3 evaluation indexer and immutability verifier."""

from __future__ import annotations

import csv
import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Set, Tuple

from eval.hardneg.config import REPO_ROOT, resolve_path
from eval.hardneg.hashing import (
    compute_image_file_dhash,
    compute_video_dhash,
    extract_video_identities,
    sha256_file,
    sha256_text,
    text_norm_sha256,
    text_prefix_hash,
    word_shingles,
)

_IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".webp", ".bmp"}
_VIDEO_EXTS = {".mp4", ".avi", ".mov", ".mkv", ".webm"}
_TEXT_EXTS = {".txt", ".md"}
_NON_GENERATOR_TOKENS = {"", "real", "human", "original", "none", "unknown"}


@dataclass
class ModalityEvalIndex:
    """Frozen fingerprint index of read-only evaluation data for one modality."""

    modality: str
    inspected_files: Dict[str, str] = field(default_factory=dict)
    missing_optional_paths: List[str] = field(default_factory=list)
    record_count: int = 0
    identities: Set[str] = field(default_factory=set)
    source_ids: Set[str] = field(default_factory=set)
    blocked_generators: Set[str] = field(default_factory=set)
    sha256s: Set[str] = field(default_factory=set)
    dhashes: Dict[str, str] = field(default_factory=dict)
    text_norm_hashes: Dict[str, str] = field(default_factory=dict)
    text_prefix_hashes: Dict[str, str] = field(default_factory=dict)
    text_shingles: List[Tuple[str, Set[str]]] = field(default_factory=list)


@dataclass
class ProtectedEvalIndex:
    """Combined read-only evaluation index across video, image, and text."""

    video: ModalityEvalIndex
    image: ModalityEvalIndex
    text: ModalityEvalIndex

    def for_modality(self, modality: str) -> ModalityEvalIndex:
        if modality == "video":
            return self.video
        if modality == "image":
            return self.image
        if modality == "text":
            return self.text
        raise ValueError(f"Unsupported modality: {modality}")

    def verify_immutability(self) -> Dict[str, Any]:
        """Re-hash every inspected read-only evaluation file and verify zero modification."""
        all_files: Dict[str, str] = {}
        for idx in (self.video, self.image, self.text):
            all_files.update(idx.inspected_files)

        modified: List[str] = []
        missing: List[str] = []
        for path_str, expected_hash in sorted(all_files.items()):
            p = Path(path_str)
            if not p.is_file():
                missing.append(path_str)
                continue
            current_hash = sha256_file(p)
            if current_hash != expected_hash:
                modified.append(path_str)

        return {
            "intact": len(modified) == 0 and len(missing) == 0,
            "checked_files": len(all_files),
            "modified_files": modified,
            "missing_files": missing,
        }


def _record_inspected(idx: ModalityEvalIndex, path: Path) -> None:
    key = str(path.resolve())
    if key not in idx.inspected_files:
        idx.inspected_files[key] = sha256_file(path)


def _add_generator(idx: ModalityEvalIndex, gen: str | None) -> None:
    if not gen:
        return
    g = str(gen).strip().lower()
    if g and g not in _NON_GENERATOR_TOKENS:
        idx.blocked_generators.add(g)


def _index_text_payload(idx: ModalityEvalIndex, sample_id: str, text: str, ngram_size: int) -> None:
    if not text.strip():
        return
    idx.sha256s.add(sha256_text(text))
    idx.text_norm_hashes.setdefault(text_norm_sha256(text), sample_id)
    idx.text_prefix_hashes.setdefault(text_prefix_hash(text, chars=80), sample_id)
    shingles = word_shingles(text, k=ngram_size)
    if shingles:
        idx.text_shingles.append((sample_id, shingles))


def _index_csv_manifest(
    idx: ModalityEvalIndex,
    path: Path,
    modality: str,
    ngram_size: int,
    identity_isolated_generators: Set[str],
) -> None:
    _record_inspected(idx, path)
    with open(path, "r", encoding="utf-8-sig", newline="") as fh:
        reader = csv.DictReader(fh)
        for i, row in enumerate(reader):
            row_mod = (row.get("modality") or "").strip().lower()
            if row_mod and row_mod != modality:
                continue

            idx.record_count += 1
            sid = (row.get("sample_id") or row.get("id") or row.get("video_id") or f"{path.stem}_{i}").strip()
            if sid:
                idx.source_ids.add(sid)

            for id_col in ("identity", "video_id"):
                val = (row.get(id_col) or "").strip()
                if val:
                    idx.identities.add(val)

            for src_col in ("source_video_id", "source_id", "parent_id"):
                val = (row.get(src_col) or "").strip()
                if val:
                    idx.source_ids.add(val)

            file_ref = (row.get("path") or row.get("sample_path") or row.get("filename") or row.get("artifact_path") or "").strip()
            dataset_hint = (row.get("dataset") or row.get("source") or "").strip()
            if modality == "video" and file_ref:
                extracted_ids, extracted_src = extract_video_identities(file_ref, dataset_hint=dataset_hint)
                idx.identities.update(extracted_ids)
                if extracted_src:
                    idx.source_ids.add(extracted_src)

            digest = (row.get("sha256") or "").strip().lower()
            if digest:
                idx.sha256s.add(digest)

            gen = (row.get("generator") or row.get("method") or "").strip()
            is_seen_domain = str(row.get("is_seen") or "").strip().lower() == "true"
            if gen and not is_seen_domain and gen.lower() not in identity_isolated_generators:
                _add_generator(idx, gen)

            if modality == "text":
                txt = (row.get("text") or "").strip()
                if txt:
                    _index_text_payload(idx, sid, txt, ngram_size)
                # MAGE CSVs use `src` like `eli5_gpt4_para`
                src_meta = (row.get("src") or "").strip()
                if src_meta and "gpt4" in src_meta.lower():
                    _add_generator(idx, "gpt-4")
                if src_meta and "para" in src_meta.lower():
                    _add_generator(idx, "gpt-paraphraser")


def _index_jsonl_manifest(
    idx: ModalityEvalIndex,
    path: Path,
    modality: str,
    ngram_size: int,
) -> None:
    _record_inspected(idx, path)
    with open(path, "r", encoding="utf-8") as fh:
        for i, line in enumerate(fh):
            line = line.strip()
            if not line:
                continue
            row = json.loads(line)
            idx.record_count += 1
            sid = str(row.get("id") or row.get("sample_id") or f"{path.stem}_{i}")
            idx.source_ids.add(sid)

            for key in ("identity", "author_id"):
                val = str(row.get(key) or "").strip()
                if val:
                    idx.identities.add(val)
            for key in ("source_id", "parent_id"):
                val = str(row.get(key) or "").strip()
                if val:
                    idx.source_ids.add(val)

            gen = str(row.get("generator") or "").strip()
            _add_generator(idx, gen)

            if modality == "text":
                txt = str(row.get("text") or "")
                _index_text_payload(idx, sid, txt, ngram_size)


def _index_json_manifest(idx: ModalityEvalIndex, path: Path, modality: str) -> None:
    _record_inspected(idx, path)
    data = json.loads(path.read_text(encoding="utf-8"))
    items = data if isinstance(data, list) else data.get("samples", [])
    for i, row in enumerate(items):
        if not isinstance(row, dict):
            continue
        idx.record_count += 1
        sid = str(row.get("id") or row.get("sample_id") or f"{path.stem}_{i}")
        idx.source_ids.add(sid)
        for key in ("identity",):
            val = str(row.get(key) or "").strip()
            if val:
                idx.identities.add(val)
        for key in ("source_id", "parent_id"):
            val = str(row.get(key) or "").strip()
            if val:
                idx.source_ids.add(val)
        if row.get("sha256"):
            idx.sha256s.add(str(row["sha256"]).lower())
        _add_generator(idx, row.get("generator"))


def _index_directory(
    idx: ModalityEvalIndex,
    directory: Path,
    modality: str,
    ngram_size: int,
) -> None:
    for p in sorted(directory.rglob("*")):
        if not p.is_file():
            continue
        _record_inspected(idx, p)
        ext = p.suffix.lower()
        sid = p.stem

        if ext in {".csv", ".json", ".jsonl"}:
            # Handled cleanly for extra metadata files in dirs
            if ext == ".csv":
                _index_csv_manifest(idx, p, modality, ngram_size, set())
            elif ext == ".jsonl":
                _index_jsonl_manifest(idx, p, modality, ngram_size)
            elif ext == ".json":
                _index_json_manifest(idx, p, modality)
            continue

        idx.record_count += 1
        idx.sha256s.add(sha256_file(p))
        idx.source_ids.add(sid)

        if modality == "video":
            ids, src_id = extract_video_identities(p.name, dataset_hint=p.parent.name)
            idx.identities.update(ids)
            idx.source_ids.add(src_id)
            if ext in _VIDEO_EXTS:
                dh = compute_video_dhash(p)
                if dh and dh not in {"0" * 16, "f" * 16}:
                    idx.dhashes.setdefault(dh, sid)
            elif ext in _IMAGE_EXTS:
                dh = compute_image_file_dhash(p)
                if dh and dh not in {"0" * 16, "f" * 16}:
                    idx.dhashes.setdefault(dh, sid)
        elif modality == "image" and ext in _IMAGE_EXTS:
            dh = compute_image_file_dhash(p)
            if dh and dh not in {"0" * 16, "f" * 16}:
                idx.dhashes.setdefault(dh, sid)
        elif modality == "text" and ext in _TEXT_EXTS:
            txt = p.read_text(encoding="utf-8", errors="ignore")
            _index_text_payload(idx, sid, txt, ngram_size)


def build_protected_eval_index(
    cfg: Dict[str, Any],
    repo_root: Path = REPO_ROOT,
) -> ProtectedEvalIndex:
    """Scan all configured read-only Month 3 eval sets without modifying any file."""
    near_dup = cfg.get("near_dup") or {}
    ngram_size = int(near_dup.get("text_ngram_size", 5))

    modality_indices: Dict[str, ModalityEvalIndex] = {}
    for modality in ("video", "image", "text"):
        mod_cfg = cfg[modality]
        idx = ModalityEvalIndex(modality=modality)
        retrain_ok = {str(g).strip().lower() for g in (mod_cfg.get("identity_isolated_retrain_generators") or [])}

        for g in mod_cfg.get("blocked_eval_generators") or []:
            _add_generator(idx, str(g))

        prot = mod_cfg.get("protected_eval") or {}
        for m_rel in prot.get("manifests") or []:
            p = resolve_path(m_rel, repo_root=repo_root)
            if not p.is_file():
                idx.missing_optional_paths.append(str(m_rel))
                continue
            ext = p.suffix.lower()
            if ext == ".csv":
                _index_csv_manifest(idx, p, modality, ngram_size, retrain_ok)
            elif ext == ".jsonl":
                _index_jsonl_manifest(idx, p, modality, ngram_size)
            elif ext == ".json":
                _index_json_manifest(idx, p, modality)

        for d_rel in prot.get("dirs") or []:
            d = resolve_path(d_rel, repo_root=repo_root)
            if not d.is_dir():
                idx.missing_optional_paths.append(str(d_rel))
                continue
            _index_directory(idx, d, modality, ngram_size)

        modality_indices[modality] = idx

    return ProtectedEvalIndex(
        video=modality_indices["video"],
        image=modality_indices["image"],
        text=modality_indices["text"],
    )
