import { NextRequest } from "next/server";
import { getIngestionBaseUrl } from "../_upstream";

export const dynamic = "force-dynamic";

export async function GET(req: NextRequest) {
  const base = getIngestionBaseUrl();
  try {
    const upstream = await fetch(`${base}/telemetry/stream`, {
      headers: { Accept: "text/event-stream" },
      cache: "no-store",
      signal: req.signal,
    });
    if (!upstream.ok || !upstream.body) {
      return new Response(
        `data: ${JSON.stringify({ event: "ERROR", message: `Upstream telemetry returned ${upstream.status}` })}\n\n`,
        {
          status: 502,
          headers: {
            "Content-Type": "text/event-stream",
            "Cache-Control": "no-cache, no-transform",
          },
        }
      );
    }

    return new Response(upstream.body, {
      status: 200,
      headers: {
        "Content-Type": "text/event-stream",
        "Cache-Control": "no-cache, no-transform",
        Connection: "keep-alive",
        "X-Accel-Buffering": "no",
      },
    });
  } catch (err) {
    return new Response(
      `data: ${JSON.stringify({
        event: "ERROR",
        message: `Ingestion SSE unreachable at ${base}`,
        detail: err instanceof Error ? err.message : String(err),
      })}\n\n`,
      {
        status: 503,
        headers: {
          "Content-Type": "text/event-stream",
          "Cache-Control": "no-cache, no-transform",
        },
      }
    );
  }
}
