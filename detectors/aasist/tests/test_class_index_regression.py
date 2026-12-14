"""Regression tests for AASIST class-index mapping (M3-L2).

Verifies that class index 0 = spoof (synthetic -> P(Y=1)) and class index 1 = bonafide
(genuine -> P(Y=0)) consistently across:
  1. The shared `extract_aasist_probabilities` helper
  2. The FastAPI `/detect` microservice endpoint on known-real and known-fake clips
  3. The `eval/calibration/datasets.py` `load_audio_calibration_data()` loader
"""

from __future__ import annotations

import base64
import csv
import importlib.util
import sys
from pathlib import Path

import numpy as np
import pytest
import torch
from fastapi.testclient import TestClient

REPO_ROOT = Path(__file__).resolve().parents[3]
AASIST_DIR = Path(__file__).resolve().parents[1]
if str(AASIST_DIR) not in sys.path:
    sys.path.insert(0, str(AASIST_DIR))
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from app import app, load_model  # noqa: E402
from class_mapping import (  # noqa: E402
    AASIST_BONAFIDE_CLASS_IDX,
    AASIST_SPOOF_CLASS_IDX,
    extract_aasist_probabilities,
)


def _load_datasets_module():
    """Loads `eval/calibration/datasets.py` directly without triggering `eval/calibration/__init__.py` (no scipy/sklearn)."""
    mod_name = "_aegis_cal_datasets_isolated"
    if mod_name in sys.modules:
        return sys.modules[mod_name]
    ds_path = REPO_ROOT / "eval" / "calibration" / "datasets.py"
    spec = importlib.util.spec_from_file_location(mod_name, str(ds_path))
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    sys.modules[mod_name] = mod
    spec.loader.exec_module(mod)
    return mod

FIXTURES_DIR = AASIST_DIR / "tests" / "fixtures"
LABELS_FILE = FIXTURES_DIR / "labels.csv"
client = TestClient(app)


@pytest.fixture(scope="module", autouse=True)
def _ensure_aasist_loaded():
    load_model(str(AASIST_DIR / "AASIST.pth"))


def test_extract_aasist_probabilities_class_order():
    assert AASIST_SPOOF_CLASS_IDX == 0
    assert AASIST_BONAFIDE_CLASS_IDX == 1

    # High logit at index 0 => spoof
    spoof_p, bonafide_p, spoof_logit = extract_aasist_probabilities(torch.tensor([[5.0, -5.0]]))
    assert spoof_p > 0.99
    assert bonafide_p < 0.01
    assert spoof_logit == pytest.approx(5.0, abs=1e-5)

    # High logit at index 1 => bonafide
    spoof_p2, bonafide_p2, spoof_logit2 = extract_aasist_probabilities(torch.tensor([[-5.0, 5.0]]))
    assert spoof_p2 < 0.01
    assert bonafide_p2 > 0.99
    assert spoof_logit2 == pytest.approx(-5.0, abs=1e-5)


def test_known_real_and_known_fake_clips_not_inverted():
    rows = list(csv.DictReader(LABELS_FILE.open("r", encoding="utf-8")))
    real_clips = [r["filename"] for r in rows if r["label"].strip().lower() == "bonafide"][:3]
    fake_clips = [r["filename"] for r in rows if r["label"].strip().lower() == "spoof"][:3]
    assert len(real_clips) == 3 and len(fake_clips) == 3

    real_scores = []
    for idx, fname in enumerate(real_clips):
        b64 = base64.b64encode((FIXTURES_DIR / fname).read_bytes()).decode("utf-8")
        resp = client.post("/detect", json={"job_id": f"idx-real-{idx}", "modality": "audio", "payload": b64})
        assert resp.status_code == 200
        conf = float(resp.json()["confidence"])
        real_scores.append(conf)
        assert conf < 0.5, f"Known-real clip {fname} scored >= 0.5 ({conf}); possible class-index inversion"

    fake_scores = []
    for idx, fname in enumerate(fake_clips):
        b64 = base64.b64encode((FIXTURES_DIR / fname).read_bytes()).decode("utf-8")
        resp = client.post("/detect", json={"job_id": f"idx-fake-{idx}", "modality": "audio", "payload": b64})
        assert resp.status_code == 200
        conf = float(resp.json()["confidence"])
        fake_scores.append(conf)
        assert conf > 0.5, f"Known-fake clip {fname} scored <= 0.5 ({conf}); possible class-index inversion"

    assert float(np.mean(real_scores)) < 0.25
    assert float(np.mean(fake_scores)) > 0.75


def test_calibration_loader_matches_aasist_service_class_index():
    load_audio_calibration_data = _load_datasets_module().load_audio_calibration_data
    scores, labels, meta = load_audio_calibration_data(fixtures_dir=FIXTURES_DIR)
    assert meta["source"] == "heldout_real"
    assert meta["class_index_mapping"] == {"spoof": 0, "bonafide": 1}

    bonafide_mean = float(np.mean(scores[labels == 0]))
    spoof_mean = float(np.mean(scores[labels == 1]))
    assert bonafide_mean < 0.25, f"Bonafide mean too high ({bonafide_mean:.4f}); inverted?"
    assert spoof_mean > 0.75, f"Spoof mean too low ({spoof_mean:.4f}); inverted?"

    # Check exact score parity between calibration loader and /detect service on one real & one fake clip
    samples_by_name = {s["filename"]: s for s in meta["samples"]}
    for target_label in ("bonafide", "spoof"):
        sample = next(s for s in meta["samples"] if s["true_label"] == target_label)
        b64 = base64.b64encode((FIXTURES_DIR / sample["filename"]).read_bytes()).decode("utf-8")
        resp = client.post(
            "/detect",
            json={"job_id": f"parity-{target_label}", "modality": "audio", "payload": b64},
        )
        assert resp.status_code == 200
        svc_conf = float(resp.json()["confidence"])
        loader_conf = float(samples_by_name[sample["filename"]]["confidence"])
        assert abs(loader_conf - svc_conf) < 1e-3

