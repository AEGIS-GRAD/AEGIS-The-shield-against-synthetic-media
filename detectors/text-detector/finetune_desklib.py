"""
Task 3 LoRA Fine-Tuning Pipeline for Desklib / DeBERTa-v3 Text Detector.

Trains a PEFT LoRA adapter on Week 1 AI Task 7 OOD human hard negatives alongside
fresh & paraphrased LLM text while keeping all base DeBERTa-v3 weights frozen.
Includes deterministic seeding, split leakage validation, mixed-precision CUDA AMP,
validation tracking with early stopping / best-checkpoint selection, before-vs-after
evaluation (clean vs. paraphrased + matched-recall OOD human FPR), SHA-256 hashing,
and Model Registry + Promotion Gate integration.
"""
from __future__ import annotations

import argparse
import json
import os
import random
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

import numpy as np
import torch
import torch.nn as nn
from peft import LoraConfig, get_peft_model
from torch.utils.data import DataLoader, Dataset
from transformers import AutoTokenizer, get_linear_schedule_with_warmup

DETECTOR_DIR = Path(__file__).resolve().parent
REPO_ROOT = DETECTOR_DIR.parents[1]
for _p in (str(DETECTOR_DIR), str(REPO_ROOT)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from desklib_model import DESKLIB_HF_REVISION, DesklibAIDetectionModel, compute_sha256  # noqa: E402
from eval.evaluate import (  # noqa: E402
    compute_partition_metrics,
    evaluate_before_and_after,
    score_records_with_model,
)
from model_registry.registry import ModelRegistry  # noqa: E402
from task3_data import (  # noqa: E402
    DEFAULT_TASK3_CONFIG_PATH,
    Task3Config,
    load_text_records,
    prepare_task3_splits,
)
from task3_registry import (  # noqa: E402
    build_text_lora_registry_entry,
    collect_task3_hashes,
    register_and_gate_text_lora,
)


def set_deterministic_seed(seed: int) -> None:
    """Seed Python, NumPy, and PyTorch RNGs for reproducible training."""
    random.seed(seed)
    np.random.seed(seed)
    torch.manual_seed(seed)
    if torch.cuda.is_available():
        torch.cuda.manual_seed_all(seed)


class TextClassificationDataset(Dataset):
    """Dataset supporting either in-memory canonical records or a JSONL path."""

    def __init__(
        self,
        samples_or_path: Sequence[Dict[str, Any]] | str | Path,
        tokenizer: Any,
        max_length: int = 512,
    ) -> None:
        if isinstance(samples_or_path, (str, Path)):
            self.samples = load_text_records(Path(samples_or_path))
        else:
            self.samples = list(samples_or_path)
        self.tokenizer = tokenizer
        self.max_length = int(max_length)

    def __len__(self) -> int:
        return len(self.samples)

    def __getitem__(self, idx: int) -> Dict[str, torch.Tensor]:
        item = self.samples[idx]
        encoding = self.tokenizer(
            item["text"],
            padding="max_length",
            truncation=True,
            max_length=self.max_length,
            return_tensors="pt",
        )
        return {
            "input_ids": encoding["input_ids"].squeeze(0),
            "attention_mask": encoding["attention_mask"].squeeze(0),
            "label": torch.tensor(float(item["label"]), dtype=torch.float32),
            "sample_weight": torch.tensor(float(item.get("sample_weight", 1.0)), dtype=torch.float32),
        }


def apply_lora_to_desklib(
    base_model: DesklibAIDetectionModel,
    *,
    lora_r: int = 8,
    lora_alpha: int = 16,
    lora_dropout: float = 0.05,
    target_modules: Sequence[str] = ("query_proj", "value_proj"),
    bias: str = "none",
    freeze_classifier_head: bool = True,
) -> Dict[str, int]:
    """Freeze base DeBERTa-v3 weights (and classifier head) and wrap with PEFT LoRA."""
    for param in base_model.parameters():
        param.requires_grad = False

    lora_config = LoraConfig(
        r=int(lora_r),
        lora_alpha=int(lora_alpha),
        target_modules=list(target_modules),
        lora_dropout=float(lora_dropout),
        bias=bias,
    )
    base_model.model = get_peft_model(base_model.model, lora_config)

    if not freeze_classifier_head:
        for param in base_model.classifier.parameters():
            param.requires_grad = True

    trainable_names = [n for n, p in base_model.named_parameters() if p.requires_grad]
    if not trainable_names:
        raise RuntimeError("No trainable parameters remain after LoRA wrapping.")
    if freeze_classifier_head:
        non_lora = [n for n in trainable_names if "lora_" not in n]
        if non_lora:
            raise RuntimeError(f"Expected only LoRA parameters trainable, found: {non_lora[:5]}")

    trainable_params = sum(p.numel() for p in base_model.parameters() if p.requires_grad)
    total_params = sum(p.numel() for p in base_model.parameters())
    return {
        "trainable_params": int(trainable_params),
        "total_params": int(total_params),
    }


def _evaluate_val_epoch(
    model: DesklibAIDetectionModel,
    val_loader: DataLoader,
    val_records: Sequence[Dict[str, Any]],
    device: torch.device,
    *,
    use_amp: bool,
    target_val_recall: Optional[float],
) -> Dict[str, Any]:
    model.eval()
    total_loss = 0.0
    probs: List[float] = []
    criterion = nn.BCEWithLogitsLoss(reduction="none")

    with torch.no_grad():
        for batch in val_loader:
            input_ids = batch["input_ids"].to(device)
            attention_mask = batch["attention_mask"].to(device)
            labels = batch["label"].to(device)
            weights = batch["sample_weight"].to(device)
            with torch.amp.autocast("cuda", enabled=use_amp):
                out = model(input_ids=input_ids, attention_mask=attention_mask)
                logits = out["logits"].view(-1)
                loss_vec = criterion(logits, labels)
                loss = (loss_vec * weights).mean()
            total_loss += float(loss.item()) * labels.size(0)
            probs.extend(torch.sigmoid(logits).float().detach().cpu().tolist())

    avg_loss = total_loss / max(1, len(val_records))
    val_metrics: Dict[str, Any] = {"val_loss": round(avg_loss, 6)}
    if len({int(r["label"]) for r in val_records}) >= 2:
        part = compute_partition_metrics(
            val_records,
            probs,
            target_recall=target_val_recall,
            default_threshold=0.5,
        )
        val_metrics.update(part)
    else:
        preds = [1 if p >= 0.5 else 0 for p in probs]
        acc = sum(int(p == int(r["label"])) for p, r in zip(preds, val_records)) / max(1, len(val_records))
        val_metrics["accuracy_at_0_5"] = round(acc, 4)
    return val_metrics


def _selection_score(val_metrics: Dict[str, Any], metric_name: str) -> Tuple[float, ...]:
    """Return tuple to MINIMIZE when selecting the best checkpoint."""
    val_loss = float(val_metrics.get("val_loss", 1e9))
    auroc = float(val_metrics.get("roc_auc", 0.0))
    fpr_matched = float(val_metrics.get("ood_human_fpr_at_matched_recall", val_metrics.get("ood_human_fpr_at_0_5", 1.0)))
    if metric_name == "ood_fpr_at_matched_recall" and "ood_human_fpr_at_matched_recall" in val_metrics:
        return (fpr_matched, -auroc, val_loss)
    if metric_name == "auroc" and "roc_auc" in val_metrics:
        return (-auroc, fpr_matched, val_loss)
    return (val_loss,)


def run_lora_training(
    cfg: Task3Config,
    train_records: Sequence[Dict[str, Any]],
    val_records: Sequence[Dict[str, Any]],
    *,
    repo_root: Path = REPO_ROOT,
) -> Dict[str, Any]:
    """Train DeBERTa-v3 LoRA adapter with validation tracking and best-checkpoint selection."""
    set_deterministic_seed(int(cfg.seed))

    device = torch.device("cuda" if torch.cuda.is_available() else "cpu")
    use_amp = bool(cfg.fp16 and device.type == "cuda")

    base_model_path = Path(cfg.base_model_dir)
    if not base_model_path.is_absolute():
        base_model_path = repo_root / base_model_path
    output_dir = Path(cfg.output_dir)
    if not output_dir.is_absolute():
        output_dir = repo_root / output_dir
    adapter_dir = output_dir / cfg.lora_subdir

    tokenizer = AutoTokenizer.from_pretrained(str(base_model_path), trust_remote_code=False)
    model = DesklibAIDetectionModel.from_pretrained(
        str(base_model_path), use_safetensors=True, trust_remote_code=False
    )
    param_stats = apply_lora_to_desklib(
        model,
        lora_r=cfg.lora_r,
        lora_alpha=cfg.lora_alpha,
        lora_dropout=cfg.lora_dropout,
        target_modules=cfg.target_modules,
        bias=cfg.bias,
        freeze_classifier_head=cfg.freeze_classifier_head,
    )
    model.to(device)

    train_ds = TextClassificationDataset(train_records, tokenizer, max_length=cfg.max_len)
    val_ds = TextClassificationDataset(val_records, tokenizer, max_length=cfg.max_len)

    gen = torch.Generator()
    gen.manual_seed(int(cfg.seed))
    train_loader = DataLoader(
        train_ds,
        batch_size=max(1, int(cfg.batch_size)),
        shuffle=True,
        generator=gen,
    )
    val_loader = DataLoader(
        val_ds,
        batch_size=max(1, int(cfg.batch_size)),
        shuffle=False,
    )

    # Measure pre-fine-tuning validation recall as the matched-recall baseline for selection
    baseline_val_metrics = _evaluate_val_epoch(
        model, val_loader, val_records, device, use_amp=use_amp, target_val_recall=None
    )
    target_val_recall = baseline_val_metrics.get("recall_at_0_5")

    optimizer = torch.optim.AdamW(
        [p for p in model.parameters() if p.requires_grad],
        lr=float(cfg.lr),
        weight_decay=float(cfg.weight_decay),
    )
    grad_accum = max(1, int(cfg.grad_accum))
    steps_per_epoch = max(1, (len(train_loader) + grad_accum - 1) // grad_accum)
    total_steps = max(1, steps_per_epoch * max(1, int(cfg.epochs)))
    warmup_steps = int(total_steps * float(cfg.warmup_ratio))
    scheduler = get_linear_schedule_with_warmup(
        optimizer, num_warmup_steps=warmup_steps, num_training_steps=total_steps
    )
    scaler = torch.amp.GradScaler("cuda", enabled=use_amp)
    criterion = nn.BCEWithLogitsLoss(reduction="none")

    output_dir.mkdir(parents=True, exist_ok=True)
    adapter_dir.mkdir(parents=True, exist_ok=True)

    best_score: Optional[Tuple[float, ...]] = None
    best_epoch = 0
    best_val_metrics: Dict[str, Any] = {}
    epochs_without_improvement = 0
    history: List[Dict[str, Any]] = []

    for epoch in range(1, max(1, int(cfg.epochs)) + 1):
        model.train()
        total_train_loss = 0.0
        optimizer.zero_grad()

        for step, batch in enumerate(train_loader):
            input_ids = batch["input_ids"].to(device)
            attention_mask = batch["attention_mask"].to(device)
            labels = batch["label"].to(device)
            weights = batch["sample_weight"].to(device)

            with torch.amp.autocast("cuda", enabled=use_amp):
                out = model(input_ids=input_ids, attention_mask=attention_mask)
                logits = out["logits"].view(-1)
                raw_loss = (criterion(logits, labels) * weights).mean()
                loss = raw_loss / grad_accum

            scaler.scale(loss).backward()
            total_train_loss += float(raw_loss.item()) * labels.size(0)

            if (step + 1) % grad_accum == 0 or (step + 1) == len(train_loader):
                scaler.unscale_(optimizer)
                torch.nn.utils.clip_grad_norm_(
                    [p for p in model.parameters() if p.requires_grad],
                    max_norm=float(cfg.max_grad_norm),
                )
                scaler.step(optimizer)
                scaler.update()
                scheduler.step()
                optimizer.zero_grad()

        avg_train_loss = total_train_loss / max(1, len(train_records))
        val_metrics = _evaluate_val_epoch(
            model,
            val_loader,
            val_records,
            device,
            use_amp=use_amp,
            target_val_recall=target_val_recall,
        )
        epoch_record = {"epoch": epoch, "train_loss": round(avg_train_loss, 6), **val_metrics}
        history.append(epoch_record)

        cur_score = _selection_score(val_metrics, cfg.selection_metric)
        if best_score is None or cur_score < best_score:
            best_score = cur_score
            best_epoch = epoch
            best_val_metrics = dict(val_metrics)
            epochs_without_improvement = 0
            model.model.save_pretrained(str(adapter_dir))
            tokenizer.save_pretrained(str(output_dir))
        else:
            epochs_without_improvement += 1

        print(
            f"Epoch {epoch}/{cfg.epochs} - train_loss={avg_train_loss:.4f} | "
            f"val_loss={val_metrics['val_loss']:.4f} | "
            f"val_auroc={val_metrics.get('roc_auc', 'N/A')} | "
            f"val_ood_fpr@matched={val_metrics.get('ood_human_fpr_at_matched_recall', 'N/A')} "
            f"(best_epoch={best_epoch})"
        )

        if int(cfg.early_stopping_patience) > 0 and epochs_without_improvement >= int(cfg.early_stopping_patience):
            print(f"[*] Early stopping triggered at epoch {epoch} (patience={cfg.early_stopping_patience}).")
            break

    adapter_weights = adapter_dir / "adapter_model.safetensors"
    summary = {
        "device": str(device),
        "use_amp": use_amp,
        "seed": int(cfg.seed),
        "parameter_stats": param_stats,
        "lora_config": {
            "r": cfg.lora_r,
            "lora_alpha": cfg.lora_alpha,
            "lora_dropout": cfg.lora_dropout,
            "target_modules": list(cfg.target_modules),
            "bias": cfg.bias,
            "freeze_classifier_head": cfg.freeze_classifier_head,
        },
        "baseline_val_metrics": baseline_val_metrics,
        "best_epoch": best_epoch,
        "best_val_metrics": best_val_metrics,
        "history": history,
        "output_dir": str(output_dir),
        "adapter_dir": str(adapter_dir),
        "adapter_sha256": compute_sha256(str(adapter_weights)) if adapter_weights.is_file() else None,
    }
    (output_dir / "training_summary.json").write_text(
        json.dumps(summary, indent=2) + "\n", encoding="utf-8"
    )
    return summary


def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Task 3: Fine-tune DeBERTa-v3 / Desklib with LoRA on OOD human hard negatives"
    )
    parser.add_argument("--config", type=Path, default=None, help="Optional YAML/JSON Task 3 config file")
    parser.add_argument("--base-model-dir", "--base_model_dir", dest="base_model_dir", type=str, default=None)
    parser.add_argument("--output-dir", "--output_dir", dest="output_dir", type=str, default=None)
    parser.add_argument("--lora-subdir", type=str, default=None)

    # Dataset paths
    parser.add_argument("--data-paths-config", type=str, default=None)
    parser.add_argument("--train-file", "--train_file", dest="train_file", type=str, default=None)
    parser.add_argument("--val-file", "--val_file", dest="val_file", type=str, default=None)
    parser.add_argument("--eval-file", "--eval_file", dest="eval_file", type=str, default=None)
    parser.add_argument("--fresh-llm-file", type=str, default=None)
    parser.add_argument("--paraphrased-eval-file", type=str, default=None)
    parser.add_argument("--val-ratio", type=float, default=None)
    parser.add_argument("--enforce-task7-eval-index", dest="enforce_task7_eval_index", action="store_true", default=None)
    parser.add_argument("--no-enforce-task7-eval-index", dest="enforce_task7_eval_index", action="store_false")

    # LoRA hyperparameters
    parser.add_argument("--lora-r", "--r", dest="lora_r", type=int, default=None)
    parser.add_argument("--lora-alpha", type=int, default=None)
    parser.add_argument("--lora-dropout", type=float, default=None)
    parser.add_argument("--target-modules", nargs="+", default=None, help="Target modules (space or comma separated)")
    parser.add_argument("--bias", type=str, default=None)
    parser.add_argument("--freeze-classifier-head", dest="freeze_classifier_head", action="store_true", default=None)
    parser.add_argument("--train-classifier-head", dest="freeze_classifier_head", action="store_false")

    # Training hyperparameters
    parser.add_argument("--epochs", type=int, default=None)
    parser.add_argument("--batch-size", "--batch_size", dest="batch_size", type=int, default=None)
    parser.add_argument("--grad-accum", "--grad_accum", dest="grad_accum", type=int, default=None)
    parser.add_argument("--lr", type=float, default=None)
    parser.add_argument("--weight-decay", type=float, default=None)
    parser.add_argument("--warmup-ratio", type=float, default=None)
    parser.add_argument("--max-grad-norm", type=float, default=None)
    parser.add_argument("--max-len", "--max_len", dest="max_len", type=int, default=None)
    parser.add_argument("--seed", type=int, default=None)
    parser.add_argument("--fp16", dest="fp16", action="store_true", default=None)
    parser.add_argument("--no-fp16", dest="fp16", action="store_false")
    parser.add_argument("--early-stopping-patience", type=int, default=None)
    parser.add_argument(
        "--selection-metric",
        choices=["ood_fpr_at_matched_recall", "auroc", "val_loss"],
        default=None,
    )
    parser.add_argument("--ood-human-weight", type=float, default=None)
    parser.add_argument("--min-words", type=int, default=None)

    # Evaluation & Registry
    parser.add_argument("--run-eval", action="store_true", help="Run before/after evaluation on held-out eval set")
    parser.add_argument("--report-dir", type=str, default=None)
    parser.add_argument("--report-prefix", type=str, default=None)
    parser.add_argument("--baseline-ood-fpr-ref", type=float, default=None)
    parser.add_argument("--target-recall", type=float, default=None)
    parser.add_argument("--max-eval-samples", type=int, default=None)

    parser.add_argument("--register", action="store_true", help="Register LoRA adapter and hashes in ModelRegistry")
    parser.add_argument("--run-gate", action="store_true", help="Run PromotionGate checks after registration")
    parser.add_argument("--promote", action="store_true", help="Promote candidate if PromotionGate passes")
    parser.add_argument("--verify-rollback", action="store_true", help="Verify rollback path after gate-approved promotion")
    parser.add_argument("--registry-path", type=str, default=None)
    parser.add_argument("--weights-manifest", dest="weights_manifest_path", type=str, default=None)
    parser.add_argument("--manifest-path", type=str, default=None)
    parser.add_argument("--calibrator-path", type=str, default=None)
    parser.add_argument("--entry-id", type=str, default=None)
    parser.add_argument("--version", type=str, default=None)
    parser.add_argument("--max-ood-human-fpr", type=float, default=None)
    parser.add_argument("--update-weights-manifest", action="store_true")
    return parser


def resolve_config_from_args(args: argparse.Namespace) -> Task3Config:
    if args.config is not None:
        cfg = Task3Config.from_file(args.config)
    elif DEFAULT_TASK3_CONFIG_PATH.is_file():
        cfg = Task3Config.from_file(DEFAULT_TASK3_CONFIG_PATH)
    else:
        cfg = Task3Config()

    for field_name in (
        "base_model_dir",
        "output_dir",
        "lora_subdir",
        "data_paths_config",
        "train_file",
        "val_file",
        "eval_file",
        "fresh_llm_file",
        "paraphrased_eval_file",
        "val_ratio",
        "enforce_task7_eval_index",
        "lora_r",
        "lora_alpha",
        "lora_dropout",
        "bias",
        "freeze_classifier_head",
        "epochs",
        "batch_size",
        "grad_accum",
        "lr",
        "weight_decay",
        "warmup_ratio",
        "max_grad_norm",
        "max_len",
        "seed",
        "fp16",
        "early_stopping_patience",
        "selection_metric",
        "ood_human_weight",
        "min_words",
        "report_dir",
        "report_prefix",
        "baseline_ood_fpr_ref",
        "target_recall",
        "max_eval_samples",
        "registry_path",
        "weights_manifest_path",
        "manifest_path",
        "calibrator_path",
        "entry_id",
        "version",
        "max_ood_human_fpr",
    ):
        val = getattr(args, field_name, None)
        if val is not None:
            setattr(cfg, field_name, val)

    if args.target_modules is not None:
        expanded: List[str] = []
        for item in args.target_modules:
            expanded.extend(part.strip() for part in item.split(",") if part.strip())
        if expanded:
            cfg.target_modules = expanded

    return cfg


def _resolve_repo_path(path_val: str | Path, repo_root: Path) -> Path:
    p = Path(path_val)
    return p if p.is_absolute() else (repo_root / p)


def train(argv: Optional[List[str]] = None, *, repo_root: Path = REPO_ROOT) -> Dict[str, Any]:
    parser = build_arg_parser()
    args = parser.parse_args(argv)
    cfg = resolve_config_from_args(args)

    train_records, val_records, eval_records, split_summary = prepare_task3_splits(
        cfg, repo_root=repo_root, require_clean_and_paraphrased_eval=True
    )
    print(f"[*] Validated splits: {json.dumps(split_summary['train'])} | val={json.dumps(split_summary['val'])}")

    train_summary = run_lora_training(cfg, train_records, val_records, repo_root=repo_root)

    result: Dict[str, Any] = {
        "split_summary": split_summary,
        "train_summary": train_summary,
    }

    eval_report_json: Optional[Path] = None
    eval_comparison: Optional[Dict[str, Any]] = None
    if args.run_eval or args.register or args.run_gate or args.promote:
        report_dir = _resolve_repo_path(cfg.report_dir, repo_root)
        base_dir = _resolve_repo_path(cfg.base_model_dir, repo_root)
        eval_comparison = evaluate_before_and_after(
            eval_records,
            base_model_dir=base_dir,
            adapter_dir=train_summary["adapter_dir"],
            max_len=cfg.max_len,
            batch_size=cfg.batch_size,
            baseline_ood_fpr_ref=cfg.baseline_ood_fpr_ref,
            target_recall=cfg.target_recall,
            require_clean_and_paraphrased=True,
            report_dir=report_dir,
            report_prefix=cfg.report_prefix,
            extra_metadata={"split_summary": split_summary, "best_epoch": train_summary["best_epoch"]},
        )
        eval_report_json = Path(eval_comparison["artifact_paths"]["json"])
        result["evaluation"] = eval_comparison

    if args.register or args.run_gate or args.promote:
        reg_path = _resolve_repo_path(cfg.registry_path, repo_root)
        wm_path = _resolve_repo_path(cfg.weights_manifest_path, repo_root)
        man_path = _resolve_repo_path(cfg.manifest_path, repo_root)
        base_dir = _resolve_repo_path(cfg.base_model_dir, repo_root)
        adapter_dir = Path(train_summary["adapter_dir"])
        train_p = Path(split_summary["manifests"]["train_file"])
        val_p = Path(split_summary["manifests"]["val_file"]) if split_summary["manifests"].get("val_file") else None
        eval_p = Path(split_summary["manifests"]["eval_file"])

        hashes = collect_task3_hashes(
            base_model_dir=base_dir,
            adapter_dir=adapter_dir,
            train_manifest=train_p,
            val_manifest=val_p,
            eval_manifest=eval_p,
            eval_report_json=eval_report_json,
            repo_root=repo_root,
        )

        cal_path = _resolve_repo_path(cfg.calibrator_path, repo_root)
        measured = {}
        if eval_comparison is not None:
            measured = {
                "n_samples": eval_comparison["finetuned"]["overall"]["n_total"],
                "auroc": eval_comparison["finetuned"]["overall"]["roc_auc"],
                "accuracy": eval_comparison["finetuned"]["overall"]["accuracy_at_0_5"],
                "recall": eval_comparison["finetuned"]["overall"]["recall_at_0_5"],
                "ood_human_fpr": eval_comparison["finetuned"]["overall"]["ood_human_fpr_at_matched_recall"],
                "ood_human_fpr_before": eval_comparison["summary"]["ood_human_fpr_before_at_0_5"],
                "heldout_llm_recall_before": eval_comparison["summary"]["heldout_llm_recall_before"],
                "heldout_llm_recall_after": eval_comparison["summary"]["heldout_llm_recall_after_at_matched"],
                "clean_metrics": eval_comparison["finetuned"]["clean"],
                "paraphrased_metrics": eval_comparison["finetuned"]["paraphrased"],
            }

        entry = build_text_lora_registry_entry(
            entry_id=cfg.entry_id,
            version=cfg.version,
            hashes=hashes,
            calibrator_path=cal_path,
            eval_manifest_path=eval_p,
            manifest_path=man_path,
            repo_root=repo_root,
            hf_revision=DESKLIB_HF_REVISION,
            max_ood_human_fpr=cfg.max_ood_human_fpr,
            measured_metrics=measured,
        )
        registry = ModelRegistry(
            registry_path=reg_path,
            repo_root=repo_root,
            weights_manifest_path=wm_path,
        )
        reg_res = register_and_gate_text_lora(
            registry=registry,
            entry=entry,
            update_weights_manifest=args.update_weights_manifest,
            weights_manifest_path=wm_path,
            promote_if_passed=bool(args.promote),
            verify_rollback=bool(args.verify_rollback),
        )
        result["registry"] = reg_res

    return result


if __name__ == "__main__":
    train()
