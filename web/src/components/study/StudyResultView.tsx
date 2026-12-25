"use client";

import { Panel, Chip, SiemTierBadge } from "@/components/aegis/ui";
import { AgreementMatrix } from "@/components/report/AgreementMatrix";
import { agreementFromScores } from "@/lib/report";
import { singleScore, type Condition, type StudyScenario } from "@/lib/study";
import { cn } from "@/lib/utils";

const LABEL_TEXT = { authentic: "Likely authentic", uncertain: "Uncertain", synthetic: "Likely synthetic" } as const;
const LABEL_CLS = {
  authentic: "bg-authentic-soft text-authentic-ink border-authentic/30",
  uncertain: "bg-inconclusive-soft text-inconclusive-ink border-inconclusive/30",
  synthetic: "bg-synthetic-soft text-synthetic-ink border-synthetic/30",
} as const;

const JUDGE_TEXT = {
  synthetic: "Manipulated",
  authentic: "Authentic",
  inconclusive: "Inconclusive",
  integrity_unknown: "Integrity unknown",
} as const;

function Header({ s }: { s: StudyScenario }) {
  return (
    <div className="mb-3 flex flex-wrap items-center gap-x-4 gap-y-1 text-sm text-muted-foreground">
      <span className="mono text-foreground">{s.file}</span>
      <span>{s.durationS} s</span>
    </div>
  );
}

export function BaselineView({ s }: { s: StudyScenario }) {
  const { score, label } = singleScore(s);
  return (
    <div data-testid="view-baseline">
    <Panel title="Result">
      <Header s={s} />
      {score === null || label === null ? (
        <p className="text-lg font-semibold">No score available</p>
      ) : (
        <div className="flex flex-wrap items-center gap-6">
          <div>
            <div className="caption">Synthetic score</div>
            <div className="text-5xl font-bold tabular-nums" aria-label={`Synthetic score ${score.toFixed(2)} out of 1`}>
              {score.toFixed(2)}
            </div>
          </div>
          <span className={cn("rounded-full border px-4 py-2 text-base font-semibold", LABEL_CLS[label])}>{LABEL_TEXT[label]}</span>
        </div>
      )}
    </Panel>
    </div>
  );
}

export function EvidenceView({ s }: { s: StudyScenario }) {
  const { score, label } = singleScore(s);
  const ran = s.detectors.filter((d) => d.p !== null);
  const scores = Object.fromEntries(ran.map((d) => [d.id, d.p as number]));
  const ids = ran.map((d) => d.id);
  const brokenChain = !s.chain.intact;

  return (
    <div className="space-y-4" data-testid="view-evidence">
      <Panel title="Result">
        <Header s={s} />
        <div className="flex flex-wrap items-center gap-4">
          <span className="text-xl font-bold">{JUDGE_TEXT[s.judge.verdict]}</span>
          <SiemTierBadge tier={s.judge.tier} size="sm" />
          {score !== null && label !== null && (
            <span className="text-sm text-muted-foreground">
              Average score {score.toFixed(2)} ({LABEL_TEXT[label].toLowerCase()})
            </span>
          )}
        </div>
        <p className="mt-3 text-sm leading-relaxed">{s.judge.justification}</p>
        {s.narrative && s.narrative.length > 0 && (
          <div className="mt-4 rounded-xl border bg-muted/40 p-3" data-testid="study-forensic-narrative">
            <div className="mb-1.5 text-xs font-semibold uppercase tracking-wide text-muted-foreground">
              Forensic Narrative (Cited Reasoning)
            </div>
            <ul className="space-y-1.5 text-sm leading-relaxed">
              {s.narrative.map((sentence, idx) => (
                <li key={idx}>{sentence}</li>
              ))}
            </ul>
          </div>
        )}
      </Panel>

      {s.gradcam && (
        <Panel title="Grad-CAM visual evidence" subtitle="Where the video classifier focused its attention">
          <div className="grid gap-4 sm:grid-cols-[200px_1fr] items-center" data-testid="study-gradcam-panel">
            <div className="relative aspect-[4/3] w-full overflow-hidden rounded-xl border bg-slate-950">
              <svg viewBox="0 0 100 100" className="h-full w-full" role="img" aria-label={`Grad-CAM attention map: ${s.gradcam.region}`}>
                <defs>
                  <radialGradient id={`gc-${s.id}`} cx={`${s.gradcam.hotspotX}%`} cy={`${s.gradcam.hotspotY}%`} r={`${s.gradcam.hotspotRadius}%`}>
                    <stop offset="0%" stopColor={s.gradcam.peakScore >= 0.65 ? "#ef4444" : s.gradcam.peakScore <= 0.35 ? "#22c55e" : "#f59e0b"} stopOpacity={s.gradcam.available ? "0.88" : "0.35"} />
                    <stop offset="55%" stopColor={s.gradcam.peakScore >= 0.65 ? "#f97316" : s.gradcam.peakScore <= 0.35 ? "#06b6d4" : "#eab308"} stopOpacity={s.gradcam.available ? "0.45" : "0.18"} />
                    <stop offset="100%" stopColor="#0f172a" stopOpacity="0" />
                  </radialGradient>
                </defs>
                {/* Neutral face/frame silhouette reference */}
                <rect x="0" y="0" width="100" height="100" fill="#0f172a" />
                <ellipse cx="50" cy="48" rx="22" ry="28" fill="none" stroke="#334155" strokeWidth="1.2" strokeDasharray="3 2" />
                <path d="M24 92 C28 76 72 76 76 92" fill="none" stroke="#334155" strokeWidth="1.2" />
                <rect x="0" y="0" width="100" height="100" fill={`url(#gc-${s.id})`} />
              </svg>
              <span className="mono absolute bottom-1.5 right-1.5 rounded bg-black/75 px-1.5 py-0.5 text-[10px] text-white">
                f{s.gradcam.peakFrame} · {s.gradcam.timestampSec.toFixed(1)}s
              </span>
            </div>
            <div className="space-y-1.5 text-sm">
              <div className="flex flex-wrap items-center gap-2">
                <span className="font-semibold">{s.gradcam.region}</span>
                <Chip tone={s.gradcam.available ? (s.gradcam.peakScore >= 0.65 ? "warn" : "neutral") : "neutral"}>
                  {s.gradcam.available ? `Peak score ${s.gradcam.peakScore.toFixed(2)}` : "Low-confidence / Gated"}
                </Chip>
              </div>
              <p className="text-muted-foreground leading-relaxed">{s.gradcam.caption}</p>
              <div className="caption">Flagged span: <span className="mono text-foreground">{s.gradcam.flaggedSpan}</span></div>
            </div>
          </div>
        </Panel>
      )}

      <Panel title="What each check found">
        <ul className="grid gap-3 sm:grid-cols-2">
          {s.detectors.map((d) => (
            <li key={d.id} className={cn("rounded-xl border p-3", d.p === null && "bg-muted/40 text-muted-foreground")}>
              <div className="flex items-center justify-between gap-2">
                <span className="text-sm font-semibold">{d.name}</span>
                {d.p === null ? (
                  <Chip>Did not run</Chip>
                ) : (
                  <span className="mono text-sm" aria-label={`Score ${d.p.toFixed(2)}`}>
                    {d.p.toFixed(2)}
                  </span>
                )}
              </div>
              {d.p !== null && (
                <div className="mt-2 h-1.5 overflow-hidden rounded-full bg-muted" aria-hidden>
                  <div className={cn("h-full rounded-full", d.p >= 0.65 ? "bg-synthetic" : d.p <= 0.35 ? "bg-authentic" : "bg-inconclusive")} style={{ width: `${d.p * 100}%` }} />
                </div>
              )}
              <p className="mt-2 text-sm">{d.claim}</p>
              {d.quality !== undefined && <p className="caption mt-1">Signal quality {d.quality.toFixed(2)}</p>}
              {d.flags.length > 0 && (
                <div className="mt-2 flex flex-wrap gap-1">
                  {d.flags.map((f) => (
                    <Chip key={f} tone="neutral">
                      {f}
                    </Chip>
                  ))}
                </div>
              )}
            </li>
          ))}
        </ul>
      </Panel>

      {ids.length > 1 && <AgreementMatrix ids={ids} matrix={agreementFromScores(ids, scores)} />}

      <Panel title="How the checks reasoned">
        <ol className="space-y-2">
          {s.debate.map((t, i) => (
            <li key={i} className={cn("rounded-xl border p-3 text-sm", t.conflict && "border-inconclusive/50 bg-inconclusive-soft")}>
              <div className="mb-1 flex items-center justify-between gap-2">
                <span className="font-semibold">{t.who}</span>
                {t.conflict && <Chip tone="warn">Disagreement</Chip>}
              </div>
              {t.text}
            </li>
          ))}
        </ol>
      </Panel>

      <Panel title="Chain of evidence" subtitle="Record of how this file was handled">
        <div className={cn("mb-3 rounded-lg border p-3 text-sm", brokenChain ? "border-synthetic/40 bg-synthetic-soft text-synthetic-ink" : "bg-muted/60")}>
          <div className="font-semibold">{brokenChain ? "Record broken — file integrity cannot be confirmed" : "Record intact"}</div>
          <div className="mono mt-1 break-all text-xs">SHA-256 {s.chain.fileHash}</div>
        </div>
        <ol className="space-y-2 text-sm">
          {s.chain.events.map((e) => (
            <li key={e.time + e.text} className="flex gap-3">
              <span className="mono shrink-0 text-muted-foreground">{e.time}</span>
              <span className={cn(e.status === "broken" && "font-semibold text-synthetic-ink", e.status === "warn" && "text-inconclusive-ink")}>{e.text}</span>
            </li>
          ))}
        </ol>
      </Panel>
    </div>
  );
}

export function StudyResultView({ scenario, condition }: { scenario: StudyScenario; condition: Condition }) {
  return condition === "evidence" ? <EvidenceView s={scenario} /> : <BaselineView s={scenario} />;
}
