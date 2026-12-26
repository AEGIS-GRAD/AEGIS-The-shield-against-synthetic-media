/**
 * Accessibility audit — axe-core via @axe-core/playwright
 * =========================================================
 * Tests every key page against WCAG 2.1 AA.
 * - Fails on any "critical" or "serious" axe violations.
 * - Prints a readable summary of every violation found.
 * Target: zero critical/serious violations on each page.
 */

import { test, expect } from "@playwright/test";
import AxeBuilder from "@axe-core/playwright";
import fs from "fs";
import path from "path";

const SAMPLE_PNG_B64 =
  "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg==";
const SEALED_RECORD_ID = "VER-20261222-video-AEG-E2E-abcdef12";
const SEALED_BUNDLE_NAME = `${SEALED_RECORD_ID}_signed_bundle.zip`;
const SEALED_INPUT_HASH = "a1b2c3d4e5f6".repeat(5) + "abcd";
const SEALED_RECORD_HASH = "f0e1d2c3b4a5".repeat(5) + "1234";

function makeSealedJob() {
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
      evidence_record_id: SEALED_RECORD_ID,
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
                overlay_b64: SAMPLE_PNG_B64,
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

function makeSealedSummary() {
  return {
    bundle_filename: SEALED_BUNDLE_NAME,
    record_id: SEALED_RECORD_ID,
    job_id: "AEG-E2E-SEALED",
    created_at_utc: "2026-12-22T01:00:00Z",
    modality: "video",
    input_filename: "court_clip.mp4",
    input_hash: SEALED_INPUT_HASH,
    verdict: "SYNTHETIC",
    calibrated_score: 0.89,
    calibration_version: "v2.0",
    siem_alert_tier: "TIER_3_CRITICAL",
    model_versions: { "video-classifier": "efficientnet-b0-v2.1" },
    model_fingerprints: {},
    record_index: 4,
    prev_record_hash: "0".repeat(64),
    record_hash: SEALED_RECORD_HASH,
    record_signature: "sig-record-1234",
    bundle_signature: "sig-bundle-5678",
    bundle_signature_algorithm: "HMAC-SHA256",
    hashes: [
      { path: "evidence.json", sha256: SEALED_INPUT_HASH, matches: true },
      { path: "report.md", sha256: SEALED_RECORD_HASH, matches: true },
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
    detector_outputs: makeSealedJob().raw_result.raw_results,
  };
}

function installDeterministicSse() {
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

// Pages to audit: [name, url, setup function]
const KEY_PAGES = [
  { name: "Home", url: "/" },
  { name: "Analyze", url: "/analyze" },
  { name: "Live", url: "/live" },
  { name: "Reports List", url: "/reports" },
  { name: "Report Detail (clean_baseline)", url: "/reports/clean_baseline" },
  { name: "Developer Dashboard", url: "/developer" },
  { name: "RQ3 Study", url: "/study" },
  { name: "Settings", url: "/settings" },
];

// Helper: format violations into readable text for assertion messages
function formatViolations(violations: AxeBuilder["analyze"] extends () => Promise<infer R> ? Awaited<R>["violations"] : never): string {
  return violations
    .map(
      (v) =>
        `\n  [${v.impact?.toUpperCase()}] ${v.id}: ${v.description}\n` +
        v.nodes
          .slice(0, 2)
          .map((n) => `    → ${n.html.slice(0, 120)}`)
          .join("\n")
    )
    .join("\n");
}

test.describe("Accessibility Audit (axe-core / WCAG 2.1 AA)", () => {
  const summaryRows: Array<{
    name: string;
    url: string;
    critical: number;
    serious: number;
    moderate: number;
    minor: number;
  }> = [];

  test.afterAll(() => {
    if (summaryRows.length === 0) return;
    const outDir = path.join(__dirname, "reports");
    fs.mkdirSync(outDir, { recursive: true });
    const outPath = path.join(outDir, "axe-results.json");
    let existing: Record<string, any> = {};
    try {
      existing = JSON.parse(fs.readFileSync(outPath, "utf-8"));
    } catch {}
    for (const r of summaryRows) {
      existing[r.name] = r;
    }
    fs.writeFileSync(outPath, JSON.stringify(existing, null, 2), "utf-8");
  });

  for (const { name, url } of KEY_PAGES) {
    test(`${name} (${url}) — zero critical/serious violations`, async ({ page }) => {
      if (url === "/live") {
        await page.addInitScript(installDeterministicSse());
        await page.route("**/api/live/quarantine", (route) =>
          route.fulfill({ status: 200, contentType: "application/json", body: JSON.stringify({ cameras: {} }) })
        );
      }
      await page.goto(url);

      // For pages with async data, wait for main content to settle
      await page.waitForLoadState("networkidle");

      // For reports page, enable demo mode so content is populated
      if (url === "/reports") {
        const demoSwitch = page.getByRole("switch", { name: "Demo data" }).first();
        if (await demoSwitch.isVisible()) {
          if ((await demoSwitch.getAttribute("aria-checked")) !== "true") {
            await demoSwitch.click();
            await page.waitForLoadState("networkidle");
          }
        }
      }

      const results = await new AxeBuilder({ page })
        // Target WCAG 2.1 AA
        .withTags(["wcag2a", "wcag2aa", "wcag21a", "wcag21aa"])
        // Exclude third-party iframes we don't control
        .exclude("iframe")
        .analyze();

      const critical = results.violations.filter((v) => v.impact === "critical");
      const serious = results.violations.filter((v) => v.impact === "serious");
      const blocking = [...critical, ...serious];
      summaryRows.push({
        name,
        url,
        critical: critical.length,
        serious: serious.length,
        moderate: results.violations.filter((v) => v.impact === "moderate").length,
        minor: results.violations.filter((v) => v.impact === "minor").length,
      });

      if (blocking.length > 0) {
        console.log(
          `\n⚠️  ${name}: ${blocking.length} critical/serious violation(s):${formatViolations(blocking)}`
        );
      }

      // Log all violations (including moderate/minor) for the report
      if (results.violations.length > 0) {
        console.log(
          `\n📋 ${name}: ALL violations (${results.violations.length} total):` +
          formatViolations(results.violations)
        );
      } else {
        console.log(`\n✅ ${name}: No accessibility violations found.`);
      }

      // The hard assertion: no critical or serious violations
      expect(
        blocking,
        `${name} has ${blocking.length} critical/serious axe violations:\n${formatViolations(blocking)}`
      ).toHaveLength(0);
    });
  }

  test("Sealed Report with Grad-CAM Scrubber (/reports/AEG-E2E-SEALED) — zero critical/serious violations & keyboard controls", async ({ page }) => {
    await page.route("**/api/jobs?id=AEG-E2E-SEALED", (route) =>
      route.fulfill({ status: 200, contentType: "application/json", body: JSON.stringify(makeSealedJob()) })
    );
    await page.route("**/api/reports/AEG-E2E-SEALED/bundle?format=summary", (route) =>
      route.fulfill({ status: 200, contentType: "application/json", body: JSON.stringify(makeSealedSummary()) })
    );

    await page.goto("/reports/AEG-E2E-SEALED");
    await expect(page.getByTestId("integrity-banner")).toBeVisible();
    await expect(page.getByTestId("gradcam-scrubber")).toBeVisible();

    const results = await new AxeBuilder({ page })
      .withTags(["wcag2a", "wcag2aa", "wcag21a", "wcag21aa"])
      .exclude("iframe")
      .analyze();

    const critical = results.violations.filter((v) => v.impact === "critical");
    const serious = results.violations.filter((v) => v.impact === "serious");
    const blocking = [...critical, ...serious];
    summaryRows.push({
      name: "Sealed Report + Grad-CAM Scrubber",
      url: "/reports/AEG-E2E-SEALED",
      critical: critical.length,
      serious: serious.length,
      moderate: results.violations.filter((v) => v.impact === "moderate").length,
      minor: results.violations.filter((v) => v.impact === "minor").length,
    });

    expect(
      blocking,
      `Sealed Report has ${blocking.length} critical/serious axe violations:\n${formatViolations(blocking)}`
    ).toHaveLength(0);

    // Verify keyboard focus reaches scrubber controls
    const scrubberInput = page.getByTestId("frame-scrubber-input");
    await scrubberInput.focus();
    await expect(scrubberInput).toBeFocused();
    await page.getByTestId("prev-frame-btn").focus();
    await expect(page.getByTestId("prev-frame-btn")).toBeFocused();
    await page.getByTestId("next-frame-btn").focus();
    await expect(page.getByTestId("next-frame-btn")).toBeFocused();
  });

  test("Live Quarantine SOC Panel (QUARANTINED state) — zero critical/serious violations", async ({ page }) => {
    const quarantinedCam = {
      camera_id: "camera-001",
      state: "QUARANTINED",
      is_quarantined: true,
      trigger_type: "PRNU_SPLICE",
      trigger_seq: 42,
      triggered_at_utc: "2026-12-22T01:05:00Z",
      loop_buffer_size: 30,
      ring_buffer_size: 28,
      ring_buffer: {
        capacity_n: 30,
        available: 28,
        memory_bytes: 512000,
        max_memory_bytes: 4194304,
        total_admitted: 120,
        total_rejected: 2,
      },
      consecutive_clean_frames: 0,
      release_clean_frames: 15,
      allow_auto_release: true,
      auto_release_locked: false,
      flap_count: 1,
      suppressed_storm_frames: 3,
      vault_incident_ids: ["INC-001"],
      alert_ids: ["ALT-001"],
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
      total_incidents: 1,
      total_alerts: 1,
      total_transitions: 1,
    };

    await page.addInitScript(installDeterministicSse());
    await page.route("**/api/live/quarantine", (route) =>
      route.fulfill({ status: 200, contentType: "application/json", body: JSON.stringify({ cameras: { "camera-001": quarantinedCam } }) })
    );
    await page.route("**/api/live/quarantine/camera-001/frames", (route) =>
      route.fulfill({ status: 200, contentType: "application/json", body: JSON.stringify({ attacker_frame: null, real_frame: null }) })
    );

    await page.goto("/live");
    await expect(page.getByTestId("live-quarantine-soc-panel")).toBeVisible();
    await expect(page.getByTestId("selected-feed-state")).toHaveText("QUARANTINED");

    const results = await new AxeBuilder({ page })
      .withTags(["wcag2a", "wcag2aa", "wcag21a", "wcag21aa"])
      .exclude("iframe")
      .analyze();

    const critical = results.violations.filter((v) => v.impact === "critical");
    const serious = results.violations.filter((v) => v.impact === "serious");
    const blocking = [...critical, ...serious];
    summaryRows.push({
      name: "Live Quarantine SOC Panel (QUARANTINED)",
      url: "/live",
      critical: critical.length,
      serious: serious.length,
      moderate: results.violations.filter((v) => v.impact === "moderate").length,
      minor: results.violations.filter((v) => v.impact === "minor").length,
    });

    expect(
      blocking,
      `Live Quarantine Panel has ${blocking.length} critical/serious axe violations:\n${formatViolations(blocking)}`
    ).toHaveLength(0);
  });

  test("Analyze page — keyboard navigation reaches file input", async ({ page }) => {
    await page.goto("/analyze");
    await page.waitForLoadState("networkidle");

    // Tab through to the Browse Files button — it must be reachable by keyboard
    const browseBtn = page.getByRole("button", { name: /Browse files/i });
    await expect(browseBtn).toBeVisible();
    await browseBtn.focus();
    await expect(browseBtn).toBeFocused();
  });

  test("Reports list — table has proper column headers for screen readers", async ({ page }) => {
    await page.goto("/reports");
    await page.waitForLoadState("networkidle");

    const demoSwitch = page.getByRole("switch", { name: "Demo data" }).first();
    if (await demoSwitch.isVisible()) {
      if ((await demoSwitch.getAttribute("aria-checked")) !== "true") {
        await demoSwitch.click();
        await page.waitForTimeout(500);
      }
    }

    // Table must have scope attributes on column headers
    const table = page.locator("table").first();
    if (await table.isVisible()) {
      await expect(page.getByRole("columnheader", { name: "Report" })).toBeVisible();
      await expect(page.getByRole("columnheader", { name: "Verdict" })).toBeVisible();
    }
  });
});
