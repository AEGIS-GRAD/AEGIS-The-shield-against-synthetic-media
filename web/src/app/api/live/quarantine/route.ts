import { NextResponse } from "next/server";
import { getIngestionBaseUrl, getSocHeaders } from "../_upstream";

export const dynamic = "force-dynamic";

export async function GET() {
  const base = getIngestionBaseUrl();
  try {
    const res = await fetch(`${base}/telemetry/quarantine`, {
      headers: getSocHeaders(),
      cache: "no-store",
      signal: AbortSignal.timeout(5000),
    });
    const payload = await res.json().catch(() => ({}));
    return NextResponse.json(payload, { status: res.status });
  } catch (err) {
    return NextResponse.json(
      {
        cameras: {},
        error: `Ingestion telemetry unreachable at ${base}`,
        detail: err instanceof Error ? err.message : String(err),
      },
      { status: 503 }
    );
  }
}
