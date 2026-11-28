# RB-01 Detector container down

**Drill:** DR-1 (`test_dr1_*`) · **Owner:** AI team (detector), Cyber (on-call)

## What you see
- Prometheus: `AegisDetectorDown` (scrape fails for 30 s), then `AegisCircuitBreakerOpen`
  (`aegis_circuit_breaker_state{detector=...} == 2`).
- API responses: the detector's entry in `raw_results` has `status: "failed"`. Once the breaker
  opens, its `error` reads `Circuit OPEN: ...`.

## What AEGIS already did
- After 3 failed calls the per-detector circuit breaker opens. Further requests skip that
  detector in milliseconds instead of waiting for a timeout (measured < 2 s per request).
- The judge rules on the remaining evidence. With no usable evidence the verdict is
  `INTEGRITY_UNKNOWN` / `UNCERTAIN`, **never `AUTHENTIC`** (asserted by the drill).
- After the recovery timeout the breaker half-opens and lets one request through. If that request succeeds, the breaker closes again. No restart of the orchestrator is needed.

## What you do
1. Identify the container: `docker compose ps` (look for `Exited` / `Restarting`).
2. Read why it died: `docker compose logs --tail 100 detector_<name>`. OOM kills show
   `Killed` with exit code 137, so check its `memory:` limit in `docker-compose.yml`.
3. Restart it: `docker compose up -d detector_<name>`.
4. If it keeps dying, leave it down. AEGIS keeps answering without it. Tell the AI team, and
   add the outage window to `docs/failure_notes.md`.

## How you know it is fixed
- `curl -fs http://localhost:<port>/health` returns 200.
- `aegis_circuit_breaker_state{detector=...}` is back to `0` after the next request.
- A test upload shows `status: "ok"` for that detector.

## Evidence note
Verdicts issued during the outage are sealed with the detectors that actually ran
(`detectors_called` and `raw_results` are in the evidence record). Re-run important cases after recovery
if the missing detector was the primary one for that modality.
