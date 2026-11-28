# AEGIS SecDevOps & Cybersecurity Documentation Index

Central table of contents for all **SecOps, Cybersecurity, Digital Forensics, and DevSecOps** documents across AEGIS.

---

## Recommended Reading Order (Reviewers, Mentor & Defense Prep)

If you are reviewing the security subsystem end-to-end for the first time:

1. **[Thesis Security Evaluation (`thesis_security_evaluation.md`)](thesis_security_evaluation.md)** — **Start here for defense / Chapter 5:** maps all 13 Chapter 1 §7.6 acceptance criteria to concrete suites, attack-block metrics, measured overhead, final architecture diagram, and residual risks.
2. **[Threat Model, §7.6 Criteria & §7.7 Residual Risks](../../shared/threat_model/THREAT_MODEL_full.md)** — Canonical 35 STRIDE/ATLAS attack scenarios, security requirements (`SR-01`–`SR-19`), validation criteria, and final residual-risk register (`R-01`–`R-14`).
3. **[Month 3 Full Pen-Test](month3_pentest_log.md)** + **[Failure Drills & Runbooks](failure_drills_report.md)** — 77 attack vectors across all 8 entry points (`0` post-fix) and 6 fault-injection drills mapped to on-call runbooks.
4. **[Inter-Service mTLS Architecture](inter_service_transport_security.md)** + **[Full-Mesh mTLS Audit Report](mtls_mesh_audit_report.md)** — Zero-trust mutual TLS across all 13 internal service identities (`mesh_ca.crt`).
5. **[Forensic Soundness Report](forensic_soundness_report.md)** + **[Offline Verifier CLI](../../tools/evidence_verifier/README.md)** — Ed25519 seals, RFC 3161 timestamps, cross-process ledger locks, and air-gapped verification.
6. **[Supply-Chain Hardening Report](supply_chain_hardening_report.md)** + **[Required CI Gates Guide](ci_branch_protection_guide.md)** — Dependency pinning, non-root containers, weight SHA-256 verification, and required branch-protection checks.

---

## 1. Documentation Inside `security/docs/`

### Evaluation, Architecture & Threat Baseline
| Document | Scope & Focus | Notes |
|---|---|---|
| [`thesis_security_evaluation.md`](thesis_security_evaluation.md) | Chapter 1 §7.6 criterion-to-evidence evaluation, final security architecture diagram, quantified attack/drill/robustness tables, measured per-layer overhead, and residual risks | **Week 12 Task 6 deliverable** (defense master evaluation). |
| [`secdevops_architecture_master.md`](secdevops_architecture_master.md) | Master SecDevOps architecture, concentric defense layers, codebase map, mathematical derivations (SHA-256 chains, `StreamValidator`, PRNU PCE, token bucket) | Written for Month 1–2 baseline (`21` early scenarios); superseded in scenario count by [`THREAT_MODEL_full.md`](../../shared/threat_model/THREAT_MODEL_full.md) (`35` scenarios). |

### Perimeter, mTLS Transport & Device Identity
| Document | Scope & Focus | Notes |
|---|---|---|
| [`device_authentication_design.md`](device_authentication_design.md) | Camera-to-ingestion mTLS Root CA design (`ssl.CERT_REQUIRED`, anti-spoofing guarantees) | Foundational camera PKI spec. |
| [`device_lifecycle_and_prnu_report.md`](device_lifecycle_and_prnu_report.md) | Per-camera ECDSA P-256 issuance, rotation overlap, hot-reloaded CRL revocation, per-session genesis binding, clock-skew enforcement, and real-camera PRNU evaluation | Week 11 Task 6 (`test_device_lifecycle.py`). |
| [`inter_service_transport_security.md`](inter_service_transport_security.md) | Zero-trust mTLS across gateway, fusion, alert router, and SIEM egress (NIST SP 800-207, TLS 1.3) | Month 2 transport design. |
| [`mtls_mesh_audit_report.md`](mtls_mesh_audit_report.md) | Full-mesh compose/nginx/Prometheus/live-probe audit output (`audit_mesh_connections.py`) | Week 10 Task 1 mesh verification. |

### Penetration Testing & AI Application Security
| Document | Scope & Focus | Notes |
|---|---|---|
| [`month3_pentest_log.md`](month3_pentest_log.md) | Full-system 77-vector NIST SP 800-115 penetration test log across file upload, gateway, bundles, MCP, evidence export, developer API, live stream, and compose/nginx | **Week 12 Task 1 deliverable** (`test_month3_pentest*.py`). |
| [`pen_test_surveillance_pipeline.md`](pen_test_surveillance_pipeline.md) | Live surveillance gateway 8-vector dynamic penetration test report (NIST SP 800-115) | Backed by `security/tests/run_surveillance_pentest.py`. |
| [`month2_pentest_log.md`](month2_pentest_log.md) | Month 2 dual-profile (`dev` vs `prod`) penetration test log across file-upload and streaming paths | Backed by `security/tests/run_prod_pentest.py`. |
| [`llm_prompt_defense_report.md`](llm_prompt_defense_report.md) | Planner/Judge prompt-injection defenses: NFKC & bidi stripping, EXIF/filename allowlists, `<UNTRUSTED_EVIDENCE_DATA>` nonce isolation, canary tokens, structured output guards | Month 3 / Week 10 Task 5 (`test_llm_prompt_defenses.py`). |
| [`archive/pen_test_log.md`](archive/pen_test_log.md) | Initial Month 1 REST API penetration test log | Historical archive; superseded by `month2_pentest_log.md` and `month3_pentest_log.md`. |

### Digital Forensics, Key Custody, Incident Response & Failure Drills
| Document | Scope & Focus | Notes |
|---|---|---|
| [`forensic_soundness_report.md`](forensic_soundness_report.md) | Attack/defense evaluation of Evidence Vault & offline bundle verifier: Ed25519 seals, RFC 3161 TSA timestamps, checkpoint signing, ledger lock & concurrency fixes | Week 11 Task 4 (`test_forensic_soundness.py`, 26 tests). |
| [`key_management_and_custody.md`](key_management_and_custody.md) | Evidence node Ed25519 keys, TSA keys, PKCS#8 encrypted storage, HSM/TPM boundary, rotation workflow | Companion to `security/forensics/keyring.py` & `keyctl.py`. |
| [`evidence_admissibility_checklist.md`](evidence_admissibility_checklist.md) | ISO/IEC 27037 & FRE 901/902 readiness and per-record verification checklist | Operational / examiner checklist. |
| [`incident_response_workflow.md`](incident_response_workflow.md) | NIST SP 800-61 Rev. 2 SOP, Wazuh rules (`100201`–`100204`), severity tiers, alert deduplication, DLQ, and SIEM schemas | Companion to `security/incident_response/alert_router.py`. |
| [`failure_drills_report.md`](failure_drills_report.md) | Live fault-injection drills (`DR-1`–`DR-6`: detector down, cert expiry, clock skew, SIEM outage, vault disk full, LLM down) | **Week 12 Task 3 deliverable** (`test_failure_drills.py`). |
| [`runbooks/README.md`](runbooks/README.md) | On-call response runbooks (`RB-01`–`RB-06`): [`RB-01`](runbooks/RB-01_detector_down.md), [`RB-02`](runbooks/RB-02_certificate_expiry.md), [`RB-03`](runbooks/RB-03_clock_skew.md), [`RB-04`](runbooks/RB-04_siem_down.md), [`RB-05`](runbooks/RB-05_vault_disk_full.md), [`RB-06`](runbooks/RB-06_llm_provider_down.md) | Mapped to `security/telemetry/alert_rules.yml`. |
| [`forensic_query_cookbook.sql`](forensic_query_cookbook.sql) | SQL queries (SQLite/PostgreSQL) for Unified Evidence Vault dossiers, multi-detector claims, and chain verification | Forensic Evidence Vault v2 queries. |
| [`flight_recorder_cookbook.sql`](flight_recorder_cookbook.sql) | SQL queries for `orchestrator/app/flight_recorder.db` latency, detector error rates, and audit lookup | Orchestrator SQLite audit queries. |

### Supply-Chain Hardening & Required CI/CD Gates
| Document | Scope & Focus | Notes |
|---|---|---|
| [`supply_chain_hardening_report.md`](supply_chain_hardening_report.md) | Gitleaks secret scan, `pip-audit`/`npm audit`, Trivy container/config fixes (`USER` + `HEALTHCHECK`, `read_only`, `cap_drop`), SHA-256 weight manifest + `weights_only=True`, CycloneDX SBOM | Week 11 Task 5 (`test_supply_chain_hardening.py`). |
| [`ci_branch_protection_guide.md`](ci_branch_protection_guide.md) | Setup guide for the 5 unconditional required security status checks on `main` and reproducible merge-blocking PR verification | Week 12 Task 2 (`ci-security-gates.yml`). |

---

## 2. Companion SecDevOps & Security Docs Across the Repo

Security reviews, threat models, data governance, offline verification, and adversarial evaluations that live in sibling top-level directories:

| Document | Location | Focus |
|---|---|---|
| [`THREAT_MODEL_full.md`](../../shared/threat_model/THREAT_MODEL_full.md) | `shared/threat_model/` | Full Chapter 1 §7 threat model: 35 STRIDE/ATLAS scenarios, `SR-01`–`SR-19`, §7.6 validation criteria, and §7.7 residual-risk register |
| [`THREAT_MODEL_short.md`](../../shared/threat_model/THREAT_MODEL_short.md) | `shared/threat_model/` | Concise executive summary of system threat surfaces and primary controls |
| [`tools/evidence_verifier/README.md`](../../tools/evidence_verifier/README.md) | `tools/evidence_verifier/` | Standalone zero-dependency offline bundle verifier CLI & sample genuine/tampered bundles (Week 12 Task 4) |
| [`security_review_orchestrator_debate_layer.md`](../../docs/security_review_orchestrator_debate_layer.md) | `docs/` | Threat assessment of LLM planner & debate judge layers (Month 2 Task 5) |
| [`mcp_threat_model_and_pentest.md`](../../docs/mcp_threat_model_and_pentest.md) | `docs/` | MCP server confused-deputy, RBAC, SSRF, path-traversal, and indirect prompt injection report |
| [`data_governance.md`](../../docs/data_governance.md) | `docs/` | Retention periods, GDPR/Law 151/2020 handling, log scrubbing, model & dataset licensing (Week 12 Task 5) |
| [`forensic_storage_design.md`](../../docs/forensic_storage_design.md) | `docs/` | Early forensic vault architecture design |
| [`finalized_forensic_storage_schema.md`](../../docs/finalized_forensic_storage_schema.md) | `docs/` | Finalized Evidence Vault schemas for Path A (file uploads) and Path B (live surveillance) |
| [`LIMITATIONS.md`](../../docs/LIMITATIONS.md) | `docs/` | Tracked system, evaluation, and security limitations ledger across Months 1–3 |
| [`adaptive_robustness_v2_report.md`](../../eval/reports/adaptive_robustness_v2_report.md) | `eval/reports/` | Clean vs. adversarial perturbation & adaptive PGD/EoT robustness evaluation |
| [`alignment_study_b_report.md`](../../eval/reports/alignment_study_b_report.md) | `eval/reports/` | Red-team poisoning evaluation (44 scenarios) against Orchestrator Planner & Debate Judge |
| [`red_team_poisoning_log.md`](../../eval/reports/red_team_poisoning_log.md) | `eval/reports/` | Scenario-by-scenario Planner/Judge poisoning outcomes |
| [`streaming_load_test_report.md`](../../eval/reports/streaming_load_test_report.md) | `eval/reports/` | Multi-feed mTLS + transport-only ingestion gateway load benchmark |
| [`live_inference_load_test_report.md`](../../eval/reports/live_inference_load_test_report.md) | `eval/reports/` | Multi-feed `prod` mTLS + PRNU + real MobileNetV3 INT8 & rPPG load benchmark |
