import { test, expect } from "@playwright/test";

const SAMPLE_PNG_B64 =
  "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg==";
const RECORD_ID = "VER-20261222-video-AEG-E2E-abcdef12";
const BUNDLE_NAME = `${RECORD_ID}_signed_bundle.zip`;
const INPUT_HASH = "a1b2c3d4e5f6".repeat(5) + "abcd";
const RECORD_HASH = "f0e1d2c3b4a5".repeat(5) + "1234";

function makeSealedJob(overrides: Record<string, any> = {}) {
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
      evidence_record_id: RECORD_ID,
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
        {
          detector: "rppg",
          status: "ok",
          raw_score: 0.72,
          confidence: 0.78,
          latency_ms: 310,
          model_version: "rppg-chrom-v1",
          evidence: {
            claim: "Weak periodic pulse disruption.",
            flags: ["pulse_disruption"],
          },
        },
      ],
    },
    ...overrides,
  };
}

function makeSealedSummary(overrides: Record<string, any> = {}) {
  return {
    bundle_filename: BUNDLE_NAME,
    record_id: RECORD_ID,
    job_id: "AEG-E2E-SEALED",
    created_at_utc: "2026-12-22T01:00:00Z",
    modality: "video",
    input_filename: "court_clip.mp4",
    input_hash: INPUT_HASH,
    verdict: "SYNTHETIC",
    calibrated_score: 0.89,
    calibration_version: "v2.0",
    siem_alert_tier: "TIER_3_CRITICAL",
    model_versions: { "video-classifier": "efficientnet-b0-v2.1" },
    model_fingerprints: {},
    record_index: 4,
    prev_record_hash: "0".repeat(64),
    record_hash: RECORD_HASH,
    record_signature: "sig-record-1234",
    bundle_signature: "sig-bundle-5678",
    bundle_signature_algorithm: "HMAC-SHA256",
    hashes: [
      { path: "evidence.json", sha256: INPUT_HASH, matches: true },
      { path: "report.md", sha256: RECORD_HASH, matches: true },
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
    ...overrides,
  };
}

test.describe("Court Report Export, Grad-CAM Rendering & Failure Paths", () => {
  test("21. Sealed court report exports standalone HTML containing Grad-CAM overlays, timeline, and hash chain", async ({ page }) => {
    const job = makeSealedJob();
    const summary = makeSealedSummary();

    await page.route("**/api/jobs?id=AEG-E2E-SEALED", (route) =>
      route.fulfill({ status: 200, contentType: "application/json", body: JSON.stringify(job) })
    );
    await page.route("**/api/reports/AEG-E2E-SEALED/bundle?format=summary", (route) =>
      route.fulfill({ status: 200, contentType: "application/json", body: JSON.stringify(summary) })
    );

    await page.goto("/reports/AEG-E2E-SEALED");

    const banner = page.getByTestId("integrity-banner");
    await expect(banner).toHaveAttribute("data-integrity", "SEALED");
    await expect(banner).toContainText("SEALED IN EVIDENCE VAULT");
    await expect(page.getByTestId("sealed-chain")).toContainText(RECORD_HASH);
    await expect(page.getByTestId("verify-offline")).toContainText(BUNDLE_NAME);
    await expect(page.getByText("LIVE GRADCAM")).toBeVisible();

    const downloadPromise = page.waitForEvent("download");
    await page.getByRole("button", { name: /Export HTML/i }).click();
    const download = await downloadPromise;
    expect(download.suggestedFilename()).toBe("AEG-E2E-SEALED_forensic_report.html");

    const stream = await download.createReadStream();
    const chunks: Buffer[] = [];
    for await (const chunk of stream) {
      chunks.push(Buffer.isBuffer(chunk) ? chunk : Buffer.from(chunk));
    }
    const html = Buffer.concat(chunks).toString("utf-8");

    expect(html).toContain("SEALED IN EVIDENCE VAULT");
    expect(html).toContain(`data:image/png;base64,${SAMPLE_PNG_B64}`);
    expect(html).toContain("jawline");
    expect(html).toContain("tl-thresh");
    expect(html).toContain("print-color-adjust:exact");
    expect(html).toContain(RECORD_HASH);
    expect(html).not.toMatch(/<script/i);
  });

  test("22. Export PDF opens hidden print iframe with Grad-CAM overlays, timeline, and print-exact CSS", async ({ page }) => {
    const job = makeSealedJob();
    const summary = makeSealedSummary();

    await page.addInitScript(() => {
      (window as any).__printCalled = false;
      const origPrint = window.print;
      window.print = () => {
        (window as any).__printCalled = true;
      };
      // Guard iframe.contentWindow.print inside onload if accessible
      const obs = new MutationObserver(() => {
        const frame = document.querySelector<HTMLIFrameElement>('iframe[title="forensic-report-print"]');
        if (frame?.contentWindow && !(frame.contentWindow as any).__patchedPrint) {
          (frame.contentWindow as any).__patchedPrint = true;
          frame.contentWindow.print = () => {
            (window as any).__printCalled = true;
          };
        }
      });
      obs.observe(document.documentElement, { childList: true, subtree: true });
      void origPrint;
    });

    await page.route("**/api/jobs?id=AEG-E2E-SEALED", (route) =>
      route.fulfill({ status: 200, contentType: "application/json", body: JSON.stringify(job) })
    );
    await page.route("**/api/reports/AEG-E2E-SEALED/bundle?format=summary", (route) =>
      route.fulfill({ status: 200, contentType: "application/json", body: JSON.stringify(summary) })
    );

    await page.goto("/reports/AEG-E2E-SEALED");
    await expect(page.getByTestId("integrity-banner")).toHaveAttribute("data-integrity", "SEALED");

    await page.getByRole("button", { name: /Export PDF/i }).click();

    const frame = page.locator('iframe[title="forensic-report-print"]');
    await expect(frame).toHaveCount(1);
    const srcdoc = await frame.getAttribute("srcdoc");
    expect(srcdoc).toContain(`data:image/png;base64,${SAMPLE_PNG_B64}`);
    expect(srcdoc).toContain("tl-thresh");
    expect(srcdoc).toContain("print-color-adjust:exact");
    expect(srcdoc).toContain("jawline");
  });

  test("23. Missing heatmap artifact on a real report renders explicit empty state and never shows demo bars", async ({ page }) => {
    const job = makeSealedJob({
      id: "AEG-NO-HEATMAP",
      frame_scores: [],
      raw_result: {
        evidence_sealed: false,
        evidence_error: "vault offline during test",
        raw_results: [
          {
            detector: "video-classifier",
            status: "ok",
            raw_score: 0.48,
            confidence: 0.61,
            latency_ms: 210,
            model_version: "efficientnet-b0-v2.1",
            evidence: {
              claim: "No heatmaps generated for borderline clip.",
              flags: [],
              frame_scores: [],
              heatmaps: [],
              timeline: [],
            },
          },
        ],
      },
    });

    await page.route("**/api/jobs?id=AEG-NO-HEATMAP", (route) =>
      route.fulfill({ status: 200, contentType: "application/json", body: JSON.stringify(job) })
    );

    await page.goto("/reports/AEG-NO-HEATMAP");

    await expect(page.getByTestId("gradcam-missing")).toBeVisible();
    await expect(page.getByTestId("frame-heat-empty")).toBeVisible();
    await expect(page.getByTestId("frame-heat-bar")).toHaveCount(0);
    await expect(page.getByTestId("integrity-banner")).toHaveAttribute("data-integrity", "UNSEALED");
  });

  test("24. Detector down inside real report renders explicit failure reason on that detector card", async ({ page }) => {
    const job = makeSealedJob({
      id: "AEG-DET-DOWN",
      raw_result: {
        evidence_sealed: false,
        raw_results: [
          {
            detector: "video-classifier",
            status: "ok",
            raw_score: 0.82,
            confidence: 0.85,
            latency_ms: 350,
            model_version: "efficientnet-b0-v2.1",
            evidence: { claim: "Synthetic blending detected.", flags: ["jaw_blending"] },
          },
          {
            detector: "aasist",
            status: "error",
            error: "AASIST service unreachable (HTTP 503)",
          },
        ],
      },
    });

    await page.route("**/api/jobs?id=AEG-DET-DOWN", (route) =>
      route.fulfill({ status: 200, contentType: "application/json", body: JSON.stringify(job) })
    );

    await page.goto("/reports/AEG-DET-DOWN");

    await expect(page.getByText("Reason: AASIST service unreachable (HTTP 503)")).toBeVisible();
    await expect(page.getByText("Synthetic blending detected.", { exact: true })).toBeVisible();
  });

  test("25. Bundle export failure displays explicit error alert banner instead of broken navigation", async ({ page }) => {
    const job = makeSealedJob();
    const summary = makeSealedSummary();

    await page.route("**/api/jobs?id=AEG-E2E-SEALED", (route) =>
      route.fulfill({ status: 200, contentType: "application/json", body: JSON.stringify(job) })
    );
    await page.route("**/api/reports/AEG-E2E-SEALED/bundle?format=summary", (route) =>
      route.fulfill({ status: 200, contentType: "application/json", body: JSON.stringify(summary) })
    );
    await page.route("**/api/reports/AEG-E2E-SEALED/bundle?format=zip", (route) =>
      route.fulfill({
        status: 502,
        contentType: "application/json",
        body: JSON.stringify({ error: "vault_unreachable", detail: "Evidence vault returned HTTP 502" }),
      })
    );

    await page.goto("/reports/AEG-E2E-SEALED");
    await expect(page.getByTestId("integrity-banner")).toHaveAttribute("data-integrity", "SEALED");

    await page.getByRole("link", { name: /Signed bundle \(\.zip\)/i }).click();

    const errBanner = page.getByTestId("bundle-export-error");
    await expect(errBanner).toBeVisible();
    await expect(errBanner).toContainText("Evidence vault returned HTTP 502");
    await expect(page).toHaveURL(/\/reports\/AEG-E2E-SEALED/);
  });

  test("26. Verification mismatch flags integrity alert, disables signed bundle download, and marks mismatched hash", async ({ page }) => {
    const job = makeSealedJob();
    const brokenSummary = makeSealedSummary({
      manifest_consistent: false,
      hashes: [
        { path: "evidence.json", sha256: INPUT_HASH, matches: true },
        { path: "report.md", sha256: RECORD_HASH, matches: false },
      ],
    });

    await page.route("**/api/jobs?id=AEG-E2E-SEALED", (route) =>
      route.fulfill({ status: 200, contentType: "application/json", body: JSON.stringify(job) })
    );
    await page.route("**/api/reports/AEG-E2E-SEALED/bundle?format=summary", (route) =>
      route.fulfill({ status: 200, contentType: "application/json", body: JSON.stringify(brokenSummary) })
    );

    await page.goto("/reports/AEG-E2E-SEALED");

    const banner = page.getByTestId("integrity-banner");
    await expect(banner).toHaveAttribute("data-integrity", "SEALED_UNAVAILABLE");
    await expect(banner).toContainText("BUNDLE CHECKSUM MISMATCH");
    await expect(page.getByRole("button", { name: /Signed bundle unavailable/i })).toBeDisabled();
    await expect(page.getByTestId("sealed-chain")).toContainText("✗ report.md");
  });
});
