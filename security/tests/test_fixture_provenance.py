"""Provenance and real-byte guarantees for the surveillance attack fixtures.

Month 4 Cyber Task 6 (M2-L12, M2-L13). The fixtures used to be drawn by code (a gray
rectangle, a moving circle, seeded-RNG "PRNU"), and benchmarks set the integrity flags
from the scenario name. These tests pin what replaced that:

* every fixture is traceable: source videos and outputs match the SHA-256 values in
  provenance.json;
* the bytes are real and lossless: every decoded frame hashes to its manifest entry;
* the hash chain is the gateway/forensics chain, and the tampered variants were made
  by actually changing frames and links (not by relabelling);
* the enrolled camera-001 PRNU baseline that the gateway pre-loads comes from real
  camera frames that are never streamed, and it matches its provenance sidecar;
* none of the removed synthetic shortcuts come back.
"""
from __future__ import annotations

import csv
import hashlib
import importlib.util
import io
import json
import re
import tokenize
from pathlib import Path

import cv2
import numpy as np
import pytest

from security.forensics.hash_chain import FrameHashChain
from security.forensics.prnu import PRNUExtractor
from security.stream_integrity.byte_integrity import (
    DEFAULT_PCE_THRESHOLD,
    REPO_ROOT,
    ensure_real_fixtures,
    load_index,
    read_manifest,
)

GENERATOR = REPO_ROOT / "security" / "attacks" / "generate_attack_streams.py"
BASELINE_DIR = REPO_ROOT / "security" / "forensics" / "baselines"
COMMITTED_BASELINE = BASELINE_DIR / "camera-001.npy"
BASELINE_SIDECAR = BASELINE_DIR / "camera-001.provenance.json"


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _decode(path: Path):
    cap = cv2.VideoCapture(str(path))
    try:
        while True:
            ok, frame = cap.read()
            if not ok:
                return
            yield np.ascontiguousarray(frame)
    finally:
        cap.release()


@pytest.fixture(scope="module")
def fixtures(tmp_path_factory) -> Path:
    return Path(ensure_real_fixtures(tmp_path_factory.mktemp("fx") / "tampered_streams"))


@pytest.fixture(scope="module")
def provenance(fixtures) -> dict:
    return json.loads((fixtures / "provenance.json").read_text(encoding="utf-8"))


@pytest.fixture(scope="module")
def index(fixtures) -> dict:
    return load_index(fixtures)


@pytest.fixture(scope="module")
def manifests(fixtures, index) -> dict:
    return {name: read_manifest(fixtures / row["manifest_path"]) for name, row in index.items()}


@pytest.fixture(scope="module")
def generator_module():
    spec = importlib.util.spec_from_file_location("aegis_generate_attack_streams", GENERATOR)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


# ── Provenance ──────────────────────────────────────────────────────────────
def test_sources_are_committed_real_videos_pinned_by_sha256(provenance):
    assert provenance["schema"] == "aegis-fixture-provenance/v1"
    assert set(provenance["sources"]) == {"A", "B", "C"}
    for role, src in provenance["sources"].items():
        path = REPO_ROOT / src["path"]
        assert path.is_file(), f"source {role} missing: {path}"
        assert _sha256_file(path) == src["sha256"], f"source {role} changed since the fixtures were built"
        assert src["frames_used"] > 0


def test_every_fixture_file_matches_its_recorded_hash(fixtures, index, provenance, manifests):
    assert set(provenance["scenarios"]) == set(index)
    for name, row in index.items():
        rec = provenance["scenarios"][name]
        assert _sha256_file(fixtures / row["stream_path"]) == rec["stream_sha256"], name
        assert _sha256_file(fixtures / row["manifest_path"]) == rec["manifest_sha256"], name
        frame_hashes = [r["frame_sha256"] for r in manifests[name]]
        assert hashlib.sha256("\n".join(frame_hashes).encode("ascii")).hexdigest() == rec["frames_digest"], name
        assert len(frame_hashes) == rec["num_frames"] == int(row["num_frames"])


def test_streams_are_lossless_every_frame_hashes_to_its_manifest_entry(fixtures, index, manifests):
    for name, row in index.items():
        decoded = [hashlib.sha256(f.tobytes()).hexdigest() for f in _decode(fixtures / row["stream_path"])]
        assert decoded == [r["frame_sha256"] for r in manifests[name]], f"{name}: decode is not bit-exact"


# ── Hash chain and tampering are real ──────────────────────────────────────
def test_clean_chain_is_the_forensics_frame_hash_chain(fixtures, index, manifests, tmp_path):
    chain = FrameHashChain().generate_manifest(str(fixtures / index["clean"]["stream_path"]),
                                               str(tmp_path / "clean_chain.json"))
    assert [c["hash"] for c in chain] == [r["chain_hash"] for r in manifests["clean"]]


def test_tampered_variants_change_real_frames_and_nothing_else(manifests, index):
    clean = manifests["clean"]
    for name, rows in manifests.items():
        if name in ("clean", "auth_bypass"):
            continue
        tampered = {int(r["position"]) for r in rows if r["is_tampered"] == "True"}
        assert len(tampered) == int(index[name]["num_tampered"]) > 0
        relinked = index[name]["chain_mode"] == "relinked"  # the attacker's chain diverges for good
        for r, c in zip(rows, clean):
            pos = int(r["position"])
            if pos in tampered:
                assert r["frame_sha256"] != c["frame_sha256"], f"{name}@{pos}: labelled tampered, bytes unchanged"
            else:
                assert r["frame_sha256"] == c["frame_sha256"], f"{name}@{pos}: untampered frame differs"
                if not relinked:
                    assert r["chain_hash"] == c["chain_hash"], f"{name}@{pos}: untampered frame lost its link"


def test_auth_bypass_bytes_are_the_genuine_camera_bytes(manifests):
    for r, c in zip(manifests["auth_bypass"], manifests["clean"]):
        assert (r["frame_sha256"], r["chain_hash"]) == (c["frame_sha256"], c["chain_hash"])


def test_chain_field_follows_each_attack_model(manifests, index):
    clean_links = [r["chain_hash"] for r in manifests["clean"]]
    for name, rows in manifests.items():
        mode = index[name]["chain_mode"]
        links = [r["chain_hash"] for r in rows]
        start = int(index[name]["segment_start"])
        if mode in ("camera", "live_link_kept"):
            assert links == clean_links, name
        elif mode == "carried":
            assert links[start] != clean_links[start], name
        elif mode == "relinked":  # verified over the bytes in the next test
            assert links[:start] == clean_links[:start], name
            assert links[start] != clean_links[start], name
        else:
            pytest.fail(f"unknown chain_mode {mode!r} for {name}")


def test_relinked_prnu_splice_chain_verifies_over_its_bytes(fixtures, index, manifests):
    current = hashlib.sha256(b"AEGIS_GENESIS").hexdigest()
    for frame, r in zip(_decode(fixtures / index["prnu_splice"]["stream_path"]), manifests["prnu_splice"]):
        current = hashlib.sha256(current.encode() + frame.tobytes()).hexdigest()
        assert current == r["chain_hash"]


# ── Enrolled PRNU baseline for camera-001 ──────────────────────────────────
def test_committed_baseline_matches_its_provenance_sidecar():
    side = json.loads(BASELINE_SIDECAR.read_text(encoding="utf-8"))
    eb = side["enrolled_baseline"]
    assert eb["camera_id"] == "camera-001"
    assert _sha256_file(COMMITTED_BASELINE) == eb["sha256"]
    source = REPO_ROOT / side["source"]["path"]
    assert _sha256_file(source) == eb["source_sha256"] == side["source"]["sha256"]
    lo, hi = eb["source_frames"]
    s_lo, s_hi = eb["disjoint_from_streamed_frames"]
    assert hi <= s_lo or lo >= s_hi, "enrollment frames overlap the streamed test frames"


def test_committed_baseline_is_reproducible_from_the_real_source(generator_module):
    side = json.loads(BASELINE_SIDECAR.read_text(encoding="utf-8"))
    lo, hi = side["enrolled_baseline"]["source_frames"]
    frames, _, _ = generator_module.read_frames(str(REPO_ROOT / side["source"]["path"]), hi)
    rebuilt = PRNUExtractor(level=2, wavelet="db4").generate_baseline(frames[lo:hi])
    committed = np.load(COMMITTED_BASELINE)
    assert committed.shape == rebuilt.shape == (240, 320)
    # Bit-exactness across numpy/pywt builds is not guaranteed; identity of the pattern is.
    assert float(np.corrcoef(committed.ravel(), rebuilt.ravel())[0, 1]) > 0.999


def test_committed_baseline_accepts_the_camera_and_rejects_the_foreign_sensor(fixtures, index, manifests):
    base = np.load(COMMITTED_BASELINE)
    ex = PRNUExtractor(level=2, wavelet="db4")
    clean_pce = [ex.compute_pce(ex.extract_noise_residual(f), base)
                 for f in _decode(fixtures / index["clean"]["stream_path"])]
    assert min(clean_pce) >= DEFAULT_PCE_THRESHOLD, f"genuine camera-001 frame below threshold: {min(clean_pce):.1f}"
    row = index["prnu_splice"]
    seg = range(int(row["segment_start"]), int(row["segment_start"]) + int(row["segment_length"]))
    foreign = [ex.compute_pce(ex.extract_noise_residual(f), base)
               for i, f in enumerate(_decode(fixtures / row["stream_path"])) if i in seg]
    assert len(foreign) == len(seg)
    assert max(foreign) < DEFAULT_PCE_THRESHOLD, f"foreign-sensor frame accepted: {max(foreign):.1f}"


def test_generator_writes_the_same_baseline_it_records(fixtures, provenance):
    eb = provenance["enrolled_baseline"]
    assert _sha256_file(fixtures / eb["path"]) == eb["sha256"]


# ── The removed synthetic shortcuts stay removed ───────────────────────────
FIXTURE_DRIVEN = [
    "security/attacks/generate_attack_streams.py",
    "security/stream_integrity/byte_integrity.py",
    "security/fusion/tests/test_fusion_harness.py",
    "security/tests/test_harness_integration.py",
    "live_pipeline/test_fused_surveillance_pipeline.py",
    "eval/scripts/benchmark_surveillance_pipeline.py",
    "eval/scripts/benchmark_month2_vs_month1.py",
]
# Matched against code only (strings and comments stripped, tokens space-joined), so
# docstrings may still describe what was removed. Keyword-argument literals are banned;
# a running flag initialised to True and then AND-ed with measurements is not.
FORBIDDEN = {
    "synthetic frame generator": re.compile(r"\bsynthesize_frames\b|\bdefault_rng\b|\bnp \. random\b"),
    "name-to-flag tables": re.compile(r"\b(HASH_CHAIN_OK|PRNU_OK|EXPECTED_VERDICTS)\b"),
    "literal integrity flags": re.compile(r"[(,] (hash_chain_ok|prnu_ok) = (True|False)\b"),
    "hand-picked PCE values": re.compile(r"[(,] prnu_pce = \d"),
    "clean-reference hash substitution": re.compile(r"\bread_clean_hashes\b|\bclean_hashes\b"),
}
_SKIP_TOKENS = {tokenize.STRING, tokenize.COMMENT, tokenize.NL, tokenize.NEWLINE,
                tokenize.INDENT, tokenize.DEDENT, tokenize.ENCODING}


def _code_only(text: str) -> str:
    toks = tokenize.generate_tokens(io.StringIO(text).readline)
    return " ".join(t.string for t in toks
                    if t.type not in _SKIP_TOKENS and not tokenize.tok_name[t.type].startswith("FSTRING"))


def test_guard_scanner_sees_code_and_ignores_prose():
    code = _code_only('"""hash_chain_ok=True in a docstring"""\nf(x,\n  prnu_ok=False)  # prnu_pce=18\n')
    assert FORBIDDEN["literal integrity flags"].search(code)
    assert not FORBIDDEN["hand-picked PCE values"].search(code)
    assert not FORBIDDEN["literal integrity flags"].search(_code_only("hash_chain_ok = True\n"))


@pytest.mark.parametrize("relpath", FIXTURE_DRIVEN)
def test_no_synthetic_shortcuts(relpath):
    text = _code_only((REPO_ROOT / relpath).read_text(encoding="utf-8"))
    hits = {label: m.group(0) for label, rx in FORBIDDEN.items() for m in [rx.search(text)] if m}
    assert not hits, f"{relpath} reintroduces {hits}"


def test_manifest_column_contract(manifests):
    for name, rows in manifests.items():
        assert rows and set(rows[0]) >= {"position", "sequence_number", "timestamp_ms", "chain_hash",
                                          "frame_sha256", "is_tampered", "tamper_type", "source_ref"}, name


def test_index_has_no_hidden_integrity_answers(fixtures):
    with open(fixtures / "index.csv", newline="") as f:
        header = next(csv.reader(f))
    assert not {"hash_chain_ok", "prnu_ok", "expected_verdict"} & set(header)
