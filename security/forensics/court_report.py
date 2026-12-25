"""
AEGIS Court-Admissible Report & Artifact-Chain Generator (Task 5)
================================================================

Zero-dependency helpers (Python stdlib + optional cryptography) used by
``EvidenceVault.export_signed_bundle`` to build:
  1. Sequential SHA-256 Artifact Chain over all court-bundle artifacts.
  2. Standalone HTML5 forensic report (``report.html``) with embedded Grad-CAM
     overlays, flagged-frame timeline, LLM narrative, debate transcript, model/
     calibration versions, and cryptographic hashes.
  3. Valid portable PDF 1.4 summary report (``report.pdf``) requiring zero
     external PDF libraries.
  4. Lightweight stdlib/cryptography RFC 3161 ``TimeStampToken`` builder/parser
     fallback so timestamped court bundles remain testable even when
     ``asn1crypto`` is absent.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import html
import json
import textwrap
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

COURT_BUNDLE_SPEC_VERSION = "2.0"
FLAG_THRESHOLD = 0.65


def artifact_chain_genesis(record_id: str, record_hash: str) -> str:
    """Computes A_0 binding the sequential artifact chain to a specific vault record."""
    seed = f"AEGIS_COURT_BUNDLE_V2|{record_id}|{record_hash}".encode("utf-8")
    return hashlib.sha256(seed).hexdigest()


def compute_artifact_chain(
    record_id: str,
    record_hash: str,
    artifacts: Sequence[Tuple[str, str, str, int]],
) -> Tuple[List[Dict[str, Any]], str]:
    """
    Computes a deterministic sequential SHA-256 chain over all bundle artifacts.

    Args:
        record_id: Canonical vault verification_id or incident_id.
        record_hash: Vault ledger record_hash.
        artifacts: Sequence of ``(path, role, sha256_hex, byte_size)``.

    Returns:
        ``(ordered_artifact_entries, chain_head_sha256)``.
    """
    cur = artifact_chain_genesis(record_id, record_hash)
    entries: List[Dict[str, Any]] = []
    for path, role, sha_hex, size in sorted(artifacts, key=lambda item: item[0]):
        norm_path = path.replace("\\", "/")
        step_input = f"{cur}:{norm_path}:{sha_hex}".encode("utf-8")
        cur = hashlib.sha256(step_input).hexdigest()
        entries.append(
            {
                "path": norm_path,
                "role": role,
                "sha256": sha_hex,
                "byte_size": int(size),
                "chain_hash": cur,
            }
        )
    return entries, cur


def extract_flagged_timeline(
    timeline: Any,
    threshold: float = FLAG_THRESHOLD,
) -> Dict[str, Any]:
    """Normalizes detector timeline payloads with explicit flagged-frame indices.

    Accepts the ``{"frame_scores": [...]}`` form and the bare list of timeline
    points that the video-classifier service returns.
    """
    if isinstance(timeline, list):
        timeline = {"frame_scores": timeline}
    if not isinstance(timeline, dict):
        return {"scores": [], "flagged_frames": [], "threshold": threshold}
    out = dict(timeline)
    if "flagged_frames" not in out:
        scores = out.get("frame_scores") or out.get("scores") or []
        flagged: List[int] = []
        if isinstance(scores, list):
            for idx, item in enumerate(scores):
                if isinstance(item, dict):
                    s = item.get("score", item.get("fake_score", 0.0))
                    f_idx = item.get("orig_frame_index", item.get("frame_index", idx))
                    if isinstance(s, (int, float)) and float(s) >= threshold:
                        flagged.append(int(f_idx))
                elif isinstance(item, (int, float)) and float(item) >= threshold:
                    flagged.append(idx)
        out["flagged_frames"] = flagged
    out.setdefault("threshold", threshold)
    return out


def render_court_report_html(
    record: Any,
    *,
    manifest: Dict[str, Any],
    heatmaps: Sequence[Dict[str, Any]],
    timeline: Optional[Dict[str, Any]],
) -> str:
    """Renders a self-contained HTML5 court-admissible forensic report."""
    esc = html.escape
    record_id = str(getattr(record, "verification_id", None) or getattr(record, "incident_id", ""))
    modality = str(getattr(record, "modality", "live_surveillance"))
    created = str(getattr(record, "created_at_utc", ""))
    verdict = str(getattr(record, "verdict", None) or getattr(record, "threat_type", ""))
    score = getattr(record, "calibrated_score", None)
    score_str = f"{float(score):.4f}" if isinstance(score, (int, float)) else "N/A"
    cal_ver = str(getattr(record, "calibration_version", "N/A"))
    model_vers = dict(getattr(record, "model_versions", {}) or {})
    model_fps = dict(getattr(record, "model_fingerprints", {}) or {})
    transcript = dict(getattr(record, "judge_transcript", {}) or {})
    narrative = str(
        transcript.get("forensic_justification")
        or getattr(record, "reasoning_narrative", "")
        or "No narrative recorded."
    )
    structured_narr = transcript.get("structured_narrative")
    if isinstance(structured_narr, dict) and any(
        structured_narr.get(k) for k in ("findings", "limitations", "dissent", "confidence")
    ):
        sec_blocks: List[str] = []
        for idx_num, (sec_key, sec_title) in enumerate(
            (
                ("findings", "1.1 Findings"),
                ("limitations", "1.2 Limitations"),
                ("dissent", "1.3 Dissent"),
                ("confidence", "1.4 Confidence"),
            ),
            start=1,
        ):
            items = structured_narr.get(sec_key) or []
            if not items:
                continue
            li_html = "\n".join(
                f"<li>{esc(str(it.get('text', '') if isinstance(it, dict) else it))}</li>"
                for it in items
                if (it.get("text") if isinstance(it, dict) else it)
            )
            if li_html:
                sec_blocks.append(f"<h3>{sec_title}</h3><ul>{li_html}</ul>")
        narrative_html = (
            f'<div class="card"><p id="forensic-narrative">{esc(narrative)}</p>'
            + "\n".join(sec_blocks)
            + "</div>"
            if sec_blocks
            else f'<div class="card"><p id="forensic-narrative">{esc(narrative)}</p></div>'
        )
    else:
        narrative_html = f'<div class="card"><p id="forensic-narrative">{esc(narrative)}</p></div>'
    rounds = list(transcript.get("rounds") or [])
    det_outputs = list(getattr(record, "detector_outputs", []) or [])
    norm_tl = extract_flagged_timeline(timeline)
    flagged = norm_tl.get("flagged_frames") or []

    ver_rows = "\n".join(
        f"<tr><td><code>{esc(str(k))}</code></td><td><code>{esc(str(v))}</code></td>"
        f"<td><code>{esc(str(model_fps.get(k, 'N/A')))}</code></td></tr>"
        for k, v in model_vers.items()
    ) or "<tr><td colspan='3'>No model versions recorded (live ingestion path).</td></tr>"

    det_rows = "\n".join(
        f"<tr><td><code>{esc(str(d.get('detector', 'unknown')))}</code></td>"
        f"<td>{esc(str(d.get('status', 'ok')))}</td>"
        f"<td>{esc(str(d.get('raw_score', 'N/A')))}</td>"
        f"<td>{esc(str(d.get('confidence', 'N/A')))}</td>"
        f"<td>{esc(str((d.get('evidence') or {}).get('claim', '') if isinstance(d.get('evidence'), dict) else ''))}</td></tr>"
        for d in det_outputs
    ) or "<tr><td colspan='5'>No file detector outputs recorded.</td></tr>"

    round_blocks = "\n".join(
        f"<div class='card'><h4>Round {esc(str(r.get('round_number', '?')))}: "
        f"{esc(str(r.get('round_name', r.get('speaker', ''))))}</h4>"
        f"<p>{esc(str(r.get('summary', r.get('claim', ''))))}</p></div>"
        for r in rounds
    ) or "<p>No multi-round debate transcript recorded.</p>"

    hm_cards = []
    for hm in heatmaps:
        b64 = str(hm.get("overlay_b64") or "")
        idx = hm.get("orig_frame_index", hm.get("frame_index", 0))
        sha = hm.get("sha256", "")
        img_tag = (
            f"<img src='data:image/png;base64,{esc(b64)}' alt='Grad-CAM frame {esc(str(idx))}' />"
            if b64
            else "<em>Overlay image binary archived in artifacts/heatmaps/</em>"
        )
        hm_cards.append(
            f"<div class='card'><div><strong>Frame {esc(str(idx))}</strong> "
            f"(score={esc(str(hm.get('score', hm.get('fake_score', 'N/A'))))})</div>"
            f"<div><code>sha256:{esc(str(sha))}</code></div>{img_tag}</div>"
        )
    hm_html = "\n".join(hm_cards) if hm_cards else "<p>No Grad-CAM heatmap overlays attached.</p>"

    art_rows = "\n".join(
        f"<tr><td><code>{esc(str(a['path']))}</code></td>"
        f"<td>{esc(str(a['role']))}</td>"
        f"<td>{esc(str(a['byte_size']))}</td>"
        f"<td><code>{esc(str(a['sha256']))}</code></td>"
        f"<td><code>{esc(str(a['chain_hash']))}</code></td></tr>"
        for a in manifest.get("artifacts", [])
    )

    return f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8" />
<title>AEGIS Court-Admissible Forensic Report — {esc(record_id)}</title>
<style>
  body {{ font-family: system-ui, -apple-system, Segoe UI, Roboto, sans-serif; margin: 2rem; color: #111827; line-height: 1.5; }}
  h1, h2 {{ color: #0f172a; border-bottom: 2px solid #e2e8f0; padding-bottom: 0.25rem; }}
  .meta {{ background: #f8fafc; border: 1px solid #cbd5e1; padding: 1rem; border-radius: 6px; }}
  .verdict {{ font-size: 1.25rem; font-weight: 700; color: #b91c1c; }}
  .card {{ border: 1px solid #cbd5e1; padding: 0.75rem; margin: 0.5rem 0; border-radius: 6px; }}
  img {{ max-width: 320px; border: 1px solid #94a3b8; margin-top: 0.5rem; display: block; }}
  table {{ border-collapse: collapse; width: 100%; margin: 0.75rem 0; font-size: 0.9rem; }}
  th, td {{ border: 1px solid #cbd5e1; padding: 0.4rem 0.6rem; text-align: left; vertical-align: top; }}
  th {{ background: #f1f5f9; }}
  code {{ font-family: ui-monospace, SFMono-Regular, Menlo, monospace; font-size: 0.85em; word-break: break-all; }}
</style>
</head>
<body>
<h1>AEGIS Court-Admissible Forensic Report (Spec v{COURT_BUNDLE_SPEC_VERSION})</h1>
<div class="meta">
  <div><strong>Record ID:</strong> <code>{esc(record_id)}</code></div>
  <div><strong>Modality:</strong> <code>{esc(modality)}</code></div>
  <div><strong>Created At (UTC):</strong> <code>{esc(created)}</code></div>
  <div><strong>Verdict:</strong> <span class="verdict">{esc(verdict)}</span> (score={esc(score_str)})</div>
  <div><strong>Calibration Version:</strong> <code>{esc(cal_ver)}</code></div>
  <div><strong>Artifact Chain Head:</strong> <code>{esc(str(manifest.get('chain_head_sha256', '')))}</code></div>
  <div><strong>Vault Record Hash:</strong> <code>{esc(str(getattr(record, 'record_hash', '')))}</code></div>
</div>

<h2>1. Forensic Narrative (Locked Adjudication Justification)</h2>
{narrative_html}

<h2>2. Flagged-Frame Timeline &amp; Grad-CAM Overlays</h2>
<p><strong>Flagged Frames (&ge; {FLAG_THRESHOLD:.2f}):</strong> <code>{esc(json.dumps(flagged))}</code></p>
{hm_html}

<h2>3. Detector Outputs &amp; Model Provenance</h2>
<table>
  <thead><tr><th>Detector</th><th>Version</th><th>Weight SHA-256</th></tr></thead>
  <tbody>{ver_rows}</tbody>
</table>
<table>
  <thead><tr><th>Detector</th><th>Status</th><th>Raw Score</th><th>Confidence</th><th>Claim</th></tr></thead>
  <tbody>{det_rows}</tbody>
</table>

<h2>4. Multi-Agent Debate Transcript</h2>
<div><strong>Transcript Hash:</strong> <code>{esc(str(transcript.get('debate_transcript_hash', 'N/A')))}</code></div>
{round_blocks}

<h2>5. Cryptographic SHA-256 Artifact Chain</h2>
<table>
  <thead><tr><th>Artifact Path</th><th>Role</th><th>Bytes</th><th>SHA-256</th><th>Cumulative Chain Hash</th></tr></thead>
  <tbody>{art_rows}</tbody>
</table>
</body>
</html>
"""


def _pdf_escape(text: str) -> str:
    ascii_safe = text.encode("latin-1", errors="replace").decode("latin-1")
    return ascii_safe.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")


def render_court_report_pdf(
    record: Any,
    *,
    manifest: Dict[str, Any],
    timeline: Optional[Dict[str, Any]],
) -> bytes:
    """
    Pure-Python stdlib PDF 1.4 generator producing a compact, standard-compliant
    court summary exhibit with exact byte-offset xref table.
    """
    record_id = str(getattr(record, "verification_id", None) or getattr(record, "incident_id", ""))
    verdict = str(getattr(record, "verdict", None) or getattr(record, "threat_type", ""))
    score = getattr(record, "calibrated_score", None)
    score_str = f"{float(score):.4f}" if isinstance(score, (int, float)) else "N/A"
    transcript = dict(getattr(record, "judge_transcript", {}) or {})
    narrative = str(
        transcript.get("forensic_justification")
        or getattr(record, "reasoning_narrative", "")
        or "No narrative recorded."
    )
    norm_tl = extract_flagged_timeline(timeline)
    flagged = norm_tl.get("flagged_frames") or []

    lines: List[str] = [
        f"AEGIS COURT-ADMISSIBLE FORENSIC REPORT (SPEC v{COURT_BUNDLE_SPEC_VERSION})",
        "=" * 72,
        f"Record ID:          {record_id}",
        f"Job ID:             {getattr(record, 'job_id', 'N/A')}",
        f"Modality:           {getattr(record, 'modality', 'live_surveillance')}",
        f"Created At (UTC):   {getattr(record, 'created_at_utc', '')}",
        f"Verdict / Score:    {verdict} ({score_str})",
        f"Calibration Ver:    {getattr(record, 'calibration_version', 'N/A')}",
        f"Model Versions:     {json.dumps(getattr(record, 'model_versions', {}) or {})}",
        f"Flagged Frames:     {json.dumps(flagged)}",
        f"Ledger Record Hash: {getattr(record, 'record_hash', '')}",
        f"Artifact ChainHead: {manifest.get('chain_head_sha256', '')}",
        "",
        "Forensic Justification:",
    ]
    lines.extend(textwrap.wrap(narrative, width=82) or [""])
    lines.append("")
    lines.append("Debate Rounds:")
    for rnd in transcript.get("rounds") or []:
        hdr = f"  Round {rnd.get('round_number', '?')} ({rnd.get('round_name', rnd.get('speaker', ''))}):"
        lines.append(hdr)
        for w in textwrap.wrap(str(rnd.get("summary", rnd.get("claim", ""))), width=78):
            lines.append(f"    {w}")
    lines.append("")
    lines.append(f"Artifacts Covered ({len(manifest.get('artifacts', []))}):")
    for art in manifest.get("artifacts", []):
        lines.append(f"  - {art['path']} ({art['sha256'][:16]}...)")

    # Paginate at 52 lines per US-Letter / A4 page
    lines_per_page = 52
    pages = [lines[i : i + lines_per_page] for i in range(0, max(1, len(lines)), lines_per_page)]

    # Build PDF objects cleanly:
    # 1: Catalog, 2: Pages, 3: Font (Helvetica), then pairs of (Page, Content)
    objects: List[bytes] = []
    page_obj_ids: List[int] = []
    next_id = 4
    page_entries: List[Tuple[int, int, bytes]] = []
    for pg in pages:
        content_lines = ["BT", "/F1 9 Tf", "42 755 Td", "13 TL"]
        for idx, line in enumerate(pg):
            op = "Tj" if idx == 0 else "T*"
            if idx == 0:
                content_lines.append(f"({_pdf_escape(line)}) Tj")
            else:
                content_lines.append(f"T* ({_pdf_escape(line)}) Tj")
        content_lines.append("ET")
        stream_bytes = ("\n".join(content_lines)).encode("latin-1", errors="replace")
        page_id = next_id
        content_id = next_id + 1
        next_id += 2
        page_obj_ids.append(page_id)
        page_entries.append((page_id, content_id, stream_bytes))

    kids_str = " ".join(f"{pid} 0 R" for pid in page_obj_ids)
    objects.append(b"1 0 obj\n<< /Type /Catalog /Pages 2 0 R >>\nendobj\n")
    objects.append(f"2 0 obj\n<< /Type /Pages /Kids [{kids_str}] /Count {len(page_obj_ids)} >>\nendobj\n".encode("ascii"))
    objects.append(b"3 0 obj\n<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>\nendobj\n")

    for page_id, content_id, stream_bytes in page_entries:
        objects.append(
            f"{page_id} 0 obj\n<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] "
            f"/Resources << /Font << /F1 3 0 R >> >> /Contents {content_id} 0 R >>\nendobj\n".encode("ascii")
        )
        objects.append(
            f"{content_id} 0 obj\n<< /Length {len(stream_bytes)} >>\nstream\n".encode("ascii")
            + stream_bytes
            + b"\nendstream\nendobj\n"
        )

    out = bytearray(b"%PDF-1.4\n%\xe2\xe3\xcf\xd3\n")
    offsets = [0]
    for obj in objects:
        offsets.append(len(out))
        out.extend(obj)
    xref_pos = len(out)
    out.extend(f"xref\n0 {len(offsets)}\n0000000000 65535 f \n".encode("ascii"))
    for off in offsets[1:]:
        out.extend(f"{off:010d} 00000 n \n".encode("ascii"))
    out.extend(
        f"trailer\n<< /Size {len(offsets)} /Root 1 0 R >>\nstartxref\n{xref_pos}\n%%EOF\n".encode("ascii")
    )
    return bytes(out)


# ─────────────────────────────────────────────────────────────────────────────
# Minimal Pure-Python DER Encoder + RFC 3161 TimeStampToken Authority
# ─────────────────────────────────────────────────────────────────────────────

def _der_len(n: int) -> bytes:
    if n < 0x80:
        return bytes([n])
    raw = n.to_bytes((n.bit_length() + 7) // 8, "big")
    return bytes([0x80 | len(raw)]) + raw


def _der_tlv(tag: int, val: bytes) -> bytes:
    return bytes([tag]) + _der_len(len(val)) + val


def _der_oid(dotted: str) -> bytes:
    parts = [int(x) for x in dotted.split(".")]
    out = bytearray([40 * parts[0] + parts[1]])
    for p in parts[2:]:
        if p == 0:
            out.append(0)
        else:
            chunks = []
            while p:
                chunks.append(p & 0x7F)
                p >>= 7
            chunks.reverse()
            for i, c in enumerate(chunks):
                out.append(c | (0x80 if i < len(chunks) - 1 else 0))
    return _der_tlv(0x06, bytes(out))


def _der_int(n: int) -> bytes:
    if n == 0:
        return _der_tlv(0x02, b"\x00")
    raw = n.to_bytes((n.bit_length() + 7) // 8, "big")
    if raw[0] & 0x80:
        raw = b"\x00" + raw
    return _der_tlv(0x02, raw)


def _der_seq(*items: bytes) -> bytes:
    return _der_tlv(0x30, b"".join(items))


def _der_set(*items: bytes) -> bytes:
    return _der_tlv(0x31, b"".join(items))


class CourtTimestampAuthority:
    """
    Lightweight ECDSA P-256 RFC 3161 TimeStampToken responder using ``cryptography``
    without requiring ``asn1crypto``, compatible with pure-stdlib DER verification
    and standard RFC 3161 SignedData/TSTInfo parsers.
    """

    POLICY_OID = "1.3.6.1.4.1.57264.1.1"
    OID_SIGNED_DATA = "1.2.840.113549.1.7.2"
    OID_TST_INFO = "1.2.840.113549.1.9.16.1.4"
    OID_SHA256 = "2.16.840.1.101.3.4.2.1"
    OID_ECDSA_SHA256 = "1.2.840.10045.4.3.2"
    OID_CONTENT_TYPE = "1.2.840.113549.1.9.3"
    OID_MESSAGE_DIGEST = "1.2.840.113549.1.9.4"

    def __init__(self, key=None, cert=None):
        from cryptography import x509
        from cryptography.hazmat.primitives import hashes
        from cryptography.hazmat.primitives.asymmetric import ec
        from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID
        import secrets

        if key is None or cert is None:
            key = ec.generate_private_key(ec.SECP256R1())
            subject = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "AEGIS Local TSA")])
            now = dt.datetime.now(dt.timezone.utc)
            cert = (
                x509.CertificateBuilder()
                .subject_name(subject)
                .issuer_name(subject)
                .public_key(key.public_key())
                .serial_number(secrets.randbits(63) or 1)
                .not_valid_before(now - dt.timedelta(minutes=5))
                .not_valid_after(now + dt.timedelta(days=3650))
                .add_extension(x509.ExtendedKeyUsage([ExtendedKeyUsageOID.TIME_STAMPING]), critical=True)
                .sign(key, hashes.SHA256())
            )
        self.key = key
        self.cert = cert
        self._serial = 1

    def timestamp(
        self,
        digest: bytes,
        *,
        gen_time: Optional[dt.datetime] = None,
        nonce: Optional[int] = None,
    ) -> bytes:
        from cryptography.hazmat.primitives import hashes, serialization
        from cryptography.hazmat.primitives.asymmetric import ec

        if len(digest) != 32:
            raise ValueError("SHA-256 32-byte digest required")
        t = (gen_time or dt.datetime.now(dt.timezone.utc)).astimezone(dt.timezone.utc)
        gt_bytes = t.strftime("%Y%m%d%H%M%SZ").encode("ascii")

        serial = self._serial
        self._serial += 1

        alg_sha256 = _der_seq(_der_oid(self.OID_SHA256), _der_tlv(0x05, b""))
        msg_imprint = _der_seq(alg_sha256, _der_tlv(0x04, digest))
        tst_fields = [
            _der_int(1),
            _der_oid(self.POLICY_OID),
            msg_imprint,
            _der_int(serial),
            _der_tlv(0x18, gt_bytes),
        ]
        if nonce is not None:
            tst_fields.append(_der_int(int(nonce)))
        tst_der = _der_seq(*tst_fields)
        tst_digest = hashlib.sha256(tst_der).digest()

        attr_ct = _der_seq(_der_oid(self.OID_CONTENT_TYPE), _der_set(_der_oid(self.OID_TST_INFO)))
        attr_md = _der_seq(_der_oid(self.OID_MESSAGE_DIGEST), _der_set(_der_tlv(0x04, tst_digest)))
        # SignedAttrs DER set (tag 0x31 for signing, [0] EXPLICIT 0xA0 inside SignerInfo)
        signed_attrs_body = attr_ct + attr_md
        sig_bytes = self.key.sign(_der_tlv(0x31, signed_attrs_body), ec.ECDSA(hashes.SHA256()))

        issuer_der = self.cert.issuer.public_bytes()
        sid = _der_seq(issuer_der, _der_int(self.cert.serial_number))
        signer_info = _der_seq(
            _der_int(1),
            sid,
            alg_sha256,
            _der_tlv(0xA0, signed_attrs_body),
            _der_seq(_der_oid(self.OID_ECDSA_SHA256)),
            _der_tlv(0x04, sig_bytes),
        )
        cert_der = self.cert.public_bytes(serialization.Encoding.DER)
        encap = _der_seq(_der_oid(self.OID_TST_INFO), _der_tlv(0xA0, _der_tlv(0x04, tst_der)))
        signed_data = _der_seq(
            _der_int(3),
            _der_set(alg_sha256),
            encap,
            _der_tlv(0xA0, cert_der),
            _der_set(signer_info),
        )
        return _der_seq(_der_oid(self.OID_SIGNED_DATA), _der_tlv(0xA0, signed_data))


def extract_rfc3161_gen_time_iso(token_der: bytes) -> Optional[str]:
    """Extracts TSTInfo.genTime as ISO-8601 UTC string using pure-stdlib DER scanning."""
    try:
        idx = 0
        while idx < len(token_der):
            if token_der[idx] == 0x18 and idx + 1 < len(token_der):
                ln = token_der[idx + 1]
                if 15 <= ln <= 24 and idx + 2 + ln <= len(token_der):
                    cand = token_der[idx + 2 : idx + 2 + ln]
                    if cand.endswith(b"Z") and cand[:14].isdigit():
                        s = cand.decode("ascii")[:-1]
                        parsed = (
                            dt.datetime.strptime(s, "%Y%m%d%H%M%S")
                            if "." not in s
                            else dt.datetime.strptime(s.split(".")[0], "%Y%m%d%H%M%S")
                        ).replace(tzinfo=dt.timezone.utc)
                        return parsed.isoformat()
            idx += 1
    except Exception:
        pass
    return None

