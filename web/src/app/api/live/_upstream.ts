export function getIngestionBaseUrl(): string {
  const raw =
    process.env.INGESTION_TELEMETRY_URL ||
    process.env.NEXT_PUBLIC_INGESTION_URL ||
    "http://localhost:8444";
  return raw.replace(/\/+$/, "");
}

export function getSocHeaders(): Record<string, string> {
  const headers: Record<string, string> = {};
  const socToken = process.env.AEGIS_SOC_TOKEN || process.env.INTERNAL_API_KEY || "";
  if (socToken) {
    headers["X-SOC-Token"] = socToken;
  }
  return headers;
}

export function getInjectHeaders(): Record<string, string> {
  const headers: Record<string, string> = {
    "Content-Type": "application/json",
  };
  const injectToken = process.env.AEGIS_TELEMETRY_INJECT_TOKEN || "";
  if (injectToken) {
    headers["X-Inject-Token"] = injectToken;
  }
  return headers;
}
