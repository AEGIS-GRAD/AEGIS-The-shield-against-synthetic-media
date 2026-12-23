#!/usr/bin/env python3
"""
Verify the Court-Admissible demo bundles offline (Python 3.10+ standard library only).

    python verify_demo.py --checksums court_demo_checksums.sha256
    python verify_demo.py --checksums court_demo_checksums.sha256 --confirm "Your Name"

1. Checks every demo file against the separately stored checksum list.
2. Runs aegis_verify.py on each bundle with the strict court flags, in an isolated
   interpreter (-I -S: no repository modules, no installed packages).
3. Requires every genuine bundle to PASS, and every tampered bundle to FAIL while
   naming the artifact that was tampered with.

Exit code 0 = every result was as expected, 1 = something was not.
--confirm writes confirmation_<name>.json, the record of who ran the check and what they saw.
"""

from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import json
import platform
import re
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent


def sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def find(explicit, candidates, what):
    for p in [explicit] if explicit else candidates:
        if p.is_file():
            return p.resolve()
    sys.exit(f"[ERROR] {what} not found; pass its path (see --help).")


def check_checksums(listing: Path) -> list:
    """Every listed file must match, and every bundle present must be listed."""
    problems, listed = [], set()
    for line in listing.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        digest, rel = line.split(None, 1)
        listed.add(rel)
        path = HERE / rel
        if not path.is_file():
            problems.append(f"{rel}: missing")
        elif sha256(path) != digest:
            problems.append(f"{rel}: checksum mismatch")
    for path in (HERE / "bundles").glob("*.zip"):
        if f"bundles/{path.name}" not in listed:
            problems.append(f"bundles/{path.name}: not in the checksum list")
    for rel in ("trust/trusted_keys.json", "trust/tsa.crt", "expected.json"):
        if rel not in listed:
            problems.append(f"{rel}: not in the checksum list")
    return problems


def verify(tool: Path, bundle: Path) -> tuple:
    cmd = [sys.executable, "-I", "-S", str(tool), str(bundle),
           "--trusted-keys", str(HERE / "trust" / "trusted_keys.json"),
           "--tsa-cert", str(HERE / "trust" / "tsa.crt"),
           # An unset variable name, so a deployment key in the shell is never picked up.
           "--key-env", "AEGIS_COURT_DEMO_NO_KEY",
           "--require-authenticity", "--require-court-bundle", "--require-timestamp", "--json"]
    proc = subprocess.run(cmd, capture_output=True, text=True, timeout=120)
    if proc.returncode not in (0, 1):
        raise RuntimeError(proc.stderr.strip() or f"exit code {proc.returncode}")
    return proc.returncode, json.loads(proc.stdout)["results"][0]


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--checksums", type=Path, help="Checksum list, obtained separately from this folder")
    ap.add_argument("--tool", type=Path, help="Path to aegis_verify.py")
    ap.add_argument("--confirm", metavar="NAME", help="Write a confirmation record in this person's name")
    args = ap.parse_args()

    tool = find(args.tool, [HERE / "aegis_verify.py", HERE.parent / "aegis_verify.py"], "aegis_verify.py")
    listing = find(args.checksums, [HERE.parents[2] / "security" / "docs" / "week15" / "court_demo_checksums.sha256"]
                   if len(HERE.parents) > 2 else [], "The checksum list")

    problems = check_checksums(listing)
    print(f"Checksums ({listing.name}): {'OK' if not problems else 'FAILED'}")
    for p in problems:
        print(f"  {p}")

    rows, all_ok = [], not problems
    for item in json.loads((HERE / "expected.json").read_text(encoding="utf-8"))["bundles"]:
        code, res = verify(tool, HERE / "bundles" / item["file"])
        got = "PASS" if code == 0 else "FAIL"
        named = res.get("failed_artifacts") or []
        want = item.get("failed_artifact", "")
        ok = got == item["expect"] and (got == "PASS" or any(a.startswith(want) for a in named))
        all_ok &= ok
        rows.append({"file": item["file"], "expected": item["expect"], "got": got, "as_expected": ok,
                     "failed_artifacts": named, "reason": res.get("error_reason")})
        print(f"[{'ok' if ok else 'UNEXPECTED'}] {item['file']:<46} expected {item['expect']}, got {got}")
        if got == "FAIL":
            print(f"       {', '.join(named)}: {res.get('error_reason')}")

    print(f"\nResult: {'ALL AS EXPECTED' if all_ok else 'NOT AS EXPECTED'} ({len(rows)} bundles)")
    if args.confirm:
        out = HERE / f"confirmation_{re.sub(r'[^A-Za-z0-9]+', '_', args.confirm).strip('_').lower() or 'unnamed'}.json"
        out.write_text(json.dumps({
            "verified_by": args.confirm,
            "verified_at_utc": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"),
            "python": platform.python_version(), "os": platform.platform(),
            "aegis_verify_sha256": sha256(tool), "checksum_list_sha256": sha256(listing),
            "checksum_problems": problems, "all_as_expected": all_ok, "results": rows,
        }, indent=2) + "\n", encoding="utf-8", newline="\n")
        print(f"Confirmation written to {out}")
    return 0 if all_ok else 1


if __name__ == "__main__":
    sys.exit(main())
