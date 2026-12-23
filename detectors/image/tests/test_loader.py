import hashlib
from pathlib import Path

import pytest
import timm
import torch
from safetensors.torch import save_file

from models.loader import (
    COMMFOR_SAFETENSORS_SHA256,
    MODEL_VERSION,
    load_model,
    resolve_active_image_artifact,
)


def _sha256_file(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest().lower()


def test_resolve_active_image_artifact_from_registry(monkeypatch):
    monkeypatch.delenv("COMMFOR_CHECKPOINT_PATH", raising=False)
    monkeypatch.delenv("COMMFOR_WEIGHTS_SHA256", raising=False)
    monkeypatch.delenv("COMMFOR_MODEL_VERSION", raising=False)
    monkeypatch.delenv("COMMFOR_CALIBRATOR_PATH", raising=False)
    monkeypatch.setenv("AEGIS_USE_MODEL_REGISTRY", "1")

    weights_file = Path(__file__).resolve().parents[1] / "weights" / "commfor_vit_s_hardneg_v1.1.safetensors"
    if not weights_file.is_file():
        pytest.skip("Local hard-negative fine-tuned ViT-S weights not present on this host.")

    artifact = resolve_active_image_artifact()
    assert artifact["source"] == "model_registry"
    assert artifact["registry_entry_id"] == "image@1.1.0-hardneg-finetuned"
    assert artifact["model_version"] == "commfor-vit-s-hardneg-v1.1-fp16"
    assert artifact["expected_sha256"] == "2204630442e62d3fce28204f2b333354602956eef2da1734b18fcefad8664371"
    assert Path(artifact["checkpoint_path"]).resolve() == weights_file.resolve()
    assert artifact["calibrator_path"] is not None
    assert artifact["calibrator_path"].replace("\\", "/").endswith("image_temperature_v2.1.0.json")


def test_resolve_active_image_artifact_env_override(monkeypatch, tmp_path):
    custom_ckpt = tmp_path / "custom.safetensors"
    custom_cal = tmp_path / "cal.json"
    monkeypatch.setenv("COMMFOR_CHECKPOINT_PATH", str(custom_ckpt))
    monkeypatch.setenv("COMMFOR_WEIGHTS_SHA256", "A" * 64)
    monkeypatch.setenv("COMMFOR_MODEL_VERSION", "commfor-custom-v9")
    monkeypatch.setenv("COMMFOR_CALIBRATOR_PATH", str(custom_cal))

    artifact = resolve_active_image_artifact()
    assert artifact["source"] == "env"
    assert artifact["checkpoint_path"] == str(custom_ckpt)
    assert artifact["expected_sha256"] == "a" * 64
    assert artifact["model_version"] == "commfor-custom-v9"
    assert artifact["calibrator_path"] == str(custom_cal)
    assert artifact["registry_entry_id"] is None


def test_resolve_active_image_artifact_fallback_when_registry_disabled(monkeypatch, tmp_path):
    monkeypatch.delenv("COMMFOR_CHECKPOINT_PATH", raising=False)
    monkeypatch.delenv("COMMFOR_WEIGHTS_SHA256", raising=False)
    monkeypatch.delenv("COMMFOR_MODEL_VERSION", raising=False)
    monkeypatch.delenv("COMMFOR_CALIBRATOR_PATH", raising=False)
    monkeypatch.setenv("AEGIS_USE_MODEL_REGISTRY", "0")

    artifact = resolve_active_image_artifact(weights_dir=str(tmp_path))
    assert artifact["source"] == "fallback"
    assert Path(artifact["checkpoint_path"]) == tmp_path / "model.safetensors"
    assert artifact["expected_sha256"] == COMMFOR_SAFETENSORS_SHA256
    assert artifact["model_version"] == MODEL_VERSION
    assert artifact["registry_entry_id"] is None


def test_load_model_rejects_tampered_sha256(monkeypatch, tmp_path):
    monkeypatch.delenv("AEGIS_ALLOW_UNVERIFIED_WEIGHTS", raising=False)
    dummy = tmp_path / "tampered.safetensors"
    dummy.write_bytes(b"corrupted-checkpoint-bytes")

    with pytest.raises(RuntimeError, match="Image model integrity check failed"):
        load_model(checkpoint_path=str(dummy), expected_sha256="0" * 64)


def test_load_model_loads_explicit_checkpoint_with_verified_sha256(monkeypatch, tmp_path):
    monkeypatch.delenv("AEGIS_ALLOW_UNVERIFIED_WEIGHTS", raising=False)
    ckpt = tmp_path / "cand.safetensors"
    base = timm.create_model("vit_small_patch16_384", pretrained=False, num_classes=1)
    save_file(base.state_dict(), str(ckpt))
    digest = _sha256_file(ckpt)

    model, device = load_model(checkpoint_path=str(ckpt), expected_sha256=digest)
    expected_dtype = torch.float16 if device.type == "cuda" else torch.float32
    assert next(model.parameters()).dtype == expected_dtype
    assert not model.training

    x = torch.zeros((1, 3, 384, 384), device=device, dtype=expected_dtype)
    with torch.no_grad():
        out = model(x)
    assert out.shape == (1, 1)
    assert torch.isfinite(out).all()
