# AEGIS SecDevOps & Cybersecurity Documentation Hub

Chronologically organized documentation tree covering **Cybersecurity, Digital Forensics, and DevSecOps tasks** across **Weeks 1–16** (Months 1–4), complete with task owner, completion date, git commit attribution, operational runbooks, and supporting architecture specs.

---

## Directory Tree

```text
security/docs/
├── README.md
├── week01/
│   ├── task01_draft_the_initial_stride_threat_model_requiremen.md
│   ├── task02_docker_compose_skeleton_memory_caps_env_secrets.md
│   └── task03_strict_inter_service_json_api_security_contract.md
├── week02/
│   ├── task01_build_nginx_api_gateway_token_auth_container_wei.md
│   ├── task02_gateway_per_key_rate_limiting_10_r_s_50_mb_cap_r.md
│   └── task03_design_transport_security_plan_mtls_roadmap_web.md
├── week03/
│   ├── task01_gateway_upload_validator_sidecar_magic_bytes_pat.md
│   ├── task02_async_orchestrator_circuit_breaker_skeleton_fail.md
│   └── task03_prometheus_telemetry_scraping_full_stack_e2e_doc.md
├── week04/
│   ├── flight_recorder_cookbook.sql
│   ├── task01_relational_sqlite_flight_recorder_database_sql_a.md
│   ├── task02_orchestrator_endpoint_hardening_auth_100_mb_ceil.md
│   └── task03_month1_pentest_log.md
├── week05/
│   ├── task01_threat_model_the_live_surveillance_ingestion_pip.md
│   ├── task02_device_authentication_design.md
│   ├── task03_implement_recursive_sha_256_frame_hash_chaining.md
│   ├── task04_build_initial_camera_mutual_tls_mtls_transport_s.md
│   ├── task05_stateful_sequence_number_timestamp_jitter_stream.md
│   └── task06_lossless_ffv1_attack_simulation_harness_cyber_fo.md
├── week06/
│   ├── task01_deploy_hash_chaining_streamvalidator_into_live_i.md
│   ├── task02_prnu_sensor_fingerprint_baseline_extraction_db4.md
│   ├── task03_enforce_mtls_authentication_in_live_ingestion_en.md
│   ├── task04_expand_attack_simulation_harness_prnu_splice_aut.md
│   ├── task05_incident_response_workflow.md
│   └── task06_harden_live_streaming_endpoint_against_flood_slo.md
├── week07/
│   ├── task01_continuous_non_blocking_prnu_monitoring_inside_l.md
│   ├── task02_pen_test_surveillance_pipeline.md
│   ├── task03_dual_mode_ingestion_real_time_sse_telemetry_brid.md
│   ├── task04_design_build_forensic_evidence_vault_cas_blobs_h.md
│   ├── task05_implement_wazuh_siem_alertrouter_deduplication_e.md
│   └── task06_multi_feed_32_stream_transport_scalability_load.md
├── week08/
│   ├── forensic_query_cookbook.sql
│   ├── task01_month2_pentest_log.md
│   ├── task02_finalize_unified_forensic_storage_schema_sql_aud.md
│   ├── task03_wire_feed_integrity_fusion_to_alertrouter_enrich.md
│   ├── task04_complete_feed_integrity_fusion_anti_flapping_tie.md
│   ├── task05_security_review_of_llm_planner_multi_agent_debat.md
│   └── task06_inter_service_transport_security.md
├── week09/
│   ├── task01_extend_gateway_validation_to_images_text_polyglo.md
│   ├── task02_close_surveillance_ci_blind_spot_audit_full_pyte.md
│   ├── task03_complete_observability_multi_service_scraping_gr.md
│   ├── task04_update_stride_atlas_threat_model_for_images_text.md
│   ├── task05_loss_proof_siem_alert_delivery_with_disk_spool_b.md
│   └── task06_extend_mtls_mesh_to_orchestrator_detector_traffi.md
├── week10/
│   ├── task01_mtls_mesh_audit_report.md
│   ├── task02_build_adversarial_robustness_harness_v1_perturba.md
│   ├── task03_extend_unified_evidence_vault_to_all_5_modalitie.md
│   ├── task04_automated_real_camera_rtsp_to_mtls_ingestion_bri.md
│   ├── task05_llm_prompt_defense_report.md
│   └── task06_real_inference_live_load_60_min_soak_test_closes.md
├── week11/
│   ├── evidence_admissibility_checklist.md
│   ├── key_management_and_custody.md
│   ├── task01_harden_fastmcp_tool_server_rbac_scopes_ssrf_tena.md
│   ├── task02_judge_planner_poisoning_guards_alignment_study_b.md
│   ├── task03_adversarial_robustness_v2_adaptive_evasion_agent.md
│   ├── task04_forensic_soundness_report.md
│   ├── task05_supply_chain_hardening_report.md
│   └── task06_device_lifecycle_and_prnu_report.md
├── week12/
│   ├── task01_month3_pentest_log.md
│   ├── task02_ci_branch_protection_guide.md
│   ├── task03_failure_drills_report.md
│   ├── task04_independent_zero_dependency_offline_evidence_ver.md
│   ├── task05_privacy_retention_legal_compliance_data_governan.md
│   └── task06_thesis_security_evaluation.md
├── week13/
│   ├── task01_enable_live_stream_ai_inference_by_default_m3_l2.md
│   ├── task02_verified_ring_buffer.md
│   ├── task03_attack_triggered_stream_quarantine_and_n_frame_loop.md
│   ├── task04_enforce_non_default_vault_signing_keys_and_mcp_auth.md
│   ├── task05_court_admissible_report_bundles_and_offline_verifier.md
│   └── task06_rebuild_surveillance_fixtures_from_real_bytes.md
├── week14/
│   ├── task02_quarantine_loop_red_team_and_hardening.md
│   ├── task03_llm_planner_and_narrative_red_team.md
│   ├── task04_offline_verifier_tamper_matrix.md
│   ├── task05_live_soak_and_multi_feed_stress.md
│   └── task06_ci_7_security_gates_verification.md
├── week15/
│   └── task04_live_judge_study_b_validation.md
├── week16/
│   ├── task01_7_gate_ci_release_audit.md
│   └── task05_secrets_and_container_audit.md
├── runbooks/
│   ├── RB-01_detector_down.md
│   ├── RB-02_certificate_expiry.md
│   ├── RB-03_clock_skew.md
│   ├── RB-04_siem_down.md
│   ├── RB-05_vault_disk_full.md
│   ├── RB-06_llm_provider_down.md
│   └── README.md
├── reference/
│   └── secdevops_architecture_master.md
```

---

## Recommended Reading Order (Defense & Mentor Review)

1. **[Week 12 · Task 6 — Thesis Security Evaluation](week12/task06_thesis_security_evaluation.md)** — Maps all 13 Chapter 1 §7.6 criteria to automated suites, quantified attack blocks, measured runtime overhead, and residual risks.
2. **[Threat Model, §7.6 Criteria & §7.7 Residual Risks](../../shared/threat_model/THREAT_MODEL_full.md)** — Canonical 35 STRIDE/ATLAS scenarios, security requirements (`SR-01`–`SR-19`), and residual-risk register (`R-01`–`R-14`).
3. **[Week 12 · Task 1 — Month 3 Full Pen-Test (77 Vectors)](week12/task01_month3_pentest_log.md)** + **[Week 12 · Task 3 — Failure Drills & Runbooks](week12/task03_failure_drills_report.md)** (`runbooks/`).
4. **[Week 10 · Task 1 — Full-Mesh 13-Service mTLS Audit](week10/task01_mtls_mesh_audit_report.md)** + **[Week 08 · Task 6 — Inter-Service mTLS Architecture](week08/task06_inter_service_transport_security.md)**.
5. **[Week 11 · Task 4 — Forensic Soundness (Ed25519 + RFC 3161)](week11/task04_forensic_soundness_report.md)** + **[Week 12 · Task 4 — Offline Bundle Verifier](week12/task04_independent_zero_dependency_offline_evidence_ver.md)**.
6. **[Week 11 · Task 5 — Supply-Chain Hardening](week11/task05_supply_chain_hardening_report.md)** + **[Week 12 · Task 2 — Required Security CI Gates](week12/task02_ci_branch_protection_guide.md)**.
7. **[Week 13 · Task 1 — Default-ON Live-Stream AI Inference](week13/task01_enable_live_stream_ai_inference_by_default_m3_l2.md)** — Latest Month 4 upgrade (`M3-L22`).

8. **[Week 15 · Task 4 — Live Judge Validation of Alignment Study B](week15/task04_live_judge_study_b_validation.md)** — Quantified verdict/narrative flip rates, optical-quality discounting impact, and residual-risk register.

---

## Complete Week-by-Week Task Index (Months 1–4)

| Task | Documentation | Owner | Completed | Commit(s) | Primary Code / Artifact |
|---|---|---|---|---|---|
| **W01·T1** | [Draft the Initial STRIDE Threat Model & Requirements (SR-01..SR-19)](week01/task01_draft_the_initial_stride_threat_model_requiremen.md) | Yassine Yasser | `2026-09-05` | `93f52ba / c7b8011` | `shared/threat_model/THREAT_MODEL_full.md` |
| **W01·T2** | [Docker Compose Skeleton, Memory Caps, .env Secrets & Compose CI](week01/task02_docker_compose_skeleton_memory_caps_env_secrets.md) | Omar Alaa | `2026-09-01` | `PRs #2, #4, #5` | `docker-compose.yml` |
| **W01·T3** | [Strict Inter-Service JSON-API Security Contract (SCHEMA.md)](week01/task03_strict_inter_service_json_api_security_contract.md) | Omar Alaa | `2026-08-31` | `PR #1 · 0177bad / 4b589a9` | `shared/json-api-contracts-schema/SCHEMA.md` |
| **W02·T1** | [Build Nginx API Gateway, Token Auth & Container Weight Isolation](week02/task01_build_nginx_api_gateway_token_auth_container_wei.md) | Omar Alaa | `2026-09-07..11` | `0c28212 / 6f93afa / b7f998f` | `security/gateway/nginx.conf.template` |
| **W02·T2** | [Gateway Per-Key Rate Limiting (10 r/s), 50 MB Cap & Regression Scripts](week02/task02_gateway_per_key_rate_limiting_10_r_s_50_mb_cap_r.md) | Omar Alaa | `2026-09-07` | `ba42588 / c07d981 / 6f93afa` | `security/gateway/nginx.conf.template` |
| **W02·T3** | [Design Transport Security Plan (mTLS Roadmap) & Web CI Bootstrap](week02/task03_design_transport_security_plan_mtls_roadmap_web.md) | Yassine Yasser | `2026-09-04..07` | `ea31f61 / d8f92bc / 508c47c` | `shared/Transport_Security_Plan/TRANSPORT_SECURITY.md` |
| **W03·T1** | [Gateway Upload Validator Sidecar (Magic Bytes & Path Confinement)](week03/task01_gateway_upload_validator_sidecar_magic_bytes_pat.md) | Yassine Yasser | `2026-09-13` | `3317a8e / ci-gateway.yml` | `security/gateway/validator/app/main.py` |
| **W03·T2** | [Async Orchestrator Circuit Breaker Skeleton (Fail-Fast Resilience)](week03/task02_async_orchestrator_circuit_breaker_skeleton_fail.md) | Omar Alaa | `2026-09-13..17` | `474aa46 / 08aebd0 PR #12` | `orchestrator/app/circuit_breaker.py` |
| **W03·T3** | [Prometheus Telemetry Scraping & Full-Stack E2E Docker CI Pipeline](week03/task03_prometheus_telemetry_scraping_full_stack_e2e_doc.md) | Omar Alaa | `2026-09-13..19` | `ea1adb5 / bf5413b PR #13 / PR #17` | `security/telemetry/prometheus.yml` |
| **W04·T1** | [Relational SQLite Flight Recorder Database & SQL Audit Cookbook](week04/task01_relational_sqlite_flight_recorder_database_sql_a.md) | Omar Alaa | `2026-09-25` | `8f23328 / 72bf4f8 PR #21` | `orchestrator/app/db.py` |
| **W04·T2** | [Orchestrator Endpoint Hardening (Auth, 100 MB Ceiling, Path Hygiene)](week04/task02_orchestrator_endpoint_hardening_auth_100_mb_ceil.md) | Omar Alaa | `2026-09-27` | `e4683dd / 66bf46d PR #25` | `orchestrator/app/main.py` |
| **W04·T3** | [Month 1 Mini Pen-Test & Automated Key Alignment](week04/task03_month1_pentest_log.md) | Omar Alaa | `2026-09-27` | `e4683dd / 66bf46d PR #25` | `security/docs/archive/pen_test_log.md` |
| **W05·T1** | [Threat-Model the Live Surveillance Ingestion Pipeline](week05/task01_threat_model_the_live_surveillance_ingestion_pip.md) | Omar Alaa | `2026-10-02` | `67d7a54 PR #32` | `shared/threat_model/THREAT_MODEL_full.md` |
| **W05·T2** | [Design the Camera Device Authentication & mTLS Architecture](week05/task02_device_authentication_design.md) | Omar Alaa | `2026-09-28..10-02` | `4a0656a / 67d7a54 PR #32` | `security/docs/device_authentication_design.md` |
| **W05·T3** | [Implement Recursive SHA-256 Frame Hash-Chaining Prototype](week05/task03_implement_recursive_sha_256_frame_hash_chaining.md) | Omar Alaa | `2026-09-28` | `08f759b / 2273ac9 PR #28` | `security/forensics/hash_chain.py` |
| **W05·T4** | [Build Initial Camera Mutual-TLS (mTLS) Transport Server & PKI](week05/task04_build_initial_camera_mutual_tls_mtls_transport_s.md) | Omar Alaa | `2026-09-28` | `0bc8acd PR #29` | `security/transport/generate_certs.py` |
| **W05·T5** | [Stateful Sequence-Number & Timestamp Jitter StreamValidator](week05/task05_stateful_sequence_number_timestamp_jitter_stream.md) | Yassine Yasser | `2026-09-28` | `6e71dfa PR #31` | `security/stream_integrity/stream_validator.py` |
| **W05·T6** | [Lossless FFV1 Attack-Simulation Harness & Cyber Fortress E2E](week05/task06_lossless_ffv1_attack_simulation_harness_cyber_fo.md) | Yassine Yasser | `2026-09-28..10-02` | `5cf1c9d PR #30 + f0d4a26 PR #33` | `security/attacks/generate_attack_streams.py` |
| **W06·T1** | [Deploy Hash-Chaining & StreamValidator into Live Ingestion Gateway](week06/task01_deploy_hash_chaining_streamvalidator_into_live_i.md) | Omar Alaa | `2026-10-05..06` | `6e284b1 / 47ffcce PR #40` | `security/gateway/ingestion/server.py` |
| **W06·T2** | [PRNU Sensor-Fingerprint Baseline Extraction (db4 DWT + PCE)](week06/task02_prnu_sensor_fingerprint_baseline_extraction_db4.md) | Omar Alaa | `2026-10-05..06` | `46333df PR #41` | `security/forensics/prnu.py` |
| **W06·T3** | [Enforce mTLS Authentication in Live Ingestion Endpoint (:8443)](week06/task03_enforce_mtls_authentication_in_live_ingestion_en.md) | Omar Alaa | `2026-10-05..06` | `6e284b1 / 980f816 PR #40` | `security/gateway/ingestion/server.py` |
| **W06·T4** | [Expand Attack-Simulation Harness (prnu_splice & auth_bypass)](week06/task04_expand_attack_simulation_harness_prnu_splice_aut.md) | Yassine Yasser | `2026-10-10` | `5a168b1 PR #48` | `security/attacks/generate_attack_streams.py` |
| **W06·T5** | [Design Incident-Response & SIEM Escalation Workflow (AEGIS-SOP-IR-001)](week06/task05_incident_response_workflow.md) | Yassine Yasser | `2026-10-10` | `5a168b1 PR #48` | `security/docs/incident_response_workflow.md` |
| **W06·T6** | [Harden Live Streaming Endpoint Against Flood & Slowloris DoS](week06/task06_harden_live_streaming_endpoint_against_flood_slo.md) | Yassine Yasser | `2026-10-10` | `5a168b1 PR #48` | `security/gateway/ingestion/server.py` |
| **W07·T1** | [Continuous Non-Blocking PRNU Monitoring Inside Live Gateway](week07/task01_continuous_non_blocking_prnu_monitoring_inside_l.md) | Omar Alaa | `2026-10-13` | `00d5ae2 PR #51` | `security/forensics/prnu.py` |
| **W07·T2** | [Live Surveillance 8-Vector Pen-Test (PT-01..PT-08) & Docs Hub](week07/task02_pen_test_surveillance_pipeline.md) | Omar Alaa | `2026-10-13` | `40867a2 PR #50 + 2436cd2 PR #52` | `security/tests/run_surveillance_pentest.py` |
| **W07·T3** | [Dual-Mode Ingestion & Real-Time SSE Telemetry Bridge (:8444)](week07/task03_dual_mode_ingestion_real_time_sse_telemetry_brid.md) | Omar Alaa | `2026-10-13` | `209f8d8` | `security/gateway/ingestion/telemetry.py` |
| **W07·T4** | [Design & Build Forensic Evidence Vault (CAS Blobs + Hash Ledger)](week07/task04_design_build_forensic_evidence_vault_cas_blobs_h.md) | Omar Alaa | `N/A` | `ab8f396 PR #58 (2026-10-17) · design: docs/forensic_storage_design.md` | `security/forensics/evidence_vault.py` |
| **W07·T5** | [Implement Wazuh SIEM AlertRouter & Deduplication Engine](week07/task05_implement_wazuh_siem_alertrouter_deduplication_e.md) | undefined | `2026-10-20` | `7863619 PR #65` | `security/incident_response/alert_router.py` |
| **W07·T6** | [Multi-Feed 32-Stream Transport Scalability & Load Test](week07/task06_multi_feed_32_stream_transport_scalability_load.md) | Omar Alaa | `2026-10-17..18` | `ab8f396 PR #58 + 2a54588 PR #59` | `eval/scripts/load_test_streaming_pipeline.py` |
| **W08·T1** | [Dual-Profile Full-Pipeline Pen-Test (13 Vectors) & Remediations](week08/task01_month2_pentest_log.md) | Omar Alaa | `2026-10-21` | `38778f0 PR #67` | `security/tests/run_prod_pentest.py` |
| **W08·T2** | [Finalize Unified Forensic Storage Schema & SQL Audit Cookbook](week08/task02_finalize_unified_forensic_storage_schema_sql_aud.md) | undefined | `2026-10-26` | `b56e300 PR #69` | `docs/finalized_forensic_storage_schema.md` |
| **W08·T3** | [Wire Feed-Integrity Fusion to AlertRouter & Enrich Alerts](week08/task03_wire_feed_integrity_fusion_to_alertrouter_enrich.md) | undefined | `2026-10-20` | `7863619 PR #65` | `security/fusion/feed_fusion.py` |
| **W08·T4** | [Complete Feed-Integrity Fusion & Anti-Flapping Tiered Engine](week08/task04_complete_feed_integrity_fusion_anti_flapping_tie.md) | Omar Alaa | `2026-10-15..11-13` | `a501f90 / fadf4ae / 34063ab` | `security/fusion/feed_fusion.py` |
| **W08·T5** | [Security Review of LLM Planner & Multi-Agent Debate Layer](week08/task05_security_review_of_llm_planner_multi_agent_debat.md) | undefined | `2026-10-26` | `b56e300 PR #69` | `docs/security_review_orchestrator_debate_layer.md` |
| **W08·T6** | [Inter-Service Mutual-TLS Transport Layer (Mesh & Alert Egress)](week08/task06_inter_service_transport_security.md) | Omar Alaa | `2026-10-21` | `8693c1d PR #68` | `security/transport/mtls_service_mesh.py` |
| **W09·T1** | [Extend Gateway Validation to Images & Text (Polyglots & Decompression Bombs)](week09/task01_extend_gateway_validation_to_images_text_polyglo.md) | Omar Alaa | `2026-11-16` | `140db01 PR #91` | `security/gateway/validator/app/content_safety.py` |
| **W09·T2** | [Close Surveillance CI Blind Spot & Audit Full Pytest Collection](week09/task02_close_surveillance_ci_blind_spot_audit_full_pyte.md) | Omar Alaa | `2026-11-16` | `ad6be95 / 31b057e PR #91` | `.github/workflows/ci-tests.yml` |
| **W09·T3** | [Complete Observability: Multi-Service Scraping & Grafana Dashboards as Code](week09/task03_complete_observability_multi_service_scraping_gr.md) | undefined | `2026-11-14` | `e810de8 / cac68dc PR #82` | `orchestrator/app/telemetry.py` |
| **W09·T4** | [Update STRIDE/ATLAS Threat Model for Images, Text, Weights & MCP](week09/task04_update_stride_atlas_threat_model_for_images_text.md) | undefined | `2026-11-14..28` | `e810de8 PR #82 + 10333f5 PR #111` | `shared/threat_model/THREAT_MODEL_full.md` |
| **W09·T5** | [Loss-Proof SIEM Alert Delivery with Disk Spool, Backoff & DLQ](week09/task05_loss_proof_siem_alert_delivery_with_disk_spool_b.md) | Omar Alaa | `2026-11-11` | `942807a PR #72` | `security/incident_response/alert_router.py` |
| **W09·T6** | [Extend mTLS Mesh to Orchestrator-Detector Traffic & Close Detector Ports](week09/task06_extend_mtls_mesh_to_orchestrator_detector_traffi.md) | Omar Alaa | `2026-11-11` | `0f26c72 PR #73` | `orchestrator/app/mesh_tls.py` |
| **W10·T1** | [Complete 13-Service Zero-Trust mTLS Mesh & Automated Audit Script](week10/task01_mtls_mesh_audit_report.md) | Omar Alaa | `2026-11-11` | `b58307f PR #74` | `security/transport/audit_mesh_connections.py` |
| **W10·T2** | [Build Adversarial Robustness Harness v1 (Perturbation Matrices)](week10/task02_build_adversarial_robustness_harness_v1_perturba.md) | Yassine Yasser | `2026-11-18` | `9e92cce PR #98` | `eval/robustness/harness.py` |
| **W10·T3** | [Extend Unified Evidence Vault to All 5 Modalities & /vault/export/{id}](week10/task03_extend_unified_evidence_vault_to_all_5_modalitie.md) | undefined | `2026-11-15` | `18d4faf PR #84` | `security/forensics/evidence_vault.py` |
| **W10·T4** | [Automated Real-Camera RTSP-to-mTLS Ingestion Bridge](week10/task04_automated_real_camera_rtsp_to_mtls_ingestion_bri.md) | undefined | `2026-11-15` | `18d4faf PR #84` | `security/gateway/rtsp_bridge/bridge.py` |
| **W10·T5** | [LLM Prompt-Injection Defenses & 46-Case Red-Team Suite](week10/task05_llm_prompt_defense_report.md) | Omar Alaa | `2026-11-11` | `9c679ba / 4dcd785 PR #75` | `debate/prompt_security.py` |
| **W10·T6** | [Real-Inference Live Load & 60-Min Soak Test (Closes M2-L15)](week10/task06_real_inference_live_load_60_min_soak_test_closes.md) | Yassine Yasser | `2026-11-18` | `0985c6e PR #98` | `security/gateway/ingestion/live_inference.py` |
| **W11·T1** | [Harden FastMCP Tool Server (RBAC Scopes, SSRF, Tenant Isolation & Audits)](week11/task01_harden_fastmcp_tool_server_rbac_scopes_ssrf_tena.md) | undefined | `2026-11-18..28` | `9d966a9 PR #97 + 10333f5 PR #111` | `mcp/mcp_security.py` |
| **W11·T2** | [Judge & Planner Poisoning Guards + Alignment Study B (44 Scenarios)](week11/task02_judge_planner_poisoning_guards_alignment_study_b.md) | undefined | `2026-11-18..21` | `9d966a9 PR #97 + d4f2806 PR #100` | `debate/poisoning_guard.py` |
| **W11·T3** | [Adversarial Robustness v2: Adaptive Evasion, Agentic Paraphrasing & Mitigations](week11/task03_adversarial_robustness_v2_adaptive_evasion_agent.md) | Omar Alaa | `2026-11-17` | `d5c2499 PR #96` | `eval/adaptive_robustness/blackbox_evasion.py` |
| **W11·T4** | [Forensic Soundness: Ed25519 Seals, RFC 3161 Timestamps & Race Fixes](week11/task04_forensic_soundness_report.md) | Yassine Yasser | `2026-11-18` | `9ea0ab6 / 785d59a PR #98` | `security/forensics/sealing.py` |
| **W11·T5** | [Container & Supply-Chain Hardening (weights_only, SBOM, Trivy, Gitleaks)](week11/task05_supply_chain_hardening_report.md) | Omar Alaa | `2026-11-17..25` | `41b2f0f / 64f47b9 PR #95` | `security/supply_chain/model_integrity.py` |
| **W11·T6** | [Camera Device Lifecycle (ECDSA CRLs), Session Nonces & Real PRNU Test](week11/task06_device_lifecycle_and_prnu_report.md) | Yassine Yasser | `2026-11-18` | `a54a3f6 PR #98` | `security/transport/device_lifecycle.py` |
| **W12·T1** | [Full 77-Vector Penetration Test Across All Entry Points & Residual Register](week12/task01_month3_pentest_log.md) | Yassine Yasser | `2026-11-28` | `10333f5 PR #111 + 7857f1e` | `security/gateway/upload_policy.py` |
| **W12·T2** | [Enforce 5 Unconditional Required Security CI Gates on main](week12/task02_ci_branch_protection_guide.md) | Omar Alaa | `2026-11-26` | `ac2b77f / 61e5e77 PR #106` | `.github/workflows/ci-security-gates.yml` |
| **W12·T3** | [Fault-Injection Failure Drills (DR-1..DR-6), Expiry Monitor & 6 Runbooks](week12/task03_failure_drills_report.md) | Yassine Yasser | `2026-11-28` | `ca3c491 PR #112 merged c60c1b8 + 7857f1e` | `security/tests/test_failure_drills.py` |
| **W12·T4** | [Independent Zero-Dependency Offline Evidence Verifier CLI & Bundles](week12/task04_independent_zero_dependency_offline_evidence_ver.md) | undefined | `2026-11-25` | `18c02c0 PR #103` | `tools/evidence_verifier/aegis_verify.py` |
| **W12·T5** | [Privacy, Retention, Legal Compliance & Data Governance Review](week12/task05_privacy_retention_legal_compliance_data_governan.md) | undefined | `2026-11-25` | `18c02c0 PR #103` | `docs/data_governance.md` |
| **W12·T6** | [Thesis Security Evaluation (§7.6 Mapping), Benchmarks & Master Docs Index](week12/task06_thesis_security_evaluation.md) | Omar Alaa | `2026-11-28` | `PR #110 a3a3ab7 + PR #113 d9c977e / 2402025 -> b709b7e` | `security/docs/thesis_security_evaluation.md` |
| **W13·T1** | [Enable Live-Stream AI Inference by Default (M3-L22)](week13/task01_enable_live_stream_ai_inference_by_default_m3_l2.md) | Omar Alaa | `2026-12-07` | `156d52e` | `security/gateway/ingestion/live_inference.py` |
| **W13·T2** | [Build the N-Frame Verified Ring Buffer](week13/task02_verified_ring_buffer.md) | Omar Alaa | `2026-12-12` | `61e22c7` | `security/stream_integrity/verified_ring_buffer.py` |
| **W13·T3** | [Attack-Triggered Stream Quarantine & N-Frame Loop](week13/task03_attack_triggered_stream_quarantine_and_n_frame_loop.md) | Ahmed Hassanen | `2026-12-08..09` | `2af1704 / 383af00 PR #124` | `security/gateway/ingestion/quarantine.py` |
| **W13·T4** | [Enforce Non-Default Vault Signing Keys & MCP Auth (M3-L18/19)](week13/task04_enforce_non_default_vault_signing_keys_and_mcp_auth.md) | Yassine Yasser | `2026-12-07..14` | `6cbdb97 PR #128` | `security/forensics/secret_policy.py` |
| **W13·T5** | [Court-Admissible Report Bundles (v2.0) & Offline Verifier](week13/task05_court_admissible_report_bundles_and_offline_verifier.md) | Ahmed Hassanen | `2026-12-08` | `2af1704 PR #124` | `security/forensics/court_report.py` |
| **W13·T6** | [Rebuild Surveillance Ground-Truth & Judge Fixtures from Real Bytes](week13/task06_rebuild_surveillance_fixtures_from_real_bytes.md) | Yassine Yasser | `2026-12-07..13` | `05a6498 PR #127` | `security/stream_integrity/byte_integrity.py` |
| **W14·T2** | [Red-Team & Pen-Test the N-Frame Quarantine Loop (26 Vectors)](week14/task02_quarantine_loop_red_team_and_hardening.md) | Omar Alaa | `2026-12-15` | `0af7d76 PR #133` | `security/attacks/quarantine_loop_pentest.py` |
| **W14·T3** | [Red-Team Two-Stage LLM Planner & Court-Admissible Narrative (36 Vectors)](week14/task03_llm_planner_and_narrative_red_team.md) | Cybersecurity Team | `2026-12` | `d9172c0 PR #135` | `debate/citation_validator.py` |
| **W14·T4** | [Validate Offline Verifier on Genuine & Tampered Court Bundles (28 Variants)](week14/task04_offline_verifier_tamper_matrix.md) | Yassine Yasser | `2026-12` | `0663107 / f07f4c8 PR #129` | `tools/evidence_verifier/aegis_verify.py` |
| **W14·T5** | [Live Soak & Multi-Feed Stress Test (AI Inference + N-Frame Loop)](week14/task05_live_soak_and_multi_feed_stress.md) | Cybersecurity Team | `2026-12` | `d9172c0 PR #135` | `eval/scripts/soak_and_stress_live_loop.py` |
| **W14·T6** | [Verify All 7 CI Security Gates Pass & Blocked-PR Guide](week14/task06_ci_7_security_gates_verification.md) | Omar Alaa | `2026-12-16` | `850c89e PR #134` | `.github/workflows/ci-security-gates.yml` |
| **W15·T4** | [Validate Alignment Study B Poisoning Mitigations in the Live Judge](week15/task04_live_judge_study_b_validation.md) | Omar Alaa | `2026-12-23` | `b54444e PR #138` | `eval/scripts/validate_live_judge_study_b.py` |
| **W16·T1** | [Run the Full 7-Gate Security CI Suite on the Release Candidate](week16/task01_7_gate_ci_release_audit.md) | Omar Alaa | `2026-12-23` | `feat/m4-w4-cyber-t1-7gate-rc-audit` | `security/tests/verify_7_ci_gates.py` |
| **W16·T5** | [Verify Zero Leaked Secrets, Dev Keys & Non-Root Container Audit](week16/task05_secrets_and_container_audit.md) | Omar Alaa | `2026-12-23` | `7507966 (feat/m4-w4-cyber-t5-secrets-container-audit)` | `security/supply_chain/audit_containers.py` |

---

## Supporting Operational & Companion Documents

### Inside `security/docs/`
- **Operational Runbooks (`runbooks/`):** [`runbooks/README.md`](runbooks/README.md) · [`RB-01`](runbooks/RB-01_detector_down.md) · [`RB-02`](runbooks/RB-02_certificate_expiry.md) · [`RB-03`](runbooks/RB-03_clock_skew.md) · [`RB-04`](runbooks/RB-04_siem_down.md) · [`RB-05`](runbooks/RB-05_vault_disk_full.md) · [`RB-06`](runbooks/RB-06_llm_provider_down.md)
- **Custody, SQL & Baseline Reference:** [`week04/flight_recorder_cookbook.sql`](week04/flight_recorder_cookbook.sql) · [`week08/forensic_query_cookbook.sql`](week08/forensic_query_cookbook.sql) · [`week11/key_management_and_custody.md`](week11/key_management_and_custody.md) · [`week11/evidence_admissibility_checklist.md`](week11/evidence_admissibility_checklist.md) · [`reference/secdevops_architecture_master.md`](reference/secdevops_architecture_master.md)

### Companion Security & Evaluation Docs Across Sibling Repo Directories
| Document | Location | Focus |
|---|---|---|
| [`THREAT_MODEL_full.md`](../../shared/threat_model/THREAT_MODEL_full.md) | `shared/threat_model/` | 35 STRIDE/ATLAS scenarios, `SR-01`–`SR-19`, §7.6 criteria & §7.7 residual risks |
| [`THREAT_MODEL_short.md`](../../shared/threat_model/THREAT_MODEL_short.md) | `shared/threat_model/` | Concise threat surface summary |
| [`tools/evidence_verifier/README.md`](../../tools/evidence_verifier/README.md) | `tools/evidence_verifier/` | Zero-dependency offline bundle verifier CLI & sample bundles |
| [`court_admissible_bundle_spec.md`](../../docs/court_admissible_bundle_spec.md) | `docs/` | Court-Admissible Report Bundle v2.0 spec & cryptographic chain |
| [`security_review_orchestrator_debate_layer.md`](../../docs/security_review_orchestrator_debate_layer.md) | `docs/` | Orchestrator planner & debate layer threat review |
| [`mcp_threat_model_and_pentest.md`](../../docs/mcp_threat_model_and_pentest.md) | `docs/` | FastMCP threat model & pentest log |
| [`data_governance.md`](../../docs/data_governance.md) | `docs/` | Retention, GDPR/Law 151/2020 handling & `DG-01`–`DG-13` checklist |
| [`finalized_forensic_storage_schema.md`](../../docs/finalized_forensic_storage_schema.md) | `docs/` | Finalized Evidence Vault schemas for Path A & Path B |
| [`adaptive_robustness_v2_report.md`](../../eval/reports/adaptive_robustness_v2_report.md) | `eval/reports/` | Adaptive evasion attacks & hardened vision/text defenses |
| [`alignment_study_b_report.md`](../../eval/reports/alignment_study_b_report.md) | `eval/reports/` | Judge & planner poisoning study (44 adversarial cases) |
| [`streaming_load_test_report.md`](../../eval/reports/streaming_load_test_report.md) | `eval/reports/` | 32-stream transport & integrity concurrency benchmark |
| [`live_inference_load_test_report.md`](../../eval/reports/live_inference_load_test_report.md) | `eval/reports/` | Full `prod` mTLS + PRNU + Video Swin-Tiny INT8 + rPPG benchmark |
