# Week 15 · Task 6 — Stage Signed Genuine and Tampered Court-Admissible Demo Bundles

> **Task Metadata**
> - **Task:** `Month 4 · Week 3 · Cybersecurity Task 6`
> - **Owner:** Yassine Eldaly
> - **Depends on:** Week 13 Task 5 (PR `#124`, merged), Week 14 Task 4 (PR `#129`, merged)
> - **Primary Artifacts:** [`tools/evidence_verifier/court_demo/`](../../../tools/evidence_verifier/court_demo/README.md), [`court_demo_checksums.sha256`](court_demo_checksums.sha256)

## Status

| Output | State |
|---|---|
| 3 genuine bundles (video, image, text) from real detections | Done |
| 5 tampered bundles: edited narrative (2), swapped overlay, altered timestamp, backdated record | Done |
| README, verification script, checksums stored outside the bundle folder | Done |
| Author's dry run: demo folder + `aegis_verify.py` copied alone, `python -I -S` | 8 of 8 as expected |
| **Teammate-run confirmation** | **Pending.** A teammate runs `verify_demo.py --confirm "Name"`; add the JSON it writes to this folder. |

The older `sample_bundles/` set stays as it is: its media and scores are placeholders, and the Week 12 docs refer to it.

## How the bundles were made
`stage_demo_bundles.py` starts the real video, rPPG, image and text detector services on localhost, scores three files
already in the repository, runs the Judge in deterministic mode, and seals the results in a `UnifiedEvidenceVault` with an
Ed25519 seal and an RFC 3161 timestamp. The Ed25519 and TSA private keys are deleted when it ends; only the public halves are committed.

It was run on Windows without Docker, using torch 2.15.0 and transformers 4.57.6 (the containers pin 2.14.1 and 5.25.0).
`ffprobe` was not installed, so clip duration, size and audio presence were read with OpenCV and the MP4 track list.

## Bugs found by using real detections

| # | Finding | Effect | Fix |
|---|---|---|---|
| F1 | `aegis_verify.py` compared the narrative in `report.md` one line at a time, but the Judge writes several lines when detectors disagree | **Genuine court bundles with a detector conflict were rejected** as `report.md diverges` | The whole narrative is compared. Edits to later lines are now caught and named too |
| F2 | `court_report.py` accepted the timeline only as an object, but `video-classifier` returns a list | Reports for real videos said "Flagged Frames: []" | Both forms are accepted |
| F3 | The HTML report read an overlay's `score`; the detector calls it `fake_score` | Every real overlay was captioned `score=N/A` | Both names are read |

Regression tests: `tools/evidence_verifier/tests/test_court_demo.py`, run by the existing step in `ci-tests.yml`.

## Open issue (not fixed here)
`orchestrator/app/dispatch.py` keeps only `claim` and `flags` from each detector. Bundles exported after a normal
`/orchestrate` request therefore contain **no Grad-CAM overlays and no timeline**. The staging script keeps the full
evidence itself, so the video demo bundle shows more than the live system currently exports.
