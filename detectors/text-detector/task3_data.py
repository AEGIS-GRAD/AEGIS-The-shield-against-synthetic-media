"""
Task 3 dataset loading, OOD human / fresh LLM / paraphrased split preparation,
and fail-closed leakage & label validation for DeBERTa-v3 LoRA fine-tuning.

Reuses Week 1 AI Task 7 (`eval/hardneg/`) hashing, grouping, and protected-eval
leakage utilities without duplicating logic.
"""
from __future__ import annotations

import copy
import csv
import json
import re
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Sequence, Set, Tuple

import yaml

DETECTOR_DIR = Path(__file__).resolve().parent
REPO_ROOT = DETECTOR_DIR.parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from eval.hardneg.config import DEFAULT_CONFIG_PATH, load_hardneg_config, resolve_path  # noqa: E402
from eval.hardneg.eval_index import ModalityEvalIndex, build_protected_eval_index  # noqa: E402
from eval.hardneg.hashing import (  # noqa: E402
    jaccard_similarity,
    sha256_file,
    sha256_text,
    text_norm_sha256,
    text_prefix_hash,
    word_shingles,
)
from eval.hardneg.leakage import (  # noqa: E402
    check_candidate_against_eval,
    group_train_val_split,
)

DEFAULT_TASK3_CONFIG_PATH = DETECTOR_DIR / "task3_lora_config.yaml"
_WORD_RE = re.compile(r"\b\w+\b")
_HUMAN_LABELS = {"0", "human", "real", "authentic", "bonafide"}
_AI_LABELS = {"1", "ai", "llm", "synthetic", "fake", "machine", "spoof"}
_NON_LLM_GENERATORS = {"", "human", "real", "original", "none", "unknown"}


class SplitValidationError(ValueError):
    """Raised fail-closed when dataset splits are empty, malformed, or leak."""


@dataclass
class Task3Config:
    """Structured configuration for Task 3 LoRA training, evaluation, and registration."""

    base_model_dir: str = "detectors/text-detector/models/desklib-base"
    output_dir: str = "detectors/text-detector/models/desklib-finetuned"
    lora_subdir: str = "lora_adapter"

    # LoRA hyperparameters
    lora_r: int = 8
    lora_alpha: int = 16
    lora_dropout: float = 0.05
    target_modules: List[str] = field(default_factory=lambda: ["query_proj", "value_proj"])
    bias: str = "none"
    freeze_classifier_head: bool = True

    # Training hyperparameters
    seed: int = 42
    epochs: int = 4
    batch_size: int = 4
    grad_accum: int = 4
    lr: float = 2e-5
    weight_decay: float = 0.01
    warmup_ratio: float = 0.1
    max_grad_norm: float = 1.0
    max_len: int = 512
    fp16: bool = True
    early_stopping_patience: int = 2
    selection_metric: str = "ood_fpr_at_matched_recall"
    ood_human_weight: float = 2.0
    min_words: int = 40

    # Dataset & split paths
    data_paths_config: str = "eval/config/data_paths.yaml"
    train_file: str = "eval/data/hardneg/text/train.jsonl"
    val_file: str = "eval/data/hardneg/text/val.jsonl"
    eval_file: str = "eval/data/text/text_eval_manifest.jsonl"
    fresh_llm_file: str = ""
    paraphrased_eval_file: str = ""
    val_ratio: float = 0.15
    enforce_task7_eval_index: bool = True

    # Evaluation & reports
    baseline_ood_fpr_ref: float = 0.27
    target_recall: Optional[float] = None
    max_eval_samples: Optional[int] = None
    report_dir: str = "eval/reports"
    report_prefix: str = "text_lora_task3_eval"

    # Registry & gate
    registry_path: str = "model_registry/registry.json"
    weights_manifest_path: str = "security/supply_chain/weights_sha256.json"
    manifest_path: str = "capability_manifests/detector_text.json"
    calibrator_path: str = "eval/calibration/checkpoints/v2/detector_text_lora_temperature_v2.0.0.json"
    entry_id: str = "detector_text@1.2.0-lora-hardneg"
    version: str = "1.2.0-lora-hardneg"
    max_ood_human_fpr: float = 0.27

    @classmethod
    def from_file(cls, path: Path) -> "Task3Config":
        raw_text = Path(path).read_text(encoding="utf-8")
        if Path(path).suffix.lower() == ".json":
            raw = json.loads(raw_text)
        else:
            raw = yaml.safe_load(raw_text) or {}
        if not isinstance(raw, dict):
            raise ValueError(f"Expected mapping in Task 3 config: {path}")

        cfg = cls()
        model_sec = raw.get("model", {})
        lora_sec = raw.get("lora", {})
        train_sec = raw.get("training", {})
        data_sec = raw.get("data", {})
        eval_sec = raw.get("evaluation", {})
        reg_sec = raw.get("registry", {})

        flat: Dict[str, Any] = {}
        for sec in (raw, model_sec, lora_sec, train_sec, data_sec, eval_sec, reg_sec):
            if isinstance(sec, dict):
                for k, v in sec.items():
                    if k not in {"model", "lora", "training", "data", "evaluation", "registry"}:
                        flat[k] = v

        if "r" in flat and "lora_r" not in flat:
            flat["lora_r"] = flat.pop("r")
        if "target_modules" in flat and isinstance(flat["target_modules"], str):
            flat["target_modules"] = [m.strip() for m in flat["target_modules"].split(",") if m.strip()]

        for k, v in flat.items():
            if hasattr(cfg, k):
                setattr(cfg, k, copy.deepcopy(v))
        return cfg

    def to_dict(self) -> Dict[str, Any]:
        return copy.deepcopy(self.__dict__)


def count_words(text: str) -> int:
    return len(_WORD_RE.findall(text))


def normalize_binary_label(raw_label: Any, *, is_mage_csv: bool = False) -> int:
    """Map heterogeneous repo labels to canonical AEGIS polarity (0=human, 1=ai)."""
    if isinstance(raw_label, bool):
        raise SplitValidationError(f"Boolean label is ambiguous: {raw_label!r}")
    token = str(raw_label).strip().lower()
    if is_mage_csv:
        if token in {"1", "human"}:
            return 0
        if token in {"0", "ai", "machine", "llm"}:
            return 1
    if token in _HUMAN_LABELS:
        return 0
    if token in _AI_LABELS:
        return 1
    raise SplitValidationError(f"Invalid text label {raw_label!r}; expected human(0) or ai/llm(1).")


def _infer_paraphrased(row: Dict[str, Any], generator: str) -> bool:
    if isinstance(row.get("paraphrased"), bool):
        return bool(row["paraphrased"])
    if str(row.get("paraphrased", "")).strip().lower() in {"true", "1", "yes"}:
        return True
    variant = str(row.get("variant") or row.get("type") or "").strip().lower()
    if variant in {"paraphrased", "ai_paraphrased", "para"} or "paraphras" in variant:
        return True
    if "para" in generator.lower():
        return True
    return False


def normalize_text_record(
    row: Dict[str, Any],
    *,
    idx: int = 0,
    source_name: str = "dataset",
    is_mage_csv: bool = False,
    default_paraphrased: Optional[bool] = None,
) -> Dict[str, Any]:
    """Normalize a Task 7, Task 4, MAGE, or custom text record into canonical schema."""
    text = str(row.get("text") or "").strip()
    if not text:
        raise SplitValidationError(f"Record #{idx} in {source_name} has empty 'text'.")
    if "label" not in row or row["label"] in (None, ""):
        raise SplitValidationError(f"Record #{idx} in {source_name} is missing 'label'.")

    label = normalize_binary_label(row["label"], is_mage_csv=is_mage_csv)
    sid = str(row.get("sample_id") or row.get("id") or f"{source_name}_{idx}").strip()
    raw_gen = str(row.get("generator") or row.get("model") or "").strip()
    if label == 0:
        if raw_gen and raw_gen.lower() not in _NON_LLM_GENERATORS:
            raise SplitValidationError(
                f"Record {sid!r} has human label=0 but non-human generator={raw_gen!r}."
            )
        generator = "human"
    else:
        generator = raw_gen or "llm"

    is_para = (
        bool(default_paraphrased)
        if default_paraphrased is not None
        else _infer_paraphrased(row, generator)
    )
    if label == 0:
        variant = str(row.get("variant") or "clean").strip().lower()
        is_para = False
    else:
        variant = "paraphrased" if is_para else "clean"

    genre = str(row.get("genre") or row.get("domain") or "general").strip()
    writer_style = str(row.get("writer_style") or row.get("style") or ("non_native_esl" if genre == "non_native_esl" else "standard")).strip()
    hardneg_category = str(row.get("hardneg_category") or "").strip()
    if not hardneg_category:
        if label == 0:
            if writer_style.lower() in {"non_native", "non_native_esl", "esl", "l2"} or genre.lower() == "non_native_esl":
                hardneg_category = "human_non_native_fp"
            elif genre.lower() not in {"general", "unknown"} or writer_style.lower() in {"formal_prose", "edited_prose", "ood"}:
                hardneg_category = "human_ood_genre_fp"
            else:
                hardneg_category = "human_general"
        else:
            hardneg_category = "ai_paraphrased" if is_para else "ai_clean"

    identity = str(row.get("identity") or row.get("author_id") or f"txt_auth_{sid}").strip()
    source_id = str(row.get("source_id") or row.get("parent_id") or sid).strip()
    parent_id = str(row.get("parent_id") or "").strip()
    sha = str(row.get("sha256") or "").strip().lower() or sha256_text(text)
    norm_sha = str(row.get("text_norm_sha256") or "").strip().lower() or text_norm_sha256(text)
    pref_hash = str(row.get("prefix80_hash") or "").strip().lower() or text_prefix_hash(text, chars=80)

    return {
        "id": sid,
        "sample_id": sid,
        "text": text,
        "label": label,
        "true_label": "human" if label == 0 else "ai",
        "split": str(row.get("split") or "").strip(),
        "identity": identity,
        "source_id": source_id,
        "parent_id": parent_id,
        "generator": generator,
        "genre": genre,
        "writer_style": writer_style,
        "hardneg_category": hardneg_category,
        "variant": variant,
        "paraphrased": bool(is_para),
        "word_count": int(row.get("word_count") or count_words(text)),
        "baseline_score": float(row["baseline_score"]) if row.get("baseline_score") not in (None, "") else None,
        "source": str(row.get("source") or row.get("source_dataset") or source_name),
        "license": str(row.get("license") or "research"),
        "sha256": sha,
        "text_norm_sha256": norm_sha,
        "prefix80_hash": pref_hash,
    }


def load_text_records(
    path: Path,
    *,
    default_paraphrased: Optional[bool] = None,
    limit: Optional[int] = None,
) -> List[Dict[str, Any]]:
    """Load and normalize JSONL, JSON, or CSV text dataset records."""
    p = Path(path)
    if not p.is_file():
        raise FileNotFoundError(f"Text dataset file not found: {p}")

    raw_rows: List[Dict[str, Any]] = []
    suffix = p.suffix.lower()
    if suffix == ".jsonl":
        with p.open("r", encoding="utf-8") as fh:
            for line in fh:
                if line.strip():
                    raw_rows.append(json.loads(line))
    elif suffix == ".json":
        payload = json.loads(p.read_text(encoding="utf-8"))
        if isinstance(payload, list):
            raw_rows = list(payload)
        elif isinstance(payload, dict):
            raw_rows = list(payload.get("samples") or payload.get("records") or [])
    elif suffix == ".csv":
        with p.open("r", encoding="utf-8-sig", newline="") as fh:
            raw_rows = [dict(r) for r in csv.DictReader(fh)]
    else:
        raise SplitValidationError(f"Unsupported dataset format {suffix!r} for {p}")

    is_mage = "mage" in p.name.lower()
    records = [
        normalize_text_record(
            row,
            idx=i,
            source_name=p.stem,
            is_mage_csv=is_mage,
            default_paraphrased=default_paraphrased,
        )
        for i, row in enumerate(raw_rows)
    ]
    if limit is not None and limit > 0:
        records = records[:limit]
    return records


def assign_sample_weights(
    records: Sequence[Dict[str, Any]],
    *,
    ood_human_weight: float = 2.0,
) -> List[Dict[str, Any]]:
    """Attach training sample weights emphasizing OOD / non-native / edited human hard negatives."""
    weighted: List[Dict[str, Any]] = []
    for rec in records:
        copy_rec = dict(rec)
        weight = 1.0
        if rec["label"] == 0:
            cat = str(rec.get("hardneg_category") or "").lower()
            style = str(rec.get("writer_style") or "").lower()
            if cat in {"human_ood_genre_fp", "human_non_native_fp"} or style in {
                "non_native_esl",
                "formal_prose",
                "edited_prose",
                "ood",
            }:
                weight = float(ood_human_weight)
            if rec.get("baseline_score") is not None and float(rec["baseline_score"]) >= 0.40:
                weight = max(weight, float(ood_human_weight))
        copy_rec["sample_weight"] = weight
        weighted.append(copy_rec)
    return weighted


def _index_records_for_overlap(
    records: Sequence[Dict[str, Any]],
    *,
    ngram_size: int = 5,
    blocked_generators: Optional[Iterable[str]] = None,
) -> ModalityEvalIndex:
    idx = ModalityEvalIndex(modality="text")
    if blocked_generators:
        for g in blocked_generators:
            tok = str(g).strip().lower()
            if tok and tok not in _NON_LLM_GENERATORS:
                idx.blocked_generators.add(tok)

    for r in records:
        sid = str(r.get("sample_id") or r.get("id") or "")
        idx.record_count += 1
        if r.get("identity"):
            idx.identities.add(str(r["identity"]).strip())
        for k in ("source_id", "parent_id"):
            val = str(r.get(k) or "").strip()
            if val:
                idx.source_ids.add(val)
        if sid:
            idx.source_ids.add(sid)
        if r.get("sha256"):
            idx.sha256s.add(str(r["sha256"]).lower())
        txt = str(r.get("text") or "")
        if txt:
            idx.sha256s.add(sha256_text(txt))
            idx.text_norm_hashes.setdefault(text_norm_sha256(txt), sid)
            idx.text_prefix_hashes.setdefault(text_prefix_hash(txt, chars=80), sid)
            sh = word_shingles(txt, k=ngram_size)
            if sh:
                idx.text_shingles.append((sid, sh))
        gen = str(r.get("generator") or "").strip().lower()
        if int(r["label"]) == 1 and gen and gen not in _NON_LLM_GENERATORS:
            idx.blocked_generators.add(gen)
    return idx


def _check_internal_text_overlap(
    split_a: Sequence[Dict[str, Any]],
    split_b: Sequence[Dict[str, Any]],
    *,
    label_a: str,
    label_b: str,
    ngram_size: int = 5,
    jaccard_max: float = 0.50,
) -> List[str]:
    """Detect identity, source/parent, exact hash, prefix, or n-gram overlap between two splits."""
    issues: List[str] = []
    a_ids: Set[str] = set()
    a_srcs: Set[str] = set()
    a_shas: Set[str] = set()
    a_norm: Dict[str, str] = {}
    a_pref: Dict[str, str] = {}
    a_shingles: List[Tuple[str, Set[str]]] = []

    for r in split_a:
        sid = str(r["sample_id"])
        if r.get("identity"):
            a_ids.add(str(r["identity"]))
        for k in ("source_id", "parent_id", "sample_id", "id"):
            v = str(r.get(k) or "").strip()
            if v:
                a_srcs.add(v)
        a_shas.add(str(r["sha256"]))
        a_norm.setdefault(str(r["text_norm_sha256"]), sid)
        a_pref.setdefault(str(r["prefix80_hash"]), sid)
        sh = word_shingles(r["text"], k=ngram_size)
        if sh:
            a_shingles.append((sid, sh))

    for r in split_b:
        bsid = str(r["sample_id"])
        ident = str(r.get("identity") or "").strip()
        if ident and ident in a_ids:
            issues.append(f"{label_a}<->{label_b} identity overlap on {bsid} ({ident})")
        for k in ("source_id", "parent_id", "sample_id", "id"):
            v = str(r.get(k) or "").strip()
            if v and v in a_srcs:
                issues.append(f"{label_a}<->{label_b} source/parent overlap on {bsid} ({v})")
                break
        if r["sha256"] in a_shas:
            issues.append(f"{label_a}<->{label_b} sha256 overlap on {bsid}")
        elif r["text_norm_sha256"] in a_norm:
            issues.append(f"{label_a}<->{label_b} normalized text overlap on {bsid}~{a_norm[r['text_norm_sha256']]}")
        elif r["prefix80_hash"] in a_pref:
            issues.append(f"{label_a}<->{label_b} prefix80 overlap on {bsid}~{a_pref[r['prefix80_hash']]}")
        else:
            bsh = word_shingles(r["text"], k=ngram_size)
            if bsh:
                for asid, ash in a_shingles:
                    if jaccard_similarity(bsh, ash) >= jaccard_max:
                        issues.append(f"{label_a}<->{label_b} ngram Jaccard overlap on {bsid}~{asid}")
                        break
    return issues


def validate_task3_splits(
    train_records: Sequence[Dict[str, Any]],
    val_records: Sequence[Dict[str, Any]],
    eval_records: Sequence[Dict[str, Any]],
    *,
    min_words: int = 1,
    require_clean_and_paraphrased_eval: bool = True,
    blocked_eval_generators: Optional[Iterable[str]] = None,
    protected_eval_idx: Optional[ModalityEvalIndex] = None,
    ngram_size: int = 5,
    jaccard_max: float = 0.50,
) -> Dict[str, Any]:
    """Fail-closed validation of split emptiness, label sanity, generator isolation, and leakage."""
    errors: List[str] = []

    for split_name, recs in (("train", train_records), ("val", val_records), ("heldout_eval", eval_records)):
        if not recs:
            errors.append(f"{split_name} split is empty.")
            continue
        labels = {int(r["label"]) for r in recs}
        if labels != {0, 1}:
            errors.append(f"{split_name} split must contain both classes {{0, 1}}, found {sorted(labels)}.")
        for r in recs:
            if not str(r.get("text") or "").strip():
                errors.append(f"{split_name}:{r.get('sample_id')} has empty text.")
            if int(r.get("word_count") or count_words(r["text"])) < min_words:
                errors.append(
                    f"{split_name}:{r.get('sample_id')} word_count={r.get('word_count')} < min_words={min_words}."
                )

    if eval_records and require_clean_and_paraphrased_eval:
        clean_ai = [r for r in eval_records if r["label"] == 1 and not r["paraphrased"]]
        para_ai = [r for r in eval_records if r["label"] == 1 and r["paraphrased"]]
        if not clean_ai:
            errors.append("heldout_eval has no clean AI samples (variant='clean') for separate reporting.")
        if not para_ai:
            errors.append("heldout_eval has no paraphrased AI samples (variant='paraphrased') for separate reporting.")

    if errors:
        raise SplitValidationError("Split validation failed: " + "; ".join(errors))

    near_dup_cfg = {"text_ngram_size": ngram_size, "text_ngram_jaccard_max": jaccard_max}

    # 1. Train <-> Val isolation
    tv_issues = _check_internal_text_overlap(
        train_records, val_records, label_a="train", label_b="val",
        ngram_size=ngram_size, jaccard_max=jaccard_max,
    )
    errors.extend(tv_issues)

    # 2. (Train + Val) <-> Held-out Eval isolation (including held-out LLM generators)
    eval_idx = _index_records_for_overlap(
        eval_records, ngram_size=ngram_size, blocked_generators=blocked_eval_generators
    )
    for split_name, recs in (("train", train_records), ("val", val_records)):
        for r in recs:
            reasons = check_candidate_against_eval(
                r, eval_idx, "text", near_dup_cfg, allowed_retrain_generators=set()
            )
            for reason in reasons:
                errors.append(f"{split_name}:{r['sample_id']} leaks into heldout_eval ({reason})")
            if protected_eval_idx is not None:
                prot_reasons = check_candidate_against_eval(
                    r, protected_eval_idx, "text", near_dup_cfg, allowed_retrain_generators=set()
                )
                for reason in prot_reasons:
                    errors.append(f"{split_name}:{r['sample_id']} leaks into Task7 protected_eval ({reason})")

    if errors:
        raise SplitValidationError("Leakage validation failed: " + "; ".join(errors[:15]))

    def _stats(recs: Sequence[Dict[str, Any]]) -> Dict[str, Any]:
        human = [r for r in recs if r["label"] == 0]
        ai_clean = [r for r in recs if r["label"] == 1 and not r["paraphrased"]]
        ai_para = [r for r in recs if r["label"] == 1 and r["paraphrased"]]
        return {
            "total": len(recs),
            "human": len(human),
            "ai_clean": len(ai_clean),
            "ai_paraphrased": len(ai_para),
            "human_genres": sorted({str(r.get("genre")) for r in human}),
            "human_styles": sorted({str(r.get("writer_style")) for r in human}),
            "ai_generators": sorted({str(r.get("generator")) for r in (ai_clean + ai_para)}),
        }

    return {
        "passed": True,
        "train": _stats(train_records),
        "val": _stats(val_records),
        "heldout_eval": _stats(eval_records),
        "blocked_generators": sorted(eval_idx.blocked_generators),
    }


def prepare_task3_splits(
    cfg: Task3Config,
    *,
    repo_root: Path = REPO_ROOT,
    require_clean_and_paraphrased_eval: bool = True,
    filter_short_eval: bool = True,
) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]], List[Dict[str, Any]], Dict[str, Any]]:
    """Load, merge, weight, and validate Task 3 train/val/heldout_eval datasets."""
    train_path = resolve_path(cfg.train_file, repo_root)
    eval_path = resolve_path(cfg.eval_file, repo_root)

    train_records = load_text_records(train_path)
    val_records: List[Dict[str, Any]] = []
    val_path: Optional[Path] = None
    if cfg.val_file:
        val_path = resolve_path(cfg.val_file, repo_root)
        if not val_path.is_file():
            raise FileNotFoundError(f"Validation dataset file not found: {val_path}")
        val_records = load_text_records(val_path)

    eval_records = load_text_records(eval_path, limit=cfg.max_eval_samples)
    if cfg.paraphrased_eval_file:
        para_path = resolve_path(cfg.paraphrased_eval_file, repo_root)
        eval_records.extend(load_text_records(para_path, default_paraphrased=True))

    filtered_short_eval = 0
    if filter_short_eval and int(cfg.min_words) > 1:
        before_n = len(eval_records)
        eval_records = [r for r in eval_records if int(r.get("word_count") or 0) >= int(cfg.min_words)]
        filtered_short_eval = before_n - len(eval_records)

    if cfg.fresh_llm_file:
        fresh_path = resolve_path(cfg.fresh_llm_file, repo_root)
        fresh_records = load_text_records(fresh_path)
        if not val_records:
            combined = train_records + fresh_records
            train_records, val_records = group_train_val_split(
                combined, val_ratio=cfg.val_ratio, seed=cfg.seed
            )
        else:
            fresh_tr, fresh_va = group_train_val_split(
                fresh_records, val_ratio=cfg.val_ratio, seed=cfg.seed
            )
            train_records.extend(fresh_tr)
            val_records.extend(fresh_va)
    elif not val_records:
        train_records, val_records = group_train_val_split(
            train_records, val_ratio=cfg.val_ratio, seed=cfg.seed
        )

    blocked_gens: List[str] = []
    protected_idx: Optional[ModalityEvalIndex] = None
    ngram_size = 5
    jaccard_max = 0.50

    data_paths_yaml = resolve_path(cfg.data_paths_config, repo_root)
    if data_paths_yaml.is_file():
        hn_cfg = load_hardneg_config(data_paths_yaml)
        blocked_gens = list((hn_cfg.get("text") or {}).get("blocked_eval_generators") or [])
        near_dup = hn_cfg.get("near_dup") or {}
        ngram_size = int(near_dup.get("text_ngram_size", 5))
        jaccard_max = float(near_dup.get("text_ngram_jaccard_max", 0.50))
        if cfg.enforce_task7_eval_index:
            protected_idx = build_protected_eval_index(hn_cfg, repo_root=repo_root).text

    train_weighted = assign_sample_weights(train_records, ood_human_weight=cfg.ood_human_weight)
    val_weighted = assign_sample_weights(val_records, ood_human_weight=cfg.ood_human_weight)

    summary = validate_task3_splits(
        train_weighted,
        val_weighted,
        eval_records,
        min_words=max(1, int(cfg.min_words)),
        require_clean_and_paraphrased_eval=require_clean_and_paraphrased_eval,
        blocked_eval_generators=blocked_gens,
        protected_eval_idx=protected_idx,
        ngram_size=ngram_size,
        jaccard_max=jaccard_max,
    )
    summary["filtered_short_eval_count"] = filtered_short_eval
    summary["manifests"] = {
        "train_file": str(train_path),
        "train_sha256": sha256_file(train_path),
        "val_file": str(val_path) if val_path is not None else None,
        "val_sha256": sha256_file(val_path) if val_path is not None else None,
        "eval_file": str(eval_path),
        "eval_sha256": sha256_file(eval_path),
    }
    return train_weighted, val_weighted, eval_records, summary
