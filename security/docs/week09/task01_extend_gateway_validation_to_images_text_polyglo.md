# Week 09 · Task 1 — Extend Gateway Validation to Images & Text (Polyglots & Decompression Bombs)

> **Task Metadata**
> - **Task:** `Week 09 · Task 1` (`M3 · W1 · T1`)
> - **Owner:** Omar Alaa
> - **Completed:** `2026-11-16`
> - **Commit(s):** `140db01 PR #91`
> - **Primary Artifacts:** `security/gateway/validator/app/content_safety.py`, `security/gateway/validator/app/main.py`, `security/gateway/validator/tests/test_image_text_validation.py`

---

## Summary
Added Pure-Python JPEG/PNG polyglot detection, zlib decompression-bomb defense, UTF-8/NFKC text scrubbing, and injection scanning.

## Problem & Threat Context
When Image (ViT) and Text (DeBERTa) detectors joined in Month 3, image decompression bombs, PNG+ZIP/ELF polyglots, and invisible Unicode homoglyphs could crash or trick the new endpoints.

## What Was Built
- **content_safety.py Image & Text Screener:** Blocks embedded ZIP/ELF/PDF/shebang polyglots, checks pixel bounds (<=40M pixels) & PNG inflation ratios (<=250:1), strips Cf/Cc invisible chars, NFKC-normalizes text, and flags prompt injections.
  - *Solves:* Neutralizes image parser bombs and stealthy text attacks before images reach Pillow/PyTorch or text reaches DeBERTa/LLMs.

## How It Works
1. Route /api/image and /api/text via Nginx to gateway_validator.
2. Scan raw binary image chunks for trailing polyglot signatures and oversized IHDR dimensions / zlib ratios.
3. Decode strict UTF-8, normalize NFKC, strip format/control characters, and match _INJECTION_RULES.

## Engineering Rationale
Running binary header/chunk math in Pure Python inspects hostile images safely without ever invoking Pillow/libpng on unverified files.

## Key Metrics & Outcomes
| Metric | Measurement |
|---|---|
| `28 tests` | test_image_text_validation.py (part of 79) |
| `0.78 ms` | Image safety inspection overhead |
| `40M px / 250×` | Decompression bomb limits |

## Verification & Evidence

```bash
cd security/gateway/validator && pytest tests/test_image_text_validation.py -v
```

**Observed Outcome:** All 28 image/text validation tests pass within the 79-test validator suite.

### Referenced Code & Config Files
- [`security/gateway/validator/app/content_safety.py`](../../../security/gateway/validator/app/content_safety.py)
- [`security/gateway/validator/app/main.py`](../../../security/gateway/validator/app/main.py)
- [`security/gateway/validator/tests/test_image_text_validation.py`](../../../security/gateway/validator/tests/test_image_text_validation.py)
