"""
eval/tests/test_benchmark_traceability_ci.py
============================================
CI Regression & Traceability Guard Suite for Month 4 Task 5 (M3-L1, M3-L3, M3-L5).

Verifies:
  1. Zero banned simulated/constant generators across `eval/` and `engine/benchmark/`.
  2. Static scanner catches simulated functions, RNG calls, banned M3-L1/M3-L5 constants,
     and numeric `.get(key, <number>)` fallbacks while ignoring docstrings/comments.
  3. Every reported figure in `full_system_benchmark_report.md`,
     `video_cross_dataset_generalization_matrix.md`,
     `video_cross_dataset_generalization_report.md`,
     `edge_hardware_profiling_report.md`, and `docs/month2_ai_track_summary.md`
     traces back to an existing raw CSV source.
  4. Fabricated / untraceable numbers in Markdown report tables are caught and rejected.
  5. Eval and engine benchmark scripts fail closed when CSV/video inputs are missing.
  6. `.github/workflows/ci-tests.yml` defines an unconditional `eval-traceability` job
     executing `eval/scripts/verify_benchmark_traceability.py`.
"""

from __future__ import annotations

from pathlib import Path
import pytest
import yaml

from engine.benchmark.run_benchmark import compute_accuracy, compute_eer as run_bench_eer, load_video_dataset
from eval.scripts.generate_edge_profiling_pdf import load_edge_profiling_csvs
from eval.scripts.verify_benchmark_traceability import (
    REPO_ROOT,
    build_allowed_number_pool,
    check_banned_generators,
    check_csv_traceability,
    run_all_traceability_checks,
    scan_python_source_for_banned_patterns,
    verify_markdown_tables_against_csv_pool,
)


def test_repo_passes_all_banned_generator_and_csv_traceability_checks():
    """Full repository check must return zero violations."""
    assert check_banned_generators(REPO_ROOT) == []
    assert check_csv_traceability(REPO_ROOT) == []
    assert run_all_traceability_checks(REPO_ROOT) == []


def test_scanner_catches_banned_generators_and_ignores_docstrings():
    """Verify static scanner catches RNG, banned functions, constants, and numeric .get defaults."""
    clean_with_docstring = '''
"""Removed simulate_model_inference, np.random.beta, expected_eer, and 147.2 fallback."""
def load_csv(row):
    return float(row["score"]), row.get("optional_col")
'''
    assert scan_python_source_for_banned_patterns(clean_with_docstring) == []

    bad_rng = "import numpy as np\nx = np.random.beta(0.5, 4.5, 150)\n"
    errs_rng = scan_python_source_for_banned_patterns(bad_rng)
    assert any("numpy RNG" in e for e in errs_rng)

    bad_sim = "def simulate_model_inference(rows):\n    return []\n"
    errs_sim = scan_python_source_for_banned_patterns(bad_sim)
    assert any("simulate_model_inference" in e for e in errs_sim)

    bad_eer_key = "cfg = {'expected_eer': 0.055}\n"
    errs_eer = scan_python_source_for_banned_patterns(bad_eer_key)
    assert any("expected_eer" in e for e in errs_eer)

    bad_get_fallback = "def f(row):\n    return row.get('latency_ms', 147.2)\n"
    errs_get = scan_python_source_for_banned_patterns(bad_get_fallback)
    assert any("banned numeric fallback" in e for e in errs_get)


def test_markdown_table_verifier_rejects_untraceable_figures(tmp_path):
    """Verify figure-to-CSV checker flags invented numbers in Markdown tables."""
    pool = build_allowed_number_pool([200, 0.645, 0.743, 0.3042])
    valid_md = tmp_path / "valid_report.md"
    valid_md.write_text(
        "| Modality | Test Size (N) | Balanced Accuracy | ROC-AUC | Mean Latency (ms) |\n"
        "| :--- | ---: | ---: | ---: | ---: |\n"
        "| Image | 200 | 64.5% | 0.7430 | N/A |\n",
        encoding="utf-8",
    )
    assert verify_markdown_tables_against_csv_pool(valid_md, pool) == []

    fabricated_md = tmp_path / "fabricated_report.md"
    fabricated_md.write_text(
        "| Modality | Test Size (N) | Balanced Accuracy | ROC-AUC | Mean Latency (ms) |\n"
        "| :--- | ---: | ---: | ---: | ---: |\n"
        "| Image | 300 | 95.0% | 0.9879 | 39.9 |\n",
        encoding="utf-8",
    )
    errs = verify_markdown_tables_against_csv_pool(fabricated_md, pool)
    assert len(errs) == 4
    assert any("95.0%" in e for e in errs)
    assert any("0.9879" in e for e in errs)
    assert any("39.9" in e for e in errs)


def test_engine_benchmark_and_pdf_scripts_fail_closed_on_missing_inputs(tmp_path):
    """Verify engine/benchmark/run_benchmark.py and generate_edge_profiling_pdf.py fail closed."""
    with pytest.raises(FileNotFoundError):
        load_video_dataset(limit=5, manifest_path=tmp_path / "missing_manifest.csv")

    with pytest.raises(ValueError):
        run_bench_eer([], [])

    with pytest.raises(ValueError):
        compute_accuracy([], [])

    with pytest.raises(FileNotFoundError):
        load_edge_profiling_csvs(
            pareto_csv=tmp_path / "missing_pareto.csv",
            batch_csv=tmp_path / "missing_batch.csv",
        )


def test_ci_tests_workflow_enforces_eval_traceability_gate():
    """Verify .github/workflows/ci-tests.yml defines an unconditional eval-traceability job."""
    wf_path = REPO_ROOT / ".github" / "workflows" / "ci-tests.yml"
    assert wf_path.is_file()
    wf = yaml.safe_load(wf_path.read_text(encoding="utf-8"))
    if True in wf and "on" not in wf:
        wf["on"] = wf.pop(True)

    jobs = wf.get("jobs", {})
    assert "eval-traceability" in jobs, "Missing eval-traceability job in ci-tests.yml"
    job = jobs["eval-traceability"]
    assert job.get("continue-on-error") is not True

    steps_run = "\n".join(str(s.get("run", "")) for s in job.get("steps", []))
    assert "eval/scripts/verify_benchmark_traceability.py" in steps_run
    assert "eval/tests/test_benchmark_traceability_ci.py" in steps_run
