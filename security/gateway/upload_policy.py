"""
AEGIS upload policy shared by every entry point that accepts media.

SCHEMA.md section 1 says the orchestrator MUST enforce an extension allowlist
and verify magic bytes, and must confine identifiers that end up in file paths.
Until Month 3 only the gateway validator did this; the orchestrator (published
on :8000) and the bundle endpoint did not. This module is the single place that
policy lives so the orchestrator, the bundle parser and the pen-test harness all
apply the same rules.

Pure Python, no FastAPI imports, so any service can use it.
"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass
from typing import Optional

try:
    from security.gateway.validator.app.magic_bytes import sniff_extension
except ImportError:  # pragma: no cover - service containers that mount only /repo/security
    from gateway.validator.app.magic_bytes import sniff_extension  # type: ignore

# SCHEMA.md section 1 allowlist (.jpeg kept as an alias of .jpg, same as the validator).
ALLOWED_EXTENSIONS = frozenset({".mp4", ".mov", ".wav", ".mp3", ".jpg", ".jpeg", ".png", ".txt"})

MODALITY_EXTENSIONS = {
    "video": frozenset({".mp4", ".mov"}),
    "audio": frozenset({".wav", ".mp3"}),
    "image": frozenset({".jpg", ".jpeg", ".png"}),
    "text": frozenset({".txt"}),
}

# Bytes needed to sniff every allowlisted signature (MP4 'ftyp' sits at offset 4..8;
# text sniffing decodes this prefix, so keep it on a UTF-8-safe size).
SNIFF_BYTES = 4096

# Identifiers that end up inside file names (bundle_id, record_id, job_id).
_SAFE_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,127}$")


class UploadPolicyError(ValueError):
    """Raised when an upload or identifier violates policy. ``status_code`` maps to HTTP."""

    def __init__(self, status_code: int, detail: str) -> None:
        super().__init__(detail)
        self.status_code = status_code
        self.detail = detail


@dataclass(frozen=True)
class UploadDecision:
    extension: str
    detected_type: str


def security_profile() -> str:
    return os.environ.get("AEGIS_SECURITY_PROFILE", "dev").strip().lower()


def is_prod() -> bool:
    return security_profile() == "prod"


def safe_extension(filename: Optional[str]) -> str:
    name = os.path.basename((filename or "").replace("\\", "/"))
    return os.path.splitext(name)[1].lower()


def check_upload(
    filename: Optional[str],
    head: bytes,
    size_bytes: int,
    *,
    max_bytes: int,
    modality: Optional[str] = None,
) -> UploadDecision:
    """Allowlist + magic-byte + size check. Raises UploadPolicyError on violation.

    ``head`` is the first SNIFF_BYTES of the file. When a text prefix is cut in the
    middle of a multi-byte UTF-8 character, the trailing partial character is ignored.
    """
    if size_bytes <= 0:
        raise UploadPolicyError(400, "Empty upload.")
    if size_bytes > max_bytes:
        raise UploadPolicyError(413, f"Upload exceeds the {max_bytes} byte limit.")

    ext = safe_extension(filename)
    allowed = MODALITY_EXTENSIONS.get(modality, ALLOWED_EXTENSIONS) if modality else ALLOWED_EXTENSIONS
    if ext not in allowed:
        raise UploadPolicyError(415, f"File type '{ext or '(none)'}' is not on the allowlist.")

    sample = head[:SNIFF_BYTES]
    if ext == ".txt" and len(sample) == SNIFF_BYTES:
        # Drop up to 3 trailing bytes of a split UTF-8 sequence before sniffing.
        for cut in range(4):
            try:
                sample[: len(sample) - cut].decode("utf-8")
                sample = sample[: len(sample) - cut]
                break
            except UnicodeDecodeError:
                continue

    sniff = sniff_extension(ext, sample)
    if not sniff.valid:
        raise UploadPolicyError(415, "File content does not match its declared type.")
    return UploadDecision(extension=ext, detected_type=sniff.detected_type)


def safe_identifier(value: Optional[str], field_name: str = "identifier") -> str:
    """Return ``value`` if it is safe to embed in a file name, else raise UploadPolicyError(400)."""
    text = "" if value is None else str(value)
    if not _SAFE_ID_RE.fullmatch(text) or ".." in text:
        raise UploadPolicyError(400, f"Invalid {field_name}: use 1-128 characters from [A-Za-z0-9_.-].")
    return text
