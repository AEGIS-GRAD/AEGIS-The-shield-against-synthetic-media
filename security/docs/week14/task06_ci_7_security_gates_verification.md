# Week 14 · Task 6 — Verify All 7 CI Security Gates Pass & Blocked-PR Verification Guide

> **Task Metadata**
> - **Task:** `Week 14 · Task 6` (`M4 · W14 · T6`)
> - **Owner:** Omar Alaa
> - **Status:** Hardening & Local Verification Complete (`2026-12-16`) · Live GitHub 7-PR Blocking Demos & Branch Protection Confirmation Pending Remaining Tasks 1/3/4/5 Merges
> - **Branch:** `ci/m4-w2-cyber-t6-verify-7-gates`
> - **Primary Artifacts:** `.github/workflows/ci-security-gates.yml`, `.github/workflows/ci-security-supply-chain.yml`, `security/tests/test_required_security_ci_gates.py`, `security/tests/verify_7_ci_gates.py`, `eval/reports/ci_7_gates_local_audit.json`

---

## Summary
Audits and hardens all **7 required CI security gates** across [`.github/workflows/ci-security-supply-chain.yml`](../../../.github/workflows/ci-security-supply-chain.yml) and [`.github/workflows/ci-security-gates.yml`](../../../.github/workflows/ci-security-gates.yml), upgrades [`test_required_security_ci_gates.py`](../../../security/tests/test_required_security_ci_gates.py) so every gate is verified unconditional (zero `paths:` filters) and fail-closed (no `continue-on-error: true` or masked exits), adds manual `workflow_dispatch` + `concurrency` + `permissions` on the supply-chain workflow, runs a local verification battery across all 7 gates (`7/7` local checks passing), and provides reproducible 1-change fail demos for every gate on GitHub.

---

## The 7 Required CI Security Gates

| # | Task 6 Gate Name | GitHub Check Name (`job.name`) | Workflow File & Job ID | Enforcement / Exit Condition | Local Verification Result |
|---:|---|---|---|---|---|
| 1 | **Secret scan** | `Gitleaks Secret Scan` | `ci-security-supply-chain.yml#secrets-scan` | `gitleaks detect --log-opts="HEAD" --exit-code 1` | Policy + fail-closed verified (`1.11s`) *(Gitleaks binary executes on GitHub Linux runner)* |
| 2 | **Dependency audit** | `Python & npm Dependency Audit` | `ci-security-supply-chain.yml#dependency-audit` | `pip-audit` (`status=1` fail loop) + `npm audit --omit=dev --audit-level=critical` | Policy + exact-pin tests (`1/1` passed, `5.49s`) *(`pip-audit`/`npm audit` execute online on GitHub runner)* |
| 3 | **Container scan** | `Trivy Misconfig, Container Scan & CycloneDX SBOM` | `ci-security-supply-chain.yml#trivy-and-sbom` | `trivy config/fs/image --exit-code 1` on repo + 4 built images | Container/supply-chain hardening (`9/9` passed, `16.36s`) *(Trivy image scan executes on GitHub runner)* |
| 4 | **Injection suite** | `Prompt & Payload Injection Suite` | `ci-security-gates.yml#injection-suite` | `pytest` over prompt defenses, MCP hardening, Alignment Study B, CI policy guard, Month 3 pentest | Full local pytest: **`128 passed`** (`17.89s`) |
| 5 | **Validator tests** | `Gateway Validator Suite` | `ci-security-gates.yml#validator-suite` | `pytest tests/ -v -rs` in `./security/gateway/validator` | Full local pytest: **`79 passed`** (`8.53s`) |
| 6 | **Robustness smoke test** | `Adversarial Robustness Smoke Tests` | `ci-security-gates.yml#robustness-smoke` | `pytest` perturbation + adaptive v2 suites | Full local pytest: **`19 passed`** (`9.90s`) |
| 7 | **mTLS connection audit** | `mTLS Connection Audit` | `ci-security-gates.yml#mtls-connection-audit` | `audit_mesh_connections.py --self-test` + `pytest` 4 mTLS suites | Self-test **`75/75`** + pytest **`46 passed`** (`48.67s`) |

> **Supporting Required Jobs Also Gated:** `Attack Harness Categories` (`ci-security-gates.yml#attack-harness`, covering Week 13–14 suites `test_live_inference_default.py`, `test_verified_ring_buffer.py`, `test_stream_quarantine.py`, `test_quarantine_loop_pentest.py`, `test_default_secrets_refusal.py`, `test_fixture_provenance.py`) and `Checkpoint Safety & Container Policy Tests` (`ci-security-supply-chain.yml#model-integrity-tests`).

---

## Fixes & Hardening Applied in This Branch
1. **Supply-Chain Workflow Hardening ([`.github/workflows/ci-security-supply-chain.yml`](../../../.github/workflows/ci-security-supply-chain.yml)):** Added `workflow_dispatch`, least-privilege `permissions: contents: read`, and `concurrency` group matching `ci-security-gates.yml` so Gates 1–3 can be re-triggered on `main` anytime.
2. **Eliminate Ubuntu 24.04 Microsoft APT `403 Forbidden` Flake ([`ci-security-gates.yml`](../../../.github/workflows/ci-security-gates.yml), [`ci-tests.yml`](../../../.github/workflows/ci-tests.yml)):** Removed pre-installed `/etc/apt/sources.list.d/*microsoft*` APT source files prior to `sudo apt-get update` across all runner jobs after PR `#133`'s merge run (`521ced2`) failed `mTLS Connection Audit` with `403 Forbidden` from `packages.microsoft.com/ubuntu/24.04/prod/dists/noble/InRelease` (`exit code 100`).
3. **7-Gate Policy Guard ([`security/tests/test_required_security_ci_gates.py`](../../../security/tests/test_required_security_ci_gates.py)):** Expanded enforcement from 5 jobs to **all 7 gates** across both workflows, asserting zero `paths:` / `paths-ignore:` filters, zero `continue-on-error: true`, strict `--exit-code 1` flags on Gitleaks & Trivy, non-collision with legacy path-filtered `ci-gateway.yml`, and explicit wiring of Month 4 security suites.
4. **7-Gate Local Audit & Fail-Demo Tool ([`security/tests/verify_7_ci_gates.py`](../../../security/tests/verify_7_ci_gates.py)):** Automates local verification and prints safe, isolated 1-change fail demos for every gate (`--show-fail-demos`).

---

## Remaining Live GitHub Steps (After Tasks 1, 3, 4, 5 Merge to `main`)
1. Merge any remaining Week 14 tasks (Tasks 1, 3, 4, 5) into `main` so all new code is covered by the gates.
2. Confirm in **GitHub Repository Settings -> Branches / Rulesets (`main`)** that **all 7 check names** above (plus `Attack Harness Categories`) are selected under *Require status checks to pass before merging* and *Do not allow bypassing* is enabled. (Never require legacy `ci-gateway.yml#test-validator`, which uses `paths:` and gets skipped on unrelated PRs.)
3. Run `python security/tests/verify_7_ci_gates.py --show-fail-demos`, open the 7 temporary test PRs (`test/demo-fail-gate1..7`), record each blocked PR run URL / screenshot, close the throwaway PRs, and re-confirm `main` is `7/7` green.

---

## Verification & Evidence

```bash
python security/tests/verify_7_ci_gates.py --run-local --json-out eval/reports/ci_7_gates_local_audit.json
python security/transport/audit_mesh_connections.py --self-test
pytest security/tests/test_required_security_ci_gates.py -v
```

### Referenced Code & Artifacts
- [`.github/workflows/ci-security-gates.yml`](../../../.github/workflows/ci-security-gates.yml)
- [`.github/workflows/ci-security-supply-chain.yml`](../../../.github/workflows/ci-security-supply-chain.yml)
- [`security/tests/test_required_security_ci_gates.py`](../../../security/tests/test_required_security_ci_gates.py)
- [`security/tests/verify_7_ci_gates.py`](../../../security/tests/verify_7_ci_gates.py)
- [`eval/reports/ci_7_gates_local_audit.json`](../../../eval/reports/ci_7_gates_local_audit.json)
- [`security/docs/week12/task02_ci_branch_protection_guide.md`](../week12/task02_ci_branch_protection_guide.md)
