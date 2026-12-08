# Week 09 · Task 3 — Complete Observability: Multi-Service Scraping & Grafana Dashboards as Code

> **Task Metadata**
> - **Task:** `Week 09 · Task 3` (`M3 · W1 · T3`)
> - **Owner:** hassanen
> - **Completed:** `2026-11-14`
> - **Commit(s):** `e810de8 / cac68dc PR #82`
> - **Primary Artifacts:** `orchestrator/app/telemetry.py`, `security/telemetry/prometheus.yml`, `security/telemetry/grafana/dashboards/aegis_observability.json`

---

## Summary
Extended Prometheus metrics across orchestrator, ingestion, and all 6 detectors while committing reproducible Grafana dashboards into git.

## Problem & Threat Context
Manually clicking dashboards inside Grafana containers vanishes whenever containers are rebuilt, and key metrics (planner latency, vault failures, DLQ depth) weren't graphed.

## What Was Built
- **Provisioned Grafana Dashboards as Code:** Committed aegis_observability.json + datasource/dashboard YAML provisioning + Prometheus scrape configs for 8 service jobs.
  - *Solves:* Standing up Docker immediately gives live latency, error, circuit breaker, PRNU PCE, and seal-failure charts at :3001.

## How It Works
1. Instrument orchestrator/app/telemetry.py and ingestion/telemetry.py gauges/histograms.
2. Configure prometheus.yml scraping 6 detectors + orchestrator + ingestion:8444.
3. Mount provisioning YAML + JSON dashboard read-only inside grafana:13.2.6.

## Engineering Rationale
Later supplemented with TLS-encrypted prometheus.mtls.yml & web-config.mtls.yml when Strict Mesh mode (`M3W2T1`) closed plaintext scraping ports.

## Key Metrics & Outcomes
| Metric | Measurement |
|---|---|
| `8 targets` | 6 detectors + orch + ingestion |
| `:9090 / :3001` | Prometheus & Grafana ports |

## Verification & Evidence

```bash
docker compose up -d prometheus grafana && curl -sf http://localhost:9090/api/v1/targets
```

**Observed Outcome:** Automatically provisions full AEGIS Observability dashboard with zero manual clicks.

### Referenced Code & Config Files
- [`orchestrator/app/telemetry.py`](../../../orchestrator/app/telemetry.py)
- [`security/telemetry/prometheus.yml`](../../../security/telemetry/prometheus.yml)
- [`security/telemetry/grafana/dashboards/aegis_observability.json`](../../../security/telemetry/grafana/dashboards/aegis_observability.json)
