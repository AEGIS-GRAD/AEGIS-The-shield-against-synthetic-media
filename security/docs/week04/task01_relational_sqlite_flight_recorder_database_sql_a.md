# Week 04 · Task 1 — Relational SQLite Flight Recorder Database & SQL Audit Cookbook

> **Task Metadata**
> - **Task:** `Week 04 · Task 1` (`M1 · W4 · T1`)
> - **Owner:** Omar Alaa
> - **Completed:** `2026-09-25`
> - **Commit(s):** `8f23328 / 72bf4f8 PR #21`
> - **Primary Artifacts:** `orchestrator/app/db.py`, `security/docs/flight_recorder_cookbook.sql`, `orchestrator/tests/test_tier1_dev_stability.py`

---

## Summary
Replaced unstructured terminal logs with normalized SQLite tables linking every verification request, planned detectors, and telemetry.

## Problem & Threat Context
Plain terminal logs are unsearchable after crashes and give Month 2's reliability feedback loop no structured database to learn from.

## What Was Built
- **Flight Recorder Schema (db.py):** Defines RequestLog, OrchestratorDecision, DetectorTelemetry (and later JudgeAuditLog & DetectorClaimOutcome).
  - *Solves:* Persists structured decision provenance queryable by job_id, detector, and latency.
- **Flight Recorder SQL Cookbook:** Pre-written analytical queries for reliability, fallback rate, and anomaly audits.
  - *Solves:* Standardizes forensic SQL inspection for developers and auditors.

## How It Works
1. Run init_db() with idempotent SQLite ALTER COLUMN auto-migration on app lifespan.
2. Store /tmp/flight_recorder.db (writable tmpfs in hardened read-only Docker container).
3. Write correlated records via log_decision() and log_judge_report().

## Engineering Rationale
SQLite serves fast indexed queries (later complemented by immutable append-only EvidenceVault files in M2W3T4 because mutable SQL rows alone aren't tamper-evident in court).

## Key Metrics & Outcomes
| Metric | Measurement |
|---|---|
| `5 tables` | Requests, decisions, telemetry, judge, claims |
| `5 passed` | test_tier1_dev_stability schema tests |

## Verification & Evidence

```bash
PYTHONPATH=.:orchestrator/app pytest orchestrator/tests/test_tier1_dev_stability.py -v
```

**Observed Outcome:** Verifies safe table creation, column auto-migration on legacy DBs, and log persistence.

### Referenced Code & Config Files
- [`orchestrator/app/db.py`](../../../orchestrator/app/db.py)
- [`orchestrator/tests/test_tier1_dev_stability.py`](../../../orchestrator/tests/test_tier1_dev_stability.py)
