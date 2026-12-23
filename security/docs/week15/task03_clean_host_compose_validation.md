# Week 15 · Task 3 — Clean-Host Docker Compose Validation

> **Task Metadata**
> - **Task:** `Month 4 · Week 3 · Cybersecurity Task 3`
> - **Owner:** Yassine Eldaly
> - **Depends on:** Week 14 Task 5 (PR `#135`, merged)

## Status: NOT COMPLETE. The first clean-host run failed; fixes are being re-tested

The laptop used has no Docker and too little free disk for it (28 GB on E:, 11 GB on C:; the Python downloads alone are
4.3 GB before Docker unpacks them). The run is therefore set up for a fresh GitHub machine:
[`clean-host-validation.yml`](../../../.github/workflows/clean-host-validation.yml) runs
[`clean_host_validation.py`](../../tests/clean_host_validation.py), which executes the README's own command blocks and
times every step. It starts when the pull request is opened. Copy its result table here afterwards.

The findings below come from reading the code and from running the setup scripts without Docker. No first-run result or
startup time is claimed.

Limits of that machine: GitHub preinstalls tools besides Docker, and Git has already cloned the repository. The run fails
if `.env` exists, and it prints the cached images at the start.

### Run 1 (2026-12-23, commit `f63fae2`, `ubuntu-24.04` GitHub machine): FAILED

| Step | Result | Seconds |
|---|---|---|
| Create secrets | OK | 4.1 |
| Download weights | OK | 17.9 |
| Build and start prod | OK | 160.6 |
| Prod containers healthy | FAILED: `web` exited (C6) | - |
| Sample verification, offline bundle check | FAILED: `web` was down | - |
| Certificates and live profile started | OK | 32.0 |
| Live containers healthy, injected attack | FAILED: `web` was down | - |

All other containers with a health check were healthy. The gateway log also showed that the genuine demo camera was rejected (C7, C8).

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
| C6 | `web` exits in prod: Next.js rewrites the outdated `next-env.d.ts` at startup, on a read-only root. CI missed it because the dev overlay makes the root writable | Run 1 log, `EROFS` | Committed the content Next.js 15.5 generates, so it writes nothing and the root stays read-only | No |
| C7 | The gateway expected 30 fps while the bridge sends 10, so genuine frames were reported as `timestamp_jump` | Run 1 log | One setting, `AEGIS_BRIDGE_FPS`, for camera, bridge and gateway (first proposed in PR `#130`, which was closed) | No |
| C8 | On every other connection the genuine camera failed the PRNU check (PCE 16.8, threshold 50). The clip has a keyframe only every 10 s, and a bridge joining in between decodes damaged pictures | Run 1 log. Offline, all 242 sampled frames of the intact clip score above 1,600; the other two clips stay below 36 | The simulator sends a keyframe every second and the bridge discards its first 2.5 s. **The PRNU threshold is unchanged** | No |

Job history on a tmpfs is lost when the `web` container restarts. The sealed evidence is not: it is in the `aegis_evidence_vault` volume.

## Checked without Docker

- `secret_policy init` on a fresh copy of the repository files, with the standard library only: 6 secrets written.
- `generate_certs.py` on the same copy: gateway, camera and mesh certificates created.

## Known limits

- The gateway uses one expected frame rate for all cameras.
- A camera that sends faster than `AEGIS_BRIDGE_FPS` makes the bridge fall behind; the simulator is set to the same rate.
- `web` runs the Next.js development server, also in prod.
- `setup_models.py` exits with code 0 even when a model is missing; the validation checks the files itself.
- `/telemetry/inject` always quarantines the camera, so the validation also requires that the attack was really sent over mTLS.
