"""Group-aware train/val splitting and 6-axis leakage auditing."""

from __future__ import annotations

import collections
import random
from pathlib import Path
from typing import Any, Dict, List, Optional, Set, Tuple

from eval.hardneg.config import REPO_ROOT, resolve_path
from eval.hardneg.eval_index import ModalityEvalIndex
from eval.hardneg.hashing import (
    hamming_distance,
    jaccard_similarity,
    sha256_file,
    sha256_text,
    text_norm_sha256,
    text_prefix_hash,
    word_shingles,
)

_NON_BLOCKED_GENERATORS = {"", "real", "human", "original", "none", "unknown"}


def _record_identities(rec: Dict[str, Any]) -> Set[str]:
    ids: Set[str] = set()
    raw_all = rec.get("all_identities")
    if isinstance(raw_all, (list, tuple, set)):
        ids.update(str(x).strip() for x in raw_all if str(x).strip())
    elif isinstance(raw_all, str) and raw_all.strip():
        ids.update(x.strip() for x in raw_all.split("|") if x.strip())

    single = str(rec.get("identity") or "").strip()
    if single:
        ids.add(single)
    return ids


def _record_sources(rec: Dict[str, Any]) -> Set[str]:
    srcs: Set[str] = set()
    for key in ("source_video_id", "source_id", "parent_id"):
        val = str(rec.get(key) or "").strip()
        if val:
            srcs.add(val)
    return srcs


def group_train_val_split(
    records: List[Dict[str, Any]],
    val_ratio: float = 0.15,
    seed: int = 42,
) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
    """Deterministically split records into train and val keeping connected groups intact.

    Records sharing any identity, source ID, or parent<->child link are merged via
    Union-Find so derived hard negatives (e.g. clean + JPEG Q30, or clip + low-light)
    never straddle the train/val boundary.
    """
    n = len(records)
    if n == 0:
        return [], []

    parent = list(range(n))

    def find(x: int) -> int:
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    def union(a: int, b: int) -> None:
        ra, rb = find(a), find(b)
        if ra != rb:
            parent[rb] = ra

    key_to_first_idx: Dict[str, int] = {}
    for i, rec in enumerate(records):
        keys: List[str] = []
        for ident in sorted(_record_identities(rec)):
            keys.append(f"id:{ident}")
        for src in sorted(_record_sources(rec)):
            keys.append(f"src:{src}")
        sid = str(rec.get("sample_id") or rec.get("id") or "").strip()
        if sid:
            keys.append(f"src:{sid}")
        for k in keys:
            if k in key_to_first_idx:
                union(i, key_to_first_idx[k])
            else:
                key_to_first_idx[k] = i

    comp_map: Dict[int, List[int]] = collections.defaultdict(list)
    for i in range(n):
        comp_map[find(i)].append(i)

    # Sort components deterministically by first sample_id before shuffling
    components = sorted(
        comp_map.values(),
        key=lambda idxs: str(records[idxs[0]].get("sample_id") or records[idxs[0]].get("id") or idxs[0]),
    )

    by_label: Dict[int, List[List[int]]] = collections.defaultdict(list)
    for comp in components:
        labels = [int(records[i]["label"]) for i in comp]
        maj_label = 1 if sum(labels) * 2 >= len(labels) else 0
        by_label[maj_label].append(comp)

    rng = random.Random(seed)
    val_indices: Set[int] = set()
    for _, comps in sorted(by_label.items()):
        rng.shuffle(comps)
        if len(comps) <= 1 or val_ratio <= 0.0:
            continue
        target_records = max(1, round(sum(len(c) for c in comps) * val_ratio))
        picked_records = 0
        # Always leave at least 1 component in train for this label bucket
        for comp in comps[:-1]:
            if picked_records >= target_records:
                break
            val_indices.update(comp)
            picked_records += len(comp)

    # Fallback: if overall >= 2 components and val is empty while val_ratio > 0, assign smallest component
    if not val_indices and len(components) >= 2 and val_ratio > 0.0:
        smallest = min(components, key=len)
        val_indices.update(smallest)

    train_out: List[Dict[str, Any]] = []
    val_out: List[Dict[str, Any]] = []
    for i, rec in enumerate(records):
        copy = dict(rec)
        if i in val_indices:
            copy["split"] = "val"
            val_out.append(copy)
        else:
            copy["split"] = "train"
            train_out.append(copy)

    return train_out, val_out


def check_candidate_against_eval(
    candidate: Dict[str, Any],
    eval_idx: ModalityEvalIndex,
    modality: str,
    near_dup_cfg: Dict[str, Any],
    allowed_retrain_generators: Set[str],
) -> List[str]:
    """Check one candidate sample against the frozen eval index; return rejection reasons."""
    reasons: List[str] = []

    identities = _record_identities(candidate)
    id_hits = identities.intersection(eval_idx.identities)
    if id_hits:
        reasons.append(f"identity_overlap:{sorted(id_hits)[0]}")

    sources = _record_sources(candidate)
    sid = str(candidate.get("sample_id") or candidate.get("id") or "").strip()
    if sid:
        sources.add(sid)
    src_hits = sources.intersection(eval_idx.source_ids)
    if src_hits:
        reasons.append(f"source_overlap:{sorted(src_hits)[0]}")

    gen = str(candidate.get("generator") or candidate.get("method") or "").strip().lower()
    if (
        gen
        and gen not in _NON_BLOCKED_GENERATORS
        and gen in eval_idx.blocked_generators
        and gen not in allowed_retrain_generators
    ):
        reasons.append(f"generator_blocked:{gen}")

    digest = str(candidate.get("sha256") or "").strip().lower()
    if digest and digest in eval_idx.sha256s:
        reasons.append(f"sha256_overlap:{digest[:12]}")

    if modality in ("image", "video"):
        dhash = str(candidate.get("dhash") or "").strip().lower()
        max_ham = int(
            near_dup_cfg.get(
                "image_dhash_max_hamming" if modality == "image" else "video_dhash_max_hamming",
                6,
            )
        )
        if dhash and dhash not in {"0" * 16, "f" * 16}:
            for eval_dh, eval_sid in eval_idx.dhashes.items():
                if hamming_distance(dhash, eval_dh) <= max_ham:
                    reasons.append(f"dhash_neardup:{eval_sid}")
                    break

    elif modality == "text":
        text = str(candidate.get("text") or "")
        if text:
            computed_sha = sha256_text(text)
            if computed_sha in eval_idx.sha256s and computed_sha != digest:
                reasons.append(f"sha256_overlap:{computed_sha[:12]}")
            norm_h = candidate.get("text_norm_sha256") or text_norm_sha256(text)
            if norm_h in eval_idx.text_norm_hashes:
                reasons.append(f"text_norm_overlap:{eval_idx.text_norm_hashes[norm_h]}")
            pref_h = candidate.get("prefix80_hash") or text_prefix_hash(text, chars=80)
            if pref_h in eval_idx.text_prefix_hashes:
                reasons.append(f"text_prefix_overlap:{eval_idx.text_prefix_hashes[pref_h]}")

            ngram_k = int(near_dup_cfg.get("text_ngram_size", 5))
            max_jacc = float(near_dup_cfg.get("text_ngram_jaccard_max", 0.50))
            shingles = word_shingles(text, k=ngram_k)
            if shingles:
                for eval_sid, eval_sh in eval_idx.text_shingles:
                    if jaccard_similarity(shingles, eval_sh) >= max_jacc:
                        reasons.append(f"text_ngram_overlap:{eval_sid}")
                        break

    return reasons


def audit_modality_pool(
    records: List[Dict[str, Any]],
    eval_idx: ModalityEvalIndex,
    modality: str,
    near_dup_cfg: Dict[str, Any],
    allowed_retrain_generators: Set[str],
    check_files_exist: bool = True,
    repo_root: Path = REPO_ROOT,
) -> Dict[str, Any]:
    """Run independent 6-axis leakage, provenance, and integrity verification on a staged pool."""
    overlaps: Dict[str, List[str]] = {
        "eval_identity": [],
        "eval_source": [],
        "eval_generator": [],
        "eval_sha256": [],
        "eval_neardup": [],
        "internal_train_val_identity": [],
        "internal_train_val_source": [],
        "internal_train_val_sha256": [],
        "internal_train_val_neardup": [],
    }
    provenance_errors: List[str] = []
    missing_files: List[str] = []

    train_records = [r for r in records if r.get("split") == "train"]
    val_records = [r for r in records if r.get("split") == "val"]

    required_prov = ("source", "license", "sha256", "generator")
    for idx, rec in enumerate(records):
        sid = str(rec.get("sample_id") or rec.get("id") or f"row_{idx}")

        if rec.get("label") not in (0, 1, "0", "1"):
            provenance_errors.append(f"{sid}:invalid_label:{rec.get('label')}")

        for field in required_prov:
            if not str(rec.get(field) or "").strip():
                provenance_errors.append(f"{sid}:missing_{field}")

        if not _record_identities(rec):
            provenance_errors.append(f"{sid}:missing_identity")
        if not _record_sources(rec):
            provenance_errors.append(f"{sid}:missing_source_id")

        if check_files_exist and modality in ("video", "image"):
            rel = str(rec.get("sample_path") or rec.get("path") or "").strip()
            if not rel:
                missing_files.append(f"{sid}:empty_path")
            else:
                p = resolve_path(rel, repo_root=repo_root)
                if not p.is_file():
                    missing_files.append(f"{sid}:{rel}")
                elif str(rec.get("sha256") or "").strip():
                    actual_sha = sha256_file(p)
                    if actual_sha != str(rec["sha256"]).strip().lower():
                        provenance_errors.append(f"{sid}:sha256_mismatch")

        # Eval leakage checks
        reasons = check_candidate_against_eval(
            rec, eval_idx, modality, near_dup_cfg, allowed_retrain_generators
        )
        for reason in reasons:
            if reason.startswith("identity_overlap:"):
                overlaps["eval_identity"].append(f"{sid}->{reason}")
            elif reason.startswith("source_overlap:"):
                overlaps["eval_source"].append(f"{sid}->{reason}")
            elif reason.startswith("generator_blocked:"):
                overlaps["eval_generator"].append(f"{sid}->{reason}")
            elif reason.startswith("sha256_overlap:"):
                overlaps["eval_sha256"].append(f"{sid}->{reason}")
            else:
                overlaps["eval_neardup"].append(f"{sid}->{reason}")

    # Internal train <-> val leakage checks
    train_ids: Set[str] = set()
    train_srcs: Set[str] = set()
    train_shas: Set[str] = set()
    train_dhashes: List[Tuple[str, str]] = []
    train_text_norm: Dict[str, str] = {}
    train_text_pref: Dict[str, str] = {}
    train_text_shingles: List[Tuple[str, Set[str]]] = []

    ngram_k = int(near_dup_cfg.get("text_ngram_size", 5))
    max_jacc = float(near_dup_cfg.get("text_ngram_jaccard_max", 0.50))
    max_ham = int(
        near_dup_cfg.get(
            "image_dhash_max_hamming" if modality == "image" else "video_dhash_max_hamming",
            6,
        )
    )

    for r in train_records:
        rsid = str(r.get("sample_id") or r.get("id") or "")
        train_ids.update(_record_identities(r))
        train_srcs.update(_record_sources(r))
        if rsid:
            train_srcs.add(rsid)
        if r.get("sha256"):
            train_shas.add(str(r["sha256"]).lower())
        if modality in ("image", "video") and r.get("dhash"):
            dh_val = str(r["dhash"]).lower()
            if dh_val not in {"0" * 16, "f" * 16}:
                train_dhashes.append((rsid, dh_val))
        if modality == "text" and r.get("text"):
            txt = str(r["text"])
            train_text_norm.setdefault(text_norm_sha256(txt), rsid)
            train_text_pref.setdefault(text_prefix_hash(txt, chars=80), rsid)
            sh = word_shingles(txt, k=ngram_k)
            if sh:
                train_text_shingles.append((rsid, sh))

    for r in val_records:
        vsid = str(r.get("sample_id") or r.get("id") or "")
        id_hit = _record_identities(r).intersection(train_ids)
        if id_hit:
            overlaps["internal_train_val_identity"].append(f"{vsid}:{sorted(id_hit)[0]}")

        v_srcs = _record_sources(r)
        if vsid:
            v_srcs.add(vsid)
        src_hit = v_srcs.intersection(train_srcs)
        if src_hit:
            overlaps["internal_train_val_source"].append(f"{vsid}:{sorted(src_hit)[0]}")

        sha = str(r.get("sha256") or "").strip().lower()
        if sha and sha in train_shas:
            overlaps["internal_train_val_sha256"].append(f"{vsid}:{sha[:12]}")

        if modality in ("image", "video") and r.get("dhash"):
            vdh = str(r["dhash"]).lower()
            if vdh not in {"0" * 16, "f" * 16}:
                for tsid, tdh in train_dhashes:
                    if hamming_distance(vdh, tdh) <= max_ham:
                        overlaps["internal_train_val_neardup"].append(f"{vsid}~{tsid}")
                        break

        if modality == "text" and r.get("text"):
            txt = str(r["text"])
            nh = text_norm_sha256(txt)
            ph = text_prefix_hash(txt, chars=80)
            if nh in train_text_norm:
                overlaps["internal_train_val_neardup"].append(f"{vsid}~{train_text_norm[nh]}")
            elif ph in train_text_pref:
                overlaps["internal_train_val_neardup"].append(f"{vsid}~{train_text_pref[ph]}")
            else:
                vsh = word_shingles(txt, k=ngram_k)
                if vsh:
                    for tsid, tsh in train_text_shingles:
                        if jaccard_similarity(vsh, tsh) >= max_jacc:
                            overlaps["internal_train_val_neardup"].append(f"{vsid}~{tsid}")
                            break

    label_counts = dict(collections.Counter(int(r["label"]) for r in records if r.get("label") in (0, 1, "0", "1")))
    category_counts = dict(collections.Counter(str(r.get("hardneg_category") or "unknown") for r in records))
    generators = sorted({str(r.get("generator") or "") for r in records if str(r.get("generator") or "")})
    licenses = sorted({str(r.get("license") or "") for r in records if str(r.get("license") or "")})

    disclosures: List[str] = []
    if modality == "video" and any(g.lower() == "wav2lip" for g in generators):
        disclosures.append(
            "wav2lip is included in hardneg/video with strict identity/source isolation; "
            "once fine-tuned on wav2lip, it transitions from unseen (DF40 LOMO Fold 2) to seen. "
            "Evaluate zero-shot lip-sync generalization on a separate held-out generator (e.g., VideoReTalking, Hallo, or EchoMimic)."
        )

    overlap_total = sum(len(v) for v in overlaps.values())
    passed = (
        len(records) > 0
        and overlap_total == 0
        and len(provenance_errors) == 0
        and len(missing_files) == 0
    )

    return {
        "passed": passed,
        "modality": modality,
        "total_records": len(records),
        "train_count": len(train_records),
        "val_count": len(val_records),
        "label_counts": label_counts,
        "category_counts": category_counts,
        "generators": generators,
        "licenses": licenses,
        "overlap_counts": {k: len(v) for k, v in overlaps.items()},
        "overlaps": {k: v[:10] for k, v in overlaps.items()},
        "provenance_error_count": len(provenance_errors),
        "provenance_errors": provenance_errors[:10],
        "missing_file_count": len(missing_files),
        "missing_files": missing_files[:10],
        "disclosures": disclosures,
    }
