"""
AEGIS Week 14 Task 6 — 7-Gate CI Security Audit & Blocked-PR Recipe Helper
==========================================================================

Validates all 7 required security gates defined across
``.github/workflows/ci-security-supply-chain.yml`` and
``.github/workflows/ci-security-gates.yml``:

  1. Gitleaks Secret Scan (``secrets-scan``)
  2. Python & npm Dependency Audit (``dependency-audit``)
  3. Trivy Misconfig, Container Scan & CycloneDX SBOM (``trivy-and-sbom``)
  4. Prompt & Payload Injection Suite (``injection-suite``)
  5. Gateway Validator Suite (``validator-suite``)
  6. Adversarial Robustness Smoke Tests (``robustness-smoke``)
  7. mTLS Connection Audit (``mtls-connection-audit``)

Usage:
    python security/tests/verify_7_ci_gates.py --run-local --json-out eval/reports/ci_7_gates_local_audit.json
    python security/tests/verify_7_ci_gates.py --show-fail-demos
"""

from __future__ import annotations

import argparse
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
import json
from pathlib import Path
import subprocess
import sys
import time
from typing import Any, Dict, List, Optional

import yaml

REPO_ROOT = Path(__file__).resolve().parents[2]
GATES_WF = REPO_ROOT / ".github" / "workflows" / "ci-security-gates.yml"
SUPPLY_WF = REPO_ROOT / ".github" / "workflows" / "ci-security-supply-chain.yml"


@dataclass
class GateAuditResult:
    gate_number: int
    gate_name: str
    workflow_file: str
    job_id: str
    unconditional_triggers: bool
    fail_closed_configured: bool
    local_verification_mode: str
    local_passed: Optional[bool]
    elapsed_s: float
    detail: str


FAIL_DEMO_RECIPES: List[Dict[str, str]] = [
    {
        "gate": "1. Secret scan (Gitleaks Secret Scan)",
        "branch": "test/demo-fail-gate1-secret",
        "change": "Add a temporary file `demo_leak.txt` containing an un-allowlisted synthetic AWS key (`'AKIA' + 'IOSFODNN7EXAMPLE'`) assembled literally in that throwaway PR only.",
        "expected_failure": "Job `Gitleaks Secret Scan` exits `1` (`leaks found: 1`).",
    },
    {
        "gate": "2. Dependency audit (Python & npm Dependency Audit)",
        "branch": "test/demo-fail-gate2-dep",
        "change": "Temporarily pin an older vulnerable version in `security/requirements.txt` (e.g. `cryptography==41.0.0` or `urllib3==1.26.4`).",
        "expected_failure": "Job `Python & npm Dependency Audit` exits `1` via `pip-audit`.",
    },
    {
        "gate": "3. Container scan (Trivy Misconfig, Container Scan & CycloneDX SBOM)",
        "branch": "test/demo-fail-gate3-container",
        "change": "Temporarily add `USER root` at the bottom of `security/gateway/validator/Dockerfile` (and/or remove `read_only: true` in `docker-compose.yml`).",
        "expected_failure": "Job `Trivy Misconfig, Container Scan & CycloneDX SBOM` exits `1` on `trivy config --severity HIGH,CRITICAL --exit-code 1`.",
    },
    {
        "gate": "4. Injection suite (Prompt & Payload Injection Suite)",
        "branch": "test/demo-fail-gate4-injection",
        "change": "Temporarily add `def test_demo_gate4_blocks_injection(): assert False` inside `security/tests/test_llm_prompt_defenses.py`.",
        "expected_failure": "Job `Prompt & Payload Injection Suite` fails pytest exit `1`.",
    },
    {
        "gate": "5. Validator tests (Gateway Validator Suite)",
        "branch": "test/demo-fail-gate5-validator",
        "change": "Temporarily add `def test_demo_gate5_blocks_validator(): assert False` inside `security/gateway/validator/tests/test_magic_bytes.py`.",
        "expected_failure": "Job `Gateway Validator Suite` fails pytest exit `1`.",
    },
    {
        "gate": "6. Robustness smoke test (Adversarial Robustness Smoke Tests)",
        "branch": "test/demo-fail-gate6-robustness",
        "change": "Temporarily add `def test_demo_gate6_blocks_robustness(): assert False` inside `eval/tests/test_robustness_perturbations.py`.",
        "expected_failure": "Job `Adversarial Robustness Smoke Tests` fails pytest exit `1`.",
    },
    {
        "gate": "7. mTLS connection audit (mTLS Connection Audit)",
        "branch": "test/demo-fail-gate7-mtls",
        "change": "Temporarily add a plaintext `http://detector_image:8000` URL or `ports: - \"8001:8000\"` in `docker-compose.yml`, or assert False in `security/tests/test_full_mtls_mesh.py`.",
        "expected_failure": "Job `mTLS Connection Audit` fails `audit_mesh_connections.py --self-test` / pytest exit `1`.",
    },
]


def _load_wf(path: Path) -> dict:
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    if True in data and "on" not in data:
        data["on"] = data.pop(True)
    return data


def _is_unconditional(wf: dict) -> bool:
    triggers = wf.get("on", {})
    for ev in ("pull_request", "push"):
        cfg = triggers.get(ev) or {}
        if "main" not in (cfg.get("branches") or []):
            return False
        if "paths" in cfg or "paths-ignore" in cfg:
            return False
    return True


def _run_cmd(cmd: List[str], *, cwd: Path = REPO_ROOT) -> tuple[bool, float, str]:
    t0 = time.perf_counter()
    res = subprocess.run(
        cmd,
        cwd=str(cwd),
        capture_output=True,
        text=True,
        timeout=300,
    )
    dt = round(time.perf_counter() - t0, 2)
    tail = (res.stdout + "\n" + res.stderr).strip().splitlines()[-3:]
    return res.returncode == 0, dt, " | ".join(tail)


def audit_seven_gates(*, run_local: bool) -> Dict[str, Any]:
    gates_wf = _load_wf(GATES_WF)
    supply_wf = _load_wf(SUPPLY_WF)
    py = sys.executable

    gate_specs = [
        (
            1,
            "Gitleaks Secret Scan",
            SUPPLY_WF.name,
            "secrets-scan",
            supply_wf,
            "policy+ci_runner_only",
            [py, "-m", "pytest", "security/tests/test_required_security_ci_gates.py", "-k", "seven_ci_security_gates", "-q"],
            REPO_ROOT,
        ),
        (
            2,
            "Python & npm Dependency Audit",
            SUPPLY_WF.name,
            "dependency-audit",
            supply_wf,
            "policy+pin_tests",
            [py, "-m", "pytest", "security/tests/test_supply_chain_hardening.py", "-k", "requirements_files_use_exact_pins", "-q"],
            REPO_ROOT,
        ),
        (
            3,
            "Trivy Misconfig, Container Scan & CycloneDX SBOM",
            SUPPLY_WF.name,
            "trivy-and-sbom",
            supply_wf,
            "policy+container_tests",
            [
                py,
                "-m",
                "pytest",
                "security/tests/test_supply_chain_hardening.py",
                "security/tests/test_container_secret_audit.py",
                "-q",
            ],
            REPO_ROOT,
        ),
        (
            4,
            "Prompt & Payload Injection Suite",
            GATES_WF.name,
            "injection-suite",
            gates_wf,
            "full_local_pytest",
            [
                py,
                "-m",
                "pytest",
                "security/tests/test_llm_prompt_defenses.py",
                "security/tests/test_week14_llm_redteam.py",
                "security/tests/test_live_judge_study_b_mitigations.py",
                "mcp/tests/test_mcp_security_hardening.py",
                "eval/tests/test_poisoning_and_alignment_study_b.py",
                "security/tests/test_required_security_ci_gates.py",
                "security/tests/test_month3_pentest.py",
                "-q",
            ],
            REPO_ROOT,
        ),
        (
            5,
            "Gateway Validator Suite",
            GATES_WF.name,
            "validator-suite",
            gates_wf,
            "full_local_pytest",
            [py, "-m", "pytest", "tests/", "-q"],
            REPO_ROOT / "security" / "gateway" / "validator",
        ),
        (
            6,
            "Adversarial Robustness Smoke Tests",
            GATES_WF.name,
            "robustness-smoke",
            gates_wf,
            "full_local_pytest",
            [
                py,
                "-m",
                "pytest",
                "eval/tests/test_robustness_perturbations.py",
                "eval/tests/test_adaptive_robustness_v2.py",
                "-q",
            ],
            REPO_ROOT,
        ),
        (
            7,
            "mTLS Connection Audit",
            GATES_WF.name,
            "mtls-connection-audit",
            gates_wf,
            "full_local_pytest+audit",
            [
                py,
                "-m",
                "pytest",
                "security/tests/test_full_mtls_mesh.py",
                "security/tests/test_detector_mtls.py",
                "security/tests/test_inter_service_mtls.py",
                "security/tests/test_mtls.py",
                "-q",
            ],
            REPO_ROOT,
        ),
    ]

    results: List[GateAuditResult] = []
    for num, name, wf_name, job_id, wf_obj, mode, cmd, cwd in gate_specs:
        job = (wf_obj.get("jobs") or {}).get(job_id, {})
        uncond = _is_unconditional(wf_obj) and ("if" not in job or "false" not in str(job["if"]).lower())
        fail_closed = (job.get("continue-on-error") is not True) and all(
            s.get("continue-on-error") is not True for s in job.get("steps", [])
        )
        passed: Optional[bool] = None
        elapsed = 0.0
        detail = f"configured={job.get('name') == name}"
        if run_local:
            passed, elapsed, tail = _run_cmd(cmd, cwd=cwd)
            detail = tail
        results.append(
            GateAuditResult(
                gate_number=num,
                gate_name=name,
                workflow_file=wf_name,
                job_id=job_id,
                unconditional_triggers=uncond,
                fail_closed_configured=fail_closed,
                local_verification_mode=mode,
                local_passed=passed,
                elapsed_s=elapsed,
                detail=detail,
            )
        )

    return {
        "audit": "week14_task6_7_ci_security_gates",
        "generated_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "all_unconditional": all(r.unconditional_triggers for r in results),
        "all_fail_closed": all(r.fail_closed_configured for r in results),
        "local_run_executed": run_local,
        "local_passed_count": sum(1 for r in results if r.local_passed is True),
        "gates": [asdict(r) for r in results],
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="Verify all 7 AEGIS CI security gates")
    parser.add_argument("--run-local", action="store_true", help="Execute local checks for each gate")
    parser.add_argument("--json-out", type=Path, default=None, help="Write JSON audit report")
    parser.add_argument("--show-fail-demos", action="store_true", help="Print the 7 blocked-PR recipes")
    args = parser.parse_args()

    if args.show_fail_demos:
        for item in FAIL_DEMO_RECIPES:
            print(f"\n[{item['gate']}] branch={item['branch']}")
            print(f"  Change:   {item['change']}")
            print(f"  Expected: {item['expected_failure']}")
        return

    report = audit_seven_gates(run_local=args.run_local)
    print(
        f"=== AEGIS 7 CI Security Gates Audit | unconditional={report['all_unconditional']} "
        f"| fail_closed={report['all_fail_closed']} | local_passed={report['local_passed_count']}/7 ==="
    )
    for row in report["gates"]:
        st = "PASS" if row["local_passed"] else ("CFG_ONLY" if row["local_passed"] is None else "FAIL")
        print(
            f"  Gate {row['gate_number']}: [{st:8s}] {row['gate_name']} "
            f"({row['workflow_file']}#{row['job_id']}, {row['elapsed_s']}s) -> {row['detail']}"
        )

    if args.json_out is not None:
        args.json_out.parent.mkdir(parents=True, exist_ok=True)
        args.json_out.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
        print(f"Saved report: {args.json_out}")

    if args.run_local and report["local_passed_count"] != 7:
        sys.exit(1)


if __name__ == "__main__":
    main()
