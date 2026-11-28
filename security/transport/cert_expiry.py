"""
AEGIS certificate expiry monitor - Week 12 Task 3 (failure drills).

An expired certificate makes mTLS fail closed: cameras cannot connect, services
cannot reach each other, and the only symptom is a handshake error in a log.
This module turns that into an early, routed alert.

Status per certificate:
  EXPIRED   not_after has passed (or not_before is in the future) -> P1_CRITICAL alert
  CRITICAL  expires within ``critical_days`` (default 7)            -> P2_HIGH alert
  WARNING   expires within ``warning_days`` (default 30)            -> P3_WARNING alert
  OK        otherwise                                               -> no alert

CLI (exit code 0 = all OK, 1 = at least one WARNING/CRITICAL, 2 = at least one EXPIRED):

    python -m security.transport.cert_expiry security/transport/certs
    python -m security.transport.cert_expiry security/transport/certs --json
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import sys
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Iterable, List, Optional

from cryptography import x509

UTC = dt.timezone.utc

STATUS_OK = "OK"
STATUS_WARNING = "WARNING"
STATUS_CRITICAL = "CRITICAL"
STATUS_EXPIRED = "EXPIRED"

_SEVERITY = {
    STATUS_EXPIRED: "P1_CRITICAL",
    STATUS_CRITICAL: "P2_HIGH",
    STATUS_WARNING: "P3_WARNING",
}


@dataclass
class CertStatus:
    path: str
    subject_cn: str
    serial_hex: str
    not_before: str
    not_after: str
    days_left: float
    status: str


def _cn(cert: x509.Certificate) -> str:
    attrs = cert.subject.get_attributes_for_oid(x509.NameOID.COMMON_NAME)
    return str(attrs[0].value) if attrs else cert.subject.rfc4514_string()


def check_certificate(
    path: Path,
    *,
    now: Optional[dt.datetime] = None,
    warning_days: float = 30.0,
    critical_days: float = 7.0,
) -> CertStatus:
    cert = x509.load_pem_x509_certificate(Path(path).read_bytes())
    now = now or dt.datetime.now(UTC)
    not_before = cert.not_valid_before_utc
    not_after = cert.not_valid_after_utc
    days_left = (not_after - now).total_seconds() / 86400.0
    if now < not_before or days_left <= 0:
        status = STATUS_EXPIRED
    elif days_left <= critical_days:
        status = STATUS_CRITICAL
    elif days_left <= warning_days:
        status = STATUS_WARNING
    else:
        status = STATUS_OK
    return CertStatus(
        path=str(path),
        subject_cn=_cn(cert),
        serial_hex=f"{cert.serial_number:x}",
        not_before=not_before.isoformat(),
        not_after=not_after.isoformat(),
        days_left=round(days_left, 2),
        status=status,
    )


def scan(
    paths: Iterable[Path | str],
    *,
    now: Optional[dt.datetime] = None,
    warning_days: float = 30.0,
    critical_days: float = 7.0,
) -> List[CertStatus]:
    """Checks every ``*.crt`` / ``*.pem`` certificate under the given files or directories.
    Files that are not certificates (keys, CRLs) are skipped."""
    out: List[CertStatus] = []
    for raw in paths:
        p = Path(raw)
        files = sorted(p.rglob("*")) if p.is_dir() else [p]
        for f in files:
            if f.suffix.lower() not in {".crt", ".pem"} or not f.is_file():
                continue
            try:
                out.append(check_certificate(f, now=now, warning_days=warning_days, critical_days=critical_days))
            except ValueError:
                continue  # private key, CRL or other non-certificate PEM
    return out


def route_alerts(statuses: Iterable[CertStatus], router) -> int:
    """Routes one alert per non-OK certificate through an ``AlertRouter``. Returns the count."""
    from security.incident_response.alert_router import AEGISAlert, CameraMetadata, EvidenceBundle

    sent = 0
    for st in statuses:
        if st.status == STATUS_OK:
            continue
        alert = AEGISAlert(
            severity=_SEVERITY[st.status],
            camera_metadata=CameraMetadata(camera_id=st.subject_cn),
            threat_classification="CERTIFICATE_EXPIRY",
            anomaly_score=1.0 if st.status == STATUS_EXPIRED else 0.5,
            evidence_bundle=EvidenceBundle(
                forensic_hash=f"{int(st.serial_hex, 16):064x}"[-64:],
                frame_sequence_range=[0, 0],
                technical_detail=(
                    f"Certificate {st.subject_cn} (serial {st.serial_hex}, {st.path}) is {st.status}: "
                    f"not_after={st.not_after}, days_left={st.days_left}"
                ),
            ),
        )
        router.route_alert(alert)
        sent += 1
    return sent


def main(argv: Optional[List[str]] = None) -> int:
    ap = argparse.ArgumentParser(prog="cert_expiry", description="Report AEGIS certificate expiry status.")
    ap.add_argument("paths", nargs="+", help="Certificate files or directories to scan")
    ap.add_argument("--warning-days", type=float, default=30.0)
    ap.add_argument("--critical-days", type=float, default=7.0)
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args(argv)

    statuses = scan(args.paths, warning_days=args.warning_days, critical_days=args.critical_days)
    if args.json:
        print(json.dumps([asdict(s) for s in statuses], indent=2))
    else:
        for s in statuses:
            print(f"[{s.status:8}] {s.subject_cn:28} {s.days_left:>8.1f} days  {s.path}")
    if any(s.status == STATUS_EXPIRED for s in statuses):
        return 2
    if any(s.status in (STATUS_WARNING, STATUS_CRITICAL) for s in statuses):
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
