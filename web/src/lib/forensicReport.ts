/**
 * Court-admissible forensic report model + standalone HTML renderer.
 *
 * Pure and client-safe. `buildForensicReport` turns a stored job (the orchestrator
 * response persisted by /api/jobs) plus, when available, the summary of the SIGNED
 * evidence bundle (parsed server-side from the vault export) into one report model.
 *
 * Integrity rules (CLAUDE.md "three verdict states"):
 *   - Demo/fixture data is always labelled DEMO and never carries a hash chain.
 *   - A real verdict that was not sealed in the vault is UNSEALED: it is shown, but
 *     marked as not court-usable, and no hashes are invented for it.
 *   - Only values read from the signed bundle populate the SHA-256 chain.
 */

export type IntegrityStatus = "SEALED" | "SEALED_PENDING" | "SEALED_UNAVAILABLE" | "UNSEALED" | "DEMO";
export type TimestampStatus = "TSA_TOKEN" | "SEAL_ONLY" | "SELF_ASSERTED" | "NONE";

/** Summary of the signed bundle, produced server-side by `summarizeEvidenceBundle`. */
export interface SealedEvidenceSummary {
  bundle_filename: string;
  record_id: string;
  job_id: string;
  created_at_utc: string;
  modality: string;
  input_filename: string;
  input_hash: string;
  verdict: string;
  calibrated_score: number | null;
  calibration_version: string;
  siem_alert_tier: string;
  model_versions: Record<string, string>;
  model_fingerprints: Record<string, string>;
  record_index: number | null;
  prev_record_hash: string;
  record_hash: string;
  record_signature: string;
  bundle_signature: string;
  bundle_signature_algorithm: string;
  /** Each line of hashes.sha256, re-hashed by the web server against the bundle bytes. */
  hashes: { path: string; sha256: string; matches: boolean }[];
  manifest_consistent: boolean;
  seal: { present: boolean; alg?: string; kid?: string; node_id?: string; has_tsa_token: boolean };
  judge_transcript: Record<string, any>;
  detector_outputs: Record<string, any>[];
}

export interface ModalityClaim {
  detector: string;
  status: string;
  score: number | null;
  confidence: number | null;
  claim: string;
  flags: string[];
  modelVersion: string;
}

export interface GradcamFrame {
  frameIndex: number;
  origFrameIndex?: number;
  timestampSec?: number;
  region?: string;
  sha256?: string;
  score: number;
  heatmapB64: string;
}

export interface TimelineEntry {
  frameIndex: number;
  origFrameIndex?: number;
  timestampSec?: number;
  score: number;
  flagged: boolean;
}

export interface DebateItem {
  round: number | null;
  speaker: string;
  polarity: string;
  confidence: number | null;
  claim: string;
}

export interface ForensicReport {
  id: string;
  recordId: string | null;
  file: string;
  generatedAt: string;
  integrity: { status: IntegrityStatus; title: string; detail: string };
  verdict: { label: string; score: number | null; siemTier: string; guards: string[] };
  claims: ModalityClaim[];
  gradcam: GradcamFrame[];
  timeline: { scores: number[]; flaggedFrames: number[]; flaggedRange: string | null; points?: TimelineEntry[] };
  narrative: {
    justification: string;
    crossExam: string[];
    judgeMode: string | null;
    llmModel: string | null;
    llmFallbackUsed: boolean | null;
  };
  debate: DebateItem[];
  chain: {
    inputHash: string;
    prevRecordHash: string;
    recordHash: string;
    recordSignature: string;
    bundleSignature: string;
    recordIndex: number | null;
    transcriptHash: string | null;
    hashes: SealedEvidenceSummary["hashes"];
    manifestConsistent: boolean;
    modelVersions: Record<string, string>;
    calibrationVersion: string;
  } | null;
  timestamp: { status: TimestampStatus; createdAt: string | null; detail: string };
}

/** Frame scores at/above this are "flagged" (matches the video detector's FAKE_THRESHOLD). */
export const FLAG_THRESHOLD = 0.65;

export const VERIFY_COMMAND = (bundleName: string) =>
  `python tools/evidence_verifier/aegis_verify.py ${bundleName} --verbose --inspect`;

const num = (v: unknown): number | null => {
  const n = typeof v === "string" ? Number(v) : v;
  return typeof n === "number" && Number.isFinite(n) ? n : null;
};
const str = (v: unknown): string => (v === null || v === undefined ? "" : String(v));

/** Returns the vault record id for a job, or null when the job is demo or was never sealed. */
export function sealedRecordId(job: any): string | null {
  if (!job || job.is_demo) return null;
  const raw = job.raw_result ?? {};
  if (raw.evidence_sealed === false || job.evidence_sealed === false) return null;
  const id = raw.evidence_record_id ?? job.evidence_record_id;
  return typeof id === "string" && id.length > 0 ? id : null;
}

function detectorList(job: any, sealed: SealedEvidenceSummary | null): any[] {
  if (sealed?.detector_outputs?.length) return sealed.detector_outputs;
  const raw = job?.raw_result?.raw_results ?? job?.raw_results;
  return Array.isArray(raw) ? raw : [];
}

function buildClaims(job: any, list: any[]): ModalityClaim[] {
  if (list.length > 0) {
    return list.map((r) => ({
      detector: str(r.detector || r.modality || "detector"),
      status: str(r.status || "ok"),
      score: num(r.raw_score),
      confidence: num(r.confidence),
      claim: str(r.evidence?.claim || r.error || ""),
      flags: Array.isArray(r.evidence?.flags) ? r.evidence.flags.map(str) : [],
      modelVersion: str(r.model_version),
    }));
  }
  // Legacy/demo shape: { results: { video: { p_synthetic, confidence, ... } } }
  const results = job?.results && typeof job.results === "object" ? job.results : {};
  return Object.entries(results).map(([k, v]: [string, any]) => ({
    detector: k,
    status: "ok",
    score: num(v?.p_synthetic),
    confidence: num(v?.confidence ?? v?.quality),
    claim: str(v?.claim),
    flags: [],
    modelVersion: str(v?.model),
  }));
}

function videoEvidence(list: any[], job: any): any {
  const video = list.find((r) => ["video-classifier", "video", "video_classifier"].includes(r?.detector));
  return video?.evidence ?? job?.evidence ?? job?.results?.video ?? {};
}

function buildDebate(raw: any[]): DebateItem[] {
  return raw.map((e) => ({
    round: num(e?.round ?? e?.round_number),
    speaker: str(e?.speaker || e?.round_name || "orchestrator"),
    polarity: str(e?.polarity || ""),
    confidence: num(e?.confidence),
    claim: str(e?.claim || e?.summary || ""),
  }));
}

function crossExamLines(raw: unknown): string[] {
  if (!raw) return [];
  if (typeof raw === "string") return [raw];
  if (!Array.isArray(raw)) return [];
  return raw.map((f: any) =>
    typeof f === "string"
      ? f
      : [f?.severity && `[${f.severity}]`, f?.detector_id && `${f.detector_id}:`, f?.finding || f?.summary]
          .filter(Boolean)
          .join(" ")
  );
}

function integrityFor(job: any, recordId: string | null, sealed: SealedEvidenceSummary | null, sealedError: boolean) {
  if (!job || job.is_demo) {
    return {
      status: "DEMO" as const,
      title: "DEMO DATA: NOT EVIDENCE",
      detail:
        "This report is a simulated fixture. No detector ran on real media and no record exists in the evidence vault. It must not be presented as forensic evidence.",
    };
  }
  if (!recordId) {
    const reason = job?.raw_result?.evidence_error || job?.evidence_error;
    return {
      status: "UNSEALED" as const,
      title: "NOT SEALED: INTEGRITY UNKNOWN",
      detail: `This verdict was produced by live detectors but was not sealed in the tamper-evident evidence vault${
        reason ? ` (${reason})` : ""
      }. It is not court-usable evidence until it is re-analysed and sealed.`,
    };
  }
  if (sealed) {
    if (!sealed.manifest_consistent) {
      return {
        status: "SEALED_UNAVAILABLE" as const,
        title: "BUNDLE CHECKSUM MISMATCH: INTEGRITY UNKNOWN",
        detail:
          "The signed bundle returned by the vault does not match its own hashes.sha256 manifest. Do not rely on this report; escalate to the forensics owner.",
      };
    }
    return {
      status: "SEALED" as const,
      title: "SEALED IN EVIDENCE VAULT",
      detail: `Record ${sealed.record_id} is hash-chained and HMAC-signed. The bundle checksums below were re-computed by this server; signature and authenticity must be verified offline with aegis_verify.py.`,
    };
  }
  if (sealedError) {
    return {
      status: "SEALED_UNAVAILABLE" as const,
      title: "SEALED RECORD UNAVAILABLE: INTEGRITY UNKNOWN",
      detail: `The orchestrator reports record ${recordId} was sealed, but the signed bundle could not be retrieved from the vault. Hashes are not shown until it can be.`,
    };
  }
  return {
    status: "SEALED_PENDING" as const,
    title: "LOADING SEALED EVIDENCE…",
    detail: `Retrieving signed bundle for record ${recordId}.`,
  };
}

function timestampFor(sealed: SealedEvidenceSummary | null): ForensicReport["timestamp"] {
  if (!sealed) {
    return { status: "NONE", createdAt: null, detail: "No sealed timestamp: the record is not in the evidence vault." };
  }
  if (sealed.seal.present && sealed.seal.has_tsa_token) {
    return {
      status: "TSA_TOKEN",
      createdAt: sealed.created_at_utc,
      detail: `Ed25519 seal (kid ${sealed.seal.kid || "?"}) with an RFC 3161 timestamp token. Verify with aegis_verify.py --trusted-keys <keyring> --tsa-cert <cert>.`,
    };
  }
  if (sealed.seal.present) {
    return {
      status: "SEAL_ONLY",
      createdAt: sealed.created_at_utc,
      detail: `Ed25519 seal (kid ${sealed.seal.kid || "?"}) without a trusted timestamp token; the time is asserted by the evidence node.`,
    };
  }
  return {
    status: "SELF_ASSERTED",
    createdAt: sealed.created_at_utc,
    detail: "No Ed25519 seal or RFC 3161 token: created_at_utc is asserted by the vault and protected only by the hash chain and HMAC.",
  };
}

const BASE64_RE = /^[A-Za-z0-9+/=]+$/;

function sanitizeBase64Png(raw: unknown): string | null {
  if (typeof raw !== "string") return null;
  const trimmed = raw.trim();
  const stripped = trimmed.startsWith("data:image/png;base64,")
    ? trimmed.slice("data:image/png;base64,".length)
    : trimmed;
  if (!stripped || !BASE64_RE.test(stripped)) return null;
  return stripped;
}

export function buildForensicReport(
  job: any,
  sealed: SealedEvidenceSummary | null = null,
  opts: { sealedError?: boolean; now?: Date } = {}
): ForensicReport {
  const recordId = sealedRecordId(job);
  // Never mix a bundle into a report it does not belong to.
  const usable = sealed && recordId && sealed.record_id === recordId ? sealed : null;
  const list = detectorList(job, usable);
  const judge = usable?.judge_transcript ?? {};
  const vEv = videoEvidence(list, job);

  const rawTimeline: any[] = Array.isArray(vEv?.timeline) ? vEv.timeline : [];
  const scoresFromFrameScores: number[] = (
    Array.isArray(vEv?.frame_scores) && vEv.frame_scores.length ? vEv.frame_scores : Array.isArray(job?.frame_scores) ? job.frame_scores : []
  )
    .map(num)
    .filter((n: number | null): n is number => n !== null);

  const scoresFromTimeline: number[] = rawTimeline
    .map((pt: any) => num(pt?.fake_score ?? pt?.score))
    .filter((n: number | null): n is number => n !== null);

  const scores: number[] = scoresFromFrameScores.length ? scoresFromFrameScores : scoresFromTimeline;

  const points: TimelineEntry[] = rawTimeline.length
    ? rawTimeline
        .map((pt: any, idx: number) => {
          const s = num(pt?.fake_score ?? pt?.score);
          if (s === null) return null;
          const entry: TimelineEntry = {
            frameIndex: num(pt?.frame_index) ?? idx,
            origFrameIndex: num(pt?.orig_frame_index) ?? undefined,
            timestampSec: num(pt?.timestamp_sec) ?? undefined,
            score: s,
            flagged: typeof pt?.is_flagged === "boolean" ? pt.is_flagged : s >= FLAG_THRESHOLD,
          };
          return entry;
        })
        .filter((e: TimelineEntry | null): e is TimelineEntry => e !== null)
    : scores.map((s, i) => ({ frameIndex: i, score: s, flagged: s >= FLAG_THRESHOLD }));

  const fromFrameEvidence: GradcamFrame[] = (Array.isArray(vEv?.frame_evidence) ? vEv.frame_evidence : [])
    .map((f: any) => {
      const b64 = sanitizeBase64Png(f?.heatmap_b64 ?? f?.overlay_b64);
      if (!b64) return null;
      return {
        frameIndex: Number(f.frame_index) || 0,
        origFrameIndex: num(f?.orig_frame_index) ?? undefined,
        timestampSec: num(f?.timestamp_sec) ?? undefined,
        region: typeof f?.region === "string" ? f.region : undefined,
        sha256: typeof f?.sha256 === "string" ? f.sha256 : undefined,
        score: num(f.fake_score) ?? 0,
        heatmapB64: b64,
      } as GradcamFrame;
    })
    .filter((g: GradcamFrame | null): g is GradcamFrame => g !== null);

  const fromHeatmaps: GradcamFrame[] = (Array.isArray(vEv?.heatmaps) ? vEv.heatmaps : [])
    .map((h: any) => {
      const b64 = sanitizeBase64Png(h?.overlay_b64 ?? h?.heatmap_b64);
      if (!b64) return null;
      return {
        frameIndex: Number(h.frame_index) || 0,
        origFrameIndex: num(h?.orig_frame_index) ?? undefined,
        timestampSec: num(h?.timestamp_sec) ?? undefined,
        region: typeof h?.region === "string" ? h.region : undefined,
        sha256: typeof h?.sha256 === "string" ? h.sha256 : undefined,
        score: num(h.fake_score) ?? 0,
        heatmapB64: b64,
      } as GradcamFrame;
    })
    .filter((g: GradcamFrame | null): g is GradcamFrame => g !== null);

  const seenFrames = new Set<number>();
  const gradcam: GradcamFrame[] = [];
  for (const g of [...fromFrameEvidence, ...fromHeatmaps]) {
    if (!seenFrames.has(g.frameIndex)) {
      seenFrames.add(g.frameIndex);
      gradcam.push(g);
    }
  }

  const debateRaw = Array.isArray(judge.rounds) && judge.rounds.length ? judge.rounds : job?.debate_transcript ?? [];
  const isDemo = !job || Boolean(job.is_demo);

  return {
    id: str(job?.id || job?.job_id || "unknown"),
    recordId,
    file: str(usable?.input_filename || job?.file || job?.raw_result?.input_file || "unknown"),
    generatedAt: (opts.now ?? new Date()).toISOString(),
    integrity: integrityFor(job, recordId, usable, Boolean(opts.sealedError)),
    verdict: {
      label: str(usable?.verdict || job?.judge_verdict || job?.verdict || "UNKNOWN").toUpperCase(),
      score: usable ? usable.calibrated_score : num(job?.judge_score ?? job?.confidence),
      siemTier: str(usable?.siem_alert_tier || job?.siem_alert_tier),
      guards: (judge.guards_applied ?? job?.guards_applied ?? []).map(str),
    },
    claims: buildClaims(job, list),
    gradcam,
    timeline: {
      scores,
      flaggedFrames: scores.map((s, i) => (s >= FLAG_THRESHOLD ? i : -1)).filter((i) => i >= 0),
      flaggedRange: vEv?.flagged_range ? str(vEv.flagged_range) : null,
      points,
    },
    narrative: {
      justification: str(judge.forensic_justification || job?.forensic_justification),
      crossExam: crossExamLines(judge.cross_examination_findings ?? job?.cross_examination_findings),
      judgeMode: judge.judge_mode ?? job?.judge_mode ?? job?.raw_result?.judge_mode ?? null,
      llmModel: judge.llm_model ?? job?.llm_model ?? job?.raw_result?.llm_model ?? null,
      llmFallbackUsed: judge.llm_fallback_used ?? job?.llm_fallback_used ?? job?.raw_result?.llm_fallback_used ?? null,
    },
    debate: buildDebate(Array.isArray(debateRaw) ? debateRaw : []),
    chain:
      usable && !isDemo
        ? {
            inputHash: usable.input_hash,
            prevRecordHash: usable.prev_record_hash,
            recordHash: usable.record_hash,
            recordSignature: usable.record_signature,
            bundleSignature: usable.bundle_signature,
            recordIndex: usable.record_index,
            transcriptHash: judge.debate_transcript_hash ?? null,
            hashes: usable.hashes,
            manifestConsistent: usable.manifest_consistent,
            modelVersions: usable.model_versions,
            calibrationVersion: usable.calibration_version,
          }
        : null,
    timestamp: timestampFor(usable),
  };
}

// ── HTML export ──────────────────────────────────────────────────────────────

export function escapeHtml(s: unknown): string {
  return str(s)
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;")
    .replace(/'/g, "&#39;");
}

const fmt = (n: number | null, d = 4) => (n === null ? "—" : n.toFixed(d));

/** Renders a self-contained, printable HTML document (no external assets, no scripts). */
export function renderForensicReportHtml(r: ForensicReport, bundleName?: string): string {
  const e = escapeHtml;
  const sealed = r.integrity.status === "SEALED";
  const bannerColor = sealed ? "#065f46" : r.integrity.status === "DEMO" ? "#92400e" : "#991b1b";
  const watermark = sealed ? "" : `<div class="wm">${r.integrity.status === "DEMO" ? "DEMO — NOT EVIDENCE" : "NOT SEALED"}</div>`;

  const claims = r.claims
    .map(
      (c) =>
        `<tr><td>${e(c.detector)}</td><td>${e(c.status)}</td><td>${fmt(c.score, 3)}</td><td>${fmt(c.confidence, 3)}</td><td>${e(
          c.claim
        )}${c.flags.length ? `<br><small>${c.flags.map(e).join(" · ")}</small>` : ""}</td><td><code>${e(c.modelVersion)}</code></td></tr>`
    )
    .join("");

  const timeline = r.timeline.scores.length
    ? (() => {
        const pts: TimelineEntry[] = r.timeline.points && r.timeline.points.length === r.timeline.scores.length
          ? r.timeline.points
          : r.timeline.scores.map((s, i) => ({ frameIndex: i, score: s, flagged: s >= FLAG_THRESHOLD }));
        const threshPct = Math.round(FLAG_THRESHOLD * 48);
        return `<div class="tl-wrap"><div class="tl" role="img" aria-label="Per-frame synthetic suspicion timeline">${pts
          .map(
            (pt, i) =>
              `<span title="frame ${pt.origFrameIndex ?? i}${pt.timestampSec !== undefined ? ` (${pt.timestampSec}s)` : ""}: ${pt.score.toFixed(3)}" style="height:${Math.max(4, Math.round(Math.max(0, Math.min(1, pt.score)) * 48))}px;background:${
                pt.score >= FLAG_THRESHOLD ? "#dc2626" : pt.score >= 0.35 ? "#d97706" : "#64748b"
              }"></span>`
          )
          .join("")}<div class="tl-thresh" style="bottom:${threshPct}px" title="Flag threshold p=${FLAG_THRESHOLD}"></div></div><div class="tl-axis"><span>frame 0</span><span>threshold p=${FLAG_THRESHOLD}</span><span>frame ${pts.length - 1}</span></div></div><p>Flagged sampled frames (p ≥ ${FLAG_THRESHOLD}): ${
          r.timeline.flaggedFrames.length ? e(r.timeline.flaggedFrames.join(", ")) : "none"
        }${r.timeline.flaggedRange ? ` · original-video range: ${e(r.timeline.flaggedRange)}` : ""}</p>`;
      })()
    : "<p>No per-frame scores were produced for this input.</p>";

  const gradcam = r.gradcam.length
    ? `<div class="gc">${r.gradcam
        .map((g) => {
          const meta = [
            `frame ${g.origFrameIndex ?? g.frameIndex}`,
            g.timestampSec !== undefined ? `${g.timestampSec}s` : "",
            `p=${g.score.toFixed(3)}`,
          ]
            .filter(Boolean)
            .join(" · ");
          const details = [g.region ? e(g.region) : "", g.sha256 ? `<code>sha256:${e(g.sha256.slice(0, 10))}</code>` : ""]
            .filter(Boolean)
            .join(" · ");
          return `<figure><img alt="Grad-CAM frame ${g.origFrameIndex ?? g.frameIndex}${g.region ? ` (${e(g.region)})` : ""}" src="data:image/png;base64,${g.heatmapB64}"><figcaption>${e(meta)}${details ? `<br><small>${details}</small>` : ""}</figcaption></figure>`;
        })
        .join("")}</div>`
    : "<p>No Grad-CAM overlays in the evidence (computed only for frames with p ≥ 0.35).</p>";

  const debate = r.debate.length
    ? `<ol>${r.debate
        .map(
          (d) =>
            `<li><b>${e(d.speaker)}</b>${d.round !== null ? ` (round ${d.round})` : ""}${d.polarity ? ` · ${e(d.polarity)}` : ""}${
              d.confidence !== null ? ` · conf ${d.confidence.toFixed(2)}` : ""
            }<br>${e(d.claim)}</li>`
        )
        .join("")}</ol>`
    : "<p>No debate transcript recorded.</p>";

  const chain = r.chain
    ? `<table class="kv">
<tr><th>Vault record</th><td><code>${e(r.recordId)}</code> (ledger index ${r.chain.recordIndex ?? "—"})</td></tr>
<tr><th>Input SHA-256</th><td><code>${e(r.chain.inputHash)}</code></td></tr>
<tr><th>Previous record hash</th><td><code>${e(r.chain.prevRecordHash || "(genesis)")}</code></td></tr>
<tr><th>Record hash</th><td><code>${e(r.chain.recordHash)}</code></td></tr>
<tr><th>Record HMAC-SHA256</th><td><code>${e(r.chain.recordSignature)}</code></td></tr>
<tr><th>Bundle HMAC-SHA256</th><td><code>${e(r.chain.bundleSignature)}</code></td></tr>
${r.chain.transcriptHash ? `<tr><th>Debate transcript hash</th><td><code>${e(r.chain.transcriptHash)}</code></td></tr>` : ""}
<tr><th>Calibration</th><td><code>${e(r.chain.calibrationVersion)}</code></td></tr>
<tr><th>Model versions</th><td>${Object.entries(r.chain.modelVersions)
        .map(([k, v]) => `<code>${e(k)}=${e(v)}</code>`)
        .join(" ")}</td></tr>
</table>
<h3>hashes.sha256</h3><table><tr><th>File</th><th>SHA-256</th><th>Re-computed</th></tr>${r.chain.hashes
        .map((h) => `<tr><td><code>${e(h.path)}</code></td><td><code>${e(h.sha256)}</code></td><td${h.matches ? "" : ' class="mismatch"'}>${h.matches ? "match" : "MISMATCH"}</td></tr>`)
        .join("")}</table>`
    : `<p><b>No hash chain.</b> ${e(r.integrity.detail)}</p>`;

  const verify = sealed && bundleName
    ? `<section class="verify"><h2>Verify offline</h2><p>This page is a rendering, not the evidence. The evidence is the signed bundle <code>${e(
        bundleName
      )}</code>. Verify it on an air-gapped machine with the Python standard library only:</p><pre>${e(
        VERIFY_COMMAND(bundleName)
      )}</pre><p>A pass with the public development key proves integrity only. For authenticity add <code>--trusted-keys trusted_keys.json</code> (Ed25519) or the deployment's private <code>--key-env</code>, plus <code>--require-authenticity</code>.</p></section>`
    : "";

  return `<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>AEGIS Forensic Report ${e(r.id)}</title>
<style>
body{font:13px/1.5 system-ui,-apple-system,Segoe UI,Roboto,sans-serif;color:#0f172a;max-width:960px;margin:24px auto;padding:0 24px}
h1{font-size:22px;margin:0 0 4px}h2{font-size:16px;margin:24px 0 8px;border-bottom:1px solid #cbd5e1;padding-bottom:4px}h3{font-size:13px}
code,pre{font-family:ui-monospace,Consolas,monospace;font-size:11px;word-break:break-all}
pre{background:#f1f5f9;padding:10px;border-radius:6px;white-space:pre-wrap}
table{border-collapse:collapse;width:100%;margin:6px 0}td,th{border:1px solid #cbd5e1;padding:4px 6px;text-align:left;vertical-align:top}
.kv th{width:190px;background:#f8fafc}
.banner{color:#fff;background:${bannerColor};padding:10px 14px;border-radius:6px;margin:12px 0}
.banner b{display:block;font-size:14px;letter-spacing:.04em}
.verdict{font-size:20px;font-weight:700}
.tl-wrap{margin:6px 0}
.tl{position:relative;display:flex;align-items:flex-end;gap:1px;height:52px;border-bottom:1px solid #94a3b8;background:#f8fafc;padding:2px 2px 0}
.tl span{flex:1;min-width:2px}
.tl-thresh{position:absolute;left:0;right:0;border-top:1px dashed #991b1b;pointer-events:none}
.tl-axis{display:flex;justify-content:space-between;font-size:10px;color:#64748b;margin-top:2px;font-family:ui-monospace,Consolas,monospace}
.gc{display:flex;flex-wrap:wrap;gap:10px}.gc figure{margin:0;width:168px;border:1px solid #cbd5e1;border-radius:6px;padding:6px;background:#f8fafc}.gc img{width:100%;height:132px;object-fit:contain;background:#0f172a;border-radius:4px}
.gc figcaption{font-size:11px;color:#334155;margin-top:4px;line-height:1.35}
.mismatch{color:#991b1b;font-weight:700}
.verify{border:2px solid #065f46;border-radius:6px;padding:4px 14px;margin-top:20px}
.wm{position:fixed;top:40%;left:0;right:0;text-align:center;font-size:64px;font-weight:800;color:rgba(220,38,38,.12);transform:rotate(-20deg);pointer-events:none}
footer{margin-top:24px;font-size:11px;color:#64748b}
*{-webkit-print-color-adjust:exact;print-color-adjust:exact}
@media print{body{margin:0}h2{break-after:avoid}table,figure,.verify,.tl-wrap{break-inside:avoid}}
</style></head><body>
${watermark}
<h1>AEGIS Forensic Verification Report</h1>
<div>Job <code>${e(r.id)}</code> · File <code>${e(r.file)}</code> · Rendered ${e(r.generatedAt)}</div>
<div class="banner" role="status"><b>${e(r.integrity.title)}</b>${e(r.integrity.detail)}</div>
<h2>1. Verdict</h2>
<p class="verdict">${e(r.verdict.label)} · score ${fmt(r.verdict.score, 4)}${r.verdict.siemTier ? ` · ${e(r.verdict.siemTier)}` : ""}</p>
${r.verdict.guards.length ? `<p>Guards applied: ${r.verdict.guards.map(e).join("; ")}</p>` : ""}
<h2>2. Per-modality claims</h2>
${claims ? `<table><tr><th>Detector</th><th>Status</th><th>P(syn)</th><th>Conf.</th><th>Claim</th><th>Model</th></tr>${claims}</table>` : "<p>No detector outputs.</p>"}
<h2>3. Flagged-frame timeline</h2>${timeline}
<h2>4. Grad-CAM overlays</h2>${gradcam}
<h2>5. Narrative</h2>
<p>${e(r.narrative.justification || "No narrative recorded.")}</p>
${r.narrative.crossExam.length ? `<h3>Cross-examination findings</h3><ul>${r.narrative.crossExam.map((c) => `<li>${e(c)}</li>`).join("")}</ul>` : ""}
<p><small>Judge mode: ${e(r.narrative.judgeMode || "—")} · LLM: ${e(r.narrative.llmModel || "—")}${
    r.narrative.llmFallbackUsed ? " · <b>LLM fallback used (deterministic judge)</b>" : ""
  }</small></p>
<h2>6. Debate transcript</h2>${debate}
<h2>7. Chain of custody (SHA-256)</h2>${chain}
<h2>8. Timestamp</h2>
<p><b>${e(r.timestamp.status)}</b>${r.timestamp.createdAt ? ` · ${e(r.timestamp.createdAt)}` : ""}<br>${e(r.timestamp.detail)}</p>
${verify}
<footer>Generated by the AEGIS web console. Scores are calibrated probabilities, not certainty; read with docs/LIMITATIONS.md.</footer>
</body></html>`;
}
