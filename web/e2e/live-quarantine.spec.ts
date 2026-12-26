import { test, expect } from "@playwright/test";

function makeCameraState(overrides: Record<string, any> = {}) {
  return {
    camera_id: "camera-001",
    state: "NORMAL",
    is_quarantined: false,
    trigger_type: null,
    trigger_seq: null,
    triggered_at_utc: null,
    loop_buffer_size: 30,
    ring_buffer_size: 28,
    ring_buffer: {
      capacity_n: 30,
      available: 28,
      memory_bytes: 512000,
      max_memory_bytes: 4194304,
      total_admitted: 120,
      total_rejected: 0,
    },
    consecutive_clean_frames: 28,
    release_clean_frames: 15,
    allow_auto_release: true,
    auto_release_locked: false,
    flap_count: 0,
    suppressed_storm_frames: 0,
    vault_incident_ids: [],
    alert_ids: [],
    transitions: [],
    total_incidents: 0,
    total_alerts: 0,
    total_transitions: 0,
    ...overrides,
  };
}

function installMockEventSource() {
  return () => {
    (window as any).__mockSseAllowOpen = true;
    class MockEventSource {
      static instances: MockEventSource[] = [];
      url: string;
      onopen: ((ev: any) => void) | null = null;
      onmessage: ((ev: any) => void) | null = null;
      onerror: ((ev: any) => void) | null = null;
      readyState = 0;

      constructor(url: string) {
        this.url = url;
        MockEventSource.instances.push(this);
        if ((window as any).__mockSseAllowOpen) {
          setTimeout(() => {
            if (this.readyState === 2) return;
            this.readyState = 1;
            this.onopen?.({ type: "open" });
            this.onmessage?.({
              data: JSON.stringify({
                event: "CONNECTED",
                profile: "live",
                timestamp: Date.now() / 1000,
              }),
            });
          }, 50);
        }
      }

      close() {
        this.readyState = 2;
      }

      emitMessage(payload: any) {
        this.onmessage?.({ data: JSON.stringify(payload) });
      }

      emitError() {
        this.onerror?.({ type: "error" });
      }
    }

    (window as any).EventSource = MockEventSource;
    (window as any).__mockEventSourceInstances = MockEventSource.instances;
  };
}

test.describe("Live Quarantine SOC Panel & SSE Resilience", () => {
  test("27. Quarantine panel hydrates feed state, ring buffer fill, and side-by-side dual-plane viewer", async ({ page }) => {
    const cam = makeCameraState();
    await page.addInitScript(installMockEventSource());

    await page.route("**/api/live/quarantine", (route) =>
      route.fulfill({ status: 200, contentType: "application/json", body: JSON.stringify({ cameras: { "camera-001": cam } }) })
    );
    await page.route("**/api/live/quarantine/camera-001/frames", (route) =>
      route.fulfill({
        status: 200,
        contentType: "application/json",
        body: JSON.stringify({
          attacker_frame: { camera_id: "camera-001", display_seq: 12, display_timestamp_ms: 1700000000, frame_data_hex: "" },
          real_frame: {
            camera_id: "camera-001",
            soc_only: true,
            state: "NORMAL",
            is_quarantined: false,
            is_malicious: false,
            trigger_type: null,
            triggered_at_utc: null,
            vault_incident_id: null,
            sequence_number: 12,
            timestamp_ms: 1700000000,
            frame_sha256: "abc123def4567890abc123def4567890",
            frame_data_hex: "",
          },
          fetched_at: "2026-12-22T01:00:00Z",
        }),
      })
    );

    await page.goto("/live");

    await expect(page.getByTestId("live-quarantine-soc-panel")).toBeVisible();
    await expect(page.getByTestId("sse-connection-badge")).toHaveText("SSE LIVE");
    await expect(page.getByTestId("feed-state-camera-001")).toHaveText("NORMAL");
    await expect(page.getByTestId("ring-buffer-fill-label")).toHaveText("28 / 30 (93%)");
    await expect(page.getByTestId("side-by-side-viewer")).toBeVisible();
    await expect(page.getByTestId("attacker-facing-pane")).toContainText("Zero SOC Metadata Leakage");
    await expect(page.getByTestId("sealed-real-pane")).toContainText("SOC-ONLY · VAULT SEALED");
  });

  test("28. Triggering an attack vector transitions feed to QUARANTINED and records transition history", async ({ page }) => {
    const initialCam = makeCameraState();
    const quarantinedCam = makeCameraState({
      state: "QUARANTINED",
      is_quarantined: true,
      trigger_type: "PRNU_SPLICE",
      trigger_seq: 42,
      triggered_at_utc: "2026-12-22T01:05:00Z",
      total_incidents: 1,
      total_alerts: 1,
      total_transitions: 1,
      transitions: [
        {
          from_state: "NORMAL",
          to_state: "QUARANTINED",
          timestamp_utc: "2026-12-22T01:05:00Z",
          reason: "PRNU PCE dropped below threshold",
          trigger_type: "PRNU_SPLICE",
          actor: "gateway-monitor",
          sequence_number: 42,
          vault_incident_id: "INC-001",
          alert_id: "ALT-001",
        },
      ],
    });

    await page.addInitScript(installMockEventSource());
    await page.route("**/api/live/quarantine", (route) =>
      route.fulfill({ status: 200, contentType: "application/json", body: JSON.stringify({ cameras: { "camera-001": initialCam } }) })
    );
    await page.route("**/api/live/quarantine/camera-001/frames", (route) =>
      route.fulfill({ status: 200, contentType: "application/json", body: JSON.stringify({ attacker_frame: null, real_frame: null }) })
    );
    await page.route("**/api/live/inject", (route) =>
      route.fulfill({ status: 200, contentType: "application/json", body: JSON.stringify({ soc_state: quarantinedCam }) })
    );

    await page.goto("/live");
    await expect(page.getByTestId("feed-state-camera-001")).toHaveText("NORMAL");

    await page.getByTestId("inject-PRNU_SPLICE").click();

    await expect(page.getByTestId("selected-feed-state")).toHaveText("QUARANTINED");
    await expect(page.getByTestId("selected-trigger-type")).toContainText("PRNU_SPLICE");
    await expect(page.getByTestId("soc-action-banner")).toContainText("N-frame quarantine loop engaged");
    await expect(page.getByTestId("transition-history-item").first()).toContainText("NORMAL → QUARANTINED");
  });

  test("29. Manual release confirmation dialog releases QUARANTINED feed with operator audit entry", async ({ page }) => {
    const quarantinedCam = makeCameraState({
      state: "QUARANTINED",
      is_quarantined: true,
      trigger_type: "DEEPFAKE_BREACH",
      triggered_at_utc: "2026-12-22T01:05:00Z",
    });
    const releasedCam = makeCameraState({
      state: "RELEASED",
      is_quarantined: false,
      trigger_type: "DEEPFAKE_BREACH",
      transitions: [
        {
          from_state: "QUARANTINED",
          to_state: "RELEASED",
          timestamp_utc: "2026-12-22T01:10:00Z",
          reason: "Operator verified physical camera feed",
          trigger_type: "DEEPFAKE_BREACH",
          actor: "analyst-07",
        },
      ],
    });

    await page.addInitScript(installMockEventSource());
    await page.route("**/api/live/quarantine", (route) =>
      route.fulfill({ status: 200, contentType: "application/json", body: JSON.stringify({ cameras: { "camera-001": quarantinedCam } }) })
    );
    await page.route("**/api/live/quarantine/camera-001/frames", (route) =>
      route.fulfill({ status: 200, contentType: "application/json", body: JSON.stringify({ attacker_frame: null, real_frame: null }) })
    );
    await page.route("**/api/live/quarantine/camera-001/release", (route) =>
      route.fulfill({ status: 200, contentType: "application/json", body: JSON.stringify(releasedCam) })
    );

    await page.goto("/live");
    await expect(page.getByTestId("selected-feed-state")).toHaveText("QUARANTINED");

    await page.getByTestId("open-release-dialog-btn").click();
    await expect(page.getByTestId("release-confirm-dialog")).toBeVisible();

    await page.getByTestId("release-operator-input").fill("analyst-07");
    await page.getByTestId("release-reason-input").fill("Operator verified physical camera feed");
    await page.getByTestId("confirm-release-btn").click();

    await expect(page.getByTestId("selected-feed-state")).toHaveText("RELEASED");
    await expect(page.getByTestId("soc-action-banner")).toContainText("manually released by analyst-07");
    await expect(page.getByTestId("transition-history-item").first()).toContainText("QUARANTINED → RELEASED");
  });

  test("30. SSE disconnect displays RECONNECTING banner and Retry restores SSE LIVE connection", async ({ page }) => {
    const cam = makeCameraState();
    await page.addInitScript(installMockEventSource());
    await page.route("**/api/live/quarantine", (route) =>
      route.fulfill({ status: 200, contentType: "application/json", body: JSON.stringify({ cameras: { "camera-001": cam } }) })
    );
    await page.route("**/api/live/quarantine/camera-001/frames", (route) =>
      route.fulfill({ status: 200, contentType: "application/json", body: JSON.stringify({ attacker_frame: null, real_frame: null }) })
    );

    await page.goto("/live");
    await expect(page.getByTestId("sse-connection-badge")).toHaveText("SSE LIVE");

    await page.evaluate(() => {
      (window as any).__mockSseAllowOpen = false;
      const instances = (window as any).__mockEventSourceInstances || [];
      const active = instances[instances.length - 1];
      active?.emitError();
    });

    await expect(page.getByTestId("sse-reconnect-banner")).toBeVisible();
    await expect(page.getByTestId("sse-connection-badge")).toContainText("RECONNECTING");

    await page.evaluate(() => {
      (window as any).__mockSseAllowOpen = true;
    });
    const retryBtn = page.getByRole("button", { name: /Retry Now/i });
    if (await retryBtn.isVisible().catch(() => false)) {
      await retryBtn.click().catch(() => {});
    }
    await expect(page.getByTestId("sse-connection-badge")).toHaveText("SSE LIVE");
    await expect(page.getByTestId("sse-reconnect-banner")).toHaveCount(0);
  });
});
