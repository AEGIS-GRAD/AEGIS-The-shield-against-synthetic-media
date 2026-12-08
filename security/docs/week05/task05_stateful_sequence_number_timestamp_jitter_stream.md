# Week 05 · Task 5 — Stateful Sequence-Number & Timestamp Jitter StreamValidator

> **Task Metadata**
> - **Task:** `Week 05 · Task 5` (`M2 · W1 · T5`)
> - **Owner:** Yassine Yasser
> - **Completed:** `2026-09-28`
> - **Commit(s):** `6e71dfa PR #31`
> - **Primary Artifacts:** `security/stream_integrity/stream_validator.py`, `security/stream_integrity/tests/test_stream_validator.py`

---

## Summary
Implemented bounded sliding-window sequence & timestamp validation catching dropped, duplicated, reordered, and time-regressed frames.

## Problem & Threat Context
Naive per-frame validation misses temporal gaps, replayed old sequence IDs, or out-of-order burst injections under jittery network conditions.

## What Was Built
- **Bounded StreamValidator:** Maintains a 10,000-entry deque+set detecting GAP, DUPLICATE, OUT_OF_ORDER, TIMESTAMP_REGRESSION, and TIMESTAMP_JUMP within configurable jitter tolerance.
  - *Solves:* Detects dropped, replayed, or inserted segments while tolerating normal ±50% network jitter without false alarms.

## How It Works
1. Compute expected frame delta = 1000 / fps (e.g. 33.33 ms @ 30 FPS).
2. Permit delta within [low, high] tolerance band while flagging regressions (<= 0) or jumps.
3. Track seen sequences in an O(1) bounded LRU set capped at 10,000 entries to prevent memory leaks.

## Engineering Rationale
Explicitly scoped to metadata consistency: forged-metadata streams are intentionally documented as non-detectable by timing alone so Hash Chain + PRNU remain mandatory layers.

## Key Metrics & Outcomes
| Metric | Measurement |
|---|---|
| `21 cases` | test_stream_validator.py suite |
| `0.02 ms` | Per-frame validation overhead |
| `10,000 cap` | Bounded memory window |

## Verification & Evidence

```bash
pytest security/stream_integrity/tests/test_stream_validator.py -v
```

**Observed Outcome:** 16 test defs (21 parametrized cases) pass covering clean jitter and all carried splice/replay/reorder cases.

### Referenced Code & Config Files
- [`security/stream_integrity/stream_validator.py`](../../../security/stream_integrity/stream_validator.py)
- [`security/stream_integrity/tests/test_stream_validator.py`](../../../security/stream_integrity/tests/test_stream_validator.py)
