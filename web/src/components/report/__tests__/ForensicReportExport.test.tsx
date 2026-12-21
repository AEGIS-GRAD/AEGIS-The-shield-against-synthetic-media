import { describe, it, expect, vi } from "vitest";
import fs from "fs";
import path from "path";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { http, HttpResponse } from "msw";
import { server } from "@/test/msw/server";
import { REAL_SYNTHETIC_JOB } from "@/test/fixtures/orchestrator";
import { summarizeEvidenceBundle } from "@/lib/evidenceBundle";
import { ForensicReportExport, useSealedEvidence } from "../ForensicReportExport";

const RECORD_ID = "VER-20261205-video-AEG-SEAL-72ad27e6";
const BUNDLE = `${RECORD_ID}_signed_bundle.zip`;
const SUMMARY = summarizeEvidenceBundle(
  fs.readFileSync(path.join(__dirname, "../../../test/fixtures/sealed_bundle.zip")),
  BUNDLE
);
const SEALED_JOB = {
  id: "AEG-SEALED-0001",
  file: "sample-video.mp4",
  verdict: "synthetic",
  is_demo: false,
  raw_result: { evidence_sealed: true, evidence_record_id: RECORD_ID },
};

function Harness({ job }: { job: any }) {
  const evidence = useSealedEvidence(job);
  return <ForensicReportExport job={job} evidence={evidence} />;
}

const banner = () => screen.getByTestId("integrity-banner");

describe("ForensicReportExport", () => {
  it("labels demo data as DEMO, never fetches a bundle, and disables bundle download", async () => {
    const fetchSpy = vi.spyOn(globalThis, "fetch");
    render(<Harness job={{ ...REAL_SYNTHETIC_JOB, is_demo: true }} />);
    expect(banner()).toHaveAttribute("data-integrity", "DEMO");
    expect(banner()).toHaveTextContent("DEMO DATA: NOT EVIDENCE");
    expect(screen.getByRole("button", { name: /Signed bundle unavailable/ })).toBeDisabled();
    expect(screen.queryByRole("link", { name: /Signed bundle/ })).toBeNull();
    expect(screen.getByTestId("verify-offline")).toHaveTextContent(/No signed bundle can be verified/);
    expect(screen.queryByTestId("sealed-chain")).toBeNull();
    expect(fetchSpy).not.toHaveBeenCalled();
    fetchSpy.mockRestore();
  });

  it("marks a real unsealed verdict as NOT SEALED", () => {
    render(<Harness job={REAL_SYNTHETIC_JOB} />);
    expect(banner()).toHaveAttribute("data-integrity", "UNSEALED");
    expect(banner()).toHaveAttribute("role", "alert");
    expect(screen.getByTestId("timestamp-status")).toHaveTextContent("Timestamp: NONE");
  });

  it("renders the sealed chain, bundle link and aegis_verify.py command for a sealed report", async () => {
    server.use(http.get("/api/reports/:id/bundle", () => HttpResponse.json(SUMMARY)));
    render(<Harness job={SEALED_JOB} />);
    expect(banner()).toHaveAttribute("data-integrity", "SEALED_PENDING");

    await waitFor(() => expect(banner()).toHaveAttribute("data-integrity", "SEALED"));
    const link = screen.getByRole("link", { name: /Signed bundle \(\.zip\)/ });
    expect(link).toHaveAttribute("href", "/api/reports/AEG-SEALED-0001/bundle?format=zip");
    expect(link).toHaveAttribute("download", BUNDLE);
    expect(screen.getByTestId("verify-offline")).toHaveTextContent(
      `python tools/evidence_verifier/aegis_verify.py ${BUNDLE} --verbose --inspect`
    );
    const chain = screen.getByTestId("sealed-chain");
    expect(chain).toHaveTextContent(SUMMARY.input_hash);
    expect(chain).toHaveTextContent(SUMMARY.record_hash);
    expect(chain).toHaveTextContent("✓ evidence.json");
    expect(screen.getByTestId("timestamp-status")).toHaveTextContent("SELF_ASSERTED");
  });

  it("shows SEALED_UNAVAILABLE and no hashes when the vault export fails", async () => {
    server.use(http.get("/api/reports/:id/bundle", () => HttpResponse.json({ error: "vault_error" }, { status: 502 })));
    render(<Harness job={SEALED_JOB} />);
    await waitFor(() => expect(banner()).toHaveAttribute("data-integrity", "SEALED_UNAVAILABLE"));
    expect(screen.queryByTestId("sealed-chain")).toBeNull();
    expect(screen.queryByRole("link", { name: /Signed bundle/ })).toBeNull();
  });

  it("rejects a summary for a different record", async () => {
    server.use(http.get("/api/reports/:id/bundle", () => HttpResponse.json({ ...SUMMARY, record_id: "VER-x" })));
    render(<Harness job={SEALED_JOB} />);
    await waitFor(() => expect(banner()).toHaveAttribute("data-integrity", "SEALED_UNAVAILABLE"));
  });

  it("downloads a standalone HTML report", async () => {
    server.use(http.get("/api/reports/:id/bundle", () => HttpResponse.json(SUMMARY)));
    let blob: Blob | null = null;
    const create = vi.spyOn(URL, "createObjectURL").mockImplementation((b: any) => {
      blob = b;
      return "blob:report";
    });
    const click = vi.spyOn(HTMLAnchorElement.prototype, "click").mockImplementation(() => {});
    render(<Harness job={SEALED_JOB} />);
    await waitFor(() => expect(banner()).toHaveAttribute("data-integrity", "SEALED"));

    await userEvent.click(screen.getByRole("button", { name: /Export HTML/ }));
    expect(click).toHaveBeenCalled();
    const html = await blob!.text();
    expect(html).toContain("AEGIS Forensic Verification Report");
    expect(html).toContain(SUMMARY.record_hash);
    expect(html).toContain(BUNDLE);
    create.mockRestore();
    click.mockRestore();
  });

  it("prints the rendered report (PDF) via a hidden iframe", async () => {
    render(<Harness job={{ ...REAL_SYNTHETIC_JOB, is_demo: true }} />);
    await userEvent.click(screen.getByRole("button", { name: /Export PDF/ }));
    const frame = document.querySelector<HTMLIFrameElement>('iframe[title="forensic-report-print"]');
    expect(frame).not.toBeNull();
    expect(frame!.srcdoc).toContain("DEMO — NOT EVIDENCE");
  });

  it("copies the verify command", async () => {
    server.use(http.get("/api/reports/:id/bundle", () => HttpResponse.json(SUMMARY)));
    const write = vi.spyOn(navigator.clipboard, "writeText");
    render(<Harness job={SEALED_JOB} />);
    await waitFor(() => expect(banner()).toHaveAttribute("data-integrity", "SEALED"));
    await userEvent.click(screen.getByRole("button", { name: "Copy verify command" }));
    expect(write).toHaveBeenCalledWith(expect.stringContaining(BUNDLE));
  });

  it("shows an explicit error alert when signed bundle zip export fails", async () => {
    server.use(
      http.get("/api/reports/:id/bundle", ({ request }) => {
        const format = new URL(request.url).searchParams.get("format");
        if (format === "zip") {
          return HttpResponse.json(
            { error: "vault_error", detail: "Evidence vault returned HTTP 502" },
            { status: 502 }
          );
        }
        return HttpResponse.json(SUMMARY);
      })
    );
    render(<Harness job={SEALED_JOB} />);
    await waitFor(() => expect(banner()).toHaveAttribute("data-integrity", "SEALED"));

    await userEvent.click(screen.getByRole("link", { name: /Signed bundle \(\.zip\)/ }));
    await waitFor(() => expect(screen.getByTestId("bundle-export-error")).toBeInTheDocument());
    expect(screen.getByTestId("bundle-export-error")).toHaveTextContent("Evidence vault returned HTTP 502");
  });

  it("downloads the signed bundle zip when the export endpoint succeeds", async () => {
    server.use(
      http.get("/api/reports/:id/bundle", ({ request }) => {
        const format = new URL(request.url).searchParams.get("format");
        if (format === "zip") {
          return new HttpResponse(new Uint8Array([80, 75, 3, 4]), {
            status: 200,
            headers: { "Content-Type": "application/zip" },
          });
        }
        return HttpResponse.json(SUMMARY);
      })
    );
    const create = vi.spyOn(URL, "createObjectURL").mockReturnValue("blob:bundle");
    const revoke = vi.spyOn(URL, "revokeObjectURL").mockImplementation(() => {});
    const click = vi.spyOn(HTMLAnchorElement.prototype, "click").mockImplementation(() => {});

    render(<Harness job={SEALED_JOB} />);
    await waitFor(() => expect(banner()).toHaveAttribute("data-integrity", "SEALED"));

    await userEvent.click(screen.getByRole("link", { name: /Signed bundle \(\.zip\)/ }));
    await waitFor(() => expect(create).toHaveBeenCalled());
    expect(screen.queryByTestId("bundle-export-error")).toBeNull();
    create.mockRestore();
    revoke.mockRestore();
    click.mockRestore();
  });

  it("waits for pending images inside the print iframe before calling print", async () => {
    const pngB64 = "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNk+M9QDwADhgGAWjR9awAAAABJRU5ErkJggg==";
    const jobWithHeatmap = {
      ...SEALED_JOB,
      raw_result: {
        ...SEALED_JOB.raw_result,
        raw_results: [
          {
            detector: "video-classifier",
            status: "ok",
            evidence: {
              heatmaps: [{ frame_index: 1, fake_score: 0.9, overlay_b64: pngB64 }],
            },
          },
        ],
      },
    };
    const sealedWithHeatmap = {
      ...SUMMARY,
      detector_outputs: jobWithHeatmap.raw_result.raw_results,
    };
    server.use(http.get("/api/reports/:id/bundle", () => HttpResponse.json(sealedWithHeatmap)));

    render(<Harness job={jobWithHeatmap} />);
    await waitFor(() => expect(banner()).toHaveAttribute("data-integrity", "SEALED"));

    await userEvent.click(screen.getByRole("button", { name: /Export PDF/ }));
    const frame = document.querySelector<HTMLIFrameElement>('iframe[title="forensic-report-print"]');
    expect(frame).not.toBeNull();

    const printSpy = vi.fn();
    const doc = document.implementation.createHTMLDocument("print");
    const img = doc.createElement("img");
    Object.defineProperty(img, "complete", { value: false });
    doc.body.appendChild(img);
    Object.defineProperty(frame!, "contentDocument", { value: doc, configurable: true });
    Object.defineProperty(frame!, "contentWindow", {
      value: { focus: vi.fn(), print: printSpy },
      configurable: true,
    });

    frame!.onload?.(new Event("load"));
    expect(printSpy).not.toHaveBeenCalled();

    img.dispatchEvent(new Event("load"));
    await waitFor(() => expect(printSpy).toHaveBeenCalledTimes(1));
  });
});
