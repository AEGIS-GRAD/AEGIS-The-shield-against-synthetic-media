# Week 06 · Task 3 — Enforce mTLS Authentication in Live Ingestion Endpoint (:8443)

> **Task Metadata**
> - **Task:** `Week 06 · Task 3` (`M2 · W2 · T3`)
> - **Owner:** Omar Alaa
> - **Completed:** `2026-10-05..06`
> - **Commit(s):** `6e284b1 / 980f816 PR #40`
> - **Primary Artifacts:** `security/gateway/ingestion/server.py`, `security/gateway/ingestion/README.md`, `security/tests/test_live_ingestion.py`

---

## Summary
Wired SSL.CERT_REQUIRED device verification directly into the live ingestion server and validated end-to-end socket rejection.

## Problem & Threat Context
Prototype mTLS and live frame parsing lived in separate scripts, leaving port 8443 needing strict client cert enforcement in production.

## What Was Built
- **mTLS Ingestion Listener:** Enforces client certificates signed by trusted camera CA directly inside asyncio.start_server on :8443.
  - *Solves:* Unauthenticated or rogue-CA clients fail TLS negotiation before reaching frame validators.

## How It Works
1. Load CA cert and server key/cert into SSLContext with CERT_REQUIRED.
2. Reject uncertified or rogue-CA TLS handshakes immediately.
3. Verify end-to-end clean acceptance and tampered-frame disconnect in test_live_ingestion.py.

## Engineering Rationale
Tightened further in Week 11 (ECDSA P-256 + 2s CRL polling) and Week 12 (TLS 1.3 minimum floor in prod mode).

## Key Metrics & Outcomes
| Metric | Measurement |
|---|---|
| `:8443 mTLS` | Authenticated camera socket |
| `0 frames` | Leaked before cert verification |

## Verification & Evidence

```bash
pytest security/tests/test_live_ingestion.py -v
```

**Observed Outcome:** Passes clean feed validation, rejects rogue clients, and severs spliced connections.

### Referenced Code & Config Files
- [`security/gateway/ingestion/server.py`](../../../security/gateway/ingestion/server.py)
- [`security/gateway/ingestion/README.md`](../../../security/gateway/ingestion/README.md)
- [`security/tests/test_live_ingestion.py`](../../../security/tests/test_live_ingestion.py)
