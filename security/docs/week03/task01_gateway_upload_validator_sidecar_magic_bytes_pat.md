# Week 03 · Task 1 — Gateway Upload Validator Sidecar (Magic Bytes & Path Confinement)

> **Task Metadata**
> - **Task:** `Week 03 · Task 1` (`M1 · W3 · T1`)
> - **Owner:** Yassine Yasser
> - **Completed:** `2026-09-13`
> - **Commit(s):** `3317a8e / ci-gateway.yml`
> - **Primary Artifacts:** `security/gateway/validator/app/main.py`, `security/gateway/validator/app/magic_bytes.py`, `security/gateway/validator/app/path_safety.py`, `.github/workflows/ci-gateway.yml`

---

## Summary
Built a FastAPI + Pure-Python upload validation sidecar inspecting raw magic bytes, extension allowlists, and symlink-safe confined paths.

## Problem & Threat Context
Filename checks alone let attackers rename an ELF executable or HTML page to payload.mp4 and pass it straight into video decoders.

## What Was Built
- **Pure-Python Magic-Byte Sniffer:** Reads file headers (ftyp @ offset 4 for MP4/MOV, RIFF+WAVE for WAV, ID3/0xFFE0 for MP3) without C libmagic.
  - *Solves:* Catches disguised malware/executables with zero C-library parser vulnerabilities.
- **Symlink-Safe Path Confinement:** Blocks .., %, null/control bytes, and relative paths using os.path.realpath against /shared_volume.
  - *Solves:* Stops Local File Inclusion (LFI) and URL-encoded directory escapes.

## How It Works
1. Nginx routes /api/video & /api/audio to gateway_validator:8080.
2. Sniff first 4096 bytes against extension-specific header signatures.
3. Verify canonicalized filepaths sit strictly inside /shared_volume.
4. Forward validated payload metadata or file bytes to upstream detector.

## Engineering Rationale
Keeping magic_bytes.py pure Python allowed both gateway_validator AND orchestrator (upload_policy.py in M3W4T1) to share the identical allowlist logic without OpenCV or FastAPI dependency bloat.

## Key Metrics & Outcomes
| Metric | Measurement |
|---|---|
| `79 passed` | Current validator pytest suite |
| `0 deps` | No C libmagic needed |
| `0.006 ms` | Measured magic-byte latency |

## Verification & Evidence

```bash
cd security/gateway/validator && pytest tests/ -v
```

**Observed Outcome:** 79 passed in local verification (expanded from 36 initial unit tests to include images, text & Month 3 gateway pentests).

### Referenced Code & Config Files
- [`security/gateway/validator/app/main.py`](../../../security/gateway/validator/app/main.py)
- [`security/gateway/validator/app/magic_bytes.py`](../../../security/gateway/validator/app/magic_bytes.py)
- [`security/gateway/validator/app/path_safety.py`](../../../security/gateway/validator/app/path_safety.py)
- [`.github/workflows/ci-gateway.yml`](../../../.github/workflows/ci-gateway.yml)
