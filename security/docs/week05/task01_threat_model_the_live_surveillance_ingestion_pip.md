# Week 05 · Task 1 — Threat-Model the Live Surveillance Ingestion Pipeline

> **Task Metadata**
> - **Task:** `Week 05 · Task 1` (`M2 · W1 · T1`)
> - **Owner:** Omar Alaa
> - **Completed:** `2026-10-02`
> - **Commit(s):** `67d7a54 PR #32`
> - **Primary Artifacts:** `shared/threat_model/THREAT_MODEL_full.md`, `shared/threat_model/THREAT_MODEL_short.md`

---

## Summary
Extended THREAT_MODEL_full.md with live camera stream threats—non-AI splices, replays, eavesdropping, and rogue device spoofing.

## Problem & Threat Context
An attacker doesn't need deepfake AI to fool a security camera: simply replaying yesterday's empty corridor feed or splicing frames bypasses AI visual detectors completely.

## What Was Built
- **Surveillance STRIDE Addendum (SR-03..SR-13):** Distinguished carried-metadata tampers from forged-metadata tampers and specified device cert authentication + hash chains + PRNU checks.
  - *Solves:* Explains why timestamp validation alone fails and establishes tamper-proof feed invariants.

## How It Works
1. Add surveillance trust boundaries (Camera Edge -> Ingestion Gateway -> Alert Router).
2. Classify rogue camera, frame splice, stream replay, frame reorder, and flood attacks.
3. Specify requirement SR-03 tying temporal checks, hash chains, and physical sensor checks together.

## Engineering Rationale
Formally splitting 'carried' vs 'forged' metadata threats shaped the exact design of both generate_attack_streams.py and StreamValidator + LiveHashChainValidator.

## Key Metrics & Outcomes
| Metric | Measurement |
|---|---|
| `SR-03` | Carried vs Forged tamper split |
| `9` | Attack harness categories derived |

## Verification & Evidence

```bash
Select-String -Path shared/threat_model/THREAT_MODEL_full.md -Pattern "SR-03|Surveillance"
```

**Observed Outcome:** Every surveillance threat category tested automatically in ci-security-gates.yml (attack-harness job).

### Referenced Code & Config Files
- [`shared/threat_model/THREAT_MODEL_full.md`](../../../shared/threat_model/THREAT_MODEL_full.md)
- [`shared/threat_model/THREAT_MODEL_short.md`](../../../shared/threat_model/THREAT_MODEL_short.md)
