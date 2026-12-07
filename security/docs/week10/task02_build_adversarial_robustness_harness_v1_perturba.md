# Week 10 · Task 2 — Build Adversarial Robustness Harness v1 (Perturbation Matrices)

> **Task Metadata**
> - **Task:** `Week 10 · Task 2` (`M3 · W2 · T2`)
> - **Owner:** Yassine Yasser
> - **Completed:** `2026-11-18`
> - **Commit(s):** `9e92cce PR #98`
> - **Primary Artifacts:** `eval/robustness/harness.py`, `eval/robustness/perturbations.py`, `eval/reports/robustness/robustness_findings_v1.md`, `eval/tests/test_robustness_perturbations.py`

---

## Summary
Built a CLI benchmark applying graduated everyday & adversarial perturbations (JPEG, resize, blur, noise, homoglyphs, zero-width) across detectors.

## Problem & Threat Context
Lab accuracy on clean benchmark sets doesn't reveal whether simple WhatsApp recompression, cropping, or invisible Unicode spaces break detectors.

## What Was Built
- **Robustness Harness v1 (eval/robustness/):** Runs strength-swept perturbations across images and text, reporting detection rate, false-positive rate, AUC, and evasion rate.
  - *Solves:* Quantified real detector weak spots empirically (e.g., JPEG Q25 hides 61% of fake images; zero-width chars wreck unnormalized text scoring).

## How It Works
1. Apply parameterized IMAGE_PERTURBATIONS and TEXT_PERTURBATIONS at graduated strengths.
2. Compare clean predicted positives (>=0.5) against post-perturbation flips.
3. Export matrix CSVs and findings reports under eval/reports/robustness/.

## Engineering Rationale
Findings directly motivated content_safety.py NFKC/zero-width normalization and M3W3T3's adaptive defenses.

## Key Metrics & Outcomes
| Metric | Measurement |
|---|---|
| `13 passed` | test_robustness_perturbations.py |
| `200 img / 120 txt` | Real OOD test samples evaluated |
| `61%` | Fake images evading at JPEG Q25 |

## Verification & Evidence

```bash
pytest eval/tests/test_robustness_perturbations.py -v
```

**Observed Outcome:** 13/13 regression & monotonicity checks pass across image and text perturbation operators.

### Referenced Code & Config Files
- [`eval/robustness/harness.py`](../../../eval/robustness/harness.py)
- [`eval/robustness/perturbations.py`](../../../eval/robustness/perturbations.py)
- [`eval/reports/robustness/robustness_findings_v1.md`](../../../eval/reports/robustness/robustness_findings_v1.md)
- [`eval/tests/test_robustness_perturbations.py`](../../../eval/tests/test_robustness_perturbations.py)
