# Week 14 · Task 1 — N-Frame Quarantine Loop End to End with the RTSP Gateway & SSE

> **Task Metadata**
> - **Task:** `Month 4 · Cybersecurity Task 1` (`M4 · W14 · T1`)
> - **Owner:** Yassine Yasser
> - **Completed:** `2026-12-14`
> - **Branch:** `feat/m4-cyber-t1-quarantine-e2e-sse`
> - **Depends on:** Week 13 Tasks 1–3 (live inference on by default, verified ring buffer, quarantine state machine)
> - **Primary Artifacts:** `security/gateway/ingestion/quarantine.py`, `security/gateway/ingestion/telemetry.py`, `security/gateway/ingestion/server.py`, `security/gateway/rtsp_bridge/bridge.py`, `docker-compose.yml`, `security/tests/test_quarantine_e2e_sse.py`

---

## Summary
Connects the Week 13 quarantine state machine to the real RTSP-to-ingestion bridge and the SSE channel, so that in the live (prod) profile an injected splice, replay or chain break each trigger quarantine, the N-frame loop, vault sealing, an alert and a real-time SSE event. Closes five gaps found while wiring it, the most serious being that a bridge reconnect could release quarantine by itself within about three seconds.

---

## Gaps Found and Closed

| # | Gap on `main` | Impact | Fix |
|---|---|---|---|
| G1 | Prod compose cuts the socket on a breach (`KEEP_SOCKET=0`); the bridge reconnects after 3 s with a fresh chain, and `AUTO_RELEASE=1` with 30 clean frames released quarantine | An attacker could force a reconnect and get the live view back in about 3 s at 10 fps | Session pinning: `begin_session()` on every connection; a reconnect while `QUARANTINED` sets `release_requires_soc`, resets the clean counter, logs a `QUARANTINED -> QUARANTINED` transition (actor `session_reconnect`) and emits `QUARANTINE_RECONNECT_HOLD`. Auto-release is then off until a SOC release |
| G2 | `record_authentic_frame`, `record_warmup_frame` and `trigger_quarantine` advanced the loop cursor and `display_seq` | The attacker-facing endpoint was not the only consumer of the loop: ingestion traffic skipped loop frames and made gaps in `display_seq` | These paths now peek; only `next_public_frame()` advances the loop |
| G3 | Public frames were stamped with the camera timestamp in `NORMAL` and wall clock in the loop | Timestamps jumped or went backwards at the switch, which reveals the quarantine | One gateway display clock for every public frame, strictly increasing (`max(now, last + 1)`), also across release |
| G4 | No SSE event for state changes; manual and auto releases were never broadcast | SOC UI saw breach rows but not entry, re-trigger, hold or release, and had no loop status | Lifecycle events (`QUARANTINE_ENTERED`, `QUARANTINE_RETRIGGERED`, `QUARANTINE_RECONNECT_HOLD`, `QUARANTINE_RELEASED`) pushed thread-safely to every SSE subscriber; frame events carry `quarantine_loop`; new subscribers get a `QUARANTINE_SNAPSHOT`; Prometheus `aegis_quarantine_events_total` and `aegis_quarantine_active` |
| G5 | Gateway `StreamValidator` hard-coded to 30 fps while the bridge sends 10 fps | Every bridge frame was ~100 ms apart against an allowed 17–50 ms, so the live profile flagged `TIMESTAMP_JUMP` and quarantined clean streams as `REPLAY` | `AEGIS_STREAM_EXPECTED_FPS` (default 30); compose ties both sides to `AEGIS_BRIDGE_FPS` (default 10) |

---

## What Was Built
- **`quarantine.py`:** `QuarantineEvent`, listeners (`add_listener`, emitted outside the lock, listener errors swallowed), `get_loop_status()`, `begin_session()` / `end_session()`, gateway display clock, peek helpers, SOC-only release once pinned. `QuarantineRegistry.add_listener()` and `list_loop_statuses()`.
- **`telemetry.py`:** `publish_control()` (safe from worker threads through `call_soon_threadsafe`), separate control history replayed to new SSE clients, loop status on every frame event, snapshot event, two metrics. The SSE wiring is registered at import: `quarantine_registry.add_listener(telemetry_hub.publish_control)`.
- **`server.py`:** session pinning around each camera connection; configurable expected fps.
- **`bridge.py`:** `ChainedFrameEncoder` (hash chain + monotonic clock that survives reconnects) and `stream_session()` (session binding, framing, pacing) so the real bridge protocol is testable without OpenCV; `cv2` is now an optional import.
- **`docker-compose.yml`:** `AEGIS_STREAM_EXPECTED_FPS` and `TARGET_FPS` share `AEGIS_BRIDGE_FPS`.

---

## Live Profile Run (Automated E2E Test)
`security/tests/test_quarantine_e2e_sse.py`, added to the `security-unit-tests` CI gate. One run per vector (`splice`, `replay`, `chain_break`), all over real sockets:

1. Generates a test CA, gateway cert and per-vector camera cert; starts the gateway (`handle_camera_stream`, mTLS 1.3, `prod`, session binding `enforce`, socket cut on breach) and the telemetry app (uvicorn) on one event loop.
2. Opens a real SSE client on `/telemetry/stream`.
3. Streams 5 clean frames through the real bridge code at 10 fps, then injects the attack on the bridge cadence:
   - **splice:** correctly chained frame from a foreign sensor → `PRNU_SPLICE`;
   - **replay:** frame #2 of the session re-sent byte for byte → `REPLAY`;
   - **chain break:** frame with a hash that does not continue the chain → `HASH_CHAIN_BREAK`.
4. Asserts: SSE `QUARANTINE_ENTERED` with the right trigger and vault incident id; vault holds the exact attack bytes and passes integrity; alert routed; `/live/frame` shows only pre-trigger verified frames with the public key set only, gap-free `display_seq` and a strictly increasing display clock; SOC endpoint `403` without token.
5. Reconnects the bridge (new session, new chain, 12 clean frames, more than the release threshold of 5): SSE `QUARANTINE_RECONNECT_HOLD`; state stays `QUARANTINED`; no reconnect frame leaks; the public loop continues at exactly the next `display_seq`.
6. SOC release without token → `403`; with token → `RELEASED` and SSE `QUARANTINE_RELEASED` naming the operator.

The test token uses the `pt3-` prefix already in the Gitleaks allowlist. The AI model is a fixed-score stub, as in `test_stream_quarantine.py`; every integrity check runs for real.

### Verification (2026-12-14, Python 3.11 and 3.13, pinned CI packages)
- `test_quarantine_e2e_sse.py`: 3/3 passed, 5 repeat runs with no flake (~6 s per run).
- Full `security-unit-tests` gate list: 157 passed; the one failure, `test_device_lifecycle.py::test_revocation_severs_an_already_open_session`, also fails intermittently on unmodified `main` (`d959381`): a timing race between the CRL poll and the 1 s inference window, not related to this change.
- The test catches the gaps it guards: removing the reconnect pin, wiring no SSE listener, or setting the gateway back to 30 fps each makes it fail. With 30 fps the clean bridge stream is cut before any attack, which confirms G5 on a live run.
- `docker compose config -q` passes.

---

## Residual Risks (for Task 2 red-team)
- `/telemetry/stream` is still unauthenticated (accepted Low as `R-12`), and now carries quarantine details. It should sit on the SOC plane with the same token as `/telemetry/quarantine`.
- The standby frame is a recognisable fixed payload.
- Quarantine state lives in gateway memory: a gateway restart (not a camera restart) starts in `NORMAL`.
