# Week 02 · Task 3 — Design Transport Security Plan (mTLS Roadmap) & Web CI Bootstrap

> **Task Metadata**
> - **Task:** `Week 02 · Task 3` (`M1 · W2 · T3`)
> - **Owner:** Yassine Yasser
> - **Completed:** `2026-09-04..07`
> - **Commit(s):** `ea31f61 / d8f92bc / 508c47c`
> - **Primary Artifacts:** `shared/Transport_Security_Plan/TRANSPORT_SECURITY.md`, `LocalDocs/TRANSPORT_SECURITY.md`, `.github/workflows/ci-web.yml`

---

## Summary
Specified the phased PKI and mutual-TLS architecture upfront while adding non-blocking web CI linting.

## Problem & Threat Context
Waiting until Month 3 to design inter-service TLS and certificate identities forces breaking container and URL rewrites late in development.

## What Was Built
- **Transport Security Architecture Spec:** Defined Root CA hierarchy, camera client certs, service SANs, cipher floors, and zero-trust phasing in TRANSPORT_SECURITY.md.
  - *Solves:* Shared naming/SAN/port conventions across all teams long before mTLS certificates were issued.

## How It Works
1. Specify Phase 1 shared API token vs Phase 2 mTLS camera ingress vs Phase 3 full mesh.
2. Document certificate lifetimes, private-key storage rules, and fallback dev mode.
3. Bootstrap .github/workflows/ci-web.yml with paths filter for web UI checks.

## Engineering Rationale
Establishing separate trust boundaries (camera PKI vs internal service mesh PKI) on paper early prevented stolen camera keys from impersonating internal detectors.

## Key Metrics & Outcomes
| Metric | Measurement |
|---|---|
| `3 phases` | Incremental zero-trust plan |
| `13 identities` | Eventually realized in M3W2T1 |

## Verification & Evidence

```bash
cat shared/Transport_Security_Plan/TRANSPORT_SECURITY.md
```

**Observed Outcome:** Roadmap executed verbatim across M2W1T4, M2W4T6, M3W1T6, and M3W2T1 (reaching 75/75 audit checks).

### Referenced Code & Config Files
- [`shared/Transport_Security_Plan/TRANSPORT_SECURITY.md`](../../../shared/Transport_Security_Plan/TRANSPORT_SECURITY.md)
- [`LocalDocs/TRANSPORT_SECURITY.md`](../../../LocalDocs/TRANSPORT_SECURITY.md)
- [`.github/workflows/ci-web.yml`](../../../.github/workflows/ci-web.yml)
