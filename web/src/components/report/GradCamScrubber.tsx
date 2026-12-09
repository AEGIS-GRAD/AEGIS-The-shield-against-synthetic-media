"use client";

import React, { useMemo, useState, useEffect, useCallback } from "react";
import {
  ChevronLeft,
  ChevronRight,
  Eye,
  EyeOff,
  Flame,
  ShieldCheck,
  AlertTriangle,
} from "lucide-react";
import { cn } from "@/lib/utils";

export interface HeatmapArtifact {
  frame_index: number;
  orig_frame_index: number;
  timestamp_sec: number;
  fake_score: number;
  region: string;
  crop_bbox?: number[];
  overlay_b64: string;
  sha256?: string;
}

export interface TimelinePoint {
  frame_index: number;
  orig_frame_index: number;
  timestamp_sec: number;
  fake_score: number;
  is_flagged: boolean;
}

export interface GradCamArtifacts {
  heatmaps: HeatmapArtifact[];
  timeline: TimelinePoint[];
  claim: string | null;
  flaggedRange: string | null;
  dominantRegion: string | null;
  artifactHashes: Record<string, string>;
}

export interface GradCamScrubberProps {
  artifacts?: GradCamArtifacts | null;
  loading?: boolean;
  className?: string;
}

const VIRTUAL_WINDOW_SIZE = 12;

export function extractGradCamArtifacts(job: any): GradCamArtifacts {
  if (!job) {
    return {
      heatmaps: [],
      timeline: [],
      claim: null,
      flaggedRange: null,
      dominantRegion: null,
      artifactHashes: {},
    };
  }

  const rawResults: any[] = Array.isArray(job?.raw_result?.raw_results)
    ? job.raw_result.raw_results
    : [];
  const videoEntry = rawResults.find(
    (r) =>
      r?.detector === "video-classifier" ||
      r?.detector === "video_classifier"
  );

  const evidence =
    videoEntry?.evidence ||
    job?.evidence ||
    job?.results?.video?.evidence ||
    {};

  const heatmaps: HeatmapArtifact[] = Array.isArray(evidence?.heatmaps)
    ? evidence.heatmaps
    : [];

  let timeline: TimelinePoint[] = Array.isArray(evidence?.timeline)
    ? evidence.timeline
    : [];

  if (timeline.length === 0) {
    const scores: number[] = Array.isArray(evidence?.frame_scores)
      ? evidence.frame_scores
      : Array.isArray(job?.results?.video?.frame_scores)
        ? job.results.video.frame_scores
        : Array.isArray(job?.frame_scores)
          ? job.frame_scores
          : [];
    timeline = scores.map((s, idx) => {
      const score = Number.isFinite(Number(s)) ? Number(s) : 0;
      return {
        frame_index: idx,
        orig_frame_index: idx * 10,
        timestamp_sec: Number((idx * 0.333).toFixed(3)),
        fake_score: score,
        is_flagged: score >= 0.65,
      };
    });
  }

  return {
    heatmaps,
    timeline,
    claim: evidence?.claim || job?.results?.video?.claim || null,
    flaggedRange:
      evidence?.flagged_range || job?.results?.video?.flagged_range || null,
    dominantRegion: evidence?.dominant_region || null,
    artifactHashes: evidence?.artifact_hashes || {},
  };
}

export function findHighestSuspicionIndex(timeline: TimelinePoint[]): number {
  if (!timeline || timeline.length === 0) return 0;

  let bestWindowStart = 0;
  let bestWindowSum = -1;
  let peakIdx = 0;
  let peakScore = -1;

  for (let i = 0; i < timeline.length; i++) {
    const s = timeline[i]!.fake_score;
    if (s > peakScore) {
      peakScore = s;
      peakIdx = i;
    }
    if (timeline[i]!.is_flagged) {
      let j = i;
      let sum = 0;
      while (j < timeline.length && timeline[j]!.is_flagged) {
        sum += timeline[j]!.fake_score;
        j++;
      }
      if (sum > bestWindowSum) {
        bestWindowSum = sum;
        // Pick the highest-scoring frame inside the strongest contiguous flagged window
        let winPeak = i;
        for (let k = i; k < j; k++) {
          if (timeline[k]!.fake_score > timeline[winPeak]!.fake_score) {
            winPeak = k;
          }
        }
        bestWindowStart = winPeak;
      }
      i = j - 1;
    }
  }

  return bestWindowSum >= 0 ? bestWindowStart : peakIdx;
}

export function GradCamScrubber({
  artifacts,
  loading = false,
  className,
}: GradCamScrubberProps) {
  const timeline = artifacts?.timeline ?? [];
  const heatmaps = artifacts?.heatmaps ?? [];

  const heatmapByFrame = useMemo(() => {
    const map = new Map<number, HeatmapArtifact>();
    for (const hm of heatmaps) {
      map.set(hm.frame_index, hm);
    }
    return map;
  }, [heatmaps]);

  const peakIndex = useMemo(
    () => findHighestSuspicionIndex(timeline),
    [timeline]
  );

  const [activeIdx, setActiveIdx] = useState<number>(0);
  const [overlayVisible, setOverlayVisible] = useState<boolean>(true);
  const [opacity, setOpacity] = useState<number>(75);

  useEffect(() => {
    if (timeline.length > 0) {
      setActiveIdx(peakIndex);
    } else {
      setActiveIdx(0);
    }
  }, [timeline.length, peakIndex]);

  const clampIdx = useCallback(
    (idx: number) => Math.max(0, Math.min(Math.max(0, timeline.length - 1), idx)),
    [timeline.length]
  );

  const handleJumpPeak = useCallback(() => {
    setActiveIdx(peakIndex);
  }, [peakIndex]);

  const handleKeyDown = useCallback(
    (e: React.KeyboardEvent<HTMLDivElement>) => {
      if (timeline.length === 0) return;
      switch (e.key) {
        case "ArrowLeft":
          e.preventDefault();
          setActiveIdx((prev) => clampIdx(prev - 1));
          break;
        case "ArrowRight":
          e.preventDefault();
          setActiveIdx((prev) => clampIdx(prev + 1));
          break;
        case "PageDown":
          e.preventDefault();
          setActiveIdx((prev) => clampIdx(prev - 10));
          break;
        case "PageUp":
          e.preventDefault();
          setActiveIdx((prev) => clampIdx(prev + 10));
          break;
        case "Home":
          e.preventDefault();
          setActiveIdx(0);
          break;
        case "End":
          e.preventDefault();
          setActiveIdx(timeline.length - 1);
          break;
        case "o":
        case "O":
          e.preventDefault();
          setOverlayVisible((v) => !v);
          break;
        case "[":
          e.preventDefault();
          setOpacity((o) => Math.max(0, o - 10));
          break;
        case "]":
          e.preventDefault();
          setOpacity((o) => Math.min(100, o + 10));
          break;
      }
    },
    [timeline.length, clampIdx]
  );

  const virtualWindow = useMemo(() => {
    const total = timeline.length;
    if (total === 0) return { start: 0, end: 0, items: [] as TimelinePoint[] };
    const half = Math.floor(VIRTUAL_WINDOW_SIZE / 2);
    const start = Math.max(
      0,
      Math.min(activeIdx - half, Math.max(0, total - VIRTUAL_WINDOW_SIZE))
    );
    const end = Math.min(total, start + VIRTUAL_WINDOW_SIZE);
    return {
      start,
      end,
      items: timeline.slice(start, end),
    };
  }, [timeline, activeIdx]);

  if (loading) {
    return (
      <div
        data-testid="gradcam-loading"
        aria-busy="true"
        className={cn(
          "mt-4 space-y-3 rounded-xl border border-border bg-card/50 p-4 animate-pulse",
          className
        )}
      >
        <div className="h-4 w-48 rounded bg-muted" />
        <div className="aspect-video w-full rounded-lg bg-muted" />
        <div className="h-8 w-full rounded bg-muted" />
      </div>
    );
  }

  if (timeline.length === 0 && heatmaps.length === 0) {
    return (
      <div
        data-testid="gradcam-missing"
        className={cn(
          "mt-4 flex items-center gap-3 rounded-xl border border-dashed border-border bg-muted/20 p-4 text-xs text-muted-foreground",
          className
        )}
      >
        <AlertTriangle className="size-4 shrink-0 text-amber-500" />
        <span>
          No Grad-CAM overlay or per-frame timeline artifacts were recorded for
          this verification job.
        </span>
      </div>
    );
  }

  const activePoint = timeline[activeIdx] || timeline[0]!;
  const activeHeatmap =
    heatmapByFrame.get(activePoint.frame_index) ||
    heatmaps.find((h) => h.orig_frame_index === activePoint.orig_frame_index) ||
    null;

  const flaggedCount = timeline.filter((t) => t.is_flagged).length;
  const effectiveOpacity = overlayVisible ? opacity / 100 : 0;
  const activeRegion =
    activeHeatmap?.region || artifacts?.dominantRegion || "face region";

  const frameClaimText = activePoint.is_flagged
    ? `Frame ${activePoint.orig_frame_index} (${activePoint.timestamp_sec}s): ${(
        activePoint.fake_score * 100
      ).toFixed(0)}% synthetic around ${activeRegion}.${
        artifacts?.claim ? ` ${artifacts.claim}` : ""
      }`
    : `Frame ${activePoint.orig_frame_index} (${activePoint.timestamp_sec}s): ${(
        activePoint.fake_score * 100
      ).toFixed(0)}% suspicion score (${
        activePoint.fake_score >= 0.35 ? "borderline" : "within authentic range"
      }).`;

  return (
    <div
      data-testid="gradcam-scrubber"
      tabIndex={0}
      onKeyDown={handleKeyDown}
      aria-label="Interactive Grad-CAM heatmap and frame-timeline scrubber"
      className={cn(
        "mt-4 space-y-4 rounded-xl border border-border bg-card p-4 focus:outline-none focus-visible:ring-2 focus-visible:ring-accent",
        className
      )}
    >
      {/* Header & Controls */}
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div className="flex flex-wrap items-center gap-2">
          <span className="text-xs font-semibold uppercase tracking-wider text-foreground">
            Interactive Grad-CAM &amp; Frame Scrubber
          </span>
          <span className="rounded bg-secondary px-2 py-0.5 font-mono text-[11px] text-foreground">
            Frame #{activePoint.orig_frame_index} · {activePoint.timestamp_sec}s
          </span>
          <span
            className={cn(
              "rounded px-2 py-0.5 font-mono text-[11px] font-semibold",
              activePoint.is_flagged
                ? "bg-synthetic/15 text-synthetic-ink"
                : activePoint.fake_score >= 0.35
                  ? "bg-inconclusive/20 text-inconclusive-ink"
                  : "bg-emerald-500/15 text-emerald-700 dark:text-emerald-300"
            )}
          >
            {(activePoint.fake_score * 100).toFixed(0)}% synthetic
          </span>
          {flaggedCount > 0 && (
            <span className="rounded border border-synthetic/30 bg-synthetic/10 px-2 py-0.5 font-mono text-[10px] text-synthetic-ink">
              {flaggedCount} flagged
            </span>
          )}
        </div>

        <div className="flex flex-wrap items-center gap-2">
          <button
            type="button"
            onClick={handleJumpPeak}
            data-testid="jump-peak-btn"
            className="inline-flex items-center gap-1 rounded-md border border-synthetic/40 bg-synthetic/10 px-2.5 py-1 text-xs font-medium text-synthetic-ink hover:bg-synthetic/20 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-accent"
          >
            <Flame className="size-3.5" />
            Jump to peak window
          </button>

          <button
            type="button"
            onClick={() => setOverlayVisible((v) => !v)}
            aria-pressed={overlayVisible}
            data-testid="toggle-overlay-btn"
            className="inline-flex items-center gap-1 rounded-md border border-border bg-secondary px-2.5 py-1 text-xs font-medium hover:bg-secondary/80 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-accent"
          >
            {overlayVisible ? (
              <>
                <Eye className="size-3.5" />
                Hide overlay
              </>
            ) : (
              <>
                <EyeOff className="size-3.5" />
                Show overlay
              </>
            )}
          </button>
        </div>
      </div>

      {/* Overlay Viewer */}
      <div className="relative overflow-hidden rounded-lg border border-border bg-slate-950">
        {activeHeatmap ? (
          <div className="relative flex aspect-video w-full items-center justify-center">
            <img
              data-testid="gradcam-overlay-img"
              src={`data:image/png;base64,${activeHeatmap.overlay_b64}`}
              alt={`Grad-CAM heatmap overlay for frame ${activePoint.orig_frame_index} (${activeRegion})`}
              className="h-full w-full object-contain transition-opacity duration-150"
              style={{ opacity: effectiveOpacity }}
            />
            <div className="pointer-events-none absolute left-3 top-3 flex flex-wrap items-center gap-1.5">
              <span className="rounded bg-black/75 px-2 py-0.5 font-mono text-[11px] text-white">
                Region: {activeHeatmap.region}
              </span>
              {activeHeatmap.sha256 && (
                <span className="inline-flex items-center gap-1 rounded bg-black/75 px-2 py-0.5 font-mono text-[10px] text-emerald-300">
                  <ShieldCheck className="size-3" />
                  sha256:{activeHeatmap.sha256.slice(0, 10)}
                </span>
              )}
            </div>
          </div>
        ) : (
          <div
            data-testid="gradcam-frame-no-overlay"
            className="flex aspect-video w-full flex-col items-center justify-center p-6 text-center text-slate-300"
          >
            <p className="font-mono text-xs font-semibold">
              Frame #{activePoint.orig_frame_index} ({activePoint.timestamp_sec}s)
            </p>
            <p className="mt-1 max-w-md text-xs text-slate-400">
              No Grad-CAM overlay image generated for this frame (only top-K
              suspicious frames store original-resolution PNG overlays).
            </p>
          </div>
        )}
      </div>

      {/* Opacity & Step Controls */}
      <div className="flex flex-wrap items-center justify-between gap-4">
        <div className="flex items-center gap-2">
          <button
            type="button"
            onClick={() => setActiveIdx((p) => clampIdx(p - 1))}
            disabled={activeIdx <= 0}
            aria-label="Previous frame"
            data-testid="prev-frame-btn"
            className="inline-flex items-center gap-1 rounded border border-border bg-secondary px-2 py-1 text-xs disabled:opacity-40"
          >
            <ChevronLeft className="size-3.5" />
            Prev
          </button>
          <span className="font-mono text-xs text-muted-foreground">
            {activeIdx + 1} / {timeline.length}
          </span>
          <button
            type="button"
            onClick={() => setActiveIdx((p) => clampIdx(p + 1))}
            disabled={activeIdx >= timeline.length - 1}
            aria-label="Next frame"
            data-testid="next-frame-btn"
            className="inline-flex items-center gap-1 rounded border border-border bg-secondary px-2 py-1 text-xs disabled:opacity-40"
          >
            Next
            <ChevronRight className="size-3.5" />
          </button>
        </div>

        <label className="flex items-center gap-2 text-xs text-muted-foreground">
          <span>Overlay opacity ({opacity}%)</span>
          <input
            type="range"
            min={0}
            max={100}
            step={5}
            value={opacity}
            onChange={(e) => setOpacity(Number(e.target.value))}
            aria-label="Grad-CAM overlay opacity"
            data-testid="opacity-slider"
            className="w-28 accent-[var(--color-accent)]"
          />
        </label>
      </div>

      {/* Bound Scrubber Slider + Clickable Timeline */}
      <div className="space-y-2">
        <input
          type="range"
          min={0}
          max={Math.max(0, timeline.length - 1)}
          value={activeIdx}
          onChange={(e) => setActiveIdx(Number(e.target.value))}
          aria-label="Timeline frame scrubber"
          aria-valuemin={0}
          aria-valuemax={Math.max(0, timeline.length - 1)}
          aria-valuenow={activeIdx}
          aria-valuetext={`Frame ${activePoint.orig_frame_index}, ${activePoint.timestamp_sec}s, ${(
            activePoint.fake_score * 100
          ).toFixed(0)}% synthetic`}
          data-testid="frame-scrubber-input"
          className="w-full accent-[var(--color-accent)]"
        />

        <div
          className="flex h-10 items-end gap-px overflow-hidden rounded border border-border bg-muted/30 px-1 py-1"
          role="group"
          aria-label="Frame suspicion bars"
        >
          {timeline.map((pt, i) => {
            const clamped = Math.max(0, Math.min(1, pt.fake_score));
            const isSelected = i === activeIdx;
            return (
              <button
                key={pt.frame_index}
                type="button"
                onClick={() => setActiveIdx(i)}
                data-testid="scrubber-bar"
                title={`Frame ${pt.orig_frame_index}: ${(clamped * 100).toFixed(0)}%`}
                aria-label={`Jump to frame ${pt.orig_frame_index}`}
                className={cn(
                  "flex-1 rounded-sm transition-all cursor-pointer",
                  pt.is_flagged
                    ? "bg-synthetic"
                    : clamped >= 0.35
                      ? "bg-inconclusive"
                      : "bg-emerald-500/70",
                  isSelected && "ring-2 ring-foreground"
                )}
                style={{ height: `${Math.max(10, clamped * 100)}%` }}
              />
            );
          })}
        </div>
      </div>

      {/* Windowed Virtualized Thumbnail Strip (handles 100+ flagged frames smoothly) */}
      <div className="space-y-1.5">
        <div className="flex items-center justify-between text-[11px] text-muted-foreground">
          <span>
            Virtualized frame strip (showing {virtualWindow.start + 1}–
            {virtualWindow.end} of {timeline.length})
          </span>
          <span className="font-mono">
            Keys: ←/→ step · Home/End · O overlay · [/] opacity
          </span>
        </div>

        <div className="grid grid-cols-4 sm:grid-cols-6 gap-1.5">
          {virtualWindow.items.map((pt, offset) => {
            const realIdx = virtualWindow.start + offset;
            const hm = heatmapByFrame.get(pt.frame_index);
            const isSelected = realIdx === activeIdx;
            return (
              <button
                key={pt.frame_index}
                type="button"
                onClick={() => setActiveIdx(realIdx)}
                data-testid="virtual-thumb"
                className={cn(
                  "flex flex-col items-start rounded border p-1.5 text-left transition-colors",
                  isSelected
                    ? "border-accent bg-accent-soft"
                    : "border-border bg-secondary/40 hover:bg-secondary"
                )}
              >
                <div className="flex w-full items-center justify-between font-mono text-[10px]">
                  <span>#{pt.orig_frame_index}</span>
                  <span
                    className={cn(
                      "font-semibold",
                      pt.is_flagged
                        ? "text-synthetic-ink"
                        : "text-muted-foreground"
                    )}
                  >
                    {(pt.fake_score * 100).toFixed(0)}%
                  </span>
                </div>
                {hm ? (
                  <img
                    src={`data:image/png;base64,${hm.overlay_b64}`}
                    alt={`Thumbnail frame ${pt.orig_frame_index}`}
                    className="mt-1 h-8 w-full rounded object-cover"
                  />
                ) : (
                  <div className="mt-1 flex h-8 w-full items-center justify-center rounded bg-muted/50 font-mono text-[9px] text-muted-foreground">
                    {pt.is_flagged ? "FLAGGED" : "CLEAN"}
                  </div>
                )}
              </button>
            );
          })}
        </div>
      </div>

      {/* Per-Frame Claim Text */}
      <p
        data-testid="frame-claim-text"
        className="border-l-2 border-accent pl-3 text-xs leading-relaxed text-foreground/90 italic"
      >
        {frameClaimText}
      </p>
    </div>
  );
}
