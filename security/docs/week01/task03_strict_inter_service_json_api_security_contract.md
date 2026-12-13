# Week 01 · Task 3 — Strict Inter-Service JSON-API Security Contract (SCHEMA.md)

> **Task Metadata**
> - **Task:** `Week 01 · Task 3` (`M1 · W1 · T3`)
> - **Owner:** Omar Alaa
> - **Completed:** `2026-08-31`
> - **Commit(s):** `PR #1 · 0177bad / 4b589a9`
> - **Primary Artifacts:** `shared/json-api-contracts-schema/SCHEMA.md`, `shared/json-api-contracts-schema/detector_request.schema.json`, `shared/json-api-contracts-schema/detector_response.schema.json`

---

## Summary
Froze the Draft-07 request/response JSON schemas and mandatory upload security boundaries shared by every AEGIS microservice.

## Problem & Threat Context
Four different detector teams returning custom JSON keys makes orchestration fragile and leaves file-size or path-traversal enforcement undefined.

## What Was Built
- **Draft-07 Schema & Security Rules (§1):** Mandated job_id, confidence [0..1], raw_score, latency_ms, model_version, evidence, 50 MB gateway ceiling, extension allowlist, and /shared_volume confinement.
  - *Solves:* Guarantees deterministic schema interoperability and consistent upload security expectations across AI and Cyber teams.

## How It Works
1. Publish shared/json-api-contracts-schema/SCHEMA.md as single source of truth.
2. Encode machine-checkable detector_request.schema.json and detector_response.schema.json.
3. Require X-Internal-Token and correlation job_id on every detector invocation.

## Engineering Rationale
Optional ram_usage_mb / vram_usage_mb fields accommodate CPU-only forensics alongside GPU models. Note: orchestrator :8000 initially lagged SCHEMA §1 allowlists until `upload_policy.py` in Week 12 (M3-04).

## Key Metrics & Outcomes
| Metric | Measurement |
|---|---|
| `Draft-07` | Validated JSON Schemas |
| `50 MB` | Gateway max payload limit |
| `4` | Allowed modalities in enum |

## Verification & Evidence

```bash
python -c "import json, jsonschema; jsonschema.Draft7Validator.check_schema(json.load(open('shared/json-api-contracts-schema/detector_request.schema.json'))); print('SCHEMA_OK')"
```

**Observed Outcome:** PR #1 verification logged [SUCCESS] for both Draft-07 schema files and sample test payloads.

### Referenced Code & Config Files
- [`shared/json-api-contracts-schema/SCHEMA.md`](../../../shared/json-api-contracts-schema/SCHEMA.md)
- [`shared/json-api-contracts-schema/detector_request.schema.json`](../../../shared/json-api-contracts-schema/detector_request.schema.json)
- [`shared/json-api-contracts-schema/detector_response.schema.json`](../../../shared/json-api-contracts-schema/detector_response.schema.json)
