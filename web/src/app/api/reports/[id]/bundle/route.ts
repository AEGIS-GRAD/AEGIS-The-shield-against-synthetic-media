import { NextRequest, NextResponse } from "next/server";
import fs from "fs";
import path from "path";
import { sealedRecordId } from "@/lib/forensicReport";
import { summarizeEvidenceBundle, ZipFormatError } from "@/lib/evidenceBundle";

export const dynamic = "force-dynamic";
export const runtime = "nodejs";

const ORCHESTRATOR_URL =
  process.env.ORCHESTRATOR_URL || process.env.NEXT_PUBLIC_ORCHESTRATOR_URL || "http://localhost:8000";
const INTERNAL_API_KEY = process.env.INTERNAL_API_KEY || "aegis-secret-key-change-in-prod";

/** Same confinement the orchestrator applies (PT3-E02); rejected here first. */
const RECORD_ID_RE = /^[A-Za-z0-9_.-]{1,128}$/;

function findStoredJob(id: string): any | null {
  try {
    const file = path.join(process.cwd(), ".jobs", "jobs.json");
    const jobs = JSON.parse(fs.readFileSync(file, "utf-8"));
    return Array.isArray(jobs) ? jobs.find((j: any) => j?.id === id || j?.job_id === id) ?? null : null;
  } catch {
    return null;
  }
}

const err = (status: number, error: string, detail: string) =>
  NextResponse.json({ error, detail }, { status, headers: { "Cache-Control": "no-store" } });

/**
 * GET /api/reports/{id}/bundle[?format=zip|summary]
 *
 * Proxies the orchestrator's signed evidence bundle export (`/vault/export/{record_id}`)
 * for a REAL, SEALED job, keeping the internal API key server-side.
 *   - format=zip (default): the signed ZIP, byte-for-byte as the vault produced it
 *     (this is what tools/evidence_verifier/aegis_verify.py verifies).
 *   - format=summary: the parsed bundle contents used to render the report's hash chain.
 * Demo or unsealed jobs never get a bundle.
 */
export async function GET(req: NextRequest, ctx: { params: Promise<{ id: string }> }) {
  const { id } = await ctx.params;
  const format = new URL(req.url).searchParams.get("format") || "zip";
  if (format !== "zip" && format !== "summary") {
    return err(400, "bad_format", "format must be 'zip' or 'summary'");
  }

  const job = findStoredJob(id);
  if (!job) {
    return err(404, "not_found", `No real analysis '${id}' is stored. Demo reports have no signed bundle.`);
  }
  const recordId = sealedRecordId({ ...job, is_demo: false });
  if (!recordId) {
    return err(
      409,
      "not_sealed",
      "This verdict was not sealed in the evidence vault, so no signed bundle exists. Re-run the analysis once the vault is available."
    );
  }
  if (!RECORD_ID_RE.test(recordId)) {
    return err(422, "bad_record_id", "Stored evidence record id is malformed.");
  }

  let upstream: Response;
  try {
    upstream = await fetch(`${ORCHESTRATOR_URL}/vault/export/${encodeURIComponent(recordId)}`, {
      headers: { "X-API-Key": INTERNAL_API_KEY },
      cache: "no-store",
      signal: AbortSignal.timeout ? AbortSignal.timeout(30000) : undefined,
    });
  } catch (e: any) {
    return err(502, "vault_unreachable", `Evidence vault export failed: ${e?.message || "network error"}`);
  }
  if (!upstream.ok) {
    return err(
      upstream.status === 404 ? 404 : 502,
      upstream.status === 404 ? "record_missing" : "vault_error",
      `Evidence vault returned HTTP ${upstream.status} for record ${recordId}.`
    );
  }

  const zip = Buffer.from(await upstream.arrayBuffer());
  const filename = `${recordId}_signed_bundle.zip`;
  let summary;
  try {
    summary = summarizeEvidenceBundle(zip, filename);
  } catch (e) {
    const detail = e instanceof ZipFormatError ? e.message : "unreadable bundle";
    return err(502, "bad_bundle", `Vault returned an invalid evidence bundle: ${detail}`);
  }
  if (summary.record_id !== recordId) {
    return err(502, "record_mismatch", `Vault returned a bundle for '${summary.record_id}', expected '${recordId}'.`);
  }

  if (format === "summary") {
    return NextResponse.json(summary, { headers: { "Cache-Control": "no-store" } });
  }
  return new NextResponse(new Uint8Array(zip), {
    status: 200,
    headers: {
      "Content-Type": "application/zip",
      "Content-Disposition": `attachment; filename="${filename}"`,
      "Content-Length": String(zip.length),
      "Cache-Control": "no-store",
      "X-AEGIS-Record-Id": recordId,
    },
  });
}
