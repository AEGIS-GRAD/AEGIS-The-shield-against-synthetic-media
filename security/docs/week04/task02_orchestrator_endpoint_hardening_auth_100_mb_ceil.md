# Week 04 · Task 2 — Orchestrator Endpoint Hardening (Auth, 100 MB Ceiling, Path Hygiene)

> **Task Metadata**
> - **Task:** `Week 04 · Task 2` (`M1 · W4 · T2`)
> - **Owner:** Omar Alaa
> - **Completed:** `2026-09-27`
> - **Commit(s):** `e4683dd / 66bf46d PR #25`
> - **Primary Artifacts:** `orchestrator/app/main.py`

---

## Summary
Added dual-profile X-API-Key checks, 100 MB upload caps, executable extension blocking, and cross-OS path sanitization directly on Orchestrator.

## Problem & Threat Context
Direct callers to orchestrator :8000 bypassing Nginx had zero key enforcement, allowing dangerous executable uploads and Windows/POSIX path escapes.

## What Was Built
- **Orchestrator API Guard & Sanitization:** Validates X-API-Key against INTERNAL_API_KEY in prod profile, blocks dangerous executable extensions (.exe,.elf,.sh,.ps1), caps size at 100 MB, and strips directory separators.
  - *Solves:* Hardens the orchestrator endpoint itself so defense-in-depth doesn't depend solely on Nginx.

## How It Works
1. Read AEGIS_SECURITY_PROFILE ('dev' permissive vs 'prod' strict).
2. Normalize backslash/slash filenames with os.path.basename.
3. Reject files > 100 MB with HTTP 413 and dangerous extensions with HTTP 415.

## Engineering Rationale
Month 3 pen-test (M3-04) revealed that blocking only dangerous extensions let an ELF executable renamed to .mp4 pass — later solved by importing shared `upload_policy.py` magic-byte checks in Week 12.

## Key Metrics & Outcomes
| Metric | Measurement |
|---|---|
| `100 MB` | Orchestrator max upload size |
| `403 / 415` | Prod auth & executable status codes |

## Verification & Evidence

```bash
pytest security/tests/test_month3_pentest.py -k "pt3_f" -v
```

**Observed Outcome:** All 15 PT3-F file-upload pentest vectors (key auth, spoofed ELF-as-.mp4, traversal, CORS, key masking) pass in prod mode.

### Referenced Code & Config Files
- [`orchestrator/app/main.py`](../../../orchestrator/app/main.py)
