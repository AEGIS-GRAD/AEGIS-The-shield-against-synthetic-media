import { NextRequest, NextResponse } from "next/server";
import { getIngestionBaseUrl, getInjectHeaders } from "../_upstream";

export const dynamic = "force-dynamic";

export async function POST(req: NextRequest) {
  const base = getIngestionBaseUrl();
  try {
    const body = await req.json();
    const res = await fetch(`${base}/telemetry/inject`, {
      method: "POST",
      headers: getInjectHeaders(),
      body: JSON.stringify({
        attack_type: String(body?.attack_type || "prnu_splice"),
        camera_id: String(body?.camera_id || "camera-001"),
        frames: Number(body?.frames || 30),
      }),
      cache: "no-store",
      signal: AbortSignal.timeout(6000),
    });
    const payload = await res.json().catch(() => ({}));
    return NextResponse.json(payload, { status: res.status });
  } catch (err) {
    return NextResponse.json(
      {
        error: `Attack injection failed — ingestion gateway unreachable at ${base}`,
        detail: err instanceof Error ? err.message : String(err),
      },
      { status: 503 }
    );
  }
}
