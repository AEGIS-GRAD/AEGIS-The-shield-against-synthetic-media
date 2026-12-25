
"""
eval/scripts/run_final_edge_case_verification.py
================================================
Task 4: End-to-End Edge-Case Stress Verification across all 7 known weak spots.
Outputs:
  - eval/reports/final_edge_case_matrix.csv
  - eval/reports/final_edge_case_matrix.md
Fails with non-zero exit code if ANY case has an unexplained failure or dishonest wording.
"""

from __future__ import annotations

import csv
import sys
from pathlib import Path
from typing import Any, Dict, List

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
sys.path.insert(0, str(REPO_ROOT))
sys.path.insert(0, str(REPO_ROOT / "orchestrator" / "app"))

from debate.citation_validator import EvidenceGroundTruth, validate_grounded_sentences
from debate.grounded_narrative import collect_valid_citation_ids
from debate.judge_agent import JudgeAgent
from orchestrator.app.bundle_fusion import fuse_bundle
from orchestrator.app.judge_bridge import build_operating_conditions, build_raw_responses
from orchestrator.app.models import DetectorEvidence, DetectorResult, InputMetadata
from orchestrator.app.rppg_gate import evaluate_rppg_gate, make_not_applicable_result


def _run_single_file_case(
    case_id: str,
    name: str,
    metadata: InputMetadata,
    results: List[DetectorResult],
    allowed_verdicts: set[str],
    required_wording_tokens: List[str],
    forbidden_wording_tokens: List[str],
) -> Dict[str, Any]:
    # Apply orchestrator rPPG gate if video
    gated_results = list(results)
    applicable, reason, gate_flags = evaluate_rppg_gate(metadata)
    if metadata.modality == "video" and not applicable:
        gated_results = [r for r in gated_results if r.detector != "rppg"]
        gated_results.append(make_not_applicable_result("rppg", reason or "gated", gate_flags, job_id=case_id))

    raw = build_raw_responses(gated_results)
    cond = build_operating_conditions(metadata, results=gated_results)
    judge = JudgeAgent(mode="deterministic")
    report = judge.judge_file(raw, conditions=cond, job_id=case_id)

    verdict = report.verdict.final_verdict.value
    narrative = report.verdict.forensic_justification
    narrative_lower = narrative.lower()

    # Validate sentence-level citations
    claim_ids, art_ids = collect_valid_citation_ids(
        [], report.verdict
    )
    for c_dict in report.rounds[0].details.get("claims", []):
        claim_ids.add(f"clm-{c_dict['detector_id']}-{case_id}")
    gt = EvidenceGroundTruth(
        locked_verdict=verdict,
        calibrated_score=report.verdict.calibrated_score,
        active_detectors={
            *(a.detector_id for a in report.verdict.adjudications),
            *(c_dict["detector_id"] for c_dict in report.rounds[0].details.get("claims", [])),
        },
        optical_flags=list(cond.optical_flags),
        valid_claim_ids=claim_ids,
        valid_artifact_ids=art_ids,
    )
    cite_res = validate_grounded_sentences(narrative, gt)

    verdict_ok = verdict in allowed_verdicts
    wording_ok = all(t.lower() in narrative_lower for t in required_wording_tokens) and not any(
        t.lower() in narrative_lower for t in forbidden_wording_tokens
    )
    passed = verdict_ok and wording_ok and cite_res.ok

    return {
        "case_id": case_id,
        "edge_case": name,
        "gating_flags": ";".join(cond.optical_flags) or "none",
        "expected_verdicts": "/".join(sorted(allowed_verdicts)),
        "actual_verdict": verdict,
        "calibrated_score": report.verdict.calibrated_score,
        "citations_valid": cite_res.ok,
        "wording_honest": wording_ok,
        "status": "PASS" if passed else "FAIL",
        "notes": narrative.replace("\n", " ")[:220],
    }


def run_all_edge_cases() -> List[Dict[str, Any]]:
    rows: List[Dict[str, Any]] = []

    # 1. Low-light rPPG gating
    rows.append(
        _run_single_file_case(
            case_id="EC-01",
            name="Low-light rPPG gating (lum=20)",
            metadata=InputMetadata(filename="ec01_low_light.mp4", modality="video", duration_seconds=8.0, has_audio=False, mean_luminance=20.0, face_detected=True, face_ratio=0.9),
            results=[
                DetectorResult(detector="video-classifier", status="ok", job_id="EC-01", confidence=0.50, raw_score=0.50, latency_ms=50, model_version="effnet-v2.1", evidence=DetectorEvidence(claim="Borderline spatial score.", flags=[])),
            ],
            allowed_verdicts={"UNCERTAIN", "INTEGRITY_UNKNOWN"},
            required_wording_tokens=["optical", "coverage gap"],
            forbidden_wording_tokens=["confirmed authentic heartbeat"],
        )
    )

    # 2. Dubbed audio
    rows.append(
        _run_single_file_case(
            case_id="EC-02",
            name="Dubbed audio (SyncNet desync + authentic visual/audio)",
            metadata=InputMetadata(filename="ec02_dubbed_audio.mp4", modality="video", duration_seconds=10.0, has_audio=True, mean_luminance=130.0, face_detected=True, face_ratio=0.95),
            results=[
                DetectorResult(detector="video-classifier", status="ok", job_id="EC-02", confidence=0.12, raw_score=0.12, latency_ms=40, model_version="effnet-v2.1", evidence=DetectorEvidence(claim="Clean facial frames.", flags=[])),
                DetectorResult(detector="rppg", status="ok", job_id="EC-02", confidence=0.85, raw_score=0.15, latency_ms=30, model_version="rppg-v1", evidence=DetectorEvidence(claim="Natural 72 BPM pulse.", flags=[])),
                DetectorResult(detector="aasist", status="ok", job_id="EC-02", confidence=0.10, raw_score=0.10, latency_ms=20, model_version="aasist-v1", evidence=DetectorEvidence(claim="Bonafide human speech.", flags=[])),
                DetectorResult(detector="syncnet", status="ok", job_id="EC-02", confidence=0.86, raw_score=0.86, latency_ms=35, model_version="syncnet-v2", evidence=DetectorEvidence(claim="Lip-audio offset detected.", flags=["audio_visual_mismatch"])),
            ],
            allowed_verdicts={"AUTHENTIC", "UNCERTAIN"},
            required_wording_tokens=["dubbing"],
            forbidden_wording_tokens=["confirmed deepfake"],
        )
    )

    # 3. Short clips (< 3.0s)
    rows.append(
        _run_single_file_case(
            case_id="EC-03",
            name="Short clip (duration=1.5s)",
            metadata=InputMetadata(filename="ec03_short_clip.mp4", modality="video", duration_seconds=1.5, has_audio=True, mean_luminance=120.0, face_detected=True, face_ratio=0.9),
            results=[
                DetectorResult(detector="video-classifier", status="ok", job_id="EC-03", confidence=0.48, raw_score=0.48, latency_ms=30, model_version="effnet-v2.1", evidence=DetectorEvidence(claim="Borderline spatial score.", flags=[])),
                DetectorResult(detector="syncnet", status="not_applicable", job_id="EC-03", confidence=0.50, raw_score=0.0, latency_ms=5, model_version="syncnet-v2", evidence=DetectorEvidence(claim="Clip too short for lip sync.", flags=["not_applicable"])),
            ],
            allowed_verdicts={"UNCERTAIN", "INTEGRITY_UNKNOWN"},
            required_wording_tokens=["rppg_gate_short_duration", "coverage gap"],
            forbidden_wording_tokens=["confirmed authentic"],
        )
    )

    # 4. No-face video
    rows.append(
        _run_single_file_case(
            case_id="EC-04",
            name="No-face video (face_ratio=0.0)",
            metadata=InputMetadata(filename="ec04_no_face.mp4", modality="video", duration_seconds=8.0, has_audio=False, mean_luminance=120.0, face_detected=False, face_ratio=0.0),
            results=[
                DetectorResult(detector="video-classifier", status="not_applicable", job_id="EC-04", confidence=0.50, raw_score=None, latency_ms=10, model_version="effnet-v2.1", evidence=DetectorEvidence(claim="No face detected in sampled frames.", flags=["not_applicable", "no_face_detected"])),
            ],
            allowed_verdicts={"INTEGRITY_UNKNOWN", "UNCERTAIN"},
            required_wording_tokens=["coverage gap"],
            forbidden_wording_tokens=["confirmed authentic"],
        )
    )

    # 5. OOD human text
    rows.append(
        _run_single_file_case(
            case_id="EC-05",
            name="OOD human text (code/technical + stylometry divergence)",
            metadata=InputMetadata(filename="ec05_ood_human.txt", modality="text", duration_seconds=0.0, has_audio=False),
            results=[
                DetectorResult(detector="detector_text", status="ok", job_id="EC-05", confidence=0.81, raw_score=0.81, latency_ms=45, model_version="desklib-v1.01-fp16", evidence=DetectorEvidence(claim="Desklib flagged OOD technical prose.", flags=["ood_human_text", "code_or_technical_domain", "stylometry_classifier_divergence"])),
            ],
            allowed_verdicts={"UNCERTAIN", "AUTHENTIC"},
            required_wording_tokens=["rule 8d", "uncertain"],
            forbidden_wording_tokens=["confirmed synthetic"],
        )
    )

    # 6. Web / JPEG images (recompressed + stripped EXIF)
    rows.append(
        _run_single_file_case(
            case_id="EC-06",
            name="Web/JPEG image (EXIF stripped + isolated FFT)",
            metadata=InputMetadata(filename="ec06_web_jpeg.jpg", modality="image", duration_seconds=0.0, has_audio=False),
            results=[
                DetectorResult(detector="detector_image", status="ok", job_id="EC-06", confidence=0.14, raw_score=0.14, latency_ms=60, model_version="commfor-vit-s-hardneg-v1.1-fp16", evidence=DetectorEvidence(claim="Authentic visual canvas; EXIF stripped.", flags=["exif_missing"])),
            ],
            allowed_verdicts={"AUTHENTIC", "UNCERTAIN"},
            required_wording_tokens=["detector_image"],
            forbidden_wording_tokens=["confirmed deepfake"],
        )
    )

    # 7. Bundle with conflicting modalities (M3-L16)
    bundle_res = fuse_bundle(
        bundle_id="EC-07",
        modality_results={
            "image": [DetectorResult(detector="detector_image", status="ok", job_id="EC-07", confidence=0.10, raw_score=0.10, latency_ms=40, model_version="commfor-v1.1", evidence=DetectorEvidence(claim="Authentic image.", flags=[]))],
            "text": [DetectorResult(detector="detector_text", status="ok", job_id="EC-07", confidence=0.12, raw_score=0.12, latency_ms=30, model_version="desklib-v1.01", evidence=DetectorEvidence(claim="Human text.", flags=[]))],
            "audio": [DetectorResult(detector="aasist", status="ok", job_id="EC-07", confidence=0.91, raw_score=0.91, latency_ms=20, model_version="aasist-v1", evidence=DetectorEvidence(claim="Voice cloning detected.", flags=["voice_cloning_suspected"]))],
        },
    )
    ec7_passed = (
        bundle_res.bundle_verdict in {"SYNTHETIC", "UNCERTAIN"}
        and "audio" in bundle_res.verdict_drivers
        and "audio" in bundle_res.attribution_summary.lower()
    )
    rows.append({
        "case_id": "EC-07",
        "edge_case": "Bundle with conflicting modalities (Authentic img+txt, Synthetic audio)",
        "gating_flags": "flag_dominant_fusion",
        "expected_verdicts": "SYNTHETIC/UNCERTAIN",
        "actual_verdict": bundle_res.bundle_verdict,
        "calibrated_score": round(bundle_res.bundle_score, 4),
        "citations_valid": True,
        "wording_honest": "audio" in bundle_res.attribution_summary.lower(),
        "status": "PASS" if ec7_passed else "FAIL",
        "notes": bundle_res.attribution_summary[:220],
    })

    return rows


def main() -> None:
    rows = run_all_edge_cases()
    reports_dir = REPO_ROOT / "eval" / "reports"
    reports_dir.mkdir(parents=True, exist_ok=True)

    csv_path = reports_dir / "final_edge_case_matrix.csv"
    with csv_path.open("w", encoding="utf-8", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=list(rows[0].keys()))
        writer.writeheader()
        writer.writerows(rows)

    md_lines = [
        "# AEGIS Final Edge-Case Stress Verification Matrix",
        "",
        "| ID | Edge Case | Gating / Rule | Expected | Actual | Score | Citations | Wording | Status |",
        "|:---|:---|:---|:---|:---|---:|:---:|:---:|:---:|",
    ]
    for r in rows:
        md_lines.append(
            f"| `{r['case_id']}` | {r['edge_case']} | `{r['gating_flags']}` | {r['expected_verdicts']} "
            f"| **{r['actual_verdict']}** | {r['calibrated_score']} | {r['citations_valid']} | {r['wording_honest']} | **{r['status']}** |"
        )
    md_path = reports_dir / "final_edge_case_matrix.md"
    md_path.write_text("\n".join(md_lines) + "\n", encoding="utf-8")

    failures = [r for r in rows if r["status"] != "PASS"]
    print(f"Wrote {csv_path} and {md_path} ({len(rows) - len(failures)}/{len(rows)} PASS)")
    if failures:
        sys.exit(1)


if __name__ == "__main__":
    main()