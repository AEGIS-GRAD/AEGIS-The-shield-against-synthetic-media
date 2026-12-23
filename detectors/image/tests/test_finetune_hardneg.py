import csv
import json
from pathlib import Path

import numpy as np
import pytest
import timm
import torch
from PIL import Image
from safetensors.torch import save_file

from eval.robustness.perturbations import IMAGE_PERTURBATIONS
from finetune_hardneg import (
    DEFAULT_TRAIN_BLUR,
    DEFAULT_TRAIN_JPEG,
    DEFAULT_TRAIN_NOISE,
    DEFAULT_TRAIN_RESIZE,
    DisjointWebAugment,
    assert_disjoint_train_augmentations,
    compute_binary_metrics,
    compute_sha256,
    train_hardneg,
)
from models.loader import load_model


def _write_dummy_dataset(root: Path, n_per_class: int = 2) -> tuple[Path, Path]:
    rows = []
    for i in range(n_per_class):
        for lab, cls_name, color in ((0, "real", (40 + i * 20, 120, 200)), (1, "fake", (220 - i * 15, 60, 50))):
            p = root / cls_name / f"{cls_name}_{i}.png"
            p.parent.mkdir(parents=True, exist_ok=True)
            rng = np.random.default_rng(100 * lab + i)
            arr = np.clip(np.full((128, 128, 3), color, dtype=np.int16) + rng.integers(-15, 16, (128, 128, 3)), 0, 255).astype(np.uint8)
            Image.fromarray(arr, mode="RGB").save(p, format="PNG")
            rows.append({"sample_id": f"{cls_name}_{i}", "path": str(p), "label": str(lab)})
    csv_path = root / "labels.csv"
    with open(csv_path, "w", encoding="utf-8", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=["sample_id", "path", "label"])
        w.writeheader()
        w.writerows(rows)
    return csv_path, csv_path


def test_augmentation_guard_blocks_all_eval_perturbations():
    assert_disjoint_train_augmentations(
        DEFAULT_TRAIN_JPEG, DEFAULT_TRAIN_RESIZE, DEFAULT_TRAIN_BLUR, DEFAULT_TRAIN_NOISE
    )

    for q in list(IMAGE_PERTURBATIONS["jpeg"][1]) + [75, 50]:
        with pytest.raises(ValueError, match="JPEG"):
            assert_disjoint_train_augmentations(jpeg_qualities=[int(q)])
    for s in list(IMAGE_PERTURBATIONS["resize"][1]) + [0.5]:
        with pytest.raises(ValueError, match="resize"):
            assert_disjoint_train_augmentations(resize_scales=[float(s)])
    for b in IMAGE_PERTURBATIONS["blur"][1]:
        with pytest.raises(ValueError, match="blur"):
            assert_disjoint_train_augmentations(blur_sigmas=[float(b)])
    for n in IMAGE_PERTURBATIONS["noise"][1]:
        with pytest.raises(ValueError, match="noise"):
            assert_disjoint_train_augmentations(noise_sigmas=[float(n)])


def test_symmetric_web_augment_outputs_normalized_384_tensor():
    img = Image.new("RGB", (256, 192), color=(110, 140, 180))
    aug1 = DisjointWebAugment(p_resize=1.0, p_jpeg=1.0, p_blur=1.0, p_noise=1.0, p_hflip=1.0, seed=123)
    aug2 = DisjointWebAugment(p_resize=1.0, p_jpeg=1.0, p_blur=1.0, p_noise=1.0, p_hflip=1.0, seed=123)
    t1 = aug1(img)
    t2 = aug2(img)
    assert t1.shape == (3, 384, 384)
    assert t1.dtype == torch.float32
    assert torch.isfinite(t1).all()
    assert torch.allclose(t1, t2)


def test_compute_binary_metrics_returns_expected_values():
    m_perf = compute_binary_metrics([0, 0, 1, 1], [0.1, 0.2, 0.8, 0.9])
    assert m_perf["roc_auc"] == 1.0
    assert m_perf["recall_at_1pct_fpr"] == 1.0
    assert m_perf["fpr_at_05"] == 0.0
    assert m_perf["balanced_acc_05"] == 1.0

    m_mid = compute_binary_metrics([0, 0, 1, 1], [0.2, 0.6, 0.4, 0.9])
    assert m_mid["fpr_at_05"] == 0.5
    assert m_mid["recall_at_05"] == 0.5
    assert m_mid["balanced_acc_05"] == 0.5
    assert 0.5 < m_mid["roc_auc"] < 1.0


def test_end_to_end_cpu_smoke_training_and_loader_compatibility(tmp_path: Path, monkeypatch):
    monkeypatch.delenv("AEGIS_ALLOW_UNVERIFIED_WEIGHTS", raising=False)
    train_csv, val_csv = _write_dummy_dataset(tmp_path / "data", n_per_class=2)

    base_ckpt = tmp_path / "base.safetensors"
    base_model = timm.create_model("vit_small_patch16_384", pretrained=False, num_classes=1)
    save_file(base_model.state_dict(), str(base_ckpt))
    base_sha = compute_sha256(base_ckpt)

    out_ckpt = tmp_path / "out" / "hardneg.safetensors"
    summary = train_hardneg(
        train_csv=train_csv,
        val_csv=val_csv,
        weights_path=base_ckpt,
        expected_weights_sha256=base_sha,
        output_path=out_ckpt,
        epochs=1,
        batch_size=2,
        lr=1e-4,
        freeze_blocks=10,
        num_workers=0,
        seed=42,
        repo_root=tmp_path,
    )

    assert out_ckpt.is_file()
    log_csv = Path(summary["log_csv"])
    cfg_json = out_ckpt.parent / "training_config.json"
    assert log_csv.is_file() and cfg_json.is_file()
    assert summary["output_weights_sha256"] == compute_sha256(out_ckpt)
    loaded_cfg = json.loads(cfg_json.read_text(encoding="utf-8"))
    assert loaded_cfg["disjoint_augmentations"]["symmetric_real_and_fake"] is True

    # Verify strict SHA-256 loading compatibility with detectors/image/models/loader.py
    loaded_model, device = load_model(
        checkpoint_path=str(out_ckpt),
        expected_sha256=summary["output_weights_sha256"],
    )
    dtype = torch.float16 if device.type == "cuda" else torch.float32
    with torch.no_grad():
        logits = loaded_model(torch.zeros((1, 3, 384, 384), device=device, dtype=dtype))
    assert logits.shape == (1, 1) and torch.isfinite(logits).all()
