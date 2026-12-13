# Week 02 · Task 2 — Gateway Per-Key Rate Limiting (10 r/s), 50 MB Cap & Regression Scripts

> **Task Metadata**
> - **Task:** `Week 02 · Task 2` (`M1 · W2 · T2`)
> - **Owner:** Omar Alaa
> - **Completed:** `2026-09-07`
> - **Commit(s):** `ba42588 / c07d981 / 6f93afa`
> - **Primary Artifacts:** `security/gateway/nginx.conf.template`, `security/gateway/test_gateway.sh`, `security/gateway/test_gateway.ps1`, `security/gateway/README.md`

---

## Summary
Added token-keyed burst rate limiting, edge 50 MB payload rejection, JSON 413/429 responses, and cross-platform bash/PowerShell verification scripts.

## Problem & Threat Context
Even authenticated callers—or compromised keys—can flood GPU detectors with rapid requests or multi-gigabyte uploads unless stopped at Nginx.

## What Was Built
- **Per-Key Token Bucket & Edge Size Cap:** Keys Nginx limit_req_zone on $http_x_internal_token (10 r/s, burst=20 nodelay -> 429) and enforces client_max_body_size 50m (-> 413).
  - *Solves:* Drops abusive floods at C speed in Nginx before touching FastAPI or Python memory.
- **Gateway Smoke Test Scripts:** Built test_gateway.sh and test_gateway.ps1 probing 401, 413, 415 spoofed extensions, and 400 path traversals.
  - *Solves:* Lets any teammate verify gateway perimeter rules in seconds after compose changes.

## How It Works
1. Assign 10m shared memory zone aegis_limit keyed by X-Internal-Token.
2. Redirect Nginx-generated 413 and 429 statuses to JSON @payload_too_large and @rate_limited handlers.
3. Run automated 4-vector smoke tests via curl against localhost:8081.

## Engineering Rationale
Keying rate limits on the API token rather than IP avoids starving multiple microservices behind one NAT while isolating each credential's quota.

## Key Metrics & Outcomes
| Metric | Measurement |
|---|---|
| `10 r/s` | Sustained rate (burst 20 -> 429) |
| `50 MB` | Edge upload cap (-> HTTP 413) |
| `4 checks` | Automated bash + PS1 tests |

## Verification & Evidence

```bash
bash security/gateway/test_gateway.sh
```

**Observed Outcome:** Verifies HTTP 401 (no key), HTTP 413 (>50 MB), HTTP 415 (spoofed .mp4), and HTTP 400 (../../ traversal).

### Referenced Code & Config Files
- [`security/gateway/nginx.conf.template`](../../../security/gateway/nginx.conf.template)
- [`security/gateway/test_gateway.sh`](../../../security/gateway/test_gateway.sh)
- [`security/gateway/test_gateway.ps1`](../../../security/gateway/test_gateway.ps1)
- [`security/gateway/README.md`](../../../security/gateway/README.md)
