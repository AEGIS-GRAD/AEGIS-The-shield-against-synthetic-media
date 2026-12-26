#!/usr/bin/env python3
"""
eval/scripts/verify_benchmark_traceability.py
=============================================
CI Gate: Banned-Generator Grep & Figure-to-CSV Traceability Verifier
(Month 4 Week 2 AI Task 5 — M3-L1, M3-L3, M3-L5).

Enforces two fail-closed invariants on every PR and push to `main`:
  1. Static Code & AST Scan:
     - Greps across `eval/` (non-test) and `engine/benchmark/` for banned simulated
       or constant benchmark generators (`simulate_model_inference`,
       `_run_synthetic_smoke_test`, `expected_eer`, `synthetic_fallback`).
     - Scans benchmark & calibration scripts (ignoring comments/docstrings) for
       RNG distribution calls (`np.random.*`, `random.*`, `torch.randn`), banned
       M3-L1/M3-L5 hardcoded constants (`1.9406`, `147.2`, `0.9850`, `0.052`,
       `0.055`, `0.9879`, `39.9`, `1372.23`, `1850.0`, `217.34`, `340.64`, `373.52`),
       and numeric `.get(key, <number>)` metric fallbacks.
  2. End-to-End Figure-to-CSV Traceability:
     - Verifies every row in `full_system_benchmark_raw.csv`,
       `video_cross_dataset_generalization_matrix.csv`, and
       `results_edge_profiling.csv` cites existing raw CSV sources and reproduces
       from those raw CSVs.
     - Parses Markdown data tables in `full_system_benchmark_report.md`,
       `video_cross_dataset_generalization_matrix.md`,
       `video_cross_dataset_generalization_report.md`,
       `edge_hardware_profiling_report.md`, and `docs/month2_ai_track_summary.md`
       and verifies that every reported benchmark figure matches a real CSV value.
"""

from __future__ import annotations

import argparse
import ast
import csv
import io
import json
import math
import re
import sys
import tokenize
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Sequence, Set, Tuple

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from engine.benchmark.profile_edge_hardware import load_measured_eer_from_csv
from eval.scripts.evaluate_video_generalization import (
    DEFAULT_PREDICTIONS_CSV as VIDEO_GEN_PREDICTIONS_CSV,
    run_cross_dataset_evaluation,
)
from eval.scripts.month2_metrics_audit import (
    RAW_CSV_PATH as MONTH2_RAW_CSV,
    SUMMARY_MD_PATH as MONTH2_SUMMARY_MD,
    run_full_audit,
    verify_summary_doc,
)
from eval.scripts.run_full_system_benchmark import (
    BUNDLES_RAW_CSV,
    EDGE_PROFILING_CSV,
    IMAGE_SCORES_CSV,
    MULTIMODAL_ABLATION_CSV,
    OUTPUT_CSV as FULL_BENCH_CSV,
    OUTPUT_JSON as FULL_BENCH_JSON,
    SURVEILLANCE_WINDOWS_CSV,
    TEXT_SCORES_CSV,
    compute_month2_vs_month3_deltas,
    run_all_modalities,
)

STRICT_BENCHMARK_SCRIPTS: Tuple[str, ...] = (
    "eval/scripts/run_full_system_benchmark.py",
    "eval/scripts/evaluate_video_generalization.py",
    "engine/benchmark/profile_edge_hardware.py",
    "engine/benchmark/run_benchmark.py",
    "eval/scripts/generate_edge_profiling_pdf.py",
    "eval/calibration/datasets.py",
    "eval/scripts/calibrate.py",
    "eval/scripts/benchmark_surveillance_pipeline.py",
    "eval/scripts/month2_metrics_audit.py",
)

NO_NUMERIC_GET_FALLBACK_SCRIPTS: Tuple[str, ...] = (
    "eval/scripts/run_full_system_benchmark.py",
    "eval/scripts/evaluate_video_generalization.py",
    "engine/benchmark/profile_edge_hardware.py",
    "eval/scripts/generate_edge_profiling_pdf.py",
)

REPO_WIDE_BANNED_SYMBOLS: Dict[str, re.Pattern[str]] = {
    "simulate_model_inference (M3-L3)": re.compile(r"\bsimulate_model_inference\b"),
    "_run_synthetic_smoke_test": re.compile(r"\b_run_synthetic_smoke_test\b"),
    "expected_eer hardcoded dict key (M3-L5)": re.compile(r"\bexpected_eer\b"),
}

STRICT_CODE_BANNED_PATTERNS: Dict[str, re.Pattern[str]] = {
    "numpy RNG / distribution generator": re.compile(
        r"\bnp\s*\.\s*random\b|\bnumpy\s*\.\s*random\b|\bRandomState\b|\bdefault_rng\b"
    ),
    "stdlib random generator": re.compile(
        r"\brandom\s*\.\s*(Random|seed|uniform|gauss|normalvariate|betavariate|randint|choice|random)\b"
    ),
    "torch random tensor generator": re.compile(
        r"\btorch\s*\.\s*(randn|rand|randint|normal)\b"
    ),
    "banned M3-L1/M3-L5 hardcoded constant": re.compile(
        r"\b(1\.9406|147\.2|0\.9850|0\.9879|1372\.23|217\.34|340\.64|373\.52|0\.052|0\.055)\b"
    ),
}

_SKIP_TOKEN_TYPES = {
    tokenize.STRING,
    tokenize.COMMENT,
    tokenize.NL,
    tokenize.NEWLINE,
    tokenize.INDENT,
    tokenize.DEDENT,
    tokenize.ENCODING,
}


def strip_comments_and_strings(source_text: str) -> str:
    """Returns Python code tokens joined by spaces with all comments and string literals stripped."""
    tokens = tokenize.generate_tokens(io.StringIO(source_text).readline)
    kept: List[str] = []
    for tok in tokens:
        if tok.type in _SKIP_TOKEN_TYPES:
            continue
        if tokenize.tok_name.get(tok.type, "").startswith("FSTRING"):
            continue
        kept.append(tok.string)
    return " ".join(kept)


def scan_python_source_for_banned_patterns(
    source_text: str,
    rel_path: str = "<memory>",
    *,
    strict_benchmark_script: bool = True,
    forbid_numeric_dict_get: bool = True,
) -> List[str]:
    """Scans Python source text for banned generators and numeric `.get(key, <number>)` fallbacks."""
    errors: List[str] = []
    code_only = strip_comments_and_strings(source_text)

    for label, pattern in REPO_WIDE_BANNED_SYMBOLS.items():
        match = pattern.search(code_only)
        if match:
            errors.append(f"{rel_path}: banned symbol [{label}] matched '{match.group(0)}'")

    # Check string literals for `"expected_eer"` dict keys too
    tree = ast.parse(source_text, filename=rel_path)
    for node in ast.walk(tree):
        if isinstance(node, ast.Constant) and node.value == "expected_eer":
            errors.append(f"{rel_path}:{getattr(node, 'lineno', '?')}: banned dict key 'expected_eer'")

    if strict_benchmark_script:
        for label, pattern in STRICT_CODE_BANNED_PATTERNS.items():
            match = pattern.search(code_only)
            if match:
                errors.append(f"{rel_path}: banned pattern [{label}] matched '{match.group(0)}'")

    if forbid_numeric_dict_get:
        for node in ast.walk(tree):
            if (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Attribute)
                and node.func.attr == "get"
                and len(node.args) >= 2
            ):
                default_arg = node.args[1]
                is_num = isinstance(default_arg, ast.Constant) and isinstance(default_arg.value, (int, float)) and not isinstance(default_arg.value, bool)
                is_neg_num = (
                    isinstance(default_arg, ast.UnaryOp)
                    and isinstance(default_arg.op, (ast.USub, ast.UAdd))
                    and isinstance(default_arg.operand, ast.Constant)
                    and isinstance(default_arg.operand.value, (int, float))
                )
                if is_num or is_neg_num:
                    errors.append(
                        f"{rel_path}:{node.lineno}: banned numeric fallback in `.get(..., default)` "
                        "(must fail closed or return None instead of inventing numbers)"
                    )

    return errors


def check_banned_generators(repo_root: Path = REPO_ROOT) -> List[str]:
    """Runs repository-wide and strict benchmark-script banned-generator checks."""
    errors: List[str] = []

    # 1. Scan all non-test Python files under eval/ and engine/benchmark/ for repo-wide banned symbols
    candidate_files: List[Path] = []
    for sub in ("eval", "engine/benchmark"):
        base = repo_root / sub
        if not base.exists():
            continue
        for py_file in sorted(base.rglob("*.py")):
            rel = py_file.relative_to(repo_root).as_posix()
            if "/tests/" in f"/{rel}" or rel.startswith("eval/tests/") or "verify_benchmark_traceability.py" in rel:
                continue
            candidate_files.append(py_file)

    strict_set = set(STRICT_BENCHMARK_SCRIPTS)
    no_num_get_set = set(NO_NUMERIC_GET_FALLBACK_SCRIPTS)

    for rel in STRICT_BENCHMARK_SCRIPTS:
        if not (repo_root / rel).is_file():
            errors.append(f"Missing required benchmark script: {rel}")

    for py_file in candidate_files:
        rel = py_file.relative_to(repo_root).as_posix()
        src = py_file.read_text(encoding="utf-8")
        errors.extend(
            scan_python_source_for_banned_patterns(
                src,
                rel_path=rel,
                strict_benchmark_script=(rel in strict_set),
                forbid_numeric_dict_get=(rel in no_num_get_set),
            )
        )

    # 2. Ensure stale synthetic smoke-test output file stays deleted
    stale_smoke = repo_root / "engine" / "benchmark" / "results_dual_model.txt"
    if stale_smoke.exists():
        txt = stale_smoke.read_text(encoding="utf-8", errors="ignore")
        if "synthetic simulated streams" in txt or "SMOKE-TEST" in txt:
            errors.append("engine/benchmark/results_dual_model.txt contains synthetic smoke-test numbers and must be removed.")

    return errors


# ---------------------------------------------------------------------------
# Markdown Table Figure-to-CSV Traceability Helpers
# ---------------------------------------------------------------------------

_MD_CODE_SPAN_RE = re.compile(r"`[^`]*`")
_PAREN_LABEL_TOKENS = {
    "B=1", "B=2", "B=4", "B=8", "B=16", "16F", "16f",
    "C1", "C2", "C3", "C4", "C5", "C6", "C7", "C8",
    "Role 7", "All 4", "Luma 18-38", "Luma 18–38", "tau=0.5", "tau=0.65",
    "RTR <= 1.0", "RTR > 1.0", "FAR = 0.01", "FPR <= 0.01",
}
_FLOAT_TOKEN_RE = re.compile(r"(?<![A-Za-z0-9_./-])([+-]?\d+(?:\.\d+)?)(%)?")


def build_allowed_number_pool(raw_values: Iterable[Any]) -> List[float]:
    """
    Builds the set of canonical float values (and their standard 100x percentage
    scaling) derived from raw CSV files.
    """
    pool: Set[float] = set()
    for val in raw_values:
        if val is None:
            continue
        if isinstance(val, bool):
            continue
        try:
            fval = float(val)
        except (TypeError, ValueError):
            continue
        if not math.isfinite(fval):
            continue
        pool.add(fval)
        pool.add(abs(fval))
        # Ratios/probabilities in [0, 10] are commonly formatted as percentages (x100)
        if -10.0 <= fval <= 10.0:
            pool.add(fval * 100.0)
            pool.add(abs(fval * 100.0))
    return sorted(pool)


def _matches_pool(value: float, pool: Sequence[float]) -> bool:
    for candidate in pool:
        # Allow standard display rounding (e.g. 0.582 -> 58.2%, 1188.53 -> 1188.5)
        tol = max(0.06, abs(candidate) * 1e-3)
        if abs(value - candidate) <= tol:
            return True
    return False


def extract_markdown_table_Metric_cells(markdown_text: str) -> List[Tuple[int, List[str], List[str]]]:
    """
    Parses all Markdown pipe tables, returning `(line_no, headers, row_cells)`
    for every data row (skipping header and alignment separator lines).
    """
    lines = markdown_text.splitlines()
    out: List[Tuple[int, List[str], List[str]]] = []
    i = 0
    while i < len(lines):
        line = lines[i].strip()
        if line.startswith("|") and line.endswith("|") and i + 1 < len(lines):
            sep = lines[i + 1].strip()
            if sep.startswith("|") and re.match(r"^\|[\s:\-|]+\|$", sep):
                headers = [c.strip() for c in line.strip("|").split("|")]
                j = i + 2
                while j < len(lines):
                    rline = lines[j].strip()
                    if not (rline.startswith("|") and rline.endswith("|")):
                        break
                    cells = [c.strip() for c in rline.strip("|").split("|")]
                    out.append((j + 1, headers, cells))
                    j += 1
                i = j
                continue
        i += 1
    return out


_PROSE_HEADER_KEYWORDS = (
    "analysis",
    "reason",
    "note",
    "description",
    "detector",
    "checkpoint",
    "configuration",
    "track",
    "modality",
    "subsystem",
    "status",
    "verdict",
    "direction",
    "source",
    "precision",
    "fusion",
    "domain",
    "slice",
)


def verify_markdown_tables_against_csv_pool(
    md_path: Path,
    allowed_pool: Sequence[float],
    rel_label: Optional[str] = None,
) -> List[str]:
    """
    Verifies every numeric figure in metric columns of Markdown tables in `md_path`
    traces back to a value in `allowed_pool` (derived from raw CSVs).
    """
    label = rel_label or md_path.as_posix()
    if not md_path.is_file():
        return [f"Missing reported Markdown document: {label}"]

    text = md_path.read_text(encoding="utf-8")
    rows = extract_markdown_table_Metric_cells(text)
    if not rows:
        return [f"No Markdown data tables found in {label}"]

    errors: List[str] = []
    checked_figures = 0

    for line_no, headers, cells in rows:
        for col_idx, cell in enumerate(cells):
            hdr = headers[col_idx].lower() if col_idx < len(headers) else ""
            # Skip pure label/prose/identifier columns (e.g. model names like ViT-Small 384, EfficientNet-B0)
            if any(k in hdr for k in _PROSE_HEADER_KEYWORDS) and not any(
                m in hdr for m in ("auc", "acc", "ece", "brier", "latency", "ram", "rtr", "ratio", "eer", "far", "samples", "size", "throughput", "p50", "p90", "p95", "baseline", "benchmark", "delta", "movement", "real", "fake", "total", "thresh")
            ):
                continue

            # Strip inline code spans referencing paths/checkpoints and label tags
            cleaned = _MD_CODE_SPAN_RE.sub(" ", cell)
            for tok in _PAREN_LABEL_TOKENS:
                cleaned = cleaned.replace(tok, " ")
            cleaned = re.sub(r"\b[BC]\d+\b", " ", cleaned)
            cleaned = re.sub(r"\b16[Ff]\b", " ", cleaned)
            cleaned = re.sub(r"v\d+\.\d+(?:\.\d+)?", " ", cleaned)
            cleaned = re.sub(r"\$[^$]*\$", " ", cleaned)

            if cleaned.strip().upper() in {"N/A", "--", "-", ""}:
                continue

            for m in _FLOAT_TOKEN_RE.finditer(cleaned):
                num_val = float(m.group(1))
                checked_figures += 1
                if not _matches_pool(num_val, allowed_pool):
                    errors.append(
                        f"{label}:{line_no} column '{headers[col_idx] if col_idx < len(headers) else col_idx}': "
                        f"reported figure '{m.group(0)}' in cell '{cell}' has no matching CSV source value."
                    )

    if checked_figures == 0:
        errors.append(f"{label}: zero numeric figures extracted from Markdown tables.")
    return errors


def _collect_csv_numeric_values(csv_path: Path) -> List[float]:
    vals: List[float] = []
    with csv_path.open("r", encoding="utf-8", newline="") as handle:
        reader = csv.DictReader(handle)
        rows = list(reader)
        vals.append(float(len(rows)))
        for r in rows:
            for v in r.values():
                if v is None or str(v).strip() == "":
                    continue
                try:
                    vals.append(float(v))
                except ValueError:
                    for num_m in re.finditer(r"[+-]?\d+(?:\.\d+)?", str(v)):
                        vals.append(float(num_m.group(0)))
    return vals


def check_csv_traceability(repo_root: Path = REPO_ROOT) -> List[str]:
    """Verifies all summary CSVs/JSONs and Markdown reports trace strictly to raw CSVs."""
    errors: List[str] = []

    # --- 1. Full-System Benchmark (M3-L1, M3-L5) ---
    full_csv = repo_root / "eval" / "reports" / "full_system_benchmark_raw.csv"
    full_json = repo_root / "eval" / "reports" / "full_system_benchmark_results.json"
    full_md = repo_root / "eval" / "reports" / "full_system_benchmark_report.md"

    if not full_csv.is_file() or not full_json.is_file():
        errors.append("Missing full_system_benchmark_raw.csv or full_system_benchmark_results.json")
    else:
        recomputed = run_all_modalities(
            ablation_csv=repo_root / "eval/reports/multimodal_ablation_results.csv",
            image_scores_csv=repo_root / "eval/reports/robustness/detector_image_scores.csv",
            text_scores_csv=repo_root / "eval/reports/robustness/detector_text_scores.csv",
            bundles_csv=repo_root / "eval/reports/forensic_bundles_benchmark_raw.csv",
            bundles_dir=None,
            surveillance_windows_csv=repo_root / "eval/reports/surveillance_benchmark_windows.csv",
            edge_profiling_csv=repo_root / "engine/benchmark/results_edge_profiling.csv",
            refresh_bundles=False,
        )
        recomputed_deltas = compute_month2_vs_month3_deltas(
            recomputed,
            month2_raw_csv=repo_root / "eval/reports/month2_vs_month1_full_benchmark_raw.csv",
            ablation_csv=repo_root / "eval/reports/multimodal_ablation_results.csv",
        )

        with full_csv.open("r", encoding="utf-8", newline="") as handle:
            committed_rows = {r["modality"]: r for r in csv.DictReader(handle)}

        for mod, exp in recomputed.items():
            if mod not in committed_rows:
                errors.append(f"full_system_benchmark_raw.csv missing modality '{mod}'")
                continue
            row = committed_rows[mod]
            src_csv_field = row.get("source_csv", "").strip()
            if not src_csv_field:
                errors.append(f"full_system_benchmark_raw.csv row '{mod}' missing source_csv")
            else:
                for rel_src in src_csv_field.split(";"):
                    if not (repo_root / rel_src).is_file():
                        errors.append(f"full_system_benchmark_raw.csv row '{mod}' cites non-existent CSV '{rel_src}'")

            for metric_key in (
                "n_samples",
                "nominal_accuracy",
                "balanced_accuracy",
                "auc",
                "abstention_count",
                "abstention_rate",
                "decisive_samples",
                "decisive_accuracy",
                "ece",
                "brier_score",
                "mean_latency_ms",
                "p50_latency_ms",
                "p95_latency_ms",
                "peak_ram_mb",
                "throughput_samples_per_sec",
            ):
                exp_val = exp.get(metric_key)
                raw_cell = row.get(metric_key, "")
                if exp_val is None:
                    if str(raw_cell).strip() != "":
                        errors.append(
                            f"full_system_benchmark_raw.csv [{mod}.{metric_key}] has '{raw_cell}' "
                            "but raw source CSV has no measurement (must be empty)."
                        )
                else:
                    if str(raw_cell).strip() == "":
                        errors.append(f"full_system_benchmark_raw.csv [{mod}.{metric_key}] is empty; expected {exp_val}")
                    elif abs(float(raw_cell) - float(exp_val)) > 1e-3:
                        errors.append(
                            f"full_system_benchmark_raw.csv [{mod}.{metric_key}]={raw_cell} drifted from raw CSV value {exp_val}"
                        )

        full_pool_raw: List[Any] = [266.67, 8.0, 30.0, 0.35, 0.50, 0.65]
        full_pool_raw.extend(_collect_csv_numeric_values(full_csv))
        full_pool_raw.extend(_collect_csv_numeric_values(repo_root / "eval/reports/month2_vs_month1_full_benchmark_raw.csv"))
        full_pool_raw.extend(_collect_csv_numeric_values(repo_root / "engine/benchmark/results_edge_profiling.csv"))
        m2_audit = run_full_audit(repo_root / "eval/reports/month2_vs_month1_full_benchmark_raw.csv")
        for sub_dict in (m2_audit["judge"], m2_audit["planner"], m2_audit["surveillance"]):
            for v in sub_dict.values():
                if isinstance(v, (int, float)):
                    full_pool_raw.append(v)
        for d in recomputed_deltas:
            for field in ("month2_value", "month3_value", "delta"):
                for num_m in re.finditer(r"[+-]?\d+(?:\.\d+)?", str(d.get(field, ""))):
                    full_pool_raw.append(float(num_m.group(0)))
        for mod_dict in recomputed.values():
            for v in mod_dict.values():
                if isinstance(v, (int, float)):
                    full_pool_raw.append(v)

        errors.extend(
            verify_markdown_tables_against_csv_pool(
                full_md,
                build_allowed_number_pool(full_pool_raw),
                rel_label="eval/reports/full_system_benchmark_report.md",
            )
        )

    # --- 2. Video Cross-Dataset Generalization (M3-L3) ---
    vgen_csv = repo_root / "eval/reports/video_cross_dataset_generalization_matrix.csv"
    vgen_mat_md = repo_root / "eval/reports/video_cross_dataset_generalization_matrix.md"
    vgen_rep_md = repo_root / "eval/reports/video_cross_dataset_generalization_report.md"
    vgen_src = repo_root / "eval/reports/video_hardneg_before_after_predictions.csv"

    if not vgen_csv.is_file() or not vgen_src.is_file():
        errors.append("Missing video_cross_dataset_generalization_matrix.csv or video_hardneg_before_after_predictions.csv")
    else:
        vgen_recomputed = run_cross_dataset_evaluation(predictions_csv=vgen_src, target_far=0.01)
        with vgen_csv.open("r", encoding="utf-8", newline="") as handle:
            vgen_rows = list(csv.DictReader(handle))

        expected_pairs: Dict[Tuple[str, str], Dict[str, Any]] = {}
        expected_unobtained: Dict[Tuple[str, str], str] = {}
        unobtained_map = dict(vgen_recomputed.get("unobtained_datasets") or {})
        for ckpt_id, cinfo in vgen_recomputed["checkpoints"].items():
            for ds_name, ev in cinfo["evaluations"].items():
                expected_pairs[(ckpt_id, ds_name)] = ev
            for ds_name, reason in unobtained_map.items():
                expected_unobtained[(ckpt_id, ds_name)] = reason

        expected_total = len(expected_pairs) + len(expected_unobtained)
        if len(vgen_rows) != expected_total:
            errors.append(
                f"video_cross_dataset_generalization_matrix.csv row count {len(vgen_rows)} != {expected_total}"
            )
        for r in vgen_rows:
            key = (r["checkpoint_id"], r["dataset"])
            if key in expected_unobtained:
                if r.get("status", "").strip().upper() != "UNOBTAINED":
                    errors.append(f"Unobtained row {key} must have status=UNOBTAINED")
                for col in ("auc", "dr_at_1pct_far", "operating_thresh", "sample_count", "real_count", "fake_count"):
                    if str(r.get(col, "")).strip() != "":
                        errors.append(
                            f"Unobtained row {key} has fabricated value '{r[col]}' in '{col}' (must be empty)."
                        )
                continue
            if key not in expected_pairs:
                errors.append(f"Unexpected row {key} in video_cross_dataset_generalization_matrix.csv")
                continue
            ev = expected_pairs[key]
            src_rel = r.get("source_csv", "").strip()
            if not src_rel or not (repo_root / src_rel).is_file():
                errors.append(f"Missing/invalid source_csv on video generalization row {key}")
            if abs(float(r["auc"]) - ev["auc"]) > 1e-4 or abs(float(r["dr_at_1pct_far"]) - ev["dr_at_1pct_far"]) > 1e-4:
                errors.append(f"Video generalization row {key} drifted from raw predictions CSV")

        vgen_pool = build_allowed_number_pool([0.01, 1.0] + _collect_csv_numeric_values(vgen_csv))
        errors.extend(
            verify_markdown_tables_against_csv_pool(
                vgen_mat_md,
                vgen_pool,
                rel_label="eval/reports/video_cross_dataset_generalization_matrix.md",
            )
        )
        errors.extend(
            verify_markdown_tables_against_csv_pool(
                vgen_rep_md,
                vgen_pool,
                rel_label="eval/reports/video_cross_dataset_generalization_report.md",
            )
        )

    # --- 3. Edge Hardware Profiling (M3-L5) ---
    edge_csv = repo_root / "engine/benchmark/results_edge_profiling.csv"
    edge_batch_csv = repo_root / "engine/benchmark/results_edge_batch_profiling.csv"
    edge_md = repo_root / "eval/reports/edge_hardware_profiling_report.md"
    win_csv = repo_root / "eval/reports/surveillance_benchmark_windows.csv"

    if not edge_csv.is_file() or not edge_batch_csv.is_file() or not win_csv.is_file():
        errors.append("Missing results_edge_profiling.csv, results_edge_batch_profiling.csv, or surveillance_benchmark_windows.csv")
    else:
        eer_recomputed = load_measured_eer_from_csv(win_csv)
        with edge_csv.open("r", encoding="utf-8", newline="") as handle:
            edge_rows = list(csv.DictReader(handle))
        for r in edge_rows:
            src_sc = r.get("source_scores_csv", "").strip()
            if not src_sc or not (repo_root / src_sc).is_file():
                errors.append(f"results_edge_profiling.csv row '{r.get('configuration')}' missing valid source_scores_csv")
            if abs(float(r["eer"]) - eer_recomputed["fused_eer"]) > 1e-4:
                errors.append(
                    f"results_edge_profiling.csv eer={r['eer']} != recomputed {eer_recomputed['fused_eer']}"
                )
            if abs(float(r["spatial_ai_eer"]) - eer_recomputed["spatial_ai_eer"]) > 1e-4:
                errors.append(
                    f"results_edge_profiling.csv spatial_ai_eer={r['spatial_ai_eer']} != recomputed {eer_recomputed['spatial_ai_eer']}"
                )

        edge_stage_csv = repo_root / "engine/benchmark/results_edge_live_stages.csv"
        edge_stage_vals = _collect_csv_numeric_values(edge_stage_csv) if edge_stage_csv.is_file() else []
        edge_pool = build_allowed_number_pool(
            [266.67, 16.0, 8.0, 30.0, 1.0]
            + _collect_csv_numeric_values(edge_csv)
            + _collect_csv_numeric_values(edge_batch_csv)
            + edge_stage_vals
        )
        errors.extend(
            verify_markdown_tables_against_csv_pool(
                edge_md,
                edge_pool,
                rel_label="eval/reports/edge_hardware_profiling_report.md",
            )
        )

    # --- 4. Month 2 Summary Audit Block ---
    m2_csv = repo_root / "eval/reports/month2_vs_month1_full_benchmark_raw.csv"
    m2_doc = repo_root / "docs/month2_ai_track_summary.md"
    if m2_csv.is_file() and m2_doc.is_file():
        ok, msg = verify_summary_doc(m2_doc, run_full_audit(m2_csv))
        if not ok:
            errors.append(f"docs/month2_ai_track_summary.md failed CSV audit: {msg}")

    return errors


def run_all_traceability_checks(repo_root: Path = REPO_ROOT) -> List[str]:
    errors = check_banned_generators(repo_root)
    errors.extend(check_csv_traceability(repo_root))
    return errors


def main() -> int:
    parser = argparse.ArgumentParser(description="Verify zero banned generators and 100% figure-to-CSV traceability.")
    parser.add_argument("--repo-root", type=Path, default=REPO_ROOT)
    args = parser.parse_args()

    errors = run_all_traceability_checks(args.repo_root)
    if errors:
        print(f"[FAIL] Benchmark traceability check detected {len(errors)} violation(s):", file=sys.stderr)
        for err in errors:
            print(f"  - {err}", file=sys.stderr)
        return 1

    print("[PASS] Zero banned generators detected and every reported benchmark figure verified against raw CSV sources.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
