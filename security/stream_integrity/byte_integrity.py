"""Computes a stream's integrity signals from its BYTES (Month 4 Cyber Task 6, M2-L13).

The surveillance benchmarks used to set ``hash_chain_ok`` / ``prnu_ok`` from the
scenario's name, so a 100% detection rate was guaranteed rather than measured. This
module is the only place benchmarks and tests should get those flags from:

* **Hash chain** — recomputes ``SHA-256(prev_link || raw BGR frame bytes)`` over the
  decoded frames and compares each link with the one the frame carried
  (``manifest.csv: chain_hash``). Same semantics as the gateway's
  ``LiveHashChainValidator``: after the first mismatch the chain is broken for
  the rest of the stream (the verifier does not adopt the attacker's link).
* **Sequence / timestamps** — the gateway's ``StreamValidator``.
* **PRNU** — the gateway's ``LivePRNUValidator`` with its default settings: unless a
  baseline is enrolled, it bootstraps from the first frames it sees.

Nothing here reads ``is_tampered``, ``tamper_type`` or the scenario name; those are
ground truth for scoring, not inputs.
"""
from __future__ import annotations

import csv
import hashlib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Iterator, List, Optional, Tuple

import cv2
import numpy as np

from .stream_validator import StreamValidator

try:  # security/ on sys.path (gateway layout) or repo root
    from forensics.prnu import LivePRNUValidator
except ImportError:  # pragma: no cover - import path depends on caller
    from security.forensics.prnu import LivePRNUValidator

GENESIS_HASH = hashlib.sha256(b"AEGIS_GENESIS").hexdigest()
DEFAULT_PCE_THRESHOLD = 50.0      # gateway default (AEGIS_PRNU_PCE_THRESHOLD)
DEFAULT_BOOTSTRAP_FRAMES = 15     # gateway default (AEGIS_PRNU_BOOTSTRAP_FRAMES)


class ChainVerifier:
    """Streaming hash-chain verifier with the gateway's semantics."""

    def __init__(self, genesis: str = GENESIS_HASH):
        self.current = genesis
        self.broken_at: Optional[int] = None

    def check(self, position: int, frame_bytes: bytes, carried_link: str) -> bool:
        if self.broken_at is not None:
            return False
        h = hashlib.sha256()
        h.update(self.current.encode("utf-8"))
        h.update(frame_bytes)
        link = h.hexdigest()
        if link != carried_link:
            self.broken_at = position
            return False
        self.current = link
        return True


@dataclass
class FrameIntegrity:
    position: int
    sequence_number: int
    timestamp_ms: int
    frame_sha256: str
    frame_bytes_match_manifest: bool
    chain_ok: bool
    anomalies: List[str]
    prnu_ok: bool
    prnu_pce: float
    prnu_status: Optional[str]

    @property
    def fusion_pce(self) -> float:
        """The PCE the gateway hands FeedFusionEngine for this frame (ingestion/server.py).

        A frame with no PCE comparison yet (bootstrapping, interval skip: PCE <= 0) is
        passed as a neutral 100.0, not as a 0.0 that fusion would read as a mismatch.
        """
        if not self.prnu_ok:
            return self.prnu_pce
        return self.prnu_pce if self.prnu_pce > 0 else 100.0


@dataclass
class StreamIntegrity:
    num_frames: int = 0
    hash_chain_ok: bool = True
    first_chain_break: Optional[int] = None
    sequence_ok: bool = True
    first_sequence_anomaly: Optional[int] = None
    num_sequence_anomalies: int = 0
    prnu_ok: bool = True
    first_prnu_failure: Optional[int] = None
    num_prnu_failures: int = 0
    prnu_pce_min_checked: Optional[float] = None
    frames_match_manifest: bool = True
    frames: List[FrameIntegrity] = field(default_factory=list, repr=False)

    @property
    def integrity_ok(self) -> bool:
        return self.hash_chain_ok and self.sequence_ok and self.prnu_ok and self.frames_match_manifest

    def summary(self) -> dict:
        d = {k: v for k, v in self.__dict__.items() if k != "frames"}
        d["integrity_ok"] = self.integrity_ok
        return d


def read_manifest(path: Path | str) -> List[dict]:
    with open(path, newline="") as f:
        rows = list(csv.DictReader(f))
    if rows and "chain_hash" not in rows[0]:
        raise ValueError(
            f"{path} has no chain_hash column: it was produced by the pre-Month-4 synthetic "
            "generator. Regenerate with security/attacks/generate_attack_streams.py."
        )
    return rows


def iter_stream_integrity(
    stream_path: Path | str,
    manifest_path: Path | str,
    fps: float,
    *,
    genesis: str = GENESIS_HASH,
    camera_id: str = "fixture-camera",
    pce_threshold: float = DEFAULT_PCE_THRESHOLD,
    bootstrap_frames: int = DEFAULT_BOOTSTRAP_FRAMES,
    baseline: Optional[np.ndarray] = None,
) -> Iterator[Tuple[np.ndarray, FrameIntegrity]]:
    """Yields (decoded BGR frame, its integrity result) in arrival order."""
    manifest = read_manifest(manifest_path)
    chain = ChainVerifier(genesis)
    seq_validator = StreamValidator(fps=fps)
    prnu = LivePRNUValidator(level=2, wavelet="db4", pce_threshold=pce_threshold, check_interval=1,
                             bootstrap_frames=bootstrap_frames, target_shape=(240, 320))
    if baseline is not None:
        prnu.enroll_baseline(camera_id, baseline)

    cap = cv2.VideoCapture(str(stream_path))
    if not cap.isOpened():
        raise FileNotFoundError(f"Cannot open stream {stream_path}")
    try:
        for row in manifest:
            ok, frame = cap.read()
            if not ok:
                raise ValueError(f"{stream_path} has fewer frames than its manifest ({len(manifest)})")
            frame = np.ascontiguousarray(frame)
            raw = frame.tobytes()
            pos = int(row["position"])
            seq, ts = int(row["sequence_number"]), int(row["timestamp_ms"])
            digest = hashlib.sha256(raw).hexdigest()
            chain_ok = chain.check(pos, raw, row["chain_hash"])
            anomalies = [f"{a.kind}: {a.detail}" for a in seq_validator.check(seq, ts)]
            h, w = frame.shape[:2]
            prnu_ok, pce, status = prnu.verify_frame(camera_id, raw, seq, w, h)
            yield frame, FrameIntegrity(
                position=pos, sequence_number=seq, timestamp_ms=ts, frame_sha256=digest,
                frame_bytes_match_manifest=(digest == row.get("frame_sha256", digest)),
                chain_ok=chain_ok, anomalies=anomalies,
                prnu_ok=bool(prnu_ok), prnu_pce=float(pce), prnu_status=status,
            )
    finally:
        cap.release()


def analyze_stream(stream_path: Path | str, manifest_path: Path | str, fps: float, **kwargs) -> StreamIntegrity:
    """Whole-stream integrity computed from bytes."""
    res = StreamIntegrity()
    for _frame, fi in iter_stream_integrity(stream_path, manifest_path, fps, **kwargs):
        res.num_frames += 1
        res.frames.append(fi)
        if not fi.frame_bytes_match_manifest:
            res.frames_match_manifest = False
        if not fi.chain_ok and res.hash_chain_ok:
            res.hash_chain_ok, res.first_chain_break = False, fi.position
        if fi.anomalies:
            res.num_sequence_anomalies += len(fi.anomalies)
            if res.sequence_ok:
                res.sequence_ok, res.first_sequence_anomaly = False, fi.position
        compared = fi.prnu_status is None or str(fi.prnu_status).startswith("PRNU PCE")
        if compared:  # a real PCE comparison against the baseline happened (not bootstrap/skip)
            res.prnu_pce_min_checked = fi.prnu_pce if res.prnu_pce_min_checked is None else min(
                res.prnu_pce_min_checked, fi.prnu_pce)
        if not fi.prnu_ok:
            res.num_prnu_failures += 1
            if res.prnu_ok:
                res.prnu_ok, res.first_prnu_failure = False, fi.position
    return res


def analyze_fixture(fixtures_dir: Path | str, index_row: dict, **kwargs) -> StreamIntegrity:
    """Convenience wrapper for a row of generate_attack_streams.py's index.csv."""
    base = Path(fixtures_dir)
    fps = float(index_row.get("fps") or 25.0)
    return analyze_stream(base / index_row["stream_path"], base / index_row["manifest_path"], fps, **kwargs)


REPO_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_FIXTURES_DIR = REPO_ROOT / "security" / "fixtures" / "tampered_streams"


def ensure_real_fixtures(fallback_dir: Optional[Path | str] = None) -> Path:
    """Returns a directory of real-byte fixtures, generating them if needed.

    Uses security/fixtures/tampered_streams when it holds Month 4 fixtures (it has a
    provenance.json); pre-Month-4 synthetic fixtures are never used. Otherwise the
    generator runs into ``fallback_dir``. Tests call this instead of skipping, so a
    missing fixture can never turn into a silently skipped (passing) test.
    """
    if (DEFAULT_FIXTURES_DIR / "provenance.json").is_file() and (DEFAULT_FIXTURES_DIR / "index.csv").is_file():
        return DEFAULT_FIXTURES_DIR
    if fallback_dir is None:
        raise FileNotFoundError(
            f"No real-byte fixtures at {DEFAULT_FIXTURES_DIR}; run security/attacks/generate_attack_streams.py"
        )
    out = Path(fallback_dir)
    if not (out / "provenance.json").is_file():
        import subprocess
        import sys

        subprocess.run(
            [sys.executable, str(REPO_ROOT / "security" / "attacks" / "generate_attack_streams.py"),
             "--output-dir", str(out)],
            check=True, stdout=subprocess.DEVNULL,
        )
    return out


def load_index(fixtures_dir: Path | str) -> dict:
    with open(Path(fixtures_dir) / "index.csv", newline="") as f:
        return {row["scenario"]: row for row in csv.DictReader(f)}
