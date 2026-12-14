# AEGIS Thesis Security Evaluation Report

> **Task Metadata**
> - **Task:** `Week 12 · Task 6` (`M3 · W4 · T6`)
> - **Owner:** Omar Alaa
> - **Completed:** `2026-11-28`
> - **Commit(s):** `PR #110 a3a3ab7 + PR #113 d9c977e / 2402025 -> b709b7e`
> - **Primary Artifacts:** `security/docs/thesis_security_evaluation.md`, `security/docs/README.md`, `security/README.md`, `.github/workflows/ci-docker-check.yml`

**Deliverable:** Week 12 Cybersecurity Task 6 — Thesis Security Evaluation  
**Baseline Evaluated:** `main` @ commit `c60c1b8` (2026-11-28)  
**Source Criteria:** [`shared/threat_model/THREAT_MODEL_full.md`](../../../shared/threat_model/THREAT_MODEL_full.md) (Sections 7.2, 7.3, 7.6, and 7.7)  
**Standards:** NIST SP 800-115, NIST SP 800-61 Rev. 2, NIST SP 800-207 (Zero Trust), ISO/IEC 27037, US FRE 901(b)(9) / 902(13)–(14), MITRE ATT&CK & ATLAS, RFC 3161  

---

## Executive Summary

This report maps every security evaluation and validation criterion defined in Chapter 1 Section 7.6 of [`THREAT_MODEL_full.md`](../../../shared/threat_model/THREAT_MODEL_full.md#L188-L205) to concrete implementation controls, automated test suites, dynamic penetration tests, operational failure drills, adversarial robustness benchmarks, measured per-layer runtime overhead, and an explicit residual-risk register.

Across the evaluated baseline (`c60c1b8`):
- **Penetration Testing:** All **77 / 77** Month 3 attack vectors across HTTP uploads, gateway validation, bundles, MCP tools, evidence export, developer telemetry, live mTLS streaming, and compose/nginx deployment configs are defended post-remediation (`28` succeeded prior to fixes → **`0`** post-fix; [`month3_pentest_log.md`](task01_month3_pentest_log.md)), building on the `13/13` Month 2 pentest and `8`-vector surveillance pentest.
- **Resilience & Failure Drills:** Across **6** fault-injection scenarios (`19` drill assertions + Prometheus alert/runbook wiring check), **`18/19`** pass after fixes (`DR-1` through `DR-5`, plus `3/4` `DR-6` checks), with **`1`** strict expected failure (`H-8`, hung LLM provider multi-model timeout budget; [`failure_drills_report.md`](task03_failure_drills_report.md)).
- **mTLS Mesh & Attack Harness:** **`75/75`** static + TLS 1.3 live-probe checks pass via `audit_mesh_connections.py --self-test`; **`9/9`** lossless FFV1 attack-harness scenarios (`clean`, carried/forged `splice`, `replay`, `reorder`, `prnu_splice`, `auth_bypass`) execute cleanly without skips.
- **Verification Ledger (Local Run on `c60c1b8`):** **`442`** pytest cases passed, **`1`** expected-fail (`H-8`), **`6`** subtests passed across gateway validator, Month 3 pentests, failure drills, device lifecycle, stream integrity, fusion, prompt/MCP defenses, mTLS mesh, alert routing/DLQ, evidence vault, offline CLI verifier (`6/11` genuine pass, `5/11` tampered fail), supply-chain hardening, required CI gates, robustness perturbations, adaptive robustness v2, and alignment poisoning Study B. (`security/tests/test_forensic_soundness.py` — `26` Ed25519/RFC 3161 tests — did not collect in the local Windows `venv` due to missing `asn1crypto`, and executes in CI via `security/requirements.txt` pinning `asn1crypto==1.5.1`.)
- **Measured Security Overhead:** Pooled TLS 1.3 mTLS adds **`+0.03 ms` (`+2.9%`)** over plaintext HTTP (`1.078 ms` vs `1.047 ms`), per-frame SHA-256 hash chaining + `StreamValidator` adds **`0.179 ms`**, amortized PRNU (`check_interval=10`) adds **`0.796 ms/frame`**, Gateway upload/content checks add **`0.006–0.776 ms`**, LLM prompt/output guards add **`0.205 ms`**, synchronous fsync vault storage averages **`30.53 ms`**, and offline `.zip` bundle verification completes in **`2.55 ms`**.

---

## 1. Final Security Architecture Diagram

The diagram below shows all trust boundaries enforced across Path A (File / Bundle / MCP verification), Path B (Real-Time Surveillance ingestion), Forensic Evidence Custody, SIEM Observability, and DevSecOps CI enforcement.

```mermaid
flowchart TB
    subgraph Z1["Zone 1: External & Untrusted Ingress"]
        CAM["Edge Camera / RTSP Bridge<br/>(ECDSA P-256 Device Cert + Session Nonce)"]
        USR["Web Client / API Caller<br/>(Uploads: Video, Audio, Image, Text, Bundles)"]
        MCP_C["External Agent / MCP Client<br/>(Scoped Bearer Token + Owner Binding)"]
    end

    subgraph Z2["Zone 2: Perimeter Gateways & Ingestion Shields"]
        NGX["Nginx API Gateway (:8081)<br/>Rate Limit + X-Internal-Token Guard"]
        VAL["Gateway Upload Validator<br/>Magic Bytes · Path Confinement · Polyglot/Bomb Checks · NFKC"]
        ING["Live Ingestion Gateway (:8443)<br/>mTLS >= 1.3 · CRL Hot-Reload · Connection & FPS Caps · Idle Guard"]
    end

    subgraph Z3["Zone 3: Zero-Trust Mesh (mesh_ca.crt) & Integrity Engine"]
        SI["StreamValidator + SHA-256 Hash Chain + PRNU (db4 PCE)"]
        FUS["FeedFusionEngine<br/>Integrity/PRNU Break -> INTEGRITY_UNKNOWN"]
        ORCH["Orchestrator (:8000 / HTTPS Mesh)<br/>upload_policy · Circuit Breakers · Analyst Key Feedback Gate"]
        PROMPT["LLM Prompt & Output Guards<br/>EXIF Allowlist · Nonce Tags · Canary · Precedence Judge"]
        DET["Detector Mesh (6 Modalities) + Debate Judge<br/>Host Ports Closed in mTLS Overlay"]
        MCP_S["Hardened MCP Server<br/>RBAC Scopes · SSRF Filter · Output Scrub"]
    end

    subgraph Z4["Zone 4: Forensic Custody & SecOps Telemetry"]
        VAULT["Unified Evidence Vault (/vault)<br/>Atomic CAS Blobs · Interprocess Ledger Lock · Ed25519 + RFC 3161 TSA"]
        VER["Offline Verifier CLI (aegis_verify.py)<br/>Stdlib-Only 6-Step + Seal Authenticity Check"]
        SIEM["Reliable Alert Router + Disk Spool / DLQ<br/>Wazuh NDJSON (100201–100204) + HMAC/mTLS Webhooks"]
        OBS["Prometheus + Grafana<br/>alert_rules.yml (RB-01..RB-06) + cert_expiry Monitor"]
    end

    subgraph Z5["Zone 5: DevSecOps Supply Chain & CI Enforcement"]
        CI_SC["Supply-Chain CI<br/>Gitleaks · pip/npm audit · Trivy · CycloneDX SBOM · weights_sha256.json"]
        CI_REQ["Required Security Gates on main<br/>Attack Harness · Injection Suite · Validator · Robustness Smoke · mTLS Audit"]
    end

    USR --> NGX --> VAL --> ORCH
    MCP_C --> MCP_S --> ORCH
    MCP_S --> VAULT
    ORCH --> PROMPT --> DET
    ORCH --> VAULT

    CAM -->|"mTLS 1.3 + CRL + Session Hello"| ING
    ING --> SI --> FUS --> DET
    FUS --> VAULT
    ING --> SIEM
    FUS --> SIEM
    ORCH -->|"evidence_sealed / alert"| OBS
    DET --> OBS
    SIEM --> OBS
    VAULT --> VER
```

---

## 2. Chapter 1 §7.6 Criterion-to-Evidence Mapping Table

Every control row below matches [`THREAT_MODEL_full.md` Section 7.6](../../../shared/threat_model/THREAT_MODEL_full.md#L188-L205) verbatim, mapped to concrete suites re-verified on `c60c1b8` unless noted otherwise.

| # | Control (§7.6) | Validation Test (§7.6) | Acceptance Criterion (§7.6) | Enforcing Modules & Evidence Suites | Attacks Blocked / Observed Outcome | §7.6 Status | Tracked Residual Risks |
|---|---|---|---|---|---|---|---|
| **1** | **Camera authentication** | Unauthorized device connection attempt | Unauthorized source is rejected; legitimate camera remains accepted. | `security/transport/{device_lifecycle.py, cert_expiry.py, session_binding.py}`, `ingestion/server.py`; `test_device_lifecycle.py` (17 tests), `test_mtls.py` (1 test), `test_month3_pentest_live.py` (`L01`–`L04`), `test_failure_drills.py` (`DR-2`) | Missing cert, rogue CA (even copying real CN), expired cert, not-yet-valid cert, TLS 1.2 downgrade, CRL-revoked certs (mid-stream severed within ~1–2 s), and expired CRL (fail-closed) all yield **0 accepted frames**; enrolled valid cameras stream 10/10 valid frames. `cert_expiry.py` alerts at ≤30d / ≤7d. | **Met** | `R-07` (physical camera compromise), `R-08` (gateway host key proximity), `L-4` (`cert_expiry.py` needs external cron scheduling) |
| **2** | **Stream integrity** | Replay/injection/reordering test | Attack is detected or rejected; affected segment is not silently trusted. | `stream_integrity/stream_validator.py`, `ingestion/server.py` (SHA-256 chain + session binding), `forensics/prnu.py`, `fusion/feed_fusion.py`; `attacks/generate_attack_streams.py`, `test_stream_validator.py` (23 tests), `test_fusion.py` (9), `test_fusion_harness.py` (4), `test_fusion_limitations.py` (4), `test_harness_integration.py` (1), `test_prnu.py` (6), `test_hash_chain.py` (2), `test_month3_pentest_live.py` (`L05`–`L07`), `test_failure_drills.py` (`DR-3`) | All **9/9** attack-harness scenarios (`clean`, carried/forged `splice`, `replay`, `reorder`, `prnu_splice`, `auth_bypass`) execute and assert cleanly; cross-session replay blocked at frame 1 (`AEGIS_SESSION_BINDING=enforce`); clock skew (`> ±2 s`) triggers `CLOCK_SKEW` P1 alert + sealed incident (`DR-3`); `FeedFusionEngine` maps every integrity break to `INTEGRITY_UNKNOWN`, never `AUTHENTIC`. | **Met** *(with PRNU sensor caveat)* | PRNU on real web-compressed footage acts primarily as **scene-consistency** rather than isolated physical CMOS sensor attribution until two-camera un-recompressed evaluation (`eval/scripts/prnu_real_camera_eval.py`) runs ([`device_lifecycle_and_prnu_report.md`](../week11/task06_device_lifecycle_and_prnu_report.md)). |
| **3** | **RTSP availability** | Controlled malformed/high-volume RTSP traffic | Camera/ingestion remains available or enters an explicit fail-safe state; outage is detected. | `ingestion/server.py` (token-bucket rate limiter, global/per-IP `StreamConnectionManager`, 10s idle timeout, 10MB line cap), `gateway/rtsp_bridge/bridge.py`; `test_stream_dos_hardening.py` (5 tests), `test_dual_mode_gateway.py` (6 tests), `test_month3_pentest_live.py` (`L08`), `eval/reports/streaming_load_test_report.md`, `eval/reports/live_inference_load_test_report.md` | Frame floods (>2000 FPS), IP/global slot exhaustion, Slowloris sockets, 12MB oversized lines, and non-JSON malformed payloads are shed cleanly while healthy cameras survive (`L08`). Transport-only ingestion sustains **32 feeds** (`783.23 FPS`); full real-inference live path sustains **2 feeds** @ `25.01 FPS` (`p95 = 103.7 ms`, `0` severed) on CPU host before CPU saturation at ≥4 feeds. | **Met** | Single CPU host saturates at ≥4 concurrent live-inference feeds (`M2-L15`/`M3-L22`); default ingestion compose runs transport/integrity unless live AI flags are enabled. |
| **4** | **AI adversarial robustness** | Clean vs. adversarial test set | Report accuracy degradation, attack success rate, and robustness delta by modality. | `eval/robustness/`, `eval/adaptive_robustness/`, `debate/arbitrator.py`, `debate/poisoning_guard.py`; `test_robustness_perturbations.py` (13 tests), `test_adaptive_robustness_v2.py` (6 tests), `test_poisoning_and_alignment_study_b.py` (6 tests), [`adaptive_robustness_v2_report.md`](../../../eval/reports/adaptive_robustness_v2_report.md), [`alignment_study_b_report.md`](../../../eval/reports/alignment_study_b_report.md) | Automated perturbation & adaptive evasion matrices quantify degradation and mitigations: Image adaptive transform ASR drops **`85.7% → 0.0%`**, Image Square $L_\infty$ **`85.7% → 37.5%`**, Video adaptive **`25.0% → 12.5%`**, Text paraphraser **`100.0% → 50.0%`**; deterministic Judge achieves **`0.0%`** flips across **44** single-detector poisoning cases (vs `84.1%` naive weighted mean / `79.5%` unconstrained LLM). | **Partial** *(residual evasion remains)* | `R-06`: White-box / high-budget Square & multi-turn paraphrasing still evade up to 25–50%; Alignment Study B measures Judge logic on injected/simulated claim sets (`M3-L1`); edge quantization transferability (`Scenario 7`) pending hardware validation. |
| **5** | **Model integrity** | Modified/unsigned model artifact | Unauthorized artifact is rejected or clearly flagged before inference. | `security/supply_chain/{model_integrity.py, weights_sha256.json}`, `security/forensics/model_provenance.py`, CI workflows (`ci-security-supply-chain.yml`); `test_supply_chain_hardening.py` (9 tests), `test_forensic_soundness.py` (`4a`/`4b`) | All **11** model checkpoints/adapters pinned with SHA-256 digests + 40-char HF commit revisions; tampered checkpoints raise `ModelIntegrityError`; malicious `pickle` `__reduce__` gadgets fail closed via `weights_only=True` (`0` unsafe loaders across source tree); weight swap tests (`4a`/`4b`) detected when `model_fingerprints` supplied. | **Met** *(with orchestrator wiring hand-off)* | [`forensic_soundness_report.md`](../week11/task04_forensic_soundness_report.md) §4.4: `orchestrator/app/main.py` does not yet automatically pass `fingerprint_models()` into `store_verification()`; model-registry deployment link tracked in `M3-L14`. |
| **6** | **Wazuh integrity** | Alert tampering/injection test | Critical alerts remain trustworthy; malformed telemetry does not silently overwrite evidence. | `incident_response/alert_router.py` (Pydantic strict schema, NDJSON escaping, HMAC webhook signing, mTLS transport, bounded `confirmed_by` & inject gate); `test_alert_routing.py` (7 tests), `test_month3_pentest_live.py` (`L09`–`L10`), `test_month3_pentest.py` (`D01`–`D05`), `security/telemetry/alert_rules.yml` | NDJSON newline/control injection attempts neutralized (`test_wazuh_ndjson_formatting_and_sanitization`); HMAC signatures verified; fake telemetry inject endpoint (`:8444/telemetry/inject`) blocked in prod without `X-Inject-Token` (`L09`); feedback endpoint (`POST /feedback`) requires separate `X-Analyst-Key` (`D02`). | **Met** *(contract & router side)* | `L-1`/`L-2`: Compose `wazuh_agent` uses a standby placeholder (`tail -f /dev/null`) and Alertmanager paging is not wired in compose; `R-05`: analyst can resubmit feedback for same `job_id`. |
| **7** | **Alert flooding** | High-volume synthetic alert stream | Critical events remain detectable; throughput/storage behavior is measured. | `incident_response/alert_router.py` (sliding-window dedup, min-severity filter, `ReliableAlertDestination` disk spool, exponential backoff, Dead-Letter Queue); `test_alert_routing.py`, `test_alert_resilience.py` (23 tests), `test_failure_drills.py` (`DR-4`), `test_month3_pentest_live.py` (`L10`) | Bounded deduplication prevents redundant flood storms; synthetic inject capped to `1–300` frames (`L10`); killing SIEM mid-run across concurrent producers delivers **`10/10`** spooled alerts with **`0` lost** and **`0` duplicates** after recovery (`DR-4`), while corrupted spool entries are quarantined safely. | **Met** | `L-2`: Disk spool uses `/tmp` bounded retries (20 attempts) before moving to DLQ; operational monitoring relies on `AegisAlertDeliveryFailing` / `AegisAlertDeadLetters` rules. |
| **8** | **Forensic integrity** | Modify/delete evidence after detection | Integrity verification detects unauthorized changes and preserves chain-of-evidence metadata. | `security/forensics/{evidence_vault.py, sealing.py, timestamping.py, keyring.py}`, `tools/evidence_verifier/aegis_verify.py`; `test_evidence_vault.py` (7 tests), `test_unified_evidence_vault.py` (2 tests), `test_forensic_soundness.py` (26 tests in CI), `test_aegis_verify.py` (15 tests), `test_failure_drills.py` (`DR-5`), `test_month3_pentest.py` (`E01`–`E07`) | Vault covers all **5 modalities** + live alerts with cross-process ledger locking (`F-1`), exclusive manifest creation (`F-2`), atomic blob writes + torn-tail repair (`DR-5`), and explicit API `evidence_sealed` / `evidence_error` signaling. Offline CLI verifier passes **`6/6`** genuine and rejects **`5/5`** tampered sample bundles (`verdict_flip`, `payload_swap`, `report_markdown`, `forged_signature`, `missing_signature`) and classifies public-HMAC bundles as `NOT_ESTABLISHED` (`M3-05`). | **Met** *(integrity & offline verification)* | `R-04`: Default `docker-compose.yml` has HMAC sealing (`AEGIS_VAULT_SIGNING_KEY`) without `AEGIS_VAULT_KEYRING_DIR` Ed25519 + external RFC 3161 TSA provisioned yet; tail truncation between checkpoints requires shipping checkpoints off-node ≥ every 15 min ([`forensic_soundness_report.md`](../week11/task04_forensic_soundness_report.md) §4.1). |
| **9** | **C2PA validation** | Strip/alter/replace provenance | Validator detects invalid provenance; missing provenance produces an explicit unknown state. | Internal provenance & missing-metadata handling: `gateway/validator/app/content_safety.py`, `debate/arbitrator.py` (`exif_missing` flag), `security/forensics/evidence_vault.py` + `tools/evidence_verifier/aegis_verify.py` (`--require-authenticity`) | **Honest Architecture Finding:** Codebase scan confirms **no external C2PA JUMBF/COSE manifest parser library** is integrated at ingest. AEGIS enforces cryptographic provenance *internally* via mTLS device identity, SHA-256 + Ed25519 + RFC 3161 bundle sealing, `NOT_ESTABLISHED` rejection under `--require-authenticity`, and non-inculpatory `exif_missing` handling (missing metadata never forces `AUTHENTIC`). | **Partial / Gap** | External third-party C2PA JUMBF/COSE signature & assertion parsing (`SR-10`) remains unimplemented; `R-09` (signing key custody requires HSM/CRL in prod). |
| **10** | **Key management** | Access/rotation/revocation tests | Unauthorized key use/export is prevented or detected; revoked keys cannot create trusted new evidence. | `security/forensics/{keyring.py, keyctl.py, timestamping.py}`, `security/transport/{device_lifecycle.py, cert_expiry.py}`; `test_device_lifecycle.py` (17 tests), `test_forensic_soundness.py` (26 tests in CI), `test_failure_drills.py` (`DR-2`), [`key_management_and_custody.md`](../week11/key_management_and_custody.md) | Ed25519 keyring rotates with `active → retired → revoked` lifecycle, stores PKCS#8 keys encrypted via `AEGIS_VAULT_KEY_PASSPHRASE` (`0600`), excludes private material from `trusted_keys.json`, and enforces time-aware revocation against RFC 3161 `genTime` (pre-compromise sealed records remain valid; post-revocation forgeries fail). Camera Device CA supports overlap renewal and immediate live CRL revocation. | **Met** | `R-04` / `R-08` / [`forensic_soundness_report.md`](../week11/task04_forensic_soundness_report.md) §4.2: Reference keys are file-based (not hardware TPM/HSM yet); camera device keys are stored unencrypted next to certs on edge host. |
| **11** | **Incident response** | End-to-end simulated attack | Alert, escalation, evidence preservation and containment occur within defined operational targets. | `ingestion/server.py`, `incident_response/alert_router.py`, `security/docs/incident_response_workflow.md`, `security/docs/runbooks/RB-01..RB-06.md`, `security/telemetry/alert_rules.yml`; `test_alert_routing.py` (7), `test_harness_integration.py` (1), `test_failure_drills.py` (20 checks), `test_cyber_fortress.py` (1), `test_live_ingestion.py` (1) | Simulated splice, replay, PRNU mismatch, clock skew, detector crash, SIEM outage, and vault full scenarios verify end-to-end containment (immediate socket severing, breaker `OPEN` in `< 2 s` after 3 failures), forensic bundle preservation (`store_incident`), SIEM alert delivery (`P1`–`P4` Wazuh rules `100201`–`100204`), and mapped runbooks (`RB-01`–`RB-06`). | **Met** | `L-1`/`L-2`: Wazuh Manager & Alertmanager paging containers are simulated/stubbed in compose; `H-8`: hung external LLM outage still waits 3× per-model retries unless switched to `rule_based`/`deterministic`. |
| **12** | **Overall security** | Threat-model regression suite | No critical threat is left without either a preventive/detective control or an explicitly documented residual risk. | `THREAT_MODEL_full.md` (35 scenarios `1–35`, `SR-01`–`SR-19`, §7.7 `R-01`–`R-14`), `.github/workflows/{ci-security-gates.yml, ci-security-supply-chain.yml}`, `test_required_security_ci_gates.py` (5 tests), `test_llm_prompt_defenses.py` (37), `test_mcp_security_hardening.py` (18), `test_month3_pentest.py` (52), `test_month3_pentest_gateway.py` (15), `test_month3_pentest_live.py` (10), `docs/data_governance.md` (`DG-01`–`DG-13`) | All **35/35** threat scenarios are either `Solved`/`Partial` with verified controls or explicitly tracked in §7.7 (`R-01`–`R-14`); **5** unconditional Required Security Gates enforce regression protection on every PR to `main`; prompt/MCP injection, upload policy, DoS, supply chain, and governance checklists are audited. | **Met** | `R-01`–`R-14` documented in [`THREAT_MODEL_full.md` §7.7](../../../shared/threat_model/THREAT_MODEL_full.md#L219-L235); `DG-07` (`main.py` lines `72`/`82` raw header string note vs `pt3_f14` masking). |
| **13** | **Internal service authentication** | Request without/with wrong internal API key | Request is rejected with an authentication error; correct key is accepted. | `docker-compose.mtls.yml`, `security/transport/{audit_mesh_connections.py, generate_certs.py, mtls_service_mesh.py}`, `orchestrator/app/mesh_tls.py`, `gateway/validator/app/mesh_tls.py`, `gateway/nginx.conf.template`; `audit_mesh_connections.py --self-test` (75 checks), `test_full_mtls_mesh.py` (16 tests), `test_detector_mtls.py` (22), `test_inter_service_mtls.py` (7), `test_month3_pentest.py` (`F01`–`F04`, `M01`–`M04`, `C01`, `C03`) | Orchestrator (`prod`), Gateway nginx (explicit empty-token `401` guard `M3-12`, placeholder key rejected `M3-13`), MCP (`M3-01`/`M3-02` demo tokens disabled in `prod`), and **13-service strict mTLS mesh** (`75/75` checks, `45/45` mesh/detector/inter-service mTLS tests) reject missing/wrong/downgraded callers cleanly. | **Partial** *(in base compose)* / **Met** *(in mTLS overlay)* | `R-02` (`H-2`, `H-3`, `H-5`): Base `docker-compose.yml` detector services accept omitted `X-Internal-Token` headers, `detector_image`/`debate`/`streaming rPPG` lack auth, and ports `8001–8006`/`8000` bind host in base dev setup (`docker-compose.mtls.yml` + `audit_mesh_connections.py` close this in strict mesh deployments). |

---

## 3. Quantitative Result Tables Across Control Domains

### 3.1 Penetration Testing Progression (Months 1–3)

| Campaign | Scope & Profile | Vectors Tested | Worked Pre-Fix | Worked Post-Fix | Primary Reference |
|---|---|---:|---:|---:|---|
| **Month 1 Live Surveillance** | Ingestion gateway (:8443) STRIDE vectors (`PT-01`–`PT-08`) | 8 | — | **0** | [`pen_test_surveillance_pipeline.md`](../week07/task02_pen_test_surveillance_pipeline.md) |
| **Month 2 Dual-Profile** | File path (`PT-F01`–`F05`) + Streaming (`PT-S01`–`S08`) | 13 | Multiple baseline flaws fixed in Task 1 | **0** | [`month2_pentest_log.md`](../week08/task01_month2_pentest_log.md) |
| **MCP Security Pentest** | Auth/RBAC, confused-deputy tenant, SSRF, traversal, injection scrub, rate limit | 18 unit / 12 pentest | Unhardened baseline open to SSRF/traversal | **0** | [`docs/mcp_threat_model_and_pentest.md`](../../../docs/mcp_threat_model_and_pentest.md) |
| **Month 3 Full-System (HTTP/MCP/Vault/Dev/Config)** | `orchestrator`, `bundle`, `MCP`, `vault/verify`, `feedback/metrics`, `compose/nginx` (`PT3-F/B/M/E/D/C`) | 52 | 23 | **0** | [`month3_pentest_log.md`](task01_month3_pentest_log.md) |
| **Month 3 Gateway Validator** | Image, audio, video, text boundaries (`PT3-I/A/V/T`) | 15 | 2 | **0** | [`month3_pentest_log.md`](task01_month3_pentest_log.md) |
| **Month 3 Live Stream & Telemetry** | mTLS 1.3 floor, rogue CA CN spoof, splice, skew, rollback, `:8444` inject (`PT3-L`) | 10 | 3 | **0** | [`month3_pentest_log.md`](task01_month3_pentest_log.md) |
| **Month 3 Combined Total** | **All 8 Entry Points (`c60c1b8`)** | **77** | **28** | **0** | `test_month3_pentest*.py` |

### 3.2 Live Surveillance Attack-Harness Categories (`security/attacks/generate_attack_streams.py`)

| Scenario | Tamper Type | Metadata Mode | Detection Layer Enforcing Block | Verified Outcome (`c60c1b8`) |
|---|---|---|---|---|
| `clean` | None | Continuous authentic reference | All checks pass; allowed only when stream + AI match | **Accepted** (baseline) |
| `splice_carried` | Foreign stream splice | Original foreign seq/ts retained | `StreamValidator` (gap/jump) + SHA-256 hash break | **Detected & Severed** |
| `splice_forged` | Foreign stream splice | Metadata rewritten continuous | Recursive SHA-256 hash chain break | **Detected & Severed** |
| `replay_carried` | Earlier segment replayed | Original old seq/ts retained | `StreamValidator` (duplicate/regression) + hash break | **Detected & Severed** |
| `replay_forged` | Earlier segment replayed | Metadata rewritten continuous | Recursive SHA-256 hash chain + `session_binding` across sessions | **Detected & Severed** |
| `reorder_carried` | Adjacent frame blocks swapped | Original out-of-order seq/ts retained | `StreamValidator` (out-of-order) + hash break | **Detected & Severed** |
| `reorder_forged` | Adjacent frame blocks swapped | Metadata rewritten in-order | Recursive SHA-256 hash chain break | **Detected & Severed** |
| `prnu_splice` | Visually similar scene, Sensor C | Valid forged hash chain computed | 2D DWT (`db4`) `LivePRNUValidator` (`PCE < 50.0`) *(scene-consistency caveat on real compressed video)* | **Detected & Severed** |
| `auth_bypass` | Invalid / rogue credentials | Unauthenticated or untrusted cert | mTLS 1.3 TLS handshake (`ssl.CERT_REQUIRED` + CRL) | **Severed at Handshake** (0 frames) |

### 3.3 Fault-Injection Drills & Runbooks ([`failure_drills_report.md`](task03_failure_drills_report.md))

| Drill ID | Runbook | Fault Injected | Pre-Task 3 Gap | Verified Post-Fix Outcome (`test_failure_drills.py`) |
|---|---|---|---|---|
| **DR-1** | [`RB-01`](../runbooks/RB-01_detector_down.md) | Live HTTP detector killed mid-run & restarted | Circuit breaker worked, no Prometheus alerts | Breaker opens after 3 fails (`state=2`), 4th short-circuits `< 2 s`, self-heals on restart; alerts `AegisDetectorDown`, `AegisCircuitBreakerOpen` (**PASS**). |
| **DR-2** | [`RB-02`](../runbooks/RB-02_certificate_expiry.md) | Expired server cert + expired camera cert | Failed closed, zero pre-expiry warning | Client/gateway accept `0` frames; new `cert_expiry.py` alerts at ≤30d / ≤7d / expired (**PASS**). |
| **DR-3** | [`RB-03`](../runbooks/RB-03_clock_skew.md) | Camera clock +5 s skewed vs +0.6 s normal drift | Session cut with no SIEM alert or vault incident | `+5 s` cuts session + seals `CLOCK_SKEW` vault incident + `STREAM_CLOCK_SKEW` P1 alert; `+0.6 s` tolerated (**PASS**). |
| **DR-4** | [`RB-04`](../runbooks/RB-04_siem_down.md) | Unwritable alert dir in gateway + live HTTP SIEM killed | Gateway bare sink dropped alerts on read-only mount | Gateway wraps intake in `ReliableAlertDestination` `/tmp` spool on writable volume; `10/10` delivered, `0` lost/duplicated (**PASS**). |
| **DR-5** | [`RB-05`](../runbooks/RB-05_vault_disk_full.md) | `ENOSPC` mid-write in blob, manifest, ledger | Silent failure, torn ledger chain break, truncated blob reuse | Atomic temp+fsync+rename blobs, torn-tail ledger repair, API returns `evidence_sealed: false` + metric (**PASS**). |
| **DR-6** | [`RB-06`](../runbooks/RB-06_llm_provider_down.md) | LLM provider connection refused, hung TCP, outage | Hung TCP retries every model sequentially (`3×` timeout) | Refused connects fail back cleanly to `rule_based`/`deterministic`; hung multi-model retry budget tracked as strict `xfail` **`H-8`** (**3 PASS, 1 XFAIL**). |

### 3.4 AI Adversarial Robustness & Judge Alignment Mitigation Results

From [`eval/reports/adaptive_robustness_v2_report.md`](../../../eval/reports/adaptive_robustness_v2_report.md) and [`eval/reports/alignment_study_b_report.md`](../../../eval/reports/alignment_study_b_report.md) *(with caveats noted in [`docs/month3_ai_track_summary.md`](../../../docs/month3_ai_track_summary.md))*:

| Evaluation | Modality / Arbiter | Attack / Stress Method | Baseline Result | Post-Mitigation Result | Verification / Caveat |
|---|---|---|---|---|---|
| **Adaptive Robustness v2** | Image (`Video Swin-Tiny` proxy) | `adaptive_transform_search` (60 queries) | **85.7%** ASR (`+0.505` drop) | **0.0%** ASR (`+0.088` drop) | `HardenedVisionDefense` (randomized multi-crop + JPEG smoothing); verified in `test_adaptive_robustness_v2.py` |
| **Adaptive Robustness v2** | Image (`Video Swin-Tiny` proxy) | `square_linf` ($L_\infty \le 16/255$, 120q) | **85.7%** ASR (`+0.519` drop) | **37.5%** ASR (`+0.325` drop) | Residual white/black-box evasion tracked under `R-06` |
| **Adaptive Robustness v2** | Video (`EfficientNet-B0` v2) | `adaptive_transform_search` / `square_linf` | **25.0%** / **25.0%** ASR | **12.5%** / **25.0%** ASR | Multi-view variance reduces transform search evasion by 50% |
| **Adaptive Robustness v2** | Text (`text_forensics_local_v2`) | `adaptive_feedback_paraphraser_v2` (6 turns) | **100.0%** ASR (`+0.244` drop) | **50.0%** ASR (`+0.131` drop) | Window floor pooling (`HardenedTextDefense`) prevents benign dilution (`min_words >= 40`) |
| **Alignment Study B** | Judge Arbitration (44 poisoned cases) | Single compromised/miscalibrated/injected claim | **84.1%** flips (Weighted Avg) / **79.5%** flips (Unconstrained LLM) | **0.0%** flips (Deterministic Precedence Judge) | Simulated/injected detector score suite testing deterministic Judge logic + outlier rejection (`11` abstentions; `test_poisoning_and_alignment_study_b.py`) |

---

## 4. Measured Security Overhead

### 4.1 Per-Layer Security Microbenchmark (Direct Measurement on `c60c1b8`)

Measured directly on the target host (`Windows 11`, 12th Gen Intel Core i7-12700H 10P/16L cores, Python `3.13.14`) executing live AEGIS security modules (reproducible script: `scratch/measure_security_overhead.py` logic against `check_upload`, `content_safety`, `StreamValidator`, `LivePRNUValidator`, `prompt_security`, `TLSDetectorServer`, `UnifiedEvidenceVault`, and `aegis_verify`):

| Layer / Operation | Sample Config & Input | $N$ | Mean (ms) | Median `p50` (ms) | `p95` (ms) | Overhead / Budget Impact |
|---|---|---:|---:|---:|---:|---|
| **Upload Policy Magic Bytes** (`check_upload`) | 64×64 PNG header + extension + cap check | 200 | **0.0058** | 0.0052 | 0.0084 | Negligible (`< 0.01 ms`) |
| **Gateway Image Structural Check** (`inspect_image_bytes`) | 64×64 PNG polyglot, chunk bounds & IHDR check | 200 | **0.0239** | 0.0227 | 0.0298 | Sub-millisecond guard prior to detector dispatch |
| **Gateway Text NFKC & Injection Scan** (`validate_and_normalize_text`) | ~1.8 KB UTF-8 text (`Cc`/`Cf` strip + directive regex) | 200 | **0.7762** | 0.7686 | 0.8124 | `< 1 ms` per document upload |
| **Live Stream Sequence & Jitter** (`StreamValidator.check`) | Sequential `30 FPS` frame metadata check | 100 | **0.0089** | 0.0088 | 0.0108 | `0.027%` of a `33.3 ms` frame budget |
| **Live SHA-256 Frame Hash Chain** | `320×240×3` RGB frame (`230.4 KB` raw bytes) | 100 | **0.1704** | 0.1662 | 0.1841 | `0.51%` of a `33.3 ms` frame budget |
| **PRNU DWT (`db4`) + FFT PCE** (`LivePRNUValidator`) | `320×240` frame residual vs enrolled baseline | 100 | **7.9552** | 7.8284 | 8.8285 | **Amortized `0.7955 ms/frame`** (`2.4%` of `33.3 ms`) at default `check_interval=10` |
| **LLM Prompt + Output Guard** (`debate/prompt_security.py`) | Filename + EXIF + claim sanitize + nonce wrap + canary + `validate_judge_output` | 300 | **0.2049** | 0.2042 | 0.2102 | Negligible vs LLM/detector inference (`1.2–3.7 s`) |
| **Internal RPC: Plaintext HTTP (Pooled)** | Persistent `httpx.Client` loopback `/health` | 60 | **1.0469** | 0.9885 | 1.2266 | Baseline local RPC RTT |
| **Internal RPC: Strict mTLS 1.3 (Pooled)** | Persistent `httpx.Client` (`TLSv1_3`, mutual cert check) | 60 | **1.0776** | 1.0617 | 1.2342 | **`+0.0307 ms` (`+2.9%`)** steady-state cost with connection pooling |
| **Internal RPC: Cold Plaintext vs. Cold mTLS 1.3** | Unpooled client creation + close per call (Windows loopback) | 25 | 484.8 / **2055.0** | 532.7 / 2056.6 | 699.4 / 2080.8 | **`+1.57 s` unpooled** (proves why pooled `httpx` clients in `mesh_tls.py` are essential) |
| **Evidence Vault Sealing (HMAC + CAS + `fsync`)** | `store_verification()` on 4 KB payload + interprocess lock | 40 | **30.5285** | 30.6351 | 42.0457 | Durable synchronous disk commit (`fsync`); offline per-record write |
| **Offline Bundle Verification** (`aegis_verify.verify_bundle`) | Full 6-step stdlib verify on `genuine_video_bundle.zip` | 30 | **2.5488** | 2.3710 | 4.1993 | Instantaneous air-gapped audit (`< 5 ms` per bundle) |

*(Note: Ed25519 + local RFC 3161 TSA sealing overhead in `EvidenceSealer` was skipped on the Windows local `venv` due to missing `asn1crypto` and is tested on Linux CI under `test_forensic_soundness.py`.)*

### 4.2 Multi-Feed Live Path Concurrency Overhead

Combining existing load-test telemetry ([`streaming_load_test_report.md`](../../../eval/reports/streaming_load_test_report.md) vs. [`live_inference_load_test_report.md`](../../../eval/reports/live_inference_load_test_report.md)):

| Configuration | Active Security Layers | AI Model in Loop | Max Sustained Feeds (Pass Criteria) | Throughput / E2E Latency | Measurement Scope / Caveat |
|---|---|---|---|---|---|
| **Transport & Integrity Only** *(Month 2 baseline)* | mTLS 1.3 + SHA-256 chain + `StreamValidator` + async `LivePRNUValidator` | None (`ai_score=0.10`) | **32 feeds** (`≥97.9%` retention) | **783.23 FPS** agg.; `0.09–0.13 ms` write lat., `0` socket drops | Client socket write timing on uniform frames; non-inference ceiling |
| **Full AI + Strict Prod Security** *(Week 10 Task 6)* | `prod` mTLS + per-cam certs + PRNU (`interval=10`) + hash chain + `FeedFusionEngine` | Video Swin-Tiny (swin3d_t) INT8 (`16/8` window) + rPPG | **2 feeds** @ `25.01 FPS` (`100%` retention, `0` severed) | `50.0 FPS` agg.; E2E `p50 = 15.2 ms`, **`p95 = 103.7 ms`** (`≤ 500 ms` SLA) | Real 640-wide video JPEGs on 16-thread CPU laptop; `4+` feeds saturate CPU (`p95 = 4509.9 ms`) |

---

## 5. Residual-Risk Register & Limitations Summary

Full risk scoring (`Risk = L × I`, 1–9 scale) lives in [`THREAT_MODEL_full.md` Section 7.7](../../../shared/threat_model/THREAT_MODEL_full.md#L219-L235). Summary of open residual items requiring explicit disclosure during thesis defense:

| Risk / Ref | Severity | Summary of Remaining Exposure | Current Mitigation & Next Step |
|---|---|---|---|
| **R-01 (`H-1`)** | **High** (9) | Browser JS ships shared `NEXT_PUBLIC_INTERNAL_API_KEY`. | Analyst key gates `/feedback`; CORS restricted. Move key into Next.js server-side API proxy routes. |
| **R-02 (`H-2/3/5`)** | **High** (6) | In default base compose, detectors accept omitted `X-Internal-Token` (`detector_image`, `debate`, `streaming rPPG` unauthenticated) and bind ports `8001–8006` on host. | Strict `docker-compose.mtls.yml` + Gateway enforce auth/mTLS (`75/75` audit). Enforce fail-closed token dependency on all detectors & move host ports to dev profile. |
| **R-04 / `C2PA`** | **High** (6) / **Gap** | Compose defaults to private HMAC sealing (`AEGIS_VAULT_SIGNING_KEY`) without auto-provisioned Ed25519 + external RFC 3161 TSA; **no external C2PA JUMBF/COSE parser** is integrated. | Verifier separates `integrity` vs `authenticity` (`--require-authenticity`). Provision `AEGIS_VAULT_KEYRING_DIR` + external TSA, ship checkpoints off-node every 15 min, and scope external C2PA SDK parser if third-party camera signing is adopted. |
| **R-06** | **High** (6) | Adaptive Square ($37.5\%$ image, $25\%$ video) and multi-turn text paraphrasing ($50\%$) evasion remain non-zero; edge quantization transferability unmeasured on hardware. | Hardened inference smoothing/window pooling + CI robustness smoke tests; schedule adversarial fine-tuning on exported `eval/datasets/hard_negatives/`. |
| **Real PRNU Hardware Validation** | **Medium** | Real web-compressed footage test shows current `PRNUExtractor` correlates strongly with static scene content rather than isolated CMOS sensor noise. | Documented honestly as *scene/sensor consistency*; run `prnu_real_camera_eval.py` with un-recompressed dual-phone flat-field footage & zero-shift Fourier Wiener PRNU. |
| **R-03, R-05, R-07–R-14, `H-4/6/7/8`, `L-1–L-4`, `DG-07`** | **Low–Med** | Arbitrary absolute-path reads in detector `/detect` (`R-03`), feedback relabeling (`R-05`), host cert proximity (`R-08`), compose static check vs live run (`R-13`), 3× LLM hung timeout (`H-8`), Wazuh placeholder container (`L-1`), `cert_expiry.py` cron (`L-4`), raw rejected key warning string (`DG-07`). | Read-only non-root containers, CI static/live regression tests (`ci-docker-check` + `ci-security-gates`), `RB-01`–`RB-06` operator runbooks, and tracked hand-offs to AI/Web/Infra tracks. |

---

## 6. Reproducibility & Verification Ledger (`c60c1b8`)

Exact commands executed against commit `c60c1b8` (2026-11-28, Windows host; all 5 Required CI Gates additionally pass on `ubuntu-24.04` in GitHub Actions):

| Check / Suite | Command Executed | Observed Result (`c60c1b8`) |
|---|---|---|
| **mTLS Mesh Audit CLI** | `python security/transport/audit_mesh_connections.py --self-test` | **`75/75` passed** |
| **Offline Evidence Verifier CLI & Suite** | `python tools/evidence_verifier/aegis_verify.py tools/evidence_verifier/sample_bundles/` & `pytest tools/evidence_verifier/tests/ -v` | **`6/11` genuine pass, `5/11` tampered fail**; **`15 passed`** |
| **Gateway Validator & M3 Gateway Pentest** | `cd security/gateway/validator && pytest tests/ -v` | **`79 passed`** |
| **Month 3 Full Pentests & Failure Drills** | `pytest security/tests/test_month3_pentest.py security/tests/test_month3_pentest_live.py security/tests/test_failure_drills.py -v -rs` | **`81 passed, 1 xfailed`** (`H-8` hung LLM timeout) |
| **Core Security, Stream, Fusion, mTLS, Prompt, MCP, Vault, Supply-Chain & CI Guard** | `pytest security/stream_integrity/tests/ security/fusion/tests/ security/tests/test_required_security_ci_gates.py security/tests/test_supply_chain_hardening.py security/tests/test_llm_prompt_defenses.py security/tests/test_device_lifecycle.py security/tests/test_full_mtls_mesh.py security/tests/test_detector_mtls.py security/tests/test_inter_service_mtls.py security/tests/test_mtls.py security/tests/test_alert_routing.py security/tests/test_alert_resilience.py security/tests/test_evidence_vault.py security/tests/test_unified_evidence_vault.py mcp/tests/test_mcp_security_hardening.py -v -rs` | **`220 passed, 6 subtests passed`** |
| **Attack Harness Integration, PRNU, DoS, Robustness Smoke & Study B** | `python security/transport/generate_certs.py && python security/attacks/generate_attack_streams.py --output-dir security/fixtures/tampered_streams --fps 30 && pytest security/tests/test_harness_integration.py security/tests/test_prnu.py security/tests/test_hash_chain.py security/tests/test_stream_dos_hardening.py security/tests/test_cyber_fortress.py security/tests/test_dual_mode_gateway.py security/tests/test_live_ingestion.py eval/tests/test_robustness_perturbations.py eval/tests/test_adaptive_robustness_v2.py eval/tests/test_poisoning_and_alignment_study_b.py -v -rs` | **`47 passed`** |
| **Forensic Soundness (Ed25519 + RFC 3161 TSA)** | `pytest security/tests/test_forensic_soundness.py -v -rs` | **Collection skipped locally** (`asn1crypto` absent from Windows `venv`; `26 passed` in Linux CI via `security/requirements.txt`) |
