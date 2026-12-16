"""
Evaluation benchmark for AEGIS DeBERTa-v3 / Desklib text detector.

Compares baseline (pre-fine-tuning) vs. Task 3 LoRA fine-tuned model on the exact
same held-out evaluation set, reporting:
  - OOD human FPR before vs. after (tracked against the 27% baseline at matched recall)
  - Held-out LLM recall before vs. after (overall & per-generator)
  - Separate metrics for clean text vs. paraphrased text
  - Structured JSON, CSV (summary + per-sample predictions), and Markdown reports
"""
from __future__ import annotations

import argparse
import csv
import json
import os
import sys
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

import numpy as np
import torch
from sklearn.metrics import (
    auc,
    precision_recall_fscore_support,
    roc_auc_score,
    roc_curve,
)

_PARENT_DIR = Path(__file__).resolve().parents[1]
_REPO_ROOT = _PARENT_DIR.parents[1]
for _p in (str(_PARENT_DIR), str(_REPO_ROOT)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from desklib_model import load_desklib  # noqa: E402
from task3_data import load_text_records, normalize_text_record  # noqa: E402


def compute_metrics_at_1pct_fpr(y_true: Sequence[int], y_scores: Sequence[float]) -> Dict[str, float]:
    """Compute ROC-AUC and recall/threshold at <= 1% FPR operating point."""
    if len(set(y_true)) < 2:
        raise ValueError("Cannot compute ROC metrics on a single-class evaluation subset.")
    fpr, tpr, thresholds = roc_curve(y_true, y_scores)
    idx = np.where(fpr <= 0.01)[0]
    best_idx = int(idx[-1]) if len(idx) > 0 else 0
    roc_auc = auc(fpr, tpr)
    return {
        "roc_auc": round(float(roc_auc), 4),
        "tpr_at_1pct_fpr": round(float(tpr[best_idx]), 4),
        "threshold_at_1pct_fpr": round(float(thresholds[best_idx]), 4),
    }


def compute_threshold_at_matched_recall(
    y_true: Sequence[int],
    y_scores: Sequence[float],
    target_recall: Optional[float] = None,
    default_threshold: float = 0.5,
) -> Dict[str, float]:
    """Find the operating threshold achieving recall >= target_recall with minimum FPR.

    When multiple thresholds satisfy recall >= target_recall, selects the lowest FPR
    (and highest threshold on ties) so OOD human false positives are minimized without
    sacrificing LLM recall.
    """
    y_arr = np.asarray(y_true, dtype=np.int32)
    s_arr = np.asarray(y_scores, dtype=np.float64)
    if len(set(y_arr.tolist())) < 2:
        raise ValueError("Cannot compute matched-recall threshold on a single-class subset.")

    pos_mask = y_arr == 1
    neg_mask = y_arr == 0

    if target_recall is None:
        base_preds = s_arr >= default_threshold
        target_recall = float(np.mean(base_preds[pos_mask]))

    fpr_curve, tpr_curve, thresholds = roc_curve(y_arr, s_arr)
    # Candidate thresholds: ROC curve thresholds + exact unique scores + default_threshold
    candidates = sorted(
        set(
            [float(t) for t in thresholds if np.isfinite(t)]
            + [float(s) for s in s_arr]
            + [float(default_threshold), 0.0]
        ),
        reverse=True,
    )

    best: Optional[Tuple[float, float, float, float]] = None
    tol = 1e-9
    for thr in candidates:
        preds = s_arr >= thr
        rec = float(np.mean(preds[pos_mask]))
        fpr = float(np.mean(preds[neg_mask]))
        if rec + tol >= float(target_recall):
            # Minimize FPR first, then maximize threshold (stricter), then maximize recall
            key = (fpr, -thr, -rec)
            if best is None or key < (best[0], best[1], best[2]):
                best = (fpr, -thr, -rec, thr)

    if best is None:
        # Fallback to lowest threshold (recall = 1.0)
        min_thr = float(np.min(s_arr))
        preds = s_arr >= min_thr
        return {
            "target_recall": round(float(target_recall), 4),
            "threshold": round(min_thr, 6),
            "recall": round(float(np.mean(preds[pos_mask])), 4),
            "fpr": round(float(np.mean(preds[neg_mask])), 4),
        }

    chosen_thr = best[3]
    preds = s_arr >= chosen_thr
    return {
        "target_recall": round(float(target_recall), 4),
        "threshold": round(float(chosen_thr), 6),
        "recall": round(float(np.mean(preds[pos_mask])), 4),
        "fpr": round(float(np.mean(preds[neg_mask])), 4),
    }


def compute_partition_metrics(
    records: Sequence[Dict[str, Any]],
    scores: Sequence[float],
    *,
    target_recall: Optional[float] = None,
    default_threshold: float = 0.5,
) -> Dict[str, Any]:
    """Compute full classification, 1% FPR, and matched-recall metrics for a slice."""
    if not records or len(records) != len(scores):
        raise ValueError(f"Mismatched records ({len(records)}) and scores ({len(scores)}).")

    y_true = [int(r["label"]) for r in records]
    y_scores = [float(s) for s in scores]
    if len(set(y_true)) < 2:
        raise ValueError(f"Partition requires both classes {{0, 1}}, found {sorted(set(y_true))}.")

    n_human = sum(1 for y in y_true if y == 0)
    n_ai = sum(1 for y in y_true if y == 1)

    fpr1_stats = compute_metrics_at_1pct_fpr(y_true, y_scores)
    auroc = float(roc_auc_score(y_true, y_scores))

    preds_05 = [1 if s >= default_threshold else 0 for s in y_scores]
    acc_05 = sum(int(p == y) for p, y in zip(preds_05, y_true)) / len(y_true)
    prec_05, rec_05, f1_05, _ = precision_recall_fscore_support(
        y_true, preds_05, average="binary", zero_division=0
    )
    human_fps_05 = sum(1 for p, y in zip(preds_05, y_true) if y == 0 and p == 1)
    fpr_05 = human_fps_05 / max(1, n_human)

    matched = compute_threshold_at_matched_recall(
        y_true,
        y_scores,
        target_recall=target_recall if target_recall is not None else float(rec_05),
        default_threshold=default_threshold,
    )
    preds_m = [1 if s >= matched["threshold"] else 0 for s in y_scores]
    acc_m = sum(int(p == y) for p, y in zip(preds_m, y_true)) / len(y_true)

    return {
        "n_total": len(records),
        "n_human": n_human,
        "n_ai": n_ai,
        "roc_auc": round(auroc, 4),
        "tpr_at_1pct_fpr": fpr1_stats["tpr_at_1pct_fpr"],
        "threshold_at_1pct_fpr": fpr1_stats["threshold_at_1pct_fpr"],
        "accuracy_at_0_5": round(float(acc_05), 4),
        "precision_at_0_5": round(float(prec_05), 4),
        "recall_at_0_5": round(float(rec_05), 4),
        "f1_at_0_5": round(float(f1_05), 4),
        "ood_human_fpr_at_0_5": round(float(fpr_05), 4),
        "matched_recall_target": matched["target_recall"],
        "matched_recall_threshold": matched["threshold"],
        "recall_at_matched_threshold": matched["recall"],
        "ood_human_fpr_at_matched_recall": matched["fpr"],
        "accuracy_at_matched_threshold": round(float(acc_m), 4),
    }


def evaluate_predictions(
    records: Sequence[Dict[str, Any]],
    scores: Sequence[float],
    *,
    target_recall_overall: Optional[float] = None,
    target_recall_clean: Optional[float] = None,
    target_recall_paraphrased: Optional[float] = None,
    default_threshold: float = 0.5,
    require_clean_and_paraphrased: bool = True,
) -> Dict[str, Any]:
    """Evaluate predictions across overall, clean vs. paraphrased, generators, and human groups."""
    if len(records) != len(scores):
        raise ValueError(f"Expected equal lengths for records ({len(records)}) and scores ({len(scores)}).")
    if not records:
        raise ValueError("Cannot evaluate empty record list.")

    norm_records = [
        r if "paraphrased" in r and "label" in r and isinstance(r["label"], int)
        else normalize_text_record(r, idx=i, source_name="eval")
        for i, r in enumerate(records)
    ]

    overall_m = compute_partition_metrics(
        norm_records,
        scores,
        target_recall=target_recall_overall,
        default_threshold=default_threshold,
    )
    matched_thr = overall_m["matched_recall_threshold"]

    human_idx = [i for i, r in enumerate(norm_records) if r["label"] == 0]
    clean_ai_idx = [i for i, r in enumerate(norm_records) if r["label"] == 1 and not r["paraphrased"]]
    para_ai_idx = [i for i, r in enumerate(norm_records) if r["label"] == 1 and r["paraphrased"]]

    if require_clean_and_paraphrased:
        if not human_idx:
            raise ValueError("Evaluation set contains no human samples (label=0).")
        if not clean_ai_idx:
            raise ValueError("Evaluation set contains no clean AI samples for separate clean evaluation.")
        if not para_ai_idx:
            raise ValueError("Evaluation set contains no paraphrased AI samples for separate paraphrased evaluation.")

    clean_m: Optional[Dict[str, Any]] = None
    if human_idx and clean_ai_idx:
        c_idx = clean_ai_idx + human_idx
        clean_m = compute_partition_metrics(
            [norm_records[i] for i in c_idx],
            [scores[i] for i in c_idx],
            target_recall=target_recall_clean,
            default_threshold=default_threshold,
        )

    para_m: Optional[Dict[str, Any]] = None
    if human_idx and para_ai_idx:
        p_idx = para_ai_idx + human_idx
        para_m = compute_partition_metrics(
            [norm_records[i] for i in p_idx],
            [scores[i] for i in p_idx],
            target_recall=target_recall_paraphrased,
            default_threshold=default_threshold,
        )

    # Breakdown by LLM generator (held-out LLM recall)
    gen_groups: Dict[str, List[Tuple[Dict[str, Any], float]]] = defaultdict(list)
    human_groups: Dict[str, List[Tuple[Dict[str, Any], float]]] = defaultdict(list)
    for rec, sc in zip(norm_records, scores):
        if rec["label"] == 1:
            gkey = f"{rec['generator']}{'_para' if rec['paraphrased'] else ''}"
            gen_groups[gkey].append((rec, float(sc)))
        else:
            hkey = str(rec.get("writer_style") or rec.get("genre") or "human")
            if rec.get("genre") and rec["genre"] != hkey:
                hkey = f"{rec['genre']}:{hkey}"
            human_groups[hkey].append((rec, float(sc)))

    by_generator: Dict[str, Dict[str, Any]] = {}
    for gname, items in sorted(gen_groups.items()):
        g_scores = [sc for _, sc in items]
        rec_05 = sum(1 for sc in g_scores if sc >= default_threshold) / len(g_scores)
        rec_m = sum(1 for sc in g_scores if sc >= matched_thr) / len(g_scores)
        by_generator[gname] = {
            "n": len(items),
            "paraphrased": bool(items[0][0]["paraphrased"]),
            "recall_at_0_5": round(float(rec_05), 4),
            "recall_at_matched_threshold": round(float(rec_m), 4),
            "mean_score": round(float(np.mean(g_scores)), 4),
        }

    by_human_group: Dict[str, Dict[str, Any]] = {}
    for hname, items in sorted(human_groups.items()):
        h_scores = [sc for _, sc in items]
        fpr_05 = sum(1 for sc in h_scores if sc >= default_threshold) / len(h_scores)
        fpr_m = sum(1 for sc in h_scores if sc >= matched_thr) / len(h_scores)
        by_human_group[hname] = {
            "n": len(items),
            "fpr_at_0_5": round(float(fpr_05), 4),
            "fpr_at_matched_threshold": round(float(fpr_m), 4),
            "mean_score": round(float(np.mean(h_scores)), 4),
        }

    return {
        "overall": overall_m,
        "clean": clean_m,
        "paraphrased": para_m,
        "by_generator": by_generator,
        "by_human_group": by_human_group,
    }


def score_records_with_model(
    records: Sequence[Dict[str, Any]],
    model: Any,
    tokenizer: Any,
    device: torch.device,
    *,
    max_len: int = 512,
    batch_size: int = 8,
) -> List[float]:
    """Run batched forward pass scoring on normalized records and return P(AI) probabilities."""
    model.eval()
    scores: List[float] = []
    texts = [str(r["text"]) for r in records]
    for start in range(0, len(texts), max(1, batch_size)):
        batch_texts = texts[start : start + max(1, batch_size)]
        enc = tokenizer(
            batch_texts,
            padding=True,
            truncation=True,
            max_length=max_len,
            return_tensors="pt",
        )
        input_ids = enc["input_ids"].to(device)
        attention_mask = enc["attention_mask"].to(device)
        with torch.inference_mode():
            out = model(input_ids=input_ids, attention_mask=attention_mask)
            logits = out["logits"] if isinstance(out, dict) else out.logits
            probs = torch.sigmoid(logits.reshape(-1)).float().detach().cpu().tolist()
        scores.extend(float(p) for p in probs)
    return scores


def compare_baseline_vs_finetuned(
    eval_records: Sequence[Dict[str, Any]],
    baseline_scores: Sequence[float],
    finetuned_scores: Sequence[float],
    *,
    baseline_ood_fpr_ref: float = 0.27,
    target_recall: Optional[float] = None,
    require_clean_and_paraphrased: bool = True,
    metadata: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """Compare baseline vs. fine-tuned scores on the exact same held-out evaluation records."""
    base_eval = evaluate_predictions(
        eval_records,
        baseline_scores,
        target_recall_overall=target_recall,
        require_clean_and_paraphrased=require_clean_and_paraphrased,
    )

    # Match fine-tuned operating recall to baseline's operating recall at 0.5 (or explicit target)
    matched_overall_target = (
        float(target_recall)
        if target_recall is not None
        else float(base_eval["overall"]["recall_at_0_5"])
    )
    matched_clean_target = (
        float(target_recall)
        if target_recall is not None
        else (float(base_eval["clean"]["recall_at_0_5"]) if base_eval["clean"] else None)
    )
    matched_para_target = (
        float(target_recall)
        if target_recall is not None
        else (float(base_eval["paraphrased"]["recall_at_0_5"]) if base_eval["paraphrased"] else None)
    )

    ft_eval = evaluate_predictions(
        eval_records,
        finetuned_scores,
        target_recall_overall=matched_overall_target,
        target_recall_clean=matched_clean_target,
        target_recall_paraphrased=matched_para_target,
        require_clean_and_paraphrased=require_clean_and_paraphrased,
    )

    fpr_before = float(base_eval["overall"]["ood_human_fpr_at_0_5"])
    fpr_after_matched = float(ft_eval["overall"]["ood_human_fpr_at_matched_recall"])
    fpr_after_05 = float(ft_eval["overall"]["ood_human_fpr_at_0_5"])
    recall_before = float(base_eval["overall"]["recall_at_0_5"])
    recall_after_matched = float(ft_eval["overall"]["recall_at_matched_threshold"])
    recall_after_05 = float(ft_eval["overall"]["recall_at_0_5"])

    summary = {
        "baseline_ood_fpr_ref": float(baseline_ood_fpr_ref),
        "ood_human_fpr_before_at_0_5": fpr_before,
        "ood_human_fpr_after_at_0_5": fpr_after_05,
        "ood_human_fpr_after_at_matched_recall": fpr_after_matched,
        "matched_recall_target": round(matched_overall_target, 4),
        "matched_recall_threshold": ft_eval["overall"]["matched_recall_threshold"],
        "heldout_llm_recall_before": recall_before,
        "heldout_llm_recall_after_at_matched": recall_after_matched,
        "heldout_llm_recall_after_at_0_5": recall_after_05,
        "fpr_delta_vs_before": round(fpr_after_matched - fpr_before, 4),
        "fpr_delta_vs_27pct_ref": round(fpr_after_matched - float(baseline_ood_fpr_ref), 4),
        "below_27pct_baseline": fpr_after_matched < float(baseline_ood_fpr_ref),
        "clean_roc_auc_before": base_eval["clean"]["roc_auc"] if base_eval["clean"] else None,
        "clean_roc_auc_after": ft_eval["clean"]["roc_auc"] if ft_eval["clean"] else None,
        "clean_recall_before": base_eval["clean"]["recall_at_0_5"] if base_eval["clean"] else None,
        "clean_recall_after_at_matched": (
            ft_eval["clean"]["recall_at_matched_threshold"] if ft_eval["clean"] else None
        ),
        "clean_ood_fpr_after_at_matched": (
            ft_eval["clean"]["ood_human_fpr_at_matched_recall"] if ft_eval["clean"] else None
        ),
        "paraphrased_roc_auc_before": (
            base_eval["paraphrased"]["roc_auc"] if base_eval["paraphrased"] else None
        ),
        "paraphrased_roc_auc_after": (
            ft_eval["paraphrased"]["roc_auc"] if ft_eval["paraphrased"] else None
        ),
        "paraphrased_recall_before": (
            base_eval["paraphrased"]["recall_at_0_5"] if base_eval["paraphrased"] else None
        ),
        "paraphrased_recall_after_at_matched": (
            ft_eval["paraphrased"]["recall_at_matched_threshold"] if ft_eval["paraphrased"] else None
        ),
        "paraphrased_ood_fpr_after_at_matched": (
            ft_eval["paraphrased"]["ood_human_fpr_at_matched_recall"] if ft_eval["paraphrased"] else None
        ),
    }

    return {
        "generated_at_utc": datetime.now(timezone.utc).isoformat(),
        "metadata": metadata or {},
        "summary": summary,
        "baseline": base_eval,
        "finetuned": ft_eval,
    }


def _render_markdown_report(comparison: Dict[str, Any]) -> str:
    s = comparison["summary"]
    b = comparison["baseline"]
    f = comparison["finetuned"]
    meta = comparison.get("metadata") or {}

    lines = [
        "# Task 3 Evaluation Report — DeBERTa-v3 LoRA on OOD Human Hard Negatives",
        "",
        f"- **Generated (UTC):** `{comparison['generated_at_utc']}`",
        f"- **Base Model:** `{meta.get('base_model_dir', 'desklib/ai-text-detector-v1.01')}`",
        f"- **LoRA Adapter:** `{meta.get('adapter_dir', 'N/A')}`",
        f"- **Held-Out Eval Samples:** `{b['overall']['n_total']}` (Human={b['overall']['n_human']}, AI={b['overall']['n_ai']})",
        f"- **Baseline OOD Human FPR Target:** `< {s['baseline_ood_fpr_ref']:.1%}` at matched held-out LLM recall (`{s['matched_recall_target']:.2%}`)",
        "",
        "## 1. Headline Before vs. After (Matched Recall)",
        "",
        "| Metric | Baseline (Pre-FT) | Fine-Tuned (LoRA) | Delta / Target |",
        "|---|---:|---:|---|",
        f"| **OOD Human FPR (@0.5)** | {s['ood_human_fpr_before_at_0_5']:.2%} | {s['ood_human_fpr_after_at_0_5']:.2%} | {s['ood_human_fpr_after_at_0_5'] - s['ood_human_fpr_before_at_0_5']:+.2%} |",
        f"| **OOD Human FPR (Matched Recall)** | {s['ood_human_fpr_before_at_0_5']:.2%} (ref {s['baseline_ood_fpr_ref']:.0%}) | **{s['ood_human_fpr_after_at_matched_recall']:.2%}** | `{s['fpr_delta_vs_before']:+.2%}` (`below_27pct={s['below_27pct_baseline']}`) |",
        f"| **Held-Out LLM Recall** | {s['heldout_llm_recall_before']:.2%} | **{s['heldout_llm_recall_after_at_matched']:.2%}** (@thr={s['matched_recall_threshold']:.4f}) | {s['heldout_llm_recall_after_at_matched'] - s['heldout_llm_recall_before']:+.2%} |",
        f"| **Overall ROC-AUC** | {b['overall']['roc_auc']:.4f} | **{f['overall']['roc_auc']:.4f}** | {f['overall']['roc_auc'] - b['overall']['roc_auc']:+.4f} |",
        f"| **Overall TPR @ 1% FPR** | {b['overall']['tpr_at_1pct_fpr']:.2%} | **{f['overall']['tpr_at_1pct_fpr']:.2%}** | {f['overall']['tpr_at_1pct_fpr'] - b['overall']['tpr_at_1pct_fpr']:+.2%} |",
        "",
        "## 2. Clean vs. Paraphrased Text (Evaluated Separately)",
        "",
        "| Partition | Model | N (Human / AI) | ROC-AUC | Recall (@0.5) | Recall (Matched) | OOD Human FPR (Matched) | TPR @ 1% FPR |",
        "|---|---|---:|---:|---:|---:|---:|---:|",
    ]

    for part_name, label in (("clean", "Clean LLM vs Human"), ("paraphrased", "Paraphrased LLM vs Human")):
        bm = b.get(part_name)
        fm = f.get(part_name)
        if bm and fm:
            lines.append(
                f"| {label} | Baseline | {bm['n_human']}/{bm['n_ai']} | {bm['roc_auc']:.4f} | "
                f"{bm['recall_at_0_5']:.2%} | {bm['recall_at_matched_threshold']:.2%} | "
                f"{bm['ood_human_fpr_at_matched_recall']:.2%} | {bm['tpr_at_1pct_fpr']:.2%} |"
            )
            lines.append(
                f"| {label} | **Fine-Tuned (LoRA)** | {fm['n_human']}/{fm['n_ai']} | **{fm['roc_auc']:.4f}** | "
                f"{fm['recall_at_0_5']:.2%} | **{fm['recall_at_matched_threshold']:.2%}** | "
                f"**{fm['ood_human_fpr_at_matched_recall']:.2%}** | **{fm['tpr_at_1pct_fpr']:.2%}** |"
            )

    lines.extend([
        "",
        "## 3. Held-Out LLM Recall by Generator",
        "",
        "| Generator Slice | N | Paraphrased | Baseline Recall (@0.5) | Fine-Tuned Recall (@Matched) | Mean Score (Before -> After) |",
        "|---|---:|:---:|---:|---:|---|",
    ])
    for gname, bg in b["by_generator"].items():
        fg = f["by_generator"].get(gname, {})
        lines.append(
            f"| `{gname}` | {bg['n']} | {bg['paraphrased']} | {bg['recall_at_0_5']:.2%} | "
            f"{fg.get('recall_at_matched_threshold', 0.0):.2%} | {bg['mean_score']:.4f} -> {fg.get('mean_score', 0.0):.4f} |"
        )

    lines.extend([
        "",
        "## 4. OOD Human FPR by Genre / Style",
        "",
        "| Human Slice | N | Baseline FPR (@0.5) | Fine-Tuned FPR (@0.5) | Fine-Tuned FPR (@Matched) |",
        "|---|---:|---:|---:|---:|",
    ])
    for hname, bh in b["by_human_group"].items():
        fh = f["by_human_group"].get(hname, {})
        lines.append(
            f"| `{hname}` | {bh['n']} | {bh['fpr_at_0_5']:.2%} | "
            f"{fh.get('fpr_at_0_5', 0.0):.2%} | {fh.get('fpr_at_matched_threshold', 0.0):.2%} |"
        )
    lines.append("")
    return "\n".join(lines)


def write_evaluation_artifacts(
    comparison: Dict[str, Any],
    eval_records: Sequence[Dict[str, Any]],
    baseline_scores: Sequence[float],
    finetuned_scores: Sequence[float],
    *,
    report_dir: Path,
    report_prefix: str = "text_lora_task3_eval",
) -> Dict[str, Path]:
    """Persist structured JSON, CSV summary, per-sample predictions CSV, and Markdown report."""
    out_dir = Path(report_dir)
    out_dir.mkdir(parents=True, exist_ok=True)

    json_path = out_dir / f"{report_prefix}.json"
    summary_csv_path = out_dir / f"{report_prefix}_summary.csv"
    preds_csv_path = out_dir / f"{report_prefix}_predictions.csv"
    md_path = out_dir / f"{report_prefix}.md"

    json_path.write_text(json.dumps(comparison, indent=2) + "\n", encoding="utf-8")
    md_path.write_text(_render_markdown_report(comparison), encoding="utf-8")

    with summary_csv_path.open("w", newline="", encoding="utf-8") as fh:
        writer = csv.writer(fh)
        writer.writerow([
            "model",
            "partition",
            "n_total",
            "n_human",
            "n_ai",
            "roc_auc",
            "tpr_at_1pct_fpr",
            "recall_at_0_5",
            "ood_human_fpr_at_0_5",
            "matched_recall_target",
            "matched_recall_threshold",
            "recall_at_matched_threshold",
            "ood_human_fpr_at_matched_recall",
        ])
        for model_tag in ("baseline", "finetuned"):
            block = comparison[model_tag]
            for part_name in ("overall", "clean", "paraphrased"):
                pm = block.get(part_name)
                if not pm:
                    continue
                writer.writerow([
                    model_tag,
                    part_name,
                    pm["n_total"],
                    pm["n_human"],
                    pm["n_ai"],
                    pm["roc_auc"],
                    pm["tpr_at_1pct_fpr"],
                    pm["recall_at_0_5"],
                    pm["ood_human_fpr_at_0_5"],
                    pm["matched_recall_target"],
                    pm["matched_recall_threshold"],
                    pm["recall_at_matched_threshold"],
                    pm["ood_human_fpr_at_matched_recall"],
                ])

    with preds_csv_path.open("w", newline="", encoding="utf-8") as fh:
        writer = csv.writer(fh)
        writer.writerow([
            "sample_id",
            "label",
            "generator",
            "variant",
            "paraphrased",
            "genre",
            "writer_style",
            "baseline_score",
            "score",
        ])
        for rec, b_sc, f_sc in zip(eval_records, baseline_scores, finetuned_scores):
            writer.writerow([
                rec.get("sample_id") or rec.get("id"),
                int(rec["label"]),
                rec.get("generator", ""),
                rec.get("variant", ""),
                bool(rec.get("paraphrased", False)),
                rec.get("genre", ""),
                rec.get("writer_style", ""),
                round(float(b_sc), 6),
                round(float(f_sc), 6),
            ])

    return {
        "json": json_path,
        "summary_csv": summary_csv_path,
        "predictions_csv": preds_csv_path,
        "markdown": md_path,
    }


def evaluate_before_and_after(
    eval_records: Sequence[Dict[str, Any]],
    *,
    base_model_dir: str | Path,
    adapter_dir: Optional[str | Path] = None,
    baseline_score_fn: Optional[Callable[[Sequence[Dict[str, Any]]], List[float]]] = None,
    finetuned_score_fn: Optional[Callable[[Sequence[Dict[str, Any]]], List[float]]] = None,
    max_len: int = 512,
    batch_size: int = 8,
    baseline_ood_fpr_ref: float = 0.27,
    target_recall: Optional[float] = None,
    require_clean_and_paraphrased: bool = True,
    report_dir: Optional[Path] = None,
    report_prefix: str = "text_lora_task3_eval",
    device: Optional[torch.device] = None,
    extra_metadata: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """Score identical held-out samples with baseline vs. LoRA model and write reports."""
    resolved_dev = device or torch.device("cuda" if torch.cuda.is_available() else "cpu")

    if baseline_score_fn is not None:
        base_scores = baseline_score_fn(eval_records)
    else:
        base_model, tokenizer, dev = load_desklib(
            model_dir=str(base_model_dir), device=resolved_dev, use_finetuned=False
        )
        base_scores = score_records_with_model(
            eval_records, base_model, tokenizer, dev, max_len=max_len, batch_size=batch_size
        )
        del base_model

    if finetuned_score_fn is not None:
        ft_scores = finetuned_score_fn(eval_records)
    else:
        if not adapter_dir:
            raise ValueError("adapter_dir must be provided when finetuned_score_fn is None.")
        ft_model, tokenizer, dev = load_desklib(
            model_dir=str(base_model_dir),
            device=resolved_dev,
            use_finetuned=True,
            lora_dir=str(adapter_dir),
        )
        ft_scores = score_records_with_model(
            eval_records, ft_model, tokenizer, dev, max_len=max_len, batch_size=batch_size
        )
        del ft_model

    meta = {
        "base_model_dir": str(base_model_dir),
        "adapter_dir": str(adapter_dir) if adapter_dir else None,
        "device": str(resolved_dev),
        **(extra_metadata or {}),
    }
    comparison = compare_baseline_vs_finetuned(
        eval_records,
        base_scores,
        ft_scores,
        baseline_ood_fpr_ref=baseline_ood_fpr_ref,
        target_recall=target_recall,
        require_clean_and_paraphrased=require_clean_and_paraphrased,
        metadata=meta,
    )

    if report_dir is not None:
        paths = write_evaluation_artifacts(
            comparison,
            eval_records,
            base_scores,
            ft_scores,
            report_dir=Path(report_dir),
            report_prefix=report_prefix,
        )
        comparison["artifact_paths"] = {k: str(v) for k, v in paths.items()}

    return comparison


def run_evaluation(
    data_file: str,
    model_dir: Optional[str] = None,
    lora_dir: Optional[str] = None,
    use_finetuned: bool = True,
    max_len: int = 512,
    batch_size: int = 8,
) -> Dict[str, Any]:
    """Single-model evaluation entrypoint preserving clean vs. paraphrased breakdown."""
    records = load_text_records(Path(data_file))
    model, tokenizer, device = load_desklib(
        model_dir=model_dir,
        use_finetuned=use_finetuned,
        lora_dir=lora_dir,
    )
    scores = score_records_with_model(
        records, model, tokenizer, device, max_len=max_len, batch_size=batch_size
    )
    res = evaluate_predictions(records, scores, require_clean_and_paraphrased=True)
    print("\n================ EVALUATION SUMMARY ================")
    print(
        f"Overall: ROC-AUC={res['overall']['roc_auc']:.4f} | "
        f"OOD Human FPR@0.5={res['overall']['ood_human_fpr_at_0_5']:.2%} | "
        f"LLM Recall@0.5={res['overall']['recall_at_0_5']:.2%}"
    )
    print(
        f"Clean AI Detection: ROC-AUC={res['clean']['roc_auc']:.4f} | "
        f"Recall@1% FPR={res['clean']['tpr_at_1pct_fpr']:.2%}"
    )
    print(
        f"Paraphrased AI Detection: ROC-AUC={res['paraphrased']['roc_auc']:.4f} | "
        f"Recall@1% FPR={res['paraphrased']['tpr_at_1pct_fpr']:.2%}"
    )
    print("====================================================")
    return res


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Evaluate DeBERTa-v3 / Desklib before and after Task 3 LoRA.")
    parser.add_argument("--data-file", "--data_file", dest="data_file", required=True)
    parser.add_argument("--base-model-dir", "--model_dir", dest="base_model_dir", default="detectors/text-detector/models/desklib-base")
    parser.add_argument("--adapter-dir", "--lora-dir", dest="adapter_dir", default="")
    parser.add_argument("--compare", action="store_true", help="Compare baseline (pre-FT) vs LoRA adapter on the exact same eval file.")
    parser.add_argument("--report-dir", default="eval/reports")
    parser.add_argument("--report-prefix", default="text_lora_task3_eval")
    parser.add_argument("--baseline-ood-fpr-ref", type=float, default=0.27)
    parser.add_argument("--target-recall", type=float, default=None)
    parser.add_argument("--max-len", type=int, default=512)
    parser.add_argument("--batch-size", type=int, default=8)
    args = parser.parse_args(argv)

    if args.compare:
        if not args.adapter_dir:
            parser.error("--compare requires --adapter-dir")
        records = load_text_records(Path(args.data_file))
        res = evaluate_before_and_after(
            records,
            base_model_dir=args.base_model_dir,
            adapter_dir=args.adapter_dir,
            max_len=args.max_len,
            batch_size=args.batch_size,
            baseline_ood_fpr_ref=args.baseline_ood_fpr_ref,
            target_recall=args.target_recall,
            report_dir=Path(args.report_dir),
            report_prefix=args.report_prefix,
        )
        print(json.dumps(res["summary"], indent=2))
        return 0

    run_evaluation(
        data_file=args.data_file,
        model_dir=args.base_model_dir,
        lora_dir=args.adapter_dir or None,
        use_finetuned=bool(args.adapter_dir),
        max_len=args.max_len,
        batch_size=args.batch_size,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
