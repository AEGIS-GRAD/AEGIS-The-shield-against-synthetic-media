"""
M4 W3 Cyber Task 6: the committed demo bundle set, its verification script, and
regressions found by staging bundles from real detections.
"""

from __future__ import annotations

import json
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

_VERIFIER_DIR = Path(__file__).resolve().parent.parent
_REPO_ROOT = _VERIFIER_DIR.parent.parent
for _p in (str(_VERIFIER_DIR), str(_REPO_ROOT)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from aegis_verify import verify_bundle  # noqa: E402
from court_demo.stage_demo_bundles import _read_zip, _reseal_with_hmac_key, _write_zip  # noqa: E402
from security.forensics.court_report import extract_flagged_timeline, render_court_report_html  # noqa: E402
from security.forensics.evidence_vault import DEFAULT_SIGNING_KEY, UnifiedEvidenceVault  # noqa: E402

DEMO = _VERIFIER_DIR / "court_demo"
CHECKSUMS = _REPO_ROOT / "security" / "docs" / "week15" / "court_demo_checksums.sha256"


@pytest.fixture()
def handout(tmp_path):
    """What a teammate receives: the demo folder, the tool, and the checksum list kept apart."""
    demo = tmp_path / "handout" / "court_demo"
    shutil.copytree(DEMO, demo, ignore=shutil.ignore_patterns("__pycache__", "stage_demo_bundles.py"))
    shutil.copy2(_VERIFIER_DIR / "aegis_verify.py", demo / "aegis_verify.py")
    listing = tmp_path / "court_demo_checksums.sha256"
    shutil.copy2(CHECKSUMS, listing)

    def run(*extra):
        return subprocess.run([sys.executable, "-I", "-S", "verify_demo.py", "--checksums", str(listing), *extra],
                              cwd=demo, capture_output=True, text=True, timeout=120)
    return demo, run


def test_demo_set_verifies_with_only_the_handout(handout):
    demo, run = handout
    proc = run("--confirm", "CI Runner")
    assert proc.returncode == 0, proc.stdout + proc.stderr
    record = json.loads((demo / "confirmation_ci_runner.json").read_text(encoding="utf-8"))
    assert record["all_as_expected"] and record["checksum_problems"] == []
    assert sorted(r["got"] for r in record["results"]) == ["FAIL"] * 5 + ["PASS"] * 3


def test_script_reports_a_swapped_bundle(handout):
    demo, run = handout
    shutil.copy2(demo / "bundles" / "tampered_text_edited_narrative.zip", demo / "bundles" / "genuine_text.zip")
    proc = run()
    assert proc.returncode == 1
    assert "genuine_text.zip: checksum mismatch" in proc.stdout
    assert "UNEXPECTED" in proc.stdout


def test_script_reports_replaced_trust_anchors(handout):
    demo, run = handout
    with open(demo / "trust" / "tsa.pem", "ab") as fh:
        fh.write(b"\n")
    proc = run()
    assert proc.returncode == 1 and "trust/tsa.pem: checksum mismatch" in proc.stdout


NARRATIVE = "ARBITRATION RULING (POLARITY_INVERSION): \nConflict between detectors. \nScore 0.46, UNCERTAIN."


def _conflict_bundle(tmp_path) -> Path:
    vault = UnifiedEvidenceVault(vault_dir=tmp_path / "vault", signing_key=DEFAULT_SIGNING_KEY)
    rec = vault.store_verification(
        job_id="job-multiline", modality="text", input_filename="a.txt", input_bytes=b"text", verdict="UNCERTAIN",
        calibrated_score=0.46, detector_outputs=[], model_versions={},
        judge_transcript={"forensic_justification": NARRATIVE, "rounds": []})
    return vault.export_court_bundle(rec.verification_id, output_zip_path=tmp_path / "multi.zip")


def test_multiline_judge_narrative_is_not_a_false_reject(tmp_path):
    """The Judge writes several lines when detectors disagree; only the first was compared."""
    res = verify_bundle(_conflict_bundle(tmp_path), require_court_bundle=True)
    assert res.is_valid, res.error_reason


@pytest.mark.parametrize("old,new", [
    (b"\nScore 0.46, UNCERTAIN.", b"\nScore 0.02, AUTHENTIC."),   # a later line
    (b"Conflict between detectors. ", b""),                         # a removed line
    (b"UNCERTAIN.\n", b"UNCERTAIN. Media is authentic.\n"),         # text appended to the last line
])
def test_edit_after_first_narrative_line_is_named(tmp_path, old, new):
    files = _read_zip(_conflict_bundle(tmp_path))
    assert old in files["report.md"]
    files["report.md"] = files["report.md"].replace(old, new)
    files.setdefault("seal.json", b"{}")
    _reseal_with_hmac_key(files, DEFAULT_SIGNING_KEY)
    _write_zip(tmp_path / "edited.zip", files)
    res = verify_bundle(tmp_path / "edited.zip", require_court_bundle=True)
    assert not res.is_valid and res.failed_artifacts == ["report.md"]


def test_report_lists_flagged_frames_from_the_real_detector_timeline():
    """video-classifier returns its timeline as a list; the report used to print no flagged frames."""
    timeline = [{"orig_frame_index": 0, "fake_score": 0.2}, {"orig_frame_index": 40, "fake_score": 0.91}]
    assert extract_flagged_timeline(timeline)["flagged_frames"] == [40]
    page = render_court_report_html(object(), manifest={}, timeline=timeline,
                                    heatmaps=[{"orig_frame_index": 40, "fake_score": 0.91}])
    assert "[40]" in page and "(score=0.91)" in page
