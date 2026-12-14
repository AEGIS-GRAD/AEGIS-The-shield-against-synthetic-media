#!/usr/bin/env python3
"""
AEGIS Independent Offline Evidence Verifier CLI
================================================
Standalone forensic verification utility complying with ISO/IEC 27037:2012
and US Federal Rules of Evidence (FRE) Rule 902(13)/(14).

Designed to run on any air-gapped auditor/examiner machine using ONLY the
Python 3 standard library — with zero dependency on the running AEGIS server,
databases, Docker containers, or repository codebase.

Supports:
  1. Unified Signed Evidence Bundles (`evidence.json`, `report.md`, `hashes.sha256`,
     `bundle_signature.sig`, `payload/*`, optional `seal.json` / `checkpoint.json`)
     for all 5 modalities (`video`, `audio`, `image`, `text`, `multimodal`) and
     live surveillance alerts (`INC-*`).
  2. Legacy Incident Packages (`manifest.json`, `evidence/*`).

Usage examples:
  python aegis_verify.py bundle.zip
  python aegis_verify.py sample_bundles/ --verbose --inspect
  python aegis_verify.py a.zip b.zip --json
"""

from __future__ import annotations

import argparse
import base64
import datetime as dt
import hashlib
import hmac
import json
import os
import sys
import zipfile
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

# The development HMAC key that shipped in the repository until Month 4. It is
# PUBLIC. It is never used as a silent default any more (M3-L18): it is only
# selected for bundles whose signature names it (or legacy bundles with no key
# ID), and such bundles are always reported "authenticity NOT ESTABLISHED".
PUBLIC_DEV_SIGNING_KEY = b"aegis_surveillance_node_secret_key_v1"
DEFAULT_SIGNING_KEY = PUBLIC_DEV_SIGNING_KEY  # backwards-compatible name
_KID_LABEL = b"AEGIS-VAULT-HMAC-KID-V1"


def hmac_key_id(key: bytes) -> str:
    """Key ID the vault records next to each HMAC (matches security/forensics/secret_policy.py)."""
    return "hk-" + hmac.new(key, _KID_LABEL, hashlib.sha256).hexdigest()[:16]


PUBLIC_DEV_KEY_ID = hmac_key_id(PUBLIC_DEV_SIGNING_KEY)

EXIT_VALID = 0
EXIT_INVALID = 1
EXIT_USAGE_ERROR = 2


@dataclass
class CheckResult:
    """Outcome of a single cryptographic verification step."""

    name: str
    passed: bool
    detail: str


@dataclass
class BundleMetadataSummary:
    """Extracted forensic metadata from a verified (or inspected) bundle."""

    bundle_format: str = "unknown"  # "unified_signed_bundle" | "legacy_incident_package"
    record_id: str = ""
    job_id: str = ""
    modality: str = ""
    verdict: str = ""
    calibrated_score: Optional[float] = None
    calibration_version: str = ""
    model_versions: Dict[str, str] = field(default_factory=dict)
    created_at_utc: str = ""
    input_sha256: str = ""
    record_hash: str = ""
    debate_rounds_count: int = 0
    files_verified: int = 0
    has_ed25519_seal: bool = False
    seal_status: str = "not checked (no --trusted-keys supplied; HMAC/SHA-256 verified)"
    # Month 3 pen-test PT3-E04: integrity is not authenticity. ESTABLISHED = Ed25519 seal
    # verified against a trusted keyring; SHARED_SECRET = HMAC with a private deployment key;
    # NOT_ESTABLISHED = HMAC with the public development key (anyone can mint such a bundle).
    authenticity: str = "UNKNOWN"
    authenticity_detail: str = ""
    # Key ID of the HMAC key the bundle signature names (None = legacy bundle) and
    # whether verification had to use the public development key.
    hmac_key_id: Optional[str] = None
    used_public_dev_key: bool = False
    court_bundle_version: str = ""
    artifact_chain_head: str = ""
    has_rfc3161_timestamp: bool = False
    rfc3161_gen_time: str = ""


@dataclass
class VerificationResult:
    """Structured result returned for each target bundle."""

    target: str
    is_valid: bool
    checks: List[CheckResult] = field(default_factory=list)
    summary: BundleMetadataSummary = field(default_factory=BundleMetadataSummary)
    error_reason: Optional[str] = None
    failed_artifacts: List[str] = field(default_factory=list)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "target": self.target,
            "is_valid": self.is_valid,
            "error_reason": self.error_reason,
            "failed_artifacts": list(self.failed_artifacts),
            "checks": [asdict(c) for c in self.checks],
            "summary": asdict(self.summary),
        }


def _read_bundle_files(target: Path) -> Dict[str, bytes]:
    """Reads archive entries into a normalized POSIX-keyed byte map."""
    files: Dict[str, bytes] = {}
    if target.is_file() and zipfile.is_zipfile(target):
        with zipfile.ZipFile(target, "r") as zf:
            for info in zf.infolist():
                if not info.is_dir():
                    files[info.filename.replace("\\", "/")] = zf.read(info.filename)
        return files
    if target.is_dir():
        for p in sorted(target.rglob("*")):
            if p.is_file():
                files[p.relative_to(target).as_posix()] = p.read_bytes()
        return files
    raise FileNotFoundError(f"Target '{target}' is neither a readable ZIP file nor a directory.")


def _verify_legacy_incident_package(target_str: str, files: Dict[str, bytes]) -> VerificationResult:
    """Verifies legacy Week-3 `manifest.json` + `evidence/` bundles."""
    checks: List[CheckResult] = []
    meta = BundleMetadataSummary(bundle_format="legacy_incident_package")

    if "manifest.json" not in files:
        checks.append(CheckResult("artifact_presence", False, "Missing manifest.json"))
        return VerificationResult(
            target=target_str,
            is_valid=False,
            checks=checks,
            summary=meta,
            error_reason="Missing manifest.json in legacy bundle.",
        )

    try:
        data = json.loads(files["manifest.json"].decode("utf-8"))
    except Exception as exc:
        checks.append(CheckResult("artifact_presence", False, f"Malformed manifest.json: {exc}"))
        return VerificationResult(
            target=target_str,
            is_valid=False,
            checks=checks,
            summary=meta,
            error_reason=f"Malformed manifest.json: {exc}",
        )

    primary = data.get("primary_frame") or {}
    expected_sha = primary.get("sha256", "")
    blob_rel = str(primary.get("blob_relpath", ""))
    ev_name = f"evidence/{os.path.basename(blob_rel)}"
    if ev_name not in files:
        checks.append(CheckResult("artifact_presence", False, f"Missing primary evidence blob '{ev_name}'"))
        return VerificationResult(
            target=target_str,
            is_valid=False,
            checks=checks,
            summary=meta,
            error_reason=f"Missing primary evidence blob '{ev_name}'",
        )
    checks.append(CheckResult("artifact_presence", True, "manifest.json and primary evidence blob present"))

    actual_sha = hashlib.sha256(files[ev_name]).hexdigest()
    sha_ok = bool(expected_sha) and hmac.compare_digest(actual_sha, expected_sha)
    checks.append(
        CheckResult(
            "payload_binding",
            sha_ok,
            f"SHA-256 matches ({actual_sha[:16]}...)"
            if sha_ok
            else f"SHA-256 mismatch: expected {expected_sha}, got {actual_sha}",
        )
    )

    meta.record_id = data.get("incident_id", "")
    meta.modality = "live_surveillance"
    meta.verdict = data.get("threat_type", "")
    meta.created_at_utc = data.get("created_at_utc", "")
    meta.input_sha256 = actual_sha
    meta.record_hash = data.get("record_hash", "")
    meta.files_verified = 2

    return VerificationResult(
        target=target_str,
        is_valid=sha_ok,
        checks=checks,
        summary=meta,
        error_reason=None if sha_ok else checks[-1].detail,
    )


def _verify_optional_ed25519_seal(
    files: Dict[str, bytes],
    record_id: str,
    record_hash: str,
    claimed_time: str,
    trusted_keys_path: str,
    tsa_cert_paths: Optional[Sequence[str]],
) -> Tuple[bool, str]:
    """Optional asymmetric Ed25519 + RFC 3161 TSA verification when keyring is provided."""
    if "seal.json" not in files:
        return False, "Bundle does not contain seal.json, but --trusted-keys was required."
    try:
        here = Path(__file__).resolve()
        repo_root = here.parent.parent.parent
        if str(repo_root) not in sys.path:
            sys.path.insert(0, str(repo_root))
        from security.forensics.keyring import TrustedKeys
        from security.forensics.sealing import verify_record_seal
        from security.forensics.timestamping import load_trusted_tsa_certs
    except Exception as exc:
        return False, f"Asymmetric seal check requires AEGIS keyring module + cryptography: {exc}"

    try:
        doc = json.loads(files["seal.json"].decode("utf-8"))
    except Exception as exc:
        return False, f"Malformed seal.json: {exc}"

    if doc.get("record_id") != record_id or doc.get("record_hash") != record_hash:
        return False, "seal.json record_id/record_hash does not match evidence.json (possible replay)."

    trusted = TrustedKeys.load(trusted_keys_path)
    tsa_trust = load_trusted_tsa_certs(list(tsa_cert_paths)) if tsa_cert_paths else None
    chk = verify_record_seal(
        doc.get("seal"),
        record_id,
        record_hash,
        trusted,
        tsa_trust=tsa_trust,
        require_timestamp=bool(tsa_trust),
        claimed_time=claimed_time,
    )
    if not chk.ok:
        return False, f"Ed25519 seal verification FAILED: {chk.reason}"
    tsa_note = f", TSA time={chk.tsa_time.isoformat()}" if chk.tsa_time and chk.tsa_trusted else ""
    return True, f"Ed25519 kid={chk.kid} (node={chk.node_id}{tsa_note})"


AUTH_ESTABLISHED = "ESTABLISHED"
AUTH_SHARED_SECRET = "SHARED_SECRET"
AUTH_NOT_ESTABLISHED = "NOT_ESTABLISHED"


def verify_bundle(
    target: Path | str,
    *,
    signing_key: Optional[bytes] = None,
    trusted_keys_path: Optional[str] = None,
    tsa_cert_paths: Optional[Sequence[str]] = None,
    require_authenticity: bool = False,
    require_court_bundle: bool = False,
    require_timestamp: bool = False,
) -> VerificationResult:
    """Verifies integrity (hashes, HMAC chain) and classifies authenticity.

    With ``require_authenticity`` a bundle whose authenticity is not established
    (public development key, no verified Ed25519 seal) is reported invalid.
    """
    res = _verify_bundle_integrity(
        target,
        signing_key=signing_key,
        trusted_keys_path=trusted_keys_path,
        tsa_cert_paths=tsa_cert_paths,
        require_court_bundle=require_court_bundle,
        require_timestamp=require_timestamp,
    )
    s = res.summary
    seal_verified = any(c.name == "ed25519_seal" and c.passed for c in res.checks)
    if seal_verified:
        s.authenticity = AUTH_ESTABLISHED
        s.authenticity_detail = "Ed25519 seal verified against the supplied trusted keyring."
    elif s.used_public_dev_key:
        s.authenticity = AUTH_NOT_ESTABLISHED
        s.authenticity_detail = (
            "Signed with the public development HMAC key; anyone with the AEGIS source code can "
            "produce a bundle that passes these checks. Verify with --trusted-keys (Ed25519) or "
            "the deployment's private --key/--key-env."
        )
    else:
        s.authenticity = AUTH_SHARED_SECRET
        s.authenticity_detail = "HMAC verified with a private deployment key (shared-secret trust)."

    if require_authenticity and res.is_valid and s.authenticity == AUTH_NOT_ESTABLISHED:
        res.is_valid = False
        res.error_reason = "Authenticity not established: " + s.authenticity_detail
        res.checks.append(CheckResult("authenticity", False, res.error_reason))
    return res


def _der_read_tlv(data: bytes, offset: int = 0) -> Tuple[int, bytes, bytes, int]:
    """Reads one ASN.1 DER TLV node: (tag, full_tlv_bytes, value_bytes, next_offset)."""
    if offset >= len(data):
        raise ValueError("Unexpected end of DER stream")
    tag = data[offset]
    idx = offset + 1
    if idx >= len(data):
        raise ValueError("Truncated DER length")
    first_len = data[idx]
    idx += 1
    if first_len < 0x80:
        length = first_len
    else:
        num_octets = first_len & 0x7F
        if num_octets == 0 or idx + num_octets > len(data):
            raise ValueError("Invalid DER length encoding")
        length = int.from_bytes(data[idx : idx + num_octets], "big")
        idx += num_octets
    end = idx + length
    if end > len(data):
        raise ValueError("DER value truncated")
    return tag, data[offset:end], data[idx:end], end


def _der_iter_children(value_bytes: bytes) -> List[Tuple[int, bytes, bytes]]:
    out: List[Tuple[int, bytes, bytes]] = []
    pos = 0
    while pos < len(value_bytes):
        t, full, val, pos = _der_read_tlv(value_bytes, pos)
        out.append((t, full, val))
    return out


def _der_decode_oid(raw: bytes) -> str:
    if not raw:
        return ""
    first = raw[0]
    parts = [first // 40, first % 40]
    val = 0
    for b in raw[1:]:
        val = (val << 7) | (b & 0x7F)
        if not (b & 0x80):
            parts.append(val)
            val = 0
    return ".".join(str(p) for p in parts)


def _parse_asn1_generalized_time(raw: bytes) -> dt.datetime:
    s = raw.decode("ascii").strip()
    if not s.endswith("Z"):
        raise ValueError(f"Unsupported GeneralizedTime format '{s}' (UTC Z expected)")
    core = s[:-1]
    if "." in core:
        base, frac = core.split(".", 1)
        frac = (frac + "000000")[:6]
        return dt.datetime.strptime(base + frac, "%Y%m%d%H%M%S%f").replace(tzinfo=dt.timezone.utc)
    return dt.datetime.strptime(core, "%Y%m%d%H%M%S").replace(tzinfo=dt.timezone.utc)


def _parse_iso_utc(text: str) -> Optional[dt.datetime]:
    if not text:
        return None
    val = dt.datetime.fromisoformat(text.replace("Z", "+00:00"))
    return val if val.tzinfo else val.replace(tzinfo=dt.timezone.utc)


def _parse_and_verify_rfc3161_der(
    token_der: bytes,
    expected_imprint: bytes,
    *,
    claimed_time: Optional[str] = None,
    max_clock_skew_s: float = 120.0,
) -> Tuple[bool, str, Optional[dt.datetime], bytes, bytes, Optional[int]]:
    """Pure Python stdlib offline RFC 3161 TimeStampToken DER parser & verifier."""
    try:
        top_tag, _, top_val, top_end = _der_read_tlv(token_der, 0)
        if top_tag != 0x30 or top_end != len(token_der):
            return False, "timestamp.tsr is not a valid DER ContentInfo SEQUENCE", None, b"", b"", None
        top_children = _der_iter_children(top_val)
        if len(top_children) < 2 or top_children[0][0] != 0x06 or _der_decode_oid(top_children[0][2]) != "1.2.840.113549.1.7.2":
            return False, "timestamp.tsr ContentInfo OID is not CMS SignedData", None, b"", b"", None
        _, _, wrapper_val = top_children[1]
        sd_tag, _, sd_val, _ = _der_read_tlv(wrapper_val, 0)
        if sd_tag != 0x30:
            return False, "SignedData is not a DER SEQUENCE", None, b"", b"", None
        sd_children = _der_iter_children(sd_val)
        if len(sd_children) < 4:
            return False, "SignedData missing required fields", None, b"", b"", None

        encap_val = sd_children[2][2]
        encap_children = _der_iter_children(encap_val)
        if not encap_children or encap_children[0][0] != 0x06 or _der_decode_oid(encap_children[0][2]) != "1.2.840.113549.1.9.16.1.4":
            return False, "encapContentInfo OID is not RFC 3161 TSTInfo", None, b"", b"", None
        _, _, eci_wrap = encap_children[1]
        os_tag, _, tst_der, _ = _der_read_tlv(eci_wrap, 0)
        if os_tag != 0x04:
            return False, "encapContentInfo content is not OCTET STRING", None, b"", b"", None

        tst_tag, _, tst_val, _ = _der_read_tlv(tst_der, 0)
        if tst_tag != 0x30:
            return False, "TSTInfo is not a DER SEQUENCE", None, b"", b"", None
        tst_children = _der_iter_children(tst_val)
        if len(tst_children) < 5:
            return False, "TSTInfo missing required fields", None, b"", b"", None

        mi_children = _der_iter_children(tst_children[2][2])
        alg_children = _der_iter_children(mi_children[0][2])
        if _der_decode_oid(alg_children[0][2]) != "2.16.840.1.101.3.4.2.1":
            return False, "TSTInfo messageImprint algorithm is not SHA-256", None, b"", b"", None
        token_imprint = mi_children[1][2]
        if not hmac.compare_digest(token_imprint, expected_imprint):
            return False, "RFC 3161 messageImprint does not match bundle chain/signature digest", None, b"", b"", None

        if tst_children[4][0] != 0x18:
            return False, "TSTInfo genTime is not ASN.1 GeneralizedTime", None, b"", b"", None
        gen_time = _parse_asn1_generalized_time(tst_children[4][2])

        signer_infos_node = [c for c in sd_children if c[0] == 0x31][-1]
        si_list = _der_iter_children(signer_infos_node[2])
        if len(si_list) != 1:
            return False, "Expected exactly one SignerInfo in timestamp.tsr", None, b"", b"", None
        si_children = _der_iter_children(si_list[0][2])
        sid_children = _der_iter_children(si_children[1][2])
        signer_serial = int.from_bytes(sid_children[1][2], "big") if len(sid_children) >= 2 else None

        signed_attrs_node = next((c for c in si_children if c[0] == 0xA0), None)
        if signed_attrs_node is None:
            return False, "SignerInfo missing signedAttrs", None, b"", b"", None
        sa_body = signed_attrs_node[2]
        if len(sa_body) < 0x80:
            signed_attrs_der = b"\x31" + bytes([len(sa_body)]) + sa_body
        else:
            lb = len(sa_body).to_bytes((len(sa_body).bit_length() + 7) // 8, "big")
            signed_attrs_der = b"\x31" + bytes([0x80 | len(lb)]) + lb + sa_body

        msg_digest_val: Optional[bytes] = None
        for attr in _der_iter_children(sa_body):
            ac = _der_iter_children(attr[2])
            if ac and ac[0][0] == 0x06 and _der_decode_oid(ac[0][2]) == "1.2.840.113549.1.9.4":
                set_items = _der_iter_children(ac[1][2])
                if set_items and set_items[0][0] == 0x04:
                    msg_digest_val = set_items[0][2]
        if msg_digest_val is None or not hmac.compare_digest(msg_digest_val, hashlib.sha256(tst_der).digest()):
            return False, "timestamp.tsr signed messageDigest does not match TSTInfo (token altered)", None, b"", b"", None

        sig_node = next((c for c in si_children if c[0] == 0x04), None)
        sig_bytes = sig_node[2] if sig_node else b""

        if claimed_time:
            claimed_dt = _parse_iso_utc(claimed_time)
            if claimed_dt is not None:
                skew = abs((gen_time - claimed_dt).total_seconds())
                if skew > max_clock_skew_s:
                    return (
                        False,
                        f"RFC 3161 genTime ({gen_time.isoformat()}) differs from claimed created_at_utc ({claimed_time}) by {skew:.1f}s (> {max_clock_skew_s}s)",
                        gen_time,
                        signed_attrs_der,
                        sig_bytes,
                        signer_serial,
                    )

        return True, f"RFC 3161 token valid (genTime={gen_time.isoformat()})", gen_time, signed_attrs_der, sig_bytes, signer_serial
    except Exception as exc:
        return False, f"Malformed RFC 3161 timestamp token: {exc}", None, b"", b"", None


def _verify_tsa_trust_anchors(
    token_der: bytes,
    expected_imprint: bytes,
    signed_attrs_der: bytes,
    sig_bytes: bytes,
    gen_time: dt.datetime,
    tsa_cert_paths: Sequence[str],
) -> Tuple[bool, str]:
    """Optional X.509 TSA signature + trust-anchor verification."""
    try:
        here = Path(__file__).resolve()
        repo_root = here.parent.parent.parent
        if str(repo_root) not in sys.path:
            sys.path.insert(0, str(repo_root))
        from security.forensics.timestamping import load_trusted_tsa_certs, verify_timestamp_token

        certs = load_trusted_tsa_certs(list(tsa_cert_paths))
        tv = verify_timestamp_token(token_der, expected_imprint, trusted=certs, require_trust=True)
        return True, f"RFC 3161 TSA cert trusted ({tv.tsa_subject}, genTime={tv.gen_time.isoformat()})"
    except ImportError:
        pass
    except Exception as exc:
        return False, f"RFC 3161 TSA trust verification FAILED: {exc}"

    try:
        from cryptography import x509
        from cryptography.exceptions import InvalidSignature
        from cryptography.hazmat.primitives import hashes
        from cryptography.hazmat.primitives.asymmetric import ec, ed25519, padding, rsa
        from cryptography.x509.oid import ExtendedKeyUsageOID

        trusted_certs: List[x509.Certificate] = []
        for p in tsa_cert_paths:
            raw = Path(p).read_bytes()
            try:
                trusted_certs.extend(x509.load_pem_x509_certificates(raw))
            except ValueError:
                trusted_certs.append(x509.load_der_x509_certificate(raw))
        for cert in trusted_certs:
            try:
                eku = cert.extensions.get_extension_for_class(x509.ExtendedKeyUsage)
                if ExtendedKeyUsageOID.TIME_STAMPING not in eku.value:
                    continue
                if not (cert.not_valid_before_utc <= gen_time <= cert.not_valid_after_utc):
                    continue
                pub = cert.public_key()
                if isinstance(pub, ec.EllipticCurvePublicKey):
                    pub.verify(sig_bytes, signed_attrs_der, ec.ECDSA(hashes.SHA256()))
                elif isinstance(pub, rsa.RSAPublicKey):
                    pub.verify(sig_bytes, signed_attrs_der, padding.PKCS1v15(), hashes.SHA256())
                elif isinstance(pub, ed25519.Ed25519PublicKey):
                    pub.verify(sig_bytes, signed_attrs_der)
                else:
                    continue
                return True, f"RFC 3161 TSA cert trusted ({cert.subject.rfc4514_string()}, genTime={gen_time.isoformat()})"
            except (InvalidSignature, Exception):
                continue
        return False, "timestamp.tsr signature does not chain to any supplied --tsa-cert anchor"
    except Exception as exc:
        return False, f"TSA certificate verification unavailable: {exc}"


def _verify_bundle_integrity(
    target: Path | str,
    *,
    signing_key: Optional[bytes] = None,
    trusted_keys_path: Optional[str] = None,
    tsa_cert_paths: Optional[Sequence[str]] = None,
    require_court_bundle: bool = False,
    require_timestamp: bool = False,
) -> VerificationResult:
    """Runs complete offline cryptographic verification on a single bundle or extracted directory."""
    target_path = Path(target)
    target_str = str(target_path)
    checks: List[CheckResult] = []
    meta = BundleMetadataSummary()

    try:
        files = _read_bundle_files(target_path)
    except Exception as exc:
        checks.append(CheckResult("artifact_presence", False, f"Cannot open bundle: {exc}"))
        return VerificationResult(
            target=target_str,
            is_valid=False,
            checks=checks,
            summary=meta,
            error_reason=f"Cannot open bundle: {exc}",
        )

    # Support legacy incident packages transparently
    if "evidence.json" not in files and "manifest.json" in files:
        return _verify_legacy_incident_package(target_str, files)

    meta.bundle_format = "unified_signed_bundle"
    meta.has_ed25519_seal = "seal.json" in files

    # ── Check 1: Artifact Presence ───────────────────────────────────────────
    required = ["evidence.json", "report.md", "hashes.sha256", "bundle_signature.sig"]
    if require_court_bundle:
        required.extend(["manifest.json", "report.html", "report.pdf", "artifacts/narrative.json", "artifacts/debate_transcript.json"])
    missing = [req for req in required if req not in files]
    payload_keys = sorted(k for k in files if k.startswith("payload/") and not k.endswith("/"))
    if not payload_keys:
        missing.append("payload/<media_or_frame_blob>")

    if missing:
        detail = f"Missing required bundle artifact(s): {', '.join(missing)}"
        checks.append(CheckResult("artifact_presence", False, detail))
        return VerificationResult(
            target=target_str, is_valid=False, checks=checks, summary=meta,
            error_reason=detail, failed_artifacts=list(missing),
        )

    checks.append(
        CheckResult(
            "artifact_presence",
            True,
            f"All required artifacts present ({len(required)} core files + {payload_keys[0]})",
        )
    )

    # ── Check 2: Manifest Hashes (hashes.sha256) ─────────────────────────────
    try:
        hashes_raw = files["hashes.sha256"].decode("utf-8")
    except UnicodeDecodeError as exc:
        detail = f"hashes.sha256 is not valid UTF-8: {exc}"
        checks.append(CheckResult("manifest_hashes", False, detail))
        return VerificationResult(
            target=target_str, is_valid=False, checks=checks, summary=meta,
            error_reason=detail, failed_artifacts=["hashes.sha256"],
        )

    listed_files: Dict[str, str] = {}
    hash_failures: List[str] = []
    first_hash_detail: Optional[str] = None
    for line in hashes_raw.splitlines():
        line = line.strip()
        if not line:
            continue
        parts = line.split(None, 1)
        if len(parts) != 2:
            detail = f"Malformed checksum line in hashes.sha256: '{line}'"
            checks.append(CheckResult("manifest_hashes", False, detail))
            return VerificationResult(
                target=target_str, is_valid=False, checks=checks, summary=meta,
                error_reason=detail, failed_artifacts=["hashes.sha256"],
            )
        expected_sha, relpath = parts[0].strip().lower(), parts[1].strip().replace("\\", "/")
        listed_files[relpath] = expected_sha
        if relpath not in files:
            hash_failures.append(relpath)
            if first_hash_detail is None:
                first_hash_detail = f"File listed in hashes.sha256 is missing from bundle: '{relpath}'"
            continue
        actual_sha = hashlib.sha256(files[relpath]).hexdigest()
        if not hmac.compare_digest(actual_sha, expected_sha):
            hash_failures.append(relpath)
            if first_hash_detail is None:
                first_hash_detail = (
                    f"SHA-256 mismatch for '{relpath}' "
                    f"(expected {expected_sha[:16]}..., got {actual_sha[:16]}...)"
                )

    if hash_failures:
        detail = first_hash_detail if len(hash_failures) == 1 else (
            f"SHA-256 mismatch/missing across {len(hash_failures)} artifact(s): {', '.join(hash_failures)}"
        )
        checks.append(CheckResult("manifest_hashes", False, detail))
        return VerificationResult(
            target=target_str, is_valid=False, checks=checks, summary=meta,
            error_reason=detail, failed_artifacts=hash_failures,
        )

    uncovered = [req for req in ("evidence.json", "report.md", payload_keys[0]) if req not in listed_files]
    if uncovered:
        detail = f"hashes.sha256 omits critical file(s): {', '.join(uncovered)}"
        checks.append(CheckResult("manifest_hashes", False, detail))
        return VerificationResult(
            target=target_str, is_valid=False, checks=checks, summary=meta,
            error_reason=detail, failed_artifacts=list(uncovered),
        )

    meta.files_verified = len(listed_files)
    checks.append(CheckResult("manifest_hashes", True, f"All {len(listed_files)} SHA-256 checksums matched byte-for-byte"))

    # ── Check 3: Bundle Signature (bundle_signature.sig) ─────────────────────
    try:
        sig_doc = json.loads(files["bundle_signature.sig"].decode("utf-8"))
    except Exception as exc:
        detail = f"Invalid JSON in bundle_signature.sig: {exc}"
        checks.append(CheckResult("bundle_signature", False, detail))
        return VerificationResult(
            target=target_str, is_valid=False, checks=checks, summary=meta,
            error_reason=detail, failed_artifacts=["bundle_signature.sig"],
        )

    hashes_sha = hashlib.sha256(files["hashes.sha256"]).hexdigest()
    evidence_sha = hashlib.sha256(files["evidence.json"]).hexdigest()
    if sig_doc.get("hashes_sha256") != hashes_sha or sig_doc.get("evidence_sha256") != evidence_sha:
        detail = "bundle_signature.sig digest mismatch (hashes.sha256 or evidence.json was altered)"
        checks.append(CheckResult("bundle_signature", False, detail))
        return VerificationResult(
            target=target_str, is_valid=False, checks=checks, summary=meta,
            error_reason=detail, failed_artifacts=["bundle_signature.sig"],
        )

    # Pick the HMAC key by the key ID the signature names. No silent default: a
    # bundle signed with a deployment key needs that key; only bundles that name
    # the public development key (or legacy bundles with no key ID) fall back to it.
    bundle_kid = sig_doc.get("key_id")
    meta.hmac_key_id = bundle_kid
    if signing_key is None:
        if bundle_kid not in (None, PUBLIC_DEV_KEY_ID):
            detail = (
                f"Bundle is signed with deployment HMAC key {bundle_kid}; supply that key with "
                "--key-file, --key-env or --key (no default key is assumed)."
            )
            checks.append(CheckResult("bundle_signature", False, detail))
            return VerificationResult(target=target_str, is_valid=False, checks=checks, summary=meta, error_reason=detail)
        signing_key = PUBLIC_DEV_SIGNING_KEY
    elif bundle_kid is not None and bundle_kid != hmac_key_id(signing_key):
        detail = (
            f"HMAC key ID mismatch: bundle signed with key {bundle_kid}, supplied key is "
            f"{hmac_key_id(signing_key)} (wrong or rotated key)."
        )
        checks.append(CheckResult("bundle_signature", False, detail))
        return VerificationResult(target=target_str, is_valid=False, checks=checks, summary=meta, error_reason=detail)
    meta.used_public_dev_key = hmac.compare_digest(signing_key, PUBLIC_DEV_SIGNING_KEY)

    expected_bundle_sig = hmac.new(signing_key, f"{hashes_sha}:{evidence_sha}".encode("utf-8"), hashlib.sha256).hexdigest()
    if not hmac.compare_digest(str(sig_doc.get("signature", "")), expected_bundle_sig):
        detail = "HMAC-SHA256 bundle signature verification FAILED (invalid key or forged bundle signature)"
        checks.append(CheckResult("bundle_signature", False, detail))
        return VerificationResult(
            target=target_str, is_valid=False, checks=checks, summary=meta,
            error_reason=detail, failed_artifacts=["bundle_signature.sig"],
        )

    checks.append(CheckResult("bundle_signature", True, f"HMAC-SHA256 bundle signature valid (sig={expected_bundle_sig[:16]}...)"))

    # ── Check 4: Parse evidence.json & Verify Raw Payload Binding ────────────
    try:
        evidence = json.loads(files["evidence.json"].decode("utf-8"))
    except Exception as exc:
        detail = f"Invalid JSON in evidence.json: {exc}"
        checks.append(CheckResult("payload_binding", False, detail))
        return VerificationResult(target=target_str, is_valid=False, checks=checks, summary=meta, error_reason=detail)

    record_id = evidence.get("verification_id") or evidence.get("incident_id", "")
    ts = evidence.get("created_at_utc", "")
    prev_hash = evidence.get("prev_record_hash", "")
    stored_rec_hash = evidence.get("record_hash", "")
    stored_rec_sig = evidence.get("signature", "")

    meta.record_id = record_id
    meta.job_id = evidence.get("job_id", "")
    meta.modality = evidence.get("modality", "live_surveillance")
    meta.verdict = evidence.get("verdict") or evidence.get("threat_type", "N/A")
    meta.calibrated_score = evidence.get("calibrated_score")
    meta.calibration_version = evidence.get("calibration_version", "N/A")
    meta.model_versions = dict(evidence.get("model_versions") or {})
    meta.created_at_utc = ts
    meta.record_hash = stored_rec_hash
    transcript = evidence.get("judge_transcript") or {}
    meta.debate_rounds_count = len(transcript.get("rounds", [])) if isinstance(transcript, dict) else 0

    expected_input_hash = evidence.get("input_hash") or (evidence.get("primary_frame") or {}).get("sha256", "")
    payload_sha = hashlib.sha256(files[payload_keys[0]]).hexdigest()
    meta.input_sha256 = payload_sha
    if not expected_input_hash or not hmac.compare_digest(payload_sha, expected_input_hash):
        detail = (
            f"Raw payload SHA-256 mismatch against evidence.json "
            f"(expected {expected_input_hash[:16]}..., got {payload_sha[:16]}...)"
        )
        checks.append(CheckResult("payload_binding", False, detail))
        return VerificationResult(target=target_str, is_valid=False, checks=checks, summary=meta, error_reason=detail)

    checks.append(CheckResult("payload_binding", True, f"Raw payload SHA-256 matches evidence manifest ({payload_sha[:16]}...)"))

    # ── Check 5: Tamper-Evident Ledger Chain Hash ────────────────────────────
    copy_dict = dict(evidence)
    copy_dict["record_hash"] = ""
    copy_dict["signature"] = ""
    manifest_digest = hashlib.sha256(json.dumps(copy_dict, sort_keys=True).encode("utf-8")).hexdigest()
    recomputed_rec_hash = hashlib.sha256(f"{prev_hash}:{record_id}:{ts}:{manifest_digest}".encode("utf-8")).hexdigest()
    if not stored_rec_hash or not hmac.compare_digest(recomputed_rec_hash, stored_rec_hash):
        detail = (
            f"Ledger record_hash mismatch for '{record_id}' "
            f"(expected {recomputed_rec_hash[:16]}..., stored {stored_rec_hash[:16]}...)"
        )
        checks.append(CheckResult("ledger_chain_hash", False, detail))
        return VerificationResult(target=target_str, is_valid=False, checks=checks, summary=meta, error_reason=detail)

    checks.append(CheckResult("ledger_chain_hash", True, f"Ledger chain hash valid ({stored_rec_hash[:16]}...)"))

    # ── Check 6: Ledger Record HMAC-SHA256 Signature ─────────────────────────
    expected_rec_sig = hmac.new(signing_key, stored_rec_hash.encode("utf-8"), hashlib.sha256).hexdigest()
    if not stored_rec_sig or not hmac.compare_digest(stored_rec_sig, expected_rec_sig):
        detail = f"Record HMAC-SHA256 signature mismatch for '{record_id}'"
        checks.append(CheckResult("record_signature", False, detail))
        return VerificationResult(target=target_str, is_valid=False, checks=checks, summary=meta, error_reason=detail)

    checks.append(CheckResult("record_signature", True, f"Record HMAC-SHA256 signature valid ({expected_rec_sig[:16]}...)"))

    # ── Check 6b: Grad-CAM & Timeline Artifact Integrity (if present) ────────
    for det_out in evidence.get("detector_outputs") or []:
        if not isinstance(det_out, dict):
            continue
        ev_block = det_out.get("evidence")
        if not isinstance(ev_block, dict):
            continue
        art_hashes = ev_block.get("artifact_hashes") or {}
        if art_hashes.get("timeline_sha256") and ev_block.get("timeline") is not None:
            recomputed_tl = hashlib.sha256(
                json.dumps(ev_block["timeline"], sort_keys=True).encode("utf-8")
            ).hexdigest()
            if not hmac.compare_digest(recomputed_tl, str(art_hashes["timeline_sha256"])):
                detail = "Video timeline SHA-256 mismatch inside evidence.json"
                checks.append(CheckResult("forensic_artifacts", False, detail))
                return VerificationResult(target=target_str, is_valid=False, checks=checks, summary=meta, error_reason=detail)
        if art_hashes.get("heatmaps_sha256") and ev_block.get("heatmaps") is not None:
            recomputed_hm = hashlib.sha256(
                json.dumps(ev_block["heatmaps"], sort_keys=True).encode("utf-8")
            ).hexdigest()
            if not hmac.compare_digest(recomputed_hm, str(art_hashes["heatmaps_sha256"])):
                detail = "Grad-CAM heatmaps SHA-256 mismatch inside evidence.json"
                checks.append(CheckResult("forensic_artifacts", False, detail))
                return VerificationResult(target=target_str, is_valid=False, checks=checks, summary=meta, error_reason=detail)
        for hm in ev_block.get("heatmaps") or []:
            if isinstance(hm, dict) and hm.get("overlay_b64") and hm.get("sha256"):
                import base64 as _b64
                try:
                    hm_sha = hashlib.sha256(_b64.b64decode(hm["overlay_b64"])).hexdigest()
                except Exception as exc:
                    detail = f"Invalid base64 in Grad-CAM heatmap artifact: {exc}"
                    checks.append(CheckResult("forensic_artifacts", False, detail))
                    return VerificationResult(target=target_str, is_valid=False, checks=checks, summary=meta, error_reason=detail)
                if not hmac.compare_digest(hm_sha, str(hm["sha256"])):
                    detail = f"Grad-CAM overlay PNG SHA-256 mismatch for frame {hm.get('orig_frame_index', hm.get('frame_index'))}"
                    checks.append(CheckResult("forensic_artifacts", False, detail))
                    return VerificationResult(target=target_str, is_valid=False, checks=checks, summary=meta, error_reason=detail)

    # ── Court Bundle v2 Checks (if manifest.json / ledger_excerpt / TSA present) ─
    chain_head_sha = ""
    court_chain_sig = ""
    if "manifest.json" in files or require_court_bundle:
        if "manifest.json" not in files:
            detail = "Missing manifest.json in court-admissible bundle"
            checks.append(CheckResult("artifact_chain", False, detail))
            return VerificationResult(
                target=target_str, is_valid=False, checks=checks, summary=meta,
                error_reason=detail, failed_artifacts=["manifest.json"],
            )
        try:
            court_manifest = json.loads(files["manifest.json"].decode("utf-8"))
        except Exception as exc:
            detail = f"Invalid JSON in manifest.json: {exc}"
            checks.append(CheckResult("artifact_chain", False, detail))
            return VerificationResult(
                target=target_str, is_valid=False, checks=checks, summary=meta,
                error_reason=detail, failed_artifacts=["manifest.json"],
            )

        meta.court_bundle_version = str(court_manifest.get("bundle_spec_version", "2.0"))
        art_list = court_manifest.get("artifacts")
        if not isinstance(art_list, list) or not art_list:
            detail = "manifest.json artifacts list is missing or empty"
            checks.append(CheckResult("artifact_chain", False, detail))
            return VerificationResult(
                target=target_str, is_valid=False, checks=checks, summary=meta,
                error_reason=detail, failed_artifacts=["manifest.json"],
            )

        if "manifest.json" not in listed_files:
            detail = "hashes.sha256 omits manifest.json"
            checks.append(CheckResult("artifact_chain", False, detail))
            return VerificationResult(
                target=target_str, is_valid=False, checks=checks, summary=meta,
                error_reason=detail, failed_artifacts=["hashes.sha256", "manifest.json"],
            )

        cur_chain = hashlib.sha256(f"AEGIS_COURT_BUNDLE_V2|{record_id}|{stored_rec_hash}".encode("utf-8")).hexdigest()
        if str(court_manifest.get("chain_genesis_sha256", "")) != cur_chain:
            detail = "manifest.json chain_genesis_sha256 does not bind to evidence.json record_id/record_hash"
            checks.append(CheckResult("artifact_chain", False, detail))
            return VerificationResult(
                target=target_str, is_valid=False, checks=checks, summary=meta,
                error_reason=detail, failed_artifacts=["manifest.json"],
            )

        listed_manifest_paths = set()
        for entry in art_list:
            art_path = str(entry.get("path", "")).replace("\\", "/")
            listed_manifest_paths.add(art_path)
            if art_path not in files:
                detail = f"Artifact declared in manifest.json is missing: '{art_path}'"
                checks.append(CheckResult("artifact_chain", False, detail))
                return VerificationResult(
                    target=target_str, is_valid=False, checks=checks, summary=meta,
                    error_reason=detail, failed_artifacts=[art_path],
                )
            raw_art = files[art_path]
            actual_art_sha = hashlib.sha256(raw_art).hexdigest()
            if not hmac.compare_digest(actual_art_sha, str(entry.get("sha256", ""))):
                detail = f"SHA-256 mismatch against manifest.json for '{art_path}'"
                checks.append(CheckResult("artifact_chain", False, detail))
                return VerificationResult(
                    target=target_str, is_valid=False, checks=checks, summary=meta,
                    error_reason=detail, failed_artifacts=[art_path],
                )
            if int(entry.get("byte_size", -1)) != len(raw_art):
                detail = f"Byte size mismatch against manifest.json for '{art_path}'"
                checks.append(CheckResult("artifact_chain", False, detail))
                return VerificationResult(
                    target=target_str, is_valid=False, checks=checks, summary=meta,
                    error_reason=detail, failed_artifacts=[art_path],
                )
            cur_chain = hashlib.sha256(f"{cur_chain}:{art_path}:{actual_art_sha}".encode("utf-8")).hexdigest()
            if not hmac.compare_digest(cur_chain, str(entry.get("chain_hash", ""))):
                detail = f"Artifact chain hash broken at '{art_path}'"
                checks.append(CheckResult("artifact_chain", False, detail))
                return VerificationResult(
                    target=target_str, is_valid=False, checks=checks, summary=meta,
                    error_reason=detail, failed_artifacts=[art_path],
                )

        # Ensure critical artifacts present in bundle are all covered by manifest.json
        for k in sorted(files):
            if (k.startswith("artifacts/") or k in ("report.html", "report.pdf", "ledger_excerpt.jsonl")) and k not in listed_manifest_paths:
                detail = f"Bundle artifact '{k}' is omitted from manifest.json chain"
                checks.append(CheckResult("artifact_chain", False, detail))
                return VerificationResult(
                    target=target_str, is_valid=False, checks=checks, summary=meta,
                    error_reason=detail, failed_artifacts=[k],
                )

        chain_head_sha = str(court_manifest.get("chain_head_sha256", ""))
        if not hmac.compare_digest(cur_chain, chain_head_sha):
            detail = "manifest.json chain_head_sha256 mismatch"
            checks.append(CheckResult("artifact_chain", False, detail))
            return VerificationResult(
                target=target_str, is_valid=False, checks=checks, summary=meta,
                error_reason=detail, failed_artifacts=["manifest.json"],
            )
        meta.artifact_chain_head = chain_head_sha

        # Verify court_chain_signature when present
        manifest_sha = hashlib.sha256(files["manifest.json"]).hexdigest()
        expected_court_sig = hmac.new(
            signing_key,
            f"{hashes_sha}:{evidence_sha}:{manifest_sha}:{chain_head_sha}".encode("utf-8"),
            hashlib.sha256,
        ).hexdigest()
        court_chain_sig = str(sig_doc.get("court_chain_signature", ""))
        if not court_chain_sig or not hmac.compare_digest(court_chain_sig, expected_court_sig):
            detail = "Court chain HMAC-SHA256 signature invalid in bundle_signature.sig"
            checks.append(CheckResult("artifact_chain", False, detail))
            return VerificationResult(
                target=target_str, is_valid=False, checks=checks, summary=meta,
                error_reason=detail, failed_artifacts=["bundle_signature.sig"],
            )

        # Cross-artifact consistency checks (pinpoint edited narrative / swapped overlay / tampered versions)
        if "artifacts/narrative.json" in files:
            try:
                nar_doc = json.loads(files["artifacts/narrative.json"].decode("utf-8"))
                expected_nar = (
                    (evidence.get("judge_transcript") or {}).get("forensic_justification", "")
                    if "verification_id" in evidence
                    else evidence.get("reasoning_narrative", "")
                )
                if str(nar_doc.get("forensic_justification", "")) != str(expected_nar):
                    detail = "artifacts/narrative.json text diverges from locked evidence.json justification"
                    checks.append(CheckResult("artifact_chain", False, detail))
                    return VerificationResult(
                        target=target_str, is_valid=False, checks=checks, summary=meta,
                        error_reason=detail, failed_artifacts=["artifacts/narrative.json"],
                    )
            except Exception as exc:
                detail = f"Invalid artifacts/narrative.json: {exc}"
                checks.append(CheckResult("artifact_chain", False, detail))
                return VerificationResult(
                    target=target_str, is_valid=False, checks=checks, summary=meta,
                    error_reason=detail, failed_artifacts=["artifacts/narrative.json"],
                )

        if "artifacts/debate_transcript.json" in files and "verification_id" in evidence:
            try:
                dt_doc = json.loads(files["artifacts/debate_transcript.json"].decode("utf-8"))
                if dt_doc != (evidence.get("judge_transcript") or {}):
                    detail = "artifacts/debate_transcript.json diverges from evidence.json judge_transcript"
                    checks.append(CheckResult("artifact_chain", False, detail))
                    return VerificationResult(
                        target=target_str, is_valid=False, checks=checks, summary=meta,
                        error_reason=detail, failed_artifacts=["artifacts/debate_transcript.json"],
                    )
            except Exception as exc:
                detail = f"Invalid artifacts/debate_transcript.json: {exc}"
                checks.append(CheckResult("artifact_chain", False, detail))
                return VerificationResult(
                    target=target_str, is_valid=False, checks=checks, summary=meta,
                    error_reason=detail, failed_artifacts=["artifacts/debate_transcript.json"],
                )

        for det_out in evidence.get("detector_outputs") or []:
            ev_blk = det_out.get("evidence") if isinstance(det_out, dict) else None
            if not isinstance(ev_blk, dict):
                continue
            for hm in ev_blk.get("heatmaps") or []:
                if not isinstance(hm, dict):
                    continue
                idx_lbl = hm.get("orig_frame_index", hm.get("frame_index", 0))
                rel_hm = f"artifacts/heatmaps/frame_{idx_lbl}.png"
                expected_hm_sha = hm.get("sha256") or (
                    hashlib.sha256(base64.b64decode(hm["overlay_b64"])).hexdigest() if hm.get("overlay_b64") else ""
                )
                if expected_hm_sha and rel_hm in files:
                    actual_png_sha = hashlib.sha256(files[rel_hm]).hexdigest()
                    if not hmac.compare_digest(actual_png_sha, str(expected_hm_sha)):
                        detail = f"Grad-CAM overlay '{rel_hm}' does not match evidence.json overlay digest (swapped overlay)"
                        checks.append(CheckResult("artifact_chain", False, detail))
                        return VerificationResult(
                            target=target_str, is_valid=False, checks=checks, summary=meta,
                            error_reason=detail, failed_artifacts=[rel_hm],
                        )

        checks.append(
            CheckResult(
                "artifact_chain",
                True,
                f"Sequential SHA-256 artifact chain valid ({len(art_list)} artifacts, head={chain_head_sha[:16]}...)",
            )
        )

    # ── Ledger Continuity Excerpt Check (detects dropped/reordered records) ─
    if "ledger_excerpt.jsonl" in files or require_court_bundle:
        if "ledger_excerpt.jsonl" not in files:
            detail = "Missing ledger_excerpt.jsonl in court-admissible bundle"
            checks.append(CheckResult("ledger_continuity", False, detail))
            return VerificationResult(
                target=target_str, is_valid=False, checks=checks, summary=meta,
                error_reason=detail, failed_artifacts=["ledger_excerpt.jsonl"],
            )
        try:
            raw_lines = [l for l in files["ledger_excerpt.jsonl"].decode("utf-8").splitlines() if l.strip()]
            excerpt_entries = [json.loads(l) for l in raw_lines]
        except Exception as exc:
            detail = f"Malformed ledger_excerpt.jsonl: {exc}"
            checks.append(CheckResult("ledger_continuity", False, detail))
            return VerificationResult(
                target=target_str, is_valid=False, checks=checks, summary=meta,
                error_reason=detail, failed_artifacts=["ledger_excerpt.jsonl"],
            )

        if not excerpt_entries:
            detail = "ledger_excerpt.jsonl contains zero records"
            checks.append(CheckResult("ledger_continuity", False, detail))
            return VerificationResult(
                target=target_str, is_valid=False, checks=checks, summary=meta,
                error_reason=detail, failed_artifacts=["ledger_excerpt.jsonl"],
            )

        expected_prev = hashlib.sha256(b"AEGIS_SURVEILLANCE_VAULT_GENESIS_V1").hexdigest()
        for step_idx, ent in enumerate(excerpt_entries, start=1):
            rec_idx = int(ent.get("record_index", -1))
            if rec_idx != step_idx:
                detail = f"Dropped or reordered ledger record: expected record_index={step_idx}, got {rec_idx}"
                checks.append(CheckResult("ledger_continuity", False, detail))
                return VerificationResult(
                    target=target_str, is_valid=False, checks=checks, summary=meta,
                    error_reason=detail, failed_artifacts=[f"ledger_excerpt.jsonl:record_index={step_idx}"],
                )
            if str(ent.get("prev_record_hash", "")) != expected_prev:
                detail = f"Broken prev_record_hash in ledger_excerpt.jsonl at record_index={step_idx}"
                checks.append(CheckResult("ledger_continuity", False, detail))
                return VerificationResult(
                    target=target_str, is_valid=False, checks=checks, summary=meta,
                    error_reason=detail, failed_artifacts=[f"ledger_excerpt.jsonl:record_index={step_idx}"],
                )
            e_id = str(ent.get("incident_id", ""))
            e_ts = str(ent.get("created_at_utc", ""))
            e_md = str(ent.get("manifest_digest", ""))
            e_rh = hashlib.sha256(f"{expected_prev}:{e_id}:{e_ts}:{e_md}".encode("utf-8")).hexdigest()
            if e_rh != str(ent.get("record_hash", "")):
                detail = f"Ledger record_hash mismatch in ledger_excerpt.jsonl at record_index={step_idx}"
                checks.append(CheckResult("ledger_continuity", False, detail))
                return VerificationResult(
                    target=target_str, is_valid=False, checks=checks, summary=meta,
                    error_reason=detail, failed_artifacts=[f"ledger_excerpt.jsonl:record_index={step_idx}"],
                )
            expected_prev = e_rh

        last_ent = excerpt_entries[-1]
        if last_ent.get("incident_id") != record_id or last_ent.get("record_hash") != stored_rec_hash:
            detail = "ledger_excerpt.jsonl final entry does not match evidence.json record_id/record_hash (tail record dropped or mismatched)"
            checks.append(CheckResult("ledger_continuity", False, detail))
            return VerificationResult(
                target=target_str, is_valid=False, checks=checks, summary=meta,
                error_reason=detail, failed_artifacts=["ledger_excerpt.jsonl"],
            )

        if "checkpoint.json" in files:
            try:
                cp_doc = json.loads(files["checkpoint.json"].decode("utf-8"))
                cp_size = int(cp_doc.get("ledger_size", 0))
                if cp_size > len(excerpt_entries):
                    detail = f"Ledger truncated: checkpoint attests {cp_size} records, ledger_excerpt.jsonl has only {len(excerpt_entries)}"
                    checks.append(CheckResult("ledger_continuity", False, detail))
                    return VerificationResult(
                        target=target_str, is_valid=False, checks=checks, summary=meta,
                        error_reason=detail, failed_artifacts=["ledger_excerpt.jsonl"],
                    )
                if cp_size >= 1 and excerpt_entries[cp_size - 1].get("record_hash") != cp_doc.get("head_hash"):
                    detail = "ledger_excerpt.jsonl disagrees with checkpoint.json head_hash"
                    checks.append(CheckResult("ledger_continuity", False, detail))
                    return VerificationResult(
                        target=target_str, is_valid=False, checks=checks, summary=meta,
                        error_reason=detail, failed_artifacts=["ledger_excerpt.jsonl"],
                    )
            except Exception as exc:
                detail = f"Malformed checkpoint.json: {exc}"
                checks.append(CheckResult("ledger_continuity", False, detail))
                return VerificationResult(
                    target=target_str, is_valid=False, checks=checks, summary=meta,
                    error_reason=detail, failed_artifacts=["checkpoint.json"],
                )

        checks.append(
            CheckResult(
                "ledger_continuity",
                True,
                f"Contiguous ledger chain verified ({len(excerpt_entries)} record(s) from GENESIS)",
            )
        )

    # ── RFC 3161 Trusted Timestamp Check ─────────────────────────────────────
    if "timestamp.tsr" in files or "timestamp.json" in files or require_timestamp:
        if "timestamp.tsr" not in files:
            detail = "Missing RFC 3161 timestamp token (timestamp.tsr)"
            checks.append(CheckResult("rfc3161_timestamp", False, detail))
            return VerificationResult(
                target=target_str, is_valid=False, checks=checks, summary=meta,
                error_reason=detail, failed_artifacts=["timestamp.tsr"],
            )
        meta.has_rfc3161_timestamp = True
        token_der = files["timestamp.tsr"]
        if not chain_head_sha or not court_chain_sig:
            detail = "RFC 3161 timestamp present but v2 manifest/court_chain_signature missing"
            checks.append(CheckResult("rfc3161_timestamp", False, detail))
            return VerificationResult(
                target=target_str, is_valid=False, checks=checks, summary=meta,
                error_reason=detail, failed_artifacts=["timestamp.tsr"],
            )
        expected_ts_imprint = hashlib.sha256(f"{chain_head_sha}:{court_chain_sig}".encode("utf-8")).digest()

        if "timestamp.json" in files:
            try:
                ts_meta = json.loads(files["timestamp.json"].decode("utf-8"))
            except Exception as exc:
                detail = f"Malformed timestamp.json: {exc}"
                checks.append(CheckResult("rfc3161_timestamp", False, detail))
                return VerificationResult(
                    target=target_str, is_valid=False, checks=checks, summary=meta,
                    error_reason=detail, failed_artifacts=["timestamp.json"],
                )
            if ts_meta.get("token_sha256") and not hmac.compare_digest(
                hashlib.sha256(token_der).hexdigest(), str(ts_meta["token_sha256"])
            ):
                detail = "timestamp.json token_sha256 does not match timestamp.tsr"
                checks.append(CheckResult("rfc3161_timestamp", False, detail))
                return VerificationResult(
                    target=target_str, is_valid=False, checks=checks, summary=meta,
                    error_reason=detail, failed_artifacts=["timestamp.tsr", "timestamp.json"],
                )
            if ts_meta.get("imprint_sha256") and not hmac.compare_digest(
                expected_ts_imprint.hex(), str(ts_meta["imprint_sha256"])
            ):
                detail = "timestamp.json imprint_sha256 mismatch"
                checks.append(CheckResult("rfc3161_timestamp", False, detail))
                return VerificationResult(
                    target=target_str, is_valid=False, checks=checks, summary=meta,
                    error_reason=detail, failed_artifacts=["timestamp.tsr", "timestamp.json"],
                )

        ts_ok, ts_detail, gen_time, sa_der, sig_b, _ = _parse_and_verify_rfc3161_der(
            token_der, expected_ts_imprint, claimed_time=ts
        )
        if not ts_ok:
            checks.append(CheckResult("rfc3161_timestamp", False, ts_detail))
            return VerificationResult(
                target=target_str, is_valid=False, checks=checks, summary=meta,
                error_reason=ts_detail, failed_artifacts=["timestamp.tsr"],
            )

        if "timestamp.json" in files and gen_time is not None:
            meta_gen = _parse_iso_utc(str(ts_meta.get("gen_time_utc", "")))
            if meta_gen is not None and abs((gen_time - meta_gen).total_seconds()) > 1.0:
                detail = f"timestamp.json gen_time_utc ({meta_gen.isoformat()}) disagrees with timestamp.tsr ({gen_time.isoformat()})"
                checks.append(CheckResult("rfc3161_timestamp", False, detail))
                return VerificationResult(
                    target=target_str, is_valid=False, checks=checks, summary=meta,
                    error_reason=detail, failed_artifacts=["timestamp.json"],
                )

        if tsa_cert_paths and gen_time is not None:
            ok_tsa, tsa_msg = _verify_tsa_trust_anchors(
                token_der, expected_ts_imprint, sa_der, sig_b, gen_time, tsa_cert_paths
            )
            if not ok_tsa:
                checks.append(CheckResult("rfc3161_timestamp", False, tsa_msg))
                return VerificationResult(
                    target=target_str, is_valid=False, checks=checks, summary=meta,
                    error_reason=tsa_msg, failed_artifacts=["timestamp.tsr"],
                )
            ts_detail = tsa_msg

        meta.rfc3161_gen_time = gen_time.isoformat() if gen_time else ""
        checks.append(CheckResult("rfc3161_timestamp", True, ts_detail))

    # ── Optional Check 7: Ed25519 Seal & RFC 3161 TSA (if keyring supplied) ──
    if trusted_keys_path:
        # Don't pass tsa_cert_paths to seal verification if timestamp.tsr verified against TSA
        # unless seal.json actually carries its own tst or seal doesn't need tsa_cert_paths.
        seal_tsa_paths = tsa_cert_paths
        if "seal.json" in files:
            try:
                _sdoc = json.loads(files["seal.json"].decode("utf-8"))
                if not ((_sdoc.get("seal") or {}).get("tst")):
                    seal_tsa_paths = None
            except Exception:
                pass
        ok_seal, seal_msg = _verify_optional_ed25519_seal(
            files, record_id, stored_rec_hash, ts, trusted_keys_path, seal_tsa_paths
        )
        checks.append(CheckResult("ed25519_seal", ok_seal, seal_msg))
        meta.seal_status = seal_msg
        if not ok_seal:
            return VerificationResult(
                target=target_str, is_valid=False, checks=checks, summary=meta,
                error_reason=seal_msg, failed_artifacts=["seal.json"],
            )
    elif meta.has_ed25519_seal:
        meta.seal_status = "seal.json present (pass --trusted-keys <trusted_keys.json> to verify Ed25519/TSA)"

    return VerificationResult(target=target_str, is_valid=True, checks=checks, summary=meta)


def _discover_targets(raw_targets: Sequence[str]) -> List[Path]:
    """Expands CLI arguments into individual bundle ZIPs or extracted bundle directories."""
    out: List[Path] = []
    for item in raw_targets:
        p = Path(item)
        if p.is_dir():
            if (p / "evidence.json").exists() or (p / "manifest.json").exists():
                out.append(p)
            else:
                zips = sorted(p.glob("*.zip"))
                out.extend(zips)
        else:
            out.append(p)
    return out


def _resolve_signing_key(args: argparse.Namespace) -> Optional[bytes]:
    if args.key is not None:
        return args.key.encode("utf-8")
    if args.key_file is not None:
        return Path(args.key_file).read_bytes().strip()
    env_val = os.environ.get(args.key_env)
    if env_val:
        return env_val.encode("utf-8")
    # No key supplied: verification picks the key the bundle names, and refuses
    # bundles signed with a deployment key it was not given.
    return None


def _format_human(res: VerificationResult, *, verbose: bool = False, inspect: bool = False) -> str:
    s = res.summary
    badge = "[PASS]" if res.is_valid else "[FAIL]"
    lines = [f"{badge} {res.target}"]
    if res.is_valid:
        lines.append(
            f"       Record ID: {s.record_id} | Modality: {s.modality} | "
            f"Verdict: {s.verdict} | Files Verified: {s.files_verified}"
        )
    else:
        lines.append(f"       Reason: {res.error_reason}")
        if res.failed_artifacts:
            lines.append(f"       Failed Artifacts: {', '.join(res.failed_artifacts)}")
    if res.is_valid and s.authenticity == AUTH_NOT_ESTABLISHED:
        lines.append("       WARNING: AUTHENTICITY NOT ESTABLISHED - " + s.authenticity_detail)

    if verbose:
        for chk in res.checks:
            mark = "OK" if chk.passed else "XX"
            lines.append(f"         [{mark}] {chk.name}: {chk.detail}")

    if inspect and res.is_valid:
        lines.append(f"       Format:              {s.bundle_format}")
        if s.court_bundle_version:
            lines.append(f"       Court Spec Version:  v{s.court_bundle_version}")
        lines.append(f"       Job ID:              {s.job_id or 'N/A'}")
        lines.append(f"       Timestamp (UTC):     {s.created_at_utc}")
        lines.append(f"       Input SHA-256:       {s.input_sha256}")
        if s.calibrated_score is not None:
            lines.append(f"       Calibrated Score:    {s.calibrated_score:.4f}")
        lines.append(f"       Calibration Version: {s.calibration_version or 'N/A'}")
        lines.append(f"       Model Versions:      {json.dumps(s.model_versions)}")
        lines.append(f"       Debate Rounds:       {s.debate_rounds_count}")
        lines.append(f"       Record Hash:         {s.record_hash}")
        if s.artifact_chain_head:
            lines.append(f"       Artifact Chain Head: {s.artifact_chain_head}")
        if s.has_rfc3161_timestamp:
            lines.append(f"       RFC 3161 GenTime:    {s.rfc3161_gen_time}")
        lines.append(f"       Seal Status:         {s.seal_status}")

    return "\n".join(lines)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="aegis_verify",
        description="Verify AEGIS signed forensic evidence bundles offline using Python stdlib only.",
    )
    parser.add_argument(
        "targets",
        nargs="+",
        help="Path(s) to .zip bundle(s), extracted bundle directory, or directory of *.zip bundles.",
    )
    parser.add_argument(
        "--key",
        default=None,
        help="Inline UTF-8 HMAC signing key string (overrides --key-env).",
    )
    parser.add_argument(
        "--key-file",
        default=None,
        help="Path to file containing the HMAC signing key (overrides --key-env).",
    )
    parser.add_argument(
        "--key-env",
        default="AEGIS_VAULT_SIGNING_KEY",
        help="Environment variable with custom HMAC signing key (default: AEGIS_VAULT_SIGNING_KEY).",
    )
    parser.add_argument(
        "--trusted-keys",
        default=None,
        help="Optional path to published trusted_keys.json keyring for Ed25519 seal verification.",
    )
    parser.add_argument(
        "--tsa-cert",
        action="append",
        default=None,
        help="Optional trusted RFC 3161 TSA certificate path (PEM/DER, repeatable).",
    )
    parser.add_argument(
        "--require-authenticity",
        action="store_true",
        help="Fail bundles whose authenticity is not established (public development key, no verified Ed25519 seal).",
    )
    parser.add_argument(
        "--require-court-bundle",
        action="store_true",
        help="Require Court-Admissible Bundle v2 artifacts (manifest.json, report.html, report.pdf, ledger_excerpt.jsonl).",
    )
    parser.add_argument(
        "--require-timestamp",
        action="store_true",
        help="Require a valid RFC 3161 TimeStampToken (timestamp.tsr).",
    )
    parser.add_argument(
        "-v",
        "--verbose",
        action="store_true",
        help="Show per-check verification breakdown for each bundle.",
    )
    parser.add_argument(
        "--inspect",
        action="store_true",
        help="Print extracted forensic metadata (model versions, calibration, hashes) on pass.",
    )
    parser.add_argument(
        "--json",
        action="store_true",
        help="Emit machine-readable JSON verification report.",
    )
    return parser


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    try:
        key_bytes = _resolve_signing_key(args)
    except OSError as exc:
        print(f"[ERROR] Failed to read signing key: {exc}", file=sys.stderr)
        return EXIT_USAGE_ERROR

    targets = _discover_targets(args.targets)
    if not targets:
        print("[ERROR] No .zip bundles or bundle directories found for given target(s).", file=sys.stderr)
        return EXIT_USAGE_ERROR

    results: List[VerificationResult] = []
    for t in targets:
        if not t.exists():
            results.append(
                VerificationResult(
                    target=str(t),
                    is_valid=False,
                    checks=[CheckResult("artifact_presence", False, f"Target not found: '{t}'")],
                    error_reason=f"Target not found: '{t}'",
                )
            )
            continue
        results.append(
            verify_bundle(
                t,
                signing_key=key_bytes,
                trusted_keys_path=args.trusted_keys,
                tsa_cert_paths=args.tsa_cert,
                require_authenticity=args.require_authenticity,
                require_court_bundle=args.require_court_bundle,
                require_timestamp=args.require_timestamp,
            )
        )

    passed_count = sum(1 for r in results if r.is_valid)
    failed_count = len(results) - passed_count

    if args.json:
        payload = {
            "total": len(results),
            "passed": passed_count,
            "failed": failed_count,
            "all_valid": failed_count == 0,
            "results": [r.to_dict() for r in results],
        }
        print(json.dumps(payload, indent=2))
    else:
        for res in results:
            print(_format_human(res, verbose=args.verbose, inspect=args.inspect))
        if len(results) > 1:
            print(f"\nSummary: {passed_count}/{len(results)} passed, {failed_count} failed.")

    return EXIT_VALID if failed_count == 0 else EXIT_INVALID


if __name__ == "__main__":
    sys.exit(main())
