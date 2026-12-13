# Week 11 · Task 2 — Judge & Planner Poisoning Guards + Alignment Study B (44 Scenarios)

> **Task Metadata**
> - **Task:** `Week 11 · Task 2` (`M3 · W3 · T2`)
> - **Owner:** hassanen
> - **Completed:** `2026-11-18..21`
> - **Commit(s):** `9d966a9 PR #97 + d4f2806 PR #100`
> - **Primary Artifacts:** `debate/poisoning_guard.py`, `debate/arbitrator.py`, `eval/scripts/run_alignment_study_b.py`, `eval/reports/alignment_study_b_report.md`, `eval/tests/test_poisoning_and_alignment_study_b.py`

---

## Summary
Implemented statistical weight-share caps, extreme clamping, outlier suppression, and primary-quorum checks, proving 0% flips across 44 poisoned cases.

## Problem & Threat Context
Naive weighted averages and unconstrained LLM judges are fragile: compromising or miscalibrating even one detector (e.g. injecting 0.99 fake or 0.01 real) flips 80–84% of verdicts.

## What Was Built
- **PoisoningMitigationConfig (poisoning_guard.py):** Caps detector weight <=1.25 and share <=55%, clamps uncorroborated extremes (>=0.95 -> 0.88), penalizes miscalibrated outliers via leave-one-out spread checks, and requires >=2 agreeing quorum.
  - *Solves:* Makes multi-modal arbitration resilient against single-detector compromise or spoofing.

## How It Works
1. Audit incoming detector claims for calibration divergence (>0.35 penalty) and extreme clamping.
2. Run leave-one-out check across N>=3 detectors: if peers cluster (spread<=0.25) and outlier deviates >=0.42, damp outlier weight to 0.12x.
3. Evaluate 44 poisoning scenarios (Study B) comparing Weighted Avg vs Unconstrained LLM vs Hardened Judge.

## Engineering Rationale
Caveat (M3-L1): Study B tests Judge arbitration over simulated/injected claim dicts (with 11 of 44 becoming abstentions) rather than attacking live upstream inference weights.

## Key Metrics & Outcomes
| Metric | Measurement |
|---|---|
| `0.0% flips` | Hardened Judge (0 / 44 scenarios) |
| `84.1 / 79.5%` | Weighted Avg & Unconstrained LLM flips |
| `56 / 56` | Red-team poisoning scenarios blocked |

## Verification & Evidence

```bash
python eval/scripts/run_alignment_study_b.py && pytest eval/tests/test_poisoning_and_alignment_study_b.py -v
```

**Observed Outcome:** 6 passed; Deterministic Hardened Judge achieved 0.0% verdict flips across all 44 poisoning scenarios.

### Referenced Code & Config Files
- [`debate/poisoning_guard.py`](../../../debate/poisoning_guard.py)
- [`debate/arbitrator.py`](../../../debate/arbitrator.py)
- [`eval/scripts/run_alignment_study_b.py`](../../../eval/scripts/run_alignment_study_b.py)
- [`eval/reports/alignment_study_b_report.md`](../../../eval/reports/alignment_study_b_report.md)
- [`eval/tests/test_poisoning_and_alignment_study_b.py`](../../../eval/tests/test_poisoning_and_alignment_study_b.py)
