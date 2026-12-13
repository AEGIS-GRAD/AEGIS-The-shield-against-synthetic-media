# Week 03 · Task 3 — Prometheus Telemetry Scraping & Full-Stack E2E Docker CI Pipeline

> **Task Metadata**
> - **Task:** `Week 03 · Task 3` (`M1 · W3 · T3`)
> - **Owner:** Omar Alaa
> - **Completed:** `2026-09-13..19`
> - **Commit(s):** `ea1adb5 / bf5413b PR #13 / PR #17`
> - **Primary Artifacts:** `security/telemetry/prometheus.yml`, `security/tests/test_orchestrator_e2e.py`, `.github/workflows/ci-docker-check.yml`

---

## Summary
Added ASGI Prometheus /metrics endpoints on detectors plus an automated Docker Compose spin-up & video E2E CI pipeline.

## Problem & Threat Context
Without continuous metrics and automated container integration tests, contract breaks between orchestrator and detectors only show up during manual demos.

## What Was Built
- **Prometheus Detector Telemetry:** Exposed /metrics ASGI sub-apps tracking request counts, latencies, and RAM/VRAM gauges via telemetry.py.
  - *Solves:* Gives live operational telemetry for dashboards and Month 2's LLM planner.
- **Docker Spin-Up E2E Test (ci-docker-check):** Boots Docker Compose stack in GitHub Actions and runs test_orchestrator_e2e.py with clean_sample.mp4.
  - *Solves:* Validates real container networking, uvicorn startup, and /orchestrate responses on every PR.

## How It Works
1. Mount prometheus_client.make_asgi_app() at /metrics in services.
2. Configure 5s Prometheus scrape jobs in security/telemetry/prometheus.yml.
3. Boot stack in GitHub Actions and assert /health == 200 + len(detectors_called) > 0.

## Engineering Rationale
Later updated in `2402025` (PR #113) to pass `-f docker-compose.yml -f docker-compose.dev.yml` after base compose moved host port 8000 into the dev overlay.

## Key Metrics & Outcomes
| Metric | Measurement |
|---|---|
| `5s` | Prometheus scrape interval |
| `100%` | Compose PR boot validation |

## Verification & Evidence

```bash
python security/tests/test_orchestrator_e2e.py
```

**Observed Outcome:** Verifies HTTP 200 /health, authenticated video upload to /orchestrate, and non-empty detectors_called list.

### Referenced Code & Config Files
- [`security/telemetry/prometheus.yml`](../../../security/telemetry/prometheus.yml)
- [`security/tests/test_orchestrator_e2e.py`](../../../security/tests/test_orchestrator_e2e.py)
- [`.github/workflows/ci-docker-check.yml`](../../../.github/workflows/ci-docker-check.yml)
