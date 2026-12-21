import { NextRequest, NextResponse } from "next/server";
import { getIngestionBaseUrl, getSocHeaders } from "../../../_upstream";

export const dynamic = "force-dynamic";

export async function POST(
  req: NextRequest,
  context: { params: Promise<{ cameraId: string }> }
) {
  const { cameraId } = await context.params;
  const base = getIngestionBaseUrl();
  try {
    const body = await req.json();
    const res = await fetch(
      `${base}/telemetry/quarantine/${encodeURIComponent(cameraId)}/release`,
      {
        method: "POST",
        headers: {
          "Content-Type": "application/json",
          ...getSocHeaders(),
        },
        body: JSON.stringify({
          operator_id: String(body?.operator_id || "soc-operator"),
          reason: String(body?.reason || "Manual SOC clearance"),
        }),
        cache: "no-store",
        signal: AbortSignal.timeout(5000),
      }
    );
    const payload = await res.json().catch(() => ({}));
    return NextResponse.json(payload, { status: res.status });
  } catch (err) {
    return NextResponse.json(
      {
        error: `Failed to release quarantine for ${cameraId}`,
        detail: err instanceof Error ? err.message : String(err),
      },
      { status: 503 }
    );
  }
}
