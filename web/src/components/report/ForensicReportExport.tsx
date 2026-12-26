"use client";

import { useEffect, useMemo, useState } from "react";
import { FileDown, FileCode2, PackageCheck, ShieldAlert, ShieldCheck, ShieldQuestion, Terminal, Copy } from "lucide-react";
import { toast } from "sonner";
import { Btn, Panel } from "@/components/aegis/ui";
import { cn } from "@/lib/utils";
import {
  buildForensicReport,
  renderForensicReportHtml,
  sealedRecordId,
  VERIFY_COMMAND,
  type ForensicReport,
  type SealedEvidenceSummary,
} from "@/lib/forensicReport";

export interface SealedEvidenceState {
  sealed: SealedEvidenceSummary | null;
  error: boolean;
  errorDetail?: string | null;
  loading: boolean;
}

/** Loads the signed-bundle summary for a real, sealed job. Demo/unsealed jobs never fetch. */
export function useSealedEvidence(job: any): SealedEvidenceState {
  const jobId = job?.id ?? job?.job_id;
  const recordId = sealedRecordId(job);
  const [state, setState] = useState<SealedEvidenceState>({ sealed: null, error: false, errorDetail: null, loading: Boolean(recordId) });

  useEffect(() => {
    if (!recordId || !jobId) {
      setState({ sealed: null, error: false, errorDetail: null, loading: false });
      return;
    }
    let cancelled = false;
    setState({ sealed: null, error: false, errorDetail: null, loading: true });
    fetch(`/api/reports/${encodeURIComponent(jobId)}/bundle?format=summary`, { cache: "no-store" })
      .then(async (res) => {
        if (!res.ok) {
          const body = await res.json().catch(() => null);
          const msg = body?.detail || body?.error || `HTTP ${res.status}`;
          throw new Error(msg);
        }
        const data = (await res.json()) as SealedEvidenceSummary;
        if (data?.record_id !== recordId) throw new Error("record mismatch");
        if (!cancelled) setState({ sealed: data, error: false, errorDetail: null, loading: false });
      })
      .catch((err: unknown) => {
        const msg = err instanceof Error ? err.message : "Bundle summary fetch failed";
        if (!cancelled) setState({ sealed: null, error: true, errorDetail: msg, loading: false });
      });
    return () => {
      cancelled = true;
    };
  }, [jobId, recordId]);

  return state;
}

const BANNER_STYLE: Record<ForensicReport["integrity"]["status"], { cls: string; Icon: typeof ShieldCheck }> = {
  SEALED: { cls: "border-authentic/40 bg-authentic-soft text-authentic-ink", Icon: ShieldCheck },
  SEALED_PENDING: { cls: "border-border bg-muted text-foreground", Icon: ShieldQuestion },
  SEALED_UNAVAILABLE: { cls: "border-destructive/40 bg-destructive/10 text-destructive", Icon: ShieldAlert },
  UNSEALED: { cls: "border-destructive/40 bg-destructive/10 text-destructive", Icon: ShieldAlert },
  DEMO: { cls: "border-amber-500/40 bg-amber-500/10 text-amber-700 dark:text-amber-300", Icon: ShieldAlert },
};

export function IntegrityBanner({ report }: { report: ForensicReport }) {
  const { cls, Icon } = BANNER_STYLE[report.integrity.status];
  return (
    <div
      role={report.integrity.status === "SEALED" ? "status" : "alert"}
      data-testid="integrity-banner"
      data-integrity={report.integrity.status}
      className={cn("flex items-start gap-3 rounded-xl border p-4", cls)}
    >
      <Icon className="mt-0.5 size-5 shrink-0" aria-hidden />
      <div>
        <p className="font-mono text-xs font-bold tracking-wider">{report.integrity.title}</p>
        <p className="mt-1 text-sm">{report.integrity.detail}</p>
      </div>
    </div>
  );
}

function Hash({ label, value }: { label: string; value: string | number | null | undefined }) {
  return (
    <div className="grid grid-cols-[150px_1fr] gap-2 text-xs">
      <dt className="text-muted-foreground">{label}</dt>
      <dd className="font-mono break-all">{value === null || value === undefined || value === "" ? "—" : value}</dd>
    </div>
  );
}

function downloadBlob(content: BlobPart, type: string, filename: string) {
  const url = URL.createObjectURL(new Blob([content], { type }));
  const a = document.createElement("a");
  a.href = url;
  a.download = filename;
  document.body.appendChild(a);
  a.click();
  a.remove();
  URL.revokeObjectURL(url);
}

/** Prints the standalone HTML report from a hidden iframe (browser "Save as PDF"). */
function printHtml(html: string) {
  const frame = document.createElement("iframe");
  frame.setAttribute("aria-hidden", "true");
  frame.title = "forensic-report-print";
  frame.style.cssText = "position:fixed;width:0;height:0;border:0;right:0;bottom:0";
  frame.onload = () => {
    const doc = frame.contentDocument;
    const imgs = doc ? Array.from(doc.querySelectorAll("img")) : [];
    const pending = imgs.filter((img) => !img.complete);
    const triggerPrint = () => {
      try {
        frame.contentWindow?.focus();
        frame.contentWindow?.print();
      } finally {
        setTimeout(() => frame.remove(), 60_000);
      }
    };
    if (pending.length === 0) {
      triggerPrint();
    } else {
      Promise.all(
        pending.map(
          (img) =>
            new Promise<void>((resolve) => {
              const done = () => resolve();
              img.addEventListener("load", done, { once: true });
              img.addEventListener("error", done, { once: true });
            })
        )
      ).then(triggerPrint);
    }
  };
  frame.srcdoc = html;
  document.body.appendChild(frame);
}

export function ForensicReportExport({ job, evidence }: { job: any; evidence: SealedEvidenceState }) {
  const [bundleExportError, setBundleExportError] = useState<string | null>(null);
  const [bundleDownloading, setBundleDownloading] = useState(false);

  const report = useMemo(
    () => buildForensicReport(job, evidence.sealed, { sealedError: evidence.error }),
    [job, evidence.sealed, evidence.error]
  );
  const sealed = report.integrity.status === "SEALED";
  const bundleName = report.recordId ? `${report.recordId}_signed_bundle.zip` : "";
  const bundleHref = `/api/reports/${encodeURIComponent(report.id)}/bundle?format=zip`;
  const html = () => renderForensicReportHtml({ ...report, generatedAt: new Date().toISOString() }, bundleName || undefined);
  const safeId = report.id.replace(/[^A-Za-z0-9_.-]/g, "_");

  const handleDownloadBundle = async (e: React.MouseEvent<HTMLAnchorElement>) => {
    e.preventDefault();
    if (bundleDownloading) return;
    setBundleExportError(null);
    setBundleDownloading(true);
    try {
      const res = await fetch(bundleHref, { cache: "no-store" });
      if (!res.ok) {
        const body = await res.json().catch(() => null);
        const detail = body?.detail || body?.error || `HTTP ${res.status}`;
        throw new Error(detail);
      }
      const blob = await res.blob();
      downloadBlob(blob, "application/zip", bundleName);
      toast.success("Signed evidence bundle downloaded");
    } catch (err: unknown) {
      const detail = err instanceof Error ? err.message : "Network error while exporting bundle";
      setBundleExportError(`Signed bundle export failed: ${detail}`);
      toast.error(`Signed bundle export failed: ${detail}`);
    } finally {
      setBundleDownloading(false);
    }
  };

  return (
    <Panel
      title="Court-admissible forensic report"
      subtitle="Export the full evidence package and verify it independently"
      className="print:hidden"
    >
      <div className="space-y-4">
        <IntegrityBanner report={report} />

        <div className="flex flex-wrap gap-2">
          <Btn
            variant="primary"
            onClick={() => {
              printHtml(html());
              toast.success(sealed ? "Opening print dialog: choose “Save as PDF”" : "Printing report with integrity watermark");
            }}
          >
            <FileDown className="size-4" />
            Export PDF
          </Btn>
          <Btn
            variant="outline"
            onClick={() => {
              downloadBlob(html(), "text/html;charset=utf-8", `${safeId}_forensic_report.html`);
              toast.success("HTML report downloaded");
            }}
          >
            <FileCode2 className="size-4" />
            Export HTML
          </Btn>
          {sealed ? (
            <a
              href={bundleHref}
              download={bundleName}
              onClick={handleDownloadBundle}
              aria-busy={bundleDownloading}
              className="inline-flex items-center gap-2 rounded-lg border border-authentic/40 bg-authentic-soft px-3 py-2 text-sm font-medium text-authentic-ink hover:opacity-90"
            >
              <PackageCheck className="size-4" />
              {bundleDownloading ? "Exporting bundle…" : "Signed bundle (.zip)"}
            </a>
          ) : (
            <Btn variant="outline" disabled title={report.integrity.title} aria-describedby="bundle-unavailable">
              <PackageCheck className="size-4" />
              Signed bundle unavailable
            </Btn>
          )}
        </div>

        {(bundleExportError || (evidence.error && evidence.errorDetail)) && (
          <div
            role="alert"
            data-testid="bundle-export-error"
            className="flex items-start gap-2 rounded-lg border border-destructive/40 bg-destructive/10 px-3 py-2 text-xs text-destructive"
          >
            <ShieldAlert className="mt-0.5 size-4 shrink-0" aria-hidden />
            <div>
              <p className="font-semibold">Bundle export error</p>
              <p>{bundleExportError || `Evidence vault summary unavailable: ${evidence.errorDetail}`}</p>
            </div>
          </div>
        )}

        <div className="rounded-xl border border-border bg-muted/40 p-4" data-testid="verify-offline">
          <p className="flex items-center gap-2 text-sm font-semibold">
            <Terminal className="size-4" /> Verify offline with <code className="font-mono">aegis_verify.py</code>
          </p>
          {sealed ? (
            <>
              <p className="mt-1 text-xs text-muted-foreground">
                The PDF/HTML is a rendering. The evidence is the signed bundle. Check it on any machine with the Python 3 standard library only:
              </p>
              <div className="mt-2 flex items-start gap-2">
                <pre
                  tabIndex={0}
                  role="region"
                  aria-label="Offline verification command"
                  className="flex-1 overflow-x-auto rounded-md bg-background p-2 font-mono text-xs focus:outline-none focus-visible:ring-2 focus-visible:ring-accent"
                >{VERIFY_COMMAND(bundleName)}</pre>
                <button
                  type="button"
                  aria-label="Copy verify command"
                  className="rounded-md border border-border p-2 hover:bg-background"
                  onClick={() => {
                    navigator.clipboard?.writeText(VERIFY_COMMAND(bundleName));
                    toast.success("Verify command copied");
                  }}
                >
                  <Copy className="size-3.5" />
                </button>
              </div>
              <p className="mt-2 text-xs text-muted-foreground">
                A pass with the public development key proves integrity, not authenticity. Add <code>--trusted-keys</code> (Ed25519) and{" "}
                <code>--require-authenticity</code> for court use.
              </p>
            </>
          ) : (
            <p id="bundle-unavailable" className="mt-1 text-xs text-muted-foreground">
              No signed bundle can be verified for this report: {report.integrity.title.toLowerCase()}.
            </p>
          )}
        </div>

        {report.chain ? (
          <div data-testid="sealed-chain">
            <p className="caption mb-2">Chain of custody (from the signed bundle)</p>
            <dl className="space-y-1">
              <Hash label="Vault record" value={`${report.recordId} (#${report.chain.recordIndex ?? "—"})`} />
              <Hash label="Input SHA-256" value={report.chain.inputHash} />
              <Hash label="Prev record hash" value={report.chain.prevRecordHash || "(genesis)"} />
              <Hash label="Record hash" value={report.chain.recordHash} />
              <Hash label="Record HMAC" value={report.chain.recordSignature} />
              <Hash label="Bundle HMAC" value={report.chain.bundleSignature} />
              <Hash label="Transcript hash" value={report.chain.transcriptHash} />
            </dl>
            <ul className="mt-2 space-y-0.5 text-xs font-mono">
              {report.chain.hashes.map((h) => (
                <li key={h.path} className={h.matches ? "text-muted-foreground" : "text-destructive font-bold"}>
                  {h.matches ? "✓" : "✗"} {h.path} {h.sha256.slice(0, 16)}…
                </li>
              ))}
            </ul>
          </div>
        ) : null}

        <div className="text-xs" data-testid="timestamp-status">
          <span className="font-mono font-bold">Timestamp: {report.timestamp.status}</span>
          {report.timestamp.createdAt ? <span className="font-mono"> · {report.timestamp.createdAt}</span> : null}
          <p className="text-muted-foreground">{report.timestamp.detail}</p>
        </div>
      </div>
    </Panel>
  );
}
