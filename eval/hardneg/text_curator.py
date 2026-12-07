"""Text hard-negative pool curator (OOD human FPs across genres & non-native styles)."""

from __future__ import annotations

import csv
import json
import re
import shutil
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from eval.hardneg.config import MissingRawDataError, REPO_ROOT, resolve_path
from eval.hardneg.eval_index import ModalityEvalIndex
from eval.hardneg.hashing import sha256_text, text_norm_sha256, text_prefix_hash
from eval.hardneg.leakage import (
    audit_modality_pool,
    check_candidate_against_eval,
    group_train_val_split,
)

_WORD_RE = re.compile(r"\b\w+\b")


def _word_count(text: str) -> int:
    return len(_WORD_RE.findall(text))


def _load_candidate_scores(scores_csv: Optional[Path]) -> Dict[str, float]:
    """Load optional baseline detector scores keyed by sample_id or sha256."""
    if not scores_csv or not scores_csv.is_file():
        return {}
    scores: Dict[str, float] = {}
    with open(scores_csv, "r", encoding="utf-8-sig", newline="") as fh:
        for row in csv.DictReader(fh):
            raw_score = row.get("score") or row.get("confidence") or row.get("baseline_score")
            if raw_score is None or raw_score == "":
                continue
            val = float(raw_score)
            for key_col in ("sample_id", "id", "sha256"):
                k = (row.get(key_col) or "").strip()
                if k:
                    scores[k] = max(scores.get(k, 0.0), val)
    return scores


def _normalize_text_label(raw_label: Any, is_mage: bool = False) -> Optional[int]:
    s = str(raw_label).strip().lower()
    if is_mage:
        # yaful/MAGE CSVs: "1" = human, "0" = machine
        if s in {"1", "human"}:
            return 0
        if s in {"0", "ai", "machine", "llm"}:
            return 1
        return None
    if s in {"0", "human", "real", "authentic"}:
        return 0
    if s in {"1", "ai", "llm", "synthetic", "fake", "machine"}:
        return 1
    return None


def _parse_text_source(
    root: Path,
    default_label: Optional[int],
    default_genre: str,
    default_style: str,
    default_source: str,
    default_license: str,
) -> List[Dict[str, Any]]:
    items: List[Dict[str, Any]] = []
    if not root.exists():
        return items

    files = [root] if root.is_file() else sorted(root.rglob("*"))
    for p in files:
        if not p.is_file():
            continue
        ext = p.suffix.lower()
        if ext == ".jsonl":
            with open(p, "r", encoding="utf-8") as fh:
                for i, line in enumerate(fh):
                    if not line.strip():
                        continue
                    row = json.loads(line)
                    text = str(row.get("text") or "").strip()
                    if not text:
                        continue
                    lab = _normalize_text_label(row.get("label", default_label), is_mage=False)
                    if lab is None:
                        continue
                    sid = str(row.get("id") or row.get("sample_id") or f"{p.stem}_{i}")
                    gen = str(row.get("generator") or ("human" if lab == 0 else "llm")).strip()
                    items.append(
                        {
                            "raw_id": sid,
                            "text": text,
                            "label": lab,
                            "identity": str(row.get("identity") or row.get("author_id") or f"txt_auth_{sid}"),
                            "source_id": str(row.get("source_id") or row.get("parent_id") or sid),
                            "parent_id": str(row.get("parent_id") or ""),
                            "generator": "human" if lab == 0 else gen,
                            "genre": str(row.get("genre") or row.get("domain") or default_genre),
                            "writer_style": str(row.get("writer_style") or default_style),
                            "baseline_score": float(row["baseline_score"]) if row.get("baseline_score") not in (None, "") else None,
                            "source": str(row.get("source") or row.get("source_dataset") or default_source),
                            "license": str(row.get("license") or default_license),
                        }
                    )
        elif ext == ".csv":
            is_mage = "mage" in p.name.lower() or "mage" in str(root).lower()
            with open(p, "r", encoding="utf-8-sig", newline="") as fh:
                for i, row in enumerate(csv.DictReader(fh)):
                    text = str(row.get("text") or "").strip()
                    if not text:
                        continue
                    lab = _normalize_text_label(row.get("label", default_label), is_mage=is_mage)
                    if lab is None:
                        continue
                    sid = str(row.get("id") or row.get("sample_id") or f"{p.stem}_{i}")
                    gen = str(row.get("generator") or ("human" if lab == 0 else row.get("src") or "llm")).strip()
                    items.append(
                        {
                            "raw_id": sid,
                            "text": text,
                            "label": lab,
                            "identity": str(row.get("identity") or row.get("author_id") or f"txt_auth_{sid}"),
                            "source_id": str(row.get("source_id") or row.get("parent_id") or sid),
                            "parent_id": str(row.get("parent_id") or ""),
                            "generator": "human" if lab == 0 else gen,
                            "genre": str(row.get("genre") or row.get("domain") or default_genre),
                            "writer_style": str(row.get("writer_style") or default_style),
                            "baseline_score": float(row["score"]) if row.get("score") not in (None, "") else None,
                            "source": str(row.get("source") or default_source),
                            "license": str(row.get("license") or default_license),
                        }
                    )
        elif ext in {".txt", ".md"}:
            text = p.read_text(encoding="utf-8", errors="ignore").strip()
            if not text or default_label is None:
                continue
            genre = p.parent.name if p.parent != root else default_genre
            sid = p.stem
            items.append(
                {
                    "raw_id": sid,
                    "text": text,
                    "label": default_label,
                    "identity": f"txt_auth_{sid}",
                    "source_id": f"txt_src_{sid}",
                    "parent_id": "",
                    "generator": "human" if default_label == 0 else "llm",
                    "genre": genre,
                    "writer_style": default_style,
                    "baseline_score": None,
                    "source": default_source,
                    "license": default_license,
                }
            )
    return items


def _write_jsonl(path: Path, rows: List[Dict[str, Any]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", encoding="utf-8") as fh:
        for row in rows:
            fh.write(json.dumps(row, ensure_ascii=False) + "\n")


def curate_text_pool(
    cfg: Dict[str, Any],
    eval_idx: ModalityEvalIndex,
    output_dir: Optional[Path] = None,
    human_root: Optional[Path] = None,
    non_native_root: Optional[Path] = None,
    ai_root: Optional[Path] = None,
    scores_csv: Optional[Path] = None,
    clean: bool = False,
    repo_root: Path = REPO_ROOT,
) -> Dict[str, Any]:
    """Curate leakage-free OOD human & non-native text hard-negative pool."""
    tcfg = cfg["text"]
    near_dup_cfg = cfg.get("near_dup") or {}
    filters = tcfg.get("filters") or {}
    quotas = tcfg.get("quotas") or {}

    out_dir = Path(output_dir) if output_dir else resolve_path(tcfg["output_dir"], repo_root)
    h_path = Path(human_root) if human_root else resolve_path(tcfg["sources"]["human_ood_genres_root"], repo_root)
    nn_path = Path(non_native_root) if non_native_root else resolve_path(tcfg["sources"]["non_native_esl_root"], repo_root)
    mage_path = Path(ai_root) if ai_root else resolve_path(tcfg["sources"]["mage_train_root"], repo_root)
    sc_path = Path(scores_csv) if scores_csv else (
        resolve_path(tcfg["sources"]["candidate_scores_csv"], repo_root)
        if tcfg["sources"].get("candidate_scores_csv")
        else None
    )

    candidates: List[Dict[str, Any]] = []
    candidates.extend(
        _parse_text_source(
            h_path,
            default_label=0,
            default_genre="academic",
            default_style="native",
            default_source="Multi-genre OOD human corpus (external)",
            default_license="Mixed corpus terms (verify per-source license)",
        )
    )
    candidates.extend(
        _parse_text_source(
            nn_path,
            default_label=0,
            default_genre="non_native_esl",
            default_style="non_native_esl",
            default_source="Non-native English (ESL/L2) human corpus (external)",
            default_license="Academic / Research ESL corpus license",
        )
    )
    candidates.extend(
        _parse_text_source(
            mage_path,
            default_label=None,
            default_genre="general",
            default_style="ai_matched",
            default_source="yaful/MAGE train split (external)",
            default_license="MIT / Academic benchmark (verify generator output terms)",
        )
    )

    if not candidates:
        raise MissingRawDataError(
            "No raw text corpora found for Task 7 hard-negative curation. "
            f"Checked human_ood_genres_root={h_path}, non_native_esl_root={nn_path}, "
            f"mage_train_root={mage_path}. Provide real external text sources per eval/DATA.md."
        )

    score_map = _load_candidate_scores(sc_path)
    min_words = int(filters.get("min_words", 40))
    max_words = int(filters.get("max_words", 600))
    fp_thresh = float(filters.get("hard_fp_score_threshold", 0.40))

    rejected: List[Dict[str, str]] = []
    seen_norm_hashes = set()
    human_ood: List[Dict[str, Any]] = []
    human_non_native: List[Dict[str, Any]] = []
    ai_pool: List[Dict[str, Any]] = []

    for item in candidates:
        wc = _word_count(item["text"])
        if wc < min_words or wc > max_words:
            rejected.append({"file": item["raw_id"], "reasons": f"word_count_out_of_range:{wc}"})
            continue

        sha = sha256_text(item["text"])
        norm_h = text_norm_sha256(item["text"])
        pref_h = text_prefix_hash(item["text"], chars=80)
        if norm_h in seen_norm_hashes:
            continue

        score = item["baseline_score"]
        if score is None:
            if item["raw_id"] in score_map:
                score = score_map[item["raw_id"]]
            elif sha in score_map:
                score = score_map[sha]

        enriched = {
            **item,
            "id": item["raw_id"],
            "sample_id": item["raw_id"],
            "modality": "text",
            "true_label": "human" if item["label"] == 0 else "ai",
            "word_count": wc,
            "baseline_score": round(float(score), 5) if score is not None else None,
            "sha256": sha,
            "text_norm_sha256": norm_h,
            "prefix80_hash": pref_h,
        }

        reasons = check_candidate_against_eval(enriched, eval_idx, "text", near_dup_cfg, set())
        if reasons:
            rejected.append({"file": item["raw_id"], "reasons": ";".join(reasons)})
            continue

        seen_norm_hashes.add(norm_h)
        if item["label"] == 0:
            is_nn = (
                enriched["writer_style"].lower() in {"non_native", "non_native_esl", "esl", "l2"}
                or enriched["genre"].lower() == "non_native_esl"
            )
            enriched["hardneg_category"] = (
                "human_non_native_fp" if is_nn else "human_ood_genre_fp"
            )
            if is_nn:
                human_non_native.append(enriched)
            else:
                human_ood.append(enriched)
        else:
            enriched["hardneg_category"] = "ai_counterbalance"
            ai_pool.append(enriched)

    # Prioritize hard false-positive / near-boundary human texts first (higher score -> first)
    def _fp_sort_key(r: Dict[str, Any]) -> Tuple[int, float, str]:
        sc = r["baseline_score"] if r["baseline_score"] is not None else -1.0
        is_hard = 1 if sc >= fp_thresh else 0
        return (-is_hard, -sc, r["raw_id"])

    human_ood.sort(key=_fp_sort_key)
    human_non_native.sort(key=_fp_sort_key)

    selected = (
        human_ood[: int(quotas.get("human_ood_max", 600))]
        + human_non_native[: int(quotas.get("non_native_human_max", 300))]
        + ai_pool[: int(quotas.get("ai_counterbalance_max", 300))]
    )

    if not selected or (len(human_ood) + len(human_non_native)) == 0:
        raise MissingRawDataError(
            "No eval-disjoint human hard-negative passages remained after filtering "
            f"(word_count in [{min_words}, {max_words}] and leakage checks)."
        )

    if clean and out_dir.exists():
        shutil.rmtree(out_dir)

    # Assign canonical IDs while preserving identity/source/parent grouping
    for i, rec in enumerate(selected):
        rec["id"] = f"hn_txt_{i:05d}"
        rec["sample_id"] = rec["id"]

    train_recs, val_recs = group_train_val_split(
        selected,
        val_ratio=float(cfg.get("val_ratio", 0.15)),
        seed=int(cfg.get("seed", 42)),
    )

    out_keys = [
        "id",
        "sample_id",
        "text",
        "label",
        "true_label",
        "modality",
        "split",
        "identity",
        "source_id",
        "parent_id",
        "generator",
        "genre",
        "writer_style",
        "hardneg_category",
        "word_count",
        "baseline_score",
        "source",
        "license",
        "sha256",
        "text_norm_sha256",
        "prefix80_hash",
    ]
    final_rows = [{k: r.get(k, "") for k in out_keys} for r in (train_recs + val_recs)]
    train_rows = [r for r in final_rows if r["split"] == "train"]
    val_rows = [r for r in final_rows if r["split"] == "val"]

    _write_jsonl(out_dir / "labels.jsonl", final_rows)
    _write_jsonl(out_dir / "train.jsonl", train_rows)
    _write_jsonl(out_dir / "val.jsonl", val_rows)

    audit = audit_modality_pool(
        final_rows,
        eval_idx=eval_idx,
        modality="text",
        near_dup_cfg=near_dup_cfg,
        allowed_retrain_generators=set(),
        check_files_exist=False,
        repo_root=repo_root,
    )
    audit["genre_counts"] = {}
    audit["style_counts"] = {}
    for r in final_rows:
        g = str(r.get("genre") or "unknown")
        st = str(r.get("writer_style") or "unknown")
        audit["genre_counts"][g] = audit["genre_counts"].get(g, 0) + 1
        audit["style_counts"][st] = audit["style_counts"].get(st, 0) + 1
    audit["rejected_count"] = len(rejected)
    audit["rejected_samples"] = rejected[:15]
    return audit

