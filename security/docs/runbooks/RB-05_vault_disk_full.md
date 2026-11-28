# RB-05 Evidence vault disk full

**Drill:** DR-5 (`test_dr5_*`) · **Owner:** Cyber (Yassin, forensics / chain of evidence)

## What you see
- Prometheus: `AegisEvidenceNotSealed` (`aegis_evidence_seal_failures_total{reason="disk_full"}`).
- API: `/orchestrate` still answers, but with `"evidence_sealed": false` and
  `"evidence_error": "Evidence could not be sealed: [Errno 28] No space left on device"`.
- Logs: `CRITICAL ... Verdict returned WITHOUT sealed evidence`.

## What AEGIS already did
- **Analysis stays up**, but every response says plainly whether its verdict is sealed evidence.
  Before Week 12 a full disk was a silent warning.
- **The vault stays consistent.** The drill fills the disk in the middle of the blob write, the
  manifest write and the ledger append:
  - a torn ledger line is rolled back (or cut on the next start), so the hash chain is never forked;
  - blobs are written to a temp file and renamed, so a truncated file never sits under a content hash;
  - a partial manifest is removed.

  `verify_vault_integrity()` passes after the failure, and the record indexes continue without a gap.

## What you do
1. Confirm: `df -h /vault` (orchestrator) and `df -h /data` (ingestion).
2. **Free space without touching evidence.** Never delete anything under `blobs/`,
   `verifications/`, `incidents/` or `ledger.jsonl`. Instead, either:
   - grow the volume, or
   - move whole old cases off the box with the export bundle
     (`GET /vault/export/{record_id}`), verify each with
     `python tools/evidence_verifier/aegis_verify.py <bundle> --require-authenticity`, then
     archive them following the retention policy in `docs/data_governance.md`.
3. Check integrity before reopening:
   ```python
   from security.forensics.evidence_vault import UnifiedEvidenceVault
   print(UnifiedEvidenceVault(vault_dir="/vault").verify_vault_integrity())
   ```
4. **Re-run every job that came back with `evidence_sealed: false`.** Their verdicts are not
   court-usable until they are re-sealed. Search the logs for `WITHOUT sealed evidence` to get the job ids.

## How you know it is fixed
- A test upload returns `"evidence_sealed": true` with an `evidence_record_id`.
- `aegis_evidence_seal_failures_total` stops increasing.

## Evidence note
If the log shows `Repaired torn tail of ledger.jsonl`, record it in the case notes. It proves an
unacknowledged write was discarded, not that a record was removed.
