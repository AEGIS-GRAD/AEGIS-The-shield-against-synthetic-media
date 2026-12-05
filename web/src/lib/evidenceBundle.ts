/**
 * Minimal, dependency-free ZIP reader (server-side only — uses Node's zlib).
 *
 * Used to read the signed evidence bundle exported by the orchestrator vault
 * (`/vault/export/{record_id}`) so the report UI renders exactly the hashes that
 * `tools/evidence_verifier/aegis_verify.py` checks. Supports the two compression
 * methods Python's `zipfile` writes: STORED (0) and DEFLATED (8). No ZIP64.
 */
import { inflateRawSync } from "zlib";
import { createHash } from "crypto";
import type { SealedEvidenceSummary } from "@/lib/forensicReport";

const EOCD_SIG = 0x06054b50;
const CDIR_SIG = 0x02014b50;
const LOCAL_SIG = 0x04034b50;

/** Upper bound on any single decompressed entry (zip-bomb guard). */
export const MAX_ENTRY_BYTES = 64 * 1024 * 1024;

export class ZipFormatError extends Error {}

function findEocd(buf: Buffer): number {
  // EOCD is 22 bytes + up to 65535 bytes of comment, at the end of the archive.
  const minPos = Math.max(0, buf.length - 22 - 0xffff);
  for (let i = buf.length - 22; i >= minPos; i--) {
    if (buf.readUInt32LE(i) === EOCD_SIG) return i;
  }
  throw new ZipFormatError("Not a ZIP archive (end-of-central-directory record not found)");
}

/**
 * Reads every file entry of a ZIP archive into a map keyed by POSIX path.
 * Directory entries are skipped. Throws ZipFormatError on malformed input.
 */
export function readZipEntries(buf: Buffer): Map<string, Buffer> {
  if (buf.length < 22) throw new ZipFormatError("Archive too small");
  const eocd = findEocd(buf);
  const count = buf.readUInt16LE(eocd + 10);
  let ptr = buf.readUInt32LE(eocd + 16);
  const out = new Map<string, Buffer>();

  for (let n = 0; n < count; n++) {
    if (ptr + 46 > buf.length || buf.readUInt32LE(ptr) !== CDIR_SIG) {
      throw new ZipFormatError("Corrupt central directory");
    }
    const method = buf.readUInt16LE(ptr + 10);
    const compSize = buf.readUInt32LE(ptr + 20);
    const size = buf.readUInt32LE(ptr + 24);
    const nameLen = buf.readUInt16LE(ptr + 28);
    const extraLen = buf.readUInt16LE(ptr + 30);
    const commentLen = buf.readUInt16LE(ptr + 32);
    const localOff = buf.readUInt32LE(ptr + 42);
    const name = buf.subarray(ptr + 46, ptr + 46 + nameLen).toString("utf-8").replace(/\\/g, "/");
    ptr += 46 + nameLen + extraLen + commentLen;

    if (name.endsWith("/")) continue;
    if (size > MAX_ENTRY_BYTES) throw new ZipFormatError(`Entry '${name}' exceeds size limit`);
    if (localOff + 30 > buf.length || buf.readUInt32LE(localOff) !== LOCAL_SIG) {
      throw new ZipFormatError(`Corrupt local header for '${name}'`);
    }
    const dataStart = localOff + 30 + buf.readUInt16LE(localOff + 26) + buf.readUInt16LE(localOff + 28);
    const raw = buf.subarray(dataStart, dataStart + compSize);

    let data: Buffer;
    if (method === 0) data = Buffer.from(raw);
    else if (method === 8) data = inflateRawSync(raw, { maxOutputLength: MAX_ENTRY_BYTES });
    else throw new ZipFormatError(`Unsupported compression method ${method} for '${name}'`);

    if (data.length !== size) throw new ZipFormatError(`Size mismatch for '${name}'`);
    out.set(name, data);
  }
  return out;
}

// ── Signed bundle summary ────────────────────────────────────────────────────

const sha256 = (b: Buffer) => createHash("sha256").update(b).digest("hex");

function parseJson(entries: Map<string, Buffer>, name: string): any {
  const b = entries.get(name);
  if (!b) return null;
  try {
    return JSON.parse(b.toString("utf-8"));
  } catch {
    throw new ZipFormatError(`${name} is not valid JSON`);
  }
}

/**
 * Parses a signed evidence bundle ZIP (format: security/forensics/evidence_vault.py
 * `export_signed_bundle`) and re-computes every hashes.sha256 line against the bytes.
 * It does NOT verify HMAC/Ed25519 signatures (the web tier holds no signing key);
 * that is the job of tools/evidence_verifier/aegis_verify.py.
 */
export function summarizeEvidenceBundle(zip: Buffer, bundleFilename: string): SealedEvidenceSummary {
  const entries = readZipEntries(zip);
  const evidence = parseJson(entries, "evidence.json");
  const sig = parseJson(entries, "bundle_signature.sig");
  const hashesRaw = entries.get("hashes.sha256");
  if (!evidence || !sig || !hashesRaw) {
    throw new ZipFormatError("Bundle is missing evidence.json, bundle_signature.sig or hashes.sha256");
  }

  const hashes = hashesRaw
    .toString("utf-8")
    .split(/\r?\n/)
    .map((l) => l.trim())
    .filter(Boolean)
    .map((line) => {
      const m = line.match(/^([0-9a-fA-F]{64})\s+(.+)$/);
      const expected = (m?.[1] ?? "").toLowerCase();
      const path = (m?.[2] ?? line).trim().replace(/\\/g, "/");
      const data = entries.get(path);
      return { path, sha256: expected, matches: Boolean(m && data && sha256(data) === expected) };
    });

  const sealDoc = parseJson(entries, "seal.json");
  const seal = sealDoc?.seal ?? null;
  const recordId = String(evidence.verification_id || evidence.incident_id || "");

  return {
    bundle_filename: bundleFilename,
    record_id: recordId,
    job_id: String(evidence.job_id ?? ""),
    created_at_utc: String(evidence.created_at_utc ?? ""),
    modality: String(evidence.modality ?? ""),
    input_filename: String(evidence.input_filename ?? ""),
    input_hash: String(evidence.input_hash || evidence.primary_frame?.sha256 || ""),
    verdict: String(evidence.verdict || evidence.threat_type || ""),
    calibrated_score: typeof evidence.calibrated_score === "number" ? evidence.calibrated_score : null,
    calibration_version: String(evidence.calibration_version ?? ""),
    siem_alert_tier: String(evidence.siem_alert_tier ?? ""),
    model_versions: evidence.model_versions ?? {},
    model_fingerprints: evidence.model_fingerprints ?? {},
    record_index: typeof evidence.record_index === "number" ? evidence.record_index : null,
    prev_record_hash: String(evidence.prev_record_hash ?? ""),
    record_hash: String(evidence.record_hash ?? ""),
    record_signature: String(evidence.signature ?? ""),
    bundle_signature: String(sig.signature ?? ""),
    bundle_signature_algorithm: String(sig.algorithm ?? ""),
    hashes,
    manifest_consistent:
      hashes.length > 0 &&
      hashes.every((h) => h.matches) &&
      ["evidence.json", "report.md"].every((p) => hashes.some((h) => h.path === p)) &&
      hashes.some((h) => h.path.startsWith("payload/")) &&
      sig.evidence_sha256 === sha256(entries.get("evidence.json")!) &&
      sig.hashes_sha256 === sha256(hashesRaw),
    seal: {
      present: Boolean(seal && seal.sig),
      alg: seal?.alg,
      kid: seal?.kid,
      node_id: seal?.node_id,
      has_tsa_token: Boolean(seal?.tst),
    },
    judge_transcript: evidence.judge_transcript ?? {},
    detector_outputs: Array.isArray(evidence.detector_outputs) ? evidence.detector_outputs : [],
  };
}
