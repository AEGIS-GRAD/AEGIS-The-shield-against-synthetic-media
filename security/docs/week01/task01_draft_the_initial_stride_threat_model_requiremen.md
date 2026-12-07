# Week 01 · Task 1 — Draft the Initial STRIDE Threat Model & Requirements (SR-01..SR-19)

> **Task Metadata**
> - **Task:** `Week 01 · Task 1` (`M1 · W1 · T1`)
> - **Owner:** Yassine Yasser
> - **Completed:** `2026-09-05`
> - **Commit(s):** `93f52ba / c7b8011`
> - **Primary Artifacts:** `shared/threat_model/THREAT_MODEL_full.md`, `shared/threat_model/THREAT_MODEL_short.md`

---

## Summary
Defined trust boundaries, attackers, and enforceable requirements before any detector went into production.

## Problem & Threat Context
Building AI microservices without a written security baseline leads teams to bolt on ad-hoc headers too late, missing entire trust boundaries.

## What Was Built
- **Full & Short Threat Model Docs:** Cataloged uploaders, cameras, internal network callers, and supply-chain attackers using STRIDE + MITRE ATLAS.
  - *Solves:* Turns vague security wishes into numbered requirements (SR-01..SR-19) every gateway and detector PR must satisfy.

## How It Works
1. Identify assets: uploaded media, live frames, SQLite/vault records, model weights, and API secrets.
2. Map trust boundaries: untrusted internet/camera edge vs internal bridge network.
3. Publish THREAT_MODEL_full.md (deep table) alongside THREAT_MODEL_short.md (quick checklist).

## Engineering Rationale
Keeping a short developer summary separate from the exhaustive threat ledger let AI developers follow SR-01..03 immediately while security expanded scenarios to 35 rows in Month 3.

## Key Metrics & Outcomes
| Metric | Measurement |
|---|---|
| `SR-01..19` | Security requirements anchored |
| `6 classes` | Full STRIDE coverage |
| `100%` | Gated in Month 1 pen-test |

## Verification & Evidence

```bash
Select-String -Path shared/threat_model/THREAT_MODEL_full.md -Pattern "SR-"
```

**Observed Outcome:** Successfully mapped baseline requirements verified in security/docs/archive/pen_test_log.md and expanded to 35 scenarios + R-01..R-14 in Month 3.

### Referenced Code & Config Files
- [`shared/threat_model/THREAT_MODEL_full.md`](../../../shared/threat_model/THREAT_MODEL_full.md)
- [`shared/threat_model/THREAT_MODEL_short.md`](../../../shared/threat_model/THREAT_MODEL_short.md)
