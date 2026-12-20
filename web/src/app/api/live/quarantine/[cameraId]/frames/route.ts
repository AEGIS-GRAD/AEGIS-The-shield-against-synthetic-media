import { NextRequest, NextResponse } from "next/server";
import { getIngestionBaseUrl, getSocHeaders } from "../../../_upstream";

export const dynamic = "force-dynamic";

export async function GET(
  _req: NextRequest,
  context: { params: Promise<{ cameraId: string }> }
) {
  const { cameraId } = await context.params;
  const base = getIngestionBaseUrl();
  const encodedId = encodeURIComponent(cameraId);

  try {
    const [attackerRes, realRes] = await Promise.all([
      // Public attacker-facing plane: intentionally sends NO SOC auth headers
      fetch(`${base}/live/frame/${encodedId}`, {
        cache: "no-store",
        signal: AbortSignal.timeout(4000),
      }).catch(() => null),
      // SOC-only sealed real camera frame
      fetch(`${base}/telemetry/quarantine/${encodedId}/real-frame`, {
        headers: getSocHeaders(),
        cache: "no-store",
        signal: AbortSignal.timeout(4000),
      }).catch(() => null),
    ]);

    const attackerFrame =
      attackerRes && attackerRes.ok
        ? await attackerRes.json().catch(() => null)
        : null;
    const realFrame =
      realRes && realRes.ok ? await realRes.json().catch(() => null) : null;

    return NextResponse.json({
      camera_id: cameraId,
      attacker_frame: attackerFrame,
      real_frame: realFrame,
      attacker_status: attackerRes?.status ?? 503,
      real_status: realRes?.status ?? 503,
      fetched_at: new Date().toISOString(),
    });
  } catch (err) {
    return NextResponse.json(
      {
        camera_id: cameraId,
        attacker_frame: null,
        real_frame: null,
        error: err instanceof Error ? err.message : String(err),
      },
      { status: 503 }
    );
  }
}
