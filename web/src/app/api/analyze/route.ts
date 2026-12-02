import { NextRequest, NextResponse } from "next/server";

export const dynamic = "force-dynamic";

const ORCHESTRATOR_URL =
  process.env.ORCHESTRATOR_URL ||
  process.env.NEXT_PUBLIC_ORCHESTRATOR_URL ||
  "http://localhost:8000";

const INTERNAL_API_KEY =
  process.env.INTERNAL_API_KEY || "aegis-secret-key-change-in-prod";

/**
 * Health check proxy to avoid exposing orchestrator endpoint or internal tokens to browser.
 */
export async function GET() {
  try {
    const res = await fetch(`${ORCHESTRATOR_URL}/health`, {
      method: "GET",
      signal: AbortSignal.timeout ? AbortSignal.timeout(2000) : undefined,
    });
    const data = await res.json().catch(() => ({}));
    return NextResponse.json(data, { status: res.status });
  } catch (err: any) {
    return NextResponse.json(
      { status: "unreachable", error: err.message },
      { status: 503 }
    );
  }
}

/**
 * Forwards media analysis requests to Orchestrator with server-side internal API key.
 */
export async function POST(req: NextRequest) {
  try {
    const contentType = req.headers.get("content-type") || "";
    let body: any;
    const forwardHeaders: Record<string, string> = {
      "X-API-Key": INTERNAL_API_KEY,
    };

    if (contentType.includes("multipart/form-data")) {
      const formData = await req.formData();
      body = formData;
    } else {
      const rawText = await req.text();
      body = rawText;
      forwardHeaders["Content-Type"] = contentType || "application/json";
    }

    const res = await fetch(`${ORCHESTRATOR_URL}/orchestrate`, {
      method: "POST",
      headers: forwardHeaders,
      body,
      signal: AbortSignal.timeout ? AbortSignal.timeout(120000) : undefined,
    });

    const data = await res.json().catch(() => ({}));
    return NextResponse.json(data, { status: res.status });
  } catch (err: any) {
    return NextResponse.json(
      { error: "Failed to forward request to Orchestrator", detail: err.message },
      { status: 502 }
    );
  }
}
