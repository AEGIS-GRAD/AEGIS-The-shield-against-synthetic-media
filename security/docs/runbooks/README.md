# AEGIS Runbooks

One runbook per failure drilled in Week 12 Task 3. Each is written for whoever is on call:
what you will see, what AEGIS already did by itself, what you do, and how you know it is fixed.
The drill that proves each claim is in `security/tests/test_failure_drills.py`. The results are
in [`../week12/task03_failure_drills_report.md`](../week12/task03_failure_drills_report.md).

| Runbook | Failure | Alert(s) that fire | Drill |
|---|---|---|---|
| [RB-01](RB-01_detector_down.md) | Detector container dies | `AegisDetectorDown`, `AegisCircuitBreakerOpen` | DR-1 |
| [RB-02](RB-02_certificate_expiry.md) | Certificate expires | `cert_expiry` exit code 1/2, P1/P2 SIEM alert | DR-2 |
| [RB-03](RB-03_clock_skew.md) | Camera or host clock skewed | `STREAM_CLOCK_SKEW` P1 alert, HUD `CLOCK_SKEW` | DR-3 |
| [RB-04](RB-04_siem_down.md) | SIEM / alert intake down | `AegisAlertDeliveryFailing`, `AegisAlertDeadLetters`, `AegisIngestionDown` | DR-4 |
| [RB-05](RB-05_vault_disk_full.md) | Evidence vault disk full | `AegisEvidenceNotSealed`, `evidence_sealed: false` in the API | DR-5 |
| [RB-06](RB-06_llm_provider_down.md) | LLM provider unreachable | `AegisPlannerFallingBack` | DR-6 |

Alert rules: `security/telemetry/alert_rules.yml` (Prometheus, http://localhost:9090/alerts).

**Rule that applies to every runbook:** an integrity failure must never become `AUTHENTIC`.
If you are unsure whether a verdict produced during an incident can be trusted, treat it as
`INTEGRITY_UNKNOWN` and re-run it after recovery.
