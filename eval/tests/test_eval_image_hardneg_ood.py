import csv
import json
import subprocess
import sys
from pathlib import Path

import numpy as np
from PIL import Image

from debate.calibration import CalibratorRegistry
from eval.scripts.eval_image_hardneg_ood import (
    bootstrap_metric_delta_ci,
    compute_slice_metrics,
    evaluate_before_after,
    fit_and_save_v2_calibrator,
)

REPO_ROOT = Path(__file__).resolve().parents[2]


def _write_split_csv(root: Path, name: str, generators: list[str], n_real: int = 6) -> Path:
    rows = []
    for i in range(n_real):
        p = root / name / "real" / f"r_{i}.png"
        p.parent.mkdir(parents=True, exist_ok=True)
        Image.new("RGB", (64, 64), color=(20 + i * 25, 100, 150)).save(p, format="PNG")
        rows.append(
            {
                "sample_id": f"{name}_r_{i}",
                "path": str(p),
                "label": "0",
                "generator": "real",
                "source": "test_real",
            }
        )
    for gi, gen in enumerate(generators):
        for i in range(3):
            p = root / name / "fake" / f"{gen}_{i}.png"
            p.parent.mkdir(parents=True, exist_ok=True)
            Image.new("RGB", (64, 64), color=(230 - gi * 20, 40 + i * 10, 40)).save(p, format="PNG")
            rows.append(
                {
                    "sample_id": f"{name}_f_{gen}_{i}",
                    "path": str(p),
                    "label": "1",
                    "generator": gen,
                    "source": "test_fake",
                }
            )
    csv_path = root / f"{name}_labels.csv"
    with open(csv_path, "w", encoding="utf-8", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=["sample_id", "path", "label", "generator", "source"])
        w.writeheader()
        w.writerows(rows)
    return csv_path


def test_compute_slice_metrics_and_bootstrap_ci():
    y = [0] * 10 + [1] * 10
    base_p = [0.1, 0.2, 0.3, 0.4, 0.55, 0.15, 0.25, 0.35, 0.45, 0.12] + [0.3, 0.4, 0.5, 0.6, 0.7, 0.35, 0.45, 0.55, 0.65, 0.8]
    ft_p = [0.05, 0.08, 0.12, 0.15, 0.18, 0.04, 0.09, 0.11, 0.14, 0.06] + [0.75, 0.82, 0.88, 0.91, 0.95, 0.78, 0.84, 0.89, 0.93, 0.97]

    bm = compute_slice_metrics(y, base_p)
    fm = compute_slice_metrics(y, ft_p)
    assert fm["roc_auc"] == 1.0
    assert fm["recall_at_1pct_fpr"] == 1.0
    assert fm["real_fpr_at_1pct_fpr"] <= 0.01
    assert fm["fpr_at_05"] == 0.0
    assert bm["fpr_at_05"] == 0.1
    assert fm["confusion_at_05"] == {"tp": 10, "fp": 0, "tn": 10, "fn": 0}

    ci = bootstrap_metric_delta_ci(y, base_p, ft_p, n_boot=100, seed=42)
    assert ci["delta_auc_ci95"][0] <= (fm["roc_auc"] - bm["roc_auc"]) <= ci["delta_auc_ci95"][1]
    assert ci["ft_auc_ci95"] == [1.0, 1.0]


def test_fit_v2_calibrator_schema_lf_and_registry_roundtrip(tmp_path: Path):
    ckpt = tmp_path / "model.safetensors"
    ckpt.write_bytes(b"fake-ckpt-bytes")
    preds = tmp_path / "preds.csv"
    preds.write_text("sample_id,label,prob\n", encoding="utf-8")
    cal_out = tmp_path / "image_temperature_v2.1.0.json"

    y = [0] * 15 + [1] * 15
    probs = [0.02 + 0.02 * (i % 5) for i in range(15)] + [0.90 + 0.005 * (i % 5) for i in range(15)]

    summary = fit_and_save_v2_calibrator(
        val_labels=y,
        val_probs=probs,
        calibrator_out=cal_out,
        checkpoint_path=ckpt,
        checkpoint_sha256="a" * 64,
        model_version="commfor-vit-s-hardneg-v1.1-fp16",
        predictions_csv_path=preds,
        repo_root=tmp_path,
    )

    raw_bytes = cal_out.read_bytes()
    assert b"\r\n" not in raw_bytes
    data = json.loads(raw_bytes.decode("utf-8"))
    assert data["schema_version"] == "2.0"
    assert data["calibrator_version"] == "2.1.0"
    assert data["metadata"]["source"] == "heldout_real"
    assert data["metadata"]["checkpoint_sha256"] == "a" * 64
    assert summary["num_samples"] == 30

    loaded = CalibratorRegistry.load_file(cal_out)
    p_mid = float(loaded.predict(0.5))
    assert 0.49 <= p_mid <= 0.51


def test_end_to_end_evaluate_before_after_generates_all_artifacts(tmp_path: Path):
    val_csv = _write_split_csv(tmp_path, "val", ["sdxl", "flux.1-dev"])
    hg_csv = _write_split_csv(tmp_path, "heldout_generators", ["midjourney-7", "gpt-image-1.5"])
    hw_csv = _write_split_csv(tmp_path, "heldout_web_reddit", ["reddit"])

    base_w = tmp_path / "base.safetensors"
    ft_w = tmp_path / "ft.safetensors"
    base_w.write_bytes(b"base")
    ft_w.write_bytes(b"ft")

    def _base_scorer(imgs: list[Image.Image]) -> list[float]:
        # Real images have low R channel; fake images have high R channel
        return [0.25 if float(np.asarray(im)[0, 0, 0]) > 150 else 0.30 for im in imgs]

    def _ft_scorer(imgs: list[Image.Image]) -> list[float]:
        return [0.92 if float(np.asarray(im)[0, 0, 0]) > 150 else 0.08 for im in imgs]

    pred_csv = tmp_path / "out" / "preds.csv"
    res_json = tmp_path / "out" / "results.json"
    rep_md = tmp_path / "out" / "report.md"
    cal_json = tmp_path / "out" / "image_temperature_v2.1.0.json"

    res = evaluate_before_after(
        val_csv=val_csv,
        heldout_gen_csv=hg_csv,
        heldout_web_csv=hw_csv,
        baseline_weights=base_w,
        finetuned_weights=ft_w,
        predictions_csv=pred_csv,
        results_json=res_json,
        report_md=rep_md,
        calibrator_out=cal_json,
        jpeg_qualities=(90, 25),
        resize_scales=(0.75, 0.25),
        n_bootstrap=60,
        baseline_scorer=_base_scorer,
        finetuned_scorer=_ft_scorer,
        repo_root=tmp_path,
    )

    assert pred_csv.is_file() and res_json.is_file() and rep_md.is_file() and cal_json.is_file()
    assert b"\r\n" not in cal_json.read_bytes()
    assert res["slices"]["heldout_web_reddit_clean"]["delta_auc"] > 0.5
    assert "midjourney-7" in res["per_generator_heldout_clean"]
    assert "gpt-image-1.5" in res["per_generator_heldout_clean"]
    assert "heldout_generators_jpeg_25" in res["slices"]
    assert "heldout_web_reddit_resize_0.25" in res["slices"]

    md_text = rep_md.read_text(encoding="utf-8")
    assert "midjourney-7" in md_text
    assert "heldout_generators_jpeg_25" in md_text
    assert "38.0%" in md_text


def test_cli_help_exits_zero():
    proc = subprocess.run(
        [sys.executable, str(REPO_ROOT / "eval" / "scripts" / "eval_image_hardneg_ood.py"), "--help"],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0
    assert "--calibrator-out" in proc.stdout
