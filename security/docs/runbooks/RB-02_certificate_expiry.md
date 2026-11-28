# RB-02 Certificate expired (or about to)

**Drill:** DR-2 (`test_dr2_*`) · **Owner:** Cyber (Ahmed, PKI)

## What you see
- **Before expiry (preferred):** the expiry monitor reports `WARNING` (≤ 30 days) or
  `CRITICAL` (≤ 7 days). It routes a P3/P2 alert with threat `CERTIFICATE_EXPIRY`.
- **After expiry:** handshakes fail with `certificate has expired`:
  - camera cert → that camera's frames stop arriving (the gateway refuses it, the other cameras continue)
  - gateway/service cert → **every** client refuses to connect
  - mesh cert → detector calls fail and RB-01 alerts fire

## What AEGIS already did
mTLS fails closed. An expired certificate is refused, never trusted, and no frame from that
connection is accepted. This is safe but stops the affected feed, so the monitor's job is to make
sure you never reach this point.

## What you do
1. See what is expiring:
   ```bash
   python -m security.transport.cert_expiry security/transport/certs
   ```
   Exit code `0` = all OK, `1` = warning/critical, `2` = something already expired.
   Schedule it daily (cron / Task Scheduler) and route its alerts with `route_alerts()`.
2. **Camera certificate:** renew with an overlap window, then revoke the old one:
   ```bash
   python -m security.transport.device_lifecycle renew --camera-id cam-gate-04 --days 30
   python -m security.transport.device_lifecycle revoke --serial <old-serial> --reason superseded
   python -m security.transport.device_lifecycle crl
   ```
   The gateway reloads the CRL within `AEGIS_CRL_POLL_S` (2 s); no restart needed.
3. **Gateway or service certificate:** regenerate with
   `python security/transport/generate_certs.py`, then restart the service
   (`docker compose restart ingestion`). Cameras pinned to the old CA must also get the new `ca.crt`.

## How you know it is fixed
- `cert_expiry` returns `0`.
- The camera's frames show up again (`aegis_ingestion_frames_total` rises for it).

## Evidence note
Frames refused during the expiry window were never accepted, so there is nothing to retract.
The gap in the feed is itself the evidence. Record it in the incident log.
