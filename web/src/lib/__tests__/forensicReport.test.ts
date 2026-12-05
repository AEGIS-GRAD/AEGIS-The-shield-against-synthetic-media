// @vitest-environment node
import { describe, it, expect } from "vitest";
import fs from "fs";
import path from "path";
import { summarizeEvidenceBundle } from "@/lib/evidenceBundle";
import {
  buildForensicReport,
  escapeHtml,
  renderForensicReportHtml,
  sealedRecordId,
  VERIFY_COMMAND,
  type SealedEvidenceSummary,
} from "@/lib/forensicReport";
import { REAL_SYNTHETIC_JOB } from "@/test/fixtures/orchestrator";

const RECORD_ID = "VER-20261205-video-AEG-SEAL-72ad27e6";
const NOW = new Date("2026-12-06T10:00:00Z");
const sealed: SealedEvidenceSummary = summarizeEvidenceBundle(
  fs.readFileSync(path.join(__dirname, "../../test/fixtures/sealed_bundle.zip")),
  `${RECORD_ID}_signed_bundle.zip`
);

const sealedJob = {
  id: "AEG-SEALED-0001",
  file: "sample-video.mp4",
  verdict: "synthetic",
  is_demo: false,
  raw_result: { evidence_sealed: true, evidence_record_id: RECORD_ID },
};

describe("sealedRecordId", () => {
  it("returns the record id only for real, sealed jobs", () => {
    expect(sealedRecordId(sealedJob)).toBe(RECORD_ID);
    expect(sealedRecordId({ ...sealedJob, is_demo: true })).toBeNull();
    expect(sealedRecordId({ ...sealedJob, raw_result: { evidence_sealed: false, evidence_record_id: RECORD_ID } })).toBeNull();
    expect(sealedRecordId({ id: "x", is_demo: false })).toBeNull();
    expect(sealedRecordId(null)).toBeNull();
  });
});

describe("buildForensicReport", () => {
  it("labels demo data as DEMO and never attaches a hash chain", () => {
    const r = buildForensicReport({ ...REAL_SYNTHETIC_JOB, is_demo: true }, sealed, { now: NOW });
    expect(r.integrity.status).toBe("DEMO");
    expect(r.chain).toBeNull();
    expect(r.timestamp.status).toBe("NONE");
  });

  it("marks a real but unsealed verdict as UNSEALED and surfaces the vault error", () => {
    const r = buildForensicReport(
      { ...REAL_SYNTHETIC_JOB, raw_result: { evidence_sealed: false, evidence_error: "Evidence could not be sealed: disk full" } },
      null,
      { now: NOW }
    );
    expect(r.integrity.status).toBe("UNSEALED");
    expect(r.integrity.detail).toContain("disk full");
    expect(r.chain).toBeNull();
    // Falls back to the stored job for display data.
    expect(r.debate).toHaveLength(REAL_SYNTHETIC_JOB.debate_transcript.length);
    expect(r.timeline.scores).toEqual(REAL_SYNTHETIC_JOB.frame_scores);
    expect(r.timeline.flaggedFrames).toEqual([2, 3, 4]);
  });

  it("renders the full evidence package from the signed bundle when sealed", () => {
    const r = buildForensicReport(sealedJob, sealed, { now: NOW });
    expect(r.integrity.status).toBe("SEALED");
    expect(r.verdict).toMatchObject({ label: "SYNTHETIC", score: 0.8312, siemTier: "P1_CRITICAL" });
    expect(r.claims.map((c) => c.detector)).toEqual(["video-classifier", "rppg", "aasist"]);
    expect(r.claims[2].status).toBe("not_applicable");
    expect(r.gradcam.map((g) => g.frameIndex)).toEqual([2, 3, 4, 5, 7]); // p >= 0.35 only
    expect(r.timeline).toMatchObject({ flaggedFrames: [2, 3, 4, 7], flaggedRange: "frames 20-70" });
    expect(r.debate.map((d) => d.speaker)).toEqual(["claims", "cross_examination", "adjudication"]);
    expect(r.narrative.crossExam[0]).toMatch(/^\[MEDIUM\] rppg: rPPG quality/);
    expect(r.chain).toMatchObject({
      inputHash: sealed.input_hash,
      recordHash: sealed.record_hash,
      manifestConsistent: true,
      transcriptHash: "3b1f".repeat(16),
    });
    expect(r.timestamp).toMatchObject({ status: "SELF_ASSERTED", createdAt: sealed.created_at_utc });
  });

  it("ignores a bundle that belongs to a different record", () => {
    const r = buildForensicReport(sealedJob, { ...sealed, record_id: "VER-other" }, { now: NOW });
    expect(r.integrity.status).toBe("SEALED_PENDING");
    expect(r.chain).toBeNull();
  });

  it("reports SEALED_UNAVAILABLE when the bundle cannot be fetched or is inconsistent", () => {
    expect(buildForensicReport(sealedJob, null, { sealedError: true }).integrity.status).toBe("SEALED_UNAVAILABLE");
    const broken = { ...sealed, manifest_consistent: false };
    expect(buildForensicReport(sealedJob, broken).integrity.title).toMatch(/CHECKSUM MISMATCH/);
  });

  it("reports Ed25519 / RFC 3161 timestamp status from seal.json", () => {
    const tsa = { ...sealed, seal: { present: true, alg: "Ed25519", kid: "k1", has_tsa_token: true } };
    expect(buildForensicReport(sealedJob, tsa).timestamp.status).toBe("TSA_TOKEN");
    const sealOnly = { ...sealed, seal: { present: true, alg: "Ed25519", kid: "k1", has_tsa_token: false } };
    expect(buildForensicReport(sealedJob, sealOnly).timestamp.status).toBe("SEAL_ONLY");
  });

  it("drops non-base64 heatmap payloads", () => {
    const job = {
      is_demo: false,
      raw_results: [
        {
          detector: "video-classifier",
          evidence: { frame_evidence: [{ frame_index: 0, fake_score: 0.9, heatmap_b64: '"><script>alert(1)</script>' }] },
        },
      ],
    };
    expect(buildForensicReport(job).gradcam).toEqual([]);
  });
});

describe("renderForensicReportHtml", () => {
  it("embeds the verify-offline instruction and chain for a sealed report", () => {
    const bundle = `${RECORD_ID}_signed_bundle.zip`;
    const html = renderForensicReportHtml(buildForensicReport(sealedJob, sealed, { now: NOW }), bundle);
    expect(html.startsWith("<!doctype html>")).toBe(true);
    expect(html).toContain("SEALED IN EVIDENCE VAULT");
    expect(html).toContain(escapeHtml(VERIFY_COMMAND(bundle)));
    expect(html).toContain(sealed.record_hash);
    expect(html).toContain("data:image/png;base64,");
    expect(html).not.toContain('class="wm"');
    expect(html).not.toMatch(/<script/i);
  });

  it("watermarks demo reports and omits the verify section", () => {
    const html = renderForensicReportHtml(buildForensicReport({ ...REAL_SYNTHETIC_JOB, is_demo: true }), "x.zip");
    expect(html).toContain("DEMO — NOT EVIDENCE");
    expect(html).not.toContain("Verify offline");
    expect(html).toContain("No hash chain.");
  });

  it("escapes untrusted text from detector claims", () => {
    const job = { is_demo: false, raw_results: [{ detector: "x", evidence: { claim: "<img src=x onerror=alert(1)>" } }] };
    const html = renderForensicReportHtml(buildForensicReport(job));
    expect(html).not.toContain("<img src=x");
    expect(html).toContain("&lt;img src=x onerror=alert(1)&gt;");
    expect(escapeHtml(`a&<>"'`)).toBe("a&amp;&lt;&gt;&quot;&#39;");
  });
});
