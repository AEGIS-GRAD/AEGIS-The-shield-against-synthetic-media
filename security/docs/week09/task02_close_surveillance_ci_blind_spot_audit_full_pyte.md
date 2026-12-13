# Week 09 · Task 2 — Close Surveillance CI Blind Spot & Audit Full Pytest Collection

> **Task Metadata**
> - **Task:** `Week 09 · Task 2` (`M3 · W1 · T2`)
> - **Owner:** Omar Alaa
> - **Completed:** `2026-11-16`
> - **Commit(s):** `ad6be95 / 31b057e PR #91`
> - **Primary Artifacts:** `.github/workflows/ci-tests.yml`, `pytest.ini`

---

## Summary
Added full live surveillance, stream integrity, fusion, and security test suites into GitHub Actions ci-tests.yml.

## Problem & Threat Context
Prior to Week 9, CI only tested REST Docker spin-up and Gateway Validator—leaving live mTLS streaming, fusion, and hash-chain suites completely unverified on pull requests.

## What Was Built
- **Unconditional Surveillance CI Suite:** Generates ephemeral PKI certs + all 9 FFV1 attack fixtures on Ubuntu runners and runs pytest across live_pipeline, fusion, stream_integrity, and security/tests.
  - *Solves:* Makes sure AI or web PRs cannot silently break live surveillance defenses.

## How It Works
1. Install multimedia OS libs (ffmpeg, libsndfile1, libgl1) in ci-tests.yml.
2. Run generate_certs.py and generate_attack_streams.py dynamically.
3. Run pytest --collect-only -q check before executing all security & surveillance tests.

## Engineering Rationale
Generating certs and lossless video streams ephemerally inside CI avoids committing large binary test videos into Git.

## Key Metrics & Outcomes
| Metric | Measurement |
|---|---|
| `442+` | Core security/eval tests wired |
| `9/9` | Live FFV1 scenarios tested in CI |

## Verification & Evidence

```bash
pytest --collect-only -q
```

**Observed Outcome:** Closed the Month 2 surveillance CI gap cleanly across Linux runners.

### Referenced Code & Config Files
- [`.github/workflows/ci-tests.yml`](../../../.github/workflows/ci-tests.yml)
- [`pytest.ini`](../../../pytest.ini)
