"""Deterministic hashing, perceptual dHash, text fingerprinting, and identity extraction."""

from __future__ import annotations

import hashlib
import re
import unicodedata
from pathlib import Path
from typing import TYPE_CHECKING, List, Optional, Set, Tuple

if TYPE_CHECKING:
    from PIL import Image

_PUNCT_RE = re.compile(r"[^\w\s]", re.UNICODE)
_WS_RE = re.compile(r"\s+")


def sha256_file(path: Path, chunk_size: int = 1 << 20) -> str:
    """Compute SHA-256 hex digest of a file."""
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        while block := fh.read(chunk_size):
            h.update(block)
    return h.hexdigest()


def sha256_text(text: str) -> str:
    """Compute SHA-256 hex digest of UTF-8 text."""
    return hashlib.sha256(text.encode("utf-8", errors="ignore")).hexdigest()


def normalize_text(text: str) -> str:
    """Normalize text for near-duplicate matching (NFKC, lowercase, punctuation stripped)."""
    norm = unicodedata.normalize("NFKC", text).lower()
    norm = _PUNCT_RE.sub(" ", norm)
    return _WS_RE.sub(" ", norm).strip()


def text_norm_sha256(text: str) -> str:
    """SHA-256 of normalized text."""
    return sha256_text(normalize_text(text))


def text_prefix_hash(text: str, chars: int = 80) -> str:
    """SHA-256 of the first `chars` characters of normalized text."""
    return sha256_text(normalize_text(text)[:chars])


def word_shingles(text: str, k: int = 5) -> Set[str]:
    """Build k-word shingles from normalized text for Jaccard near-duplicate checks."""
    words = normalize_text(text).split()
    if not words:
        return set()
    if len(words) < k:
        return {" ".join(words)}
    return {" ".join(words[i : i + k]) for i in range(len(words) - k + 1)}


def jaccard_similarity(a: Set[str], b: Set[str]) -> float:
    """Return Jaccard similarity between two shingle sets."""
    if not a or not b:
        return 0.0
    inter = len(a.intersection(b))
    if inter == 0:
        return 0.0
    union = len(a) + len(b) - inter
    return inter / union if union > 0 else 0.0


def compute_image_dhash(img: "Image.Image", hash_size: int = 8) -> str:
    """Compute 64-bit difference hash (dHash) as a 16-char hex string."""
    import numpy as np
    from PIL import Image

    lanczos = getattr(getattr(Image, "Resampling", Image), "LANCZOS")
    gray = img.convert("L").resize((hash_size + 1, hash_size), lanczos)
    pixels = np.asarray(gray, dtype=np.int16)
    diff = pixels[:, 1:] > pixels[:, :-1]
    bits = 0
    for bit in diff.flatten():
        bits = (bits << 1) | int(bool(bit))
    width = (hash_size * hash_size) // 4
    return f"{bits:0{width}x}"


def compute_image_file_dhash(path: Path, hash_size: int = 8) -> Optional[str]:
    """Compute dHash from an image file on disk, returning None if unreadable."""
    from PIL import Image

    try:
        with Image.open(path) as img:
            return compute_image_dhash(img, hash_size=hash_size)
    except Exception:
        return None


def compute_video_dhash(path: Path, hash_size: int = 8) -> Optional[str]:
    """Compute dHash of the representative middle frame of a video file."""
    import cv2
    from PIL import Image

    cap = cv2.VideoCapture(str(path))
    if not cap.isOpened():
        cap.release()
        return None
    try:
        total = int(cap.get(cv2.CAP_PROP_FRAME_COUNT) or 0)
        if total > 2:
            cap.set(cv2.CAP_PROP_POS_FRAMES, total // 2)
        ok, frame = cap.read()
        if not ok or frame is None:
            cap.set(cv2.CAP_PROP_POS_FRAMES, 0)
            ok, frame = cap.read()
        if not ok or frame is None:
            return None
        rgb = cv2.cvtColor(frame, cv2.COLOR_BGR2RGB)
        return compute_image_dhash(Image.fromarray(rgb), hash_size=hash_size)
    finally:
        cap.release()


def hamming_distance(hex_a: str, hex_b: str) -> int:
    """Bitwise Hamming distance between two equal-length hex dHashes."""
    if not hex_a or not hex_b:
        return 64
    return (int(hex_a, 16) ^ int(hex_b, 16)).bit_count()


def extract_video_identities(filename: str, dataset_hint: str = "") -> Tuple[List[str], str]:
    """Extract all subject identities (target + source) and source_video_id from a filename.

    Unlike single-ID parsers, this returns *every* identity embedded in swap/reenactment
    filenames (e.g. FF++ `000_003.mp4` or Celeb-DF `id0_id1_0000.mp4`) so reverse-swap
    leakage is caught deterministically.
    """
    stem = Path(filename).stem
    hint = dataset_hint.lower()

    if hint.startswith("ff") or "faceforensics" in hint:
        parts = re.findall(r"\d{3,}", stem)
        if parts:
            ids = [f"ffpp_id_{p}" for p in dict.fromkeys(parts)]
            return ids, f"ffpp_src_{parts[0]}"
        return [f"ffpp_id_{stem}"], f"ffpp_src_{stem}"

    if hint.startswith("celeb"):
        matches = [m.lower() for m in re.findall(r"id\d+", stem, re.IGNORECASE)]
        if matches:
            ids = [f"celeb_{m}" for m in dict.fromkeys(matches)]
            return ids, f"celeb_src_{matches[0]}"
        return [f"celeb_{stem}"], f"celeb_src_{stem}"

    if hint.startswith("wild"):
        seq = stem.split("_")[0]
        return [f"wild_{seq}"], f"wild_src_{seq}"

    if hint.startswith("df40") or "wav2lip" in hint or "wav2lip" in stem.lower():
        tokens = [t for t in stem.split("_") if t and t.lower() not in {"df40", "real", "fake", "wav2lip", "hq"}]
        num_tokens = [t for t in tokens if re.fullmatch(r"\d+", t)]
        if num_tokens:
            ids = [f"df40_id_{t}" for t in dict.fromkeys(num_tokens[:2])]
            return ids, f"df40_src_{num_tokens[0]}"
        id_tok = tokens[0] if tokens else stem
        return [f"df40_id_{id_tok}"], f"df40_src_{id_tok}"

    if "2024" in hint:
        part = stem.split("_")[0]
        return [f"eval2024_{part}"], f"eval2024_src_{part}"

    # Fallback pattern inference when dataset_hint is omitted
    if re.search(r"(?:^|_)id\d+", stem, re.IGNORECASE):
        matches = [m.lower() for m in re.findall(r"id\d+", stem, re.IGNORECASE)]
        ids = [f"celeb_{m}" for m in dict.fromkeys(matches)]
        return ids, f"celeb_src_{matches[0]}"

    if re.search(r"(?:^|_)\d{3,}(?:_\d{3,})?(?:_|$)", stem):
        parts = re.findall(r"\d{3,}", stem)
        ids = [f"ffpp_id_{p}" for p in dict.fromkeys(parts)]
        return ids, f"ffpp_src_{parts[0]}"

    return [f"gen_{stem}"], f"gen_src_{stem}"
