# Week 06 · Task 4 — Expand Attack-Simulation Harness (prnu_splice & auth_bypass)

> **Task Metadata**
> - **Task:** `Week 06 · Task 4` (`M2 · W2 · T4`)
> - **Owner:** Yassine Yasser
> - **Completed:** `2026-10-10`
> - **Commit(s):** `5a168b1 PR #48`
> - **Primary Artifacts:** `security/attacks/generate_attack_streams.py`, `security/tests/test_required_security_ci_gates.py`

---

## Summary
Expanded the FFV1 red-team suite from basic temporal edits to 9 full attack categories adding physical camera swaps and credential bypass.

## Problem & Threat Context
A strong red-team suite must also prove what happens when an attacker compromises keys cleanly (forging hash chains) or attacks the TLS layer itself.

## What Was Built
- **prnu_splice & auth_bypass Categories:** Added prnu_splice (foreign camera noise with valid forged hash chain) and auth_bypass (untrusted/rogue credential probe).
  - *Solves:* Tests physical-layer PRNU and TLS cert verification independently of sequence/hash logic.

## How It Works
1. Generate video frames seeded with Sensor C's distinct PRNU pattern while signing valid sequential hash chain.
2. Generate rogue credential stream attempt for auth_bypass.
3. Assert all 9 categories exist statically via test_required_security_ci_gates.py.

## Engineering Rationale
Keeping clean + 8 distinct attack fixtures under DESCRIPTIONS allowed CI policy tests to guarantee zero dropped categories.

## Key Metrics & Outcomes
| Metric | Measurement |
|---|---|
| `9 / 9` | Canonical FFV1 harness scenarios |
| `PR-locked` | CI policy test enforces all 9 |

## Verification & Evidence

```bash
python security/attacks/generate_attack_streams.py && pytest security/tests/test_harness_integration.py -v
```

**Observed Outcome:** All 9 scenarios execute end-to-end against live gateway; all 8 attack categories blocked cleanly.

### Referenced Code & Config Files
- [`security/attacks/generate_attack_streams.py`](../../../security/attacks/generate_attack_streams.py)
- [`security/tests/test_required_security_ci_gates.py`](../../../security/tests/test_required_security_ci_gates.py)
