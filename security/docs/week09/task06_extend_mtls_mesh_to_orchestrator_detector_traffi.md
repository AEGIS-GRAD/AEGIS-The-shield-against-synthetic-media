# Week 09 · Task 6 — Extend mTLS Mesh to Orchestrator-Detector Traffic & Close Detector Ports

> **Task Metadata**
> - **Task:** `Week 09 · Task 6` (`M3 · W1 · T6`)
> - **Owner:** Omar Alaa
> - **Completed:** `2026-11-11`
> - **Commit(s):** `0f26c72 PR #73`
> - **Primary Artifacts:** `orchestrator/app/mesh_tls.py`, `docker-compose.mtls.yml`, `security/tests/test_detector_mtls.py`

---

## Summary
Implemented TLS client/server helpers (mesh_tls.py) and Docker Compose mTLS overlay closing plaintext detector host ports.

## Problem & Threat Context
Exposing detectors on plaintext HTTP :8001–8006 let local callers bypass Nginx validation and API key authentication.

## What Was Built
- **mesh_tls.py & docker-compose.mtls.yml Foundation:** Configures HTTPS mutual-TLS contexts on orchestrator, validator, and detectors, enforces url_allowed() anti-downgrade checks, and resets host ports via !reset [].
  - *Solves:* Forces strict cryptographic identity between orchestrator and detector microservices in mTLS deployments.

## How It Works
1. Enable strict mesh via AEGIS_MESH_STRICT=1 + dedicated /mesh/mesh_ca.crt.
2. Load client cert/key in orchestrator httpx client via client_tls_kwargs().
3. Fail closed in MeshTLSConfigError if strict mode lacks certs or attempts http:// downgrade.

## Engineering Rationale
Using a dedicated `mesh_ca.crt` separate from camera CA prevents a compromised outdoor camera cert from pretending to be an internal AI detector.

## Key Metrics & Outcomes
| Metric | Measurement |
|---|---|
| `22 passed` | test_detector_mtls.py |
| `0 downgrades` | url_allowed blocks http:// |

## Verification & Evidence

```bash
pytest security/tests/test_detector_mtls.py -v
```

**Observed Outcome:** 22 passed verifying fail-closed strict TLS config, plaintext HTTP downgrade block, and dev fallback parity.

### Referenced Code & Config Files
- [`orchestrator/app/mesh_tls.py`](../../../orchestrator/app/mesh_tls.py)
- [`docker-compose.mtls.yml`](../../../docker-compose.mtls.yml)
- [`security/tests/test_detector_mtls.py`](../../../security/tests/test_detector_mtls.py)
