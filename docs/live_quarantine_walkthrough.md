# Live Quarantine & N-Frame Loop SOC UI Walkthrough (`/live`)

This walkthrough documents and verifies the SOC Live Quarantine & N-Frame Loop console implemented in `/live` (`web/src/components/live/LiveQuarantinePanel.tsx`) against the live surveillance profile (`docker compose --profile live up`).

---

## 1. Architecture & Dual-Plane Isolation

| Plane | Upstream Endpoint | Auth Header | What It Shows |
| --- | --- | --- | --- |
| **Public / Attacker-Facing Plane** | `GET /live/frame/{camera_id}` (via `/api/live/quarantine/{cameraId}/frames`) | **None** | Continuous verified N-frame loop while `QUARANTINED`; zero SOC or quarantine metadata fields (`FORBIDDEN_ATTACKER_KEYS` stripped). |
| **SOC Evidence Plane** | `GET /telemetry/quarantine/{camera_id}/real-frame` | `X-SOC-Token` (server-side proxy only) | Latest sealed real camera frame, `sequence_number`, SHA-256 digest, `vault_incident_id`, and tamper flag. |
| **SOC State & Control Plane** | `GET /telemetry/quarantine`, `POST /telemetry/quarantine/{camera_id}/release` | `X-SOC-Token` (server-side proxy only) | Per-feed state (`NORMAL` / `QUARANTINED` / `RELEASED`), trigger type & UTC timestamp, ring-buffer fill level, transition history, and confirmed manual release. |
| **Real-Time Telemetry SSE** | `GET /telemetry/stream` (via `/api/live/stream`) | None (read-only stream) | `CONNECTED` hydration, live `QUARANTINE_TRIGGERED` / `QUARANTINE_RELEASED` updates, and 10 s `HEARTBEAT` events powering explicit `RECONNECTING` and `STALE DATA` indicators. |

---

## 2. Starting the Live Surveillance Profile

```powershell
# Start the core stack plus the live mTLS ingestion, MediaMTX, RTSP simulator, and RTSP bridge
docker compose --profile live up --build
```

Open **`http://localhost:3000/live`** in a browser and scroll to **SOC Live Quarantine & N-Frame Loop Console**.

> **Note for `prod` profile demos:** Attack injection (`POST /telemetry/inject`) is fail-closed in `prod`. Set `AEGIS_TELEMETRY_INJECT_TOKEN` (shared between `ingestion` and `web`) or `AEGIS_TELEMETRY_INJECT_ENABLED=1` for supervised advisor demonstrations.

---

## 3. End-to-End Verification Across All Four Attack Types

Each attack vector can be triggered directly from the **Live Attack Verification (All 4 Quarantine Triggers)** bar in `/live` (or via `POST /api/live/inject`) and verified end-to-end:

| # | Attack Type | Inject Key | Expected SOC State | Attacker-Facing Plane (`/live/frame/{id}`) | SOC Sealed Real Feed (`/real-frame`) |
| --- | --- | --- | --- | --- | --- |
| 1 | `PRNU_SPLICE` | `prnu_splice` | `QUARANTINED`, trigger `PRNU_SPLICE`, UTC timestamp populated | Cycles frozen verified pre-attack frames (`display_seq` increments, 0 leaked SOC keys) | Shows tampered frame (`is_malicious: true`, `trigger_type: PRNU_SPLICE`, SHA-256) |
| 2 | `HASH_CHAIN_BREAK` | `hash_chain_break` | `QUARANTINED`, trigger `HASH_CHAIN_BREAK`, UTC timestamp populated | Continues frozen verified loop without interruption | Shows severed-chain frame sealed for SOC review |
| 3 | `REPLAY` | `replay` | `QUARANTINED`, trigger `REPLAY`, UTC timestamp populated | Continues frozen verified loop without interruption | Shows replayed/regressed frame sealed for SOC review |
| 4 | `DEEPFAKE_BREACH` | `deepfake_breach` | `QUARANTINED`, trigger `DEEPFAKE_BREACH`, UTC timestamp populated | Continues frozen verified loop without interruption | Shows synthetic deepfake frame sealed for SOC review |

---

## 4. Walkthrough Steps & Verified Outcomes

1. **Initial Hydration (`NORMAL` / `SSE LIVE`):**
   - `/live` opens an `EventSource` to `/api/live/stream`.
   - The `CONNECTED` payload hydrates `quarantine_cameras` immediately and sets the connection badge to **`SSE LIVE`**.
   - The Verified-Frame Ring Buffer progress bar displays `current_frames / capacity_n`, fill percentage, memory usage, and accepted/rejected frame counts.

2. **Triggering Quarantine (All 4 Attack Types):**
   - Clicking **`PRNU Splice`**, **`Hash Chain Break`**, **`Replay / Drop`**, or **`Deepfake Breach`** dispatches `POST /api/live/inject`.
   - The feed chip transitions to **`QUARANTINED`**, displays the active trigger label and UTC timestamp, appends an immutable transition entry to **Alert & State Transition History**, and engages the frozen N-frame verified loop.
   - Side-by-side panes update independently: the left pane (**Attacker-Facing Viewer**) displays clean pre-attack frames from `/live/frame/{camera_id}` with zero SOC metadata, while the right pane (**SOC Sealed Real Feed**) displays the tampered frame from `/telemetry/quarantine/{camera_id}/real-frame` with its SHA-256 digest and vault incident ID.

3. **Manual SOC Release with Confirmation:**
   - Clicking **`Release Quarantine`** opens an explicit confirmation dialog (`role="alertdialog"`) displaying the camera ID, active trigger, editable **SOC Operator ID**, and **Clearance Reason**.
   - Clicking **`Cancel`** aborts without sending any API request.
   - Clicking **`Confirm Manual Release`** posts to `/api/live/quarantine/{cameraId}/release`, broadcasts a `QUARANTINE_RELEASED` SSE event, transitions the feed to **`RELEASED`**, and records the operator + reason in the transition history.

4. **SSE Reconnect & Stale-Data Resilience:**
   - **Disconnect / Reconnect:** If the ingestion SSE stream drops, the badge switches to **`RECONNECTING (#N)`**, displays a red reconnect banner, retries with exponential backoff (`1.5 s → 3 s → 6 s → 10 s`), and provides a manual **`Retry Now`** button.
   - **Stale Data:** If no SSE data or `HEARTBEAT` event arrives within `20 s`, the badge switches to **`STALE DATA (<N>s)`** and surfaces an amber stale-telemetry alert with a **`Refresh Snapshot`** action until fresh events resume.

---

## 5. Automated Verification Commands

```powershell
# Frontend Vitest component test suite (includes LiveQuarantinePanel.test.tsx)
Set-Location web; npm test

# Backend quarantine & dual-plane API verification
& "D:\Gpu-shit\nasa\Scripts\python.exe" -m unittest discover -s security/tests -p "test_stream_quarantine.py"
```
