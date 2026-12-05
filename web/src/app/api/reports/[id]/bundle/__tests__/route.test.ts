// @vitest-environment node
import { describe, it, expect, beforeEach, afterEach, vi } from "vitest";
import fs from "fs";
import os from "os";
import path from "path";
import { http, HttpResponse } from "msw";
import { NextRequest } from "next/server";
import { server } from "@/test/msw/server";
import { GET } from "../route";

const RECORD_ID = "VER-20261205-video-AEG-SEAL-72ad27e6";
const FIXTURE = fs.readFileSync(path.join(__dirname, "../../../../../../test/fixtures/sealed_bundle.zip"));
const VAULT = "http://localhost:8000/vault/export/:id";

const jobs = [
  { id: "AEG-SEALED", file: "a.mp4", raw_result: { evidence_sealed: true, evidence_record_id: RECORD_ID } },
  { id: "AEG-UNSEALED", file: "b.mp4", raw_result: { evidence_sealed: false, evidence_error: "Evidence vault unavailable" } },
  { id: "AEG-WRONG", file: "c.mp4", raw_result: { evidence_sealed: true, evidence_record_id: "VER-someone-else" } },
  { id: "AEG-BADID", file: "d.mp4", raw_result: { evidence_sealed: true, evidence_record_id: "../../etc/passwd" } },
];

let tmp: string;
const call = (id: string, format?: string) =>
  GET(new NextRequest(`http://localhost:3000/api/reports/${id}/bundle${format ? `?format=${format}` : ""}`), {
    params: Promise.resolve({ id }),
  });

beforeEach(() => {
  tmp = fs.mkdtempSync(path.join(os.tmpdir(), "aegis-web-"));
  fs.mkdirSync(path.join(tmp, ".jobs"));
  fs.writeFileSync(path.join(tmp, ".jobs", "jobs.json"), JSON.stringify(jobs));
  vi.spyOn(process, "cwd").mockReturnValue(tmp);
});

afterEach(() => {
  vi.restoreAllMocks();
  fs.rmSync(tmp, { recursive: true, force: true });
});

describe("GET /api/reports/[id]/bundle", () => {
  it("streams the vault's signed ZIP byte-for-byte with the API key kept server-side", async () => {
    let seenKey: string | null = null;
    let seenId = "";
    server.use(
      http.get(VAULT, ({ request, params }) => {
        seenKey = request.headers.get("x-api-key");
        seenId = String(params.id);
        return new HttpResponse(FIXTURE, { headers: { "Content-Type": "application/zip" } });
      })
    );
    const res = await call("AEG-SEALED");
    expect(res.status).toBe(200);
    expect(res.headers.get("content-type")).toBe("application/zip");
    expect(res.headers.get("content-disposition")).toBe(`attachment; filename="${RECORD_ID}_signed_bundle.zip"`);
    expect(res.headers.get("cache-control")).toBe("no-store");
    expect(Buffer.from(await res.arrayBuffer()).equals(FIXTURE)).toBe(true);
    expect(seenKey).toBeTruthy();
    expect(seenId).toBe(RECORD_ID);
  });

  it("returns the parsed bundle summary", async () => {
    server.use(http.get(VAULT, () => new HttpResponse(FIXTURE)));
    const res = await call("AEG-SEALED", "summary");
    expect(res.status).toBe(200);
    const body = await res.json();
    expect(body).toMatchObject({ record_id: RECORD_ID, manifest_consistent: true });
    expect(body.hashes).toHaveLength(3);
  });

  it("404s for demo / unknown reports — they have no bundle", async () => {
    const res = await call("clean_baseline");
    expect(res.status).toBe(404);
    expect((await res.json()).detail).toMatch(/Demo reports have no signed bundle/);
  });

  it("409s for a real verdict that was never sealed", async () => {
    const res = await call("AEG-UNSEALED");
    expect(res.status).toBe(409);
    expect((await res.json()).error).toBe("not_sealed");
  });

  it("rejects a malformed stored record id before calling the vault", async () => {
    const res = await call("AEG-BADID");
    expect(res.status).toBe(422);
  });

  it("rejects an unknown format", async () => {
    expect((await call("AEG-SEALED", "pdf")).status).toBe(400);
  });

  it("refuses a bundle for a different record than the job's", async () => {
    server.use(http.get(VAULT, () => new HttpResponse(FIXTURE)));
    const res = await call("AEG-WRONG");
    expect(res.status).toBe(502);
    expect((await res.json()).error).toBe("record_mismatch");
  });

  it("maps vault failures", async () => {
    server.use(http.get(VAULT, () => new HttpResponse(null, { status: 404 })));
    expect((await call("AEG-SEALED")).status).toBe(404);
    server.use(http.get(VAULT, () => new HttpResponse(null, { status: 500 })));
    expect((await call("AEG-SEALED")).status).toBe(502);
    server.use(http.get(VAULT, () => new HttpResponse("not a zip")));
    expect((await (await call("AEG-SEALED")).json()).error).toBe("bad_bundle");
    server.use(http.get(VAULT, () => HttpResponse.error()));
    expect((await (await call("AEG-SEALED")).json()).error).toBe("vault_unreachable");
  });
});
