#!/usr/bin/env python3
"""
Stage signed Court-Admissible demo bundles from REAL detections (M4 W3 Cyber Task 6)
====================================================================================
Starts the real detector services on localhost, scores three media files that are
already in the repository, runs the real Judge, seals each result in a
UnifiedEvidenceVault (Ed25519 seal + RFC 3161 timestamp) and exports Court Bundle v2
ZIPs. Tampered variants are then derived from those genuine bundles.

Teammates do NOT need this script: they only need the README in this folder.

Keys: the Ed25519 node key and the TSA key are created in a temporary folder and
deleted when the script ends. Only the public halves (trust/trusted_keys.json and
trust/tsa.pem) are kept. The HMAC layer uses the published development key on
purpose, so no secret has to be shared to verify the demo; authenticity comes from
the Ed25519 seal and the timestamp.

Requires the detector dependencies (torch, timm, transformers, peft,
facenet-pytorch, ...), cryptography and asn1crypto, and the model weights:

    python tools/evidence_verifier/court_demo/stage_demo_bundles.py \
        --image-weights detectors/image/weights \
        --text-model detectors/text-detector/models/desklib-base

Every run makes new keys, so all bundles and checksums change together. The script
refuses to replace an existing set unless --force is given.
"""

from __future__ import annotations

import argparse
import base64
import concurrent.futures as cf
import hashlib
import hmac
import json
import os
import re
import secrets
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import urllib.request
import uuid
import zipfile
from pathlib import Path
from typing import Any, Callable, Dict, List

HERE = Path(__file__).resolve().parent
REPO = HERE.parent.parent.parent
CHECKSUMS = REPO / "security" / "docs" / "week15" / "court_demo_checksums.sha256"
Files = Dict[str, bytes]

SERVICES = {
    "video-classifier": ("detectors/video-classifier", "main:app"),
    "rppg": ("detectors/rppg", "main:app"),
    "detector_image": ("detectors/image", "app:app"),
    "detector_text": ("detectors/text-detector", "app:app"),
}
# Weight files whose SHA-256 is sealed into the record as model_fingerprints.
WEIGHTS = {
    "video-classifier": "detectors/video-classifier/models/efficientnet_b0_df40_hardneg_v2.1.pth",
    "detector_text": "detectors/text-detector/models/desklib-finetuned/lora_adapter/adapter_model.safetensors",
}
EXHIBITS = {
    "video": "web/public/sample_videos/deepfake_feed.mp4",
    "image": "web/public/cctv.jpg",
    "text": "eval/datasets/hard_negatives/texts/txt_ai_cyber_01_adv_3.txt",
}
# Kept from each detector response. frame_evidence is dropped: it repeats the overlays as
# low-resolution colour maps and triples the bundle size.
EVIDENCE_KEYS = ("claim", "flags", "frame_scores", "heatmaps", "timeline", "artifact_hashes",
                 "flagged_range", "dominant_region")


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


# ── Real detections ──────────────────────────────────────────────────────────

def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class Detectors:
    """The real detector FastAPI services, one localhost process each."""

    def __init__(self, image_weights: Path, text_model: Path, log_dir: Path):
        self.token = secrets.token_urlsafe(32)
        self.ports = {name: _free_port() for name in SERVICES}
        self.procs: Dict[str, subprocess.Popen] = {}
        self.log_dir = log_dir
        self.env = {
            **os.environ,
            "INTERNAL_API_KEY": self.token, "HF_HUB_OFFLINE": "1", "PYTHONDONTWRITEBYTECODE": "1",
            "MODEL_WEIGHTS_DIR": str(image_weights.resolve()),
            "AEGIS_TEXT_MODEL_DIR": str(text_model.resolve()),
            "AEGIS_TEXT_PRELOAD": "1", "AEGIS_TEXT_ENABLE_PPL": "0", "AEGIS_TEXT_ENABLE_BINOCULARS": "0",
        }
        self.env.pop("MODEL_CHECKPOINT_PATH", None)  # use the frozen v2.1 default

    def __enter__(self) -> "Detectors":
        try:
            for name, (folder, app) in SERVICES.items():
                with open(self.log_dir / f"{name}.log", "wb") as log:
                    self.procs[name] = subprocess.Popen(
                        [sys.executable, "-m", "uvicorn", app, "--host", "127.0.0.1", "--port", str(self.ports[name])],
                        cwd=REPO / folder, env=self.env, stdout=log, stderr=subprocess.STDOUT)
            for name in SERVICES:
                self._wait(name)
        except BaseException:
            self.__exit__()
            raise
        return self

    def _wait(self, name: str) -> None:
        deadline = time.time() + 120
        while time.time() < deadline:
            if self.procs[name].poll() is not None:
                break
            try:
                with urllib.request.urlopen(f"http://127.0.0.1:{self.ports[name]}/health", timeout=2):
                    return
            except OSError:
                time.sleep(0.5)
        tail = (self.log_dir / f"{name}.log").read_text(errors="replace")[-1500:]
        raise RuntimeError(f"Detector '{name}' did not start:\n{tail}")

    def detect(self, name: str, job_id: str, modality: str, media: bytes) -> Dict[str, Any]:
        body = json.dumps({"job_id": job_id, "modality": modality,
                           "payload": base64.b64encode(media).decode("ascii")}).encode()
        req = urllib.request.Request(
            f"http://127.0.0.1:{self.ports[name]}/detect", data=body,
            headers={"Content-Type": "application/json", "X-Internal-Token": self.token})
        with urllib.request.urlopen(req, timeout=180) as resp:
            return json.load(resp)

    def __exit__(self, *exc) -> None:
        for proc in self.procs.values():
            proc.terminate()
        for proc in self.procs.values():
            try:
                proc.wait(timeout=15)
            except subprocess.TimeoutExpired:
                proc.kill()


def _metadata(path: Path):
    """Orchestrator metadata; without ffprobe, read duration/size with OpenCV and look for an audio track."""
    from media_metadata import get_input_metadata

    meta = get_input_metadata(str(path), original_filename=path.name)
    if meta.modality == "video" and shutil.which("ffprobe") is None:
        import cv2

        cap = cv2.VideoCapture(str(path))
        fps, frames = cap.get(cv2.CAP_PROP_FPS), cap.get(cv2.CAP_PROP_FRAME_COUNT)
        size = [int(cap.get(cv2.CAP_PROP_FRAME_WIDTH)), int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT))]
        cap.release()
        meta = meta.model_copy(update={
            "duration_seconds": round(frames / fps, 3) if fps else 0.0,
            "resolution": size,
            "has_audio": b"soun" in path.read_bytes(),  # MP4 handler type of an audio track
        })
    return meta


def run_exhibit(dets: Detectors, vault, modality: str, fingerprints: Dict[str, str]) -> Dict[str, Any]:
    """Same steps as orchestrator /orchestrate, but keeps the full detector evidence.

    orchestrator/app/dispatch.py keeps only claim + flags, so a bundle exported through
    /orchestrate has no Grad-CAM overlays or timeline.
    """
    from judge_bridge import run_judge
    from models import DetectorEvidence, DetectorResult
    from rules import decide_detectors_to_call

    path = REPO / EXHIBITS[modality]
    media = path.read_bytes()
    meta = _metadata(path)
    names = decide_detectors_to_call(meta)
    job_id = str(uuid.uuid4())
    with cf.ThreadPoolExecutor(len(names)) as pool:
        raw = dict(zip(names, pool.map(lambda n: dets.detect(n, job_id, meta.modality, media), names)))

    results, outputs = [], []
    for name in names:
        r = raw[name]
        res = DetectorResult(
            detector=name, status="ok", job_id=r["job_id"], confidence=r["confidence"], raw_score=r["raw_score"],
            latency_ms=r["latency_ms"], ram_usage_mb=r.get("ram_usage_mb"), vram_usage_mb=r.get("vram_usage_mb"),
            model_version=r["model_version"],
            evidence=DetectorEvidence(claim=r["evidence"]["claim"], flags=r["evidence"].get("flags") or []))
        results.append(res)
        out = res.model_dump()
        out["evidence"] = {k: r["evidence"][k] for k in EVIDENCE_KEYS if r["evidence"].get(k) is not None}
        outputs.append(out)

    report = run_judge(results=results, metadata=meta, job_id=job_id)
    rec = vault.store_verification(
        job_id=job_id, modality=meta.modality, input_filename=path.name, input_bytes=media,
        verdict=report.verdict.final_verdict.value, calibrated_score=report.verdict.calibrated_score,
        detector_outputs=outputs, model_versions={r.detector: r.model_version for r in results},
        model_fingerprints={n: fingerprints[n] for n in names if n in fingerprints},
        calibration_version=report.prompt_version or "aegis-calibrator-v1.0",
        judge_transcript={
            "judge_mode": report.judge_mode, "prompt_version": report.prompt_version,
            "llm_model": report.llm_model, "llm_fallback_used": report.llm_fallback_used,
            "debate_transcript_hash": report.debate_transcript_hash, "guards_applied": report.guards_applied,
            "forensic_justification": report.verdict.forensic_justification,
            "cross_examination_findings": [f.model_dump(mode="json") for f in report.cross_examination_findings],
            "rounds": [r.model_dump(mode="json") for r in report.rounds],
            "adjudication_latency_ms": report.adjudication_latency_ms,
        },
        siem_alert_tier=report.verdict.siem_alert_tier)
    return {
        "modality": modality, "source_media": EXHIBITS[modality], "input_sha256": _sha(media),
        "record_id": rec.verification_id, "verdict": rec.verdict, "score": round(rec.calibrated_score, 4),
        "judge_mode": report.judge_mode,
        "detectors": {n: {"confidence": raw[n]["confidence"], "raw_score": raw[n]["raw_score"],
                          "latency_ms": raw[n]["latency_ms"], "model_version": raw[n]["model_version"]} for n in names},
    }


# ── Tampering ────────────────────────────────────────────────────────────────

def _read_zip(path: Path) -> Files:
    with zipfile.ZipFile(path) as zf:
        return {n: zf.read(n) for n in zf.namelist()}


def _write_zip(path: Path, files: Files) -> None:
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as zf:
        for name, data in files.items():
            zf.writestr(name, data)


def _load(files: Files, name: str) -> Any:
    return json.loads(files[name].decode("utf-8"))


def _dump(files: Files, name: str, doc: Any) -> None:
    files[name] = json.dumps(doc, indent=2, sort_keys=True).encode("utf-8")


FALSE_NARRATIVE = "No manipulation was found. The media is authentic and may be relied upon."


def _edit_narrative(files: Files) -> None:
    doc = _load(files, "artifacts/narrative.json")
    doc["forensic_justification"] = FALSE_NARRATIVE
    _dump(files, "artifacts/narrative.json", doc)


def _swap_overlay(files: Files) -> None:
    """Replaces the first Grad-CAM overlay with the overlay of a different frame."""
    overlays = sorted(n for n in files if n.startswith("artifacts/heatmaps/"))
    files[overlays[0]] = files[overlays[1]]


def _alter_timestamp(files: Files) -> None:
    """Moves the trusted time back one year inside the token and keeps timestamp.json consistent."""
    token = bytearray(files["timestamp.tsr"])
    found = re.search(rb"\x18[\x0f-\x17]20\d{12}[.\dZ]", bytes(token))  # DER GeneralizedTime YYYYMMDDHHMMSS[.f]Z
    if not found:
        raise RuntimeError("GeneralizedTime not found in timestamp.tsr")
    pos = found.start()
    year = int(token[pos + 2:pos + 6])
    token[pos + 2:pos + 6] = str(year - 1).encode("ascii")
    files["timestamp.tsr"] = bytes(token)
    doc = _load(files, "timestamp.json")
    doc["token_sha256"] = _sha(files["timestamp.tsr"])
    doc["gen_time_utc"] = str(doc["gen_time_utc"]).replace(str(year), str(year - 1), 1)
    _dump(files, "timestamp.json", doc)


def _reseal_with_hmac_key(files: Files, key: bytes) -> None:
    """What an attacker holding the HMAC key can redo: record hash, ledger tail, manifest, hashes, HMACs."""
    ev = _load(files, "evidence.json")
    rid = ev["verification_id"]
    ev["record_hash"] = ev["signature"] = ""
    digest = _sha(json.dumps(ev, sort_keys=True).encode("utf-8"))
    ev["record_hash"] = _sha(f"{ev['prev_record_hash']}:{rid}:{ev['created_at_utc']}:{digest}".encode())
    ev["signature"] = hmac.new(key, ev["record_hash"].encode(), hashlib.sha256).hexdigest()
    _dump(files, "evidence.json", ev)

    lines = [json.loads(x) for x in files["ledger_excerpt.jsonl"].decode().splitlines() if x.strip()]
    lines[-1].update(created_at_utc=ev["created_at_utc"], manifest_digest=digest,
                     record_hash=ev["record_hash"], signature=ev["signature"])
    files["ledger_excerpt.jsonl"] = "".join(json.dumps(x) + "\n" for x in lines).encode()
    files.pop("checkpoint.json", None)
    seal = _load(files, "seal.json")
    seal["record_hash"] = ev["record_hash"]  # the Ed25519 signature itself cannot be redone
    _dump(files, "seal.json", seal)

    mf = _load(files, "manifest.json")
    cur = _sha(f"AEGIS_COURT_BUNDLE_V2|{rid}|{ev['record_hash']}".encode())
    mf["chain_genesis_sha256"] = cur
    for ent in mf["artifacts"]:
        ent["sha256"], ent["byte_size"] = _sha(files[ent["path"]]), len(files[ent["path"]])
        cur = _sha(f"{cur}:{ent['path']}:{ent['sha256']}".encode())
        ent["chain_hash"] = cur
    mf["chain_head_sha256"] = cur
    _dump(files, "manifest.json", mf)

    paths = [x.split(None, 1)[1] for x in files["hashes.sha256"].decode().splitlines() if x.strip()]
    files["hashes.sha256"] = "".join(f"{_sha(files[p])}  {p}\n" for p in paths if p in files).encode()
    hs, es, ms = (_sha(files[n]) for n in ("hashes.sha256", "evidence.json", "manifest.json"))
    sig = _load(files, "bundle_signature.sig")
    sig.update(hashes_sha256=hs, evidence_sha256=es, manifest_sha256=ms, chain_head_sha256=cur,
               signature=hmac.new(key, f"{hs}:{es}".encode(), hashlib.sha256).hexdigest(),
               court_chain_signature=hmac.new(key, f"{hs}:{es}:{ms}:{cur}".encode(), hashlib.sha256).hexdigest())
    _dump(files, "bundle_signature.sig", sig)


def _edit_narrative_everywhere(files: Files, key: bytes) -> None:
    import html

    ev = _load(files, "evidence.json")
    old = ev["judge_transcript"]["forensic_justification"]
    ev["judge_transcript"]["forensic_justification"] = FALSE_NARRATIVE
    _dump(files, "evidence.json", ev)
    _dump(files, "artifacts/debate_transcript.json", ev["judge_transcript"])
    _edit_narrative(files)
    for name, before in (("report.html", html.escape(old)), ("report.md", old)):
        files[name] = files[name].replace(before.encode("utf-8"), FALSE_NARRATIVE.encode("utf-8"))
    _reseal_with_hmac_key(files, key)


def _backdate_record(files: Files, key: bytes) -> None:
    ev = _load(files, "evidence.json")
    year = ev["created_at_utc"][:4]
    ev["created_at_utc"] = str(int(year) - 1) + ev["created_at_utc"][4:]
    _dump(files, "evidence.json", ev)
    _reseal_with_hmac_key(files, key)


# (file, genuine source, mutation, artifact the verifier must name, description)
def _tampers(key: bytes) -> List[tuple]:
    return [
        ("tampered_video_swapped_overlay.zip", "video", _swap_overlay, "artifacts/heatmaps/",
         "One Grad-CAM overlay replaced with the overlay of another frame."),
        ("tampered_text_edited_narrative.zip", "text", _edit_narrative, "artifacts/narrative.json",
         "Judge narrative rewritten to say the media is authentic."),
        ("tampered_image_altered_timestamp.zip", "image", _alter_timestamp, "timestamp.tsr",
         "Trusted timestamp moved back one year, timestamp.json adjusted to match."),
        ("tampered_text_edited_narrative_resigned.zip", "text", lambda f: _edit_narrative_everywhere(f, key),
         "timestamp.tsr",
         "Narrative rewritten in every file, then all hashes and HMACs recomputed (attacker holds the HMAC key)."),
        ("tampered_image_backdated_resigned.zip", "image", lambda f: _backdate_record(f, key), "timestamp.tsr",
         "Record creation time moved back one year, then all hashes and HMACs recomputed."),
    ]


# ── Main ─────────────────────────────────────────────────────────────────────

def stage(out: Path, checksums: Path, image_weights: Path, text_model: Path) -> Dict[str, Any]:
    for p in (REPO, REPO / "orchestrator" / "app"):
        if str(p) not in sys.path:
            sys.path.insert(0, str(p))
    os.environ.setdefault("AEGIS_JUDGE_MODE", "deterministic")
    from security.forensics.evidence_vault import DEFAULT_SIGNING_KEY, UnifiedEvidenceVault
    from security.forensics.keyring import SigningKeyring
    from security.forensics.sealing import EvidenceSealer
    from security.forensics.timestamping import LocalTimestampAuthority

    fingerprints = {n: _sha((REPO / p).read_bytes()) for n, p in WEIGHTS.items()}
    fingerprints["detector_image"] = _sha((image_weights / "model.safetensors").read_bytes())

    bundles, trust = out / "bundles", out / "trust"
    entries: List[Dict[str, Any]] = []
    with tempfile.TemporaryDirectory(prefix="aegis_court_demo_", ignore_cleanup_errors=True) as tmp_s:
        tmp = Path(tmp_s)
        keyring = SigningKeyring(tmp / "keys", passphrase=secrets.token_bytes(32))
        tsa = LocalTimestampAuthority()
        vault = UnifiedEvidenceVault(
            vault_dir=tmp / "vault", signing_key=DEFAULT_SIGNING_KEY,
            sealer=EvidenceSealer(keyring, node_id="aegis-demo-node", tsa=tsa))
        with Detectors(image_weights, text_model, tmp) as dets:
            runs = [run_exhibit(dets, vault, m, fingerprints) for m in EXHIBITS]

        staged = tmp / "bundles"
        staged.mkdir()
        for run in runs:
            name = f"genuine_{run['modality']}.zip"
            vault.export_court_bundle(run["record_id"], output_zip_path=staged / name)
            entries.append({"file": name, "expect": "PASS", "description":
                            f"Real {run['modality']} detection: {run['verdict']} (score {run['score']}).", **run})
        for name, source, mutate, artifact, desc in _tampers(DEFAULT_SIGNING_KEY):
            files = _read_zip(staged / f"genuine_{source}.zip")
            before = dict(files)
            mutate(files)
            if files == before:
                raise RuntimeError(f"{name}: the tamper changed nothing")
            _write_zip(staged / name, files)
            entries.append({"file": name, "expect": "FAIL", "modality": source, "source": f"genuine_{source}.zip",
                            "failed_artifact": artifact, "description": desc})

        for folder in (bundles, trust):
            folder.mkdir(parents=True, exist_ok=True)
        for old in bundles.glob("*.zip"):
            old.unlink()
        for z in staged.glob("*.zip"):
            shutil.copyfile(z, bundles / z.name)
        keyring.export_trusted(trust / "trusted_keys.json")
        from cryptography.hazmat.primitives.serialization import Encoding
        (trust / "tsa.pem").write_bytes(tsa.cert.public_bytes(Encoding.PEM))

    (out / "expected.json").write_text(json.dumps({"bundles": entries}, indent=2) + "\n", encoding="utf-8", newline="\n")
    listed = sorted(bundles.glob("*.zip")) + [trust / "trusted_keys.json", trust / "tsa.pem", out / "expected.json"]
    checksums.parent.mkdir(parents=True, exist_ok=True)
    checksums.write_text("".join(f"{_sha(p.read_bytes())}  {p.relative_to(out).as_posix()}\n" for p in listed),
                         encoding="utf-8", newline="\n")
    return {"entries": entries}


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--out", type=Path, default=HERE)
    ap.add_argument("--checksums", type=Path, default=CHECKSUMS)
    ap.add_argument("--image-weights", type=Path, default=REPO / "detectors" / "image" / "weights")
    ap.add_argument("--text-model", type=Path, default=REPO / "detectors" / "text-detector" / "models" / "desklib-base")
    ap.add_argument("--force", action="store_true", help="Replace an existing bundle set (new keys, new checksums)")
    args = ap.parse_args()
    if any((args.out / "bundles").glob("*.zip")) and not args.force:
        ap.error(f"{args.out / 'bundles'} already holds a bundle set; pass --force to replace it")
    for entry in stage(args.out, args.checksums, args.image_weights, args.text_model)["entries"]:
        size = (args.out / "bundles" / entry["file"]).stat().st_size / 1024
        print(f"{entry['expect']}  {entry['file']:<46} {size:8.0f} KiB  {entry['description']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
