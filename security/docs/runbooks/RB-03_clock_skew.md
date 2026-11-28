# RB-03 Clock skew (camera or gateway)

**Drill:** DR-3 (`test_dr3_*`) · **Owner:** Cyber (Ahmed, feed integrity)

## What you see
- SIEM / alert log: a P1 alert with threat `STREAM_CLOCK_SKEW`, verdict `INTEGRITY_UNKNOWN`,
  and detail `Camera timestamp off by +5000 ms (> 2000 ms) at seq N`.
- SOC HUD: `CLOCK_SKEW` event, action `SOCKET_SEVERED`.
- A vault incident of type `CLOCK_SKEW` holding the first offending frame.

## What AEGIS already did
With session binding on (`AEGIS_SESSION_BINDING=enforce`, the compose default), every frame's
absolute timestamp is compared with the gateway clock:
- **Beyond `AEGIS_MAX_CLOCK_SKEW_MS`** (2000 ms): the session is cut, no frame is accepted, and the
  frame is sealed as an incident. A re-timed replay and a badly skewed camera look the same here,
  and both are treated as integrity failures.
- **Small drift** (the drill uses +600 ms): accepted with no incident, so normal NTP jitter does not page anyone.

## What you do
1. **Is it the camera or the gateway?** If *every* camera skews at once, the gateway's clock is
   wrong: check `timedatectl` / `w32tm /query /status` on the host. If one camera skews, it's that camera.
2. Fix time sync. Point the camera (or host) at the site NTP server and confirm the offset is
   below 500 ms.
3. **If the camera's clock is correct but its frames carry old timestamps, treat it as a replay
   attack:** keep the camera disconnected, revoke its certificate (RB-02 step 2, reason
   `key_compromise`), and escalate to the incident-response SOP
   (`security/docs/incident_response_workflow.md`).
4. Reconnect the camera; it gets a fresh session nonce automatically.

## How you know it is fixed
- The camera streams again and no new `STREAM_CLOCK_SKEW` alerts arrive.

## Evidence note
Do not "fix" timestamps in stored evidence. The incident record is the proof of when integrity
was lost. Verdicts for that window stay `INTEGRITY_UNKNOWN`.
