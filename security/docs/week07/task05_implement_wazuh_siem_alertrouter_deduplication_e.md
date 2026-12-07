# Week 07 · Task 5 — Implement Wazuh SIEM AlertRouter & Deduplication Engine

> **Task Metadata**
> - **Task:** `Week 07 · Task 5` (`M2 · W3 · T5`)
> - **Owner:** hassanen
> - **Completed:** `2026-10-20`
> - **Commit(s):** `7863619 PR #65`
> - **Primary Artifacts:** `security/incident_response/alert_router.py`, `security/tests/test_alert_routing.py`

---

## Summary
Built AlertRouter translating AEGIS security breaches into sanitized Wazuh NDJSON alerts, HMAC webhooks, and deduplicated multi-sink routing.

## Problem & Threat Context
A flood of identical per-frame violation messages overwhelms SIEM disks and operators unless deduplicated and formatted into standard decoder rules.

## What Was Built
- **AlertRouter & Multi-Sink Dispatch:** Maps threats to P1–P4 / Wazuh rules 100201–100204, strips newline injection in NDJSON, signs webhooks (X-AEGIS-Signature), and throttles duplicate alerts.
  - *Solves:* Gives SOC teams structured, actionable Wazuh alerts with camera context and playback links.

## How It Works
1. Construct validated Pydantic AEGISAlert model with CameraMetadata & EvidenceBundle.
2. Apply 2s per-(camera, threat) cooldown window (bypassed for P1_CRITICAL breaches).
3. Dispatch synchronously to FileAlertDestination (Wazuh NDJSON), Webhook, Vault, and mTLS sinks.

## Engineering Rationale
Initial FileAlertDestination could still fail on read-only mounts or dead HTTP receivers; M3W1T5 wrapped sinks in ReliableAlertDestination with atomic disk spools and DLQ.

## Key Metrics & Outcomes
| Metric | Measurement |
|---|---|
| `7 passed` | test_alert_routing.py |
| `4 rules` | Wazuh 100201..100204 |

## Verification & Evidence

```bash
pytest security/tests/test_alert_routing.py -v
```

**Observed Outcome:** 7 passed confirming Wazuh formatting, NDJSON sanitization, HMAC verification, and dedup windows.

### Referenced Code & Config Files
- [`security/incident_response/alert_router.py`](../../../security/incident_response/alert_router.py)
- [`security/tests/test_alert_routing.py`](../../../security/tests/test_alert_routing.py)
