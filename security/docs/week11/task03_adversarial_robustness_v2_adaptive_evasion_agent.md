# Week 11 · Task 3 — Adversarial Robustness v2: Adaptive Evasion, Agentic Paraphrasing & Mitigations

> **Task Metadata**
> - **Task:** `Week 11 · Task 3` (`M3 · W3 · T3`)
> - **Owner:** Omar Alaa
> - **Completed:** `2026-11-17`
> - **Commit(s):** `d5c2499 PR #96`
> - **Primary Artifacts:** `eval/adaptive_robustness/blackbox_evasion.py`, `eval/adaptive_robustness/agentic_text_paraphraser.py`, `eval/adaptive_robustness/detectors.py`, `eval/reports/adaptive_robustness_v2_report.md`, `eval/tests/test_adaptive_robustness_v2.py`

---

## Summary
Escalated from fixed corruptions to query-driven black-box Square attacks and 6-turn agentic text paraphrasers, then verified randomized/normalization mitigations.

## Problem & Threat Context
Real attackers probe an API repeatedly until score crosses threshold—static JPEG/noise tests underestimate black-box adaptive evasion.

## What Was Built
- **Adaptive Attack Suite & Hardened Defenses:** Implements black-box Square Attack (L_inf<=16/255), Adaptive Transform Search, and 6-turn Agentic Paraphraser, plus HardenedVisionDefense & HardenedTextDefense.
  - *Solves:* Cuts Image transform evasion 85.7% -> 0.0%, Square L_inf 85.7% -> 37.5%, Video 25% -> 12.5%, and Text paraphrase 100% -> 50%.

## How It Works
1. Run iterative black-box queries observing score feedback against target threshold.
2. Apply randomized multi-crop + JPEG smoothing (HardenedVisionDefense) & windowed floor pooling + normalization (HardenedTextDefense).
3. Export 24 worst evading examples into eval/datasets/hard_negatives/ for retraining.

## Engineering Rationale
Tracked remaining 25–50% white-box/multi-turn evasion explicitly under residual risk R-06 while handing hard negatives back to AI model training.

## Key Metrics & Outcomes
| Metric | Measurement |
|---|---|
| `85.7% → 0.0%` | Image adaptive transform ASR |
| `85.7 → 37.5%` | Image Square L_inf ASR |
| `100 → 50.0%` | Agentic text paraphraser ASR |
| `24 samples` | Exported hard-negative training set |

## Verification & Evidence

```bash
python eval/scripts/run_adaptive_robustness.py && pytest eval/tests/test_adaptive_robustness_v2.py -v
```

**Observed Outcome:** 6 passed validating evasion curves, mitigation deltas, and hard-negative dataset export.

### Referenced Code & Config Files
- [`eval/adaptive_robustness/blackbox_evasion.py`](../../../eval/adaptive_robustness/blackbox_evasion.py)
- [`eval/adaptive_robustness/agentic_text_paraphraser.py`](../../../eval/adaptive_robustness/agentic_text_paraphraser.py)
- [`eval/adaptive_robustness/detectors.py`](../../../eval/adaptive_robustness/detectors.py)
- [`eval/reports/adaptive_robustness_v2_report.md`](../../../eval/reports/adaptive_robustness_v2_report.md)
- [`eval/tests/test_adaptive_robustness_v2.py`](../../../eval/tests/test_adaptive_robustness_v2.py)
