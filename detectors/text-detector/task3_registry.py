"""
Task 3 Model Registry, cryptographic hashing, Promotion Gate, and rollback helper
for DeBERTa-v3 / Desklib LoRA adapters.
"""
from __future__ import annotations

import json
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Dict, Optional, Tuple

DETECTOR_DIR = Path(__file__).resolve().parent
REPO_ROOT = DETECTOR_DIR.parents[1]
for _p in (str(DETECTOR_DIR), str(REPO_ROOT)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from config import TextDetectorConfig  # noqa: E402
from desklib_model import DESKLIB_HF_REVISION  # noqa: E402
from model_registry.gate import GateResult, PromotionGate  # noqa: E402
from model_registry.registry import ModelRegistry  # noqa: E402
from security.supply_chain.model_integrity import compute_sha256  # noqa: E402


def _to_repo_rel(path: Path, repo_root: Path) -> str:
    try:
        return str(path.resolve().relative_to(repo_root.resolve())).replace("\\", "/")
    except ValueError:
        return str(path).replace("\\", "/")


def collect_task3_hashes(
    *,
    base_model_dir: Path,
    adapter_dir: Path,
    train_manifest: Optional[Path] = None,
    val_manifest: Optional[Path] = None,
    eval_manifest: Optional[Path] = None,
    eval_report_json: Optional[Path] = None,
    repo_root: Path = REPO_ROOT,
) -> Dict[str, Any]:
    """Compute SHA-256 digests and sizes for base weights, LoRA adapter, and manifests."""
    base_weights = Path(base_model_dir) / "model.safetensors"
    if not base_weights.is_file():
        raise FileNotFoundError(f"Base weights safetensors not found: {base_weights}")

    adapter_weights = Path(adapter_dir) / "adapter_model.safetensors"
    adapter_config = Path(adapter_dir) / "adapter_config.json"
    if not adapter_weights.is_file():
        raise FileNotFoundError(f"Trained LoRA adapter weights not found: {adapter_weights}")
    if not adapter_config.is_file():
        raise FileNotFoundError(f"Trained LoRA adapter config not found: {adapter_config}")

    hashes: Dict[str, Any] = {
        "base_weights_path": _to_repo_rel(base_weights, repo_root),
        "base_weights_sha256": compute_sha256(base_weights),
        "base_weights_size_bytes": int(base_weights.stat().st_size),
        "adapter_dir": _to_repo_rel(Path(adapter_dir), repo_root),
        "adapter_weights_path": _to_repo_rel(adapter_weights, repo_root),
        "adapter_weights_sha256": compute_sha256(adapter_weights),
        "adapter_weights_size_bytes": int(adapter_weights.stat().st_size),
        "adapter_config_path": _to_repo_rel(adapter_config, repo_root),
        "adapter_config_sha256": compute_sha256(adapter_config),
        "manifests": {},
    }

    base_cfg = Path(base_model_dir) / "config.json"
    if base_cfg.is_file():
        hashes["base_config_sha256"] = compute_sha256(base_cfg)

    for key, p in (
        ("train_manifest", train_manifest),
        ("val_manifest", val_manifest),
        ("eval_manifest", eval_manifest),
        ("eval_report_json", eval_report_json),
    ):
        if p is not None and Path(p).is_file():
            hashes["manifests"][key] = {
                "path": _to_repo_rel(Path(p), repo_root),
                "sha256": compute_sha256(Path(p)),
                "size_bytes": int(Path(p).stat().st_size),
            }

    return hashes


def build_text_lora_registry_entry(
    *,
    entry_id: str,
    version: str,
    hashes: Dict[str, Any],
    calibrator_path: Path,
    eval_manifest_path: Path,
    manifest_path: Path,
    repo_root: Path = REPO_ROOT,
    hf_repo: str = "desklib/ai-text-detector-v1.01",
    hf_revision: str = DESKLIB_HF_REVISION,
    max_ood_human_fpr: float = 0.27,
    min_auroc: float = 0.80,
    max_auroc_drop: float = 0.05,
    min_accuracy: float = 0.75,
    max_accuracy_drop: float = 0.05,
    measured_metrics: Optional[Dict[str, Any]] = None,
    description: Optional[str] = None,
    use_default_lora_dir_in_load_config: bool = False,
) -> Dict[str, Any]:
    """Construct a schema-valid `detector_text` registry entry with base + adapter hashes."""
    cal_p = Path(calibrator_path)
    if not cal_p.is_file():
        raise FileNotFoundError(f"Calibrator file not found: {cal_p}")
    cal_data = json.loads(cal_p.read_text(encoding="utf-8"))
    cal_meta = cal_data.get("metadata") or {}
    cal_type = str(cal_data.get("calibrator_type") or cal_data.get("name") or "temperature")

    lora_dir_rel = "" if use_default_lora_dir_in_load_config else hashes["adapter_dir"]
    # Match TextDetectorConfig.effective_model_version so Gate 2 /health check agrees
    cfg = TextDetectorConfig(
        use_finetuned=True,
        lora_dir=lora_dir_rel,
        use_fp16=True,
    )
    model_version = cfg.effective_model_version

    cal_block: Dict[str, Any] = {
        "path": _to_repo_rel(cal_p, repo_root),
        "sha256": compute_sha256(cal_p),
        "calibrator_type": cal_type,
        "preferred_method": cal_type,
        "version": str(cal_data.get("calibrator_version") or cal_meta.get("calibrator_version") or "2.0.0"),
        "source": str(cal_meta.get("source") or "heldout_real"),
        "checkpoint_sha256": hashes["base_weights_sha256"],
    }
    sig_cal = repo_root / "detectors" / "text-detector" / "models" / "signal_calibration.json"
    if sig_cal.is_file():
        cal_block["signal_calibration_path"] = _to_repo_rel(sig_cal, repo_root)
        cal_block["signal_calibration_sha256"] = compute_sha256(sig_cal)

    entry: Dict[str, Any] = {
        "entry_id": entry_id,
        "detector_name": "detector_text",
        "modality": "text",
        "version": version,
        "model_version": model_version,
        "status": "staging",
        "description": description or (
            "Task 3 DeBERTa-v3 LoRA adapter trained on OOD human hard negatives "
            "(varied genres, non-native ESL, formal/edited prose) and fresh/paraphrased LLM text."
        ),
        "checkpoint": {
            "path": hashes["base_weights_path"],
            "format": "safetensors",
            "sha256": hashes["base_weights_sha256"],
            "size_bytes": hashes["base_weights_size_bytes"],
            "source_type": "huggingface_hub",
            "hf_repo": hf_repo,
            "hf_revision": hf_revision,
            "adapter_path": hashes["adapter_weights_path"],
            "adapter_sha256": hashes["adapter_weights_sha256"],
            "adapter_config_path": hashes["adapter_config_path"],
            "adapter_config_sha256": hashes["adapter_config_sha256"],
            "load_config": {
                "use_finetuned": True,
                "lora_dir": lora_dir_rel,
            },
        },
        "calibration": cal_block,
        "manifest_path": _to_repo_rel(Path(manifest_path), repo_root),
        "budgets": {
            "max_avg_latency_ms": 500.0,
            "max_p95_latency_ms": 1000.0,
            "max_vram_mb": 4096.0,
            "max_ram_mb": 6144.0,
            "cpu_max_avg_latency_ms": 15000.0,
            "cpu_max_p95_latency_ms": 25000.0,
        },
        "regression_policy": {
            "eval_manifest": _to_repo_rel(Path(eval_manifest_path), repo_root),
            "min_auroc": min_auroc,
            "max_auroc_drop": max_auroc_drop,
            "min_accuracy": min_accuracy,
            "max_accuracy_drop": max_accuracy_drop,
            "max_ood_human_fpr": max_ood_human_fpr,
        },
        "data_provenance": hashes["manifests"],
        "measured_metrics": measured_metrics or {},
        "registered_at": datetime.now(timezone.utc).isoformat(),
    }
    return entry


def register_and_gate_text_lora(
    *,
    registry: ModelRegistry,
    entry: Dict[str, Any],
    update_weights_manifest: bool = False,
    weights_manifest_path: Optional[Path] = None,
    max_samples: int = 16,
    promote_if_passed: bool = True,
    verify_rollback: bool = False,
    contract_checker: Optional[Callable[[Dict[str, Any]], Tuple[bool, str, Dict[str, Any]]]] = None,
    evaluator_fn: Optional[Callable[[Dict[str, Any], Optional[Dict[str, Any]]], Dict[str, Any]]] = None,
    reason: str = "Task 3 DeBERTa-v3 LoRA promotion gate evaluation",
) -> Dict[str, Any]:
    """Register candidate LoRA entry, run PromotionGate, and optionally test rollback."""
    if update_weights_manifest and weights_manifest_path is not None and weights_manifest_path.is_file():
        wm = json.loads(weights_manifest_path.read_text(encoding="utf-8"))
        ckpt = entry["checkpoint"]
        wm.setdefault("artifacts", {})[ckpt["path"]] = {
            "modality": "text",
            "source_type": ckpt.get("source_type", "huggingface_hub"),
            "format": ckpt.get("format", "safetensors"),
            "size_bytes": ckpt["size_bytes"],
            "sha256": ckpt["sha256"],
        }
        if ckpt.get("adapter_path"):
            ap = registry._resolve_repo_path(ckpt["adapter_path"])
            wm["artifacts"][ckpt["adapter_path"]] = {
                "modality": "text",
                "source_type": "local_staged",
                "format": "safetensors",
                "size_bytes": int(ap.stat().st_size),
                "sha256": ckpt["adapter_sha256"],
            }
        weights_manifest_path.write_text(json.dumps(wm, indent=2) + "\n", encoding="utf-8")

    registered = registry.register_entry(entry, verify_files=True, reason=reason)
    gate = PromotionGate(
        registry,
        repo_root=registry.repo_root,
        contract_checker=contract_checker,
        evaluator_fn=evaluator_fn,
    )

    activation: Optional[Dict[str, Any]] = None
    rollback_result: Optional[Dict[str, Any]] = None
    if promote_if_passed:
        gate_result, activation = gate.promote(
            entry["entry_id"], max_samples=max_samples, reason=reason
        )
        if gate_result.passed and activation is not None and verify_rollback:
            rollback_result = registry.rollback(
                detector_name="detector_text",
                reason="Task 3 rollback path verification",
            )
    else:
        gate_result = gate.evaluate(entry["entry_id"], max_samples=max_samples)
        registry.record_gate_decision(entry["entry_id"], gate_result.to_dict(), reason=reason)

    return {
        "registered_entry": registered,
        "gate_result": gate_result.to_dict(),
        "activation": activation,
        "rollback_result": rollback_result,
    }
