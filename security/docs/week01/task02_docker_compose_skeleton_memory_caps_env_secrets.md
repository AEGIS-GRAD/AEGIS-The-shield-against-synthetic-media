# Week 01 · Task 2 — Docker Compose Skeleton, Memory Caps, .env Secrets & Compose CI

> **Task Metadata**
> - **Task:** `Week 01 · Task 2` (`M1 · W1 · T2`)
> - **Owner:** Omar Alaa
> - **Completed:** `2026-09-01`
> - **Commit(s):** `PRs #2, #4, #5`
> - **Primary Artifacts:** `docker-compose.yml`, `.env.example`, `.github/workflows/ci-docker-check.yml`, `shared/docker_infrastructure/README.md`

---

## Summary
Stood up the monorepo Compose topology with isolated networking, per-container memory limits, .env secret templates, and automated CI config checks.

## Problem & Threat Context
Running Python detectors directly on laptops breaks across teammates and hides memory exhaustion and hardcoded secret leaks.

## What Was Built
- **Isolated Container Mesh (aegis_net):** Wired orchestrator, gateway, detectors, and web UI on a dedicated Docker bridge network with explicit memory caps (1G–8G).
  - *Solves:* One crashing or memory-leaking AI model cannot starve the orchestrator or neighboring detectors.
- **.env.example & CI Docker Check:** Removed hardcoded fallback keys from compose templates and added ci-docker-check.yml.
  - *Solves:* Stops accidental secret commits while testing full Compose config on every PR.

## How It Works
1. Define shared bridge network aegis_net across services in docker-compose.yml.
2. Inject runtime secrets via ${INTERNAL_API_KEY} from gitignored .env.
3. Apply deploy.resources.limits.memory per detector container.
4. Validate compose YAML and E2E boot in .github/workflows/ci-docker-check.yml.

## Engineering Rationale
Early compose still mapped host ports 8000–8006 for local dev convenience; PR `7857f1e` later moved all dev ports into docker-compose.dev.yml and PR #113 updated ci-docker-check.yml accordingly.

## Key Metrics & Outcomes
| Metric | Measurement |
|---|---|
| `1G–8G` | Per-service RAM caps |
| `0` | Secrets in git compose file |
| `PR-gated` | ci-docker-check validation |

## Verification & Evidence

```bash
docker compose -f docker-compose.yml -f docker-compose.dev.yml config -q
```

**Observed Outcome:** Exits 0 cleanly on Docker Compose v5.1.4; verified in PR #113 after adding dev port overlay.

### Referenced Code & Config Files
- [`docker-compose.yml`](../../../docker-compose.yml)
- [`.env.example`](../../../.env.example)
- [`.github/workflows/ci-docker-check.yml`](../../../.github/workflows/ci-docker-check.yml)
- [`shared/docker_infrastructure/README.md`](../../../shared/docker_infrastructure/README.md)
