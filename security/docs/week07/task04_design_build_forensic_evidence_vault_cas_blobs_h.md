# Week 07 · Task 4 — Design & Build Forensic Evidence Vault (CAS Blobs + Hash Ledger)

> **Task Metadata**
> - **Task:** `Week 07 · Task 4` (`M2 · W3 · T4`)
> - **Owner:** Omar Alaa
> - **Completed:** `N/A`
> - **Commit(s):** `ab8f396 PR #58 (2026-10-17) · design: docs/forensic_storage_design.md`
> - **Primary Artifacts:** `security/forensics/evidence_vault.py`, `docs/forensic_storage_design.md`, `security/tests/test_evidence_vault.py`

---

## Summary
Implemented append-only Content-Addressed Storage and SHA-256 hash-chained ledger manifests with ZIP evidence export for live alerts.

## Problem & Threat Context
Simply logging 'camera 1 attacked' in SQL isn't court-admissible if the raw video frames vanish or a rogue admin edits DB rows silently.

## What Was Built
- **SurveillanceEvidenceVault:** Stores raw evidence frames by SHA-256 under blobs/, appends hash-chained records to ledger.jsonl, and exports self-verifying ZIP bundles.
  - *Solves:* Preserves immutable chain-of-custody artifacts aligned with ISO/IEC 27037 & FRE 902.

## How It Works
1. Hash raw frame bytes -> store once at blobs/<sha[:2]>/<sha>.ext.
2. Chain incident JSON record to previous ledger record's hash (prev_record_hash -> record_hash).
3. Sign ledger & package export_signed_bundle() ZIP containing hashes.sha256 + verify_bundle.py.

## Engineering Rationale
Month 2 shipped with symmetric default HMAC key and lacked cross-process ledger locks; Month 3 Task 4 (`M3W3T4`) added fcntl/msvcrt locks, Ed25519 seals, and RFC 3161 timestamps.

## Key Metrics & Outcomes
| Metric | Measurement |
|---|---|
| `7 passed` | test_evidence_vault.py |
| `CAS SHA-256` | Deduplicated immutable blobs |

## Verification & Evidence

```bash
pytest security/tests/test_evidence_vault.py -v
```

**Observed Outcome:** 7 passed checking CAS deduplication, hash chain continuity, tamper localization, and ZIP export.

### Referenced Code & Config Files
- [`security/forensics/evidence_vault.py`](../../../security/forensics/evidence_vault.py)
- [`docs/forensic_storage_design.md`](../../../docs/forensic_storage_design.md)
- [`security/tests/test_evidence_vault.py`](../../../security/tests/test_evidence_vault.py)
