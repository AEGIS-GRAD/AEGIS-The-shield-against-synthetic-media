# Week 13 · Task 4 — Enforce Non-Default Vault Signing Keys & MCP Authentication (M3-L18, M3-L19)

> **Task Metadata**
> - **Task:** `Week 13 · Task 4` (`M4 · W13 · T4`)
> - **Owner:** Yassine Yasser
> - **Completed:** `2026-12-07..14`
> - **Commit(s):** `6cbdb97 / dc69f4d / 309a448` (merged via PR `#128` · `e5875e4`)
> - **Primary Artifacts:** `security/forensics/secret_policy.py`, `security/forensics/evidence_vault.py`, `mcp/mcp_security.py`, `mcp/server.py`, `orchestrator/app/main.py`, `security/tests/gateway_env.py`, `security/tests/test_default_secrets_refusal.py`

---

## Summary
Eliminates every usable fallback/default secret across the Evidence Vault, MCP server, and orchestrator startup (`M3-L18`, `M3-L19`): `prod` deployments refuse missing, public-dev, placeholder, or short (`< 32` byte) signing keys and unauthenticated MCP servers with hard startup exit failures, add HMAC key-ID (`hmac_kid`) rotation metadata + retired-key verification, and update offline verifiers so unknown-key bundles report authenticity as not established.

---

## Problem & Threat Context
Previously, `EvidenceVault` fell back to a repository-committed signing key (`b"aegis_surveillance_node_secret_key_v1"`) whenever `AEGIS_VAULT_SIGNING_KEY` was unset, allowing anyone with source access to forge valid ledger records and ZIP bundles. Similarly, the FastMCP tool server permitted unauthenticated/demo-token operation unless manually overridden.

---

## What Was Built
- **Unified Secret Policy (`security/forensics/secret_policy.py`):**
  - Enforces key loading priority: explicit caller key -> secret-mount file (`AEGIS_VAULT_SIGNING_KEY_FILE`) -> `AEGIS_VAULT_SIGNING_KEY` env var.
  - Raises `InsecureSecretError` in `prod` for missing, known-dev, placeholder, or `< 32`-byte keys; generates a per-install `0600` random key in `<vault_dir>/.keys/vault_hmac.key` in `dev`.
  - Derives non-secret HMAC key IDs (`hk-` + 16 hex) embedded into every ledger entry and bundle signature, supporting rotated historical verification via `AEGIS_VAULT_RETIRED_SIGNING_KEYS_FILE`.
- **Fail-Loud Service Startup & Verifier Tightening (`mcp/`, `orchestrator/`, `aegis_verify.py`):**
  - Ingestion gateway, orchestrator lifespan, and MCP server exit hard (`78`) when misconfigured in `prod`; MCP auth is required by default with audited dev opt-in.
  - Offline verifiers no longer assume a default HMAC key when none is supplied.
- **38 Negative-Boot & Policy Tests (`security/tests/test_default_secrets_refusal.py` + `gateway_env.py`):**
  - Validates refusal of weak/default secrets in `prod` and provides per-process ephemeral test keys in `gateway_env.py`; wired into `.github/workflows/ci-security-gates.yml` (`attack-harness`).

---

### Referenced Code & Artifacts
- [`security/forensics/secret_policy.py`](../../../security/forensics/secret_policy.py)
- [`security/forensics/evidence_vault.py`](../../../security/forensics/evidence_vault.py)
- [`mcp/mcp_security.py`](../../../mcp/mcp_security.py)
- [`security/tests/gateway_env.py`](../../../security/tests/gateway_env.py)
- [`security/tests/test_default_secrets_refusal.py`](../../../security/tests/test_default_secrets_refusal.py)
