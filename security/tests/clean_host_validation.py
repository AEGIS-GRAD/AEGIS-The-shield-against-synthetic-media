#!/usr/bin/env python3
"""
M4 W3 Cyber Task 3: clean-host Docker Compose validation.

Runs the commands of the README's "Getting Started" section literally, on a machine
with Docker and a fresh clone, then checks the result. Standard library only.

    python3 security/tests/clean_host_validation.py --confirm-clean-host

Meant for a throwaway machine (see .github/workflows/clean-host-validation.yml):
it creates .env and certificates and builds every image. It refuses to run if .env exists.
Results go to clean_host_results.json and, as a table, to stdout.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import time
import urllib.error
import urllib.request
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
WEB = "http://localhost:3000"
SAMPLE = "web/public/sample_videos/deepfake_feed.mp4"
CLONE_LINES = ("git clone ", "cd AEGIS")  # the fresh checkout already did these


def readme_blocks(text: str) -> list:
    """The bash blocks of Getting Started, in order, without the clone lines."""
    section = text.replace("\r\n", "\n").split("Getting Started\n", 1)[1]
    blocks = re.findall(r"^ *```bash\n(.*?)^ *```", section, re.S | re.M)
    return ["\n".join(ln.strip() for ln in b.splitlines() if ln.strip() and not ln.strip().startswith(CLONE_LINES))
            for b in blocks]


def shell(commands: str) -> None:
    subprocess.run(["bash", "-euo", "pipefail", "-c", commands], cwd=ROOT, check=True)


def http(path: str, data=None, content_type="application/json", timeout=180, base=WEB):
    req = urllib.request.Request(base + path, data=data, headers={"Content-Type": content_type} if data else {})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as res:
            return res.status, res.read()
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read()


def expect(ok: bool, message: str) -> None:
    if not ok:
        raise RuntimeError(message)


def container_problems(rows: list) -> list:
    """Containers that are not running, or whose health check has not passed."""
    return [f"{r['Name']}: {r.get('State')} {r.get('Health') or ''}".strip() for r in rows
            if r.get("State") != "running" or r.get("Health") not in ("", None, "healthy")]


def wait_healthy(profile: tuple = (), limit_s: int = 420) -> str:
    """All containers must be up and healthy on two checks 15 s apart (catches restart loops)."""
    start, good = time.monotonic(), 0
    while True:
        out = subprocess.run(["docker", "compose", *profile, "ps", "-a", "--format", "json"],
                             cwd=ROOT, capture_output=True, text=True, check=True).stdout.strip()
        rows = json.loads(out) if out.startswith("[") else [json.loads(ln) for ln in out.splitlines()]
        bad = container_problems(rows) if rows else ["no containers"]
        good = 0 if bad else good + 1
        if good == 2:
            return f"{len(rows)} containers up"
        expect(time.monotonic() - start < limit_s, "not healthy: " + "; ".join(bad))
        time.sleep(15)


def analyze_sample() -> str:
    """What the web page does: analyze, save the job, download the signed bundle."""
    boundary = uuid.uuid4().hex
    body = (f'--{boundary}\r\nContent-Disposition: form-data; name="file"; filename="sample.mp4"\r\n'
            "Content-Type: video/mp4\r\n\r\n").encode() + (ROOT / SAMPLE).read_bytes() + f"\r\n--{boundary}--\r\n".encode()
    code, raw = http("/api/analyze", body, f"multipart/form-data; boundary={boundary}")
    expect(code == 200, f"/api/analyze answered {code}: {raw[:300]!r}")
    result = json.loads(raw)
    expect(bool(result.get("evidence_record_id")), f"evidence not sealed: {result.get('evidence_error')}")
    job = f"clean-host-{boundary[:8]}"
    code, raw = http("/api/jobs", json.dumps({**result, "id": job}).encode())
    expect(code == 201, f"/api/jobs answered {code}: {raw[:300]!r}")
    code, raw = http(f"/api/reports/{job}/bundle")
    expect(code == 200, f"bundle download answered {code}: {raw[:300]!r}")
    (ROOT / "bundle.zip").write_bytes(raw)
    failed = {r.get("detector"): r.get("error") for r in result.get("raw_results", []) if r.get("status") != "ok"}
    expect(not failed, f"detectors failed: {failed}")
    return f"verdict {result.get('aggregated_verdict')}, detectors {result.get('detectors_called')}"


def live_camera_verified(window_s: int = 40, limit_s: int = 240) -> str:
    """The genuine demo camera must stream for a whole window without the gateway raising an alarm."""
    start = time.monotonic()
    while True:
        time.sleep(window_s)
        log = subprocess.run(["docker", "compose", "--profile", "live", "logs", "--no-color", "--since", f"{window_s}s",
                              "ingestion", "rtsp_bridge"], cwd=ROOT, capture_output=True, text=True, check=True).stdout
        alarms = [ln.split("|", 1)[-1].strip() for ln in log.splitlines()
                  if re.search(r"INTEGRITY COMPROMISED|^[^|]*\|\s+->|SEVERING|interrupted", ln)]
        batches = log.count("Streamed frame seq=")
        if batches >= 5 and not alarms:
            return f"{window_s} s without an alarm, at least {batches * 30 - 30} frames, after {time.monotonic() - start:.0f} s"
        expect(time.monotonic() - start < limit_s,
               f"genuine camera not accepted: {batches} batches of 30 frames, alarms {alarms[-4:]}, last lines {log.splitlines()[-3:]}")


def inject_attack() -> str:
    body = json.dumps({"attack_type": "hash_chain_break", "camera_id": "camera-001", "frames": 30}).encode()
    code, raw = http("/api/live/inject", body)
    expect(code == 200, f"/api/live/inject answered {code}: {raw[:300]!r}")
    # The endpoint quarantines the camera even if the real mTLS attack was not sent, so require that too.
    expect(b"Live attack payload transmitted via mTLS" in raw, f"the attack did not reach the gateway: {raw[:400]!r}")
    code, raw = http("/api/live/quarantine")
    camera = json.loads(raw).get("cameras", {}).get("camera-001") if code == 200 else None
    expect(bool(camera), f"camera-001 missing from quarantine state ({code}): {raw[:300]!r}")
    return f"attack sent over mTLS; camera-001 state {camera.get('state')}"


def mask_secrets() -> None:
    """Hide generated values in GitHub logs."""
    if os.environ.get("GITHUB_ACTIONS"):
        for line in (ROOT / ".env").read_text(encoding="utf-8").splitlines():
            name, _, value = line.partition("=")
            if re.search(r"KEY|TOKEN|PASSWORD", name) and len(value) >= 16:
                print(f"::add-mask::{value}")


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--confirm-clean-host", action="store_true", required=True)
    ap.parse_args()
    expect(not (ROOT / ".env").exists(), ".env exists: this is not a clean host")
    blocks = readme_blocks((ROOT / "README.md").read_text(encoding="utf-8"))
    expect(len(blocks) == 5, f"expected 5 command blocks in the README, found {len(blocks)}")

    live = ("--profile", "live")
    steps = [
        ("README 1: create secrets", lambda: (shell(blocks[0]), mask_secrets())[0]),
        ("README 2: download weights", lambda: shell(blocks[1])),
        ("Weights present", lambda: expect(all((ROOT / "detectors" / p).is_file() for p in (
            "image/weights/model.safetensors", "text-detector/models/desklib-base/model.safetensors")), "weights missing")),
        ("README 3: build and start prod", lambda: shell(blocks[2])),
        ("Prod containers healthy", wait_healthy),
        ("Sample verification and bundle download", analyze_sample),
        ("README 5: offline bundle verification", lambda: shell(blocks[4])),
        ("README 4: certificates and live profile", lambda: shell(blocks[3])),
        ("Live containers healthy", lambda: wait_healthy(live)),
        ("Genuine live camera accepted", live_camera_verified),
        ("Injected attack", inject_attack),
    ]
    rows = []
    for name, action in steps:
        print(f"\n=== {name}", flush=True)
        start, ok = time.monotonic(), True
        try:
            detail = action() or ""
        except Exception as exc:  # record the failure and go on: later steps may show more problems
            ok, detail = False, f"{type(exc).__name__}: {exc}"[:600]
        rows.append({"step": name, "ok": ok, "seconds": round(time.monotonic() - start, 1), "detail": detail})
        print(f"=== {'OK' if ok else 'FAILED'} {rows[-1]['seconds']} s {detail}", flush=True)

    if not all(r["ok"] for r in rows):
        subprocess.run(["docker", "compose", *live, "ps", "-a"], cwd=ROOT)
        subprocess.run(["docker", "compose", *live, "logs", "--no-color", "--tail", "150"], cwd=ROOT)
    (ROOT / "clean_host_results.json").write_text(json.dumps(rows, indent=2) + "\n", encoding="utf-8")
    table = ["| Step | Result | Seconds | Detail |", "|---|---|---|---|"] + [
        f"| {r['step']} | {'OK' if r['ok'] else 'FAILED'} | {r['seconds']} | "
        f"{r['detail'].replace('|', '/').replace(chr(10), ' ')} |" for r in rows]
    print("\n" + "\n".join(table))
    if os.environ.get("GITHUB_STEP_SUMMARY"):
        with open(os.environ["GITHUB_STEP_SUMMARY"], "a", encoding="utf-8") as fh:
            fh.write("## Clean-host validation\n\n" + "\n".join(table) + "\n")
    return 0 if all(r["ok"] for r in rows) else 1


if __name__ == "__main__":
    sys.exit(main())
