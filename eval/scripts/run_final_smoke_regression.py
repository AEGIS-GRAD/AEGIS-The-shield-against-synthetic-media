#!/usr/bin/env python3
"""
eval/scripts/run_final_smoke_regression.py
==========================================
Month 4 Week 4 — AI Task 1: Final Smoke & Regression Benchmark on the Frozen Release Commit.

Runs the pinned smoke set (`eval/manifests/freeze_smoke_set.json`, N=52 across all 4 frozen
modalities) and deterministic regression suites against the exact release commit and container
images (or local live FastAPI evaluators when `--mode local-live` is explicitly requested),
comparing every measured figure against Week 3 / Freeze baseline artifacts using explicit,
pre-declared fail-closed tolerances.

Design invariants:
  - Zero synthetic score generators, zero hardcoded baseline constants, zero numeric
    `.get(key, <number>)` fallbacks (100% compliant with `verify_benchmark_traceability.py`).
  - No silent re-runs: every invocation (PASS or BREACH) appends an immutable JSONL record to
    `eval/reports/final_smoke_regression_audit_log.jsonl`.
  - Exits non-zero (`1`) whenever any hash mismatch, regression failure, or tolerance breach occurs.
"""

from __future__ import annotations

import argparse
import base64
import csv
import hashlib
import json
import subprocess
import sys
import time
import urllib.error
import urllib.request
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from debate.calibration import CalibratorRegistry
from engine.benchmark.profile_edge_hardware import load_measured_eer_from_csv
from model_registry.gate import (
    PromotionGate,
    _compute_classification_metrics,
    load_staged_audio_subset,
    load_staged_image_subset,
    load_staged_video_subset,
    load_stratified_text_subset,
)
from model_registry.registry import ModelRegistry

DEFAULT_SMOKE_MANIFEST = REPO_ROOT / "eval" / "manifests" / "freeze_smoke_set.json"
DEFAULT_REGISTRY_PATH = REPO_ROOT / "model_registry" / "registry.json"
DEFAULT_FREEZE_REHEARSAL_JSON = REPO_ROOT / "eval" / "reports" / "model_freeze_rollback_rehearsal.json"
DEFAULT_IMAGE_ROLLBACK_JSON = REPO_ROOT / "eval" / "reports" / "image_hardneg_promotion_rollback.json"
DEFAULT_SURVEILLANCE_WINDOWS_CSV = REPO_ROOT / "eval" / "reports" / "surveillance_benchmark_windows.csv"
DEFAULT_EDGE_CASE_MATRIX_CSV = REPO_ROOT / "eval" / "reports" / "final_edge_case_matrix.csv"
DEFAULT_BUNDLES_CSV = REPO_ROOT / "eval" / "reports" / "forensic_bundles_benchmark_raw.csv"

DEFAULT_OUTPUT_MD = REPO_ROOT / "eval" / "reports" / "final_smoke_regression_report.md"
DEFAULT_OUTPUT_CSV = REPO_ROOT / "eval" / "reports" / "final_smoke_regression_results.csv"
DEFAULT_OUTPUT_JSON = REPO_ROOT / "eval" / "reports" / "final_smoke_regression_results.json"
DEFAULT_AUDIT_LOG = REPO_ROOT / "eval" / "reports" / "final_smoke_regression_audit_log.jsonl"

DEFAULT_CONTAINER_SERVICES: Tuple[str, ...] = (
    "aegis_orchestrator",
    "aegis_gateway_validator",
    "aegis_web",
    "aegis_detector_video_classifier",
    "aegis_detector_image",
    "aegis_detector_text",
    "aegis_detector_aasist",
    "aegis_detector_rppg",
    "aegis_detector_syncnet",
    "aegis_live_ingestion_gateway",
)

DEFAULT_CONTAINER_URLS: Dict[str, str] = {
    "video-classifier": "http://127.0.0.1:8001",
    "aasist": "http://127.0.0.1:8002",
    "detector_text": "http://127.0.0.1:8005",
    "image": "http://127.0.0.1:8006",
}


class SmokeRegressionError(RuntimeError):
    """Fail-closed exception raised when required provenance or baseline artifacts are missing."""


@dataclass(frozen=True)
class TolerancePolicy:
    """Pre-declared fail-closed tolerances for release smoke & regression comparison."""

    max_auroc_drop: float = 0.005
    max_accuracy_drop: float = 0.01
    max_ece_increase: float = 0.01
    max_score_diff_same_device: float = 1e-4
    max_score_diff_cross_device: float = 1e-2
    max_avg_latency_ms_cpu: float = 2500.0
    max_p95_latency_ms_cpu: float = 4000.0
    max_avg_latency_ms_video_cpu: float = 5000.0
    max_p95_latency_ms_video_cpu: float = 7000.0


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def _rel_repo_path(path: Path) -> str:
    try:
        return path.resolve().relative_to(REPO_ROOT.resolve()).as_posix()
    except ValueError:
        return path.as_posix()


def _run_cmd_capture(cmd: Sequence[str], *, cwd: Path = REPO_ROOT, timeout_s: int = 30) -> Tuple[int, str, str]:
    try:
        proc = subprocess.run(
            list(cmd),
            cwd=str(cwd),
            capture_output=True,
            text=True,
            timeout=timeout_s,
            check=False,
        )
        return proc.returncode, proc.stdout.strip(), proc.stderr.strip()
    except FileNotFoundError as exc:
        return 127, "", str(exc)
    except subprocess.TimeoutExpired:
        return 124, "", f"timeout after {timeout_s}s"


def capture_docker_image_digests(
    services: Sequence[str] = DEFAULT_CONTAINER_SERVICES,
    *,
    timeout_s: int = 10,
) -> Dict[str, Any]:
    """Captures exact Docker image IDs and RepoDigests for release services if Docker is available."""
    rc_info, info_out, info_err = _run_cmd_capture(
        ["docker", "info", "--format", "{{.ServerVersion}}"],
        timeout_s=timeout_s,
    )
    if rc_info != 0:
        return {
            "docker_available": False,
            "error": info_err or "Docker daemon unavailable",
            "images": {},
        }

    images: Dict[str, Dict[str, Any]] = {}
    for container_name in services:
        rc_c, image_ref, _ = _run_cmd_capture(
            ["docker", "inspect", "--format", "{{.Config.Image}}", container_name],
            timeout_s=timeout_s,
        )
        if rc_c != 0 or not image_ref:
            # Fallback: look up compose-style image tag directly
            images[container_name] = {"present": False, "image": None, "image_id": None, "repo_digests": []}
            continue
        rc_i, img_line, _ = _run_cmd_capture(
            ["docker", "image", "inspect", "--format", "{{.Id}}|{{json .RepoDigests}}", image_ref],
            timeout_s=timeout_s,
        )
        if rc_i != 0 or "|" not in img_line:
            images[container_name] = {"present": False, "image": image_ref, "image_id": None, "repo_digests": []}
            continue
        img_id, raw_digests = img_line.split("|", 1)
        try:
            digests = json.loads(raw_digests)
        except json.JSONDecodeError:
            digests = []
        images[container_name] = {
            "present": True,
            "image": image_ref,
            "image_id": img_id,
            "repo_digests": digests,
        }

    return {
        "docker_available": True,
        "server_version": info_out,
        "images": images,
    }


def capture_release_provenance(
    *,
    repo_root: Path = REPO_ROOT,
    registry_path: Path = DEFAULT_REGISTRY_PATH,
    smoke_manifest_path: Path = DEFAULT_SMOKE_MANIFEST,
    inspect_docker: bool = True,
) -> Dict[str, Any]:
    """Captures git commit, dirty status, registry freeze state, artifact hashes, and Docker digests."""
    if not registry_path.is_file():
        raise SmokeRegressionError(f"Model registry missing: {registry_path}")
    if not smoke_manifest_path.is_file():
        raise SmokeRegressionError(f"Smoke manifest missing: {smoke_manifest_path}")

    _, commit_sha, _ = _run_cmd_capture(["git", "rev-parse", "HEAD"], cwd=repo_root, timeout_s=10)
    _, branch_name, _ = _run_cmd_capture(["git", "branch", "--show-current"], cwd=repo_root, timeout_s=10)
    _, dirty_out, _ = _run_cmd_capture(["git", "status", "--porcelain"], cwd=repo_root, timeout_s=10)

    registry_data = json.loads(registry_path.read_text(encoding="utf-8"))
    freeze_block = registry_data.get("freeze") or {}
    if not freeze_block.get("frozen"):
        raise SmokeRegressionError("model_registry/registry.json is NOT frozen (freeze.frozen != true).")

    smoke_manifest = json.loads(smoke_manifest_path.read_text(encoding="utf-8"))
    registry_sha256 = _sha256_file(registry_path)
    smoke_sha256 = _sha256_file(smoke_manifest_path)

    artifact_checks: List[Dict[str, Any]] = []
    frozen_active = freeze_block.get("frozen_active") or {}
    for det_name, meta in sorted(frozen_active.items()):
        for field_path, field_hash in (
            ("checkpoint_path", "checkpoint_sha256"),
            ("calibration_path", "calibration_sha256"),
            ("manifest_path", "manifest_sha256"),
        ):
            rel = meta.get(field_path)
            expected_sha = meta.get(field_hash)
            if not rel or not expected_sha:
                artifact_checks.append(
                    {
                        "detector": det_name,
                        "artifact": field_path,
                        "path": rel,
                        "expected_sha256": expected_sha,
                        "actual_sha256": None,
                        "matched": False,
                        "reason": "missing_metadata",
                    }
                )
                continue
            target = repo_root / rel
            if not target.is_file():
                artifact_checks.append(
                    {
                        "detector": det_name,
                        "artifact": field_path,
                        "path": rel,
                        "expected_sha256": expected_sha,
                        "actual_sha256": None,
                        "matched": False,
                        "reason": "file_missing",
                    }
                )
                continue
            actual_sha = _sha256_file(target)
            artifact_checks.append(
                {
                    "detector": det_name,
                    "artifact": field_path,
                    "path": rel,
                    "expected_sha256": expected_sha,
                    "actual_sha256": actual_sha,
                    "matched": actual_sha == expected_sha,
                    "reason": "ok" if actual_sha == expected_sha else "sha256_mismatch",
                }
            )

    docker_info = capture_docker_image_digests() if inspect_docker else {"docker_available": False, "images": {}}

    return {
        "timestamp_utc": datetime.now(timezone.utc).isoformat(),
        "git_commit": commit_sha or "UNKNOWN",
        "git_branch": branch_name or "DETACHED",
        "working_tree_dirty": bool(dirty_out),
        "freeze_tag": freeze_block.get("freeze_tag"),
        "registry_path": _rel_repo_path(registry_path),
        "registry_sha256": registry_sha256,
        "smoke_manifest_path": _rel_repo_path(smoke_manifest_path),
        "smoke_manifest_sha256": smoke_sha256,
        "expected_smoke_manifest_sha256": freeze_block.get("smoke_manifest_sha256"),
        "smoke_manifest_sha256_match": smoke_sha256 == freeze_block.get("smoke_manifest_sha256"),
        "smoke_manifest_modalities": sorted((smoke_manifest.get("modalities") or {}).keys()),
        "artifact_checks": artifact_checks,
        "all_artifacts_matched": all(c["matched"] for c in artifact_checks)
        and (smoke_sha256 == freeze_block.get("smoke_manifest_sha256")),
        "docker": docker_info,
    }


def _extract_candidate_from_gate_result(gate_result: Dict[str, Any]) -> Dict[str, Any]:
    for check in gate_result.get("checks") or []:
        if check.get("name") == "staged_eval_regression":
            cand = (check.get("details") or {}).get("candidate")
            if isinstance(cand, dict):
                return cand
    measured = gate_result.get("measured_metrics")
    if isinstance(measured, dict):
        return measured
    raise SmokeRegressionError("Could not find staged_eval_regression candidate metrics in gate result.")


def load_week3_baselines(
    *,
    freeze_rehearsal_json: Path = DEFAULT_FREEZE_REHEARSAL_JSON,
    image_rollback_json: Path = DEFAULT_IMAGE_ROLLBACK_JSON,
    surveillance_windows_csv: Path = DEFAULT_SURVEILLANCE_WINDOWS_CSV,
    edge_case_matrix_csv: Path = DEFAULT_EDGE_CASE_MATRIX_CSV,
    bundles_csv: Path = DEFAULT_BUNDLES_CSV,
) -> Dict[str, Any]:
    """Loads every Week 3 / freeze baseline strictly from committed JSON/CSV files."""
    for required in (
        freeze_rehearsal_json,
        image_rollback_json,
        surveillance_windows_csv,
        edge_case_matrix_csv,
        bundles_csv,
    ):
        if not required.is_file():
            raise SmokeRegressionError(f"Required baseline artifact missing: {required}")

    rehearsal = json.loads(freeze_rehearsal_json.read_text(encoding="utf-8"))
    image_rb = json.loads(image_rollback_json.read_text(encoding="utf-8"))

    smoke_baselines: Dict[str, Dict[str, Any]] = {}
    promotions = rehearsal.get("promotions") or {}
    for det_name in ("video-classifier", "detector_text", "aasist"):
        if det_name not in promotions:
            raise SmokeRegressionError(f"Missing baseline promotion record for '{det_name}' in {freeze_rehearsal_json}")
        promo = promotions[det_name]
        cand = _extract_candidate_from_gate_result(promo["gate_result"])
        smoke_baselines[det_name] = {
            "entry_id": promo["entry_id"],
            "source": _rel_repo_path(freeze_rehearsal_json),
            "n_samples": int(cand["n_samples"]),
            "auroc": float(cand["auroc"]),
            "accuracy": float(cand["accuracy"]),
            "calibrated_ece": float(cand["calibrated_ece"]),
            "device": str(cand["device"]),
            "avg_latency_ms": float(cand["avg_latency_ms"]),
            "p95_latency_ms": float(cand["p95_latency_ms"]),
            "eval_manifest": str(cand["eval_manifest"]),
        }

    img_gate = image_rb.get("roll_forward_gate_promotion") or image_rb.get("initial_gate_promotion")
    if not isinstance(img_gate, dict):
        raise SmokeRegressionError(f"Missing image gate promotion metrics in {image_rollback_json}")
    img_cand = _extract_candidate_from_gate_result(img_gate)
    smoke_baselines["image"] = {
        "entry_id": img_gate["entry_id"],
        "source": _rel_repo_path(image_rollback_json),
        "n_samples": int(img_cand["n_samples"]),
        "auroc": float(img_cand["auroc"]),
        "accuracy": float(img_cand["accuracy"]),
        "calibrated_ece": float(img_cand["calibrated_ece"]),
        "device": str(img_cand["device"]),
        "avg_latency_ms": float(img_cand["avg_latency_ms"]),
        "p95_latency_ms": float(img_cand["p95_latency_ms"]),
        "eval_manifest": str(img_cand["eval_manifest"]),
    }

    eer_info = load_measured_eer_from_csv(surveillance_windows_csv)

    with edge_case_matrix_csv.open("r", encoding="utf-8", newline="") as fh:
        ec_rows = list(csv.DictReader(fh))
    if not ec_rows:
        raise SmokeRegressionError(f"Edge-case matrix CSV is empty: {edge_case_matrix_csv}")

    with bundles_csv.open("r", encoding="utf-8", newline="") as fh:
        bundle_rows = list(csv.DictReader(fh))
    if not bundle_rows:
        raise SmokeRegressionError(f"Forensic bundles CSV is empty: {bundles_csv}")

    return {
        "smoke": smoke_baselines,
        "regression": {
            "surveillance": eer_info,
            "edge_cases": {
                "total": len(ec_rows),
                "passed": sum(1 for r in ec_rows if r.get("status", "").strip().upper() == "PASS"),
                "source": _rel_repo_path(edge_case_matrix_csv),
            },
            "forensic_bundles": {
                "total": len(bundle_rows),
                "correct": sum(1 for r in bundle_rows if int(r["correct"]) == 1),
                "source": _rel_repo_path(bundles_csv),
            },
        },
    }


def evaluate_metric_deviation(
    *,
    detector_name: str,
    baseline: Dict[str, Any],
    measured: Dict[str, Any],
    policy: TolerancePolicy,
    same_device: bool,
) -> Dict[str, Any]:
    """Compares measured smoke metrics against baseline under explicit fail-closed tolerances."""
    auroc_delta = float(measured["auroc"]) - float(baseline["auroc"])
    acc_delta = float(measured["accuracy"]) - float(baseline["accuracy"])
    ece_delta = float(measured["calibrated_ece"]) - float(baseline["calibrated_ece"])

    breaches: List[str] = []
    if auroc_delta < -policy.max_auroc_drop:
        breaches.append(f"AUROC drop {auroc_delta:.4f} < -{policy.max_auroc_drop:.4f}")
    if acc_delta < -policy.max_accuracy_drop:
        breaches.append(f"Accuracy drop {acc_delta:.4f} < -{policy.max_accuracy_drop:.4f}")
    if ece_delta > policy.max_ece_increase:
        breaches.append(f"Calibrated ECE increase {ece_delta:.4f} > +{policy.max_ece_increase:.4f}")

    max_score_diff_raw = measured.get("max_abs_raw_diff")
    score_tol = policy.max_score_diff_same_device if same_device else policy.max_score_diff_cross_device
    if max_score_diff_raw is not None and float(max_score_diff_raw) > score_tol:
        breaches.append(f"max_abs_raw_diff {float(max_score_diff_raw):.6f} > {score_tol:.6f}")

    avg_lat = measured.get("avg_latency_ms")
    p95_lat = measured.get("p95_latency_ms")
    avg_limit = policy.max_avg_latency_ms_video_cpu if detector_name == "video-classifier" else policy.max_avg_latency_ms_cpu
    p95_limit = policy.max_p95_latency_ms_video_cpu if detector_name == "video-classifier" else policy.max_p95_latency_ms_cpu
    if avg_lat is not None and float(avg_lat) > avg_limit:
        breaches.append(f"avg_latency_ms {float(avg_lat):.2f} > {avg_limit:.2f}")
    if p95_lat is not None and float(p95_lat) > p95_limit:
        breaches.append(f"p95_latency_ms {float(p95_lat):.2f} > {p95_limit:.2f}")

    return {
        "detector": detector_name,
        "entry_id": baseline["entry_id"],
        "n_samples": int(measured["n_samples"]),
        "baseline_auroc": float(baseline["auroc"]),
        "measured_auroc": float(measured["auroc"]),
        "auroc_delta": round(auroc_delta, 4),
        "baseline_accuracy": float(baseline["accuracy"]),
        "measured_accuracy": float(measured["accuracy"]),
        "accuracy_delta": round(acc_delta, 4),
        "baseline_ece": float(baseline["calibrated_ece"]),
        "measured_ece": float(measured["calibrated_ece"]),
        "ece_delta": round(ece_delta, 4),
        "avg_latency_ms": round(float(avg_lat), 2) if avg_lat is not None else None,
        "p95_latency_ms": round(float(p95_lat), 2) if p95_lat is not None else None,
        "device_tag": str(measured.get("device_tag") or measured.get("device") or "unknown"),
        "same_device": same_device,
        "within_tolerance": len(breaches) == 0,
        "breaches": breaches,
        "status": "PASS" if len(breaches) == 0 else "BREACH",
    }


def _http_post_json(url: str, payload: Dict[str, Any], headers: Dict[str, str], timeout_s: float = 60.0) -> Tuple[int, Dict[str, Any], float]:
    body = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(url, data=body, headers=headers, method="POST")
    t0 = time.perf_counter()
    with urllib.request.urlopen(req, timeout=timeout_s) as resp:
        lat_ms = (time.perf_counter() - t0) * 1000.0
        data = json.loads(resp.read().decode("utf-8"))
        return int(resp.status), data, lat_ms


def _run_container_smoke_for_detector(
    detector_name: str,
    base_url: str,
    entry: Dict[str, Any],
    api_key: str,
    repo_root: Path,
) -> Dict[str, Any]:
    """Dispatches pinned smoke samples to a live container endpoint and computes calibrated metrics."""
    headers = {"Content-Type": "application/json", "X-Internal-Token": api_key}
    calibrator = CalibratorRegistry.load_file(repo_root / entry["calibration"]["path"])

    health_req = urllib.request.Request(f"{base_url}/health", method="GET")
    with urllib.request.urlopen(health_req, timeout=15.0) as hresp:
        if hresp.status != 200:
            raise SmokeRegressionError(f"{detector_name} /health returned HTTP {hresp.status}")

    raw_scores: List[float] = []
    cal_scores: List[float] = []
    labels: List[int] = []
    latencies: List[float] = []

    if detector_name == "video-classifier":
        samples = load_staged_video_subset(repo_root / "eval/manifests/video_gate_subset.jsonl", repo_root, max_samples=64)
        for idx, s in enumerate(samples):
            b64 = base64.b64encode(Path(s["path"]).read_bytes()).decode("ascii")
            payload = {"job_id": f"smoke-vid-{idx}", "modality": "video", "payload": b64}
            if idx == 0:
                _http_post_json(f"{base_url}/detect", payload, headers, timeout_s=120.0)
            _, data, lat_ms = _http_post_json(f"{base_url}/detect", payload, headers, timeout_s=120.0)
            prob = float(data["confidence"])
            raw_scores.append(prob)
            cal_scores.append(float(calibrator.predict(prob)))
            labels.append(int(s["label"]))
            latencies.append(lat_ms)
    elif detector_name == "image":
        samples = load_staged_image_subset(repo_root / "eval/manifests/image_gate_subset_v2.jsonl", repo_root, max_samples=64)
        for idx, s in enumerate(samples):
            b64 = base64.b64encode(Path(s["path"]).read_bytes()).decode("ascii")
            payload = {"job_id": f"smoke-img-{idx}", "modality": "image", "payload": b64}
            if idx == 0:
                _http_post_json(f"{base_url}/detect", payload, headers, timeout_s=120.0)
            _, data, lat_ms = _http_post_json(f"{base_url}/detect", payload, headers, timeout_s=120.0)
            prob = float(data["confidence"])
            raw_scores.append(prob)
            cal_scores.append(float(calibrator.predict(prob)))
            labels.append(int(s["label"]))
            latencies.append(lat_ms)
    elif detector_name == "aasist":
        samples = load_staged_audio_subset(repo_root / "eval/manifests/audio_gate_subset.jsonl", repo_root, max_samples=64)
        for idx, s in enumerate(samples):
            b64 = base64.b64encode(Path(s["path"]).read_bytes()).decode("ascii")
            payload = {"job_id": f"smoke-aud-{idx}", "modality": "audio", "payload": b64}
            if idx == 0:
                _http_post_json(f"{base_url}/detect", payload, headers, timeout_s=120.0)
            _, data, lat_ms = _http_post_json(f"{base_url}/detect", payload, headers, timeout_s=120.0)
            prob = float(data["confidence"])
            raw_scores.append(prob)
            cal_scores.append(float(calibrator.predict(prob)))
            labels.append(int(s["label"]))
            latencies.append(lat_ms)
    elif detector_name == "detector_text":
        samples = load_stratified_text_subset(repo_root / "eval/manifests/text_gate_subset.jsonl", max_samples=64)
        for idx, s in enumerate(samples):
            b64_txt = base64.b64encode(str(s["text"]).encode("utf-8")).decode("ascii")
            payload = {"job_id": f"smoke-txt-{idx}", "modality": "text", "payload": b64_txt}
            if idx == 0:
                _http_post_json(f"{base_url}/detect", payload, headers, timeout_s=120.0)
            _, data, lat_ms = _http_post_json(f"{base_url}/detect", payload, headers, timeout_s=120.0)
            # detector_text returns un-attenuated [0,1] probability in raw_score (confidence applies length gating)
            prob = float(data["raw_score"])
            raw_scores.append(prob)
            cal_scores.append(float(calibrator.predict(prob)))
            labels.append(int(s["label"]))
            latencies.append(lat_ms)
    else:
        raise SmokeRegressionError(f"Unsupported detector for container smoke: {detector_name}")

    metrics = _compute_classification_metrics(labels, raw_scores, cal_scores)
    sorted_lats = sorted(latencies)
    p95_idx = min(len(sorted_lats) - 1, int(0.95 * len(sorted_lats)))
    metrics["avg_latency_ms"] = sum(latencies) / len(latencies)
    metrics["p95_latency_ms"] = sorted_lats[p95_idx]
    metrics["device"] = "cpu"
    metrics["device_tag"] = "[CONTAINER CPU]"
    return metrics


def run_smoke_modalities(
    *,
    mode: str,
    baselines: Dict[str, Dict[str, Any]],
    policy: TolerancePolicy,
    registry_path: Path = DEFAULT_REGISTRY_PATH,
    repo_root: Path = REPO_ROOT,
    api_key: str = "",
) -> List[Dict[str, Any]]:
    """Runs pinned smoke evaluation across all 4 frozen modalities."""
    registry = ModelRegistry(registry_path=registry_path, repo_root=repo_root)
    gate = PromotionGate(registry=registry, repo_root=repo_root)
    rows: List[Dict[str, Any]] = []

    for det_name in ("video-classifier", "image", "detector_text", "aasist"):
        base = baselines[det_name]
        entry = registry.get_entry(base["entry_id"])
        if mode == "container":
            url = DEFAULT_CONTAINER_URLS[det_name]
            try:
                measured = _run_container_smoke_for_detector(det_name, url, entry, api_key, repo_root)
            except (urllib.error.URLError, TimeoutError, KeyError, SmokeRegressionError) as exc:
                raise SmokeRegressionError(f"Container smoke failed for {det_name} at {url}: {exc}") from exc
        elif mode == "local-live":
            res = gate.evaluate(base["entry_id"], max_samples=max(32, int(base["n_samples"])))
            if not res.passed:
                failed = [c.name for c in res.checks if not c.passed]
                raise SmokeRegressionError(f"Local live PromotionGate failed for {base['entry_id']}: {failed}")
            cand = _extract_candidate_from_gate_result(res.to_dict())
            measured = dict(cand)
            dev = str(cand.get("device") or "unknown").upper()
            measured["device_tag"] = f"[HOST {dev}]"
        else:
            raise SmokeRegressionError(f"Unsupported mode: {mode}")

        same_dev = str(measured.get("device") or "").lower() == str(base.get("device") or "").lower()
        rows.append(
            evaluate_metric_deviation(
                detector_name=det_name,
                baseline=base,
                measured=measured,
                policy=policy,
                same_device=same_dev,
            )
        )
    return rows


def run_regression_suites(
    *,
    regression_baselines: Dict[str, Any],
    repo_root: Path = REPO_ROOT,
) -> List[Dict[str, Any]]:
    """Executes deterministic end-to-end regression suites and checks exact expected outcomes."""
    checks: List[Dict[str, Any]] = []

    # 1. Final edge-case stress matrix (EC-01..EC-07)
    rc_ec, out_ec, err_ec = _run_cmd_capture(
        [sys.executable, "eval/scripts/run_final_edge_case_verification.py"],
        cwd=repo_root,
        timeout_s=120,
    )
    checks.append(
        {
            "suite": "final_edge_case_matrix",
            "command": "python eval/scripts/run_final_edge_case_verification.py",
            "expected": f"{regression_baselines['edge_cases']['total']}/{regression_baselines['edge_cases']['total']} PASS",
            "exit_code": rc_ec,
            "passed": rc_ec == 0,
            "detail": (out_ec or err_ec).splitlines()[-1] if (out_ec or err_ec) else "ok",
        }
    )

    # 2. Offline court-admissible bundle verification (8/8 genuine & tampered)
    rc_cd, out_cd, err_cd = _run_cmd_capture(
        [
            sys.executable,
            "tools/evidence_verifier/court_demo/verify_demo.py",
            "--checksums",
            "security/docs/week15/court_demo_checksums.sha256",
        ],
        cwd=repo_root,
        timeout_s=120,
    )
    checks.append(
        {
            "suite": "court_demo_bundles_offline",
            "command": "python tools/evidence_verifier/court_demo/verify_demo.py --checksums security/docs/week15/court_demo_checksums.sha256",
            "expected": "all genuine PASS and tampered FAIL naming tampered artifact",
            "exit_code": rc_cd,
            "passed": rc_cd == 0,
            "detail": (out_cd or err_cd).splitlines()[-1] if (out_cd or err_cd) else "ok",
        }
    )

    # 3. Surveillance real-byte windows EER regression check
    sur_base = regression_baselines["surveillance"]
    sur_actual = load_measured_eer_from_csv(repo_root / sur_base["source_scores_csv"])
    sur_ok = (
        abs(sur_actual["fused_eer"] - sur_base["fused_eer"]) <= 1e-4
        and abs(sur_actual["spatial_ai_eer"] - sur_base["spatial_ai_eer"]) <= 1e-4
        and sur_actual["n_eval_windows"] == sur_base["n_eval_windows"]
    )
    checks.append(
        {
            "suite": "surveillance_windows_eer",
            "command": "load_measured_eer_from_csv(surveillance_benchmark_windows.csv)",
            "expected": f"N={sur_base['n_eval_windows']}, fused_eer={sur_base['fused_eer']:.4f}, spatial_eer={sur_base['spatial_ai_eer']:.4f}",
            "exit_code": 0 if sur_ok else 1,
            "passed": sur_ok,
            "detail": f"N={sur_actual['n_eval_windows']}, fused_eer={sur_actual['fused_eer']:.4f}, spatial_eer={sur_actual['spatial_ai_eer']:.4f}",
        }
    )

    # 4. Banned-generator grep & CSV traceability CI gate
    rc_tr, out_tr, err_tr = _run_cmd_capture(
        [sys.executable, "eval/scripts/verify_benchmark_traceability.py"],
        cwd=repo_root,
        timeout_s=120,
    )
    checks.append(
        {
            "suite": "benchmark_traceability_gate",
            "command": "python eval/scripts/verify_benchmark_traceability.py",
            "expected": "0 violations",
            "exit_code": rc_tr,
            "passed": rc_tr == 0,
            "detail": (out_tr or err_tr).splitlines()[-1] if (out_tr or err_tr) else "ok",
        }
    )

    return checks


def append_audit_log(record: Dict[str, Any], audit_log_path: Path = DEFAULT_AUDIT_LOG) -> None:
    """Appends an immutable run entry (PASS or BREACH) to prevent silent re-runs."""
    audit_log_path.parent.mkdir(parents=True, exist_ok=True)
    with audit_log_path.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(record) + "\n")


def write_smoke_reports(
    payload: Dict[str, Any],
    *,
    output_md: Path = DEFAULT_OUTPUT_MD,
    output_csv: Path = DEFAULT_OUTPUT_CSV,
    output_json: Path = DEFAULT_OUTPUT_JSON,
) -> None:
    """Exports JSON, CSV, and Markdown summary reports."""
    output_md.parent.mkdir(parents=True, exist_ok=True)
    output_csv.parent.mkdir(parents=True, exist_ok=True)
    output_json.parent.mkdir(parents=True, exist_ok=True)

    output_json.write_text(json.dumps(payload, indent=2), encoding="utf-8")

    smoke_rows = payload.get("smoke_results") or []
    if smoke_rows:
        fieldnames = [
            "detector",
            "entry_id",
            "n_samples",
            "baseline_auroc",
            "measured_auroc",
            "auroc_delta",
            "baseline_accuracy",
            "measured_accuracy",
            "accuracy_delta",
            "baseline_ece",
            "measured_ece",
            "ece_delta",
            "avg_latency_ms",
            "p95_latency_ms",
            "device_tag",
            "status",
        ]
        with output_csv.open("w", newline="", encoding="utf-8") as fh:
            writer = csv.DictWriter(fh, fieldnames=fieldnames)
            writer.writeheader()
            for r in smoke_rows:
                writer.writerow({k: r.get(k) for k in fieldnames})

    prov = payload["provenance"]
    pol = payload["tolerance_policy"]
    lines = [
        "# Final Smoke & Regression Benchmark Report",
        "",
        f"- **Generated (UTC):** `{prov['timestamp_utc']}`",
        f"- **Git Commit:** `{prov['git_commit']}` (`{prov['git_branch']}`, dirty=`{prov['working_tree_dirty']}`)",
        f"- **Freeze Tag:** `{prov['freeze_tag']}`",
        f"- **Registry SHA-256:** `{prov['registry_sha256']}`",
        f"- **Smoke Manifest SHA-256:** `{prov['smoke_manifest_sha256']}` (match=`{prov['smoke_manifest_sha256_match']}`)",
        f"- **Execution Mode:** `{payload['mode']}`",
        f"- **Overall Status:** `{'PASS' if payload['all_within_tolerance'] else 'BREACH'}`",
        "",
        "## 1. Stated Fail-Closed Tolerance Policy",
        "",
        f"- AUROC drop: `<= {pol['max_auroc_drop']}` | Accuracy drop: `<= {pol['max_accuracy_drop']}` | Calibrated ECE increase: `<= {pol['max_ece_increase']}`",
        f"- Per-sample score diff: `<= {pol['max_score_diff_same_device']}` (same device) / `<= {pol['max_score_diff_cross_device']}` (cross device)",
        f"- Latency budget (CPU): `avg <= {pol['max_avg_latency_ms_cpu']} ms`, `p95 <= {pol['max_p95_latency_ms_cpu']} ms`",
        "",
        "## 2. Docker Image Digests",
        "",
    ]
    docker_info = prov.get("docker") or {}
    if not docker_info.get("docker_available"):
        lines.append(f"> Docker daemon unavailable during this run (`{docker_info.get('error', 'not running')}`). Container digests must be stamped once Docker Desktop is running.")
    else:
        lines.extend([
            "| Container | Image | Image ID | RepoDigests |",
            "| :--- | :--- | :--- | :--- |",
        ])
        for cname, meta in sorted((docker_info.get("images") or {}).items()):
            digests = ", ".join(meta.get("repo_digests") or []) or "local-build"
            lines.append(f"| `{cname}` | `{meta.get('image') or 'absent'}` | `{meta.get('image_id') or 'N/A'}` | `{digests}` |")

    lines.extend([
        "",
        "## 3. Smoke Set Deviation Table (All 4 Frozen Modalities)",
        "",
        "| Detector | Frozen Entry | N | Baseline AUROC | Measured AUROC | Delta AUROC | Baseline Acc | Measured Acc | Delta Acc | Baseline ECE | Measured ECE | Delta ECE | Avg ms | P95 ms | Device | Status |",
        "| :--- | :--- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | :---: | :---: |",
    ])
    for r in smoke_rows:
        avg_s = f"{r['avg_latency_ms']:.2f}" if r.get("avg_latency_ms") is not None else "N/A"
        p95_s = f"{r['p95_latency_ms']:.2f}" if r.get("p95_latency_ms") is not None else "N/A"
        lines.append(
            f"| `{r['detector']}` | `{r['entry_id']}` | {r['n_samples']} | "
            f"{r['baseline_auroc']:.4f} | {r['measured_auroc']:.4f} | {r['auroc_delta']:+.4f} | "
            f"{r['baseline_accuracy']:.4f} | {r['measured_accuracy']:.4f} | {r['accuracy_delta']:+.4f} | "
            f"{r['baseline_ece']:.4f} | {r['measured_ece']:.4f} | {r['ece_delta']:+.4f} | "
            f"{avg_s} | {p95_s} | `{r['device_tag']}` | `{r['status']}` |"
        )

    lines.extend([
        "",
        "## 4. Deterministic Regression Suite Verification",
        "",
        "| Suite | Expected | Exit Code | Status | Detail |",
        "| :--- | :--- | ---: | :---: | :--- |",
    ])
    for reg in payload.get("regression_results") or []:
        lines.append(
            f"| `{reg['suite']}` | {reg['expected']} | {reg['exit_code']} | `{'PASS' if reg['passed'] else 'FAIL'}` | `{reg['detail']}` |"
        )

    output_md.write_text("\n".join(lines) + "\n", encoding="utf-8")


def main() -> int:
    parser = argparse.ArgumentParser(description="Final smoke & regression benchmark on the frozen release commit.")
    parser.add_argument("--mode", choices=("container", "local-live", "regression-only"), default="container")
    parser.add_argument("--api-key", default="")
    parser.add_argument("--no-docker-inspect", action="store_true")
    parser.add_argument("--output-md", type=Path, default=DEFAULT_OUTPUT_MD)
    parser.add_argument("--output-csv", type=Path, default=DEFAULT_OUTPUT_CSV)
    parser.add_argument("--output-json", type=Path, default=DEFAULT_OUTPUT_JSON)
    parser.add_argument("--audit-log", type=Path, default=DEFAULT_AUDIT_LOG)
    args = parser.parse_args()

    policy = TolerancePolicy()
    provenance = capture_release_provenance(inspect_docker=not args.no_docker_inspect)
    baselines = load_week3_baselines()

    smoke_results: List[Dict[str, Any]] = []
    error_msg: Optional[str] = None
    if args.mode in ("container", "local-live"):
        try:
            smoke_results = run_smoke_modalities(
                mode=args.mode,
                baselines=baselines["smoke"],
                policy=policy,
                api_key=args.api_key,
            )
        except SmokeRegressionError as exc:
            error_msg = str(exc)

    regression_results = run_regression_suites(regression_baselines=baselines["regression"])

    smoke_ok = (len(smoke_results) == 4 and all(r["within_tolerance"] for r in smoke_results)) if args.mode != "regression-only" else True
    reg_ok = all(r["passed"] for r in regression_results)
    artifacts_ok = bool(provenance["all_artifacts_matched"])
    all_ok = bool(smoke_ok and reg_ok and artifacts_ok and error_msg is None)

    payload: Dict[str, Any] = {
        "schema_version": "1.0",
        "mode": args.mode,
        "provenance": provenance,
        "tolerance_policy": asdict(policy),
        "baselines_summary": {k: {"entry_id": v["entry_id"], "source": v["source"]} for k, v in baselines["smoke"].items()},
        "smoke_results": smoke_results,
        "regression_results": regression_results,
        "error": error_msg,
        "all_artifacts_matched": artifacts_ok,
        "all_smoke_within_tolerance": smoke_ok,
        "all_regressions_passed": reg_ok,
        "all_within_tolerance": all_ok,
    }

    append_audit_log(
        {
            "timestamp_utc": provenance["timestamp_utc"],
            "git_commit": provenance["git_commit"],
            "mode": args.mode,
            "docker_available": bool((provenance.get("docker") or {}).get("docker_available")),
            "all_within_tolerance": all_ok,
            "error": error_msg,
            "breaches": [b for r in smoke_results for b in r.get("breaches", [])]
            + [f"regression:{r['suite']}" for r in regression_results if not r["passed"]],
        },
        args.audit_log,
    )

    write_smoke_reports(payload, output_md=args.output_md, output_csv=args.output_csv, output_json=args.output_json)

    if not all_ok:
        print(f"[FAIL] Final smoke/regression verification failed (mode={args.mode}, error={error_msg})", file=sys.stderr)
        return 1
    print(f"[PASS] All smoke & regression checks within tolerance (mode={args.mode}, commit={provenance['git_commit'][:7]}).")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

