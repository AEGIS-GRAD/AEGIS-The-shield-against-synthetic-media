# AEGIS Cybersecurity & DevSecOps Subsystem

This directory houses AEGIS's **5-layer security and DevSecOps engineering stack** protecting both verification paths (file uploads and live surveillance feeds), internal service-to-service communication, AI reasoning pipelines, forensic evidence custody, and CI/CD supply-chain gates.

For a curated reading guide, directory tree, and complete Week 1–13 task index covering every SecDevOps document across the repository, start with **[`docs/README.md`](docs/README.md)**, **[`week12/task06_thesis_security_evaluation.md`](docs/week12/task06_thesis_security_evaluation.md)**, and **[`THREAT_MODEL_full.md`](../shared/threat_model/THREAT_MODEL_full.md)**.

---

## 5-Layer Defense Architecture

1. **Perimeter & Zero-Trust Transport (`gateway/`, `transport/`):**
   - Camera mTLS device CA, 30-day ECDSA certs, hot-reloaded CRL revocation, per-session genesis binding, and ingestion anti-DoS token-bucket / connection limits.
   - Nginx reverse proxy + containerized **Gateway Upload Validator** (`gateway/validator/`) enforcing magic bytes, path-traversal confinement, PNG/JPEG polyglot & decompression-bomb blocking, and UTF-8/NFKC text sanitization.
   - Internal **13-service mTLS mesh** (`docker-compose.mtls.yml`, `audit_mesh_connections.py`) preventing plaintext downgrades and removing shared static keys between services.
2. **Stream Integrity & Physical Forensics (`stream_integrity/`, `forensics/prnu.py`, `fusion/`, `attacks/`):**
   - Bounded `StreamValidator` detecting timestamp regressions, jitter, duplicate, and reordered frames.
   - Recursive SHA-256 frame hash chaining paired with **PRNU hardware sensor verification** (`PCE >= 50.0`).
   - Fail-safe `FeedFusionEngine`: integrity or PRNU failures always produce `INTEGRITY_UNKNOWN`, never silently `AUTHENTIC`.
3. **AI, Prompt & MCP Application Security (`debate/prompt_security.py`, `mcp/mcp_security.py`, `eval/`):**
   - EXIF/filename sanitization, nonce-scoped `<UNTRUSTED_EVIDENCE_DATA>` tags, canary token leak guards, Planner/Judge output validation, MCP RBAC/SSRF/path confinement, and adaptive adversarial robustness checks.
4. **Tamper-Evident Forensics & SIEM (`forensics/`, `incident_response/`, `telemetry/`):**
   - Unified Evidence Vault (`evidence_vault.py`, `sealing.py`, `timestamping.py`, `keyring.py`, `verify_bundle.py`) with Ed25519 seals, RFC 3161 timestamps, cross-process ledger locks, and offline bundle verification.
   - Wazuh SIEM alert routing (`alert_router.py`), deduplication, Dead-Letter Queue, and Prometheus/Grafana observability.
5. **DevSecOps, Supply-Chain Hardening & Required CI Gates (`supply_chain/`, `.github/workflows/`):**
   - Exact `==` dependency pinning, non-root `USER` + `HEALTHCHECK` Dockerfiles, `read_only` + `cap_drop: [ALL]` Compose hardening, SHA-256 checkpoint verification (`weights_sha256.json`, `weights_only=True`), CycloneDX SBOM, and 5 unconditional required GitHub security gates.

---

## Directory Map

| Path | Responsibility | Key Modules / Entrypoints |
|---|---|---|
| [`docs/`](docs/README.md) | Week 1–13 chronological task docs, thesis security evaluation, pentest logs, failure-drill runbooks, audit reports, IR SOPs & SQL cookbooks | [`docs/README.md`](docs/README.md), [`task06_thesis_security_evaluation.md`](docs/week12/task06_thesis_security_evaluation.md), [`secdevops_architecture_master.md`](docs/reference/secdevops_architecture_master.md), [`task02_ci_branch_protection_guide.md`](docs/week12/task02_ci_branch_protection_guide.md) |
| [`gateway/`](gateway/README.md) | Edge upload validation & live camera ingestion gateway | `validator/app/main.py`, `ingestion/server.py`, `ingestion/telemetry.py`, `rtsp_bridge/bridge.py`, `nginx.conf.template`, `nginx.mtls.conf.template` |
| [`transport/`](transport/) | Camera & inter-service PKI, device lifecycle, session binding, mesh audit | `generate_certs.py`, `device_lifecycle.py`, `session_binding.py`, `mtls_service_mesh.py`, `audit_mesh_connections.py` |
| [`stream_integrity/`](stream_integrity/README.md) | Stateful temporal sequence & timestamp validation | `stream_validator.py`, `tests/test_stream_validator.py` |
| [`forensics/`](forensics/) | Evidence Vault, Ed25519 sealing, RFC 3161 timestamps, PRNU & hash chains | `evidence_vault.py`, `verify_bundle.py`, `sealing.py`, `timestamping.py`, `keyring.py`, `keyctl.py`, `prnu.py`, `hash_chain.py`, `model_provenance.py` |
| [`fusion/`](fusion/) | Fail-safe multi-track fusion (integrity + PRNU + AI score) | `feed_fusion.py`, `fusion_manifest.json`, `tests/test_fusion_harness.py` |
| [`attacks/`](attacks/) | Lossless FFV1 red-team stream generator (`clean`, `splice_*`, `replay_*`, `reorder_*`, `prnu_splice`, `auth_bypass`) | `generate_attack_streams.py` |
| [`fixtures/`](fixtures/) | Generated/gitignored runtime attack stream fixtures & test manifests | Populated via `security/attacks/generate_attack_streams.py` |
| [`incident_response/`](incident_response/) | Wazuh SIEM alert formatting, deduplication, DLQ & webhook/mTLS dispatch | `alert_router.py` |
| [`supply_chain/`](supply_chain/) | Weight SHA-256 manifest, safe model loader, CycloneDX SBOM | `model_integrity.py`, `weights_sha256.json`, `aegis_sbom.cdx.json` |
| [`telemetry/`](telemetry/README.md) | Prometheus & Grafana configs (plaintext dev + mTLS overlay) | `prometheus.yml`, `prometheus.mtls.yml`, `web-config.mtls.yml`, `grafana/` |
| [`tests/`](tests/) | Integration, mTLS mesh, device lifecycle, DoS, prompt defense, forensic soundness, supply-chain & CI gate suites | See commands below; includes `run_surveillance_pentest.py` & `run_prod_pentest.py` |

*(Runtime output folders such as `security/vault/` and `security/logs/` are gitignored and created dynamically during execution.)*

---

## Verification & Audit Commands

Generate local ephemeral PKI certificates and the 9 attack-harness stream scenarios first when running live-gateway suites locally:

```bash
python security/transport/generate_certs.py
python security/attacks/generate_attack_streams.py --output-dir security/fixtures/tampered_streams --fps 30
```

| Suite / Check | Command |
|---|---|
| **Full-mesh mTLS self-test audit** | `python security/transport/audit_mesh_connections.py --self-test` |
| **Attack harness, PRNU, DoS & lifecycle** | `pytest security/fusion/tests/ security/stream_integrity/tests/ security/tests/test_harness_integration.py security/tests/test_prnu.py security/tests/test_hash_chain.py security/tests/test_stream_dos_hardening.py security/tests/test_device_lifecycle.py security/tests/test_dual_mode_gateway.py security/tests/test_live_ingestion.py -v` |
| **Gateway Upload Validator** | `cd security/gateway/validator && pytest tests/ -v` |
| **Full mTLS mesh verification** | `pytest security/tests/test_full_mtls_mesh.py security/tests/test_detector_mtls.py security/tests/test_inter_service_mtls.py security/tests/test_mtls.py -v` |
| **Prompt & MCP payload injection** | `pytest security/tests/test_llm_prompt_defenses.py mcp/tests/test_mcp_security_hardening.py eval/tests/test_poisoning_and_alignment_study_b.py -v` |
| **Forensic vault soundness & integrity** | `pytest security/tests/test_forensic_soundness.py security/tests/test_evidence_vault.py security/tests/test_unified_evidence_vault.py security/tests/test_alert_routing.py security/tests/test_alert_resilience.py -v` |
| **Supply chain, weights & CI policy guard** | `pytest security/tests/test_supply_chain_hardening.py security/tests/test_required_security_ci_gates.py -v` |
| **Dynamic penetration test runners** | `pytest security/tests/run_surveillance_pentest.py security/tests/run_prod_pentest.py -v` |
| **Month 3 full pen-test (77 vectors, [log](./docs/week12/task01_month3_pentest_log.md))** | `pytest security/tests/test_month3_pentest.py security/tests/test_month3_pentest_live.py -v` |
| **Month 3 pen-test: gateway image/audio/video/text vectors** | `cd security/gateway/validator && pytest tests/test_month3_pentest_gateway.py -v` |
| **Failure drills & runbook verification ([report](./docs/week12/task03_failure_drills_report.md))** | `pytest security/tests/test_failure_drills.py -v -rs` |
| **Standalone offline bundle verifier ([CLI](../tools/evidence_verifier/README.md))** | `python tools/evidence_verifier/aegis_verify.py tools/evidence_verifier/sample_bundles/ && pytest tools/evidence_verifier/tests/ -v` |

---

## Infrastructure & CI/CD Workflows

| Asset | Role |
|---|---|
| [`../docker-compose.yml`](../docker-compose.yml) | Hardened service orchestration (`read_only`, `cap_drop: [ALL]`, `no-new-privileges:true`, isolated networks, resource bounds) |
| [`../docker-compose.mtls.yml`](../docker-compose.mtls.yml) | Strict mTLS mesh overlay disabling detector host ports and enforcing client-cert verification |
| [`../.gitleaks.toml`](../.gitleaks.toml) | Secret scanning allowlist/rules scoping build caches and test fixtures |
| [`../.github/workflows/ci-security-gates.yml`](../.github/workflows/ci-security-gates.yml) | **Required checks on `main`:** runs all 5 unconditional gates (`Attack Harness Categories`, `Prompt & Payload Injection Suite`, `Gateway Validator Suite`, `Adversarial Robustness Smoke Tests`, `mTLS Connection Audit`) |
| [`../.github/workflows/ci-security-supply-chain.yml`](../.github/workflows/ci-security-supply-chain.yml) | Gitleaks secret scan, `pip-audit`/`npm audit`, Trivy config & container scans, CycloneDX SBOM, checkpoint policy tests |
| [`../.github/workflows/ci-tests.yml`](../.github/workflows/ci-tests.yml) | Core surveillance, orchestrator/debate, edge, and per-detector CI test matrix |
| [`../.github/workflows/ci-docker-check.yml`](../.github/workflows/ci-docker-check.yml) | Full Docker Compose spin-up & health check verification |
| [`../.github/workflows/ci-gateway.yml`](../.github/workflows/ci-gateway.yml) | Legacy path-filtered Gateway Validator workflow (`security/gateway/**`); superseded for branch protection by `ci-security-gates.yml` |
