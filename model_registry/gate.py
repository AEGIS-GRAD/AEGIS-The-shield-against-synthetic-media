"""Automatic fail-closed Promotion Gate for AEGIS detector checkpoints."""

from __future__ import annotations

import base64
import copy
import csv
import gc
import importlib
import json
import math
import os
import random
import sys
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor, TimeoutError as FuturesTimeoutError
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Dict, Iterator, List, Optional, Tuple

import jsonschema
import numpy as np
import psutil
from fastapi.testclient import TestClient

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from capability_manifests.Schema import DETECTOR_MANIFEST_SCHEMA  # noqa: E402
from debate.calibration import CalibratorRegistry  # noqa: E402
from model_registry.registry import ModelRegistry, RegistryFrozenError  # noqa: E402
from security.supply_chain.model_integrity import (  # noqa: E402
    ModelIntegrityError,
    load_weights_manifest,
    verify_file_sha256,
)

SCHEMA_DIR = REPO_ROOT / "shared" / "json-api-contracts-schema"


class GateEvaluationError(RuntimeError):
    """Base fail-closed error raised during live gate evaluation."""


class MissingEvaluatorError(GateEvaluationError):
    """Raised when no live evaluator is registered for the target detector."""


class MissingEvalDataError(GateEvaluationError):
    """Raised when evaluation manifest or staged media samples are missing or invalid."""


class GateTimeoutError(GateEvaluationError):
    """Raised when live evaluation exceeds its configured timeout budget."""


@dataclass
class GateCheckResult:
    name: str
    passed: bool
    summary: str
    details: Dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "name": self.name,
            "passed": self.passed,
            "summary": self.summary,
            "details": self.details,
        }


@dataclass
class GateResult:
    entry_id: str
    detector_name: str
    passed: bool
    checks: List[GateCheckResult] = field(default_factory=list)
    measured_metrics: Dict[str, Any] = field(default_factory=dict)
    baseline_metrics: Optional[Dict[str, Any]] = None
    updated_manifest: Optional[Dict[str, Any]] = None

    def to_dict(self) -> Dict[str, Any]:
        return {
            "entry_id": self.entry_id,
            "detector_name": self.detector_name,
            "passed": self.passed,
            "checks": [c.to_dict() for c in self.checks],
            "measured_metrics": self.measured_metrics,
            "baseline_metrics": self.baseline_metrics,
            "summary": {
                "passed_checks": sum(1 for c in self.checks if c.passed),
                "total_checks": len(self.checks),
                "failed_checks": [c.name for c in self.checks if not c.passed],
                "auroc": self.measured_metrics.get("auroc"),
                "accuracy": self.measured_metrics.get("accuracy"),
                "avg_latency_ms": self.measured_metrics.get("avg_latency_ms"),
                "p95_latency_ms": self.measured_metrics.get("p95_latency_ms"),
                "device": self.measured_metrics.get("device"),
            },
        }


_TEXT_DETECTOR_CACHE: Optional[Dict[str, Any]] = None


def _get_text_detector_modules(detector_dir: Path) -> Dict[str, Any]:
    """Loads and caches detector_text modules once to prevent duplicate Prometheus registration."""
    global _TEXT_DETECTOR_CACHE
    if _TEXT_DETECTOR_CACHE is not None:
        return _TEXT_DETECTOR_CACHE

    dir_str = str(detector_dir)
    if dir_str in sys.path:
        sys.path.remove(dir_str)
    sys.path.insert(0, dir_str)

    # Clear only non-prometheus colliding modules from other services if any
    for mod in (
        "app",
        "config",
        "schemas",
        "chunking",
        "desklib_model",
        "desklib_runner",
        "evidence",
        "stylometry",
        "perplexity",
        "binoculars",
    ):
        existing = sys.modules.get(mod)
        mod_file = getattr(existing, "__file__", "") or ""
        if existing is not None and str(detector_dir) not in mod_file:
            sys.modules.pop(mod, None)

    from app import ServiceRuntime, create_app
    from chunking import ChunkAggregationResult
    from config import TextDetectorConfig
    from desklib_runner import DesklibRunner

    _TEXT_DETECTOR_CACHE = {
        "ServiceRuntime": ServiceRuntime,
        "create_app": create_app,
        "ChunkAggregationResult": ChunkAggregationResult,
        "TextDetectorConfig": TextDetectorConfig,
        "DesklibRunner": DesklibRunner,
    }
    return _TEXT_DETECTOR_CACHE


_VIDEO_DETECTOR_CACHE: Optional[Dict[str, Any]] = None


def _get_video_detector_modules(detector_dir: Path) -> Dict[str, Any]:
    """Loads and caches video-classifier modules once to prevent duplicate Prometheus registration."""
    global _VIDEO_DETECTOR_CACHE
    if _VIDEO_DETECTOR_CACHE is not None:
        return _VIDEO_DETECTOR_CACHE

    dir_str = str(detector_dir)
    if dir_str in sys.path:
        sys.path.remove(dir_str)
    sys.path.insert(0, dir_str)

    # Clear colliding non-prometheus modules from other services if any
    for mod in ("main", "infer", "preprocess"):
        existing = sys.modules.get(mod)
        mod_file = getattr(existing, "__file__", "") or ""
        if existing is not None and str(detector_dir) not in mod_file:
            sys.modules.pop(mod, None)

    import infer as vc_infer
    import main as vc_main
    import preprocess as vc_preprocess

    _VIDEO_DETECTOR_CACHE = {
        "main": vc_main,
        "infer": vc_infer,
        "preprocess": vc_preprocess,
    }
    return _VIDEO_DETECTOR_CACHE


_AASIST_DETECTOR_CACHE: Optional[Dict[str, Any]] = None


def _get_aasist_detector_modules(detector_dir: Path) -> Dict[str, Any]:
    """Loads and caches AASIST audio detector modules once."""
    global _AASIST_DETECTOR_CACHE
    if _AASIST_DETECTOR_CACHE is not None:
        return _AASIST_DETECTOR_CACHE

    dir_str = str(detector_dir)
    if dir_str in sys.path:
        sys.path.remove(dir_str)
    sys.path.insert(0, dir_str)

    for mod in (
        "app",
        "schemas",
        "preprocessing",
        "class_mapping",
        "vad_filter",
        "models",
        "models.AASIST",
    ):
        existing = sys.modules.get(mod)
        mod_file = getattr(existing, "__file__", "") or ""
        if existing is not None and str(detector_dir) not in mod_file:
            sys.modules.pop(mod, None)

    import app as aasist_app
    import class_mapping as aasist_class_mapping
    import preprocessing as aasist_preprocessing
    from models.AASIST import Model as AasistModel

    _AASIST_DETECTOR_CACHE = {
        "app": aasist_app,
        "class_mapping": aasist_class_mapping,
        "preprocessing": aasist_preprocessing,
        "Model": AasistModel,
    }
    return _AASIST_DETECTOR_CACHE


_IMAGE_DETECTOR_CACHE: Optional[Dict[str, Any]] = None


def _get_image_detector_modules(detector_dir: Path) -> Dict[str, Any]:
    """Loads and caches Community Forensics image detector modules once."""
    global _IMAGE_DETECTOR_CACHE
    if _IMAGE_DETECTOR_CACHE is not None:
        return _IMAGE_DETECTOR_CACHE

    dir_str = str(detector_dir)
    if dir_str in sys.path:
        sys.path.remove(dir_str)
    sys.path.insert(0, dir_str)

    for mod in (
        "app",
        "schemas",
        "models",
        "models.loader",
        "evidence",
        "evidence.frequency_check",
        "evidence.exif_check",
    ):
        existing = sys.modules.get(mod)
        mod_file = getattr(existing, "__file__", "") or ""
        if existing is not None and str(detector_dir) not in mod_file:
            sys.modules.pop(mod, None)

    import app as image_app
    import models.loader as image_loader

    _IMAGE_DETECTOR_CACHE = {
        "app": image_app,
        "loader": image_loader,
    }
    return _IMAGE_DETECTOR_CACHE


def load_staged_audio_subset(
    manifest_path: Path,
    repo_root: Path,
    max_samples: int = 16,
    seed: int = 42,
) -> List[Dict[str, Any]]:
    """Loads and verifies a deterministic stratified subset of staged audio clips."""
    if not manifest_path.is_file():
        raise MissingEvalDataError(f"Audio eval manifest not found: {manifest_path}")

    raw_rows: List[Dict[str, Any]] = []
    suffix = manifest_path.suffix.lower()
    if suffix == ".jsonl":
        with manifest_path.open("r", encoding="utf-8") as handle:
            for line in handle:
                raw = line.strip()
                if raw:
                    raw_rows.append(json.loads(raw))
    elif suffix == ".csv":
        with manifest_path.open("r", encoding="utf-8", newline="") as handle:
            for row in csv.DictReader(handle):
                raw_rows.append(dict(row))
    else:
        raise MissingEvalDataError(f"Unsupported audio manifest format: {manifest_path}")

    if not raw_rows:
        raise MissingEvalDataError(f"Audio eval manifest is empty: {manifest_path}")

    real_rows: List[Dict[str, Any]] = []
    fake_rows: List[Dict[str, Any]] = []
    for idx, rec in enumerate(raw_rows):
        rel_or_abs = str(rec.get("path") or "").strip()
        if not rel_or_abs and rec.get("filename"):
            clip_path = manifest_path.parent / str(rec["filename"]).strip()
            try:
                rel_or_abs = str(clip_path.resolve().relative_to(repo_root.resolve())).replace("\\", "/")
            except ValueError:
                rel_or_abs = str(clip_path)
        else:
            clip_path = Path(rel_or_abs)
            if not clip_path.is_absolute():
                clip_path = repo_root / clip_path

        if not rel_or_abs or "label" not in rec:
            raise MissingEvalDataError(f"Malformed audio manifest record at index {idx}: {rec}")
        if not clip_path.is_file():
            raise MissingEvalDataError(f"Staged audio clip missing on disk: {clip_path}")

        expected_sha = rec.get("sha256")
        if expected_sha:
            try:
                verify_file_sha256(clip_path, str(expected_sha))
            except ModelIntegrityError as exc:
                raise MissingEvalDataError(f"Staged audio clip hash mismatch: {exc}") from exc

        raw_label = str(rec["label"]).strip().lower()
        if raw_label in ("0", "real", "bonafide", "authentic", "human"):
            label = 0
        elif raw_label in ("1", "fake", "spoof", "synthetic"):
            label = 1
        else:
            label = int(rec["label"])

        item = {
            "sample_id": str(rec.get("sample_id") or rec.get("audio_id") or clip_path.stem),
            "path": str(clip_path),
            "rel_path": rel_or_abs,
            "label": label,
        }
        (real_rows if label == 0 else fake_rows).append(item)

    if not real_rows or not fake_rows:
        raise MissingEvalDataError(
            "Staged audio subset must contain at least one bonafide (0) and one spoof (1) clip."
        )

    rng = random.Random(seed)
    rng.shuffle(real_rows)
    rng.shuffle(fake_rows)
    n_real = max(1, min(len(real_rows), max_samples // 2))
    n_fake = max(1, min(len(fake_rows), max_samples - n_real))
    selected = real_rows[:n_real] + fake_rows[:n_fake]
    if len(selected) < max_samples:
        rem = real_rows[n_real:] + fake_rows[n_fake:]
        selected.extend(rem[: max_samples - len(selected)])
    return selected[:max_samples]


def load_staged_image_subset(
    manifest_path: Path,
    repo_root: Path,
    max_samples: int = 16,
    seed: int = 42,
) -> List[Dict[str, Any]]:
    """Loads and verifies a deterministic stratified subset of staged images."""
    if not manifest_path.is_file():
        raise MissingEvalDataError(f"Image eval manifest not found: {manifest_path}")

    raw_rows: List[Dict[str, Any]] = []
    suffix = manifest_path.suffix.lower()
    if suffix == ".jsonl":
        with manifest_path.open("r", encoding="utf-8") as handle:
            for line in handle:
                raw = line.strip()
                if raw:
                    raw_rows.append(json.loads(raw))
    elif suffix == ".csv":
        with manifest_path.open("r", encoding="utf-8", newline="") as handle:
            for row in csv.DictReader(handle):
                raw_rows.append(dict(row))
    else:
        raise MissingEvalDataError(f"Unsupported image manifest format: {manifest_path}")

    if not raw_rows:
        raise MissingEvalDataError(f"Image eval manifest is empty: {manifest_path}")

    real_rows: List[Dict[str, Any]] = []
    fake_rows: List[Dict[str, Any]] = []
    for idx, rec in enumerate(raw_rows):
        rel_or_abs = str(rec.get("path") or "").strip()
        if not rel_or_abs or "label" not in rec:
            raise MissingEvalDataError(f"Malformed image manifest record at index {idx}: {rec}")
        img_path = Path(rel_or_abs)
        if not img_path.is_absolute():
            img_path = repo_root / img_path
        if not img_path.is_file():
            raise MissingEvalDataError(f"Staged image missing on disk: {img_path}")

        expected_sha = rec.get("sha256")
        if expected_sha:
            try:
                verify_file_sha256(img_path, str(expected_sha))
            except ModelIntegrityError as exc:
                raise MissingEvalDataError(f"Staged image hash mismatch: {exc}") from exc

        raw_label = str(rec["label"]).strip().lower()
        if raw_label in ("0", "real", "authentic", "human"):
            label = 0
        elif raw_label in ("1", "fake", "synthetic", "ai"):
            label = 1
        else:
            label = int(rec["label"])

        item = {
            "sample_id": str(rec.get("sample_id") or rec.get("image_id") or img_path.stem),
            "path": str(img_path),
            "rel_path": rel_or_abs,
            "label": label,
        }
        (real_rows if label == 0 else fake_rows).append(item)

    if not real_rows or not fake_rows:
        raise MissingEvalDataError(
            "Staged image subset must contain at least one real (0) and one fake (1) image."
        )

    rng = random.Random(seed)
    rng.shuffle(real_rows)
    rng.shuffle(fake_rows)
    n_real = max(1, min(len(real_rows), max_samples // 2))
    n_fake = max(1, min(len(fake_rows), max_samples - n_real))
    selected = real_rows[:n_real] + fake_rows[:n_fake]
    if len(selected) < max_samples:
        rem = real_rows[n_real:] + fake_rows[n_fake:]
        selected.extend(rem[: max_samples - len(selected)])
    return selected[:max_samples]


def load_staged_video_subset(
    manifest_path: Path,
    repo_root: Path,
    max_samples: int = 16,
    seed: int = 42,
) -> List[Dict[str, Any]]:
    """Loads and verifies a deterministic stratified subset of staged video clips."""
    if not manifest_path.is_file():
        raise MissingEvalDataError(f"Video eval manifest not found: {manifest_path}")

    raw_rows: List[Dict[str, Any]] = []
    suffix = manifest_path.suffix.lower()
    if suffix == ".jsonl":
        with manifest_path.open("r", encoding="utf-8") as handle:
            for line in handle:
                raw = line.strip()
                if not raw:
                    continue
                raw_rows.append(json.loads(raw))
    elif suffix == ".csv":
        with manifest_path.open("r", encoding="utf-8", newline="") as handle:
            for row in csv.DictReader(handle):
                raw_rows.append(dict(row))
    else:
        raise MissingEvalDataError(f"Unsupported video manifest format: {manifest_path}")

    if not raw_rows:
        raise MissingEvalDataError(f"Video eval manifest is empty: {manifest_path}")

    real_rows: List[Dict[str, Any]] = []
    fake_rows: List[Dict[str, Any]] = []

    for idx, rec in enumerate(raw_rows):
        rel_or_abs = str(rec.get("path", "")).strip()
        if not rel_or_abs or "label" not in rec:
            raise MissingEvalDataError(f"Malformed video manifest record at index {idx}: {rec}")

        clip_path = Path(rel_or_abs)
        if not clip_path.is_absolute():
            clip_path = repo_root / clip_path
        if not clip_path.is_file():
            raise MissingEvalDataError(f"Staged video clip missing on disk: {clip_path}")

        expected_sha = rec.get("sha256")
        if expected_sha:
            try:
                verify_file_sha256(clip_path, str(expected_sha))
            except ModelIntegrityError as exc:
                raise MissingEvalDataError(f"Staged video clip hash mismatch: {exc}") from exc

        label = int(rec["label"])
        item = {
            "video_id": str(rec.get("video_id") or clip_path.stem),
            "path": str(clip_path),
            "rel_path": rel_or_abs,
            "label": label,
        }
        if label == 0:
            real_rows.append(item)
        else:
            fake_rows.append(item)

    if not real_rows or not fake_rows:
        raise MissingEvalDataError(
            "Staged video subset must contain at least one real (0) and one fake (1) clip."
        )

    rng = random.Random(seed)
    rng.shuffle(real_rows)
    rng.shuffle(fake_rows)

    n_real = max(1, min(len(real_rows), max_samples // 2))
    n_fake = max(1, min(len(fake_rows), max_samples - n_real))
    # Backfill if one class has fewer items
    selected = real_rows[:n_real] + fake_rows[:n_fake]
    if len(selected) < max_samples:
        rem = [r for r in real_rows[n_real:] + fake_rows[n_fake:]]
        selected.extend(rem[: max_samples - len(selected)])
    return selected[:max_samples]


def _compute_ece_10bin(probs: List[float], labels: List[int]) -> float:
    if not probs:
        return 0.0
    p = np.asarray(probs, dtype=np.float64)
    y = np.asarray(labels, dtype=np.float64)
    edges = np.linspace(0.0, 1.0, 11)
    ece = 0.0
    n = len(p)
    for i in range(10):
        lo, hi = edges[i], edges[i + 1]
        mask = (p >= lo) & (p <= hi) if i == 9 else (p >= lo) & (p < hi)
        cnt = int(np.sum(mask))
        if cnt > 0:
            ece += (cnt / n) * abs(float(np.mean(y[mask])) - float(np.mean(p[mask])))
    return round(float(ece), 4)


def _tpr_at_1pct_fpr(y_true: List[int], y_score: List[float]) -> float:
    from sklearn.metrics import roc_curve

    if len(set(y_true)) < 2:
        return 0.0
    fpr, tpr, _ = roc_curve(y_true, y_score)
    idx = 0
    for i, val in enumerate(fpr):
        if val <= 0.01:
            idx = i
        else:
            break
    return round(float(tpr[idx]), 4)


def _compute_classification_metrics(
    y_true: List[int],
    raw_probs: List[float],
    calibrated_probs: List[float],
) -> Dict[str, Any]:
    from sklearn.metrics import precision_recall_fscore_support, roc_auc_score

    preds = [1 if s >= 0.5 else 0 for s in raw_probs]
    acc = sum(int(p == y) for p, y in zip(preds, y_true)) / max(1, len(y_true))
    if len(set(y_true)) >= 2:
        auroc = float(roc_auc_score(y_true, raw_probs))
        cal_auroc = float(roc_auc_score(y_true, calibrated_probs))
        prec, rec, f1, _ = precision_recall_fscore_support(
            y_true, preds, average="binary", zero_division=0
        )
        tpr_1pct = _tpr_at_1pct_fpr(y_true, raw_probs)
    else:
        auroc = 0.0
        cal_auroc = 0.0
        prec = rec = f1 = 0.0
        tpr_1pct = 0.0

    return {
        "n_samples": len(y_true),
        "auroc": round(auroc, 4),
        "calibrated_auroc": round(cal_auroc, 4),
        "accuracy": round(float(acc), 4),
        "precision": round(float(prec), 4),
        "recall": round(float(rec), 4),
        "f1": round(float(f1), 4),
        "tpr_at_1pct_fpr": tpr_1pct,
        "uncalibrated_ece": _compute_ece_10bin(raw_probs, y_true),
        "calibrated_ece": _compute_ece_10bin(calibrated_probs, y_true),
    }


def load_stratified_text_subset(
    manifest_path: Path,
    max_samples: int = 16,
    seed: int = 42,
) -> List[Dict[str, Any]]:
    """Loads a deterministic stratified subset covering human, clean AI, and paraphrased AI."""
    if not manifest_path.is_file():
        raise FileNotFoundError(f"Text eval manifest not found: {manifest_path}")

    human_rows: List[Dict[str, Any]] = []
    ai_clean_rows: List[Dict[str, Any]] = []
    ai_para_rows: List[Dict[str, Any]] = []

    with manifest_path.open("r", encoding="utf-8") as handle:
        for line in handle:
            raw = line.strip()
            if not raw:
                continue
            rec = json.loads(raw)
            wc = int(rec.get("word_count") or len(rec.get("text", "").split()))
            if wc < 40:
                continue
            if int(rec["label"]) == 0:
                human_rows.append(rec)
            elif bool(rec.get("paraphrased")):
                ai_para_rows.append(rec)
            else:
                ai_clean_rows.append(rec)

    rng = random.Random(seed)
    rng.shuffle(human_rows)
    rng.shuffle(ai_clean_rows)
    rng.shuffle(ai_para_rows)

    n_human = max(2, max_samples // 2)
    n_ai_total = max(2, max_samples - n_human)
    n_ai_para = min(len(ai_para_rows), max(1, n_ai_total // 2))
    n_ai_clean = min(len(ai_clean_rows), n_ai_total - n_ai_para)

    selected = (
        human_rows[: min(len(human_rows), n_human)]
        + ai_clean_rows[:n_ai_clean]
        + ai_para_rows[:n_ai_para]
    )
    return selected[:max_samples]


class _ContractStubPerplexity:
    def is_loaded(self) -> bool:
        return False


class _ContractStubDesklib:
    def __init__(self, chunk_agg_cls: Any, prob: float = 0.88) -> None:
        self._chunk_agg_cls = chunk_agg_cls
        self.prob = prob
        self.device = "cpu"

    def is_loaded(self) -> bool:
        return True

    def load(self, device: Optional[str] = None) -> None:
        return None

    def score_text(
        self,
        text: str,
        chunk_tokens: int = 510,
        overlap: int = 64,
        max_chunks: int = 32,
        spread_threshold: float = 0.35,
    ) -> Any:
        return self._chunk_agg_cls(
            raw_probability=self.prob,
            mean_logit=1.45,
            chunk_scores=(self.prob,),
            chunk_token_counts=(120,),
            total_tokens=180,
            chunk_count=1,
            sampled_from_chunks=1,
            chunk_spread=0.0,
            disagreement=False,
        )


class PromotionGate:
    """Runs automated integrity, schema/contract, regression, and budget checks."""

    def __init__(
        self,
        registry: ModelRegistry,
        repo_root: Optional[Path] = None,
        contract_checker: Optional[Callable[[Dict[str, Any]], Tuple[bool, str, Dict[str, Any]]]] = None,
        evaluator_fn: Optional[Callable[[Dict[str, Any], Optional[Dict[str, Any]]], Dict[str, Any]]] = None,
        eval_timeout_s: float = 120.0,
    ) -> None:
        self.registry = registry
        self.repo_root = Path(repo_root) if repo_root else registry.repo_root
        self.contract_checker = contract_checker
        self.evaluator_fn = evaluator_fn
        self.eval_timeout_s = float(eval_timeout_s)

    def _run_with_timeout(
        self,
        fn: Callable[[], Any],
        timeout_s: Optional[float],
        label: str,
    ) -> Any:
        """Executes a synchronous evaluator callable under a strict non-blocking wall-clock timeout."""
        eff_timeout = self.eval_timeout_s if timeout_s is None else float(timeout_s)
        if eff_timeout <= 0.0:
            raise GateTimeoutError(f"{label} timed out (invalid timeout_s={eff_timeout})")

        executor = ThreadPoolExecutor(max_workers=1)
        future = executor.submit(fn)
        try:
            return future.result(timeout=eff_timeout)
        except FuturesTimeoutError as exc:
            future.cancel()
            executor.shutdown(wait=False, cancel_futures=True)
            raise GateTimeoutError(
                f"{label} exceeded evaluation timeout of {eff_timeout:.2f}s"
            ) from exc
        finally:
            executor.shutdown(wait=False, cancel_futures=True)

    def _resolve(self, rel_or_abs: str) -> Path:
        p = Path(rel_or_abs)
        return p if p.is_absolute() else (self.repo_root / p)

    # ------------------------------------------------------------------
    # Gate 1: Integrity & Calibration
    # ------------------------------------------------------------------
    def _check_integrity(self, entry: Dict[str, Any]) -> GateCheckResult:
        ckpt = entry["checkpoint"]
        cal = entry["calibration"]
        issues: List[str] = []
        details: Dict[str, Any] = {}

        weights_artifacts: Dict[str, Any] = {}
        if self.registry.weights_manifest_path.is_file():
            try:
                weights_artifacts = load_weights_manifest(self.registry.weights_manifest_path)
            except ModelIntegrityError as exc:
                issues.append(str(exc))

        ckpt_rel = ckpt["path"]
        ckpt_path = self._resolve(ckpt_rel)
        if not ckpt_path.is_file():
            issues.append(f"Checkpoint file missing on disk: {ckpt_path}")
        else:
            try:
                digest = verify_file_sha256(ckpt_path, ckpt["sha256"])
                details["checkpoint_sha256"] = digest
            except ModelIntegrityError as exc:
                issues.append(str(exc))

        if ckpt_rel in weights_artifacts:
            if weights_artifacts[ckpt_rel]["sha256"] != ckpt["sha256"]:
                issues.append(
                    f"Checkpoint SHA-256 differs from weights_sha256.json for {ckpt_rel}"
                )

        adapter_rel = ckpt.get("adapter_path")
        if adapter_rel:
            adapter_path = self._resolve(adapter_rel)
            if not adapter_path.is_file():
                issues.append(f"Adapter file missing on disk: {adapter_path}")
            elif ckpt.get("adapter_sha256"):
                try:
                    ad_digest = verify_file_sha256(adapter_path, ckpt["adapter_sha256"])
                    details["adapter_sha256"] = ad_digest
                except ModelIntegrityError as exc:
                    issues.append(str(exc))
            if adapter_rel in weights_artifacts and ckpt.get("adapter_sha256"):
                if weights_artifacts[adapter_rel]["sha256"] != ckpt["adapter_sha256"]:
                    issues.append(
                        f"Adapter SHA-256 differs from weights_sha256.json for {adapter_rel}"
                    )

        cal_path = self._resolve(cal["path"])
        if not cal_path.is_file():
            issues.append(f"Calibration file missing on disk: {cal_path}")
        else:
            try:
                cal_digest = verify_file_sha256(cal_path, cal["sha256"])
                loaded_cal = CalibratorRegistry.load_file(cal_path)
                if loaded_cal.is_placeholder_synthetic:
                    issues.append(
                        f"Calibration artifact '{cal['path']}' is a synthetic placeholder; "
                        "promote only with a real held-out calibrator."
                    )
                probe = loaded_cal.predict(0.5)
                if not (0.0 <= probe <= 1.0):
                    issues.append(f"Calibration sanity probe out of [0,1]: {probe}")
                details["calibration_sha256"] = cal_digest
                details["calibration_probe_0.5"] = round(float(probe), 4)
                details["calibrator_version"] = loaded_cal.calibrator_version
            except Exception as exc:
                issues.append(f"Calibration check failed: {exc}")

        sig_rel = cal.get("signal_calibration_path")
        if sig_rel:
            sig_path = self._resolve(sig_rel)
            if not sig_path.is_file():
                issues.append(f"Signal calibration file missing: {sig_path}")
            else:
                try:
                    json.loads(sig_path.read_text(encoding="utf-8"))
                    if cal.get("signal_calibration_sha256"):
                        verify_file_sha256(sig_path, cal["signal_calibration_sha256"])
                except Exception as exc:
                    issues.append(f"Signal calibration invalid: {exc}")

        passed = len(issues) == 0
        summary = (
            "All checkpoint, adapter, and calibration hashes verified."
            if passed
            else "; ".join(issues)
        )
        details["issues"] = issues
        return GateCheckResult("integrity_and_calibration", passed, summary, details)

    # ------------------------------------------------------------------
    # Gate 2: Schema & API Contract Tests
    # ------------------------------------------------------------------
    def _check_schema_and_contract(self, entry: Dict[str, Any]) -> GateCheckResult:
        if self.contract_checker is not None:
            ok, msg, details = self.contract_checker(entry)
            return GateCheckResult("schema_and_contract_tests", ok, msg, details)

        issues: List[str] = []
        details: Dict[str, Any] = {}

        manifest_path = self._resolve(entry["manifest_path"])
        if not manifest_path.is_file():
            return GateCheckResult(
                "schema_and_contract_tests",
                False,
                f"Manifest not found: {manifest_path}",
                {},
            )
        try:
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
            jsonschema.validate(instance=manifest, schema=DETECTOR_MANIFEST_SCHEMA)
            details["manifest_schema_valid"] = True
        except Exception as exc:
            issues.append(f"Capability manifest schema validation failed: {exc}")

        req_schema_path = self.repo_root / "shared" / "json-api-contracts-schema" / "detector_request.schema.json"
        resp_schema_path = self.repo_root / "shared" / "json-api-contracts-schema" / "detector_response.schema.json"
        if not req_schema_path.is_file() or not resp_schema_path.is_file():
            req_schema_path = SCHEMA_DIR / "detector_request.schema.json"
            resp_schema_path = SCHEMA_DIR / "detector_response.schema.json"
        req_schema = json.loads(req_schema_path.read_text(encoding="utf-8"))
        resp_schema = json.loads(resp_schema_path.read_text(encoding="utf-8"))

        if entry["detector_name"] == "detector_text":
            try:
                detector_dir = self.repo_root / "detectors" / "text-detector"
                if not (detector_dir / "app.py").is_file():
                    detector_dir = REPO_ROOT / "detectors" / "text-detector"
                td_mods = _get_text_detector_modules(detector_dir)
                ServiceRuntime = td_mods["ServiceRuntime"]
                create_app = td_mods["create_app"]
                TextDetectorConfig = td_mods["TextDetectorConfig"]
                ChunkAggregationResult = td_mods["ChunkAggregationResult"]

                load_cfg = entry["checkpoint"].get("load_config", {})
                cfg = TextDetectorConfig(
                    use_finetuned=bool(load_cfg.get("use_finetuned", False)),
                    lora_dir=str(load_cfg.get("lora_dir", "")),
                    enable_ppl=False,
                    enable_binoculars=False,
                    preload_models=False,
                    internal_api_key="",
                )
                runtime = ServiceRuntime(
                    config=cfg,
                    desklib=_ContractStubDesklib(ChunkAggregationResult, prob=0.87),
                    perplexity=None,
                    binoculars=None,
                )
                client = TestClient(create_app(runtime=runtime))
                with client:
                    h_resp = client.get("/health")
                    if h_resp.status_code != 200:
                        issues.append(f"/health returned HTTP {h_resp.status_code}")
                    else:
                        h_body = h_resp.json()
                        details["health_model_version"] = h_body.get("model_version")
                        if h_body.get("model_version") != entry["model_version"]:
                            issues.append(
                                f"Health model_version {h_body.get('model_version')!r} != {entry['model_version']!r}"
                            )

                    long_text = " ".join(["forensic verification pipeline benchmark"] * 45)
                    req_obj = {
                        "job_id": "gate-contract-long",
                        "modality": "text",
                        "payload": base64.b64encode(long_text.encode("utf-8")).decode("ascii"),
                    }
                    jsonschema.validate(instance=req_obj, schema=req_schema)
                    d_resp = client.post("/detect", json=req_obj)
                    if d_resp.status_code != 200:
                        issues.append(f"/detect long text returned HTTP {d_resp.status_code}")
                    else:
                        d_body = d_resp.json()
                        jsonschema.validate(instance=d_body, schema=resp_schema)
                        details["detect_long_status"] = d_body.get("status")

                    short_text = "too short sample text"
                    s_req = {
                        "job_id": "gate-contract-short",
                        "modality": "text",
                        "payload": base64.b64encode(short_text.encode("utf-8")).decode("ascii"),
                    }
                    jsonschema.validate(instance=s_req, schema=req_schema)
                    s_resp = client.post("/detect", json=s_req)
                    if s_resp.status_code != 200:
                        issues.append(f"/detect short text returned HTTP {s_resp.status_code}")
                    else:
                        s_body = s_resp.json()
                        jsonschema.validate(instance=s_body, schema=resp_schema)
                        if s_body.get("status") != "not_applicable":
                            issues.append(
                                f"Short text expected status='not_applicable', got {s_body.get('status')!r}"
                            )
                        details["detect_short_status"] = s_body.get("status")
            except Exception as exc:
                issues.append(f"Text contract test failed: {exc}")
        elif entry["detector_name"] == "video-classifier":
            try:
                import cv2
                import torch
                import torch.nn as nn

                detector_dir = self.repo_root / "detectors" / "video-classifier"
                if not (detector_dir / "main.py").is_file():
                    detector_dir = REPO_ROOT / "detectors" / "video-classifier"
                vc_mods = _get_video_detector_modules(detector_dir)
                vc_main = vc_mods["main"]

                class _ContractStubVideoModel(nn.Module):
                    def __init__(self) -> None:
                        super().__init__()
                        self._anchor = nn.Parameter(torch.zeros(1), requires_grad=False)

                    def forward(self, x: torch.Tensor) -> torch.Tensor:
                        bsz = x.shape[0]
                        return torch.tensor([[0.1, 2.0]], device=x.device, dtype=torch.float32).repeat(bsz, 1)

                sample_fixture = detector_dir / "tests" / "fixtures" / "short_sample.mp4"
                if sample_fixture.is_file():
                    mp4_bytes = sample_fixture.read_bytes()
                else:
                    with tempfile.TemporaryDirectory() as td:
                        tmp_mp4 = Path(td) / "contract_probe.mp4"
                        writer = cv2.VideoWriter(
                            str(tmp_mp4),
                            cv2.VideoWriter_fourcc(*"mp4v"),
                            10.0,
                            (64, 64),
                        )
                        for _ in range(4):
                            writer.write(np.zeros((64, 64, 3), dtype=np.uint8))
                        writer.release()
                        mp4_bytes = tmp_mp4.read_bytes()

                orig_model = vc_main.model_instance
                orig_gradcam = vc_main.gradcam_heatmap
                orig_api_key = os.environ.pop("INTERNAL_API_KEY", None)
                try:
                    vc_main.model_instance = _ContractStubVideoModel().eval()
                    vc_main.gradcam_heatmap = (
                        lambda model, frame_tensor, device=None, target_layer_name="features": np.zeros(
                            (224, 224), dtype=np.uint8
                        )
                    )
                    client = TestClient(vc_main.app)
                    with client:
                        h_resp = client.get("/health")
                        if h_resp.status_code != 200:
                            issues.append(f"/health returned HTTP {h_resp.status_code}")
                        else:
                            h_body = h_resp.json()
                            details["health_status"] = h_body.get("status")
                            if h_body.get("status") != "healthy":
                                issues.append(
                                    f"Expected /health status='healthy', got {h_body.get('status')!r}"
                                )

                        req_obj = {
                            "job_id": "gate-contract-video",
                            "modality": "video",
                            "payload": base64.b64encode(mp4_bytes).decode("ascii"),
                        }
                        jsonschema.validate(instance=req_obj, schema=req_schema)
                        d_resp = client.post("/detect", json=req_obj)
                        if d_resp.status_code != 200:
                            issues.append(f"/detect video returned HTTP {d_resp.status_code}: {d_resp.text}")
                        else:
                            d_body = d_resp.json()
                            jsonschema.validate(instance=d_body, schema=resp_schema)
                            details["contract_mode"] = "live_fastapi_contract_verified"
                            details["detect_confidence"] = d_body.get("confidence")
                finally:
                    vc_main.model_instance = orig_model
                    vc_main.gradcam_heatmap = orig_gradcam
                    if orig_api_key is not None:
                        os.environ["INTERNAL_API_KEY"] = orig_api_key
            except Exception as exc:
                issues.append(f"Video contract test failed: {exc}")
        elif entry["detector_name"] == "aasist":
            try:
                import io
                import wave
                import torch
                import torch.nn as nn

                detector_dir = self.repo_root / "detectors" / "aasist"
                if not (detector_dir / "app.py").is_file():
                    detector_dir = REPO_ROOT / "detectors" / "aasist"
                aa_mods = _get_aasist_detector_modules(detector_dir)
                aa_app = aa_mods["app"]

                class _ContractStubAasist(nn.Module):
                    def forward(self, x: torch.Tensor):
                        bsz = x.shape[0]
                        hidden = torch.zeros((bsz, 160), device=x.device, dtype=torch.float32)
                        logits = torch.tensor([[1.8, -0.4]], device=x.device, dtype=torch.float32).repeat(bsz, 1)
                        return hidden, logits

                sample_wav = detector_dir / "tests" / "fixtures" / "clean_sample.wav"
                if sample_wav.is_file():
                    wav_bytes = sample_wav.read_bytes()
                else:
                    buf = io.BytesIO()
                    with wave.open(buf, "wb") as wf:
                        wf.setnchannels(1)
                        wf.setsampwidth(2)
                        wf.setframerate(16000)
                        t = np.linspace(0, 1.5, 24000, endpoint=False)
                        pcm = (0.3 * np.sin(2 * np.pi * 440.0 * t) * 32767).astype(np.int16)
                        wf.writeframes(pcm.tobytes())
                    wav_bytes = buf.getvalue()

                orig_state = dict(aa_app.state)
                orig_load = aa_app.load_model
                orig_api_key = os.environ.pop("INTERNAL_API_KEY", None)
                try:
                    stub_dev = torch.device("cuda" if torch.cuda.is_available() else "cpu")
                    stub = _ContractStubAasist().to(stub_dev).eval()
                    def _stub_load_model(_weights_path=None):
                        aa_app.state["model"] = stub
                        aa_app.state["device"] = stub_dev
                        aa_app.state["model_loaded"] = True
                        return stub

                    aa_app.load_model = _stub_load_model
                    client = TestClient(aa_app.app)
                    with client:
                        h_resp = client.get("/health")
                        if h_resp.status_code != 200:
                            issues.append(f"/health returned HTTP {h_resp.status_code}")
                        else:
                            h_body = h_resp.json()
                            details["health_status"] = h_body.get("status")
                            details["health_model_version"] = h_body.get("model_version")
                            if h_body.get("status") != "healthy":
                                issues.append(f"Expected /health status='healthy', got {h_body.get('status')!r}")

                        req_obj = {
                            "job_id": "gate-contract-audio",
                            "modality": "audio",
                            "payload": base64.b64encode(wav_bytes).decode("ascii"),
                        }
                        jsonschema.validate(instance=req_obj, schema=req_schema)
                        d_resp = client.post("/detect", json=req_obj)
                        if d_resp.status_code != 200:
                            issues.append(f"/detect audio returned HTTP {d_resp.status_code}: {d_resp.text}")
                        else:
                            d_body = d_resp.json()
                            jsonschema.validate(instance=d_body, schema=resp_schema)
                            details["contract_mode"] = "live_fastapi_contract_verified"
                            details["detect_confidence"] = d_body.get("confidence")
                finally:
                    aa_app.load_model = orig_load
                    aa_app.state.update(orig_state)
                    if orig_api_key is not None:
                        os.environ["INTERNAL_API_KEY"] = orig_api_key
            except Exception as exc:
                issues.append(f"AASIST contract test failed: {exc}")
        elif entry["detector_name"] == "image":
            try:
                import io
                from PIL import Image as PILImage
                import torch
                import torch.nn as nn

                detector_dir = self.repo_root / "detectors" / "image"
                if not (detector_dir / "app.py").is_file():
                    detector_dir = REPO_ROOT / "detectors" / "image"
                img_mods = _get_image_detector_modules(detector_dir)
                img_app = img_mods["app"]

                class _ContractStubImageModel(nn.Module):
                    def forward(self, x: torch.Tensor) -> torch.Tensor:
                        return torch.full((x.shape[0], 1), 1.25, device=x.device, dtype=torch.float32)

                buf = io.BytesIO()
                PILImage.fromarray(np.full((384, 384, 3), 128, dtype=np.uint8)).save(buf, format="PNG")
                png_bytes = buf.getvalue()

                orig_state = dict(img_app.state)
                orig_load = img_app.load_model
                orig_api_key = os.environ.pop("INTERNAL_API_KEY", None)
                try:
                    stub_dev = torch.device("cuda" if torch.cuda.is_available() else "cpu")
                    stub = _ContractStubImageModel().to(stub_dev).eval()
                    img_app.load_model = lambda _w=None: (stub, stub_dev)
                    client = TestClient(img_app.app)
                    with client:
                        h_resp = client.get("/health")
                        if h_resp.status_code != 200:
                            issues.append(f"/health returned HTTP {h_resp.status_code}")
                        else:
                            h_body = h_resp.json()
                            details["health_status"] = h_body.get("status")
                            details["health_model_version"] = h_body.get("model_version")
                            if h_body.get("status") != "healthy":
                                issues.append(f"Expected /health status='healthy', got {h_body.get('status')!r}")

                        req_obj = {
                            "job_id": "gate-contract-image",
                            "modality": "image",
                            "payload": base64.b64encode(png_bytes).decode("ascii"),
                        }
                        jsonschema.validate(instance=req_obj, schema=req_schema)
                        d_resp = client.post("/detect", json=req_obj)
                        if d_resp.status_code != 200:
                            issues.append(f"/detect image returned HTTP {d_resp.status_code}: {d_resp.text}")
                        else:
                            d_body = d_resp.json()
                            jsonschema.validate(instance=d_body, schema=resp_schema)
                            details["contract_mode"] = "live_fastapi_contract_verified"
                            details["detect_confidence"] = d_body.get("confidence")
                finally:
                    img_app.load_model = orig_load
                    img_app.state.update(orig_state)
                    if orig_api_key is not None:
                        os.environ["INTERNAL_API_KEY"] = orig_api_key
            except Exception as exc:
                issues.append(f"Image contract test failed: {exc}")
        else:
            details["contract_mode"] = "manifest_and_schema_verified"

        passed = len(issues) == 0
        summary = (
            "Manifest schema and API contract checks passed."
            if passed
            else "; ".join(issues)
        )
        details["issues"] = issues
        return GateCheckResult("schema_and_contract_tests", passed, summary, details)

    # ------------------------------------------------------------------
    # Gate 3 & 4: Staged Eval Subset Regression + Latency/Memory Budgets
    # ------------------------------------------------------------------
    def _evaluate_text_entry_real(
        self,
        entry: Dict[str, Any],
        subset: List[Dict[str, Any]],
    ) -> Dict[str, Any]:
        import torch

        detector_dir = self.repo_root / "detectors" / "text-detector"
        if not (detector_dir / "desklib_runner.py").is_file():
            detector_dir = REPO_ROOT / "detectors" / "text-detector"

        cal_path = self._resolve(entry["calibration"]["path"])
        calibrator = CalibratorRegistry.load_file(cal_path)

        load_cfg = entry["checkpoint"].get("load_config", {})
        use_finetuned = bool(load_cfg.get("use_finetuned", False))
        lora_dir_rel = str(load_cfg.get("lora_dir", "") or "")
        lora_dir_abs = str(self._resolve(lora_dir_rel)) if lora_dir_rel else ""

        use_cuda = torch.cuda.is_available()
        if use_cuda:
            torch.cuda.reset_peak_memory_stats()

        proc = psutil.Process(os.getpid())
        td_mods = _get_text_detector_modules(detector_dir)
        DesklibRunner = td_mods["DesklibRunner"]

        runner = DesklibRunner(
            model_dir=self._resolve(entry["checkpoint"]["path"]).parent,
            lora_dir=lora_dir_abs,
            use_finetuned=use_finetuned,
            use_fp16=use_cuda,
            batch_size=4,
        )
        runner.load(device="cuda" if use_cuda else "cpu")

        # Warmup 1 sample (excluded from latency stats)
        if subset:
            _ = runner.score_text(subset[0]["text"], chunk_tokens=510, overlap=64, max_chunks=8)

        y_true: List[int] = []
        raw_probs: List[float] = []
        cal_probs: List[float] = []
        latencies_ms: List[float] = []
        peak_ram_mb = proc.memory_info().rss / (1024.0 * 1024.0)

        for rec in subset:
            t0 = time.perf_counter()
            res = runner.score_text(rec["text"], chunk_tokens=510, overlap=64, max_chunks=8)
            dt_ms = (time.perf_counter() - t0) * 1000.0
            latencies_ms.append(dt_ms)

            prob = float(res.raw_probability)
            raw_probs.append(prob)
            cal_probs.append(float(calibrator.predict(prob)))
            y_true.append(int(rec["label"]))

            rss_mb = proc.memory_info().rss / (1024.0 * 1024.0)
            if rss_mb > peak_ram_mb:
                peak_ram_mb = rss_mb

        peak_vram_mb: Optional[float] = None
        if use_cuda:
            peak_vram_mb = round(torch.cuda.max_memory_allocated() / (1024.0 * 1024.0), 2)

        del runner
        gc.collect()
        if use_cuda:
            torch.cuda.empty_cache()

        metrics = _compute_classification_metrics(y_true, raw_probs, cal_probs)

        human_probs = [p for rec, p in zip(subset, raw_probs) if int(rec["label"]) == 0]
        if human_probs:
            metrics["ood_human_fpr"] = round(
                sum(1 for p in human_probs if p >= 0.5) / len(human_probs), 4
            )
        clean_ai_probs = [
            p for rec, p in zip(subset, raw_probs)
            if int(rec["label"]) == 1 and not bool(rec.get("paraphrased"))
        ]
        if clean_ai_probs:
            metrics["clean_recall"] = round(
                sum(1 for p in clean_ai_probs if p >= 0.5) / len(clean_ai_probs), 4
            )
        para_ai_probs = [
            p for rec, p in zip(subset, raw_probs)
            if int(rec["label"]) == 1 and bool(rec.get("paraphrased"))
        ]
        if para_ai_probs:
            metrics["paraphrased_recall"] = round(
                sum(1 for p in para_ai_probs if p >= 0.5) / len(para_ai_probs), 4
            )

        metrics.update(
            {
                "device": "cuda" if use_cuda else "cpu",
                "avg_latency_ms": round(float(np.mean(latencies_ms)), 2) if latencies_ms else 0.0,
                "p95_latency_ms": round(float(np.percentile(latencies_ms, 95)), 2) if latencies_ms else 0.0,
                "peak_ram_mb": round(float(peak_ram_mb), 2),
                "peak_vram_mb": peak_vram_mb,
                "eval_manifest": entry["regression_policy"]["eval_manifest"],
            }
        )
        return metrics

    def _evaluate_video_entry_real(
        self,
        entry: Dict[str, Any],
        subset: List[Dict[str, Any]],
    ) -> Dict[str, Any]:
        """Evaluates a candidate video checkpoint on staged clips using Task 3 parity preprocessing."""
        import torch
        from shared.video_preprocessing import DEFAULT_MARGIN

        detector_dir = self.repo_root / "detectors" / "video-classifier"
        if not (detector_dir / "infer.py").is_file():
            detector_dir = REPO_ROOT / "detectors" / "video-classifier"

        cal_path = self._resolve(entry["calibration"]["path"])
        calibrator = CalibratorRegistry.load_file(cal_path)

        vc_mods = _get_video_detector_modules(detector_dir)
        vc_infer = vc_mods["infer"]
        VideoPreprocessor = vc_mods["preprocess"].VideoPreprocessor

        use_cuda = torch.cuda.is_available()
        device = "cuda" if use_cuda else "cpu"
        if use_cuda:
            torch.cuda.reset_peak_memory_stats()

        proc = psutil.Process(os.getpid())
        preprocessor = VideoPreprocessor(
            target_size=(224, 224),
            device=device,
            margin=DEFAULT_MARGIN,
        )
        ckpt_path = self._resolve(entry["checkpoint"]["path"])
        model = vc_infer.load_model(checkpoint_path=ckpt_path, device=device)

        load_cfg = entry["checkpoint"].get("load_config", {})
        sample_n = int(load_cfg.get("sample_n", 15))
        max_frames = int(load_cfg.get("max_frames_per_clip", 12))

        y_true: List[int] = []
        raw_probs: List[float] = []
        cal_probs: List[float] = []
        latencies_ms: List[float] = []
        peak_ram_mb = proc.memory_info().rss / (1024.0 * 1024.0)

        try:
            for rec in subset:
                t0 = time.perf_counter()
                frame_items = preprocessor.preprocess_video_with_metadata(
                    rec["path"], sample_n=sample_n
                )[:max_frames]
                if not frame_items:
                    raise MissingEvalDataError(
                        f"Could not extract any valid frames from staged clip: {rec['path']}"
                    )

                frame_scores = [
                    vc_infer.predict_frame(model, item["tensor"], device=device)
                    for item in frame_items
                ]
                prob = float(vc_infer.aggregate_scores(frame_scores))
                dt_ms = (time.perf_counter() - t0) * 1000.0
                latencies_ms.append(dt_ms)

                raw_probs.append(prob)
                cal_probs.append(float(calibrator.predict(prob)))
                y_true.append(int(rec["label"]))

                rss_mb = proc.memory_info().rss / (1024.0 * 1024.0)
                if rss_mb > peak_ram_mb:
                    peak_ram_mb = rss_mb
        finally:
            del model
            gc.collect()
            if use_cuda:
                torch.cuda.empty_cache()

        peak_vram_mb: Optional[float] = None
        if use_cuda:
            peak_vram_mb = round(torch.cuda.max_memory_allocated() / (1024.0 * 1024.0), 2)

        metrics = _compute_classification_metrics(y_true, raw_probs, cal_probs)
        metrics.update(
            {
                "device": device,
                "avg_latency_ms": round(float(np.mean(latencies_ms)), 2) if latencies_ms else 0.0,
                "p95_latency_ms": round(float(np.percentile(latencies_ms, 95)), 2) if latencies_ms else 0.0,
                "peak_ram_mb": round(float(peak_ram_mb), 2),
                "peak_vram_mb": peak_vram_mb,
                "eval_manifest": entry["regression_policy"]["eval_manifest"],
                "preprocessing": "shared/video_preprocessing.py (1.3x margin, INTER_AREA 256->224)",
            }
        )
        return metrics

    def _evaluate_aasist_entry_real(
        self,
        entry: Dict[str, Any],
        subset: List[Dict[str, Any]],
        return_sample_outputs: bool = False,
    ) -> Dict[str, Any]:
        """Evaluates an AASIST audio checkpoint on staged wav/flac clips."""
        import torch

        detector_dir = self.repo_root / "detectors" / "aasist"
        if not (detector_dir / "app.py").is_file():
            detector_dir = REPO_ROOT / "detectors" / "aasist"

        cal_path = self._resolve(entry["calibration"]["path"])
        calibrator = CalibratorRegistry.load_file(cal_path)

        aa_mods = _get_aasist_detector_modules(detector_dir)
        aa_app = aa_mods["app"]
        aa_prep = aa_mods["preprocessing"]
        aa_cmap = aa_mods["class_mapping"]
        AasistModel = aa_mods["Model"]

        use_cuda = torch.cuda.is_available()
        device = torch.device("cuda" if use_cuda else "cpu")
        if use_cuda:
            torch.cuda.reset_peak_memory_stats()

        proc = psutil.Process(os.getpid())
        ckpt_path = self._resolve(entry["checkpoint"]["path"])
        model = AasistModel(aa_app.AASIST_CONFIG)
        state_dict = torch.load(str(ckpt_path), map_location=device, weights_only=True)
        model.load_state_dict(state_dict)
        model.to(device).eval()

        y_true: List[int] = []
        raw_probs: List[float] = []
        cal_probs: List[float] = []
        latencies_ms: List[float] = []
        sample_outputs: List[Dict[str, Any]] = []
        peak_ram_mb = proc.memory_info().rss / (1024.0 * 1024.0)

        try:
            with torch.no_grad():
                if subset:
                    warm_t = aa_prep.preprocess_audio(subset[0]["path"]).to(device)
                    _ = model(warm_t)
                for rec in subset:
                    t0 = time.perf_counter()
                    tensor = aa_prep.preprocess_audio(rec["path"]).to(device)
                    _, logits = model(tensor)
                    spoof_prob, _, _ = aa_cmap.extract_aasist_probabilities(logits)
                    dt_ms = (time.perf_counter() - t0) * 1000.0
                    latencies_ms.append(dt_ms)

                    prob = float(spoof_prob)
                    c_prob = float(calibrator.predict(prob))
                    raw_probs.append(prob)
                    cal_probs.append(c_prob)
                    y_true.append(int(rec["label"]))
                    if return_sample_outputs:
                        sample_outputs.append(
                            {
                                "sample_id": rec["sample_id"],
                                "label": int(rec["label"]),
                                "raw_prob": round(prob, 6),
                                "calibrated_prob": round(c_prob, 6),
                            }
                        )
                    rss_mb = proc.memory_info().rss / (1024.0 * 1024.0)
                    if rss_mb > peak_ram_mb:
                        peak_ram_mb = rss_mb
        finally:
            del model
            gc.collect()
            if use_cuda:
                torch.cuda.empty_cache()

        peak_vram_mb: Optional[float] = None
        if use_cuda:
            peak_vram_mb = round(torch.cuda.max_memory_allocated() / (1024.0 * 1024.0), 2)

        metrics = _compute_classification_metrics(y_true, raw_probs, cal_probs)
        metrics.update(
            {
                "device": "cuda" if use_cuda else "cpu",
                "avg_latency_ms": round(float(np.mean(latencies_ms)), 2) if latencies_ms else 0.0,
                "p95_latency_ms": round(float(np.percentile(latencies_ms, 95)), 2) if latencies_ms else 0.0,
                "peak_ram_mb": round(float(peak_ram_mb), 2),
                "peak_vram_mb": peak_vram_mb,
                "eval_manifest": entry["regression_policy"]["eval_manifest"],
            }
        )
        if return_sample_outputs:
            metrics["sample_outputs"] = sample_outputs
        return metrics

    def _evaluate_image_entry_real(
        self,
        entry: Dict[str, Any],
        subset: List[Dict[str, Any]],
        return_sample_outputs: bool = False,
    ) -> Dict[str, Any]:
        """Evaluates a Community Forensics image checkpoint on staged images."""
        import timm
        import torch
        from PIL import Image as PILImage
        from safetensors.torch import load_file

        detector_dir = self.repo_root / "detectors" / "image"
        if not (detector_dir / "app.py").is_file():
            detector_dir = REPO_ROOT / "detectors" / "image"

        cal_path = self._resolve(entry["calibration"]["path"])
        calibrator = CalibratorRegistry.load_file(cal_path)

        img_mods = _get_image_detector_modules(detector_dir)
        img_transform = img_mods["app"].TRANSFORM

        use_cuda = torch.cuda.is_available()
        device = torch.device("cuda" if use_cuda else "cpu")
        if use_cuda:
            torch.cuda.reset_peak_memory_stats()

        proc = psutil.Process(os.getpid())
        ckpt_path = self._resolve(entry["checkpoint"]["path"])
        model = timm.create_model("vit_small_patch16_384", pretrained=False, num_classes=1)
        state_dict = load_file(str(ckpt_path), device=str(device))
        clean_sd = {k.replace("vit.", ""): v for k, v in state_dict.items()}
        model.load_state_dict(clean_sd, strict=False)
        if use_cuda:
            model = model.half().to(device).eval()
        else:
            model = model.float().to(device).eval()

        y_true: List[int] = []
        raw_probs: List[float] = []
        cal_probs: List[float] = []
        latencies_ms: List[float] = []
        sample_outputs: List[Dict[str, Any]] = []
        peak_ram_mb = proc.memory_info().rss / (1024.0 * 1024.0)

        try:
            with torch.no_grad():
                if subset:
                    w_img = PILImage.open(subset[0]["path"]).convert("RGB")
                    w_t = img_transform(w_img).unsqueeze(0)
                    w_t = w_t.half().to(device) if use_cuda else w_t.float().to(device)
                    _ = model(w_t)
                for rec in subset:
                    t0 = time.perf_counter()
                    pil_img = PILImage.open(rec["path"]).convert("RGB")
                    tensor = img_transform(pil_img).unsqueeze(0)
                    tensor = tensor.half().to(device) if use_cuda else tensor.float().to(device)
                    raw_logit = model(tensor)
                    dt_ms = (time.perf_counter() - t0) * 1000.0
                    latencies_ms.append(dt_ms)

                    prob = float(torch.sigmoid(raw_logit.float().squeeze()).item())
                    prob = max(0.0, min(1.0, prob))
                    c_prob = float(calibrator.predict(prob))
                    raw_probs.append(prob)
                    cal_probs.append(c_prob)
                    y_true.append(int(rec["label"]))
                    if return_sample_outputs:
                        sample_outputs.append(
                            {
                                "sample_id": rec["sample_id"],
                                "label": int(rec["label"]),
                                "raw_prob": round(prob, 6),
                                "calibrated_prob": round(c_prob, 6),
                            }
                        )
                    rss_mb = proc.memory_info().rss / (1024.0 * 1024.0)
                    if rss_mb > peak_ram_mb:
                        peak_ram_mb = rss_mb
        finally:
            del model
            gc.collect()
            if use_cuda:
                torch.cuda.empty_cache()

        peak_vram_mb: Optional[float] = None
        if use_cuda:
            peak_vram_mb = round(torch.cuda.max_memory_allocated() / (1024.0 * 1024.0), 2)

        metrics = _compute_classification_metrics(y_true, raw_probs, cal_probs)
        metrics.update(
            {
                "device": "cuda" if use_cuda else "cpu",
                "avg_latency_ms": round(float(np.mean(latencies_ms)), 2) if latencies_ms else 0.0,
                "p95_latency_ms": round(float(np.percentile(latencies_ms, 95)), 2) if latencies_ms else 0.0,
                "peak_ram_mb": round(float(peak_ram_mb), 2),
                "peak_vram_mb": peak_vram_mb,
                "eval_manifest": entry["regression_policy"]["eval_manifest"],
            }
        )
        if return_sample_outputs:
            metrics["sample_outputs"] = sample_outputs
        return metrics

    def _run_regression_and_profile(
        self,
        entry: Dict[str, Any],
        baseline_entry: Optional[Dict[str, Any]],
        max_samples: int = 16,
        timeout_s: Optional[float] = None,
    ) -> Tuple[Dict[str, Any], Optional[Dict[str, Any]]]:
        if self.evaluator_fn is not None:
            cand = self._run_with_timeout(
                lambda: self.evaluator_fn(entry, baseline_entry),
                timeout_s,
                f"evaluator_fn({entry['entry_id']})",
            )
            if not isinstance(cand, dict) or not cand:
                raise MissingEvalDataError("Evaluator returned empty metrics payload.")
            base = baseline_entry.get("measured_metrics") if baseline_entry else None
            return cand, (base if base else None)

        if entry["detector_name"] == "detector_text":
            eval_path = self._resolve(entry["regression_policy"]["eval_manifest"])
            if not eval_path.is_file():
                raise MissingEvalDataError(f"Text eval manifest not found: {eval_path}")
            subset = load_stratified_text_subset(eval_path, max_samples=max_samples, seed=42)
            if not subset:
                raise MissingEvalDataError(
                    f"Text eval manifest yielded 0 valid samples: {eval_path}"
                )
            cand_metrics = self._run_with_timeout(
                lambda: self._evaluate_text_entry_real(entry, subset),
                timeout_s,
                f"text_eval({entry['entry_id']})",
            )
            base_metrics: Optional[Dict[str, Any]] = None
            if baseline_entry and baseline_entry["entry_id"] != entry["entry_id"]:
                base_metrics = self._run_with_timeout(
                    lambda: self._evaluate_text_entry_real(baseline_entry, subset),
                    timeout_s,
                    f"text_baseline_eval({baseline_entry['entry_id']})",
                )
            return cand_metrics, base_metrics

        if entry["detector_name"] == "video-classifier":
            eval_path = self._resolve(entry["regression_policy"]["eval_manifest"])
            subset = load_staged_video_subset(
                eval_path, repo_root=self.repo_root, max_samples=max_samples, seed=42
            )
            cand_metrics = self._run_with_timeout(
                lambda: self._evaluate_video_entry_real(entry, subset),
                timeout_s,
                f"video_eval({entry['entry_id']})",
            )
            base_metrics = None
            if baseline_entry and baseline_entry["entry_id"] != entry["entry_id"]:
                base_metrics = self._run_with_timeout(
                    lambda: self._evaluate_video_entry_real(baseline_entry, subset),
                    timeout_s,
                    f"video_baseline_eval({baseline_entry['entry_id']})",
                )
            return cand_metrics, base_metrics

        if entry["detector_name"] == "aasist":
            eval_path = self._resolve(entry["regression_policy"]["eval_manifest"])
            subset = load_staged_audio_subset(
                eval_path, repo_root=self.repo_root, max_samples=max_samples, seed=42
            )
            cand_metrics = self._run_with_timeout(
                lambda: self._evaluate_aasist_entry_real(entry, subset),
                timeout_s,
                f"aasist_eval({entry['entry_id']})",
            )
            base_metrics = None
            if baseline_entry and baseline_entry["entry_id"] != entry["entry_id"]:
                base_metrics = self._run_with_timeout(
                    lambda: self._evaluate_aasist_entry_real(baseline_entry, subset),
                    timeout_s,
                    f"aasist_baseline_eval({baseline_entry['entry_id']})",
                )
            return cand_metrics, base_metrics

        if entry["detector_name"] == "image":
            eval_path = self._resolve(entry["regression_policy"]["eval_manifest"])
            subset = load_staged_image_subset(
                eval_path, repo_root=self.repo_root, max_samples=max_samples, seed=42
            )
            cand_metrics = self._run_with_timeout(
                lambda: self._evaluate_image_entry_real(entry, subset),
                timeout_s,
                f"image_eval({entry['entry_id']})",
            )
            base_metrics = None
            if baseline_entry and baseline_entry["entry_id"] != entry["entry_id"]:
                base_metrics = self._run_with_timeout(
                    lambda: self._evaluate_image_entry_real(baseline_entry, subset),
                    timeout_s,
                    f"image_baseline_eval({baseline_entry['entry_id']})",
                )
            return cand_metrics, base_metrics

        raise MissingEvaluatorError(
            f"Fail-closed: no live evaluator registered for detector {entry['detector_name']!r}"
        )

    def _check_regression(
        self,
        entry: Dict[str, Any],
        measured: Dict[str, Any],
        baseline: Optional[Dict[str, Any]],
    ) -> GateCheckResult:
        pol = entry["regression_policy"]
        issues: List[str] = []

        n_samples = int(measured.get("n_samples") or 0)
        if n_samples <= 0:
            issues.append("No evaluation samples scored (n_samples <= 0)")

        auroc = float(measured.get("auroc", 0.0))
        acc = float(measured.get("accuracy", 0.0))
        if auroc < float(pol["min_auroc"]):
            issues.append(f"AUROC {auroc:.4f} < min_auroc {pol['min_auroc']:.4f}")
        if acc < float(pol["min_accuracy"]):
            issues.append(f"Accuracy {acc:.4f} < min_accuracy {pol['min_accuracy']:.4f}")

        if baseline:
            base_auroc = float(baseline.get("auroc", 0.0))
            base_acc = float(baseline.get("accuracy", 0.0))
            if (base_auroc - auroc) > float(pol["max_auroc_drop"]):
                issues.append(
                    f"AUROC regressed by {base_auroc - auroc:.4f} > max_auroc_drop {pol['max_auroc_drop']:.4f}"
                )
            if (base_acc - acc) > float(pol["max_accuracy_drop"]):
                issues.append(
                    f"Accuracy regressed by {base_acc - acc:.4f} > max_accuracy_drop {pol['max_accuracy_drop']:.4f}"
                )

        if "max_ood_human_fpr" in pol and pol["max_ood_human_fpr"] is not None:
            if "ood_human_fpr" not in measured or measured["ood_human_fpr"] is None:
                issues.append("Policy requires max_ood_human_fpr but ood_human_fpr was not measured")
            else:
                ood_fpr = float(measured["ood_human_fpr"])
                if ood_fpr > float(pol["max_ood_human_fpr"]):
                    issues.append(
                        f"OOD human FPR {ood_fpr:.4f} > max_ood_human_fpr {float(pol['max_ood_human_fpr']):.4f}"
                    )

        if "min_paraphrased_recall" in pol and pol["min_paraphrased_recall"] is not None:
            if "paraphrased_recall" not in measured or measured["paraphrased_recall"] is None:
                issues.append("Policy requires min_paraphrased_recall but paraphrased_recall was not measured")
            else:
                para_rec = float(measured["paraphrased_recall"])
                if para_rec < float(pol["min_paraphrased_recall"]):
                    issues.append(
                        f"Paraphrased recall {para_rec:.4f} < min_paraphrased_recall {float(pol['min_paraphrased_recall']):.4f}"
                    )

        passed = len(issues) == 0
        summary = (
            f"Staged eval passed (N={measured.get('n_samples')}, AUROC={auroc:.4f}, Acc={acc:.4f}, ECE={measured.get('calibrated_ece')})."
            if passed
            else "; ".join(issues)
        )
        return GateCheckResult(
            "staged_eval_regression",
            passed,
            summary,
            {"candidate": measured, "baseline": baseline, "issues": issues},
        )

    def _check_budgets(
        self,
        entry: Dict[str, Any],
        measured: Dict[str, Any],
    ) -> GateCheckResult:
        budgets = entry["budgets"]
        device = str(measured.get("device", "cpu")).lower()
        issues: List[str] = []

        def _parse_metric(key: str) -> Optional[float]:
            raw = measured.get(key)
            if raw is None or isinstance(raw, bool):
                issues.append(f"Missing or invalid {key} measurement")
                return None
            try:
                val = float(raw)
            except (TypeError, ValueError):
                issues.append(f"Non-numeric {key} measurement: {raw!r}")
                return None
            if not math.isfinite(val) or val < 0.0:
                issues.append(f"Invalid {key} measurement: {val!r}")
                return None
            return val

        avg_ms = _parse_metric("avg_latency_ms")
        p95_ms = _parse_metric("p95_latency_ms")
        ram_mb = _parse_metric("peak_ram_mb")
        vram_mb = measured.get("peak_vram_mb")

        if device == "cuda":
            avg_limit = float(budgets["max_avg_latency_ms"])
            p95_limit = float(budgets["max_p95_latency_ms"])
        else:
            avg_limit = float(budgets.get("cpu_max_avg_latency_ms") or budgets["max_avg_latency_ms"])
            p95_limit = float(budgets.get("cpu_max_p95_latency_ms") or budgets["max_p95_latency_ms"])

        ram_limit = float(budgets["max_ram_mb"])
        vram_limit = float(budgets["max_vram_mb"])

        if avg_ms is not None and avg_ms > avg_limit:
            issues.append(f"avg_latency_ms {avg_ms:.2f} > limit {avg_limit:.2f} ({device})")
        if p95_ms is not None and p95_ms > p95_limit:
            issues.append(f"p95_latency_ms {p95_ms:.2f} > limit {p95_limit:.2f} ({device})")
        if ram_mb is not None and ram_mb > ram_limit:
            issues.append(f"peak_ram_mb {ram_mb:.2f} > limit {ram_limit:.2f}")

        recorded_vram = entry.get("measured_metrics", {}).get("gpu_profile_vram_mb")
        effective_vram = vram_mb if vram_mb is not None else recorded_vram
        if device == "cuda" and effective_vram is None:
            issues.append("Missing peak_vram_mb measurement on CUDA run")
        elif effective_vram is not None and float(effective_vram) > vram_limit:
            issues.append(f"peak_vram_mb {float(effective_vram):.2f} > limit {vram_limit:.2f}")

        passed = len(issues) == 0
        summary = (
            f"Budget check passed ({device}: avg={avg_ms:.1f}ms <= {avg_limit:.0f}ms, "
            f"p95={p95_ms:.1f}ms <= {p95_limit:.0f}ms, RAM={ram_mb:.1f}MB <= {ram_limit:.0f}MB)."
            if passed and avg_ms is not None and p95_ms is not None and ram_mb is not None
            else "; ".join(issues)
        )
        return GateCheckResult(
            "latency_and_memory_budget",
            passed,
            summary,
            {
                "device": device,
                "avg_latency_ms": avg_ms,
                "avg_limit_ms": avg_limit,
                "p95_latency_ms": p95_ms,
                "p95_limit_ms": p95_limit,
                "peak_ram_mb": ram_mb,
                "ram_limit_mb": ram_limit,
                "peak_vram_mb": vram_mb,
                "vram_limit_mb": vram_limit,
                "issues": issues,
            },
        )

    # ------------------------------------------------------------------
    # Gate 5: Dry-Run Capability Manifest Update & Schema Validation
    # ------------------------------------------------------------------
    def _build_updated_manifest(
        self,
        entry: Dict[str, Any],
        measured: Dict[str, Any],
    ) -> Tuple[GateCheckResult, Optional[Dict[str, Any]]]:
        manifest_path = self._resolve(entry["manifest_path"])
        try:
            current = json.loads(manifest_path.read_text(encoding="utf-8"))
        except Exception as exc:
            return (
                GateCheckResult("manifest_update_validation", False, f"Failed reading manifest: {exc}"),
                None,
            )

        updated = copy.deepcopy(current)
        updated["version"] = entry["model_version"]
        updated["registry_entry_id"] = entry["entry_id"]

        perf = copy.deepcopy(updated.get("performance", {}))
        perf["avg_latency_ms"] = measured.get("avg_latency_ms", perf.get("avg_latency_ms"))
        perf["p95_latency_ms"] = measured.get("p95_latency_ms", perf.get("p95_latency_ms"))
        perf["avg_ram_usage_mb"] = measured.get("peak_ram_mb", perf.get("avg_ram_usage_mb"))
        if measured.get("peak_vram_mb") is not None:
            perf["avg_vram_usage_mb"] = measured["peak_vram_mb"]
        device_tag = str(measured.get("device", "cpu")).upper()
        perf["measured_on"] = (
            f"PromotionGate ({device_tag}) on {measured.get('eval_manifest', 'staged_eval')} "
            f"(N={measured.get('n_samples', '?')}, AUROC={measured.get('auroc', '?')})"
        )
        updated["performance"] = perf

        updated["calibration"] = {
            "modality": entry["modality"],
            "preferred_method": entry["calibration"]["preferred_method"],
            "checkpoint": entry["calibration"]["path"],
        }
        if entry["calibration"].get("version"):
            updated["calibration"]["version"] = entry["calibration"]["version"]

        meta = copy.deepcopy(updated.get("model_metadata", {}))
        meta["registry_entry_id"] = entry["entry_id"]
        meta["checkpoint_sha256"] = entry["checkpoint"]["sha256"]
        if entry["checkpoint"].get("adapter_sha256"):
            meta["adapter_sha256"] = entry["checkpoint"]["adapter_sha256"]
        if measured.get("preprocessing"):
            meta["preprocessing"] = measured["preprocessing"]
        updated["model_metadata"] = meta

        try:
            jsonschema.validate(instance=updated, schema=DETECTOR_MANIFEST_SCHEMA)
        except jsonschema.ValidationError as exc:
            return (
                GateCheckResult(
                    "manifest_update_validation",
                    False,
                    f"Updated manifest failed DETECTOR_MANIFEST_SCHEMA: {exc.message}",
                ),
                None,
            )

        return (
            GateCheckResult(
                "manifest_update_validation",
                True,
                f"Prepared schema-valid manifest update for version={updated['version']}.",
                {"manifest_path": str(manifest_path), "new_version": updated["version"]},
            ),
            updated,
        )

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------
    def evaluate(
        self,
        entry_id: str,
        max_samples: int = 16,
        timeout_s: Optional[float] = None,
    ) -> GateResult:
        """Runs all 5 promotion gate checks without modifying registry or manifests."""
        entry = self.registry.get_entry(entry_id)
        baseline_entry = self.registry.get_active_entry(entry["detector_name"])
        checks: List[GateCheckResult] = []

        c1 = self._check_integrity(entry)
        checks.append(c1)

        c2 = self._check_schema_and_contract(entry)
        checks.append(c2)

        if not (c1.passed and c2.passed):
            return GateResult(
                entry_id=entry_id,
                detector_name=entry["detector_name"],
                passed=False,
                checks=checks,
            )

        try:
            measured, baseline_measured = self._run_regression_and_profile(
                entry,
                baseline_entry,
                max_samples=max_samples,
                timeout_s=timeout_s,
            )
        except Exception as exc:
            checks.append(
                GateCheckResult(
                    "staged_eval_regression",
                    False,
                    f"Fail-closed ({type(exc).__name__}): {exc}",
                    {"error_type": type(exc).__name__, "error": str(exc)},
                )
            )
            return GateResult(
                entry_id=entry_id,
                detector_name=entry["detector_name"],
                passed=False,
                checks=checks,
            )

        c3 = self._check_regression(entry, measured, baseline_measured)
        checks.append(c3)

        c4 = self._check_budgets(entry, measured)
        checks.append(c4)

        c5, updated_manifest = self._build_updated_manifest(entry, measured)
        checks.append(c5)

        all_passed = all(c.passed for c in checks)
        return GateResult(
            entry_id=entry_id,
            detector_name=entry["detector_name"],
            passed=all_passed,
            checks=checks,
            measured_metrics=measured,
            baseline_metrics=baseline_measured,
            updated_manifest=updated_manifest if all_passed else None,
        )

    def promote(
        self,
        entry_id: str,
        max_samples: int = 16,
        reason: str = "Automated Promotion Gate passed",
        timeout_s: Optional[float] = None,
        record_blocked: bool = True,
        new_tag: Optional[str] = None,
    ) -> Tuple[GateResult, Optional[Dict[str, Any]]]:
        """Evaluates `entry_id` and activates it atomically iff every gate check passes."""
        if self.registry.is_frozen:
            freeze_info = self.registry.freeze_state or {}
            current_tag = str(freeze_info.get("freeze_tag") or "")
            cleaned_tag = new_tag.strip() if isinstance(new_tag, str) else ""
            if not cleaned_tag or cleaned_tag == current_tag:
                entry = self.registry.get_entry(entry_id)
                blocked = GateResult(
                    entry_id=entry_id,
                    detector_name=entry["detector_name"],
                    passed=False,
                    checks=[
                        GateCheckResult(
                            "registry_freeze_policy",
                            False,
                            (
                                f"Registry is FROZEN at tag {current_tag!r}; promotion of {entry_id!r} "
                                "refused fail-closed without a new release tag (new_tag)."
                            ),
                            {"freeze_tag": current_tag, "provided_new_tag": new_tag},
                        )
                    ],
                )
                return blocked, None

        result = self.evaluate(entry_id, max_samples=max_samples, timeout_s=timeout_s)
        if not result.passed or result.updated_manifest is None:
            if record_blocked and not self.registry.is_frozen:
                failed_names = [c.name for c in result.checks if not c.passed]
                failed_msgs = [f"{c.name}: {c.summary}" for c in result.checks if not c.passed]
                self.registry.record_gate_decision(
                    entry_id=entry_id,
                    gate_report=result.to_dict(),
                    reason=f"Promotion blocked ({', '.join(failed_names)}): {'; '.join(failed_msgs)}",
                )
            return result, None

        activation = self.registry.activate_entry(
            entry_id=entry_id,
            gate_report=result.to_dict(),
            updated_manifest=result.updated_manifest,
            reason=reason,
            new_tag=new_tag,
        )
        return result, activation
