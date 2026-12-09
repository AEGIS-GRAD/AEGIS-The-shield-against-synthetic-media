import { describe, it, expect } from "vitest";
import { render, screen, fireEvent } from "@testing-library/react";
import {
  GradCamScrubber,
  extractGradCamArtifacts,
  type GradCamArtifacts,
} from "../GradCamScrubber";

const SAMPLE_PNG_B64 =
  "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg==";

function makeArtifacts(numFrames: number, peakAt = 4): GradCamArtifacts {
  const timeline = Array.from({ length: numFrames }, (_, i) => {
    const score = i === peakAt ? 0.94 : i >= 2 && i <= 6 ? 0.78 : 0.22;
    return {
      frame_index: i,
      orig_frame_index: i * 10,
      timestamp_sec: Number((i * 0.333).toFixed(3)),
      fake_score: score,
      is_flagged: score >= 0.65,
    };
  });

  const heatmaps = [
    {
      frame_index: peakAt,
      orig_frame_index: peakAt * 10,
      timestamp_sec: Number((peakAt * 0.333).toFixed(3)),
      fake_score: 0.94,
      region: "jaw/mouth",
      crop_bbox: [10, 10, 120, 120],
      overlay_b64: SAMPLE_PNG_B64,
      sha256: "abcdef1234567890abcdef1234567890abcdef1234567890abcdef1234567890",
    },
  ];

  return {
    heatmaps,
    timeline,
    claim: "Blending artifacts detected around jaw/mouth in frames 20-60.",
    flaggedRange: "frames 20-60",
    dominantRegion: "jaw/mouth",
    artifactHashes: {
      timeline_sha256: "tlhash123",
      heatmaps_sha256: "hmhash456",
    },
  };
}

describe("GradCamScrubber (Week 1 Dev Task 2)", () => {
  it("renders loading skeleton when loading=true", () => {
    render(<GradCamScrubber loading={true} artifacts={null} />);
    expect(screen.getByTestId("gradcam-loading")).toBeInTheDocument();
  });

  it("renders missing-artifact state when both heatmaps and timeline are empty", () => {
    render(
      <GradCamScrubber
        artifacts={{
          heatmaps: [],
          timeline: [],
          claim: null,
          flaggedRange: null,
          dominantRegion: null,
          artifactHashes: {},
        }}
      />
    );
    expect(screen.getByTestId("gradcam-missing")).toBeInTheDocument();
  });

  it("jumps to highest-suspicion window by default and displays overlay, region, sha256, and claim", () => {
    const artifacts = makeArtifacts(10, 4);
    render(<GradCamScrubber artifacts={artifacts} />);

    const img = screen.getByTestId("gradcam-overlay-img");
    expect(img).toHaveAttribute(
      "src",
      `data:image/png;base64,${SAMPLE_PNG_B64}`
    );
    expect(screen.getByText(/Region: jaw\/mouth/i)).toBeInTheDocument();
    expect(screen.getByText(/sha256:abcdef1234/i)).toBeInTheDocument();
    expect(screen.getByTestId("frame-claim-text")).toHaveTextContent(
      /Frame 40 .* 94% synthetic around jaw\/mouth/i
    );
  });

  it("toggles overlay visibility and adjusts opacity slider", () => {
    const artifacts = makeArtifacts(8, 3);
    render(<GradCamScrubber artifacts={artifacts} />);

    const img = screen.getByTestId("gradcam-overlay-img");
    expect(img).toHaveStyle({ opacity: "0.75" });

    fireEvent.change(screen.getByTestId("opacity-slider"), {
      target: { value: "40" },
    });
    expect(img).toHaveStyle({ opacity: "0.4" });

    fireEvent.click(screen.getByTestId("toggle-overlay-btn"));
    expect(img).toHaveStyle({ opacity: "0" });
  });

  it("supports scrubber dragging, Prev/Next buttons, Jump to Peak, and keyboard navigation", () => {
    const artifacts = makeArtifacts(10, 4);
    render(<GradCamScrubber artifacts={artifacts} />);

    const scrubber = screen.getByTestId("frame-scrubber-input");
    fireEvent.change(scrubber, { target: { value: "0" } });
    expect(screen.getByTestId("frame-claim-text")).toHaveTextContent(/Frame 0/i);
    expect(screen.getByTestId("frame-claim-text")).toHaveTextContent(/within authentic range/i);
    expect(screen.getByTestId("gradcam-frame-no-overlay")).toBeInTheDocument();

    const container = screen.getByTestId("gradcam-scrubber");
    fireEvent.keyDown(container, { key: "ArrowRight" });
    expect(screen.getByTestId("frame-claim-text")).toHaveTextContent(/Frame 10/i);

    fireEvent.click(screen.getByTestId("jump-peak-btn"));
    expect(screen.getByTestId("frame-claim-text")).toHaveTextContent(/Frame 40/i);
    expect(screen.getByTestId("frame-claim-text")).toHaveTextContent(/94% synthetic/i);
  });

  it("virtualizes thumbnail strip for clips with 100+ flagged frames", () => {
    const timeline = Array.from({ length: 150 }, (_, i) => ({
      frame_index: i,
      orig_frame_index: i * 5,
      timestamp_sec: Number((i * 0.167).toFixed(3)),
      fake_score: i === 75 ? 0.99 : 0.82,
      is_flagged: true,
    }));

    render(
      <GradCamScrubber
        artifacts={{
          heatmaps: [],
          timeline,
          claim: "Sustained manipulation across 150 sampled frames.",
          flaggedRange: "frames 0-745",
          dominantRegion: "jaw/mouth",
          artifactHashes: {},
        }}
      />
    );

    // Must render only the virtualized window (12 thumbnails), NOT 150 DOM nodes
    const thumbs = screen.getAllByTestId("virtual-thumb");
    expect(thumbs.length).toBeLessThanOrEqual(12);
    expect(screen.getByText(/of 150/i)).toBeInTheDocument();
  });

  it("extracts artifacts cleanly from orchestrator job payloads", () => {
    const job = {
      raw_result: {
        raw_results: [
          {
            detector: "video-classifier",
            evidence: {
              claim: "Test claim",
              flagged_range: "frames 10-30",
              dominant_region: "eyes/forehead",
              heatmaps: [
                {
                  frame_index: 1,
                  orig_frame_index: 10,
                  timestamp_sec: 0.33,
                  fake_score: 0.88,
                  region: "eyes/forehead",
                  overlay_b64: SAMPLE_PNG_B64,
                  sha256: "abc123",
                },
              ],
              timeline: [
                {
                  frame_index: 1,
                  orig_frame_index: 10,
                  timestamp_sec: 0.33,
                  fake_score: 0.88,
                  is_flagged: true,
                },
              ],
              artifact_hashes: { timeline_sha256: "t1" },
            },
          },
        ],
      },
    };
    const extracted = extractGradCamArtifacts(job);
    expect(extracted.heatmaps).toHaveLength(1);
    expect(extracted.timeline).toHaveLength(1);
    expect(extracted.dominantRegion).toBe("eyes/forehead");
    expect(extracted.artifactHashes.timeline_sha256).toBe("t1");
  });
});
