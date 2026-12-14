"""
Tests for Task 5: Court-Admissible Report Bundles & Offline Verification.

Covers:
  1. Full v2.0 genuine court bundle export (HTML/PDF reports, JSON manifest,
     Grad-CAM PNG overlays, flagged-frame timeline, LLM narrative, debate
     transcript, model/calibration versions, ledger excerpt, HMAC + Ed25519 seal,
     and RFC 3161 TimeStampToken).
  2. All four required tamper vectors pinpointing the exact failing artifact(s):
     - edited narrative (`artifacts/narrative.json`, `report.html`, even re-hashed)
     - swapped Grad-CAM overlay (`artifacts/heatmaps/frame_0.png`, even re-signed)
     - dropped record (deleted entry from `ledger_excerpt.jsonl`, tail truncation, dropped artifact)
     - altered timestamp (`timestamp.tsr` genTime byte flip, `timestamp.json` edit,
       backdated `created_at_utc` skew, untrusted `--tsa-cert`)
  3. Pure-stdlib offline verification when `asn1crypto` / `security.forensics.timestamping`
     is unavailable.
"""

from __future__ import annotations

import base64
import datetime as dt
import hashlib
import hmac
import json
import subprocess
import sys
import zipfile
from pathlib import Path
from typing import Callable, Dict

import pytest
from cryptography.hazmat.primitives import serialization

_TESTS_DIR = Path(__file__).resolve().parent
_VERIFIER_DIR = _TESTS_DIR.parent
_REPO_ROOT = _VERIFIER_DIR.parent.parent
_CLI_PATH = _VERIFIER_DIR / "aegis_verify.py"

for _p in (str(_VERIFIER_DIR), str(_REPO_ROOT)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import aegis_verify  # noqa: E402
from security.forensics.court_report import CourtTimestampAuthority  # noqa: E402
from security.forensics.evidence_vault import DEFAULT_SIGNING_KEY, UnifiedEvidenceVault  # noqa: E402
from security.forensics.keyring import SigningKeyring  # noqa: E402
from security.forensics.sealing import EvidenceSealer  # noqa: E402

# Minimal valid 1x1 RGB PNG bytes (two distinct frames for swapped-overlay tests)
_PNG_A = (
    b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01"
    b"\x08\x02\x00\x00\x00\x90wS\xde\x00\x00\x00\x0cIDATx\x9cc\xf8\xcf\xc0\x00\x00\x03\x01\x01\x00"
    b"\xc9\xfe\x92\xef\x00\x00\x00\x00IEND\xaeB`\x82"
)
_PNG_B = (
    b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01"
    b"\x08\x02\x00\x00\x00\x90wS\xde\x00\x00\x00\x0cIDATx\x9cc`\xa0\x00\x00\x00\x04\x00\x01"
    b"\x27\x34\x27\x0a\x00\x00\x00\x00IEND\xaeB`\x82"
)


def _rewrite_zip(src: Path, dst: Path, mutator: Callable[[Dict[str, bytes]], None]) -> Path:
    with zipfile.ZipFile(src, "r") as zf:
        files = {name: zf.read(name) for name in zf.namelist()}
    mutator(files)
    with zipfile.ZipFile(dst, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for name, data in files.items():
            zf.writestr(name, data)
    return dst


def _recompute_v2_hashes_and_sig(files: Dict[str, bytes], *, update_manifest: bool = True, signing_key: bytes = DEFAULT_SIGNING_KEY) -> None:
    """Simulates a sophisticated attacker with the public HMAC key attempting to re-sign tampered files."""
    if update_manifest and "manifest.json" in files:
        mf = json.loads(files["manifest.json"].decode("utf-8"))
        ev = json.loads(files["evidence.json"].decode("utf-8"))
        rid = mf["record_id"]
        cur = hashlib.sha256(f"AEGIS_COURT_BUNDLE_V2|{rid}|{ev['record_hash']}".encode("utf-8")).hexdigest()
        for ent in mf["artifacts"]:
            raw = files[ent["path"]]
            sha = hashlib.sha256(raw).hexdigest()
            ent["sha256"] = sha
            ent["byte_size"] = len(raw)
            cur = hashlib.sha256(f"{cur}:{ent['path']}:{sha}".encode("utf-8")).hexdigest()
            ent["chain_hash"] = cur
        mf["chain_head_sha256"] = cur
        files["manifest.json"] = json.dumps(mf, indent=2, sort_keys=True).encode("utf-8")

    # Rebuild hashes.sha256 over existing covered paths
    old_lines = [l.strip().split(None, 1)[1] for l in files["hashes.sha256"].decode("utf-8").splitlines() if l.strip()]
    new_lines = [f"{hashlib.sha256(files[p]).hexdigest()}  {p}" for p in old_lines if p in files]
    files["hashes.sha256"] = ("\n".join(new_lines) + "\n").encode("utf-8")

    hs = hashlib.sha256(files["hashes.sha256"]).hexdigest()
    es = hashlib.sha256(files["evidence.json"]).hexdigest()
    sig_doc = json.loads(files["bundle_signature.sig"].decode("utf-8"))
    sig_doc["hashes_sha256"] = hs
    sig_doc["evidence_sha256"] = es
    sig_doc["signature"] = hmac.new(signing_key, f"{hs}:{es}".encode("utf-8"), hashlib.sha256).hexdigest()
    if "manifest.json" in files:
        mf = json.loads(files["manifest.json"].decode("utf-8"))
        ms = hashlib.sha256(files["manifest.json"]).hexdigest()
        ch = mf["chain_head_sha256"]
        sig_doc["manifest_sha256"] = ms
        sig_doc["chain_head_sha256"] = ch
        sig_doc["court_chain_signature"] = hmac.new(signing_key, f"{hs}:{es}:{ms}:{ch}".encode("utf-8"), hashlib.sha256).hexdigest()
    files["bundle_signature.sig"] = json.dumps(sig_doc, indent=2).encode("utf-8")


@pytest.fixture
def court_fixture(tmp_path: Path):
    keyring = SigningKeyring(tmp_path / "keys", passphrase=b"court-test-pass")
    tsa = CourtTimestampAuthority()
    sealer = EvidenceSealer(keyring, node_id="aegis-court-node-01", tsa=tsa)
    # No default key any more (Task 4): sign with the explicit public dev key, the one the
    # re-signing attacker below knows, and hand the same key to the verifier.
    vault = UnifiedEvidenceVault(vault_dir=tmp_path / "vault", signing_key=DEFAULT_SIGNING_KEY, sealer=sealer)

    trusted_keys_path = tmp_path / "published" / "trusted_keys.json"
    keyring.export_trusted(trusted_keys_path)
    tsa_cert_path = tmp_path / "published" / "tsa.pem"
    tsa_cert_path.parent.mkdir(parents=True, exist_ok=True)
    tsa_cert_path.write_bytes(tsa.cert.public_bytes(serialization.Encoding.PEM))

    # Store 3 records so ledger_excerpt.jsonl has multi-record chain continuity
    vault.store_verification(
        job_id="job-prior-0001",
        modality="text",
        input_filename="prior1.txt",
        input_bytes=b"Prior human text baseline sample",
        verdict="AUTHENTIC",
        calibrated_score=0.05,
        detector_outputs=[{"detector": "detector_text", "status": "ok", "raw_score": 0.05, "confidence": 0.95}],
        model_versions={"detector_text": "deberta-v3-lora-v1"},
        judge_transcript={"judge_mode": "deterministic", "rounds": [], "forensic_justification": "Authentic text baseline."},
    )
    vault.store_verification(
        job_id="job-prior-0002",
        modality="audio",
        input_filename="prior2.wav",
        input_bytes=b"RIFF_PRIOR_AUDIO_SAMPLE",
        verdict="AUTHENTIC",
        calibrated_score=0.08,
        detector_outputs=[{"detector": "aasist", "status": "ok", "raw_score": 0.08, "confidence": 0.92}],
        model_versions={"aasist": "aasist-v2"},
        judge_transcript={"judge_mode": "deterministic", "rounds": [], "forensic_justification": "Authentic acoustic baseline."},
    )

    hm_sha = hashlib.sha256(_PNG_A).hexdigest()
    heatmaps_payload = [
        {
            "frame_index": 0,
            "orig_frame_index": 0,
            "score": 0.93,
            "overlay_b64": base64.b64encode(_PNG_A).decode("ascii"),
            "sha256": hm_sha,
        }
    ]
    timeline_payload = {
        "frame_scores": [
            {"frame_index": 0, "score": 0.93},
            {"frame_index": 1, "score": 0.88},
            {"frame_index": 2, "score": 0.21},
        ],
        "flagged_frames": [0, 1],
    }
    evidence_block = {
        "claim": "Spatial facial blending boundary detected across frames 0-1",
        "flags": ["BOUNDARY_BLENDING", "GRADCAM_FACE_HIGHLIGHT"],
        "heatmaps": heatmaps_payload,
        "timeline": timeline_payload,
        "artifact_hashes": {
            "heatmaps_sha256": hashlib.sha256(json.dumps(heatmaps_payload, sort_keys=True).encode("utf-8")).hexdigest(),
            "timeline_sha256": hashlib.sha256(json.dumps(timeline_payload, sort_keys=True).encode("utf-8")).hexdigest(),
        },
    }

    target_rec = vault.store_verification(
        job_id="job-court-0003",
        modality="video",
        input_filename="suspect_clip.mp4",
        input_bytes=b"\x00\x00\x00\x18ftypmp42FAKE_SUSPECT_VIDEO",
        verdict="SYNTHETIC",
        calibrated_score=0.9412,
        detector_outputs=[
            {
                "detector": "video-classifier",
                "status": "ok",
                "raw_score": 0.93,
                "confidence": 0.96,
                "latency_ms": 42.1,
                "evidence": evidence_block,
            }
        ],
        model_versions={"video-classifier": "df40-effnet-b0-v2"},
        model_fingerprints={"video-classifier": "a" * 64},
        calibration_version="aegis-calibrator-v2.1",
        judge_transcript={
            "judge_mode": "llm_agentic_judge",
            "llm_model": "gpt-4o-mini",
            "llm_fallback_used": False,
            "debate_transcript_hash": "b" * 64,
            "guards_applied": ["G1_INTEGRITY_FLOOR", "G2_CALIBRATION_LOCK"],
            "forensic_justification": "SYNTHETIC verdict confirmed by DF40 spatial artifacts and Grad-CAM evidence.",
            "cross_examination_findings": [],
            "rounds": [
                {"round_number": 1, "round_name": "Opening Claims", "summary": "Video classifier flagged face blending."},
                {"round_number": 2, "round_name": "Arbitration Synthesis", "summary": "Locked SYNTHETIC verdict at 0.9412."},
            ],
        },
        siem_alert_tier="P1_CRITICAL",
    )

    bundle_zip = vault.export_court_bundle(
        target_rec.verification_id,
        output_zip_path=tmp_path / "genuine_court_bundle.zip",
    )
    return {
        "tmp_path": tmp_path,
        "vault": vault,
        "tsa": tsa,
        "tsa_cert": tsa_cert_path,
        "trusted_keys": trusted_keys_path,
        "record": target_rec,
        "bundle_zip": bundle_zip,
    }


def test_genuine_court_bundle_contains_all_artifacts_and_passes_offline_cli(court_fixture):
    bundle_zip = court_fixture["bundle_zip"]
    trusted_keys = str(court_fixture["trusted_keys"])
    tsa_cert = str(court_fixture["tsa_cert"])

    with zipfile.ZipFile(bundle_zip, "r") as zf:
        names = set(zf.namelist())
        expected_entries = {
            "manifest.json",
            "report.html",
            "report.pdf",
            "report.md",
            "evidence.json",
            "hashes.sha256",
            "bundle_signature.sig",
            "ledger_excerpt.jsonl",
            "timestamp.tsr",
            "timestamp.json",
            "seal.json",
            "checkpoint.json",
            "artifacts/narrative.json",
            "artifacts/debate_transcript.json",
            "artifacts/versions.json",
            "artifacts/timeline.json",
            "artifacts/heatmaps/frame_0.png",
        }
        assert expected_entries <= names
        pdf_bytes = zf.read("report.pdf")
        assert pdf_bytes.startswith(b"%PDF-1.4")
        assert b"%%EOF" in pdf_bytes[-32:]
        html_text = zf.read("report.html").decode("utf-8")
        assert "SYNTHETIC" in html_text
        assert "data:image/png;base64," in html_text
        excerpt_lines = [l for l in zf.read("ledger_excerpt.jsonl").decode("utf-8").splitlines() if l.strip()]
        assert len(excerpt_lines) == 3

    res = aegis_verify.verify_bundle(
        bundle_zip,
        signing_key=DEFAULT_SIGNING_KEY,
        trusted_keys_path=trusted_keys,
        tsa_cert_paths=[tsa_cert],
        require_authenticity=True,
        require_court_bundle=True,
        require_timestamp=True,
    )
    assert res.is_valid is True, res.error_reason
    assert res.failed_artifacts == []
    assert res.summary.court_bundle_version == "2.0"
    assert res.summary.hmac_key_id == aegis_verify.PUBLIC_DEV_KEY_ID
    assert res.summary.has_rfc3161_timestamp is True
    assert res.summary.authenticity == aegis_verify.AUTH_ESTABLISHED
    check_names = {c.name for c in res.checks}
    assert {"artifact_chain", "ledger_continuity", "rfc3161_timestamp", "ed25519_seal"} <= check_names

    proc = subprocess.run(
        [
            sys.executable,
            str(_CLI_PATH),
            str(bundle_zip),
            "--key", DEFAULT_SIGNING_KEY.decode("utf-8"),
            "--trusted-keys", trusted_keys,
            "--tsa-cert", tsa_cert,
            "--require-authenticity",
            "--require-court-bundle",
            "--require-timestamp",
            "--verbose",
            "--inspect",
            "--json",
        ],
        capture_output=True,
        text=True,
    )
    assert proc.returncode == 0, proc.stderr + proc.stdout
    parsed = json.loads(proc.stdout)
    assert parsed["all_valid"] is True
    assert parsed["results"][0]["failed_artifacts"] == []


def test_tamper_edited_narrative_pinpoints_exact_artifact(court_fixture):
    src = court_fixture["bundle_zip"]
    tmp = court_fixture["tmp_path"]

    # 1a. Raw edit of artifacts/narrative.json
    tampered_1 = _rewrite_zip(
        src,
        tmp / "tampered_narrative_json.zip",
        lambda f: f.__setitem__("artifacts/narrative.json", f["artifacts/narrative.json"].replace(b"SYNTHETIC", b"AUTHENTIC")),
    )
    res1 = aegis_verify.verify_bundle(tampered_1, signing_key=DEFAULT_SIGNING_KEY, require_court_bundle=True)
    assert res1.is_valid is False
    assert "artifacts/narrative.json" in res1.failed_artifacts

    # 1b. Raw edit of report.html narrative
    tampered_2 = _rewrite_zip(
        src,
        tmp / "tampered_report_html.zip",
        lambda f: f.__setitem__("report.html", f["report.html"].replace(b"DF40 spatial artifacts", b"totally clean frames")),
    )
    res2 = aegis_verify.verify_bundle(tampered_2, signing_key=DEFAULT_SIGNING_KEY, require_court_bundle=True)
    assert res2.is_valid is False
    assert "report.html" in res2.failed_artifacts

    # 1c. Sophisticated attacker edits narrative.json and re-hashes/re-signs manifest+sig with default HMAC key,
    #     leaving locked evidence.json untouched -> caught by cross-artifact narrative check!
    def _resign_narrative(f: Dict[str, bytes]) -> None:
        nar = json.loads(f["artifacts/narrative.json"].decode("utf-8"))
        nar["forensic_justification"] = "Edited claim: media appears authentic."
        f["artifacts/narrative.json"] = json.dumps(nar, indent=2, sort_keys=True).encode("utf-8")
        _recompute_v2_hashes_and_sig(f)

    tampered_3 = _rewrite_zip(src, tmp / "tampered_narrative_resigned.zip", _resign_narrative)
    res3 = aegis_verify.verify_bundle(tampered_3, signing_key=DEFAULT_SIGNING_KEY, require_court_bundle=True)
    assert res3.is_valid is False
    assert "artifacts/narrative.json" in res3.failed_artifacts


def test_tamper_swapped_overlay_pinpoints_heatmap_file(court_fixture):
    src = court_fixture["bundle_zip"]
    tmp = court_fixture["tmp_path"]

    # 2a. Direct byte swap of Grad-CAM PNG overlay
    tampered_1 = _rewrite_zip(
        src,
        tmp / "tampered_overlay_direct.zip",
        lambda f: f.__setitem__("artifacts/heatmaps/frame_0.png", _PNG_B),
    )
    res1 = aegis_verify.verify_bundle(tampered_1, signing_key=DEFAULT_SIGNING_KEY, require_court_bundle=True)
    assert res1.is_valid is False
    assert "artifacts/heatmaps/frame_0.png" in res1.failed_artifacts

    # 2b. Attacker swaps frame_0.png AND updates manifest.json + hashes.sha256 + bundle_signature.sig
    def _resign_overlay(f: Dict[str, bytes]) -> None:
        f["artifacts/heatmaps/frame_0.png"] = _PNG_B
        _recompute_v2_hashes_and_sig(f)

    tampered_2 = _rewrite_zip(src, tmp / "tampered_overlay_resigned.zip", _resign_overlay)
    res2 = aegis_verify.verify_bundle(tampered_2, signing_key=DEFAULT_SIGNING_KEY, require_court_bundle=True)
    assert res2.is_valid is False
    assert "artifacts/heatmaps/frame_0.png" in res2.failed_artifacts


def test_tamper_dropped_record_and_dropped_artifact_pinpointed(court_fixture):
    src = court_fixture["bundle_zip"]
    tmp = court_fixture["tmp_path"]

    # 3a. Drop record #2 from ledger_excerpt.jsonl and re-hash hashes/manifest/sig
    def _drop_middle_ledger_record(f: Dict[str, bytes]) -> None:
        lines = [l for l in f["ledger_excerpt.jsonl"].decode("utf-8").splitlines() if l.strip()]
        del lines[1]  # drop prior2
        f["ledger_excerpt.jsonl"] = ("\n".join(lines) + "\n").encode("utf-8")
        _recompute_v2_hashes_and_sig(f)

    tampered_1 = _rewrite_zip(src, tmp / "tampered_dropped_ledger_record.zip", _drop_middle_ledger_record)
    res1 = aegis_verify.verify_bundle(tampered_1, signing_key=DEFAULT_SIGNING_KEY, require_court_bundle=True)
    assert res1.is_valid is False
    assert any("ledger_excerpt.jsonl" in a for a in res1.failed_artifacts)

    # 3b. Drop tail entry against checkpoint.json
    def _truncate_tail(f: Dict[str, bytes]) -> None:
        lines = [l for l in f["ledger_excerpt.jsonl"].decode("utf-8").splitlines() if l.strip()]
        del lines[-1]
        f["ledger_excerpt.jsonl"] = ("\n".join(lines) + "\n").encode("utf-8")
        _recompute_v2_hashes_and_sig(f)

    tampered_2 = _rewrite_zip(src, tmp / "tampered_truncated_tail.zip", _truncate_tail)
    res2 = aegis_verify.verify_bundle(tampered_2, signing_key=DEFAULT_SIGNING_KEY, require_court_bundle=True)
    assert res2.is_valid is False
    assert any("ledger_excerpt.jsonl" in a for a in res2.failed_artifacts)

    # 3c. Drop timeline.json artifact entirely from the ZIP
    tampered_3 = _rewrite_zip(
        src,
        tmp / "tampered_dropped_timeline.zip",
        lambda f: f.pop("artifacts/timeline.json", None),
    )
    res3 = aegis_verify.verify_bundle(tampered_3, signing_key=DEFAULT_SIGNING_KEY, require_court_bundle=True)
    assert res3.is_valid is False
    assert "artifacts/timeline.json" in res3.failed_artifacts


def test_tamper_altered_timestamp_pinpointed(court_fixture, tmp_path: Path):
    src = court_fixture["bundle_zip"]
    tmp = court_fixture["tmp_path"]
    tsa_cert = str(court_fixture["tsa_cert"])

    # 4a. Flip byte inside GeneralizedTime of raw DER timestamp.tsr (stdlib check catches messageDigest mismatch!)
    def _mutate_tsr(f: Dict[str, bytes]) -> None:
        raw = bytearray(f["timestamp.tsr"])
        # ASN.1 GeneralizedTime tag 0x18, length 0x0f (15), starting with "20"
        pos = raw.find(b"\x18\x0f20")
        assert pos != -1, "GeneralizedTime tag 0x18 0x0f 20.. not found in timestamp.tsr"
        # Mutate the last digit of the year (e.g. 2026 -> 2025)
        raw[pos + 5] = ord("5") if raw[pos + 5] != ord("5") else ord("4")
        f["timestamp.tsr"] = bytes(raw)

    tampered_1 = _rewrite_zip(src, tmp / "tampered_tsr_bytes.zip", _mutate_tsr)
    res1 = aegis_verify.verify_bundle(tampered_1, signing_key=DEFAULT_SIGNING_KEY, require_timestamp=True)
    assert res1.is_valid is False
    assert "timestamp.tsr" in res1.failed_artifacts

    # 4a-bis. Even if attacker updates timestamp.json token_sha256 to match mutated timestamp.tsr,
    # pure-stdlib DER messageDigest check catches TSTInfo alteration!
    def _mutate_tsr_and_meta(f: Dict[str, bytes]) -> None:
        _mutate_tsr(f)
        doc = json.loads(f["timestamp.json"].decode("utf-8"))
        doc["token_sha256"] = hashlib.sha256(f["timestamp.tsr"]).hexdigest()
        f["timestamp.json"] = json.dumps(doc, indent=2, sort_keys=True).encode("utf-8")

    tampered_1b = _rewrite_zip(src, tmp / "tampered_tsr_and_meta.zip", _mutate_tsr_and_meta)
    res1b = aegis_verify.verify_bundle(tampered_1b, signing_key=DEFAULT_SIGNING_KEY, require_timestamp=True)
    assert res1b.is_valid is False
    assert "timestamp.tsr" in res1b.failed_artifacts
    assert "messageDigest" in (res1b.error_reason or "")

    # 4b. Alter timestamp.json gen_time_utc while keeping timestamp.tsr intact
    def _edit_ts_json(f: Dict[str, bytes]) -> None:
        doc = json.loads(f["timestamp.json"].decode("utf-8"))
        doc["gen_time_utc"] = "2024-01-01T00:00:00+00:00"
        f["timestamp.json"] = json.dumps(doc, indent=2, sort_keys=True).encode("utf-8")

    tampered_2 = _rewrite_zip(src, tmp / "tampered_ts_json.zip", _edit_ts_json)
    res2 = aegis_verify.verify_bundle(tampered_2, signing_key=DEFAULT_SIGNING_KEY, require_timestamp=True)
    assert res2.is_valid is False
    assert "timestamp.json" in res2.failed_artifacts

    # 4c. Rogue TSA cert supplied on verification -> rejected by --tsa-cert anchor check
    rogue_tsa = CourtTimestampAuthority()
    rogue_pem = tmp_path / "rogue_tsa.pem"
    rogue_pem.write_bytes(rogue_tsa.cert.public_bytes(serialization.Encoding.PEM))
    res3 = aegis_verify.verify_bundle(src, signing_key=DEFAULT_SIGNING_KEY, tsa_cert_paths=[str(rogue_pem)], require_timestamp=True)
    assert res3.is_valid is False
    assert "timestamp.tsr" in res3.failed_artifacts

    # 4d. Insider backdates evidence.json created_at_utc by 2 days and re-chains HMAC -> caught by RFC 3161 skew check
    def _backdate_created(f: Dict[str, bytes]) -> None:
        ev = json.loads(f["evidence.json"].decode("utf-8"))
        rid = ev["verification_id"]
        old_dt = dt.datetime.fromisoformat(ev["created_at_utc"].replace("Z", "+00:00"))
        new_ts = (old_dt - dt.timedelta(days=2)).isoformat()
        ev["created_at_utc"] = new_ts
        ev["record_hash"] = ""
        ev["signature"] = ""
        md = hashlib.sha256(json.dumps(ev, sort_keys=True).encode("utf-8")).hexdigest()
        rh = hashlib.sha256(f"{ev['prev_record_hash']}:{rid}:{new_ts}:{md}".encode("utf-8")).hexdigest()
        ev["record_hash"] = rh
        ev["signature"] = hmac.new(DEFAULT_SIGNING_KEY, rh.encode("utf-8"), hashlib.sha256).hexdigest()
        f["evidence.json"] = json.dumps(ev, indent=2, sort_keys=True).encode("utf-8")

        mf = json.loads(f["manifest.json"].decode("utf-8"))
        mf["created_at_utc"] = new_ts
        mf["chain_genesis_sha256"] = hashlib.sha256(f"AEGIS_COURT_BUNDLE_V2|{rid}|{rh}".encode("utf-8")).hexdigest()
        mf["ledger_chain"]["record_hash"] = rh
        f["manifest.json"] = json.dumps(mf, indent=2, sort_keys=True).encode("utf-8")

        lines = [json.loads(l) for l in f["ledger_excerpt.jsonl"].decode("utf-8").splitlines() if l.strip()]
        lines[-1].update({"created_at_utc": new_ts, "manifest_digest": md, "record_hash": rh, "signature": ev["signature"]})
        f["ledger_excerpt.jsonl"] = "".join(json.dumps(l) + "\n" for l in lines).encode("utf-8")
        # Drop local checkpoint.json and obtain a fresh TSA token at REAL wall-clock time over the backdated bundle
        f.pop("checkpoint.json", None)
        _recompute_v2_hashes_and_sig(f, update_manifest=True)
        mf2 = json.loads(f["manifest.json"].decode("utf-8"))
        sd2 = json.loads(f["bundle_signature.sig"].decode("utf-8"))
        imprint = hashlib.sha256(f"{mf2['chain_head_sha256']}:{sd2['court_chain_signature']}".encode("utf-8")).digest()
        real_tok = court_fixture["tsa"].timestamp(imprint, gen_time=old_dt)
        f["timestamp.tsr"] = real_tok
        ts_doc = json.loads(f["timestamp.json"].decode("utf-8"))
        ts_doc["imprint_sha256"] = imprint.hex()
        ts_doc["gen_time_utc"] = old_dt.strftime("%Y-%m-%dT%H:%M:%S+00:00")
        ts_doc["claimed_created_at_utc"] = new_ts
        ts_doc["token_sha256"] = hashlib.sha256(real_tok).hexdigest()
        f["timestamp.json"] = json.dumps(ts_doc, indent=2, sort_keys=True).encode("utf-8")

    tampered_4 = _rewrite_zip(src, tmp / "tampered_backdated_ts.zip", _backdate_created)
    res4 = aegis_verify.verify_bundle(tampered_4, signing_key=DEFAULT_SIGNING_KEY, require_timestamp=True)
    assert res4.is_valid is False
    assert "timestamp.tsr" in res4.failed_artifacts
    assert "differs from claimed created_at_utc" in (res4.error_reason or "")


def test_pure_stdlib_rfc3161_verification_works_without_asn1crypto(court_fixture, monkeypatch):
    """Proves offline verifier validates RFC 3161 tokens with zero 3rd-party dependencies when --tsa-cert omitted."""
    monkeypatch.setitem(sys.modules, "security.forensics.timestamping", None)
    res = aegis_verify.verify_bundle(
        court_fixture["bundle_zip"],
        signing_key=DEFAULT_SIGNING_KEY,
        require_court_bundle=True,
        require_timestamp=True,
    )
    assert res.is_valid is True, res.error_reason
    assert any(c.name == "rfc3161_timestamp" and c.passed for c in res.checks)
