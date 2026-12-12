# Week 13 · Task 3 — Attack-Triggered Stream Quarantine & N-Frame Loop

> **Task Metadata**
> - **Task:** `Week 13 · Task 3` (`M4 · W13 · T3`)
> - **Owner:** Ahmed Hassanen
> - **Completed:** `2026-12-08..09`
> - **Commit(s):** `2af1704 / 383af00` (merged via PR `#124` · `14b1a26`)
> - **Primary Artifacts:** `security/gateway/ingestion/quarantine.py`, `security/gateway/ingestion/server.py`, `security/gateway/ingestion/telemetry.py`, `security/tests/test_stream_quarantine.py`

---

## Summary
Implements a per-camera fail-closed quarantine state machine (`NORMAL -> QUARANTINED -> RELEASED`) that instantaneously cuts attacker-facing live camera views on any confirmed attack, loops the last `N` pre-trigger verified frames (or `STANDBY_SAFE_FRAME_BYTES` when empty), seals malicious frames + pre-trigger context into the Forensic Evidence Vault, dispatches `P1_CRITICAL` SOC alerts, and strictly isolates quarantine flags from public outputs.

---

## Problem & Threat Context
Prior to Task 3, detecting a `SYNTHETIC` deepfake breach or integrity compromise in `:8443` either kept forwarding live frames or severed the TCP socket outright (alerting an active attacker that the spoof was caught without preserving continuity or quarantining the viewing plane). The surveillance plane needed silent attacker-side containment, zero post-trigger frame leakage, atomic forensic preservation, and explicit SOC clearance controls.

---

## What Was Built
- **Quarantine State Machine (`StreamQuarantineController` & `QuarantineRegistry`):**
  - Transitions `NORMAL -> QUARANTINED -> RELEASED` across all four confirmed triggers: `PRNU_SPLICE`, `HASH_CHAIN_BREAK`, `REPLAY`, and `DEEPFAKE_BREACH`.
  - Freezes `_loop_snapshot` from pre-trigger verified frames before switching; when empty (`0` frames), serves `STANDBY_SAFE_FRAME_BYTES` with zero malicious leakage.
  - Configurable via `AEGIS_QUARANTINE_LOOP_FRAMES` (default `30`), `AEGIS_QUARANTINE_RELEASE_CLEAN_FRAMES` (default `30`), `AEGIS_QUARANTINE_AUTO_RELEASE` (default `1`), and `AEGIS_QUARANTINE_KEEP_SOCKET`.
- **Dual-Plane Visibility & HTTP Control Surface (`telemetry.py`):**
  - Public endpoint `GET /live/frame/{camera_id}` exposes only `AttackerFacingFrame.to_public_dict()` (`camera_id`, `frame_data`, `width`, `height`, `display_seq`, `display_timestamp_ms`) and strictly strips quarantine state, trigger types, threat classifications, verdict flags, vault incident IDs, and alert IDs.
  - SOC-only endpoints `GET /telemetry/quarantine`, `GET /telemetry/quarantine/{camera_id}`, and `POST /telemetry/quarantine/{camera_id}/release` require `X-SOC-Token` (`AEGIS_SOC_TOKEN` / `INTERNAL_API_KEY`) in `prod` (`403` without token).
- **Gateway Ingestion & Keep-Open Fix (`server.py`, `383af00`):**
  - Hooks all breach branches (`CLOCK_SKEW`, `SEQUENCE_ANOMALY`, `HASH_CHAIN_BREAK`, `PRNU_SPLICE`, `DEEPFAKE_BREACH`) into `q_ctrl.trigger_quarantine(...)` and keeps the live camera socket open across post-warmup `SYNTHETIC` verdicts so real-time metrics (`live_metrics`) and SOC quarantine state keep recording.
  - Upheld and upgraded in Week 13 Task 2 (`61e22c7`) by backing `AuthenticFrameRingBuffer` with `VerifiedFrameRingBuffer`.

---

## How It Works
1. During `NORMAL` operation, verified pre-trigger frames feed the camera's bounded N-frame ring buffer.
2. When any of the four attack triggers fires, `trigger_quarantine()` snapshots the ring buffer under `RLock` into immutable `_loop_snapshot`, transitions `state = QUARANTINED`, seals malicious bytes + last 3 pre-trigger context frames into `EvidenceVault`, and routes a `P1_CRITICAL` alert via `AlertRouter`.
3. While `QUARANTINED`, incoming post-trigger live or malicious frames never enter `_loop_snapshot` and never reach `next_public_frame()`; any new anomaly resets `consecutive_clean_frames = 0`.
4. `QUARANTINED` exits to `RELEASED` only via manual SOC clearance (`release_manual()`) or (when `allow_auto_release=True`) after `release_clean_frames` consecutive clean frames pass all checks.

---

## Verification & Evidence

```bash
pytest security/tests/test_stream_quarantine.py -v -rs
```

**Observed Outcome:** `12 passed` covering all 4 parameterized trigger types (`PRNU_SPLICE`, `HASH_CHAIN_BREAK`, `REPLAY`, `DEEPFAKE_BREACH`), empty-buffer `STANDBY_SAFE_FRAME_BYTES` fallback, manual & auto-clean release rules, dual-plane HTTP `403`/field-stripping isolation, end-to-end `handle_camera_stream` quarantine across all 4 vectors, and post-warmup `SYNTHETIC` stream keep-open regression.

### Referenced Code & Artifacts
- [`security/gateway/ingestion/quarantine.py`](../../../security/gateway/ingestion/quarantine.py)
- [`security/gateway/ingestion/server.py`](../../../security/gateway/ingestion/server.py)
- [`security/gateway/ingestion/telemetry.py`](../../../security/gateway/ingestion/telemetry.py)
- [`security/tests/test_stream_quarantine.py`](../../../security/tests/test_stream_quarantine.py)
