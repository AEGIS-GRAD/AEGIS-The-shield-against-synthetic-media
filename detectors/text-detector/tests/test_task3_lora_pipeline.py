"""Unit and integration tests for Task 3 DeBERTa-v3 LoRA pipeline."""
from __future__ import annotations

import copy
import csv
import hashlib
import json
import shutil
import sys
from pathlib import Path
from typing import Any, Dict, List

import pytest
import torch
from tokenizers import Tokenizer
from tokenizers.models import WordLevel
from tokenizers.pre_tokenizers import Whitespace
from tokenizers.processors import TemplateProcessing
from transformers import DebertaV2Config, PreTrainedTokenizerFast

DETECTOR_DIR = Path(__file__).resolve().parents[1]
REPO_ROOT = DETECTOR_DIR.parents[1]
for _p in (str(DETECTOR_DIR), str(REPO_ROOT)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from desklib_model import DesklibAIDetectionModel, compute_sha256, load_desklib  # noqa: E402
from eval.evaluate import (  # noqa: E402
    compare_baseline_vs_finetuned,
    compute_threshold_at_matched_recall,
    evaluate_before_and_after,
    evaluate_predictions,
    score_records_with_model,
)
from finetune_desklib import (  # noqa: E402
    apply_lora_to_desklib,
    build_arg_parser,
    resolve_config_from_args,
    run_lora_training,
)
from model_registry.gate import PromotionGate  # noqa: E402
from model_registry.registry import ModelRegistry  # noqa: E402
from task3_data import (  # noqa: E402
    SplitValidationError,
    Task3Config,
    prepare_task3_splits,
    validate_task3_splits,
)
from task3_registry import (  # noqa: E402
    build_text_lora_registry_entry,
    collect_task3_hashes,
    register_and_gate_text_lora,
)


def _write_jsonl(path: Path, rows: List[Dict[str, Any]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        "\n".join(json.dumps(r) for r in rows) + "\n",
        encoding="utf-8",
    )


def _build_tiny_deberta_model_dir(tmp_path: Path) -> Path:
    """Create a tiny real DeBERTa-v3 DesklibAIDetectionModel + tokenizer on disk."""
    model_dir = tmp_path / "mini_desklib_base"
    model_dir.mkdir(parents=True, exist_ok=True)

    # Vocabulary includes distinct tokens for OOD human vs LLM vs paraphrased passages
    special = ["[PAD]", "[CLS]", "[SEP]", "[UNK]"]
    words = [
        "academic", "esl", "formal", "edited", "legal", "policy", "archive", "evidence",
        "human", "field", "witness", "notebook", "sensor", "chronicle", "manuscript",
        "whereas", "therefore", "moreover", "furthermore", "crucial", "framework",
        "synthetic", "generated", "paraphrased", "rephrased", "summary", "pipeline",
        "analysis", "evaluation", "comprehensive", "robust", "methodology", "benchmark",
        "document", "sentence", "paragraph", "clause", "statute", "theorem",
        "alpha", "beta", "gamma", "delta", "epsilon", "zeta", "eta", "theta",
        "one", "two", "three", "four", "five", "six", "seven", "eight", "nine", "ten",
    ]
    vocab = {tok: i for i, tok in enumerate(special + words)}

    tok = Tokenizer(WordLevel(vocab=vocab, unk_token="[UNK]"))
    tok.pre_tokenizer = Whitespace()
    tok.post_processor = TemplateProcessing(
        single="[CLS] $A [SEP]",
        special_tokens=[("[CLS]", vocab["[CLS]"]), ("[SEP]", vocab["[SEP]"])],
    )
    fast_tok = PreTrainedTokenizerFast(
        tokenizer_object=tok,
        unk_token="[UNK]",
        pad_token="[PAD]",
        cls_token="[CLS]",
        sep_token="[SEP]",
    )
    fast_tok.save_pretrained(str(model_dir))

    torch.manual_seed(42)
    cfg = DebertaV2Config(
        vocab_size=len(vocab),
        hidden_size=32,
        num_hidden_layers=2,
        num_attention_heads=2,
        intermediate_size=64,
        max_position_embeddings=128,
        type_vocab_size=0,
        pad_token_id=vocab["[PAD]"],
    )
    model = DesklibAIDetectionModel(cfg)
    # Non-constant classifier weights (outside LayerNorm nullspace) with slight positive bias
    # so gradients flow cleanly into LoRA adapters and baseline flags formal OOD prose (>27% FPR)
    with torch.no_grad():
        alt = torch.tensor([[0.6 if j % 2 == 0 else -0.4 for j in range(cfg.hidden_size)]], dtype=torch.float32)
        model.classifier.weight.copy_(alt)
        model.classifier.bias.fill_(0.35)
    model.save_pretrained(str(model_dir), safe_serialization=True)
    return model_dir


def _make_sample_datasets(tmp_path: Path) -> Dict[str, Path]:
    """Create disjoint OOD human + fresh LLM + paraphrased train/val/eval splits."""
    ood_human_templates = [
        ("academic", "formal_prose", "academic archive formal manuscript statute theorem witness evidence field sensor"),
        ("non_native_esl", "non_native_esl", "esl notebook witness chronicle field sensor formal evidence document"),
        ("legal_policy", "edited_prose", "legal policy clause statute edited formal archive document evidence"),
        ("technical", "formal_prose", "formal sensor field evidence notebook archive statute clause document"),
    ]
    llm_clean_templates = [
        ("llama-3-70b", False, "furthermore moreover crucial comprehensive synthetic framework methodology benchmark pipeline"),
        ("mistral-7b", False, "therefore crucial generated comprehensive analysis evaluation summary pipeline methodology"),
    ]
    llm_para_templates = [
        ("llama-3-70b", True, "moreover summary paraphrased rephrased robust comprehensive methodology benchmark analysis"),
        ("mistral-7b", True, "furthermore rephrased paraphrased evaluation robust analysis pipeline summary"),
    ]
    unique_pairs = [
        "alpha one two", "beta three four", "gamma five six", "delta seven eight",
        "epsilon nine ten", "zeta one three", "eta two four", "theta five seven",
        "alpha six eight", "beta nine one", "gamma two seven", "delta three eight",
    ]

    train_rows: List[Dict[str, Any]] = []
    val_rows: List[Dict[str, Any]] = []

    for i in range(12):
        g, st, txt = ood_human_templates[i % len(ood_human_templates)]
        suffix = unique_pairs[i]
        # Shift first two words per sample to keep prefix80 and 5-gram shingles distinct
        row = {
            "id": f"tr_h_{i}",
            "text": f"{suffix} {txt} {unique_pairs[(i + 3) % 12]}",
            "label": 0,
            "genre": g,
            "writer_style": st,
            "hardneg_category": "human_non_native_fp" if st == "non_native_esl" else "human_ood_genre_fp",
            "baseline_score": 0.72,
            "generator": "human",
            "identity": f"tr_auth_{i}",
            "source_id": f"tr_src_h_{i}",
        }
        (val_rows if i < 4 else train_rows).append(row)

    for i in range(12):
        pool = llm_clean_templates if i % 2 == 0 else llm_para_templates
        gen, is_para, txt = pool[i % len(pool)]
        suffix = unique_pairs[(i + 5) % 12]
        row = {
            "id": f"tr_ai_{i}",
            "text": f"{suffix} {txt} {unique_pairs[(i + 7) % 12]}",
            "label": 1,
            "generator": gen,
            "paraphrased": is_para,
            "variant": "paraphrased" if is_para else "clean",
            "identity": f"tr_ai_auth_{i}",
            "source_id": f"tr_src_ai_{i}",
        }
        (val_rows if i < 4 else train_rows).append(row)

    # Held-out evaluation set with completely unseen LLM generators + unseen OOD human texts
    eval_rows: List[Dict[str, Any]] = []
    for i in range(6):
        eval_rows.append({
            "id": f"ev_h_{i}",
            "text": f"{unique_pairs[(i + 1) % 12]} manuscript chronicle witness statute formal esl legal archive {unique_pairs[(i + 8) % 12]}",
            "label": 0,
            "genre": "non_native_esl" if i % 2 == 0 else "legal_policy",
            "writer_style": "non_native_esl" if i % 2 == 0 else "edited_prose",
            "generator": "human",
            "identity": f"ev_auth_{i}",
            "source_id": f"ev_src_h_{i}",
        })
    for i in range(4):
        eval_rows.append({
            "id": f"ev_clean_{i}",
            "text": f"{unique_pairs[(i + 2) % 12]} comprehensive crucial framework methodology generated synthetic benchmark {unique_pairs[(i + 9) % 12]}",
            "label": 1,
            "generator": "heldout-llm-alpha",
            "variant": "clean",
            "paraphrased": False,
            "identity": f"ev_ai_c_{i}",
            "source_id": f"ev_src_c_{i}",
        })
    for i in range(4):
        eval_rows.append({
            "id": f"ev_para_{i}",
            "text": f"{unique_pairs[(i + 4) % 12]} paraphrased rephrased summary robust analysis comprehensive evaluation {unique_pairs[(i + 10) % 12]}",
            "label": 1,
            "generator": "heldout-llm-beta",
            "variant": "paraphrased",
            "paraphrased": True,
            "identity": f"ev_ai_p_{i}",
            "source_id": f"ev_src_p_{i}",
        })

    train_p = tmp_path / "train.jsonl"
    val_p = tmp_path / "val.jsonl"
    eval_p = tmp_path / "eval.jsonl"
    _write_jsonl(train_p, train_rows)
    _write_jsonl(val_p, val_rows)
    _write_jsonl(eval_p, eval_rows)
    return {"train": train_p, "val": val_p, "eval": eval_p}


def test_config_and_cli_overrides(tmp_path):
    cfg_file = tmp_path / "custom_task3.yaml"
    cfg_file.write_text(
        "lora:\n  r: 16\n  lora_alpha: 32\n  target_modules: [query_proj, key_proj]\n"
        "training:\n  epochs: 5\n  seed: 123\n",
        encoding="utf-8",
    )
    parser = build_arg_parser()
    args = parser.parse_args([
        "--config", str(cfg_file),
        "--lora-r", "4",
        "--target-modules", "query_proj,value_proj",
        "--lr", "5e-4",
    ])
    cfg = resolve_config_from_args(args)
    assert cfg.lora_r == 4
    assert cfg.lora_alpha == 32
    assert cfg.target_modules == ["query_proj", "value_proj"]
    assert cfg.epochs == 5
    assert cfg.seed == 123
    assert cfg.lr == pytest.approx(5e-4)


def test_split_validation_guards_and_leakage_isolation(tmp_path):
    splits = _make_sample_datasets(tmp_path)
    cfg = Task3Config(
        train_file=str(splits["train"]),
        val_file=str(splits["val"]),
        eval_file=str(splits["eval"]),
        min_words=5,
        enforce_task7_eval_index=False,
    )
    tr, va, ev, summary = prepare_task3_splits(cfg, repo_root=tmp_path)
    assert summary["passed"] is True
    assert summary["train"]["human"] == 8
    assert summary["heldout_eval"]["ai_clean"] == 4
    assert summary["heldout_eval"]["ai_paraphrased"] == 4
    assert "heldout-llm-alpha" in summary["blocked_generators"]

    # 1. Empty split guard
    with pytest.raises(SplitValidationError, match="empty"):
        validate_task3_splits([], va, ev, min_words=5)

    # 2. Train <-> Eval text leakage guard
    leaked_tr = copy.deepcopy(tr)
    leaked_tr[0]["text"] = ev[0]["text"]
    leaked_tr[0]["sha256"] = ev[0]["sha256"]
    leaked_tr[0]["text_norm_sha256"] = ev[0]["text_norm_sha256"]
    leaked_tr[0]["prefix80_hash"] = ev[0]["prefix80_hash"]
    with pytest.raises(SplitValidationError, match="Leakage validation failed"):
        validate_task3_splits(leaked_tr, va, ev, min_words=5)

    # 3. Held-out LLM generator isolation guard
    gen_leak_tr = copy.deepcopy(tr)
    gen_leak_tr[-1]["generator"] = "heldout-llm-alpha"
    with pytest.raises(SplitValidationError, match="generator_blocked"):
        validate_task3_splits(gen_leak_tr, va, ev, min_words=5)

    # 4. Train <-> Val parent_id overlap guard
    tv_leak_va = copy.deepcopy(va)
    tv_leak_va[0]["parent_id"] = tr[0]["source_id"]
    with pytest.raises(SplitValidationError, match="overlap"):
        validate_task3_splits(tr, tv_leak_va, ev, min_words=5)


def test_lora_wrapping_frozen_base_training_and_reload_parity(tmp_path, monkeypatch):
    model_dir = _build_tiny_deberta_model_dir(tmp_path)
    splits = _make_sample_datasets(tmp_path)
    base_sha = compute_sha256(str(model_dir / "model.safetensors"))
    monkeypatch.setenv("AEGIS_ALLOW_UNVERIFIED_WEIGHTS", "1")

    # Verify LoRA wrapping freezes all base weights & classifier head
    base_model, tokenizer, device = load_desklib(
        str(model_dir),
        device=torch.device("cpu"),
        use_finetuned=False,
        expected_base_sha256=base_sha,
    )
    stats = apply_lora_to_desklib(
        base_model,
        lora_r=4,
        lora_alpha=8,
        lora_dropout=0.0,
        target_modules=("query_proj", "value_proj"),
        freeze_classifier_head=True,
    )
    assert stats["trainable_params"] > 0
    assert stats["trainable_params"] < stats["total_params"]
    for name, p in base_model.named_parameters():
        if "lora_" in name:
            assert p.requires_grad is True
        else:
            assert p.requires_grad is False

    # Forward pass shape check
    enc = tokenizer(["academic formal sensor witness"], padding="max_length", max_length=32, return_tensors="pt")
    out = base_model(input_ids=enc["input_ids"], attention_mask=enc["attention_mask"], labels=torch.tensor([0.0]))
    assert out["logits"].shape == (1, 1)
    assert "loss" in out

    # End-to-end deterministic LoRA training + best-checkpoint selection
    out_dir = tmp_path / "lora_out"
    cfg = Task3Config(
        base_model_dir=str(model_dir),
        output_dir=str(out_dir),
        train_file=str(splits["train"]),
        val_file=str(splits["val"]),
        eval_file=str(splits["eval"]),
        lora_r=4,
        lora_alpha=8,
        lora_dropout=0.0,
        epochs=6,
        batch_size=4,
        grad_accum=1,
        lr=5e-2,
        max_len=32,
        seed=42,
        fp16=False,
        early_stopping_patience=3,
        ood_human_weight=2.0,
        min_words=5,
        enforce_task7_eval_index=False,
    )
    tr, va, ev, _ = prepare_task3_splits(cfg, repo_root=tmp_path)
    train_summary = run_lora_training(cfg, tr, va, repo_root=tmp_path)

    adapter_dir = Path(train_summary["adapter_dir"])
    assert (adapter_dir / "adapter_model.safetensors").is_file()
    assert (adapter_dir / "adapter_config.json").is_file()
    assert (out_dir / "training_summary.json").is_file()
    assert train_summary["best_epoch"] >= 1

    # Reload via load_desklib(lora_dir=...) and verify forward inference succeeds
    reloaded, r_tok, r_dev = load_desklib(
        str(model_dir),
        device=torch.device("cpu"),
        use_finetuned=True,
        lora_dir=str(adapter_dir),
        expected_base_sha256=compute_sha256(str(model_dir / "model.safetensors")),
        expected_lora_sha256=train_summary["adapter_sha256"],
    )
    scores_ft = score_records_with_model(ev, reloaded, r_tok, r_dev, max_len=32, batch_size=4)
    assert len(scores_ft) == len(ev)
    assert all(0.0 <= s <= 1.0 for s in scores_ft)

    # Evaluate before vs after on exact same held-out set
    comp = evaluate_before_and_after(
        ev,
        base_model_dir=model_dir,
        adapter_dir=adapter_dir,
        max_len=32,
        batch_size=4,
        report_dir=tmp_path / "reports",
        report_prefix="task3_smoke",
        device=torch.device("cpu"),
    )
    assert Path(comp["artifact_paths"]["json"]).is_file()
    assert Path(comp["artifact_paths"]["markdown"]).is_file()
    assert Path(comp["artifact_paths"]["summary_csv"]).is_file()
    assert Path(comp["artifact_paths"]["predictions_csv"]).is_file()
    assert comp["baseline"]["clean"] is not None
    assert comp["baseline"]["paraphrased"] is not None
    assert comp["finetuned"]["clean"] is not None
    assert comp["finetuned"]["paraphrased"] is not None


def test_separate_clean_vs_paraphrased_and_matched_recall_metrics(tmp_path):
    records = [
        {"id": "h1", "text": "a b c d e", "label": 0, "genre": "academic", "writer_style": "formal_prose"},
        {"id": "h2", "text": "f g h i j", "label": 0, "genre": "non_native_esl", "writer_style": "non_native_esl"},
        {"id": "h3", "text": "k l m n o", "label": 0, "genre": "legal_policy", "writer_style": "edited_prose"},
        {"id": "h4", "text": "p q r s t", "label": 0, "genre": "news", "writer_style": "standard"},
        {"id": "c1", "text": "u v w x y", "label": 1, "generator": "heldout-llm", "variant": "clean", "paraphrased": False},
        {"id": "c2", "text": "z a b c d", "label": 1, "generator": "heldout-llm", "variant": "clean", "paraphrased": False},
        {"id": "p1", "text": "e f g h i", "label": 1, "generator": "heldout-para", "variant": "paraphrased", "paraphrased": True},
        {"id": "p2", "text": "j k l m n", "label": 1, "generator": "heldout-para", "variant": "paraphrased", "paraphrased": True},
    ]
    # Baseline has 50% human FPR (2/4 >= 0.5) and 75% LLM recall (3/4 >= 0.5)
    baseline_scores = [0.70, 0.65, 0.20, 0.15, 0.90, 0.85, 0.60, 0.30]
    # Fine-tuned reduces human scores while keeping LLM scores >= 0.60 -> 0% OOD FPR at matched 75% recall!
    finetuned_scores = [0.25, 0.20, 0.10, 0.05, 0.92, 0.88, 0.65, 0.35]

    comp = compare_baseline_vs_finetuned(
        records,
        baseline_scores,
        finetuned_scores,
        baseline_ood_fpr_ref=0.27,
    )
    s = comp["summary"]
    assert s["ood_human_fpr_before_at_0_5"] == pytest.approx(0.5)
    assert s["heldout_llm_recall_before"] == pytest.approx(0.75)
    assert s["heldout_llm_recall_after_at_matched"] >= 0.75
    assert s["ood_human_fpr_after_at_matched_recall"] == pytest.approx(0.0)
    assert s["below_27pct_baseline"] is True
    assert comp["finetuned"]["clean"]["roc_auc"] == pytest.approx(1.0)
    assert comp["finetuned"]["paraphrased"]["roc_auc"] == pytest.approx(1.0)

    # Missing paraphrased partition must fail closed (never emit placeholder numbers)
    no_para = [r for r in records if not r.get("paraphrased", False)]
    with pytest.raises(ValueError, match="paraphrased AI"):
        evaluate_predictions(no_para, baseline_scores[:6], require_clean_and_paraphrased=True)

    # Matched recall utility sanity check
    mr = compute_threshold_at_matched_recall([0, 0, 1, 1], [0.1, 0.4, 0.6, 0.9], target_recall=1.0)
    assert mr["recall"] == pytest.approx(1.0)
    assert mr["fpr"] == pytest.approx(0.0)


def test_registry_hashes_gate_pass_fail_and_rollback(tmp_path):
    # Set up isolated workspace reusing real schema, capability manifest, and heldout calibrator
    (tmp_path / "capability_manifests").mkdir(parents=True)
    (tmp_path / "detectors" / "text-detector" / "models" / "desklib-base").mkdir(parents=True)
    (tmp_path / "detectors" / "text-detector" / "models" / "desklib-hardneg" / "lora_adapter").mkdir(parents=True)
    (tmp_path / "eval" / "calibration" / "checkpoints" / "v2").mkdir(parents=True)
    (tmp_path / "eval" / "data" / "text").mkdir(parents=True)
    (tmp_path / "security" / "supply_chain").mkdir(parents=True)
    (tmp_path / "model_registry").mkdir(parents=True)

    shutil.copy2(
        REPO_ROOT / "capability_manifests" / "detector_text.json",
        tmp_path / "capability_manifests" / "detector_text.json",
    )
    cal_src = REPO_ROOT / "eval" / "calibration" / "checkpoints" / "v2" / "detector_text_lora_temperature_v2.0.0.json"
    cal_dst = tmp_path / "eval" / "calibration" / "checkpoints" / "v2" / "detector_text_lora_temperature_v2.0.0.json"
    shutil.copy2(cal_src, cal_dst)
    shutil.copy2(
        REPO_ROOT / "detectors" / "text-detector" / "models" / "signal_calibration.json",
        tmp_path / "detectors" / "text-detector" / "models" / "signal_calibration.json",
    )

    base_weights = tmp_path / "detectors" / "text-detector" / "models" / "desklib-base" / "model.safetensors"
    base_weights.write_bytes(b"task3-test-base-weights")
    (tmp_path / "detectors" / "text-detector" / "models" / "desklib-base" / "config.json").write_text("{}", encoding="utf-8")

    adapter_dir = tmp_path / "detectors" / "text-detector" / "models" / "desklib-hardneg" / "lora_adapter"
    (adapter_dir / "adapter_model.safetensors").write_bytes(b"task3-test-lora-adapter")
    (adapter_dir / "adapter_config.json").write_text('{"r": 8}', encoding="utf-8")

    eval_manifest = tmp_path / "eval" / "data" / "text" / "text_eval_manifest.jsonl"
    _write_jsonl(eval_manifest, [{"id": "e1", "text": "sample " * 50, "label": 0}])
    train_manifest = tmp_path / "train.jsonl"
    _write_jsonl(train_manifest, [{"id": "t1", "text": "train " * 50, "label": 0}])
    eval_rep = tmp_path / "eval_report.json"
    eval_rep.write_text('{"ok": true}\n', encoding="utf-8")

    base_sha = hashlib.sha256(base_weights.read_bytes()).hexdigest()
    cal_sha = compute_sha256(cal_dst)
    wm_path = tmp_path / "security" / "supply_chain" / "weights_sha256.json"
    wm_path.write_text(json.dumps({"schema_version": "1.0", "artifacts": {}}, indent=2), encoding="utf-8")

    # Seed registry with an active baseline entry
    baseline_entry = {
        "entry_id": "detector_text@1.0.0-asis",
        "detector_name": "detector_text",
        "modality": "text",
        "version": "1.0.0-asis",
        "model_version": "desklib-v1.01-fp16",
        "status": "active",
        "checkpoint": {
            "path": "detectors/text-detector/models/desklib-base/model.safetensors",
            "format": "safetensors",
            "sha256": base_sha,
            "size_bytes": base_weights.stat().st_size,
            "source_type": "huggingface_hub",
            "load_config": {"use_finetuned": False, "lora_dir": ""},
        },
        "calibration": {
            "path": "eval/calibration/checkpoints/v2/detector_text_lora_temperature_v2.0.0.json",
            "sha256": cal_sha,
            "calibrator_type": "temperature",
            "preferred_method": "temperature",
            "version": "2.0.0",
            "source": "heldout_real",
        },
        "manifest_path": "capability_manifests/detector_text.json",
        "budgets": {
            "max_avg_latency_ms": 500.0,
            "max_p95_latency_ms": 1000.0,
            "max_vram_mb": 4096.0,
            "max_ram_mb": 6144.0,
            "cpu_max_avg_latency_ms": 15000.0,
            "cpu_max_p95_latency_ms": 25000.0,
        },
        "regression_policy": {
            "eval_manifest": "eval/data/text/text_eval_manifest.jsonl",
            "min_auroc": 0.80,
            "max_auroc_drop": 0.05,
            "min_accuracy": 0.75,
            "max_accuracy_drop": 0.05,
        },
        "measured_metrics": {"auroc": 0.93, "accuracy": 0.85, "ood_human_fpr": 0.27},
        "registered_at": "2026-12-15T00:00:00+00:00",
    }
    reg_path = tmp_path / "model_registry" / "registry.json"
    reg_path.write_text(
        json.dumps(
            {
                "schema_version": "1.0",
                "updated_at": "2026-12-15T00:00:00+00:00",
                "active": {"detector_text": "detector_text@1.0.0-asis"},
                "entries": {"detector_text@1.0.0-asis": baseline_entry},
                "promotion_history": [],
            },
            indent=2,
        ),
        encoding="utf-8",
    )
    registry = ModelRegistry(registry_path=reg_path, repo_root=tmp_path, weights_manifest_path=wm_path)

    hashes = collect_task3_hashes(
        base_model_dir=base_weights.parent,
        adapter_dir=adapter_dir,
        train_manifest=train_manifest,
        eval_manifest=eval_manifest,
        eval_report_json=eval_rep,
        repo_root=tmp_path,
    )
    assert hashes["base_weights_sha256"] == base_sha
    assert len(hashes["adapter_weights_sha256"]) == 64
    assert "train_manifest" in hashes["manifests"]
    assert "eval_report_json" in hashes["manifests"]

    # 1. Fail-closed Gate 3 check when OOD human FPR > 27%
    bad_fpr_entry = build_text_lora_registry_entry(
        entry_id="detector_text@1.2.0-high-fpr",
        version="1.2.0-high-fpr",
        hashes=hashes,
        calibrator_path=cal_dst,
        eval_manifest_path=eval_manifest,
        manifest_path=tmp_path / "capability_manifests" / "detector_text.json",
        repo_root=tmp_path,
        max_ood_human_fpr=0.27,
    )
    res_fail = register_and_gate_text_lora(
        registry=registry,
        entry=bad_fpr_entry,
        promote_if_passed=True,
        contract_checker=lambda _e: (True, "ok", {}),
        evaluator_fn=lambda _e, _b: {
            "n_samples": 16,
            "auroc": 0.94,
            "accuracy": 0.86,
            "ood_human_fpr": 0.31,  # Exceeds 0.27 ceiling!
            "calibrated_ece": 0.05,
            "avg_latency_ms": 120.0,
            "p95_latency_ms": 200.0,
            "peak_ram_mb": 1000.0,
            "peak_vram_mb": None,
            "device": "cpu",
        },
    )
    assert res_fail["gate_result"]["passed"] is False
    assert res_fail["activation"] is None
    assert registry.get_active_entry("detector_text")["entry_id"] == "detector_text@1.0.0-asis"

    # 2. Gate PASS + Promotion + Rollback verification when OOD human FPR is well below 27%
    good_entry = build_text_lora_registry_entry(
        entry_id="detector_text@1.2.0-lora-hardneg",
        version="1.2.0-lora-hardneg",
        hashes=hashes,
        calibrator_path=cal_dst,
        eval_manifest_path=eval_manifest,
        manifest_path=tmp_path / "capability_manifests" / "detector_text.json",
        repo_root=tmp_path,
        max_ood_human_fpr=0.27,
    )
    res_ok = register_and_gate_text_lora(
        registry=registry,
        entry=good_entry,
        update_weights_manifest=True,
        weights_manifest_path=wm_path,
        promote_if_passed=True,
        verify_rollback=True,
        contract_checker=lambda _e: (True, "ok", {}),
        evaluator_fn=lambda _e, _b: {
            "n_samples": 16,
            "auroc": 0.96,
            "accuracy": 0.92,
            "ood_human_fpr": 0.08,
            "paraphrased_recall": 0.94,
            "calibrated_ece": 0.04,
            "avg_latency_ms": 135.0,
            "p95_latency_ms": 210.0,
            "peak_ram_mb": 1050.0,
            "peak_vram_mb": None,
            "device": "cpu",
        },
    )
    assert res_ok["gate_result"]["passed"] is True
    assert res_ok["activation"] is not None
    assert res_ok["rollback_result"] is not None
    assert res_ok["rollback_result"]["restored_to"] == "detector_text@1.0.0-asis"
    assert registry.verify_all()["all_verified"] is True


def test_tampered_lora_adapter_fails_gate_integrity(tmp_path):
    """Verify Gate 1 fails closed when LoRA adapter weights are tampered after registration."""
    (tmp_path / "capability_manifests").mkdir(parents=True)
    (tmp_path / "detectors" / "text-detector" / "models" / "desklib-base").mkdir(parents=True)
    (tmp_path / "detectors" / "text-detector" / "models" / "desklib-hardneg" / "lora_adapter").mkdir(parents=True)
    (tmp_path / "eval" / "calibration" / "checkpoints" / "v2").mkdir(parents=True)
    (tmp_path / "eval" / "data" / "text").mkdir(parents=True)
    (tmp_path / "security" / "supply_chain").mkdir(parents=True)
    (tmp_path / "model_registry").mkdir(parents=True)

    shutil.copy2(
        REPO_ROOT / "capability_manifests" / "detector_text.json",
        tmp_path / "capability_manifests" / "detector_text.json",
    )
    cal_dst = tmp_path / "eval" / "calibration" / "checkpoints" / "v2" / "detector_text_lora_temperature_v2.0.0.json"
    shutil.copy2(
        REPO_ROOT / "eval" / "calibration" / "checkpoints" / "v2" / "detector_text_lora_temperature_v2.0.0.json",
        cal_dst,
    )
    base_weights = tmp_path / "detectors" / "text-detector" / "models" / "desklib-base" / "model.safetensors"
    base_weights.write_bytes(b"base-weights-bytes")
    adapter_dir = tmp_path / "detectors" / "text-detector" / "models" / "desklib-hardneg" / "lora_adapter"
    adapter_file = adapter_dir / "adapter_model.safetensors"
    adapter_file.write_bytes(b"legit-adapter-bytes")
    (adapter_dir / "adapter_config.json").write_text('{"r": 8}', encoding="utf-8")

    eval_manifest = tmp_path / "eval" / "data" / "text" / "text_eval_manifest.jsonl"
    _write_jsonl(eval_manifest, [{"id": "e1", "text": "sample " * 50, "label": 0}])
    wm_path = tmp_path / "security" / "supply_chain" / "weights_sha256.json"
    wm_path.write_text(json.dumps({"schema_version": "1.0", "artifacts": {}}), encoding="utf-8")
    reg_path = tmp_path / "model_registry" / "registry.json"
    reg_path.write_text(
        json.dumps({
            "schema_version": "1.0",
            "updated_at": "2026-12-15T00:00:00+00:00",
            "active": {},
            "entries": {},
            "promotion_history": [],
        }),
        encoding="utf-8",
    )
    registry = ModelRegistry(registry_path=reg_path, repo_root=tmp_path, weights_manifest_path=wm_path)
    hashes = collect_task3_hashes(base_model_dir=base_weights.parent, adapter_dir=adapter_dir, repo_root=tmp_path)
    entry = build_text_lora_registry_entry(
        entry_id="detector_text@1.2.0-tamper-test",
        version="1.2.0-tamper-test",
        hashes=hashes,
        calibrator_path=cal_dst,
        eval_manifest_path=eval_manifest,
        manifest_path=tmp_path / "capability_manifests" / "detector_text.json",
        repo_root=tmp_path,
    )
    registry.register_entry(entry, verify_files=True)

    # Corrupt adapter on disk after registration
    adapter_file.write_bytes(b"corrupted-adapter-bytes")
    gate = PromotionGate(registry, repo_root=tmp_path)
    res, act = gate.promote("detector_text@1.2.0-tamper-test")
    assert res.passed is False
    assert act is None
    assert res.checks[0].name == "integrity_and_calibration"
    assert res.checks[0].passed is False


def test_fresh_llm_paraphrased_pairing_and_real_cli_end_to_end(tmp_path, monkeypatch):
    """End-to-end unmocked CLI test: Task 7 splits + fresh/paraphrased pairing + LoRA train + before/after eval + real PromotionGate + rollback."""
    monkeypatch.setenv("AEGIS_ALLOW_UNVERIFIED_WEIGHTS", "1")
    from finetune_desklib import train as cli_train

    # Build full isolated workspace
    (tmp_path / "capability_manifests").mkdir(parents=True)
    (tmp_path / "detectors" / "text-detector" / "models" / "desklib-base").mkdir(parents=True)
    (tmp_path / "detectors" / "text-detector" / "models" / "desklib-hardneg").mkdir(parents=True)
    (tmp_path / "eval" / "calibration" / "checkpoints" / "v2").mkdir(parents=True)
    (tmp_path / "eval" / "data" / "hardneg" / "text").mkdir(parents=True)
    (tmp_path / "eval" / "data" / "text").mkdir(parents=True)
    (tmp_path / "eval" / "reports").mkdir(parents=True)
    (tmp_path / "security" / "supply_chain").mkdir(parents=True)
    (tmp_path / "model_registry").mkdir(parents=True)

    shutil.copy2(
        REPO_ROOT / "capability_manifests" / "detector_text.json",
        tmp_path / "capability_manifests" / "detector_text.json",
    )
    cal_dst = tmp_path / "eval" / "calibration" / "checkpoints" / "v2" / "detector_text_lora_temperature_v2.0.0.json"
    shutil.copy2(
        REPO_ROOT / "eval" / "calibration" / "checkpoints" / "v2" / "detector_text_lora_temperature_v2.0.0.json",
        cal_dst,
    )
    shutil.copy2(
        REPO_ROOT / "detectors" / "text-detector" / "models" / "signal_calibration.json",
        tmp_path / "detectors" / "text-detector" / "models" / "signal_calibration.json",
    )

    # Create tiny real DeBERTa-v3 model in tmp_path/detectors/text-detector/models/desklib-base
    mini_dir = _build_tiny_deberta_model_dir(tmp_path)
    base_dir = tmp_path / "detectors" / "text-detector" / "models" / "desklib-base"
    for f in mini_dir.iterdir():
        shutil.copy2(f, base_dir / f.name)
    base_sha = compute_sha256(str(base_dir / "model.safetensors"))

    # Create >=45-word OOD human train/val + paired fresh LLM & paraphrased file + heldout eval (>=45 words for Gate 3)
    human_vocab = [
        "academic", "formal", "witness", "manuscript", "statute", "archive",
        "legal", "policy", "esl", "field", "sensor", "notebook", "evidence",
        "chronicle", "theorem", "document", "paragraph", "clause", "alpha", "beta",
    ]
    ai_clean_vocab = [
        "furthermore", "moreover", "crucial", "comprehensive", "synthetic",
        "framework", "methodology", "benchmark", "pipeline", "evaluation",
        "therefore", "generated", "analysis", "summary", "gamma", "delta",
    ]
    ai_para_vocab = [
        "paraphrased", "rephrased", "summary", "robust", "analysis",
        "comprehensive", "methodology", "evaluation", "pipeline", "crucial",
        "moreover", "furthermore", "therefore", "framework", "epsilon", "zeta",
    ]
    salt_words = ["one", "two", "three", "four", "five", "six", "seven", "eight", "nine", "ten"]

    def _distinct_passage(sample_idx: int, pool: List[str], n_words: int = 48) -> str:
        import random as _rnd

        rng = _rnd.Random(sample_idx * 9973 + 17)
        combined = pool + salt_words
        out: List[str] = []
        for pos in range(n_words):
            if pos % 5 == 0:
                out.append(rng.choice(salt_words))
            else:
                out.append(rng.choice(combined))
        return " ".join(out)

    train_rows = [
        {
            "id": f"ood_h_{i}",
            "text": _distinct_passage(i + 1, human_vocab),
            "label": 0,
            "genre": "non_native_esl" if i % 2 == 0 else "legal_policy",
            "writer_style": "non_native_esl" if i % 2 == 0 else "formal_prose",
            "hardneg_category": "human_non_native_fp" if i % 2 == 0 else "human_ood_genre_fp",
            "baseline_score": 0.75,
            "generator": "human",
            "identity": f"ood_auth_{i}",
            "source_id": f"ood_src_{i}",
        }
        for i in range(6)
    ]
    train_rows.extend([
        {
            "id": f"base_ai_{i}",
            "text": _distinct_passage(i + 20, ai_clean_vocab),
            "label": 1,
            "generator": "llama-3-8b",
            "variant": "clean",
            "paraphrased": False,
            "identity": f"base_ai_auth_{i}",
            "source_id": f"base_ai_src_{i}",
        }
        for i in range(2)
    ])
    val_rows = [
        {
            "id": f"val_h_{i}",
            "text": _distinct_passage(i + 40, human_vocab),
            "label": 0,
            "genre": "academic",
            "writer_style": "edited_prose",
            "hardneg_category": "human_ood_genre_fp",
            "baseline_score": 0.70,
            "generator": "human",
            "identity": f"val_auth_{i}",
            "source_id": f"val_src_{i}",
        }
        for i in range(2)
    ] + [
        {
            "id": f"val_ai_{i}",
            "text": _distinct_passage(i + 60, ai_para_vocab),
            "label": 1,
            "generator": "llama-3-8b",
            "variant": "paraphrased",
            "paraphrased": True,
            "identity": f"val_ai_auth_{i}",
            "source_id": f"val_ai_src_{i}",
        }
        for i in range(2)
    ]

    # Fresh LLM file with paired clean + paraphrased variants linked by parent_id
    fresh_rows: List[Dict[str, Any]] = []
    for i in range(4):
        parent_sid = f"fresh_llm_{i}"
        fresh_rows.append({
            "id": parent_sid,
            "text": _distinct_passage(i + 80, ai_clean_vocab),
            "label": 1,
            "generator": "fresh-open-llm",
            "variant": "clean",
            "paraphrased": False,
            "identity": f"fresh_auth_{i}",
            "source_id": parent_sid,
        })
        fresh_rows.append({
            "id": f"{parent_sid}_para",
            "text": _distinct_passage(i + 100, ai_para_vocab),
            "label": 1,
            "generator": "fresh-open-llm",
            "variant": "paraphrased",
            "paraphrased": True,
            "identity": f"fresh_auth_{i}",
            "source_id": parent_sid,
            "parent_id": parent_sid,
        })

    # Held-out evaluation set (16 samples, >=48 words each, unseen LLM generators + OOD human)
    eval_rows: List[Dict[str, Any]] = []
    for i in range(8):
        eval_rows.append({
            "id": f"ev_h_{i}",
            "text": _distinct_passage(i + 120, human_vocab),
            "label": 0,
            "genre": "non_native_esl" if i % 2 == 0 else "academic",
            "writer_style": "non_native_esl" if i % 2 == 0 else "formal_prose",
            "generator": "human",
            "identity": f"ev_h_auth_{i}",
            "source_id": f"ev_h_src_{i}",
        })
    for i in range(4):
        eval_rows.append({
            "id": f"ev_c_{i}",
            "text": _distinct_passage(i + 140, ai_clean_vocab),
            "label": 1,
            "generator": "heldout-eval-llm-1",
            "variant": "clean",
            "paraphrased": False,
            "identity": f"ev_c_auth_{i}",
            "source_id": f"ev_c_src_{i}",
        })
    for i in range(4):
        eval_rows.append({
            "id": f"ev_p_{i}",
            "text": _distinct_passage(i + 160, ai_para_vocab),
            "label": 1,
            "generator": "heldout-eval-llm-2",
            "variant": "paraphrased",
            "paraphrased": True,
            "identity": f"ev_p_auth_{i}",
            "source_id": f"ev_p_src_{i}",
        })

    tr_p = tmp_path / "eval" / "data" / "hardneg" / "text" / "train.jsonl"
    va_p = tmp_path / "eval" / "data" / "hardneg" / "text" / "val.jsonl"
    fr_p = tmp_path / "eval" / "data" / "hardneg" / "text" / "fresh_llm.jsonl"
    ev_p = tmp_path / "eval" / "data" / "text" / "text_eval_manifest.jsonl"
    _write_jsonl(tr_p, train_rows)
    _write_jsonl(va_p, val_rows)
    _write_jsonl(fr_p, fresh_rows)
    _write_jsonl(ev_p, eval_rows)

    # Seed isolated registry.json with active baseline
    wm_path = tmp_path / "security" / "supply_chain" / "weights_sha256.json"
    wm_path.write_text(json.dumps({"schema_version": "1.0", "artifacts": {}}, indent=2), encoding="utf-8")
    cal_sha = compute_sha256(str(cal_dst))
    reg_path = tmp_path / "model_registry" / "registry.json"
    reg_path.write_text(
        json.dumps({
            "schema_version": "1.0",
            "updated_at": "2026-12-15T00:00:00+00:00",
            "active": {"detector_text": "detector_text@1.0.0-asis"},
            "entries": {
                "detector_text@1.0.0-asis": {
                    "entry_id": "detector_text@1.0.0-asis",
                    "detector_name": "detector_text",
                    "modality": "text",
                    "version": "1.0.0-asis",
                    "model_version": "desklib-v1.01-fp16",
                    "status": "active",
                    "checkpoint": {
                        "path": "detectors/text-detector/models/desklib-base/model.safetensors",
                        "format": "safetensors",
                        "sha256": base_sha,
                        "size_bytes": (base_dir / "model.safetensors").stat().st_size,
                        "source_type": "huggingface_hub",
                        "load_config": {"use_finetuned": False, "lora_dir": ""},
                    },
                    "calibration": {
                        "path": "eval/calibration/checkpoints/v2/detector_text_lora_temperature_v2.0.0.json",
                        "sha256": cal_sha,
                        "calibrator_type": "temperature",
                        "preferred_method": "temperature",
                        "version": "2.0.0",
                        "source": "heldout_real",
                    },
                    "manifest_path": "capability_manifests/detector_text.json",
                    "budgets": {
                        "max_avg_latency_ms": 500.0,
                        "max_p95_latency_ms": 1000.0,
                        "max_vram_mb": 4096.0,
                        "max_ram_mb": 6144.0,
                        "cpu_max_avg_latency_ms": 15000.0,
                        "cpu_max_p95_latency_ms": 25000.0,
                    },
                    "regression_policy": {
                        "eval_manifest": "eval/data/text/text_eval_manifest.jsonl",
                        "min_auroc": 0.50,
                        "max_auroc_drop": 0.20,
                        "min_accuracy": 0.40,
                        "max_accuracy_drop": 0.25,
                    },
                    "measured_metrics": {"auroc": 0.80, "accuracy": 0.60, "ood_human_fpr": 0.30},
                    "registered_at": "2026-12-15T00:00:00+00:00",
                }
            },
            "promotion_history": [],
        }, indent=2),
        encoding="utf-8",
    )

    out_dir = tmp_path / "detectors" / "text-detector" / "models" / "desklib-hardneg"
    result = cli_train(
        [
            "--base-model-dir", "detectors/text-detector/models/desklib-base",
            "--output-dir", str(out_dir),
            "--train-file", str(tr_p),
            "--val-file", str(va_p),
            "--fresh-llm-file", str(fr_p),
            "--eval-file", str(ev_p),
            "--no-enforce-task7-eval-index",
            "--lora-r", "4",
            "--lora-alpha", "8",
            "--lora-dropout", "0.0",
            "--target-modules", "query_proj,value_proj",
            "--epochs", "8",
            "--batch-size", "4",
            "--grad-accum", "1",
            "--lr", "5e-2",
            "--max-len", "64",
            "--seed", "42",
            "--no-fp16",
            "--early-stopping-patience", "4",
            "--ood-human-weight", "2.5",
            "--min-words", "40",
            "--run-eval",
            "--report-dir", "eval/reports",
            "--report-prefix", "e2e_task3",
            "--register",
            "--run-gate",
            "--promote",
            "--verify-rollback",
            "--update-weights-manifest",
            "--entry-id", "detector_text@1.2.0-lora-hardneg",
            "--version", "1.2.0-lora-hardneg",
            "--max-ood-human-fpr", "0.27",
        ],
        repo_root=tmp_path,
    )

    # Verify adapter config records DebertaV2Model for DesklibRunner compatibility
    ad_cfg = json.loads((out_dir / "lora_adapter" / "adapter_config.json").read_text(encoding="utf-8"))
    assert ad_cfg["auto_mapping"]["base_model_class"] == "DebertaV2Model"

    # Verify before/after evaluation reduced OOD human FPR below 27% at matched recall
    ev_summary = result["evaluation"]["summary"]
    assert ev_summary["ood_human_fpr_before_at_0_5"] >= 0.27
    assert ev_summary["ood_human_fpr_after_at_matched_recall"] < 0.27
    assert ev_summary["below_27pct_baseline"] is True
    assert ev_summary["heldout_llm_recall_after_at_matched"] >= ev_summary["heldout_llm_recall_before"]

    # Verify real PromotionGate passed (all 5 checks, live /health, /detect, DesklibRunner) and rollback succeeded
    reg_out = result["registry"]
    assert reg_out["gate_result"]["passed"] is True, reg_out["gate_result"]
    assert reg_out["activation"]["to_entry_id"] == "detector_text@1.2.0-lora-hardneg"
    assert reg_out["rollback_result"]["restored_to"] == "detector_text@1.0.0-asis"

    # Verify manifest and weights_sha256.json consistency after rollback
    reloaded_reg = ModelRegistry(registry_path=reg_path, repo_root=tmp_path, weights_manifest_path=wm_path)
    assert reloaded_reg.verify_all()["all_verified"] is True
    assert reloaded_reg.get_entry("detector_text@1.2.0-lora-hardneg")["data_provenance"]["eval_report_json"]["sha256"]

