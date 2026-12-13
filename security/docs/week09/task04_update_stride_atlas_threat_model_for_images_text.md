# Week 09 · Task 4 — Update STRIDE/ATLAS Threat Model for Images, Text, Weights & MCP

> **Task Metadata**
> - **Task:** `Week 09 · Task 4` (`M3 · W1 · T4`)
> - **Owner:** hassanen
> - **Completed:** `2026-11-14..28`
> - **Commit(s):** `e810de8 PR #82 + 10333f5 PR #111`
> - **Primary Artifacts:** `shared/threat_model/THREAT_MODEL_full.md`, `shared/threat_model/THREAT_MODEL_short.md`

---

## Summary
Expanded the canonical threat model to 35 concrete scenarios covering new media modalities, AI evasion, MCP abuse, and pickle supply-chain attacks.

## Problem & Threat Context
Month 3 added image/text detectors, HuggingFace weight downloads, and external MCP agents—creating ML attacks absent from Month 1–2 STRIDE tables.

## What Was Built
- **35-Scenario Threat Matrix & Residual Register:** Added scenarios 28–35 (black-box Square attacks, paraphrasers, MCP confused-deputy, forgeable HMAC keys, cross-session replay, unsafe pickle weights) with Solved/Partial/Residual status.
  - *Solves:* Gives an honest audit baseline linking every security gap directly to Month 3 tasks or tracked residual risks.

## How It Works
1. Audit new Month 3 attack vectors using STRIDE + MITRE ATLAS.
2. Classify current control maturity (Solved / Partial / Residual) and link SR-14..SR-19.
3. Finalize R-01..R-14 residual risk register in §7.7 after Week 12 pen-test.

## Engineering Rationale
Combining cybersecurity STRIDE with MITRE ATLAS ML threats bridges traditional container ops with AI robustness & Judge alignment evaluations.

## Key Metrics & Outcomes
| Metric | Measurement |
|---|---|
| `35` | Audited threat scenarios |
| `R-01..R-14` | Explicitly tracked residual risks |

## Verification & Evidence

```bash
Select-String -Path shared/threat_model/THREAT_MODEL_full.md -Pattern "R-01|R-14|SR-19"
```

**Observed Outcome:** All 35/35 scenarios mapped 1:1 to verified suites or R-01..R-14 in thesis_security_evaluation.md.

### Referenced Code & Config Files
- [`shared/threat_model/THREAT_MODEL_full.md`](../../../shared/threat_model/THREAT_MODEL_full.md)
- [`shared/threat_model/THREAT_MODEL_short.md`](../../../shared/threat_model/THREAT_MODEL_short.md)
