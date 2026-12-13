# AEGIS Court-Admissible Report Bundle Specification (v2.0)

**Status:** Active (`AEGIS_COURT_BUNDLE_SPEC_V2`)  
**Compliance:** ISO/IEC 27037:2012, US Federal Rules of Evidence (FRE) Rule 902(13)/(14), RFC 3161  
**Producer:** [`security/forensics/evidence_vault.py`](../security/forensics/evidence_vault.py) (`export_signed_bundle` / `export_court_bundle`)  
**Offline Verifier:** [`tools/evidence_verifier/aegis_verify.py`](../tools/evidence_verifier/aegis_verify.py)  

---

## 1. Purpose

Single-file verdict reports (`verdict.json` or a rendered UI PDF) are insufficient in forensic litigation because any party can alter a probability score, rewrite a justification paragraph, replace a visual heatmap, or omit an unfavorable timeline segment without leaving evidence.

The **AEGIS Court-Admissible Report Bundle (v2.0)** packages every forensic artifact produced across ingestion, AI detection, multi-agent debate arbitration, Grad-CAM explainability, and ledger custody into a single portable ZIP archive sealed by:

1. A **Sequential SHA-256 Artifact Chain** binding every file in canonical sorted order.
2. An **HMAC-SHA256 / Ed25519 Signature** tying the manifest, artifact chain head, ledger record, and `hashes.sha256`.
3. A **Ledger Continuity Excerpt** (`ledger_excerpt.jsonl`) proving chain unbrokenness from `GENESIS_HASH` (plus optional signed off-node `checkpoint.json`).
4. An **RFC 3161 TimeStampToken** (`timestamp.tsr` + `timestamp.json`) cryptographically binding the bundle's `chain_head_sha256` and signature to an independent trusted time instant.

---

## 2. Bundle Directory Layout

```text
<record_id>_signed_bundle.zip
├── manifest.json                      # Bundle v2.0 index, versions, ledger link, artifact SHA-256 chain
├── report.html                        # Standalone court-admissible HTML5 report (with embedded overlays)
├── report.pdf                         # Portable PDF 1.4 summary report for courtroom exhibits
├── report.md                          # Markdown forensic summary
├── evidence.json                      # Full canonical VerificationRecord / IncidentRecord manifest
├── payload/
│   └── <sha256>.<ext>                 # Original content-addressed input media or primary frame blob
├── artifacts/
│   ├── narrative.json                 # Locked LLM forensic justification & cross-examination summary
│   ├── debate_transcript.json         # Complete multi-round agent debate transcript & hash
│   ├── versions.json                  # Detector model versions, weight SHA-256 fingerprints, calibration version
│   ├── timeline.json                  # Per-frame score series and flagged frames (>= 0.65)
│   └── heatmaps/
│       └── frame_<idx>.png            # Extracted Grad-CAM PNG overlays (for visual detectors)
├── ledger_excerpt.jsonl               # Contiguous slice of ledger.jsonl from record_index=1..K
├── hashes.sha256                      # POSIX-formatted SHA-256 manifest of all covered bundle files
├── bundle_signature.sig               # HMAC-SHA256 signature (+ v2.0 court_chain_signature)
├── timestamp.tsr                      # Raw DER RFC 3161 TimeStampToken (when TSA configured)
├── timestamp.json                     # RFC 3161 imprint metadata & claimed vs trusted time summary
├── seal.json                          # Optional Ed25519 asymmetric seal (+ TSA token)
├── checkpoint.json                    # Optional signed anti-truncation ledger checkpoint
└── verify_bundle.py                   # Embedded minimal verifier helper
```

---

## 3. Artifact Schemas

### 3.1 `manifest.json`
```json
{
  "bundle_spec_version": "2.0",
  "record_id": "VER-20261208-video-job12345-ab12cd34",
  "job_id": "job12345-...",
  "modality": "video",
  "created_at_utc": "2026-12-08T19:00:00.000000+00:00",
  "verdict": "SYNTHETIC",
  "calibrated_score": 0.9412,
  "calibration_version": "aegis-calibrator-v1.0",
  "model_versions": {"video-classifier": "df40-effnet-b0-v2"},
  "model_fingerprints": {"video-classifier": "<sha256>"},
  "ledger_chain": {
    "record_index": 3,
    "prev_record_hash": "<sha256>",
    "record_hash": "<sha256>"
  },
  "chain_genesis_sha256": "<sha256>",
  "chain_head_sha256": "<sha256>",
  "artifacts": [
    {
      "path": "artifacts/debate_transcript.json",
      "role": "debate_transcript",
      "sha256": "<sha256>",
      "byte_size": 1240,
      "chain_hash": "<sha256>"
    }
  ]
}
```

### 3.2 `artifacts/narrative.json` & `artifacts/debate_transcript.json`
- `narrative.json` stores `forensic_justification`, `judge_mode`, `llm_model`, `llm_fallback_used`, `guards_applied`, and `cross_examination_findings` matching `evidence.json["judge_transcript"]` (or `reasoning_narrative`, `camera_id`, `threat_type` for `IncidentRecord`).
- `debate_transcript.json` stores the full structured `rounds`, `debate_transcript_hash`, and `verdict` adjudication record matching `evidence.json`.

### 3.3 `artifacts/timeline.json` & `artifacts/heatmaps/frame_<idx>.png`
- Extracted directly from `detector_outputs[*].evidence` (as produced by AI Task 5).
- `timeline.json` preserves frame timestamps/scores and lists `flagged_frames` (score ≥ `0.65`).
- Each heatmap PNG byte payload is hashed inside `evidence.json`, `manifest.json`, and `hashes.sha256`.

### 3.4 `timestamp.tsr` and `timestamp.json`
- `imprint = SHA256(f"{chain_head_sha256}:{court_chain_signature}".encode("utf-8"))` (32 raw bytes).
- `timestamp.tsr` stores the DER-encoded RFC 3161 `TimeStampToken` (`CMS ContentInfo / SignedData / TSTInfo`).
- `timestamp.json` stores:
  ```json
  {
    "algorithm": "RFC3161-SHA256",
    "imprint_sha256": "<64-hex>",
    "imprint_target": "chain_head_sha256:court_chain_signature",
    "gen_time_utc": "2026-12-08T19:00:01+00:00",
    "claimed_created_at_utc": "2026-12-08T19:00:00.000000+00:00",
    "token_sha256": "<64-hex>"
  }
  ```

---

## 4. Cryptographic Construction

### 4.1 Sequential SHA-256 Artifact Chain
Given a canonical path-sorted sequence of artifacts $((p_1, r_1, h_1, s_1), \dots, (p_n, r_n, h_n, s_n))$ covering every file in the bundle except `manifest.json`, signatures, and timestamp wrappers:
$$A_0 = \text{SHA256}(\text{"AEGIS\_COURT\_BUNDLE\_V2|"} \mathbin{\|} \text{record\_id} \mathbin{\|} \text{"|"} \mathbin{\|} \text{record\_hash})$$
$$A_i = \text{SHA256}(A_{i-1} \mathbin{:} p_i \mathbin{:} h_i), \quad i = 1, \dots, n$$
$$\text{chain\_head\_sha256} = A_n$$

### 4.2 Signature Binding (`bundle_signature.sig`)
- Legacy compatibility field: `signature = HMAC-SHA256(K, f"{hashes_sha256}:{evidence_sha256}")`.
- v2.0 Court Chain signature: `court_chain_signature = HMAC-SHA256(K, f"{hashes_sha256}:{evidence_sha256}:{manifest_sha256}:{chain_head_sha256}")`.

---

## 5. Offline Verification & Tamper Pinpointing (`aegis_verify.py`)

Running `python tools/evidence_verifier/aegis_verify.py <bundle.zip> --verbose --inspect` executes with **zero network access and Python stdlib only**:

| Tamper Attack | Failing Check(s) | Reported `failed_artifacts` |
|---|---|---|
| **Edited narrative** (`artifacts/narrative.json` or `report.html` modified, even if `hashes.sha256` re-computed) | `manifest_hashes`, `artifact_chain`, or `bundle_signature` | `artifacts/narrative.json` / `report.html` |
| **Swapped Grad-CAM overlay** (`artifacts/heatmaps/frame_N.png` replaced, even if `manifest.json` re-chained & re-signed) | `manifest_hashes` or `artifact_chain` (cross-check vs `evidence.json`) | `artifacts/heatmaps/frame_N.png` |
| **Dropped record** (ledger entry deleted from `ledger_excerpt.jsonl` or tail truncated vs `checkpoint.json` or artifact dropped) | `ledger_continuity` or `artifact_presence` / `artifact_chain` | `ledger_excerpt.jsonl:record_index=K` or dropped file path |
| **Altered timestamp** (`timestamp.tsr` `genTime` bytes edited, `timestamp.json` edited, `created_at_utc` backdated > 120s, or wrong TSA cert) | `rfc3161_timestamp` | `timestamp.tsr` / `timestamp.json` |
