// @vitest-environment node
import { describe, it, expect } from "vitest";
import fs from "fs";
import path from "path";
import { deflateRawSync } from "zlib";
import { readZipEntries, summarizeEvidenceBundle, ZipFormatError } from "@/lib/evidenceBundle";

const FIXTURE = path.join(__dirname, "../../test/fixtures/sealed_bundle.zip");
const SAMPLES = path.join(__dirname, "../../../../tools/evidence_verifier/sample_bundles");
const RECORD_ID = "VER-20261205-video-AEG-SEAL-72ad27e6";

/** Builds a minimal ZIP (one entry per file) — enough to exercise both methods. */
function makeZip(files: Record<string, Buffer>, method: 0 | 8 = 8): Buffer {
  const locals: Buffer[] = [];
  const central: Buffer[] = [];
  let offset = 0;
  for (const [name, data] of Object.entries(files)) {
    const nameBuf = Buffer.from(name);
    const comp = method === 8 ? deflateRawSync(data) : data;
    const lh = Buffer.alloc(30);
    lh.writeUInt32LE(0x04034b50, 0);
    lh.writeUInt16LE(method, 8);
    lh.writeUInt32LE(comp.length, 18);
    lh.writeUInt32LE(data.length, 22);
    lh.writeUInt16LE(nameBuf.length, 26);
    locals.push(lh, nameBuf, comp);
    const ch = Buffer.alloc(46);
    ch.writeUInt32LE(0x02014b50, 0);
    ch.writeUInt16LE(method, 10);
    ch.writeUInt32LE(comp.length, 20);
    ch.writeUInt32LE(data.length, 24);
    ch.writeUInt16LE(nameBuf.length, 28);
    ch.writeUInt32LE(offset, 42);
    central.push(ch, nameBuf);
    offset += 30 + nameBuf.length + comp.length;
  }
  const cd = Buffer.concat(central);
  const eocd = Buffer.alloc(22);
  eocd.writeUInt32LE(0x06054b50, 0);
  eocd.writeUInt16LE(Object.keys(files).length, 8);
  eocd.writeUInt16LE(Object.keys(files).length, 10);
  eocd.writeUInt32LE(cd.length, 12);
  eocd.writeUInt32LE(offset, 16);
  return Buffer.concat([...locals, cd, eocd]);
}

describe("readZipEntries", () => {
  it("reads every entry of a Python-written vault bundle", () => {
    const entries = readZipEntries(fs.readFileSync(FIXTURE));
    expect([...entries.keys()]).toEqual(
      expect.arrayContaining(["report.md", "evidence.json", "hashes.sha256", "bundle_signature.sig", "verify_bundle.py"])
    );
    expect([...entries.keys()].some((k) => k.startsWith("payload/"))).toBe(true);
  });

  it("supports STORED and DEFLATED entries", () => {
    for (const method of [0, 8] as const) {
      const entries = readZipEntries(makeZip({ "a.txt": Buffer.from("hello"), "dir/b.txt": Buffer.from("world") }, method));
      expect(entries.get("a.txt")?.toString()).toBe("hello");
      expect(entries.get("dir/b.txt")?.toString()).toBe("world");
    }
  });

  it("rejects non-ZIP input", () => {
    expect(() => readZipEntries(Buffer.from("definitely not a zip archive at all"))).toThrow(ZipFormatError);
    expect(() => readZipEntries(Buffer.alloc(4))).toThrow(ZipFormatError);
  });
});

describe("summarizeEvidenceBundle", () => {
  it("extracts the sealed chain and re-computes every checksum", () => {
    const s = summarizeEvidenceBundle(fs.readFileSync(FIXTURE), "x.zip");
    expect(s.record_id).toBe(RECORD_ID);
    expect(s.manifest_consistent).toBe(true);
    expect(s.hashes).toHaveLength(3);
    expect(s.hashes.every((h) => h.matches)).toBe(true);
    expect(s.input_hash).toMatch(/^[0-9a-f]{64}$/);
    expect(s.record_hash).toMatch(/^[0-9a-f]{64}$/);
    expect(s.bundle_signature_algorithm).toBe("HMAC-SHA256");
    expect(s.seal).toEqual({ present: false, alg: undefined, kid: undefined, node_id: undefined, has_tsa_token: false });
    expect(s.judge_transcript.rounds).toHaveLength(3);
    expect(s.detector_outputs[0].evidence.frame_evidence).toHaveLength(8);
  });

  it.each(["tampered_payload_swap.zip", "tampered_report_markdown.zip", "tampered_verdict_flip.zip"])(
    "flags %s as inconsistent",
    (name) => {
      const s = summarizeEvidenceBundle(fs.readFileSync(path.join(SAMPLES, name)), name);
      expect(s.manifest_consistent).toBe(false);
    }
  );

  it("throws when core artifacts are missing", () => {
    const zip = makeZip({ "evidence.json": Buffer.from("{}") });
    expect(() => summarizeEvidenceBundle(zip, "x.zip")).toThrow(/missing/);
  });

  it("throws on malformed evidence.json", () => {
    const zip = makeZip({
      "evidence.json": Buffer.from("{not json"),
      "bundle_signature.sig": Buffer.from("{}"),
      "hashes.sha256": Buffer.from(""),
    });
    expect(() => summarizeEvidenceBundle(zip, "x.zip")).toThrow(/not valid JSON/);
  });
});
