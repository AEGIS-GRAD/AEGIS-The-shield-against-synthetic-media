# Week 05 · Task 4 — Build Initial Camera Mutual-TLS (mTLS) Transport Server & PKI

> **Task Metadata**
> - **Task:** `Week 05 · Task 4` (`M2 · W1 · T4`)
> - **Owner:** Omar Alaa
> - **Completed:** `2026-09-28`
> - **Commit(s):** `0bc8acd PR #29`
> - **Primary Artifacts:** `security/transport/generate_certs.py`, `security/transport/mtls_server.py`, `security/transport/mtls_client.py`, `security/tests/test_mtls.py`

---

## Summary
Implemented cross-platform Python certificate generation and live mTLS socket servers rejecting unauthenticated cameras.

## Problem & Threat Context
Plaintext TCP sockets let unauthorized clients stream forged footage or eavesdrop on live camera feeds.

## What Was Built
- **Cross-Platform PKI Generator:** Uses Python cryptography in generate_certs.py to create Root CA, server, and camera/service certs on Windows & Linux.
  - *Solves:* Removes OS-specific OpenSSL shell script portability headaches across developer laptops and CI.
- **mTLS Prototype Listener:** Enforces ssl.CERT_REQUIRED and verifies client certs against AEGIS CA.
  - *Solves:* Drops rogue cameras right at TLS handshake.

## How It Works
1. Run generate_certs.py to emit ca.crt, server cert/key, and camera client certs.
2. Configure ssl.create_default_context(CLIENT_AUTH) with verify_mode = CERT_REQUIRED.
3. Verify positive certified client connection and negative uncertified rejection in test_mtls.py.

## Engineering Rationale
Ephemeral certs are generated on demand during CI runs rather than checking private keys into Git (keeping Gitleaks secret scans at 0 findings).

## Key Metrics & Outcomes
| Metric | Measurement |
|---|---|
| `ssl.CERT_REQUIRED` | Strict mutual handshake mode |
| `Win + Linux` | 100% Python PKI generation |

## Verification & Evidence

```bash
python security/transport/generate_certs.py && pytest security/tests/test_mtls.py -v
```

**Observed Outcome:** Generates ephemeral PKI cleanly and verifies unauthorized clients fail TLS handshake.

### Referenced Code & Config Files
- [`security/transport/generate_certs.py`](../../../security/transport/generate_certs.py)
- [`security/transport/mtls_server.py`](../../../security/transport/mtls_server.py)
- [`security/transport/mtls_client.py`](../../../security/transport/mtls_client.py)
- [`security/tests/test_mtls.py`](../../../security/tests/test_mtls.py)
