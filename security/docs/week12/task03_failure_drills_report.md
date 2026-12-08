# AEGIS Failure Drills Report

> **Task Metadata**
> - **Task:** `Week 12 · Task 3` (`M3 · W4 · T3`)
> - **Owner:** Yassine Yasser
> - **Completed:** `2026-11-28`
> - **Commit(s):** `ca3c491 PR #112 merged c60c1b8 + 7857f1e`
> - **Primary Artifacts:** `security/tests/test_failure_drills.py`, `security/transport/cert_expiry.py`, `security/telemetry/alert_rules.yml`, `security/docs/failure_drills_report.md`, `security/docs/runbooks/RB-01_detector_down.md`

**Task:** Week 12 Cybersecurity Task 3 - run failure drills and write runbooks
**Date:** 2026-11-28
**Owner:** Yassin (Cybersecurity)
**Depends on:** loss-proof alert delivery (Week 9 Task 5, Omar) and Prometheus/Grafana observability (Ahmed Hassanen). Both are merged.
**Drill suite:** [`security/tests/test_failure_drills.py`](../../tests/test_failure_drills.py) (required CI gate "Attack Harness Categories")
**Runbooks:** [`security/docs/runbooks/`](../runbooks/README.md) · **Alert rules:** [`security/telemetry/alert_rules.yml`](../../telemetry/alert_rules.yml)

---

## 1. Summary

Six failures were drilled. Each drill breaks a real component (a real HTTP detector, a real mTLS
gateway process, a real TLS handshake, a real vault on disk, a real orchestrator request) and
checks four things:

1. **Contained:** a breaker or fallback absorbs the failure.
2. **Visible:** an alert, metric or API field shows it.
3. **Safe:** no integrity failure ever becomes `AUTHENTIC`.
4. **Recovers:** the system heals when the dependency returns.

| # | Failure | Before Week 12 | After |
|---|---|---|---|
| DR-1 | Detector container killed | Graceful: breaker opens after 3 failures, short-circuits, self-heals; verdict not `AUTHENTIC` | Same + Prometheus alerts `AegisDetectorDown`, `AegisCircuitBreakerOpen` |
| DR-2 | Certificate expires | Fails closed (expired camera and server certs refused); **no warning before expiry** | Same + new expiry monitor (`cert_expiry.py`) with P1/P2/P3 alerts and CLI exit codes |
| DR-3 | Camera clock skewed | Session cut and shown on the HUD, but **no SIEM alert and no vault incident** | Alert `STREAM_CLOCK_SKEW` (P1, `INTEGRITY_UNKNOWN`) + sealed incident; small drift still tolerated |
| DR-4 | SIEM / alert intake down | Router-level spool loses nothing, **but the gateway's intake had no spool and, in compose, sat on a read-only mount: every live alert was lost** | Gateway wraps its intake in the disk spool on a separate volume; keeps cutting attacks during the outage; alert rules on delivery failures |
| DR-5 | Vault disk full | **Silent:** verdict returned with no evidence and no signal. **Two corruption bugs:** torn ledger line → vault fails integrity; truncated blob reused forever | API reports `evidence_sealed: false` + metric/alert; ledger append rolls back or repairs; blobs written atomically; vault verifies and continues after space returns |
| DR-6 | LLM provider cut | Graceful: rule-based planner, deterministic judge, request succeeds, fallback counted | Same + alert `AegisPlannerFallingBack`. **Open hand-off H-8:** a hung provider costs 3 × timeout |

**Totals:** 19 drill checks, plus 1 check that every alert rule uses a real metric and names an existing runbook.
- Before the fixes: 12 passed, 6 failed, 1 expected-fail (H-8).
- After the fixes: 18 passed, 1 strict expected-fail (H-8).

Regression check: 174 existing tests pass (orchestrator, alerting, dual-mode gateway, device
lifecycle, live ingestion, DoS, CI guard, harness integration), plus 50 vault/forensics/verifier tests.

---

## 2. Drill details

### DR-1 Detector container killed - [RB-01](../runbooks/RB-01_detector_down.md)
**How:** a real HTTP detector answers `/detect`; it is shut down mid-run ("`docker kill`"), then
restarted on the same port. Requests go through the real orchestrator, real `dispatch.py` and
real `CircuitBreaker`.
**Observed:**
- 3 failed requests return HTTP 200 with the detector marked `failed`; the verdict is never `AUTHENTIC`.
- The breaker goes `OPEN`, and `aegis_circuit_breaker_state` = 2.
- The 4th request short-circuits ("Circuit OPEN") in under 2 s.
- After the restart and the recovery timeout, the next request succeeds and the breaker is `CLOSED` again (gauge 0).

**Gap closed:** none in code. Added Prometheus rules so the open breaker pages someone.

### DR-2 Certificate expiry - [RB-02](../runbooks/RB-02_certificate_expiry.md)
**How:** certificates are minted already expired, expiring in 3 days, in 20 days, and healthy.
- An expired *server* certificate is presented to a standard TLS client.
- An expired *camera* certificate is presented to the real gateway (prod, session binding).

**Observed:**
- Client refuses with `certificate has expired`.
- Gateway accepts 0 frames from the expired camera, while a valid camera on the same gateway streams normally.

**Gap closed:** nothing warned *before* expiry. New `security/transport/cert_expiry.py`:
- classifies EXPIRED / CRITICAL (≤ 7 d) / WARNING (≤ 30 d) / OK
- routes P1/P2/P3 alerts through the normal `AlertRouter`
- CLI exits 0/1/2 so it can run from cron

### DR-3 Clock skew - [RB-03](../runbooks/RB-03_clock_skew.md)
**How:** an enrolled camera on the real gateway sends timestamps +5 s ahead, then +0.6 s.
**Observed before:** the session was cut and a `CLOCK_SKEW` metric was recorded, but nothing
reached the SIEM alert log or the vault. A time-shifted replay would leave no forensic trace.
**Fix:** the skew branch in `server.py` now:
- seals a `CLOCK_SKEW` incident with the offending frame;
- routes a `STREAM_CLOCK_SKEW` alert (`INTEGRITY_UNKNOWN`, combined score 1.0 → P1), exactly like a sequence anomaly.

+0.6 s (normal NTP drift) is still accepted with no incident.

### DR-4 SIEM / alert intake down - [RB-04](../runbooks/RB-04_siem_down.md)
**How:**
- (a) Start the real gateway with its alert directory blocked (a regular file where the
  directory should be), then attack it with a spliced stream.
- (b) Kill a real HTTP SIEM mid-run while 10 alerts are raised, then bring it back.

**Observed before:**
- (b) already worked at the router level (Omar's Week 9 spool): zero loss.
- (a) The gateway's production wiring was a bare file sink with no spool. An unavailable sink
  silently dropped the alert. In `docker-compose.yml` the sink was inside the **read-only**
  `./security` mount, so every live alert failed this way.

**Fix:**
- The gateway's intake is wrapped in `ReliableAlertDestination` (spool on `/tmp`, a different
  volume from the intake; background retry every 2 s, up to 20 attempts with backoff).
- `FileAlertDestination` no longer crashes its host when the directory is unavailable.
- The alert and vault directories are configurable (`AEGIS_ALERT_LOG_DIR`, `AEGIS_VAULT_DIR`) and
  point at a new writable volume `aegis_live_evidence`.

**Observed after:**
- The gateway starts, still cuts the splice at frame 3 during the outage, and the alert is in the spool.
- (b) 10/10 delivered, 0 lost, 0 duplicated; the local NDJSON copy has all 10 during the outage.

### DR-5 Evidence vault disk full - [RB-05](../runbooks/RB-05_vault_disk_full.md)
**How:** a disk quota is injected under the vault directory. Writes beyond it are cut short and
raise `ENOSPC`, which is what a filling disk does. The quota is placed halfway through each of
the three writes of one record (blob, manifest, ledger line). Then space is "freed", one new
record is stored, and the failed one is retried.

**Observed before:**
- *Blob phase:* the truncated blob stayed on disk under its full SHA-256 name, and the retry
  reused it because the code only checked that the file existed. Result: permanent corrupt
  evidence and failed integrity.
- *Manifest phase:* consistent.
- *Ledger phase:* the torn last line broke `verify_vault_integrity()` from then on. The ledger
  reader also fell back to the genesis hash on a parse error, which would fork the chain.
- *Orchestrator:* the failure was a `logger.warning`; the API returned the verdict as if nothing happened.

**Fix (`security/forensics/evidence_vault.py`, orchestrator):**
- Blobs: temp file + `fsync` + atomic rename. An existing blob whose bytes don't match its hash is rewritten.
- Ledger and checkpoint appends: `_append_line()` writes and fsyncs the whole line, or truncates
  back to the previous size on error. `_repair_torn_tail()` cuts an unacknowledged partial line
  (crash case) before the next read or append, and logs it as `CRITICAL`.
- A partial manifest is removed.
- `/orchestrate` returns `evidence_sealed`, `evidence_record_id` and `evidence_error`, and
  increments `aegis_evidence_seal_failures_total{reason}` (alert `AegisEvidenceNotSealed`).

**Observed after:** the vault verifies after every failure point; record indexes continue 2, 3
(no fork); the retried blob matches its hash; the API reports `evidence_sealed: false` with the `ENOSPC` reason.

### DR-6 LLM provider cut - [RB-06](../runbooks/RB-06_llm_provider_down.md)
**How:**
- (a) Provider refuses connections.
- (b) Provider hangs (accepts TCP, never answers).
- (c) Judge in `llm` mode with the provider down.
- (d) A full `/orchestrate` request in `llm` planner mode with the provider down.

**Observed:**
- (a) Rule-based fallback with the correct detector set (4.9 s on Windows; Windows retries refused localhost connects).
- (c) `llm_fallback_used: true` with the deterministic guarded verdict.
- (d) HTTP 200, `fallback: true`, `aegis_planner_fallbacks_total` incremented.
- (b) **Open:** with 0.5 s / 1.0 s timeouts planning took 5.0 s against a 2.2 s budget. The
  planner (and the judge) retry each of 3 models with a full timeout. With the defaults that is
  about 32 s in the planner plus up to 24 s in the judge per request.

The code is AI-owned, so it is handed off (H-8) and recorded as a strict expected-fail: CI turns
red when it is fixed, forcing the marker's removal. RB-06 gives the operator workaround (switch
to `rule_based` / `deterministic` during an outage).

---

## 3. Files changed

| File | Owner | Change |
|---|---|---|
| `security/tests/test_failure_drills.py` (new) | Cyber | 19 drill checks + alert-rule/runbook wiring check |
| `security/transport/cert_expiry.py` (new) | Cyber | Certificate expiry monitor (DR-2) |
| `security/telemetry/alert_rules.yml` (new), `prometheus.yml` | Cyber | 7 alert rules, each naming its runbook |
| `security/docs/runbooks/*.md` (new), this report | Cyber | 6 runbooks + index |
| `security/forensics/evidence_vault.py` | Cyber | Atomic blob, ledger rollback/repair, manifest cleanup (DR-5) |
| `security/gateway/ingestion/server.py` | Cyber | Clock-skew alert + incident (DR-3); spooled intake, configurable dirs (DR-4) |
| `security/incident_response/alert_router.py` | Cyber | File sink survives an unavailable directory (DR-4) |
| `security/gateway/ingestion/Dockerfile`, `docker-compose.yml` | Cyber / shared infra | Writable `aegis_live_evidence` volume, spool dir, rules mount |
| `orchestrator/app/main.py`, `models.py`, `telemetry.py` | Shared (evidence lines only) | `evidence_sealed` / `evidence_record_id` / `evidence_error`, seal-failure counter (DR-5) |
| `.github/workflows/ci-security-gates.yml`, `security/tests/test_required_security_ci_gates.py` | Cyber (Omar, Week 12 Task 2) | Drills made a required check |

---

## 4. Hand-offs and limits

| # | Item | Owner |
|---|---|---|
| H-8 | Planner (`orchestrator/app/planner.py`) and judge (`debate/llm_client.py`) retry every model with a full timeout; cap the *total* LLM time per request at one timeout budget, and/or add a circuit breaker on the provider | AI team |
| L-1 | The compose `wazuh_agent` is a placeholder container (`tail -f /dev/null`). The drills test AEGIS's side of the contract (NDJSON intake, webhook, spool), not a running Wazuh manager | Cyber (Omar) |
| L-2 | No Alertmanager in compose: the new rules show in Prometheus (`:9090/alerts`) and Grafana but do not page anyone yet | Cyber |
| L-3 | Disk-full is simulated by an in-process write quota (the test host has no Docker or loop devices); the vault sees exactly the `ENOSPC` and partial writes a real full disk produces | Cyber (Yassin) |
| L-4 | `cert_expiry.py` must be scheduled (cron / Task Scheduler / a compose sidecar) to give advance warning; it is not scheduled yet | Cyber (Ahmed) |
