# AEGIS Independent Offline Evidence Verifier (`aegis_verify.py`)

A standalone, **zero-dependency**, air-gapped CLI verifier for AEGIS cryptographic evidence bundles.  
A reviewer, opposing counsel, or teammate can verify genuine and tampered bundles using **only `aegis_verify.py` and Python 3.10+** — with **no access** to the running AEGIS server, Docker containers, orchestrator DB, or third-party `pip` packages.

---

## 1. Quickstart (No AEGIS Stack Required)

Copy `aegis_verify.py` (or the `tools/evidence_verifier/` folder) to any machine with Python 3.10+ installed:

```bash
# Verify a single genuine bundle
python tools/evidence_verifier/aegis_verify.py tools/evidence_verifier/sample_bundles/genuine_video_bundle.zip --verbose --inspect

# Verify a tampered bundle (exits with code 1 and reports exact tampering check that failed)
python tools/evidence_verifier/aegis_verify.py tools/evidence_verifier/sample_bundles/tampered_verdict_flip.zip --verbose

# Verify all sample bundles in a directory at once
python tools/evidence_verifier/aegis_verify.py tools/evidence_verifier/sample_bundles/

# Emit structured JSON for automated pipelines / audit logs
python tools/evidence_verifier/aegis_verify.py tools/evidence_verifier/sample_bundles/genuine_multimodal_bundle.zip --json
```

You can also unzip any bundle to a folder and point `aegis_verify.py` at the extracted directory:

```bash
python tools/evidence_verifier/aegis_verify.py path/to/extracted_bundle_dir/ --verbose
```

---

## 2. What the Verifier Checks

Each unified AEGIS bundle (`*_signed_bundle.zip`) contains:
- `evidence.json` — full evidentiary record (`input_hash`, detector scores, `model_versions`, `calibration_version`, full 3-round `judge_transcript`, ledger hashes & record signature)
- `report.md` — human-readable court-admissible forensic narrative
- `payload/<sha256>.<ext>` — original raw media file or surveillance frame
- `hashes.sha256` — SHA-256 manifest covering `evidence.json`, `report.md`, and `payload/*`
- `bundle_signature.sig` — cryptographic HMAC-SHA256 seal binding `hashes.sha256` and `evidence.json`
- Optional `seal.json` / `checkpoint.json` — Ed25519 asymmetric node seal & RFC 3161 trusted timestamp

`aegis_verify.py` executes **six independent cryptographic checks** (all stdlib-only):

| Step | Check Name | What It Proves |
|---|---|---|
| 1 | `artifact_presence` | All mandatory bundle files (`evidence.json`, `report.md`, `hashes.sha256`, `bundle_signature.sig`, `payload/*`) are present. |
| 2 | `manifest_hashes` | Every file listed in `hashes.sha256` matches byte-for-byte, and critical files are not omitted from the manifest. |
| 3 | `bundle_signature` | `bundle_signature.sig` digests match the actual `hashes.sha256` and `evidence.json`, and the HMAC-SHA256 signature verifies via constant-time `hmac.compare_digest`. |
| 4 | `payload_binding` | The raw media/frame file inside `payload/` hashes to the exact `input_hash` / `primary_frame.sha256` claimed inside `evidence.json`. |
| 5 | `ledger_chain_hash` | Recomputes canonical `manifest_digest` and verifies `SHA256(prev_record_hash:record_id:created_at_utc:manifest_digest) == record_hash`. |
| 6 | `record_signature` | Verifies the ledger record's HMAC-SHA256 signature against `record_hash`. |
| 7 *(optional)* | `ed25519_seal` | When `--trusted-keys <trusted_keys.json>` (and optionally `--tsa-cert <tsa.pem>`) are supplied, verifies asymmetric Ed25519 origin authenticity and RFC 3161 trusted timestamping. |

### Exit Codes
- `0` — All target bundle(s) passed every cryptographic check.
- `1` — One or more bundle(s) failed verification (missing file, hash mismatch, forged signature, or broken ledger chain).
- `2` — Usage / CLI argument error (e.g., unreadable `--key-file` or empty target directory).

---

## 3. Expected Output Examples

### Genuine Bundle (`--verbose --inspect`)
```text
[PASS] tools\evidence_verifier\sample_bundles\genuine_video_bundle.zip
       Record ID: VER-20261124-video-demo-vid | Modality: video | Verdict: SYNTHETIC | Files Verified: 3
         [OK] artifact_presence: All required artifacts present (4 core files + payload/...)
         [OK] manifest_hashes: All 3 SHA-256 checksums matched byte-for-byte
         [OK] bundle_signature: HMAC-SHA256 bundle signature valid (...)
         [OK] payload_binding: Raw payload SHA-256 matches evidence manifest (...)
         [OK] ledger_chain_hash: Ledger chain hash valid (...)
         [OK] record_signature: Record HMAC-SHA256 signature valid (...)
```

### Tampered Bundle (`tampered_verdict_flip.zip --verbose`)
```text
[FAIL] tools\evidence_verifier\sample_bundles\tampered_verdict_flip.zip
       Reason: SHA-256 mismatch for 'evidence.json' (expected ..., got ...)
         [OK] artifact_presence: All required artifacts present (4 core files + payload/...)
         [XX] manifest_hashes: SHA-256 mismatch for 'evidence.json' (...)
```

---

## 4. Custom Signing Keys & Production Asymmetric Verification

For deployments using non-default HMAC keys or Ed25519 node keyrings:

**No default key (Month 4 Task 4, M3-L18).** Every bundle signature carries a `key_id`
(`hk-` + 16 hex, derived from the key without revealing it). The verifier picks the key the
bundle names and never assumes one:

- Bundle signed with a deployment key, no key supplied → `[FAIL]` naming the key ID to supply.
- Key supplied but its ID differs from the bundle's → `[FAIL] HMAC key ID mismatch` (wrong or rotated key).
- Bundle naming the old public development key, or a legacy bundle with no key ID (e.g. the
  `sample_bundles/`) → verified for integrity only and reported `authenticity NOT ESTABLISHED`.

A dev install without a configured key generates its own key at `<vault>/.keys/vault_hmac.key`;
pass that file with `--key-file` to verify bundles it exported.

```bash
# Custom HMAC secret via environment variable
AEGIS_VAULT_SIGNING_KEY="prod-hmac-secret" python tools/evidence_verifier/aegis_verify.py bundle.zip

# Custom HMAC key from file
python tools/evidence_verifier/aegis_verify.py bundle.zip --key-file /path/to/vault.key

# Full asymmetric Ed25519 + RFC 3161 TSA verification
python tools/evidence_verifier/aegis_verify.py bundle.zip --trusted-keys trusted_keys.json --tsa-cert tsa.pem

# Strict Court-Admissible Report Bundle v2.0 verification (checks report.html/pdf,
# sequential SHA-256 artifact_chain, ledger_continuity, RFC 3161 timestamp, and reports exact failed_artifacts)
python tools/evidence_verifier/aegis_verify.py bundle.zip --require-court-bundle --require-timestamp --verbose --inspect
```

See [`docs/court_admissible_bundle_spec.md`](../../docs/court_admissible_bundle_spec.md) for the complete Court-Admissible Report Bundle v2.0 artifact layout, sequential SHA-256 artifact chain formula, and tamper-pinpointing matrix (`failed_artifacts`).

---

### Integrity vs. authenticity (Month 3 pen-test PT3-E04)

Passing every check above proves the bundle was **not modified** since it was signed. It does
not prove **who** signed it. The default HMAC key is committed to the repository, so anyone with
the source code can mint a bundle that passes checks 1-6. The verifier therefore reports an
`authenticity` field (also in `--json`):

| `authenticity` | Meaning |
|---|---|
| `ESTABLISHED` | Ed25519 seal verified against `--trusted-keys` |
| `SHARED_SECRET` | HMAC verified with a private deployment key (`--key`, `--key-file`, `--key-env`) |
| `NOT_ESTABLISHED` | HMAC verified with the public development key - printed as a `WARNING` line |

For court use, run with `--require-authenticity`: bundles whose authenticity is `NOT_ESTABLISHED`
then fail with exit code `1`.

```bash
python tools/evidence_verifier/aegis_verify.py bundle.zip --trusted-keys trusted_keys.json --require-authenticity
```

---

### Air-gapped court verification (Month 4 Task 4)

`--trusted-keys` and `--tsa-cert` also work with **only this file**: when the AEGIS
repository modules and `cryptography` are not installed, the verifier checks Ed25519
seals, ECDSA P-256 / RSA / Ed25519 TSA signatures and the TSA certificate's
time-stamping EKU and validity window in pure Python. Copy `aegis_verify.py`,
this README, the deployment HMAC key file, `trusted_keys.json` and the TSA
certificate to the examiner machine, then run:

```bash
python aegis_verify.py exhibit.zip --key-file deployment.key \
  --trusted-keys trusted_keys.json --tsa-cert tsa.pem \
  --require-authenticity --require-court-bundle --require-timestamp \
  --expect-record-id VER-... --expect-input-sha256 <sha256 of the disputed media> --verbose
```

`--expect-record-id` / `--expect-input-sha256` bind the run to the case: a genuine
bundle for another record or other media (a replayed bundle) then fails with
`case_binding` and names `evidence.json`.

The verifier also cross-checks every court artifact that restates the locked
`evidence.json` record (`artifacts/narrative.json`, `artifacts/debate_transcript.json`,
`artifacts/versions.json`, `artifacts/timeline.json`, the Grad-CAM PNGs, and the
verdict / narrative in `report.html` and `report.md`), so an edit is named even when
the attacker re-hashed the manifest and re-signed with the HMAC key.

The full tamper matrix (8 tamper types, 28 variants, 3 genuine bundles) runs in
`tests/test_offline_tamper_matrix.py`; results are in
[`security/docs/week14/task04_offline_verifier_tamper_matrix.md`](../../security/docs/week14/task04_offline_verifier_tamper_matrix.md).

---

## 5. Independent Teammate Verification Protocol (Demo Sign-Off)

To validate zero-reliance portability, a second team member should perform this test on a clean shell (without starting Docker, Orchestrator, or reading `aegis_verify.py` source code):

1. Read only Sections 1–2 of this `README.md`.
2. Run each of the 11 sample bundles in [`sample_bundles/`](sample_bundles/MANIFEST.md) using `python tools/evidence_verifier/aegis_verify.py <bundle.zip> --verbose`.
3. Confirm that all **6 genuine bundles** exit `0` (`[PASS]`) and all **5 tampered bundles** exit `1` (`[FAIL]`) with clear diagnostic reasons:

| Bundle File | Expected Outcome | Verifier Exit Code | Teammate Verified? |
|---|---|---|---|
| `genuine_video_bundle.zip` | `[PASS]` (`video`, `SYNTHETIC`) | `0` | `[ ]` |
| `genuine_audio_bundle.zip` | `[PASS]` (`audio`, `SYNTHETIC`) | `0` | `[ ]` |
| `genuine_image_bundle.zip` | `[PASS]` (`image`, `AUTHENTIC`) | `0` | `[ ]` |
| `genuine_text_bundle.zip` | `[PASS]` (`text`, `SYNTHETIC`) | `0` | `[ ]` |
| `genuine_multimodal_bundle.zip` | `[PASS]` (`multimodal`, `SYNTHETIC`) | `0` | `[ ]` |
| `genuine_live_alert_bundle.zip` | `[PASS]` (`live_surveillance`, `HASH_CHAIN_BREAK`) | `0` | `[ ]` |
| `tampered_verdict_flip.zip` | `[FAIL]` (`manifest_hashes` mismatch on `evidence.json`) | `1` | `[ ]` |
| `tampered_payload_swap.zip` | `[FAIL]` (`manifest_hashes` mismatch on `payload/*`) | `1` | `[ ]` |
| `tampered_report_markdown.zip` | `[FAIL]` (`manifest_hashes` mismatch on `report.md`) | `1` | `[ ]` |
| `tampered_forged_signature.zip` | `[FAIL]` (`bundle_signature` HMAC failure) | `1` | `[ ]` |
| `tampered_missing_signature.zip` | `[FAIL]` (`artifact_presence` missing `.sig`) | `1` | `[ ]` |
