/**
 * Visual Regression Snapshots
 * ============================
 * Full-page screenshots of key pages compared against stored baselines.
 *
 * FIRST RUN (create baseline):
 *   npx playwright test e2e/snapshots.spec.ts --update-snapshots
 *
 * SUBSEQUENT RUNS (regression check):
 *   npx playwright test e2e/snapshots.spec.ts
 *
 * Baselines are stored in e2e/snapshots/ and committed to git.
 * A failing pixel-diff means a visual regression — review the diff image
 * in playwright-report/ and either fix the regression or update the baseline.
 */

import { test, expect } from "@playwright/test";

// Allow up to 0.5% pixel difference (anti-aliasing / font rendering variance)
const SNAPSHOT_OPTIONS = {
  maxDiffPixelRatio: 0.005,
  threshold: 0.1, // per-pixel colour tolerance 0–1
};

const FREEZE_ANIMATIONS_CSS = `
  *, *::before, *::after {
    animation-duration: 0s !important;
    animation-delay: 0s !important;
    transition-duration: 0s !important;
    transition-delay: 0s !important;
    caret-color: transparent !important;
  }
`;

const SNAP_PNG_B64 =
  "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg==";
const SNAP_RECORD_ID = "VER-20261222-video-AEG-E2E-abcdef12";
const SNAP_INPUT_HASH = "a1b2c3d4e5f6".repeat(5) + "abcd";
const SNAP_RECORD_HASH = "f0e1d2c3b4a5".repeat(5) + "1234";

function makeSnapshotSealedJob() {
  return {
    id: "AEG-E2E-SEALED",
    file: "court_clip.mp4",
    verdict: "synthetic",
    judge_verdict: "SYNTHETIC",
    judge_score: 0.89,
    confidence: 0.89,
    siem_alert_tier: "TIER_3_CRITICAL",
    time: "12:00",
    status: "Complete",
    is_demo: false,
    frame_scores: [0.12, 0.25, 0.78, 0.91, 0.84],
    forensic_justification:
      "Multi-modal consensus detected synthetic blending around the jawline.",
    raw_result: {
      evidence_sealed: true,
      evidence_record_id: SNAP_RECORD_ID,
      judge_mode: "deterministic",
      llm_model: "deterministic-rule-engine",
      llm_fallback_used: false,
      raw_results: [
        {
          detector: "video-classifier",
          status: "ok",
          raw_score: 0.89,
          confidence: 0.92,
          latency_ms: 420,
          model_version: "efficientnet-b0-v2.1",
          evidence: {
            claim: "Blending artifacts detected around jawline.",
            flags: ["jaw_blending"],
            frame_scores: [0.12, 0.25, 0.78, 0.91, 0.84],
            flagged_range: "frames 20-40",
            heatmaps: [
              {
                frame_index: 3,
                orig_frame_index: 30,
                timestamp_sec: 1.0,
                fake_score: 0.91,
                region: "jawline",
                overlay_b64: SNAP_PNG_B64,
                sha256: "deadbeef0123456789deadbeef012345",
              },
            ],
            timeline: [
              { frame_index: 0, orig_frame_index: 0, timestamp_sec: 0.0, fake_score: 0.12, is_flagged: false },
              { frame_index: 1, orig_frame_index: 10, timestamp_sec: 0.33, fake_score: 0.25, is_flagged: false },
              { frame_index: 2, orig_frame_index: 20, timestamp_sec: 0.67, fake_score: 0.78, is_flagged: true },
              { frame_index: 3, orig_frame_index: 30, timestamp_sec: 1.0, fake_score: 0.91, is_flagged: true },
              { frame_index: 4, orig_frame_index: 40, timestamp_sec: 1.33, fake_score: 0.84, is_flagged: true },
            ],
          },
        },
      ],
    },
  };
}

function makeSnapshotSealedSummary() {
  return {
    bundle_filename: `${SNAP_RECORD_ID}_signed_bundle.zip`,
    record_id: SNAP_RECORD_ID,
    job_id: "AEG-E2E-SEALED",
    created_at_utc: "2026-12-22T01:00:00Z",
    modality: "video",
    input_filename: "court_clip.mp4",
    input_hash: SNAP_INPUT_HASH,
    verdict: "SYNTHETIC",
    calibrated_score: 0.89,
    calibration_version: "v2.0",
    siem_alert_tier: "TIER_3_CRITICAL",
    model_versions: { "video-classifier": "efficientnet-b0-v2.1" },
    model_fingerprints: {},
    record_index: 4,
    prev_record_hash: "0".repeat(64),
    record_hash: SNAP_RECORD_HASH,
    record_signature: "sig-record-1234",
    bundle_signature: "sig-bundle-5678",
    bundle_signature_algorithm: "HMAC-SHA256",
    hashes: [
      { path: "evidence.json", sha256: SNAP_INPUT_HASH, matches: true },
      { path: "report.md", sha256: SNAP_RECORD_HASH, matches: true },
    ],
    manifest_consistent: true,
    seal: { present: false, has_tsa_token: false },
    judge_transcript: {
      forensic_justification: "Multi-modal consensus detected synthetic blending around the jawline.",
      debate_transcript_hash: "c".repeat(64),
      judge_mode: "deterministic",
      rounds: [
        { round: 1, speaker: "claims", polarity: "synthetic", confidence: 0.89, claim: "Jawline blending confirmed." },
      ],
    },
    detector_outputs: makeSnapshotSealedJob().raw_result.raw_results,
  };
}

function makeSnapshotCamera(overrides: Record<string, any> = {}) {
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

function installSnapshotSse() {
  return () => {
    class MockEventSource {
      url: string;
      onopen: ((ev: any) => void) | null = null;
      onmessage: ((ev: any) => void) | null = null;
      onerror: ((ev: any) => void) | null = null;
      readyState = 0;
      constructor(url: string) {
        this.url = url;
        setTimeout(() => {
          if (this.readyState === 2) return;
          this.readyState = 1;
          this.onopen?.({ type: "open" });
          this.onmessage?.({
            data: JSON.stringify({ event: "CONNECTED", profile: "live", timestamp: 1700000000 }),
          });
        }, 25);
      }
      close() {
        this.readyState = 2;
      }
    }
    (window as any).EventSource = MockEventSource;
  };
}

test.describe("Visual Regression Snapshots", () => {
  test("Home page — full-page snapshot", async ({ page }) => {
    await page.goto("/");
    await page.waitForLoadState("networkidle");
    // Stabilise any animated elements
    await page.waitForTimeout(500);
    await expect(page).toHaveScreenshot("home.png", {
      fullPage: true,
      ...SNAPSHOT_OPTIONS,
    });
  });

  test("Analyze page — full-page snapshot", async ({ page }) => {
    await page.goto("/analyze");
    await page.waitForLoadState("networkidle");
    await page.waitForTimeout(500);
    await expect(page).toHaveScreenshot("analyze.png", {
      fullPage: true,
      ...SNAPSHOT_OPTIONS,
    });
  });

  test("Reports list — full-page snapshot (demo data on)", async ({ page }) => {
    await page.goto("/reports");
    await page.waitForLoadState("networkidle");

    const demoSwitch = page.getByRole("switch", { name: "Demo data" }).first();
    if (await demoSwitch.isVisible()) {
      if ((await demoSwitch.getAttribute("aria-checked")) !== "true") {
        await demoSwitch.click();
        await page.waitForTimeout(600);
      }
    }

    await page.waitForTimeout(400);
    await expect(page).toHaveScreenshot("reports-list.png", {
      fullPage: true,
      ...SNAPSHOT_OPTIONS,
    });
  });

  test("Report detail (clean_baseline) — full-page snapshot", async ({ page }) => {
    await page.goto("/reports/clean_baseline");
    await page.waitForLoadState("networkidle");
    await page.waitForTimeout(500);
    await expect(page).toHaveScreenshot("report-detail-clean-baseline.png", {
      fullPage: true,
      ...SNAPSHOT_OPTIONS,
    });
  });

  test("Live page — full-page snapshot", async ({ page }) => {
    await page.addInitScript(installSnapshotSse());
    await page.route("**/api/live/quarantine", (route) =>
      route.fulfill({ status: 200, contentType: "application/json", body: JSON.stringify({ cameras: {} }) })
    );
    await page.goto("/live");
    await page.waitForLoadState("networkidle");
    // Freeze any animated chart/pulse to get stable snapshot
    await page.addStyleTag({ content: FREEZE_ANIMATIONS_CSS });
    await page.waitForTimeout(400);
    await expect(page).toHaveScreenshot("live.png", {
      fullPage: true,
      ...SNAPSHOT_OPTIONS,
    });
  });

  test("Sealed forensic report — full-page & Grad-CAM scrubber snapshots", async ({ page }) => {
    await page.route("**/api/jobs?id=AEG-E2E-SEALED", (route) =>
      route.fulfill({ status: 200, contentType: "application/json", body: JSON.stringify(makeSnapshotSealedJob()) })
    );
    await page.route("**/api/reports/AEG-E2E-SEALED/bundle?format=summary", (route) =>
      route.fulfill({ status: 200, contentType: "application/json", body: JSON.stringify(makeSnapshotSealedSummary()) })
    );
    await page.goto("/reports/AEG-E2E-SEALED");
    await expect(page.getByTestId("integrity-banner")).toBeVisible();
    const scrubber = page.getByTestId("gradcam-scrubber");
    await expect(scrubber).toBeVisible();
    await page.addStyleTag({ content: FREEZE_ANIMATIONS_CSS });
    await page.waitForTimeout(400);
    await expect(page).toHaveScreenshot("report-court-sealed.png", {
      fullPage: true,
      ...SNAPSHOT_OPTIONS,
    });
    await expect(scrubber).toHaveScreenshot("report-gradcam-scrubber.png", {
      ...SNAPSHOT_OPTIONS,
    });
  });

  test("Live Quarantine SOC panel — NORMAL state snapshot", async ({ page }) => {
    const cam = makeSnapshotCamera();
    await page.addInitScript(installSnapshotSse());
    await page.route("**/api/live/quarantine", (route) =>
      route.fulfill({ status: 200, contentType: "application/json", body: JSON.stringify({ cameras: { "camera-001": cam } }) })
    );
    await page.route("**/api/live/quarantine/camera-001/frames", (route) =>
      route.fulfill({ status: 200, contentType: "application/json", body: JSON.stringify({ attacker_frame: null, real_frame: null }) })
    );
    await page.goto("/live");
    const panel = page.getByTestId("live-quarantine-soc-panel");
    await expect(panel).toBeVisible();
    await expect(page.getByTestId("feed-state-camera-001")).toHaveText("NORMAL");
    await page.addStyleTag({ content: FREEZE_ANIMATIONS_CSS });
    await page.waitForTimeout(300);
    await expect(panel).toHaveScreenshot("live-quarantine-panel-normal.png", {
      ...SNAPSHOT_OPTIONS,
    });
  });

  test("Live Quarantine SOC panel — QUARANTINED state snapshot", async ({ page }) => {
    const cam = makeSnapshotCamera({
      state: "QUARANTINED",
      is_quarantined: true,
      trigger_type: "PRNU_SPLICE",
      trigger_seq: 42,
      triggered_at_utc: "2026-12-22T01:05:00Z",
      consecutive_clean_frames: 0,
      flap_count: 1,
      suppressed_storm_frames: 3,
      vault_incident_ids: ["INC-001"],
      alert_ids: ["ALT-001"],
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
    await page.addInitScript(installSnapshotSse());
    await page.route("**/api/live/quarantine", (route) =>
      route.fulfill({ status: 200, contentType: "application/json", body: JSON.stringify({ cameras: { "camera-001": cam } }) })
    );
    await page.route("**/api/live/quarantine/camera-001/frames", (route) =>
      route.fulfill({ status: 200, contentType: "application/json", body: JSON.stringify({ attacker_frame: null, real_frame: null }) })
    );
    await page.goto("/live");
    const panel = page.getByTestId("live-quarantine-soc-panel");
    await expect(panel).toBeVisible();
    await expect(page.getByTestId("selected-feed-state")).toHaveText("QUARANTINED");
    await page.addStyleTag({ content: FREEZE_ANIMATIONS_CSS });
    await page.waitForTimeout(300);
    await expect(panel).toHaveScreenshot("live-quarantine-panel-quarantined.png", {
      ...SNAPSHOT_OPTIONS,
    });
  });

  test("Settings page — full-page snapshot", async ({ page }) => {
    await page.goto("/settings");
    await page.waitForLoadState("networkidle");
    await page.waitForTimeout(300);
    await expect(page).toHaveScreenshot("settings.png", {
      fullPage: true,
      ...SNAPSHOT_OPTIONS,
    });
  });

  // Mobile viewport snapshots (375px wide)
  test.describe("Mobile (375px) snapshots", () => {
    test.use({ viewport: { width: 375, height: 812 } });

    test("Home — mobile snapshot", async ({ page }) => {
      await page.goto("/");
      await page.waitForLoadState("networkidle");
      await page.waitForTimeout(500);
      await expect(page).toHaveScreenshot("home-mobile.png", {
        fullPage: true,
        ...SNAPSHOT_OPTIONS,
      });
    });

    test("Analyze — mobile snapshot", async ({ page }) => {
      await page.goto("/analyze");
      await page.waitForLoadState("networkidle");
      await page.waitForTimeout(400);
      await expect(page).toHaveScreenshot("analyze-mobile.png", {
        fullPage: true,
        ...SNAPSHOT_OPTIONS,
      });
    });

    test("Sealed forensic report — mobile snapshot", async ({ page }) => {
      await page.route("**/api/jobs?id=AEG-E2E-SEALED", (route) =>
        route.fulfill({ status: 200, contentType: "application/json", body: JSON.stringify(makeSnapshotSealedJob()) })
      );
      await page.route("**/api/reports/AEG-E2E-SEALED/bundle?format=summary", (route) =>
        route.fulfill({ status: 200, contentType: "application/json", body: JSON.stringify(makeSnapshotSealedSummary()) })
      );
      await page.goto("/reports/AEG-E2E-SEALED");
      await expect(page.getByTestId("gradcam-scrubber")).toBeVisible();
      await page.addStyleTag({ content: FREEZE_ANIMATIONS_CSS });
      await page.waitForTimeout(400);
      await expect(page).toHaveScreenshot("report-court-sealed-mobile.png", {
        fullPage: true,
        ...SNAPSHOT_OPTIONS,
      });
    });

    test("Live Quarantine SOC panel — mobile snapshot", async ({ page }) => {
      const cam = makeSnapshotCamera({ state: "QUARANTINED", is_quarantined: true, trigger_type: "PRNU_SPLICE" });
      await page.addInitScript(installSnapshotSse());
      await page.route("**/api/live/quarantine", (route) =>
        route.fulfill({ status: 200, contentType: "application/json", body: JSON.stringify({ cameras: { "camera-001": cam } }) })
      );
      await page.route("**/api/live/quarantine/camera-001/frames", (route) =>
        route.fulfill({ status: 200, contentType: "application/json", body: JSON.stringify({ attacker_frame: null, real_frame: null }) })
      );
      await page.goto("/live");
      const panel = page.getByTestId("live-quarantine-soc-panel");
      await expect(panel).toBeVisible();
      await page.addStyleTag({ content: FREEZE_ANIMATIONS_CSS });
      await page.waitForTimeout(300);
      await expect(panel).toHaveScreenshot("live-quarantine-panel-mobile.png", {
        ...SNAPSHOT_OPTIONS,
      });
    });
  });
});
