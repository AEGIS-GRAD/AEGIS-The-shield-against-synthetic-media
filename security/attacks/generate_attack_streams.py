"""Builds tampered-stream fixtures from REAL video bytes (Month 4 Cyber Task 6, M2-L13).

Before Month 4 these fixtures were drawn by code: a gray rectangle, a moving circle
and Gaussian "PRNU" noise from a seeded RNG, and the benchmarks then *assigned* the
hash-chain and PRNU results from the scenario name. Nothing upstream was measured.

Now every fixture is cut from committed, real recordings, carries a real camera-side
SHA-256 hash chain in the exact format the live gateway verifies, and records the
provenance of every byte. Benchmarks and tests must compute integrity from these
bytes (see security/stream_integrity/byte_integrity.py); they never look at the
scenario name.

Sources (defaults; all committed in the repository, see provenance.json):
  A  live camera       web/public/sample_videos/authentic_feed.mp4
  B  other camera      web/public/sample_videos/manipulated_feed.mp4  (splice source)
  C  foreign sensor    web/public/sample_videos/deepfake_feed.mp4     (prnu_splice source)

Frames are made deterministic without interpolation: a centred crop, then an exact
integer 2x2 box average (or integer nearest-neighbour when the crop is not 640x480).
Decoded frames are BGR uint8, 320x240, the shape the gateway's PRNU stage expects.

Hash chain (identical to security/gateway/ingestion/server.py LiveHashChainValidator
and security/forensics/hash_chain.py):
    link[0]   = SHA-256( genesis_hex  || raw_BGR_bytes(frame 0) )
    link[i]   = SHA-256( link[i-1]_hex || raw_BGR_bytes(frame i) )
    genesis   = SHA-256(b"AEGIS_GENESIS")  (legacy, unbound session)

Scenarios (each manifest row records the hash the delivered frame CARRIES; whether it
verifies is for the verifier to find out):
  clean            camera A as captured, its own chain
  splice_*         a segment replaced by camera B footage
  replay_*         a segment replaced by earlier camera A footage
  reorder_*        two adjacent blocks of camera A footage swapped
    carried        injected frames keep the seq/timestamp/chain link they were captured with
    forged         seq/timestamp rewritten to look continuous; the chain field keeps the
                   genuine live link for that position (the attacker swaps payload bytes
                   in flight but cannot mint links for a session it cannot see)
  prnu_splice      a segment from a different recording (foreign sensor); the attacker
                   controls the capture path and RE-LINKS the chain, and forges metadata,
                   so only the PRNU check can catch it
  auth_bypass      camera A bytes unchanged; the attack is the device credential (mTLS),
                   so stream-level checks must pass and the transport layer must refuse it

Enrolled PRNU baseline: the fixture client certificate's CN is ``camera-001``, and the
gateway pre-loads ``security/forensics/baselines/camera-001.npy`` for it. That baseline
is built here from camera A frames that are never streamed (``--enroll-start``,
default 300-329, disjoint from the streamed frames 0..num_frames-1), with the gateway's
own extractor. ``--install-baseline`` writes it there together with a
``camera-001.provenance.json`` sidecar. The baseline it replaced was made from the old
seeded-RNG noise, and real camera-001 frames scored PCE ~17 against it.

Output (under --output-dir, default security/fixtures/tampered_streams/):
  index.csv               one row per scenario
  provenance.json         sources, parameters, tool versions, per-fixture SHA-256
  baselines/camera-001.npy  enrolled PRNU baseline for the fixture camera
  <scenario>/stream.mkv   FFV1 lossless video; decodes to the exact frames hashed
  <scenario>/manifest.csv one row per delivered frame
"""
from __future__ import annotations

import argparse
import csv
import datetime as dt
import hashlib
import json
import os
import platform
import shutil
import subprocess
import sys
from typing import Dict, List, Optional, Sequence, Tuple

import cv2
import numpy as np

REPO_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
if REPO_ROOT not in sys.path:
    sys.path.insert(0, REPO_ROOT)

from security.forensics.prnu import PRNUExtractor  # noqa: E402  (the gateway's own extractor)

DEFAULT_OUTPUT_DIR = os.path.join(REPO_ROOT, "security", "fixtures", "tampered_streams")
SAMPLE_DIR = os.path.join(REPO_ROOT, "web", "public", "sample_videos")
DEFAULT_SOURCE = os.path.join(SAMPLE_DIR, "authentic_feed.mp4")
DEFAULT_SPLICE_SOURCE = os.path.join(SAMPLE_DIR, "manipulated_feed.mp4")
DEFAULT_PRNU_SOURCE = os.path.join(SAMPLE_DIR, "deepfake_feed.mp4")

FOURCC = cv2.VideoWriter_fourcc(*"FFV1")
WIDTH, HEIGHT = 320, 240
GENESIS_HASH = hashlib.sha256(b"AEGIS_GENESIS").hexdigest()
CHAIN_ALGORITHM = "SHA-256(prev_link_hex_utf8 || raw_BGR_uint8_frame_bytes)"

# PRNU enrollment for the fixture camera (CN of security/transport/certs/client.crt).
ENROLL_CAMERA_ID = "camera-001"
DEFAULT_ENROLL_START, DEFAULT_ENROLL_FRAMES = 300, 30
PRNU_LEVEL, PRNU_WAVELET = 2, "db4"            # gateway LivePRNUValidator settings
COMMITTED_BASELINE_DIR = os.path.join(REPO_ROOT, "security", "forensics", "baselines")

# Camera A is the live camera; B and C are other devices with their own counters.
SEQ_BASE = {"A": 0, "B": 500_000, "C": 900_000}
TS_BASE_MS = {"A": 1_790_000_000_000, "B": 1_790_000_000_000 - 86_400_000, "C": 1_790_000_000_000 - 3_600_000}

MANIFEST_FIELDS = [
    "position", "sequence_number", "timestamp_ms", "chain_hash", "frame_sha256",
    "is_tampered", "tamper_type", "source_ref",
]
INDEX_FIELDS = [
    "scenario", "tamper_type", "metadata_mode", "chain_mode", "stream_path", "manifest_path",
    "reference_stream_path", "fps", "width", "height", "num_frames", "num_tampered",
    "first_tampered_position", "segment_start", "segment_length", "description",
]

DESCRIPTIONS = {
    ("none", "none"): "Untampered reference stream (real recording, camera-side hash chain).",
    ("splice", "carried"): "Segment replaced by another camera's real footage; injected frames keep that camera's sequence numbers, day-old timestamps and its own chain links.",
    ("splice", "forged"): "Segment replaced by another camera's real footage; sequence numbers and timestamps rewritten to look continuous; chain field keeps the genuine live links.",
    ("replay", "carried"): "Segment replaced by earlier footage of the same camera; replayed frames keep their original (duplicate, backwards) metadata and links.",
    ("replay", "forged"): "Segment replaced by earlier footage of the same camera; metadata rewritten to look continuous; chain field keeps the genuine live links.",
    ("reorder", "carried"): "Two adjacent blocks delivered swapped; frames keep original metadata and links, so values arrive out of order.",
    ("reorder", "forged"): "Two adjacent blocks delivered swapped; metadata rewritten to look in-order; chain field keeps the genuine live links.",
    ("prnu_splice", "forged"): "Segment from a different real recording (foreign sensor); metadata forged and the hash chain re-linked by an attacker who controls the capture path, so only the PRNU check can catch it.",
    ("auth_bypass", "invalid_credentials"): "Untouched camera bytes presented with invalid, untrusted or forged device credentials; must be refused by mTLS, not by stream checks.",
}


# ── Frame extraction (deterministic, no interpolation) ──────────────────────
def _to_target(frame: np.ndarray) -> np.ndarray:
    h, w = frame.shape[:2]
    if w >= 2 * WIDTH and h >= 2 * HEIGHT:
        x, y = (w - 2 * WIDTH) // 2, (h - 2 * HEIGHT) // 2
        f = frame[y:y + 2 * HEIGHT, x:x + 2 * WIDTH].astype(np.uint16)
        out = (f[0::2, 0::2] + f[1::2, 0::2] + f[0::2, 1::2] + f[1::2, 1::2] + 2) // 4
        return np.ascontiguousarray(out.astype(np.uint8))
    # Largest centred 4:3 crop, then integer nearest-neighbour sampling.
    cw = min(w, (h * 4) // 3)
    ch = (cw * 3) // 4
    x, y = (w - cw) // 2, (h - ch) // 2
    crop = frame[y:y + ch, x:x + cw]
    rows = (np.arange(HEIGHT) * ch) // HEIGHT
    cols = (np.arange(WIDTH) * cw) // WIDTH
    return np.ascontiguousarray(crop[rows][:, cols])


def read_frames(path: str, max_frames: int) -> Tuple[List[np.ndarray], float, Tuple[int, int]]:
    if not os.path.isfile(path):
        raise FileNotFoundError(
            f"Real source video not found: {path}. Fixtures are only built from real bytes; "
            "there is no synthetic fallback."
        )
    cap = cv2.VideoCapture(path)
    if not cap.isOpened():
        raise RuntimeError(f"OpenCV cannot decode {path}")
    fps = cap.get(cv2.CAP_PROP_FPS) or 25.0
    native = (int(cap.get(cv2.CAP_PROP_FRAME_WIDTH)), int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT)))
    frames: List[np.ndarray] = []
    while len(frames) < max_frames:
        ok, frame = cap.read()
        if not ok:
            break
        frames.append(_to_target(frame))
    cap.release()
    return frames, float(fps), native


# ── Hash chain ──────────────────────────────────────────────────────────────
def chain_links(frames: Sequence[np.ndarray], genesis: str = GENESIS_HASH) -> List[str]:
    links, prev = [], genesis
    for f in frames:
        h = hashlib.sha256()
        h.update(prev.encode("utf-8"))
        h.update(f.tobytes())
        prev = h.hexdigest()
        links.append(prev)
    return links


def sha256_file(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for block in iter(lambda: fh.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


def frames_digest(frame_hashes: Sequence[str]) -> str:
    return hashlib.sha256("\n".join(frame_hashes).encode("ascii")).hexdigest()


# ── Scenario construction ───────────────────────────────────────────────────
def capture_meta(source: str, index: int, fps: float) -> Tuple[int, int]:
    return SEQ_BASE[source] + index, TS_BASE_MS[source] + round(index * 1000 / fps)


def build_refs(tamper_type: str, n: int, start: int, length: int) -> List[Tuple[str, int]]:
    refs = [("A", i) for i in range(n)]
    seg = range(start, start + length)
    if tamper_type == "splice":
        for j, pos in enumerate(seg):
            refs[pos] = ("B", j)
    elif tamper_type == "prnu_splice":
        for pos in seg:
            refs[pos] = ("C", pos)
    elif tamper_type == "replay":
        for j, pos in enumerate(seg):
            refs[pos] = ("A", start - length + j)
    elif tamper_type == "reorder":
        half = length // 2
        swapped = list(range(start + half, start + length)) + list(range(start, start + half))
        for pos, src in zip(seg, swapped):
            refs[pos] = ("A", src)
    return refs


def write_stream(path: str, frames: Sequence[np.ndarray], fps: float) -> None:
    writer = cv2.VideoWriter(path, FOURCC, fps, (WIDTH, HEIGHT))
    if not writer.isOpened():
        raise RuntimeError(f"OpenCV cannot write FFV1 video to {path}")
    for frame in frames:
        writer.write(frame)
    writer.release()


def _git_commit() -> Optional[str]:
    try:
        out = subprocess.run(["git", "rev-parse", "HEAD"], cwd=REPO_ROOT, capture_output=True, text=True, timeout=10)
        return out.stdout.strip() or None
    except Exception:
        return None


def _rel(path: str) -> str:
    try:
        return os.path.relpath(path, REPO_ROOT).replace("\\", "/")
    except ValueError:
        return path


def generate(output_dir: str, source: str = DEFAULT_SOURCE, splice_source: str = DEFAULT_SPLICE_SOURCE,
             prnu_source: str = DEFAULT_PRNU_SOURCE, num_frames: int = 150,
             fps: Optional[float] = None, enroll_start: int = DEFAULT_ENROLL_START,
             enroll_frames: int = DEFAULT_ENROLL_FRAMES, install_baseline: bool = False) -> str:
    all_a, src_fps, native_a = read_frames(source, max(num_frames, enroll_start + enroll_frames))
    frames_a = all_a[:num_frames]
    enroll = all_a[enroll_start:enroll_start + enroll_frames]
    fps = float(fps or src_fps)
    n = len(frames_a)
    if enroll_start < n or len(enroll) < enroll_frames:
        raise ValueError(f"Enrollment frames [{enroll_start}, {enroll_start + enroll_frames}) must exist in "
                         f"{source} and not overlap the {n} streamed frames")
    length = max(2, (n // 6) // 2 * 2)
    start = n // 3
    if n < 30 or start < length or start + length > n:
        raise ValueError(f"Source too short for tampering segments: {n} frames")

    frames_b, _, native_b = read_frames(splice_source, length)
    if len(frames_b) < length:
        raise ValueError(f"Splice source needs >= {length} frames, got {len(frames_b)}")
    frames_c, _, native_c = read_frames(prnu_source, n)
    if len(frames_c) < start + length:
        raise ValueError(f"PRNU source needs >= {start + length} frames, got {len(frames_c)}")

    pools = {"A": frames_a, "B": frames_b, "C": frames_c}
    # Each camera hashes what it captured, from the same unbound genesis.
    capture_links = {k: chain_links(v) for k, v in pools.items()}

    os.makedirs(output_dir, exist_ok=True)
    reference_path = os.path.join(output_dir, "clean", "stream.mkv")
    scenarios = [("clean", "none", "none")] + [
        (f"{t}_{m}", t, m) for t in ("splice", "replay", "reorder") for m in ("carried", "forged")
    ] + [("prnu_splice", "prnu_splice", "forged"), ("auth_bypass", "auth_bypass", "invalid_credentials")]

    index_rows, prov_scenarios = [], {}
    for name, tamper_type, mode in scenarios:
        scenario_dir = os.path.join(output_dir, name)
        os.makedirs(scenario_dir, exist_ok=True)
        refs = build_refs(tamper_type, n, start, length)
        delivered = [pools[src][idx] for src, idx in refs]
        live_links = capture_links["A"]

        if tamper_type == "prnu_splice":
            chain_mode = "relinked"
            links = chain_links(delivered)
        elif mode == "carried":
            chain_mode = "carried"
            links = [capture_links[src][idx] for src, idx in refs]
        else:  # clean, auth_bypass, *_forged: the genuine live link for each position
            chain_mode = "camera" if tamper_type in ("none", "auth_bypass") else "live_link_kept"
            links = list(live_links)

        stream_path = os.path.join(scenario_dir, "stream.mkv")
        write_stream(stream_path, delivered, fps)

        rows = []
        for pos, (src, idx) in enumerate(refs):
            if mode == "carried":
                seq, ts = capture_meta(src, idx, fps)
            else:
                seq, ts = capture_meta("A", pos, fps)
            tampered = tamper_type == "auth_bypass" or (src, idx) != ("A", pos)
            rows.append({
                "position": pos,
                "sequence_number": seq,
                "timestamp_ms": ts,
                "chain_hash": links[pos],
                "frame_sha256": hashlib.sha256(delivered[pos].tobytes()).hexdigest(),
                "is_tampered": tampered,
                "tamper_type": tamper_type if tampered else "none",
                "source_ref": f"{src}:{idx}",
            })
        manifest_path = os.path.join(scenario_dir, "manifest.csv")
        with open(manifest_path, "w", newline="") as f:
            writer = csv.DictWriter(f, fieldnames=MANIFEST_FIELDS)
            writer.writeheader()
            writer.writerows(rows)

        tampered_positions = [r["position"] for r in rows if r["is_tampered"]]
        is_auth = tamper_type == "auth_bypass"
        index_rows.append({
            "scenario": name,
            "tamper_type": tamper_type,
            "metadata_mode": mode,
            "chain_mode": chain_mode,
            "stream_path": os.path.relpath(stream_path, output_dir),
            "manifest_path": os.path.relpath(manifest_path, output_dir),
            "reference_stream_path": os.path.relpath(reference_path, output_dir),
            "fps": fps, "width": WIDTH, "height": HEIGHT,
            "num_frames": n,
            "num_tampered": len(tampered_positions),
            "first_tampered_position": tampered_positions[0] if tampered_positions else -1,
            "segment_start": 0 if is_auth else (start if tampered_positions else -1),
            "segment_length": n if is_auth else (length if tampered_positions else 0),
            "description": DESCRIPTIONS[(tamper_type, mode)],
        })
        prov_scenarios[name] = {
            "stream_sha256": sha256_file(stream_path),
            "manifest_sha256": sha256_file(manifest_path),
            "frames_digest": frames_digest([r["frame_sha256"] for r in rows]),
            "chain_head_delivered": links[-1],
            "num_frames": n,
            "num_tampered": len(tampered_positions),
            "source_refs_digest": hashlib.sha256(",".join(r["source_ref"] for r in rows).encode()).hexdigest(),
        }
        print(f"Generated {name}: {len(tampered_positions)}/{n} tampered frames -> {stream_path}")

    # Enrolled PRNU baseline for the fixture camera, from frames that are never streamed.
    baseline = PRNUExtractor(level=PRNU_LEVEL, wavelet=PRNU_WAVELET).generate_baseline(enroll)
    baseline_path = os.path.join(output_dir, "baselines", f"{ENROLL_CAMERA_ID}.npy")
    os.makedirs(os.path.dirname(baseline_path), exist_ok=True)
    np.save(baseline_path, baseline)
    enrolled = {
        "camera_id": ENROLL_CAMERA_ID,
        "path": os.path.relpath(baseline_path, output_dir),
        "sha256": sha256_file(baseline_path),
        "shape": list(baseline.shape), "dtype": str(baseline.dtype),
        "source": "A", "source_sha256": sha256_file(source),
        "source_frames": [enroll_start, enroll_start + enroll_frames],
        "disjoint_from_streamed_frames": [0, n],
        "extractor": f"security.forensics.prnu.PRNUExtractor(level={PRNU_LEVEL}, wavelet={PRNU_WAVELET!r})"
                     ".generate_baseline",
        "frame_transform": "_to_target (centre crop, integer 2x2 box average / nearest-neighbour)",
    }

    index_path = os.path.join(output_dir, "index.csv")
    with open(index_path, "w", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=INDEX_FIELDS)
        writer.writeheader()
        writer.writerows(index_rows)

    def _src(role: str, path: str, native, used: int) -> Dict:
        return {"role": role, "path": _rel(path), "sha256": sha256_file(path), "bytes": os.path.getsize(path),
                "native_resolution": list(native), "frames_used": used}

    provenance = {
        "schema": "aegis-fixture-provenance/v1",
        "generator": _rel(os.path.abspath(__file__)),
        "generator_sha256": sha256_file(os.path.abspath(__file__)),
        "git_commit": _git_commit(),
        "generated_at_utc": dt.datetime.now(dt.timezone.utc).isoformat(),
        "tools": {"python": platform.python_version(), "opencv": cv2.__version__, "numpy": np.__version__,
                  "platform": platform.platform()},
        "parameters": {"num_frames": n, "fps": fps, "segment_start": start, "segment_length": length,
                       "width": WIDTH, "height": HEIGHT, "codec": "FFV1"},
        "chain": {"algorithm": CHAIN_ALGORITHM, "genesis": GENESIS_HASH},
        "sources": {
            "A": _src("live camera", source, native_a, n),
            "B": _src("other camera (splice source)", splice_source, native_b, length),
            "C": _src("foreign sensor (prnu_splice source)", prnu_source, native_c, start + length),
        },
        "scenarios": prov_scenarios,
        "enrolled_baseline": enrolled,
        "notes": [
            "No synthetic frames, constants or scenario-name flags: integrity must be computed from these bytes.",
            "Sources are broadcast news recordings, not raw CCTV captures; PRNU separation on them "
            "reflects source/scene differences as much as sensor noise (see M3-L25).",
        ],
    }
    with open(os.path.join(output_dir, "provenance.json"), "w", encoding="utf-8") as f:
        json.dump(provenance, f, indent=2)
    print(f"Wrote {len(index_rows)} scenarios to {index_path} (+ provenance.json)")

    if install_baseline:
        os.makedirs(COMMITTED_BASELINE_DIR, exist_ok=True)
        dest = os.path.join(COMMITTED_BASELINE_DIR, f"{ENROLL_CAMERA_ID}.npy")
        shutil.copyfile(baseline_path, dest)
        sidecar = {k: provenance[k] for k in ("schema", "generator", "generator_sha256", "git_commit",
                                               "generated_at_utc", "tools")}
        sidecar["enrolled_baseline"] = dict(enrolled, path=_rel(dest))
        sidecar["source"] = provenance["sources"]["A"]
        with open(os.path.join(COMMITTED_BASELINE_DIR, f"{ENROLL_CAMERA_ID}.provenance.json"), "w",
                  encoding="utf-8") as f:
            json.dump(sidecar, f, indent=2)
            f.write("\n")
        print(f"Installed enrolled baseline -> {_rel(dest)} (+ provenance sidecar)")
    return index_path


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--output-dir", default=DEFAULT_OUTPUT_DIR)
    parser.add_argument("--source", default=DEFAULT_SOURCE, help="Real video used as the live camera (A)")
    parser.add_argument("--splice-source", default=DEFAULT_SPLICE_SOURCE, help="Real video from another camera (B)")
    parser.add_argument("--prnu-source", default=DEFAULT_PRNU_SOURCE, help="Real video from a foreign sensor (C)")
    parser.add_argument("--num-frames", type=int, default=150, help="Frames read from the live source")
    parser.add_argument("--fps", type=float, default=None,
                        help="Nominal camera rate written to metadata (default: the source's own rate)")
    parser.add_argument("--enroll-start", type=int, default=DEFAULT_ENROLL_START,
                        help="First camera-A frame used for PRNU enrollment (must not be streamed)")
    parser.add_argument("--enroll-frames", type=int, default=DEFAULT_ENROLL_FRAMES)
    parser.add_argument("--install-baseline", action="store_true",
                        help=f"Also write security/forensics/baselines/{ENROLL_CAMERA_ID}.npy (+ provenance sidecar)")
    parser.add_argument("--clean", action="store_true", help="Remove --output-dir before generating")
    args = parser.parse_args(argv)

    if args.clean and os.path.isdir(args.output_dir):
        shutil.rmtree(args.output_dir)
    generate(args.output_dir, args.source, args.splice_source, args.prnu_source, args.num_frames, args.fps,
             args.enroll_start, args.enroll_frames, args.install_baseline)
    return 0


if __name__ == "__main__":
    sys.exit(main())
