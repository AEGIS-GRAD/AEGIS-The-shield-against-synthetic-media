# Week 05 · Task 6 — Lossless FFV1 Attack-Simulation Harness & Cyber Fortress E2E

> **Task Metadata**
> - **Task:** `Week 05 · Task 6` (`M2 · W1 · T6`)
> - **Owner:** Yassine Yasser
> - **Completed:** `2026-09-28..10-02`
> - **Commit(s):** `5cf1c9d PR #30 + f0d4a26 PR #33`
> - **Primary Artifacts:** `security/attacks/generate_attack_streams.py`, `security/tests/test_cyber_fortress.py`

---

## Summary
Built a deterministic synthetic video generator creating labelled clean vs tampered streams alongside full integration harness validation.

## Problem & Threat Context
Testing live integrity detectors with H.264/MP4 breaks SHA-256 verification due to lossy codec recompression, making reproducible attack regression impossible.

## What Was Built
- **Lossless FFV1 Generator (generate_attack_streams.py):** Renders deterministic 320x240 FFV1 .mkv clips and manifest.csv files for clean, carried, and forged splice/replay/reorder attacks.
  - *Solves:* Gives every stream validator and fusion engine bit-exact reproducible red-team fixtures.
- **Cyber Fortress Integration Runner:** Wires attack streams end-to-end across mTLS socket, StreamValidator, and FeedFusionEngine.
  - *Solves:* Verifies full pipeline detection on every CI run.

## How It Works
1. Synthesize two distinct camera feeds (A and B) with deterministic persistent sensor PRNU noise seeds.
2. Splice/replay/reorder segments under both 'carried' (original metadata) and 'forged' (rewritten continuous metadata) modes.
3. Output .mkv + manifest.csv files under security/fixtures/tampered_streams/.

## Engineering Rationale
FFV1 preserves exact decoded pixel values frame-by-frame so hash chains remain reproducible across Linux/Windows CI runners.

## Key Metrics & Outcomes
| Metric | Measurement |
|---|---|
| `FFV1 lossless` | Zero codec hash drift |
| `9 scenarios` | Run unconditionally in CI |

## Verification & Evidence

```bash
python security/attacks/generate_attack_streams.py --output-dir security/fixtures/tampered_streams --fps 30 && pytest security/tests/test_cyber_fortress.py -v
```

**Observed Outcome:** Generates all 9 categories cleanly and passes Cyber Fortress E2E test without skips.

### Referenced Code & Config Files
- [`security/attacks/generate_attack_streams.py`](../../../security/attacks/generate_attack_streams.py)
- [`security/tests/test_cyber_fortress.py`](../../../security/tests/test_cyber_fortress.py)
