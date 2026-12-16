"""
Month 4 Cybersecurity Task 4: offline verification of genuine and tampered
Court Report bundles.

The verifier is copied ALONE (aegis_verify.py + README.md) into an empty
"air-gapped" folder and run as `python -I -S aegis_verify.py ...`: no repository
modules, no site-packages (so no `cryptography`), no AEGIS services. Every
case below runs through that CLI with the strictest court flags:

    --key-file <deployment HMAC key> --trusted-keys trusted_keys.json
    --tsa-cert tsa.pem --require-authenticity --require-court-bundle
    --require-timestamp

The test builds a verification matrix: each tamper type (8 from the task) in
one or more attacker variants must exit 1 and name the failing artifact, and
every genuine bundle must exit 0 (zero false accepts, zero false rejects).

Attacker variants:
  raw      - edits a file inside the ZIP and changes nothing else.
  outsider - edits a file, re-hashes manifest.json / hashes.sha256 and re-signs
             with a key it does not really hold (here: the public dev key).
  insider  - holds the deployment HMAC key, re-hashes and re-signs everything;
             only the Ed25519 seal, the RFC 3161 token and cross-artifact
             checks are left to catch it.

The matrix is written to $AEGIS_TAMPER_MATRIX_OUT (Markdown) when that
variable is set, so the run can be attached to the task documentation.
"""

from __future__ import annotations

import base64
import dataclasses
import hashlib
import hmac
import json
import os
import secrets
import shutil
import subprocess
import sys
import zipfile
from pathlib import Path
from typing import Callable, Dict, List, Optional, Sequence

import pytest

_TESTS_DIR = Path(__file__).resolve().parent
_VERIFIER_DIR = _TESTS_DIR.parent
_REPO_ROOT = _VERIFIER_DIR.parent.parent
for _p in (str(_VERIFIER_DIR), str(_REPO_ROOT)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

serialization = pytest.importorskip("cryptography.hazmat.primitives.serialization")
ed25519 = pytest.importorskip("cryptography.hazmat.primitives.asymmetric.ed25519")

from security.forensics.court_report import CourtTimestampAuthority  # noqa: E402
from security.forensics.evidence_vault import DEFAULT_SIGNING_KEY, UnifiedEvidenceVault  # noqa: E402
from security.forensics.keyring import SigningKeyring  # noqa: E402
from security.forensics.sealing import EvidenceSealer  # noqa: E402

Files = Dict[str, bytes]

# Two distinct 1x1 PNGs (genuine Grad-CAM overlay and the attacker's swap)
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


# ── Bundle helpers ───────────────────────────────────────────────────────────

def _read_zip(path: Path) -> Files:
    with zipfile.ZipFile(path, "r") as zf:
        return {n: zf.read(n) for n in zf.namelist()}


def _write_zip(dst: Path, files: Files) -> Path:
    with zipfile.ZipFile(dst, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for name, data in files.items():
            zf.writestr(name, data)
    return dst


def _jload(files: Files, name: str):
    return json.loads(files[name].decode("utf-8"))


def _jdump(files: Files, name: str, doc) -> None:
    files[name] = json.dumps(doc, indent=2, sort_keys=True).encode("utf-8")


def _resign(files: Files, key: bytes) -> None:
    """Re-hash manifest.json + hashes.sha256 and re-sign bundle_signature.sig with `key`."""
    mf = _jload(files, "manifest.json")
    ev = _jload(files, "evidence.json")
    cur = hashlib.sha256(f"AEGIS_COURT_BUNDLE_V2|{mf['record_id']}|{ev['record_hash']}".encode("utf-8")).hexdigest()
    mf["chain_genesis_sha256"] = cur
    for ent in mf["artifacts"]:
        raw = files[ent["path"]]
        sha = hashlib.sha256(raw).hexdigest()
        ent["sha256"], ent["byte_size"] = sha, len(raw)
        cur = hashlib.sha256(f"{cur}:{ent['path']}:{sha}".encode("utf-8")).hexdigest()
        ent["chain_hash"] = cur
    mf["chain_head_sha256"] = cur
    _jdump(files, "manifest.json", mf)

    paths = [ln.split(None, 1)[1] for ln in files["hashes.sha256"].decode("utf-8").splitlines() if ln.strip()]
    files["hashes.sha256"] = ("\n".join(f"{hashlib.sha256(files[p]).hexdigest()}  {p}" for p in paths if p in files) + "\n").encode("utf-8")

    hs = hashlib.sha256(files["hashes.sha256"]).hexdigest()
    es = hashlib.sha256(files["evidence.json"]).hexdigest()
    ms = hashlib.sha256(files["manifest.json"]).hexdigest()
    sig = json.loads(files["bundle_signature.sig"].decode("utf-8"))
    sig.update(
        hashes_sha256=hs,
        evidence_sha256=es,
        manifest_sha256=ms,
        chain_head_sha256=cur,
        signature=hmac.new(key, f"{hs}:{es}".encode("utf-8"), hashlib.sha256).hexdigest(),
        court_chain_signature=hmac.new(key, f"{hs}:{es}:{ms}:{cur}".encode("utf-8"), hashlib.sha256).hexdigest(),
    )
    files["bundle_signature.sig"] = json.dumps(sig, indent=2).encode("utf-8")


def _rechain_evidence(files: Files, key: bytes) -> None:
    """Insider rewrites evidence.json: recompute record_hash + record HMAC and the ledger excerpt tail."""
    ev = _jload(files, "evidence.json")
    rid = ev["verification_id"]
    ev["record_hash"], ev["signature"] = "", ""
    md = hashlib.sha256(json.dumps(ev, sort_keys=True).encode("utf-8")).hexdigest()
    rh = hashlib.sha256(f"{ev['prev_record_hash']}:{rid}:{ev['created_at_utc']}:{md}".encode("utf-8")).hexdigest()
    ev["record_hash"] = rh
    ev["signature"] = hmac.new(key, rh.encode("utf-8"), hashlib.sha256).hexdigest()
    _jdump(files, "evidence.json", ev)
    lines = [json.loads(l) for l in files["ledger_excerpt.jsonl"].decode("utf-8").splitlines() if l.strip()]
    lines[-1].update(manifest_digest=md, record_hash=rh, signature=ev["signature"])
    files["ledger_excerpt.jsonl"] = "".join(json.dumps(l) + "\n" for l in lines).encode("utf-8")
    files.pop("checkpoint.json", None)  # would otherwise expose the new head hash


def _flip_gen_time(files: Files) -> None:
    raw = bytearray(files["timestamp.tsr"])
    pos = raw.find(b"\x18\x0f20")
    assert pos != -1, "GeneralizedTime not found in timestamp.tsr"
    raw[pos + 5] = ord("5") if raw[pos + 5] != ord("5") else ord("4")
    files["timestamp.tsr"] = bytes(raw)


# ── Fixture: a real vault with a private deployment key, keyring and TSA ─────

@pytest.fixture(scope="module")
def world(tmp_path_factory):
    tmp = tmp_path_factory.mktemp("m4t4")
    deploy_key = secrets.token_hex(32).encode("ascii")  # generated per run, never committed
    keyring = SigningKeyring(tmp / "keys", passphrase=secrets.token_bytes(16))
    tsa = CourtTimestampAuthority()
    sealer = EvidenceSealer(keyring, node_id="aegis-court-node-01", tsa=tsa)
    vault = UnifiedEvidenceVault(vault_dir=tmp / "vault", signing_key=deploy_key, sealer=sealer)

    prior = vault.store_verification(
        job_id="job-prior-0001",
        modality="audio",
        input_filename="prior.wav",
        input_bytes=b"RIFF_PRIOR_AUDIO_SAMPLE",
        verdict="AUTHENTIC",
        calibrated_score=0.08,
        detector_outputs=[{"detector": "aasist", "status": "ok", "raw_score": 0.08, "confidence": 0.92}],
        model_versions={"aasist": "aasist-v2"},
        judge_transcript={
            "judge_mode": "deterministic",
            "forensic_justification": "Authentic acoustic baseline.",
            "rounds": [{"round_number": 1, "round_name": "Opening Claims", "summary": "No spoofing artifacts."}],
        },
    )

    heatmaps = [{
        "frame_index": 0, "orig_frame_index": 0, "score": 0.93,
        "overlay_b64": base64.b64encode(_PNG_A).decode("ascii"),
        "sha256": hashlib.sha256(_PNG_A).hexdigest(),
    }]
    timeline = {
        "frame_scores": [{"frame_index": 0, "score": 0.93}, {"frame_index": 1, "score": 0.88}, {"frame_index": 2, "score": 0.21}],
        "flagged_frames": [0, 1],
    }
    target = vault.store_verification(
        job_id="job-court-0002",
        modality="video",
        input_filename="suspect_clip.mp4",
        input_bytes=b"\x00\x00\x00\x18ftypmp42FAKE_SUSPECT_VIDEO",
        verdict="SYNTHETIC",
        calibrated_score=0.9412,
        detector_outputs=[{
            "detector": "video-classifier", "status": "ok", "raw_score": 0.93, "confidence": 0.96,
            "evidence": {
                "claim": "Facial blending boundary across frames 0-1",
                "heatmaps": heatmaps,
                "timeline": timeline,
                "artifact_hashes": {
                    "heatmaps_sha256": hashlib.sha256(json.dumps(heatmaps, sort_keys=True).encode("utf-8")).hexdigest(),
                    "timeline_sha256": hashlib.sha256(json.dumps(timeline, sort_keys=True).encode("utf-8")).hexdigest(),
                },
            },
        }],
        model_versions={"video-classifier": "df40-effnet-b0-v2"},
        model_fingerprints={"video-classifier": "a" * 64},
        calibration_version="aegis-calibrator-v2.1",
        judge_transcript={
            "judge_mode": "llm_agentic_judge",
            "forensic_justification": "SYNTHETIC verdict confirmed by DF40 spatial artifacts and Grad-CAM evidence.",
            "rounds": [
                {"round_number": 1, "round_name": "Opening Claims", "summary": "Video classifier flagged face blending."},
                {"round_number": 2, "round_name": "Cross-Examination", "summary": "Skeptic found no compression excuse."},
                {"round_number": 3, "round_name": "Arbitration Synthesis", "summary": "Locked SYNTHETIC verdict at 0.9412."},
            ],
        },
    )

    # The air-gapped examiner folder: the tool, its documentation, and what the court publishes.
    air = tmp / "airgap"
    air.mkdir()
    shutil.copy2(_VERIFIER_DIR / "aegis_verify.py", air / "aegis_verify.py")
    shutil.copy2(_VERIFIER_DIR / "README.md", air / "README.md")
    (air / "deployment.key").write_bytes(deploy_key)
    keyring.export_trusted(air / "trusted_keys.json")
    (air / "tsa.pem").write_bytes(tsa.cert.public_bytes(serialization.Encoding.PEM))

    rogue_tsa = CourtTimestampAuthority()
    (air / "rogue_tsa.pem").write_bytes(rogue_tsa.cert.public_bytes(serialization.Encoding.PEM))
    (air / "wrong.key").write_bytes(secrets.token_hex(32).encode("ascii"))

    genuine = vault.export_court_bundle(target.verification_id, output_zip_path=air / "genuine_target.zip")
    other = vault.export_court_bundle(prior.verification_id, output_zip_path=air / "genuine_prior.zip")

    # A second, unrelated deployment (different HMAC key, keyring and TSA)
    other_ring = SigningKeyring(tmp / "keys_b", passphrase=secrets.token_bytes(16))
    other_vault = UnifiedEvidenceVault(
        vault_dir=tmp / "vault_b",
        signing_key=secrets.token_hex(32).encode("ascii"),
        sealer=EvidenceSealer(other_ring, node_id="foreign-node", tsa=CourtTimestampAuthority()),
    )
    foreign_rec = other_vault.store_verification(
        job_id="job-foreign-0001",
        modality="video",
        input_filename="suspect_clip.mp4",
        input_bytes=b"\x00\x00\x00\x18ftypmp42FAKE_SUSPECT_VIDEO",
        verdict="AUTHENTIC",
        calibrated_score=0.05,
        detector_outputs=[{"detector": "video-classifier", "status": "ok", "raw_score": 0.05, "confidence": 0.9}],
        model_versions={"video-classifier": "df40-effnet-b0-v2"},
        judge_transcript={"judge_mode": "deterministic", "forensic_justification": "Clean.", "rounds": []},
    )
    foreign = other_vault.export_court_bundle(foreign_rec.verification_id, output_zip_path=air / "foreign.zip")

    attacker_ed = ed25519.Ed25519PrivateKey.generate()
    return {
        "air": air,
        "key": deploy_key,
        "genuine": genuine,
        "other": other,
        "foreign": foreign,
        "target_id": target.verification_id,
        "target_input": hashlib.sha256(b"\x00\x00\x00\x18ftypmp42FAKE_SUSPECT_VIDEO").hexdigest(),
        "prior_id": prior.verification_id,
        "attacker_ed": attacker_ed,
    }


# ── Air-gapped CLI runner ────────────────────────────────────────────────────

def _run_airgapped(world, bundle: Path, extra: Sequence[str] = (), *, key_file: str = "deployment.key",
                   tsa_cert: str = "tsa.pem") -> dict:
    cmd = [
        sys.executable, "-I", "-S", "aegis_verify.py", bundle.name,
        "--key-file", key_file,
        "--trusted-keys", "trusted_keys.json",
        "--tsa-cert", tsa_cert,
        "--require-authenticity", "--require-court-bundle", "--require-timestamp",
        "--json", *extra,
    ]
    env = {"PATH": os.environ.get("PATH", ""), "PYTHONDONTWRITEBYTECODE": "1"}
    proc = subprocess.run(cmd, cwd=world["air"], capture_output=True, text=True, env=env, timeout=120)
    assert proc.returncode in (0, 1), proc.stderr + proc.stdout
    out = json.loads(proc.stdout)["results"][0]
    out["exit_code"] = proc.returncode
    return out


def test_airgapped_interpreter_really_has_no_third_party_packages(world):
    probe = subprocess.run(
        [sys.executable, "-I", "-S", "-c", "import cryptography"],
        cwd=world["air"], capture_output=True, text=True,
    )
    if probe.returncode == 0:
        pytest.skip("cryptography importable without site-packages on this interpreter; air-gap not provable here")
    assert sorted(p.name for p in world["air"].iterdir() if p.suffix == ".py") == ["aegis_verify.py"]


# ── The matrix ───────────────────────────────────────────────────────────────

@dataclasses.dataclass
class Case:
    tamper: str            # one of the 8 tamper types from the task
    variant: str           # raw / outsider / insider / ...
    expect: str            # artifact the verifier must name
    mutate: Optional[Callable[[dict, Files], None]] = None
    source: str = "genuine"
    extra: Callable[[dict], List[str]] = lambda w: []
    key_file: str = "deployment.key"
    tsa_cert: str = "tsa.pem"


def _edit_json(name: str, fn: Callable[[dict], None]) -> Callable[[dict, Files], None]:
    def _m(w: dict, f: Files) -> None:
        doc = _jload(f, name)
        fn(doc)
        _jdump(f, name, doc)
    return _m


def _then_resign(inner: Callable[[dict, Files], None], who: str) -> Callable[[dict, Files], None]:
    def _m(w: dict, f: Files) -> None:
        inner(w, f)
        _resign(f, w["key"] if who == "insider" else DEFAULT_SIGNING_KEY)
    return _m


def _narr(doc: dict) -> None:
    doc["forensic_justification"] = "Edited claim: media appears authentic."


def _html_edit(w: dict, f: Files) -> None:
    f["report.html"] = f["report.html"].replace(b"DF40 spatial artifacts", b"totally clean frames")


def _html_verdict(w: dict, f: Files) -> None:
    f["report.html"] = f["report.html"].replace(b'<span class="verdict">SYNTHETIC</span>', b'<span class="verdict">AUTHENTIC</span>')


def _swap_overlay(w: dict, f: Files) -> None:
    f["artifacts/heatmaps/frame_0.png"] = _PNG_B


def _drop_turn(doc: dict) -> None:
    del doc["rounds"][1]


def _drop_turn_everywhere(w: dict, f: Files) -> None:
    for name, getter in (("artifacts/debate_transcript.json", lambda d: d),
                         ("evidence.json", lambda d: d["judge_transcript"])):
        doc = _jload(f, name)
        del getter(doc)["rounds"][1]
        _jdump(f, name, doc)
    _rechain_evidence(f, w["key"])
    _resign(f, w["key"])


def _timeline(doc: dict) -> None:
    doc["flagged_frames"] = [1]
    doc["frame_scores"][0]["score"] = 0.12


def _versions(doc: dict) -> None:
    doc["model_versions"]["video-classifier"] = "df40-effnet-b4-v3"


def _evidence_versions(w: dict, f: Files) -> None:
    f["evidence.json"] = f["evidence.json"].replace(b"df40-effnet-b0-v2", b"df40-effnet-b4-v3")


def _ts_json(doc: dict) -> None:
    doc["gen_time_utc"] = "2024-01-01T00:00:00+00:00"


def _flip_tsr_and_meta(w: dict, f: Files) -> None:
    _flip_gen_time(f)
    doc = _jload(f, "timestamp.json")
    doc["token_sha256"] = hashlib.sha256(f["timestamp.tsr"]).hexdigest()
    _jdump(f, "timestamp.json", doc)


def _replay_tsr(w: dict, f: Files) -> None:
    donor = _read_zip(w["other"])
    f["timestamp.tsr"] = donor["timestamp.tsr"]
    f["timestamp.json"] = donor["timestamp.json"]


def _replay_seal(w: dict, f: Files) -> None:
    f["seal.json"] = _read_zip(w["other"])["seal.json"]


def _replay_versions(w: dict, f: Files) -> None:
    f["artifacts/versions.json"] = _read_zip(w["other"])["artifacts/versions.json"]
    _resign(f, w["key"])


def _attacker_seal(w: dict, f: Files) -> None:
    doc = _jload(f, "seal.json")
    msg = f"AEGIS-SEAL-v1|{doc['record_id']}|{doc['record_hash']}".encode("utf-8")
    doc["seal"]["sig"] = base64.b64encode(w["attacker_ed"].sign(msg)).decode("ascii")
    _jdump(f, "seal.json", doc)


CASES: List[Case] = [
    # 1. Edited narrative
    Case("edited narrative", "raw narrative.json", "artifacts/narrative.json", _edit_json("artifacts/narrative.json", _narr)),
    Case("edited narrative", "raw report.html", "report.html", _html_edit),
    Case("edited narrative", "outsider re-signed narrative.json", "bundle_signature.sig",
         _then_resign(_edit_json("artifacts/narrative.json", _narr), "outsider")),
    Case("edited narrative", "insider re-signed narrative.json", "artifacts/narrative.json",
         _then_resign(_edit_json("artifacts/narrative.json", _narr), "insider")),
    Case("edited narrative", "insider re-signed report.html narrative", "report.html", _then_resign(_html_edit, "insider")),
    Case("edited narrative", "insider re-signed report.html verdict", "report.html", _then_resign(_html_verdict, "insider")),
    # 2. Swapped Grad-CAM overlay
    Case("swapped Grad-CAM overlay", "raw", "artifacts/heatmaps/frame_0.png", _swap_overlay),
    Case("swapped Grad-CAM overlay", "insider re-signed", "artifacts/heatmaps/frame_0.png", _then_resign(_swap_overlay, "insider")),
    # 3. Removed transcript turn
    Case("removed transcript turn", "raw", "artifacts/debate_transcript.json",
         _edit_json("artifacts/debate_transcript.json", _drop_turn)),
    Case("removed transcript turn", "insider re-signed", "artifacts/debate_transcript.json",
         _then_resign(_edit_json("artifacts/debate_transcript.json", _drop_turn), "insider")),
    Case("removed transcript turn", "insider rewrote evidence.json + ledger", "timestamp.tsr", _drop_turn_everywhere),
    # 4. Modified timeline
    Case("modified timeline", "raw", "artifacts/timeline.json", _edit_json("artifacts/timeline.json", _timeline)),
    Case("modified timeline", "insider re-signed", "artifacts/timeline.json",
         _then_resign(_edit_json("artifacts/timeline.json", _timeline), "insider")),
    # 5. Altered timestamp token
    Case("altered timestamp token", "genTime byte flip", "timestamp.tsr", lambda w, f: _flip_gen_time(f)),
    Case("altered timestamp token", "genTime flip + timestamp.json updated", "timestamp.tsr", _flip_tsr_and_meta),
    Case("altered timestamp token", "timestamp.json gen_time edited", "timestamp.json", _edit_json("timestamp.json", _ts_json)),
    Case("altered timestamp token", "token from another bundle", "timestamp.tsr", _replay_tsr),
    # 6. Wrong key
    Case("wrong key", "verified with a different HMAC key", "bundle_signature.sig", key_file="wrong.key"),
    Case("wrong key", "seal signed by an untrusted Ed25519 key", "seal.json", _attacker_seal),
    Case("wrong key", "token checked against a rogue TSA anchor", "timestamp.tsr", tsa_cert="rogue_tsa.pem"),
    Case("wrong key", "bundle from another deployment", "bundle_signature.sig", source="foreign"),
    # 7. Replayed bundle
    Case("replayed bundle", "genuine bundle of another record", "evidence.json", source="other",
         extra=lambda w: ["--expect-record-id", w["target_id"]]),
    Case("replayed bundle", "genuine bundle of other media", "evidence.json", source="other",
         extra=lambda w: ["--expect-input-sha256", w["target_input"]]),
    Case("replayed bundle", "seal.json from another record", "seal.json", _replay_seal),
    Case("replayed bundle", "insider re-signed versions.json from another record", "artifacts/versions.json", _replay_versions),
    # 8. Swapped model version
    Case("swapped model version", "raw versions.json", "artifacts/versions.json", _edit_json("artifacts/versions.json", _versions)),
    Case("swapped model version", "insider re-signed versions.json", "artifacts/versions.json",
         _then_resign(_edit_json("artifacts/versions.json", _versions), "insider")),
    Case("swapped model version", "raw evidence.json", "evidence.json", _evidence_versions),
]

TAMPER_TYPES = {
    "edited narrative", "swapped Grad-CAM overlay", "removed transcript turn", "modified timeline",
    "altered timestamp token", "wrong key", "replayed bundle", "swapped model version",
}

_MATRIX_ROWS: List[str] = []


def _bundle_for(world: dict, case: Case, idx: int) -> Path:
    src = world[case.source]
    if case.mutate is None:
        return src
    files = _read_zip(src)
    case.mutate(world, files)
    return _write_zip(world["air"] / f"tampered_{idx:02d}.zip", files)


def test_matrix_covers_every_tamper_type():
    assert {c.tamper for c in CASES} == TAMPER_TYPES


@pytest.mark.parametrize("genuine_source,extra", [
    ("genuine", lambda w: []),
    ("genuine", lambda w: ["--expect-record-id", w["target_id"], "--expect-input-sha256", w["target_input"]]),
    ("other", lambda w: ["--expect-record-id", w["prior_id"]]),
])
def test_genuine_bundles_pass_airgapped(world, genuine_source, extra):
    res = _run_airgapped(world, world[genuine_source], extra(world))
    assert res["exit_code"] == 0 and res["is_valid"], res["error_reason"]
    assert res["failed_artifacts"] == []
    assert res["summary"]["authenticity"] == "ESTABLISHED"
    names = {c["name"] for c in res["checks"] if c["passed"]}
    assert {"artifact_chain", "ledger_continuity", "rfc3161_timestamp", "ed25519_seal"} <= names
    _MATRIX_ROWS.append(f"| genuine | {genuine_source} {' '.join(extra(world)[::2]) or '(court flags)'} | PASS (exit 0) | - |")


@pytest.mark.parametrize("idx", range(len(CASES)), ids=[f"{c.tamper}: {c.variant}" for c in CASES])
def test_tamper_detected_and_artifact_named_airgapped(world, idx):
    case = CASES[idx]
    bundle = _bundle_for(world, case, idx)
    res = _run_airgapped(world, bundle, case.extra(world), key_file=case.key_file, tsa_cert=case.tsa_cert)
    named = res["failed_artifacts"]
    _MATRIX_ROWS.append(
        f"| {case.tamper} | {case.variant} | {'FAIL (exit 1)' if res['exit_code'] == 1 else 'ACCEPTED'} "
        f"| {', '.join(named) or '-'} |"
    )
    assert res["exit_code"] == 1 and res["is_valid"] is False, f"false accept: {case.tamper} / {case.variant}"
    assert case.expect in named, f"expected {case.expect!r} to be named, got {named} ({res['error_reason']})"


def test_write_matrix(world):
    out = os.environ.get("AEGIS_TAMPER_MATRIX_OUT")
    if not out:
        pytest.skip("set AEGIS_TAMPER_MATRIX_OUT to write the Markdown matrix")
    lines = [
        "| Tamper type | Variant | Verifier result | Failing artifact named |",
        "|---|---|---|---|",
        *_MATRIX_ROWS,
    ]
    Path(out).write_text("\n".join(lines) + "\n", encoding="utf-8")
