#!/usr/bin/env python3
"""
scripts/verify_release_readiness.py
===================================
Fail-closed pre-tag readiness gate for AEGIS `v1.0-defense` (Month 4 Week 4, Dev Task 2).

Checks:
  1. `model_registry/registry.json` is frozen (`freeze.frozen == true`) and active
     checkpoint/calibrator/manifest SHA-256 digests match files on disk.
  2. `RELEASE_NOTES.md` exists and cites the exact freeze tag plus every active
     frozen checkpoint & calibrator SHA-256 (16-hex prefix or full 64-hex).
  3. `eval/scripts/verify_benchmark_traceability.py` passes (0 violations).
  4. `eval/reports/final_smoke_regression_results.json` reports `all_within_tolerance == true`
     (and optionally matches `git rev-parse HEAD` when `--strict-commit` is passed).
  5. `engine/benchmark/results_edge_profiling.json` carries `[EMULATION - EDGE CAPPED]`
     (or `[HARDWARE: NVIDIA JETSON]`) and includes full live-pipeline stage timings
     (`hash_chain`, `face_detect`, `prnu_per_frame`).
  6. `web/e2e/reports/accessibility-report.md` confirms zero critical and zero serious
     WCAG 2.1 AA violations.
  7. Optional (`--run-security-gates`): runs `security/tests/verify_7_ci_gates.py --run-local`.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import subprocess
import sys
from pathlib import Path
from typing import Any, Dict, List, Tuple

REPO_ROOT = Path(__file__).resolve().parent.parent


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def check_registry_freeze(repo_root: Path = REPO_ROOT) -> Tuple[bool, str, Dict[str, Any]]:
    reg_path = repo_root / "model_registry" / "registry.json"
    if not reg_path.is_file():
        return False, "model_registry/registry.json missing", {}
    data = json.loads(reg_path.read_text(encoding="utf-8"))
    freeze = data.get("freeze") or {}
    if not freeze.get("frozen"):
        return False, "model_registry/registry.json is NOT frozen (freeze.frozen != true)", {}
    frozen_active = freeze.get("frozen_active") or {}
    if not frozen_active:
        return False, "freeze.frozen_active is empty", {}
    mismatches: List[str] = []
    for det_name, meta in sorted(frozen_active.items()):
        for p_key, h_key in (
            ("checkpoint_path", "checkpoint_sha256"),
            ("calibration_path", "calibration_sha256"),
            ("manifest_path", "manifest_sha256"),
        ):
            rel = meta.get(p_key)
            expected = meta.get(h_key)
            if not rel or not expected:
                mismatches.append(f"{det_name}.{p_key}: missing metadata")
                continue
            target = repo_root / rel
            if not target.is_file():
                mismatches.append(f"{det_name}.{p_key}: file missing ({rel})")
                continue
            actual = _sha256_file(target)
            if actual != expected:
                mismatches.append(f"{det_name}.{p_key}: SHA-256 mismatch")
    if mismatches:
        return False, "Artifact hash mismatches: " + "; ".join(mismatches), freeze
    return True, f"Frozen tag={freeze.get('freeze_tag')} ({len(frozen_active)} active detectors verified)", freeze


def check_release_notes_hashes(freeze: Dict[str, Any], repo_root: Path = REPO_ROOT) -> Tuple[bool, str]:
    rn_path = repo_root / "RELEASE_NOTES.md"
    if not rn_path.is_file():
        return False, "RELEASE_NOTES.md missing"
    text = rn_path.read_text(encoding="utf-8")
    missing: List[str] = []
    freeze_tag = freeze.get("freeze_tag")
    if freeze_tag and freeze_tag not in text:
        missing.append(f"freeze_tag:{freeze_tag}")
    for det_name, meta in sorted((freeze.get("frozen_active") or {}).items()):
        for h_key in ("checkpoint_sha256", "calibration_sha256"):
            digest = str(meta.get(h_key) or "")
            if digest and digest[:16] not in text:
                missing.append(f"{det_name}.{h_key}:{digest[:16]}")
    if missing:
        return False, "RELEASE_NOTES.md missing frozen hashes: " + ", ".join(missing)
    return True, "RELEASE_NOTES.md matches all frozen checkpoint & calibrator SHA-256 digests"


def check_smoke_report(repo_root: Path = REPO_ROOT, *, strict_commit: bool = False) -> Tuple[bool, str]:
    smoke_path = repo_root / "eval" / "reports" / "final_smoke_regression_results.json"
    if not smoke_path.is_file():
        return False, "eval/reports/final_smoke_regression_results.json missing"
    data = json.loads(smoke_path.read_text(encoding="utf-8"))
    if not data.get("all_within_tolerance"):
        return False, "final_smoke_regression_results.json has all_within_tolerance != true"
    if strict_commit:
        proc = subprocess.run(
            ["git", "rev-parse", "HEAD"],
            cwd=str(repo_root),
            capture_output=True,
            text=True,
            check=False,
        )
        head = proc.stdout.strip()
        recorded = (data.get("provenance") or {}).get("git_commit")
        if recorded != head:
            return False, f"Smoke commit {recorded} != HEAD {head}"
    return True, f"Smoke & regression PASS (mode={data.get('mode')})"


def check_edge_profiling(repo_root: Path = REPO_ROOT) -> Tuple[bool, str]:
    edge_path = repo_root / "engine" / "benchmark" / "results_edge_profiling.json"
    if not edge_path.is_file():
        return False, "engine/benchmark/results_edge_profiling.json missing"
    data = json.loads(edge_path.read_text(encoding="utf-8"))
    mode = str(data.get("hardware_mode") or "")
    if mode not in ("[EMULATION - EDGE CAPPED]", "[HARDWARE: NVIDIA JETSON]"):
        return False, f"Edge profiling hardware_mode='{mode}' must be '[EMULATION - EDGE CAPPED]' or '[HARDWARE: NVIDIA JETSON]'"
    stages = data.get("live_stage_table") or []
    if not stages:
        return False, "Edge profiling missing live_stage_table (hash-chain, face detection, PRNU)"
    joined = " ".join(str(s.get("stage", "")).lower() for s in stages)
    for token in ("hash", "face", "prnu", "swin", "rppg"):
        if token not in joined:
            return False, f"live_stage_table missing required stage '{token}'"
    return True, f"Edge profiling verified ({mode}, {len(stages)} stage rows)"


def check_accessibility_report(repo_root: Path = REPO_ROOT) -> Tuple[bool, str]:
    axe_json = repo_root / "web" / "e2e" / "reports" / "axe-results.json"
    if axe_json.is_file():
        rows = json.loads(axe_json.read_text(encoding="utf-8"))
        bad = [
            f"{k}(crit={v.get('critical')},ser={v.get('serious')})"
            for k, v in rows.items()
            if (v.get("critical", 0) > 0 or v.get("serious", 0) > 0)
        ]
        if bad:
            return False, "axe-results.json contains blocking violations: " + ", ".join(bad)
        return True, f"axe-results.json verified ({len(rows)} surfaces, 0 critical/serious)"

    md_path = repo_root / "web" / "e2e" / "reports" / "accessibility-report.md"
    if not md_path.is_file():
        return False, "web/e2e/reports/accessibility-report.md missing"
    text = md_path.read_text(encoding="utf-8")
    if re.search(r"zero critical or serious violations", text, re.IGNORECASE):
        return True, "accessibility-report.md confirms zero critical/serious violations"
    return False, "accessibility-report.md does not confirm zero critical/serious violations"


def run_subprocess_gate(cmd: List[str], label: str, repo_root: Path = REPO_ROOT) -> Tuple[bool, str]:
    proc = subprocess.run(cmd, cwd=str(repo_root), capture_output=True, text=True, check=False)
    if proc.returncode != 0:
        tail = (proc.stderr or proc.stdout).strip().splitlines()[-1:] or [f"exit {proc.returncode}"]
        return False, f"{label} failed: {tail[0]}"
    return True, f"{label} passed"


def evaluate_release_readiness(
    repo_root: Path = REPO_ROOT,
    *,
    strict_commit: bool = False,
    run_traceability: bool = True,
    run_security_gates: bool = False,
) -> Tuple[bool, List[Dict[str, Any]]]:
    checks: List[Dict[str, Any]] = []

    ok_reg, msg_reg, freeze = check_registry_freeze(repo_root)
    checks.append({"check": "registry_freeze", "passed": ok_reg, "detail": msg_reg})

    ok_rn, msg_rn = check_release_notes_hashes(freeze, repo_root) if freeze else (False, "Skipped (registry not frozen)")
    checks.append({"check": "release_notes_hashes", "passed": ok_rn, "detail": msg_rn})

    ok_smk, msg_smk = check_smoke_report(repo_root, strict_commit=strict_commit)
    checks.append({"check": "smoke_and_regression", "passed": ok_smk, "detail": msg_smk})

    ok_edge, msg_edge = check_edge_profiling(repo_root)
    checks.append({"check": "edge_live_profiling", "passed": ok_edge, "detail": msg_edge})

    ok_a11y, msg_a11y = check_accessibility_report(repo_root)
    checks.append({"check": "accessibility_wcag_aa", "passed": ok_a11y, "detail": msg_a11y})

    if run_traceability:
        ok_tr, msg_tr = run_subprocess_gate(
            [sys.executable, "eval/scripts/verify_benchmark_traceability.py"],
            "verify_benchmark_traceability.py",
            repo_root,
        )
        checks.append({"check": "benchmark_traceability", "passed": ok_tr, "detail": msg_tr})

    if run_security_gates:
        ok_sec, msg_sec = run_subprocess_gate(
            [sys.executable, "security/tests/verify_7_ci_gates.py", "--run-local"],
            "verify_7_ci_gates.py --run-local",
            repo_root,
        )
        checks.append({"check": "security_7_gates", "passed": ok_sec, "detail": msg_sec})

    return all(c["passed"] for c in checks), checks


def main() -> int:
    parser = argparse.ArgumentParser(description="Verify AEGIS v1.0-defense release readiness.")
    parser.add_argument("--strict-commit", action="store_true", help="Require smoke report commit == HEAD.")
    parser.add_argument("--skip-traceability", action="store_true")
    parser.add_argument("--run-security-gates", action="store_true")
    args = parser.parse_args()

    passed, checks = evaluate_release_readiness(
        REPO_ROOT,
        strict_commit=args.strict_commit,
        run_traceability=not args.skip_traceability,
        run_security_gates=args.run_security_gates,
    )
    for c in checks:
        status = "PASS" if c["passed"] else "FAIL"
        print(f"[{status}] {c['check']}: {c['detail']}")
    if not passed:
        print("\n[FAIL] Release readiness gate blocked v1.0-defense.", file=sys.stderr)
        return 1
    print("\n[PASS] All checked release readiness gates passed.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

