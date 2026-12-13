# Week 11 · Task 1 — Harden FastMCP Tool Server (RBAC Scopes, SSRF, Tenant Isolation & Audits)

> **Task Metadata**
> - **Task:** `Week 11 · Task 1` (`M3 · W3 · T1`)
> - **Owner:** hassanen
> - **Completed:** `2026-11-18..28`
> - **Commit(s):** `9d966a9 PR #97 + 10333f5 PR #111`
> - **Primary Artifacts:** `mcp/mcp_security.py`, `mcp/server.py`, `mcp/job_store.py`, `mcp/pen_test_mcp.py`, `docs/mcp_threat_model_and_pentest.md`

---

## Summary
Locked down AEGIS's Model Context Protocol server with scoped bearer auth, tenant job ownership, SSRF/path confinement, rate limits, and vault audit trails.

## Problem & Threat Context
Exposing AEGIS forensic tools via MCP to external AI agents introduces confused-deputy tenant leaks, cloud metadata SSRF (169.254.169.254), arbitrary file reads (/etc/passwd), and prompt poisoning.

## What Was Built
- **MCP Security Controls (mcp_security.py):** Enforces per-tool RBAC scopes, principal-bound job ownership (job_store.py), SSRF/private-IP URL blocks, path confinement, tool output sanitization, sliding rate limits, and hash-chained vault logging.
  - *Solves:* Allows outside MCP agents to use AEGIS tools without reading server secrets or other tenants' reports.

## How It Works
1. Authenticate caller token via MCPAuthManager & verify tool scope (e.g. mcp:verify:submit).
2. Validate path/URL inputs against SSRF private ranges & traversal patterns.
3. Bind created job_ids to caller principal_id inside VerificationJobStore.
4. Sanitize returned tool payloads and log every invocation to EvidenceVault.

## Engineering Rationale
Week 12 Pen-Test (`M3-01`/`M3-02`) caught demo keys still enabled in prod unless AEGIS_MCP_REQUIRE_AUTH=1; updated `mcp_security.py` so prod profile forces auth and rejects public demo tokens by default.

## Key Metrics & Outcomes
| Metric | Measurement |
|---|---|
| `12 / 12` | MCP pen-test vectors blocked |
| `12 tests` | test_mcp_security_hardening.py |
| `17 / 17` | Vault MCP audit logs chained |

## Verification & Evidence

```bash
python mcp/pen_test_mcp.py && pytest mcp/tests/test_mcp_security_hardening.py -v
```

**Observed Outcome:** 12/12 MCP pentest vectors (SSRF, traversal, RBAC, tenant isolation, flood) mitigated with 0 errors.

### Referenced Code & Config Files
- [`mcp/mcp_security.py`](../../../mcp/mcp_security.py)
- [`mcp/server.py`](../../../mcp/server.py)
- [`mcp/job_store.py`](../../../mcp/job_store.py)
- [`mcp/pen_test_mcp.py`](../../../mcp/pen_test_mcp.py)
- [`docs/mcp_threat_model_and_pentest.md`](../../../docs/mcp_threat_model_and_pentest.md)
