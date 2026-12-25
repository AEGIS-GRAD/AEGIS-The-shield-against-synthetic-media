"""Tests for Task #5: Versioned Model Registry & Automatic Promotion Gate."""

from __future__ import annotations

import copy
import hashlib
import importlib.util
import json
import shutil
import time
from pathlib import Path
from typing import Any, Dict, Optional

import jsonschema
import pytest

from capability_manifests.Schema import DETECTOR_MANIFEST_SCHEMA
from model_registry.gate import PromotionGate
from model_registry.registry import (
    ModelRegistry,
    PromotionBlockedError,
    RegistryError,
    RegistryFrozenError,
    RegistryValidationError,
)
from model_registry.schema import validate_registry_data
from security.supply_chain.model_integrity import load_weights_manifest

REPO_ROOT = Path(__file__).resolve().parents[2]


def _text_contract_checker_if_needed():
    """Returns None when transformers is installed (runs live contract test), else a schema stub."""
    if importlib.util.find_spec("transformers") is not None:
        return None
    return lambda _e: (True, "Text contract stubbed (transformers absent)", {"contract_mode": "stub"})


def _video_contract_checker_if_needed():
    """Returns None when torch is installed (runs live FastAPI video contract test), else a schema stub."""
    if importlib.util.find_spec("torch") is not None:
        return None
    return lambda _e: (True, "Video contract stubbed (torch absent)", {"contract_mode": "stub"})


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest().lower()


def _build_isolated_workspace(tmp_path: Path) -> tuple[Path, ModelRegistry]:
    """Creates a self-contained temp workspace with synthetic weights, calibrations, and manifests."""
    (tmp_path / "capability_manifests").mkdir(parents=True)
    (tmp_path / "detectors" / "aasist").mkdir(parents=True)
    (tmp_path / "detectors" / "text-detector" / "models" / "desklib-base").mkdir(parents=True)
    (tmp_path / "detectors" / "text-detector" / "models" / "desklib-finetuned" / "lora_adapter").mkdir(parents=True)
    (tmp_path / "detectors" / "image" / "weights").mkdir(parents=True)
    (tmp_path / "eval" / "calibration").mkdir(parents=True)
    (tmp_path / "eval" / "data" / "text").mkdir(parents=True)
    (tmp_path / "security" / "supply_chain").mkdir(parents=True)
    (tmp_path / "model_registry").mkdir(parents=True)

    # Copy real manifests and calibrations (including v2/)
    for man_name in ("detector_text.json", "image.json", "aasist.json", "video-classifier.json"):
        shutil.copy2(
            REPO_ROOT / "capability_manifests" / man_name,
            tmp_path / "capability_manifests" / man_name,
        )
    shutil.copytree(
        REPO_ROOT / "eval" / "calibration" / "checkpoints",
        tmp_path / "eval" / "calibration" / "checkpoints",
        dirs_exist_ok=True,
    )
    shutil.copy2(
        REPO_ROOT / "detectors" / "text-detector" / "models" / "signal_calibration.json",
        tmp_path / "detectors" / "text-detector" / "models" / "signal_calibration.json",
    )
    text_manifest_src = REPO_ROOT / "eval" / "data" / "text" / "text_eval_manifest.jsonl"
    text_manifest_dst = tmp_path / "eval" / "data" / "text" / "text_eval_manifest.jsonl"
    if text_manifest_src.is_file():
        shutil.copy2(text_manifest_src, text_manifest_dst)
    else:
        human_prose = (
            "Independent forensic examination of multimedia evidence requires reproducible chains of custody, "
            "deterministic hash verification, and careful manual inspection of sensor noise residuals across "
            "multiple video frames and audio segments before any expert testimony is prepared for court review."
        )
        ai_prose = (
            "The systematic integration of multimodal artificial intelligence pipelines substantially improves "
            "automated synthesis detection performance across diverse operational domains while maintaining "
            "consistent calibration accuracy, predictable inference latency, and auditable provenance guarantees "
            "for enterprise security operations centers."
        )
        fallback_lines = []
        for idx in range(4):
            fallback_lines.append(json.dumps({"id": f"h-{idx}", "label": 0, "paraphrased": False, "word_count": 48, "text": f"Case {idx}: {human_prose}"}))
        for idx in range(4):
            fallback_lines.append(json.dumps({"id": f"a-{idx}", "label": 1, "paraphrased": (idx % 2 == 1), "word_count": 48, "text": f"Sample {idx}: {ai_prose}"}))
        text_manifest_dst.write_text("\n".join(fallback_lines) + "\n", encoding="utf-8")

    # Create deterministic synthetic weight files for fast, isolated gate testing
    base_bytes = b"synthetic-desklib-base-weights-v1"
    lora_bytes = b"synthetic-desklib-lora-adapter-v1.1"
    commfor_bytes = b"synthetic-commfor-vit-weights-v1"
    commfor_ft_bytes = b"synthetic-commfor-vit-hardneg-weights-v1.1"
    aasist_bytes = b"synthetic-aasist-weights-v1"

    (tmp_path / "detectors" / "text-detector" / "models" / "desklib-base" / "model.safetensors").write_bytes(base_bytes)
    (tmp_path / "detectors" / "text-detector" / "models" / "desklib-finetuned" / "lora_adapter" / "adapter_model.safetensors").write_bytes(lora_bytes)
    (tmp_path / "detectors" / "image" / "weights" / "model.safetensors").write_bytes(commfor_bytes)
    (tmp_path / "detectors" / "image" / "weights" / "commfor_vit_s_hardneg_v1.1.safetensors").write_bytes(commfor_ft_bytes)
    (tmp_path / "detectors" / "aasist" / "AASIST.pth").write_bytes(aasist_bytes)

    weights_manifest = {
        "schema_version": "1.0",
        "artifacts": {
            "detectors/text-detector/models/desklib-base/model.safetensors": {
                "sha256": _sha256_bytes(base_bytes)
            },
            "detectors/text-detector/models/desklib-finetuned/lora_adapter/adapter_model.safetensors": {
                "sha256": _sha256_bytes(lora_bytes)
            },
            "detectors/image/weights/model.safetensors": {
                "sha256": _sha256_bytes(commfor_bytes)
            },
            "detectors/image/weights/commfor_vit_s_hardneg_v1.1.safetensors": {
                "sha256": _sha256_bytes(commfor_ft_bytes)
            },
            "detectors/aasist/AASIST.pth": {
                "sha256": _sha256_bytes(aasist_bytes)
            },
        },
    }
    (tmp_path / "security" / "supply_chain" / "weights_sha256.json").write_text(
        json.dumps(weights_manifest, indent=2), encoding="utf-8"
    )

    reg_data = json.loads((REPO_ROOT / "model_registry" / "registry.json").read_text(encoding="utf-8"))
    # Isolated workspace tests exercise unfrozen mutations unless a freeze test locks it explicitly
    reg_data.pop("freeze", None)
    reg_data["entries"]["image@1.0.0-commfor"]["checkpoint"]["sha256"] = _sha256_bytes(commfor_bytes)
    reg_data["entries"]["image@1.0.0-commfor"]["checkpoint"]["size_bytes"] = len(commfor_bytes)
    if "image@1.1.0-hardneg-finetuned" in reg_data["entries"]:
        reg_data["entries"]["image@1.1.0-hardneg-finetuned"]["checkpoint"]["sha256"] = _sha256_bytes(commfor_ft_bytes)
        reg_data["entries"]["image@1.1.0-hardneg-finetuned"]["checkpoint"]["size_bytes"] = len(commfor_ft_bytes)
    reg_data["entries"]["aasist@1.0.0-asvspoof19"]["checkpoint"]["sha256"] = _sha256_bytes(aasist_bytes)
    reg_data["entries"]["aasist@1.0.0-asvspoof19"]["checkpoint"]["size_bytes"] = len(aasist_bytes)

    for eid in ("detector_text@1.0.0-asis", "detector_text@1.1.0-lora-finetuned"):
        reg_data["entries"][eid]["checkpoint"]["sha256"] = _sha256_bytes(base_bytes)
        reg_data["entries"][eid]["checkpoint"]["size_bytes"] = len(base_bytes)
        reg_data["entries"][eid]["regression_policy"]["eval_manifest"] = "eval/data/text/text_eval_manifest.jsonl"
    reg_data["entries"]["detector_text@1.1.0-lora-finetuned"]["checkpoint"]["adapter_sha256"] = _sha256_bytes(lora_bytes)

    reg_path = tmp_path / "model_registry" / "registry.json"
    reg_path.write_text(json.dumps(reg_data, indent=2), encoding="utf-8")

    return tmp_path, ModelRegistry(registry_path=reg_path, repo_root=tmp_path)


def test_seeded_registry_schema_and_weights_manifest_consistency():
    registry = ModelRegistry()
    validate_registry_data(registry.data)

    entries = {e["entry_id"]: e for e in registry.list_entries()}
    assert "image@1.0.0-commfor" in entries
    assert "image@1.1.0-hardneg-finetuned" in entries
    assert "detector_text@1.0.0-asis" in entries
    assert "detector_text@1.1.0-lora-finetuned" in entries
    assert "aasist@1.0.0-asvspoof19" in entries
    assert registry.data["active"]["image"] == "image@1.1.0-hardneg-finetuned"
    assert registry.data["active"]["detector_text"] == "detector_text@1.0.0-asis"
    assert registry.data["active"]["aasist"] == "aasist@1.0.0-asvspoof19"

    for det_name, eid in registry.data["active"].items():
        cal = entries[eid]["calibration"]
        assert str(cal.get("version", "")).startswith("2."), (det_name, cal)
        assert cal.get("source") == "heldout_real", (det_name, cal)

    cals = {c["calibrator_id"]: c for c in registry.list_calibrators()}
    assert {
        "aasist@cal-2.0.0",
        "video-classifier@cal-2.0.0",
        "video-classifier@cal-2.1.0",
        "image@cal-2.0.0",
        "image@cal-2.1.0",
        "detector_text@cal-2.0.0",
    }.issubset(cals)
    assert registry.is_frozen is True
    assert registry.freeze_state is not None and registry.freeze_state["freeze_tag"] == "m4-w4-model-freeze-v1.1"

    weights = load_weights_manifest()
    assert entries["image@1.0.0-commfor"]["checkpoint"]["sha256"] == weights["detectors/image/weights/model.safetensors"]["sha256"]
    assert entries["image@1.1.0-hardneg-finetuned"]["checkpoint"]["sha256"] == weights["detectors/image/weights/commfor_vit_s_hardneg_v1.1.safetensors"]["sha256"]
    assert entries["detector_text@1.0.0-asis"]["checkpoint"]["sha256"] == weights["detectors/text-detector/models/desklib-base/model.safetensors"]["sha256"]
    assert entries["detector_text@1.1.0-lora-finetuned"]["checkpoint"]["adapter_sha256"] == weights["detectors/text-detector/models/desklib-finetuned/lora_adapter/adapter_model.safetensors"]["sha256"]
    assert entries["aasist@1.0.0-asvspoof19"]["checkpoint"]["sha256"] == weights["detectors/aasist/AASIST.pth"]["sha256"]

    verification = registry.verify_all(require_local_hf=False)
    assert verification["all_verified"] is True, verification


def test_register_new_model_and_reject_duplicates_or_bad_schema(tmp_path: Path):
    root, registry = _build_isolated_workspace(tmp_path)
    new_ckpt = root / "detectors" / "text-detector" / "models" / "desklib-finetuned" / "lora_adapter" / "v2.safetensors"
    new_bytes = b"new-lora-v2-checkpoint"
    new_ckpt.write_bytes(new_bytes)

    base_entry = registry.get_entry("detector_text@1.1.0-lora-finetuned")
    v2_entry = copy.deepcopy(base_entry)
    v2_entry["entry_id"] = "detector_text@1.2.0-lora-v2"
    v2_entry["version"] = "1.2.0-lora-v2"
    v2_entry["model_version"] = "desklib-v1.01-lora-v2-fp16"
    v2_entry["status"] = "staging"
    v2_entry["checkpoint"]["adapter_path"] = "detectors/text-detector/models/desklib-finetuned/lora_adapter/v2.safetensors"
    v2_entry["checkpoint"]["adapter_sha256"] = _sha256_bytes(new_bytes)

    saved = registry.register_entry(v2_entry, verify_files=True)
    assert saved["entry_id"] == "detector_text@1.2.0-lora-v2"

    with pytest.raises(RegistryError, match="already exists"):
        registry.register_entry(v2_entry, verify_files=False)

    bad_entry = copy.deepcopy(v2_entry)
    bad_entry["entry_id"] = "detector_text@bad"
    bad_entry["budgets"]["max_vram_mb"] = 99999  # exceeds 8192 schema ceiling
    with pytest.raises(RegistryValidationError):
        registry.register_entry(bad_entry, verify_files=False)


def test_gate_blocks_on_tampered_hash_and_corrupt_calibration(tmp_path: Path):
    root, registry = _build_isolated_workspace(tmp_path)
    gate = PromotionGate(registry)

    # 1. Corrupt adapter weights -> Gate 1 fails
    adapter_file = root / "detectors" / "text-detector" / "models" / "desklib-finetuned" / "lora_adapter" / "adapter_model.safetensors"
    adapter_file.write_bytes(b"tampered-adapter-bytes")

    res, act = gate.promote("detector_text@1.1.0-lora-finetuned")
    assert res.passed is False
    assert act is None
    assert res.checks[0].name == "integrity_and_calibration"
    assert res.checks[0].passed is False
    assert registry.get_active_entry("detector_text")["entry_id"] == "detector_text@1.0.0-asis"  # type: ignore[index]

    # 2. Restore adapter, corrupt calibration JSON -> Gate 1 fails
    adapter_file.write_bytes(b"synthetic-desklib-lora-adapter-v1.1")
    cal_rel = registry.get_entry("detector_text@1.1.0-lora-finetuned")["calibration"]["path"]
    cal_file = root / cal_rel
    cal_file.write_text("{not-valid-json", encoding="utf-8")

    res2, act2 = gate.promote("detector_text@1.1.0-lora-finetuned")
    assert res2.passed is False
    assert act2 is None
    assert res2.checks[0].passed is False


def test_gate_blocks_synthetic_placeholder_calibrator(tmp_path: Path):
    root, registry = _build_isolated_workspace(tmp_path)
    placeholder = {
        "calibrator_type": "temperature",
        "name": "temperature",
        "temperature": 0.25,
        "input_is_probability": True,
        "metadata": {"num_samples": 100, "source": "synthetic_placeholder"},
    }
    placeholder_rel = "eval/calibration/checkpoints/fake_placeholder_cal.json"
    placeholder_bytes = json.dumps(placeholder, indent=2).encode("utf-8")
    (root / placeholder_rel).write_bytes(placeholder_bytes)

    cand = copy.deepcopy(registry.get_entry("detector_text@1.1.0-lora-finetuned"))
    cand["entry_id"] = "detector_text@1.2.0-placeholder-cal"
    cand["version"] = "1.2.0-placeholder-cal"
    cand["status"] = "staging"
    cand["calibration"] = {
        "path": placeholder_rel,
        "sha256": _sha256_bytes(placeholder_bytes),
        "calibrator_type": "temperature",
        "preferred_method": "temperature",
        "version": "0.1.0",
        "source": "synthetic_placeholder",
    }
    registry.register_entry(cand, verify_files=True)

    gate = PromotionGate(registry, contract_checker=_text_contract_checker_if_needed())
    res, act = gate.promote("detector_text@1.2.0-placeholder-cal")
    assert res.passed is False and act is None
    assert res.checks[0].name == "integrity_and_calibration"
    assert res.checks[0].passed is False
    assert "synthetic placeholder" in res.checks[0].summary.lower()


def test_gate_blocks_on_contract_regression_and_budget_failures(tmp_path: Path):
    root, registry = _build_isolated_workspace(tmp_path)

    # 1. Contract test failure
    gate_bad_contract = PromotionGate(
        registry,
        contract_checker=lambda _e: (False, "Simulated API contract schema mismatch", {}),
        evaluator_fn=lambda _e, _b: {
            "n_samples": 16,
            "auroc": 0.96,
            "accuracy": 0.90,
            "avg_latency_ms": 120.0,
            "p95_latency_ms": 200.0,
            "peak_ram_mb": 1200.0,
            "peak_vram_mb": 1800.0,
            "device": "cuda",
        },
    )
    res_c, act_c = gate_bad_contract.promote("detector_text@1.1.0-lora-finetuned")
    assert res_c.passed is False and act_c is None
    assert any(c.name == "schema_and_contract_tests" and not c.passed for c in res_c.checks)

    # 2. Regression drop exceeding max_auroc_drop / max_accuracy_drop
    gate_regression = PromotionGate(
        registry,
        contract_checker=_text_contract_checker_if_needed(),
        evaluator_fn=lambda _e, _b: {
            "n_samples": 16,
            "auroc": 0.81,  # baseline is 0.931 -> drop 0.121 > 0.05
            "accuracy": 0.78,
            "calibrated_ece": 0.09,
            "avg_latency_ms": 120.0,
            "p95_latency_ms": 200.0,
            "peak_ram_mb": 1200.0,
            "peak_vram_mb": 1800.0,
            "device": "cuda",
        },
    )
    res_r, act_r = gate_regression.promote("detector_text@1.1.0-lora-finetuned")
    assert res_r.passed is False and act_r is None
    assert any(c.name == "staged_eval_regression" and not c.passed for c in res_r.checks)

    # 3. Latency & VRAM budget exceeded
    gate_budget = PromotionGate(
        registry,
        contract_checker=_text_contract_checker_if_needed(),
        evaluator_fn=lambda _e, _b: {
            "n_samples": 16,
            "auroc": 0.97,
            "accuracy": 0.94,
            "calibrated_ece": 0.05,
            "avg_latency_ms": 850.0,  # > 500 ms limit on cuda
            "p95_latency_ms": 1400.0,  # > 1000 ms limit
            "peak_ram_mb": 1500.0,
            "peak_vram_mb": 5200.0,  # > 4096 MB limit
            "device": "cuda",
        },
    )
    res_b, act_b = gate_budget.promote("detector_text@1.1.0-lora-finetuned")
    assert res_b.passed is False and act_b is None
    assert any(c.name == "latency_and_memory_budget" and not c.passed for c in res_b.checks)

    # Direct activate_entry with failing gate must raise PromotionBlockedError
    with pytest.raises(PromotionBlockedError):
        registry.activate_entry("detector_text@1.1.0-lora-finetuned", res_b.to_dict(), {})

    # Active entry & manifest untouched throughout all rejections
    assert registry.get_active_entry("detector_text")["entry_id"] == "detector_text@1.0.0-asis"  # type: ignore[index]


def test_promote_updates_manifest_atomically_and_rollback_preserves_reliability(tmp_path: Path):
    root, registry = _build_isolated_workspace(tmp_path)
    manifest_path = root / "capability_manifests" / "detector_text.json"
    orig_manifest = json.loads(manifest_path.read_text(encoding="utf-8"))

    gate = PromotionGate(
        registry,
        contract_checker=_text_contract_checker_if_needed(),
        evaluator_fn=lambda _e, _b: {
            "n_samples": 16,
            "auroc": 0.975,
            "accuracy": 0.9375,
            "f1": 0.9412,
            "tpr_at_1pct_fpr": 0.875,
            "calibrated_ece": 0.0412,
            "avg_latency_ms": 210.4,
            "p95_latency_ms": 480.2,
            "peak_ram_mb": 1920.5,
            "peak_vram_mb": 1950.0,
            "device": "cuda",
            "eval_manifest": "eval/data/text/text_eval_manifest.jsonl",
        },
    )
    res, activation = gate.promote(
        "detector_text@1.1.0-lora-finetuned",
        reason="Promote LoRA checkpoint after passing all 5 gates",
    )
    assert res.passed is True
    assert activation is not None
    assert activation["to_entry_id"] == "detector_text@1.1.0-lora-finetuned"
    assert registry.get_active_entry("detector_text")["entry_id"] == "detector_text@1.1.0-lora-finetuned"  # type: ignore[index]
    assert registry.get_entry("detector_text@1.0.0-asis")["status"] == "archived"

    promoted_manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    jsonschema.validate(instance=promoted_manifest, schema=DETECTOR_MANIFEST_SCHEMA)
    assert promoted_manifest["version"] == "desklib-v1.01-lora-finetuned-fp16"
    assert promoted_manifest["registry_entry_id"] == "detector_text@1.1.0-lora-finetuned"
    assert promoted_manifest["performance"]["avg_latency_ms"] == 210.4
    assert promoted_manifest["model_metadata"]["license"] == "MIT"
    assert promoted_manifest["model_metadata"]["backbone"] == "microsoft/deberta-v3-large"

    # Simulate reliability feedback loop writing observed_reliability while LoRA was active
    promoted_manifest["observed_reliability"] = {
        "updated_at": "2026-11-24T18:00:00+00:00",
        "window_size": 50,
        "revision": 3,
        "overall": {
            "sample_count": 12,
            "rolling_reliability": 0.89,
            "status": "reliable",
        },
    }
    manifest_path.write_text(json.dumps(promoted_manifest, indent=2), encoding="utf-8")

    # Rollback to as-is Desklib
    rb = registry.rollback("detector_text", reason="Verify clean rollback")
    assert rb["rolled_back_from"] == "detector_text@1.1.0-lora-finetuned"
    assert rb["restored_to"] == "detector_text@1.0.0-asis"
    assert registry.get_active_entry("detector_text")["entry_id"] == "detector_text@1.0.0-asis"  # type: ignore[index]
    assert registry.get_entry("detector_text@1.1.0-lora-finetuned")["status"] == "rolled_back"

    restored_manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    jsonschema.validate(instance=restored_manifest, schema=DETECTOR_MANIFEST_SCHEMA)
    assert restored_manifest["version"] == orig_manifest["version"]
    assert restored_manifest["performance"] == orig_manifest["performance"]
    assert restored_manifest.get("registry_entry_id") == orig_manifest.get("registry_entry_id")
    # Live feedback data preserved across rollback!
    assert restored_manifest["observed_reliability"]["revision"] == 3

    actions = [ev["action"] for ev in registry.data["promotion_history"]]
    assert actions[-2:] == ["promote", "rollback"]


def _build_isolated_video_workspace(tmp_path: Path) -> tuple[Path, ModelRegistry]:
    """Creates an isolated workspace for video-classifier gate testing."""
    for sub in (
        "capability_manifests",
        "detectors/video-classifier/models/ffpp_legacy_baseline",
        "detectors/video-classifier/tests/fixtures",
        "eval/calibration/checkpoints",
        "eval/manifests",
        "model_registry",
        "security/supply_chain",
        "shared/json-api-contracts-schema",
        "web/public/sample_videos",
    ):
        (tmp_path / sub).mkdir(parents=True, exist_ok=True)

    manifest_rel = "capability_manifests/video-classifier.json"
    cal_rel = "eval/calibration/checkpoints/v2/video_classifier_temperature_v2.0.0.json"
    eval_rel = "eval/manifests/video_gate_subset.jsonl"

    (tmp_path / cal_rel).parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(REPO_ROOT / manifest_rel, tmp_path / manifest_rel)
    isolated_manifest = json.loads((tmp_path / manifest_rel).read_text(encoding="utf-8"))
    isolated_manifest["version"] = "efficientnet-b0-ffpp-v1.0"
    isolated_manifest.pop("registry_entry_id", None)
    isolated_manifest.pop("model_metadata", None)
    (tmp_path / manifest_rel).write_text(
        json.dumps(isolated_manifest, indent=2) + "\n", encoding="utf-8"
    )
    shutil.copy2(REPO_ROOT / cal_rel, tmp_path / cal_rel)
    shutil.copy2(REPO_ROOT / eval_rel, tmp_path / eval_rel)
    for schema_file in (REPO_ROOT / "shared" / "json-api-contracts-schema").glob("*.json"):
        shutil.copy2(schema_file, tmp_path / "shared" / "json-api-contracts-schema" / schema_file.name)

    short_fixture = REPO_ROOT / "detectors" / "video-classifier" / "tests" / "fixtures" / "short_sample.mp4"
    if short_fixture.is_file():
        shutil.copy2(short_fixture, tmp_path / "detectors" / "video-classifier" / "tests" / "fixtures" / "short_sample.mp4")

    for line in (REPO_ROOT / eval_rel).read_text(encoding="utf-8").splitlines():
        if line.strip():
            rec = json.loads(line)
            rel = rec["path"]
            (tmp_path / rel).parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(REPO_ROOT / rel, tmp_path / rel)

    base_rel = "detectors/video-classifier/models/ffpp_legacy_baseline/efficientnet_b0_ffpp_finetuned.pth"
    cand_rel = "detectors/video-classifier/models/efficientnet_b0_df40_finetuned.pth"
    base_bytes = b"synthetic-video-ffpp-legacy-v1"
    cand_bytes = b"synthetic-video-df40-finetuned-v2"
    (tmp_path / base_rel).write_bytes(base_bytes)
    (tmp_path / cand_rel).write_bytes(cand_bytes)

    cal_sha = _sha256_bytes((tmp_path / cal_rel).read_bytes())
    (tmp_path / "security" / "supply_chain" / "weights_sha256.json").write_text(
        json.dumps(
            {
                "schema_version": "1.0",
                "artifacts": {
                    base_rel: {"sha256": _sha256_bytes(base_bytes)},
                    cand_rel: {"sha256": _sha256_bytes(cand_bytes)},
                },
            },
            indent=2,
        ),
        encoding="utf-8",
    )

    reg_data: Dict[str, Any] = {
        "schema_version": "1.0",
        "updated_at": "2026-12-09T00:00:00+00:00",
        "active": {"video-classifier": "video-classifier@1.0.0-ffpp-legacy"},
        "entries": {
            "video-classifier@1.0.0-ffpp-legacy": {
                "entry_id": "video-classifier@1.0.0-ffpp-legacy",
                "detector_name": "video-classifier",
                "modality": "video",
                "version": "1.0.0-ffpp-legacy",
                "model_version": "efficientnet-b0-ffpp-legacy",
                "status": "active",
                "description": "Legacy FF++ baseline EfficientNet-B0",
                "checkpoint": {
                    "path": base_rel,
                    "format": "pytorch_weights_only",
                    "sha256": _sha256_bytes(base_bytes),
                    "size_bytes": len(base_bytes),
                    "source_type": "tracked_git",
                    "load_config": {"sample_n": 15, "max_frames_per_clip": 8},
                },
                "calibration": {
                    "path": cal_rel,
                    "sha256": cal_sha,
                    "calibrator_type": "temperature",
                    "preferred_method": "temperature",
                },
                "manifest_path": manifest_rel,
                "budgets": {
                    "max_avg_latency_ms": 2500.0,
                    "max_p95_latency_ms": 5000.0,
                    "max_vram_mb": 4096.0,
                    "max_ram_mb": 4096.0,
                    "cpu_max_avg_latency_ms": 10000.0,
                    "cpu_max_p95_latency_ms": 15000.0,
                },
                "regression_policy": {
                    "eval_manifest": eval_rel,
                    "min_auroc": 0.85,
                    "max_auroc_drop": 0.05,
                    "min_accuracy": 0.50,
                    "max_accuracy_drop": 0.05,
                },
                "measured_metrics": {
                    "n_samples": 2,
                    "auroc": 0.95,
                    "accuracy": 0.88,
                    "avg_latency_ms": 3500.0,
                    "p95_latency_ms": 4200.0,
                    "peak_ram_mb": 1100.0,
                    "device": "cpu",
                },
                "registered_at": "2026-12-09T00:00:00+00:00",
            },
            "video-classifier@2.0.0-df40-finetuned": {
                "entry_id": "video-classifier@2.0.0-df40-finetuned",
                "detector_name": "video-classifier",
                "modality": "video",
                "version": "2.0.0-df40-finetuned",
                "model_version": "efficientnet-b0-df40-v1.0",
                "status": "staging",
                "description": "DF40 fine-tuned EfficientNet-B0",
                "checkpoint": {
                    "path": cand_rel,
                    "format": "pytorch_weights_only",
                    "sha256": _sha256_bytes(cand_bytes),
                    "size_bytes": len(cand_bytes),
                    "source_type": "tracked_git",
                    "load_config": {"sample_n": 15, "max_frames_per_clip": 8},
                },
                "calibration": {
                    "path": cal_rel,
                    "sha256": cal_sha,
                    "calibrator_type": "temperature",
                    "preferred_method": "temperature",
                },
                "manifest_path": manifest_rel,
                "budgets": {
                    "max_avg_latency_ms": 2500.0,
                    "max_p95_latency_ms": 5000.0,
                    "max_vram_mb": 4096.0,
                    "max_ram_mb": 4096.0,
                    "cpu_max_avg_latency_ms": 10000.0,
                    "cpu_max_p95_latency_ms": 15000.0,
                },
                "regression_policy": {
                    "eval_manifest": eval_rel,
                    "min_auroc": 0.85,
                    "max_auroc_drop": 0.05,
                    "min_accuracy": 0.50,
                    "max_accuracy_drop": 0.05,
                },
                "measured_metrics": {},
                "registered_at": "2026-12-09T00:00:00+00:00",
            },
        },
        "promotion_history": [],
    }
    reg_path = tmp_path / "model_registry" / "registry.json"
    reg_path.write_text(json.dumps(reg_data, indent=2), encoding="utf-8")
    return tmp_path, ModelRegistry(registry_path=reg_path, repo_root=tmp_path)


def test_gate_fails_closed_when_evaluator_missing(tmp_path: Path):
    _, registry = _build_isolated_workspace(tmp_path)
    # Register a candidate for a detector that has no live evaluator registered in PromotionGate
    unregistered_entry = copy.deepcopy(registry.get_entry("image@1.0.0-commfor"))
    unregistered_entry["entry_id"] = "rppg@1.0.0-unwired"
    unregistered_entry["detector_name"] = "rppg"
    unregistered_entry["status"] = "staging"
    registry.register_entry(unregistered_entry, verify_files=True)

    gate = PromotionGate(registry)
    res, act = gate.promote("rppg@1.0.0-unwired")
    assert res.passed is False
    assert act is None
    assert any(
        c.name == "staged_eval_regression" and not c.passed and "MissingEvaluatorError" in c.summary
        for c in res.checks
    )
    last_ev = registry.data["promotion_history"][-1]
    assert last_ev["action"] == "gate"
    assert last_ev["gate_passed"] is False
    assert registry.get_active_entry("image")["entry_id"] == "image@1.1.0-hardneg-finetuned"  # type: ignore[index]


def test_video_gate_fails_closed_on_missing_data(tmp_path: Path):
    root, registry = _build_isolated_video_workspace(tmp_path)
    gate = PromotionGate(registry, contract_checker=_video_contract_checker_if_needed())

    # 1. Missing manifest file
    missing_entry = copy.deepcopy(registry.get_entry("video-classifier@2.0.0-df40-finetuned"))
    missing_entry["entry_id"] = "video-classifier@2.0.1-missing-manifest"
    missing_entry["version"] = "2.0.1-missing-manifest"
    missing_entry["regression_policy"]["eval_manifest"] = "eval/manifests/does_not_exist.jsonl"
    registry.register_entry(missing_entry, verify_files=True)
    res1, act1 = gate.promote("video-classifier@2.0.1-missing-manifest")
    assert res1.passed is False and act1 is None
    assert "MissingEvalDataError" in res1.checks[-1].summary

    # 2. Missing video clip on disk
    clip_path = root / "web" / "public" / "sample_videos" / "deepfake_feed.mp4"
    clip_bytes = clip_path.read_bytes()
    clip_path.unlink()
    res2, act2 = gate.promote("video-classifier@2.0.0-df40-finetuned")
    assert res2.passed is False and act2 is None
    assert "MissingEvalDataError" in res2.checks[-1].summary

    # 3. Tampered video clip SHA-256 mismatch
    clip_path.write_bytes(b"corrupted-video-bytes")
    res3, act3 = gate.promote("video-classifier@2.0.0-df40-finetuned")
    assert res3.passed is False and act3 is None
    assert "MissingEvalDataError" in res3.checks[-1].summary

    # 4. Single-class manifest (lacks fake clips)
    clip_path.write_bytes(clip_bytes)
    manifest_p = root / "eval" / "manifests" / "video_gate_subset.jsonl"
    first_line = manifest_p.read_text(encoding="utf-8").splitlines()[0]
    manifest_p.write_text(first_line + "\n", encoding="utf-8")
    res4, act4 = gate.promote("video-classifier@2.0.0-df40-finetuned")
    assert res4.passed is False and act4 is None
    assert "MissingEvalDataError" in res4.checks[-1].summary

    assert registry.data["promotion_history"][-1]["action"] == "gate"
    assert registry.data["promotion_history"][-1]["gate_passed"] is False
    assert registry.get_active_entry("video-classifier")["entry_id"] == "video-classifier@1.0.0-ffpp-legacy"  # type: ignore[index]


def test_video_gate_fails_closed_on_timeout(tmp_path: Path):
    _, registry = _build_isolated_video_workspace(tmp_path)

    def _slow_eval(_e, _b):
        time.sleep(1.2)
        return {"n_samples": 2, "auroc": 0.99}

    gate = PromotionGate(
        registry,
        contract_checker=lambda _e: (True, "OK", {}),
        evaluator_fn=_slow_eval,
        eval_timeout_s=0.1,
    )
    t0 = time.perf_counter()
    res, act = gate.promote("video-classifier@2.0.0-df40-finetuned")
    dt = time.perf_counter() - t0

    assert dt < 0.8
    assert res.passed is False and act is None
    assert any(
        c.name == "staged_eval_regression" and not c.passed and "GateTimeoutError" in c.summary
        for c in res.checks
    )
    assert registry.data["promotion_history"][-1]["action"] == "gate"
    assert registry.data["promotion_history"][-1]["gate_passed"] is False
    assert registry.get_active_entry("video-classifier")["entry_id"] == "video-classifier@1.0.0-ffpp-legacy"  # type: ignore[index]


def test_video_gate_fails_closed_on_regression(tmp_path: Path):
    _, registry = _build_isolated_video_workspace(tmp_path)
    gate = PromotionGate(
        registry,
        contract_checker=lambda _e: (True, "OK", {}),
        evaluator_fn=lambda _e, _b: {
            "n_samples": 2,
            "auroc": 0.70,
            "accuracy": 0.40,
            "calibrated_ece": 0.25,
            "avg_latency_ms": 1200.0,
            "p95_latency_ms": 1800.0,
            "peak_ram_mb": 900.0,
            "peak_vram_mb": None,
            "device": "cpu",
        },
    )

    res, act = gate.promote("video-classifier@2.0.0-df40-finetuned")
    assert res.passed is False and act is None
    assert any(c.name == "staged_eval_regression" and not c.passed for c in res.checks)
    assert registry.data["promotion_history"][-1]["action"] == "gate"
    assert registry.data["promotion_history"][-1]["gate_passed"] is False
    assert registry.get_active_entry("video-classifier")["entry_id"] == "video-classifier@1.0.0-ffpp-legacy"  # type: ignore[index]


def test_video_gate_fails_closed_on_over_budget(tmp_path: Path):
    root, registry = _build_isolated_video_workspace(tmp_path)
    manifest_before = (root / "capability_manifests" / "video-classifier.json").read_text(encoding="utf-8")

    # 1. CUDA latency + VRAM breach
    gate_cuda_breach = PromotionGate(
        registry,
        contract_checker=lambda _e: (True, "OK", {}),
        evaluator_fn=lambda _e, _b: {
            "n_samples": 2,
            "auroc": 0.99,
            "accuracy": 0.95,
            "calibrated_ece": 0.05,
            "avg_latency_ms": 3000.0,
            "p95_latency_ms": 6000.0,
            "peak_ram_mb": 1200.0,
            "peak_vram_mb": 5000.0,
            "device": "cuda",
        },
    )
    r1, a1 = gate_cuda_breach.promote("video-classifier@2.0.0-df40-finetuned")
    assert r1.passed is False and a1 is None
    assert any(c.name == "latency_and_memory_budget" and not c.passed for c in r1.checks)

    # 2. CPU RAM breach
    gate_ram_breach = PromotionGate(
        registry,
        contract_checker=lambda _e: (True, "OK", {}),
        evaluator_fn=lambda _e, _b: {
            "n_samples": 2,
            "auroc": 0.99,
            "accuracy": 0.95,
            "calibrated_ece": 0.05,
            "avg_latency_ms": 1200.0,
            "p95_latency_ms": 1800.0,
            "peak_ram_mb": 5000.0,
            "peak_vram_mb": None,
            "device": "cpu",
        },
    )
    r2, a2 = gate_ram_breach.promote("video-classifier@2.0.0-df40-finetuned")
    assert r2.passed is False and a2 is None
    assert any(c.name == "latency_and_memory_budget" and not c.passed for c in r2.checks)

    # 3. Missing required budget metric
    gate_missing_metric = PromotionGate(
        registry,
        contract_checker=lambda _e: (True, "OK", {}),
        evaluator_fn=lambda _e, _b: {
            "n_samples": 2,
            "auroc": 0.99,
            "accuracy": 0.95,
            "avg_latency_ms": 1200.0,
            "p95_latency_ms": 1800.0,
            "peak_ram_mb": None,
            "device": "cpu",
        },
    )
    r3, a3 = gate_missing_metric.promote("video-classifier@2.0.0-df40-finetuned")
    assert r3.passed is False and a3 is None
    assert any(c.name == "latency_and_memory_budget" and not c.passed for c in r3.checks)

    assert registry.get_active_entry("video-classifier")["entry_id"] == "video-classifier@1.0.0-ffpp-legacy"  # type: ignore[index]
    assert (root / "capability_manifests" / "video-classifier.json").read_text(encoding="utf-8") == manifest_before


def test_video_evaluator_uses_parity_preprocessing(tmp_path: Path, monkeypatch):
    torch = pytest.importorskip("torch")
    from model_registry import gate as gate_mod

    _, registry = _build_isolated_video_workspace(tmp_path)
    vc_mods = gate_mod._get_video_detector_modules(REPO_ROOT / "detectors" / "video-classifier")
    vc_infer = vc_mods["infer"]
    vc_preprocess = vc_mods["preprocess"]

    observed: Dict[str, Any] = {"margins": [], "tensor_shapes": []}
    orig_init = vc_preprocess.VideoPreprocessor.__init__
    orig_prep = vc_preprocess.VideoPreprocessor.preprocess_video_with_metadata

    def _spy_init(self, target_size=(224, 224), device=None, margin=1.3):
        observed["margins"].append(margin)
        return orig_init(self, target_size=target_size, device=device, margin=margin)

    def _spy_prep(self, video_path, sample_n=10):
        items = orig_prep(self, video_path, sample_n=sample_n)
        if items:
            observed["tensor_shapes"].append(tuple(items[0]["tensor"].shape))
        return items

    class _StubModel(torch.nn.Module):
        def __init__(self, fake_val: float):
            super().__init__()
            self._fake_val = fake_val
            self._p = torch.nn.Parameter(torch.zeros(1), requires_grad=False)

        def forward(self, x):
            return x

    def _stub_load_model(checkpoint_path=None, device="cpu", **_kw):
        is_cand = "df40" in str(checkpoint_path or "")
        return _StubModel(0.85 if is_cand else 0.80)

    call_idx = {"n": 0}

    def _stub_predict_frame(model, frame_tensor, device=None):
        # Assign lower prob on first clip (real label=0) and higher prob on second clip (fake label=1)
        call_idx["n"] += 1
        return 0.15 if call_idx["n"] <= 8 else 0.88

    monkeypatch.setattr(vc_preprocess.VideoPreprocessor, "__init__", _spy_init)
    monkeypatch.setattr(vc_preprocess.VideoPreprocessor, "preprocess_video_with_metadata", _spy_prep)
    monkeypatch.setattr(vc_infer, "load_model", _stub_load_model)
    monkeypatch.setattr(vc_infer, "predict_frame", _stub_predict_frame)

    # Evaluate only candidate against a temporary single-entry registry to isolate call_idx sequencing
    registry.data["active"].pop("video-classifier", None)
    gate = PromotionGate(registry, contract_checker=lambda _e: (True, "OK", {}))
    res = gate.evaluate("video-classifier@2.0.0-df40-finetuned", max_samples=2)

    assert res.passed is True, [c.to_dict() for c in res.checks]
    assert observed["margins"] and all(m == 1.3 for m in observed["margins"])
    assert observed["tensor_shapes"] and all(s == (3, 224, 224) for s in observed["tensor_shapes"])
    assert res.measured_metrics["preprocessing"] == "shared/video_preprocessing.py (1.3x margin, INTER_AREA 256->224)"


def test_video_allowed_promotion_updates_manifest_and_preserves_rollback(tmp_path: Path):
    root, registry = _build_isolated_video_workspace(tmp_path)
    manifest_path = root / "capability_manifests" / "video-classifier.json"
    orig_manifest = json.loads(manifest_path.read_text(encoding="utf-8"))

    gate = PromotionGate(
        registry,
        contract_checker=_video_contract_checker_if_needed(),
        evaluator_fn=lambda _e, _b: {
            "n_samples": 2,
            "auroc": 1.0,
            "calibrated_auroc": 1.0,
            "accuracy": 0.90,
            "f1": 0.90,
            "tpr_at_1pct_fpr": 1.0,
            "calibrated_ece": 0.04,
            "avg_latency_ms": 2100.0,
            "p95_latency_ms": 3400.0,
            "peak_ram_mb": 460.0,
            "peak_vram_mb": None,
            "device": "cpu",
            "eval_manifest": "eval/manifests/video_gate_subset.jsonl",
            "preprocessing": "shared/video_preprocessing.py (1.3x margin, INTER_AREA 256->224)",
        },
    )
    res, act = gate.promote(
        "video-classifier@2.0.0-df40-finetuned",
        reason="Promote DF40 checkpoint after passing all 5 gates",
    )
    assert res.passed is True
    assert act is not None and act["to_entry_id"] == "video-classifier@2.0.0-df40-finetuned"
    assert registry.get_active_entry("video-classifier")["entry_id"] == "video-classifier@2.0.0-df40-finetuned"  # type: ignore[index]
    assert registry.get_entry("video-classifier@1.0.0-ffpp-legacy")["status"] == "archived"

    promoted_manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    jsonschema.validate(instance=promoted_manifest, schema=DETECTOR_MANIFEST_SCHEMA)
    assert promoted_manifest["version"] == "efficientnet-b0-df40-v1.0"
    assert promoted_manifest["registry_entry_id"] == "video-classifier@2.0.0-df40-finetuned"
    assert promoted_manifest["performance"]["avg_latency_ms"] == 2100.0
    assert promoted_manifest["model_metadata"]["preprocessing"] == "shared/video_preprocessing.py (1.3x margin, INTER_AREA 256->224)"

    rb = registry.rollback("video-classifier", reason="Verify clean video rollback")
    assert rb["rolled_back_from"] == "video-classifier@2.0.0-df40-finetuned"
    assert rb["restored_to"] == "video-classifier@1.0.0-ffpp-legacy"
    restored_manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    jsonschema.validate(instance=restored_manifest, schema=DETECTOR_MANIFEST_SCHEMA)
    assert restored_manifest["version"] == orig_manifest["version"]
    assert restored_manifest.get("registry_entry_id") == orig_manifest.get("registry_entry_id")
    validate_registry_data(registry.data)


def test_registry_freeze_blocks_mutations_until_gate_and_new_tag(tmp_path: Path):
    root, registry = _build_isolated_workspace(tmp_path)
    # Remove video-classifier entries whose files aren't staged in the minimal workspace so verify_all passes
    for vid_key in [k for k in list(registry._data["entries"]) if k.startswith("video-classifier@")]:
        registry._data["entries"].pop(vid_key, None)
    registry._data["active"].pop("video-classifier", None)
    registry._save()

    freeze_info = registry.freeze_registry(
        freeze_tag="m4-w3-freeze-test-v1.0",
        git_commit="deadbee",
    )
    assert registry.is_frozen is True
    assert freeze_info["freeze_tag"] == "m4-w3-freeze-test-v1.0"
    assert set(freeze_info["frozen_active"].keys()) == {"image", "detector_text", "aasist"}
    validate_registry_data(registry.data)

    reg_bytes_before = registry.registry_path.read_bytes()

    # 1. PromotionGate.promote without new_tag must refuse fail-closed without mutating registry.json
    gate = PromotionGate(
        registry,
        contract_checker=_text_contract_checker_if_needed(),
        evaluator_fn=lambda _e, _b: {
            "n_samples": 16,
            "auroc": 0.99,
            "accuracy": 0.95,
            "calibrated_ece": 0.04,
            "avg_latency_ms": 140.0,
            "p95_latency_ms": 260.0,
            "peak_ram_mb": 1400.0,
            "peak_vram_mb": 1900.0,
            "device": "cuda",
        },
    )
    res_blocked, act_blocked = gate.promote("detector_text@1.1.0-lora-finetuned")
    assert res_blocked.passed is False and act_blocked is None
    assert res_blocked.checks[0].name == "registry_freeze_policy"
    assert registry.registry_path.read_bytes() == reg_bytes_before

    # 2. Reusing the exact same freeze_tag must ALSO be refused
    res_same, act_same = gate.promote(
        "detector_text@1.1.0-lora-finetuned",
        new_tag="m4-w3-freeze-test-v1.0",
    )
    assert res_same.passed is False and act_same is None
    assert registry.registry_path.read_bytes() == reg_bytes_before

    # 3. Direct register_entry / activate_entry / rollback must raise RegistryFrozenError without new_tag
    with pytest.raises(RegistryFrozenError):
        registry.rollback("detector_text", target_entry_id="detector_text@1.1.0-lora-finetuned")
    with pytest.raises(RegistryFrozenError):
        registry.activate_entry(
            "detector_text@1.1.0-lora-finetuned",
            {"passed": True, "summary": {}},
            json.loads((root / "capability_manifests" / "detector_text.json").read_text(encoding="utf-8")),
        )

    # 4. Full gate run + distinct new_tag succeeds and advances freeze_tag atomically
    res_ok, act_ok = gate.promote(
        "detector_text@1.1.0-lora-finetuned",
        new_tag="m4-w3-freeze-test-v1.1",
        reason="Post-freeze gated promotion under new release tag",
    )
    assert res_ok.passed is True and act_ok is not None
    assert act_ok["release_tag"] == "m4-w3-freeze-test-v1.1"
    assert registry.freeze_state["freeze_tag"] == "m4-w3-freeze-test-v1.1"  # type: ignore[index]
    assert registry.get_active_entry("detector_text")["entry_id"] == "detector_text@1.1.0-lora-finetuned"  # type: ignore[index]
    validate_registry_data(registry.data)
