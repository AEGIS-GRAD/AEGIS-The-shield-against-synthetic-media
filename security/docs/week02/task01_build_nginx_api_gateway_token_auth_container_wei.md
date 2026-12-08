# Week 02 · Task 1 — Build Nginx API Gateway, Token Auth & Container Weight Isolation

> **Task Metadata**
> - **Task:** `Week 02 · Task 1` (`M1 · W2 · T1`)
> - **Owner:** Omar Alaa
> - **Completed:** `2026-09-07..11`
> - **Commit(s):** `0c28212 / 6f93afa / b7f998f`
> - **Primary Artifacts:** `security/gateway/nginx.conf.template`, `docker-compose.yml`, `detectors/aasist/Dockerfile`

---

## Summary
Placed Nginx as the unified authenticated front door (:8081) enforcing X-Internal-Token checks, audit logging, and hardened detector weight paths.

## Problem & Threat Context
Without a centralized reverse proxy, every caller hits raw detector endpoints without unified authentication or structured HTTP audit trails.

## What Was Built
- **Nginx Front-Door Reverse Proxy:** Terminates ingress at :8081, compares X-Internal-Token via map against env INTERNAL_API_KEY, and logs structured aegis_audit lines.
  - *Solves:* Centralizes edge authentication, body caps, and auditability outside Python application containers.
- **AASIST Model Weight Isolation:** Placed AASIST.pth in /model_weights/ outside bind-mounted /app volumes on slim non-bloated images.
  - *Solves:* Prevents accidental overwrite or volume leakage of detector checkpoints.

## How It Works
1. Render nginx.conf.template at container boot using envsubst so secrets stay in env vars.
2. Reject empty or mismatched X-Internal-Token headers immediately with JSON HTTP 401.
3. Log [time_iso8601] [remote_addr] "request" status to stdout for every request.
4. Forward valid uploads to gateway_validator:8080 rather than directly to detectors.

## Engineering Rationale
Month 3 pen-test M3-12 discovered that an empty INTERNAL_API_KEY made nginx's map match missing headers; adding an explicit empty-header if-check eliminated that bypass cleanly.

## Key Metrics & Outcomes
| Metric | Measurement |
|---|---|
| `401` | HTTP rejection on missing/bad token |
| `4` | Audit log fields per request |
| `:8081` | Single edge HTTP gateway port |

## Verification & Evidence

```bash
curl -s -o /dev/null -w "%{http_code}" -X POST http://localhost:8081/api/video
```

**Observed Outcome:** Returns HTTP 401 without X-Internal-Token; verified by test_pt3_c03_gateway_rejects_empty_token in test_month3_pentest.py.

### Referenced Code & Config Files
- [`security/gateway/nginx.conf.template`](../../../security/gateway/nginx.conf.template)
- [`docker-compose.yml`](../../../docker-compose.yml)
- [`detectors/aasist/Dockerfile`](../../../detectors/aasist/Dockerfile)
