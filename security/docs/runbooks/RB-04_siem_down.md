# RB-04 SIEM / alert intake down

**Drill:** DR-4 (`test_dr4_*`) · **Owner:** Cyber (Omar, alerting / SIEM)

## What you see
- Prometheus: `AegisAlertDeliveryFailing`
  (`aegis_alerts_delivery_total{status="failed"}` increasing).
- Later, if the outage lasts past ~20 retries: `AegisAlertDeadLetters` (`aegis_alerts_dlq_size > 0`).
- Wazuh shows no new AEGIS events while the HUD still shows incidents.
- Gateway log: `Alert sink ... is unavailable ...; alerts will be spooled/retried.`

## What AEGIS already did
- **Detection keeps working.** The gateway still cuts spliced, replayed or skewed streams during
  the outage. Alerting is downstream of defence, not a precondition for it.
- **Alerts are not lost.** Every alert that cannot be written is spooled to disk
  (`AEGIS_ALERT_SPOOL_DIR`, on `/tmp` so it is on a different volume from the intake). It is
  retried with exponential backoff (1 s → 60 s) and delivered in order once the sink is back. The
  drill kills a real HTTP SIEM mid-run and counts 10/10 alerts delivered, 0 lost, 0 duplicated.
- With a webhook SIEM plus the local NDJSON file, the local copy has every alert immediately.

## What you do
1. Find which sink failed: the `destination` label on `aegis_alerts_delivery_total`.
2. **File intake (`/data/alerts/wazuh_alerts.jsonl`):** check the `aegis_live_evidence` volume is
   mounted and writable (`docker compose exec ingestion touch /data/alerts/.probe`) and not full
   (`df -h /data`).
3. **Wazuh manager or agent:** restart it and check agent connectivity (`agent_control -l`).
4. When the sink is back, the spool drains by itself within one retry interval. If alerts reached
   the dead-letter queue, replay them:
   ```python
   reliable.replay_dead_letters(); reliable.flush(force=True)
   ```
   (`ReliableAlertDestination` in `security/incident_response/alert_router.py`.)

## How you know it is fixed
- `aegis_alerts_delivery_total{status="delivered"}` rises again and `failed` stops rising.
- The spool directory is empty and `aegis_alerts_dlq_size == 0`.
- The incidents raised during the outage are visible in Wazuh with their original timestamps.

## Evidence note
Alerts are copies; the authoritative record is the evidence vault. Use the vault ledger to
confirm nothing was missed for the outage window.
