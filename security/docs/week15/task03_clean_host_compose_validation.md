# Week 15 · Task 3 — Clean-Host Docker Compose Validation

> **Task Metadata**
> - **Task:** `Month 4 · Week 3 · Cybersecurity Task 3`
> - **Owner:** Yassine Eldaly
> - **Depends on:** Week 14 Task 5 (PR `#135`, merged)

## Status: NOT COMPLETE. The stack has not been run on a clean host yet

The laptop used has no Docker and too little free disk for it (28 GB on E:, 11 GB on C:; the Python downloads alone are
4.3 GB before Docker unpacks them). The run is therefore set up for a fresh GitHub machine:
[`clean-host-validation.yml`](../../../.github/workflows/clean-host-validation.yml) runs
[`clean_host_validation.py`](../../tests/clean_host_validation.py), which executes the README's own command blocks and
times every step. It starts when the pull request is opened. Copy its result table here afterwards.

The findings below come from reading the code and from running the setup scripts without Docker. No first-run result or
startup time is claimed.

Limits of that machine: GitHub preinstalls tools besides Docker, and Git has already cloned the repository. The run fails
if `.env` exists, and it prints the cached images at the start.

| Check | Prod | `--profile live` |
|---|---|---|
| First start by following only the README | Not run | Not run |
| Startup time | Not measured | Not measured |
| Health checks | Not run | Not run |
| Sample verification | Not run | n/a |
| Injected attack | n/a | Not run |
| Offline verification of an exported bundle | Not run | Not run |

`ci-docker-check.yml` starts the stack on a fresh GitHub machine, but it always adds `docker-compose.dev.yml`, sets the secrets
itself and never starts the live profile. It therefore does not cover the README path.

## Findings

| # | Problem on a clean host | Evidence | Change | Confirmed in Docker |
|---|---|---|---|---|
| C1 | The README never created `.env`, and the prod orchestrator refuses to start without a signing key | `orchestrator/app/main.py`, `_vault_secret_startup_check` | README step 1 | No |
| C2 | The live gateway cannot create its certificates: `./security` is mounted read-only and `certs/` is not in Git, so it exits | `security/gateway/ingestion/server.py`, `start_server` | README step 4 | No |
| C3 | The web container cannot save jobs on its read-only root. The error is swallowed, so the signed bundle download answers "not found" | `web/src/app/api/jobs/route.ts`, `reports/[id]/bundle/route.ts` | `/app/.jobs` tmpfs in `docker-compose.yml` | No |
| C4 | The setup scripts needed Python packages on the host | `scripts/setup_models.py`, `generate_certs.py` | README runs them in a container | No |
| C5 | Wrong clone URL, wrong Grafana login (`admin / admin`), and an orchestrator address that prod does not publish | `docker-compose.yml` | README corrected | n/a |

Job history on a tmpfs is lost when the `web` container restarts. The sealed evidence is not: it is in the `aegis_evidence_vault` volume.

## Checked without Docker

- `secret_policy init` on a fresh copy of the repository files, with the standard library only: 6 secrets written.
- `generate_certs.py` on the same copy: gateway, camera and mesh certificates created.

## To check in the Docker run

- `web` runs `next dev` on a read-only root in prod; `docker-compose.dev.yml` says Next.js writes `next-env.d.ts` at startup.
- `setup_models.py` exits with code 0 even when a model is missing.
