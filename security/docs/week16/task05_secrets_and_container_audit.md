# Week 16 · Task 5 — Zero Leaked Secrets, Dev Keys & Non-Root Container Audit

> **Task Metadata**
> - **Task:** `Week 16 · Task 5` (`Month 4 · Week 4 · Cybersecurity Task 5`)
> - **Owner:** Omar Alaa
> - **Completed:** `2026-12-23`
> - **Branch:** `feat/m4-w4-cyber-t5-secrets-container-audit` (base: `main` @ `b54444e`)
> - **Dependency:** `None`
> - **Primary Artifacts:**
>   - Container & secret hygiene auditor: [`security/supply_chain/audit_containers.py`](../../../security/supply_chain/audit_containers.py)
>   - Generated audit table & JSON: [`security/supply_chain/reports/container_audit_table.md`](../../supply_chain/reports/container_audit_table.md), [`security/supply_chain/reports/container_audit_report.json`](../../supply_chain/reports/container_audit_report.json)
>   - Compliance pytest suite: [`security/tests/test_container_secret_audit.py`](../../tests/test_container_secret_audit.py), [`security/tests/test_supply_chain_hardening.py`](../../tests/test_supply_chain_hardening.py)
>   - Hardened Compose & gateway templates: [`docker-compose.yml`](../../../docker-compose.yml), [`security/gateway/nginx.conf.template`](../../gateway/nginx.conf.template), [`security/gateway/nginx.mtls.conf.template`](../../gateway/nginx.mtls.conf.template)
>   - Secret policy & CI workflow: [`security/forensics/secret_policy.py`](../../forensics/secret_policy.py), [`.env.example`](../../../.env.example), [`.github/workflows/ci-security-supply-chain.yml`](../../../.github/workflows/ci-security-supply-chain.yml)

---

## 1. Objective & Scope

Performs the release-readiness secret and container compliance audit across the full repository:
1. Audits secret hygiene across tracked git files, `.gitleaks.toml`, compose environment expressions, and Gitleaks (`detect` + `dir`) CI gates.
2. Audits **all 13 Dockerfiles** (extending policy coverage to include [`engine/docker/Dockerfile.edge_profile`](../../../engine/docker/Dockerfile.edge_profile)) and **all 12 build-context `.dockerignore` files** so local `.env*`, `*.key`, `*.pem`, or `.keys/` are never baked into container images.
3. Audits **all 21 Docker Compose services** across [`docker-compose.yml`](../../../docker-compose.yml) (plus overlays) for non-root UID execution, `read_only: true` root filesystems, `cap_drop: [ALL]` with zero `cap_add` exceptions, `security_opt: [no-new-privileges:true]`, pinned image tags, and zero hardcoded default passwords/keys.

---

## 2. Vulnerabilities & Hardening Gaps Found & Remediated

| # | Gap Discovered During Audit | Remediation Implemented | Verified Result |
|---:|---|---|---|
| 1 | **Build-context private key & `.env` image leak risk:** Root `.dockerignore` excluded neither `.env.*` / `*.key` / `*.pem` / `.keys/` nor `security/transport/certs/` / `security/vault/` (affecting `ingestion`'s `COPY security /app/security`); `detectors/image/`, `detectors/detector_image/`, and `rtsp_bridge/` had no `.dockerignore`; `detectors/text-detector/` and `web/` omitted `.env` / `*.key` / `*.pem`. | Added `.env*`, `*.key`, `*.pem`, `.keys/`, `security/transport/certs/`, and `security/vault/` exclusions to root `.dockerignore` and created/hardened all per-service `.dockerignore` manifests cleanly. | `13/13` Dockerfiles & contexts block `.env*`, `*.key`, `*.pem` |
| 2 | **`api_gateway` ran PID 1 as `root` with 4 Linux capabilities:** `nginx:1.31.8-alpine` bound `:80` and retained `cap_add: [NET_BIND_SERVICE, CHOWN, SETUID, SETGID]`. | Switched `api_gateway` to `nginx/nginx-unprivileged:1.31.8-alpine` with explicit `user: "101:101"`, mapped `"8081:8080"`, removed `cap_add` completely, and updated `nginx.conf.template` & `nginx.mtls.conf.template` to `listen 8080;` (also adding PT3-C03 empty-token guard to `nginx.mtls.conf.template`). | **`21/21` services run non-root with `cap_drop: [ALL]` and `cap_add: []`** |
| 3 | **Third-party images lacked explicit compose `user:` directives:** `mediamtx`, `prometheus`, and `grafana` relied on implicit upstream image users. | Added explicit non-root `user:` directives (`mediamtx: "65534:65534"`, `prometheus: "65534:65534"`, `grafana: "472:472"`). | `21/21` services have explicit non-root attribution |
| 4 | **Hardcoded Grafana default password in Compose:** `grafana` defaulted to `${GF_SECURITY_ADMIN_PASSWORD:-change-grafana-admin-password}`. | Removed the hardcoded default in `docker-compose.yml` (`${GF_SECURITY_ADMIN_PASSWORD:-}`), added `b"change-grafana-admin-password"` to `secret_policy.KNOWN_PLACEHOLDERS`, added `GF_SECURITY_ADMIN_PASSWORD` to `_GENERATED_SECRETS` in `secret_policy init`, and documented it in `.env.example`. | `0` hardcoded secrets/defaults in Compose |
| 5 | **`engine/docker/Dockerfile.edge_profile` bypassed supply-chain checks:** Used unpinned `FROM python:3.11-slim`, unpinned `pip` packages, `/bin/bash`, and had no `HEALTHCHECK`, while `test_supply_chain_hardening.py` matched only `rglob("Dockerfile")`. | Pinned `FROM python:3.11.18-slim` and all packages matching `engine/requirements.txt`, switched `edgeuser` shell to `/usr/sbin/nologin`, added `HEALTHCHECK`, and expanded `test_supply_chain_hardening.py` to `rglob("Dockerfile*")`. | `13/13` Dockerfiles compliant |
| 6 | **Explicit working-tree `gitleaks dir` scan missing from CI:** `ci-security-supply-chain.yml` ran `gitleaks detect --log-opts="HEAD"` without `gitleaks dir`. | Added `gitleaks dir . --config .gitleaks.toml --redact --report-format json --report-path gitleaks-dir-report.json --exit-code 1` and wired `test_container_secret_audit.py` into `model-integrity-tests`. | `Gitleaks Secret Scan` (`detect` + `dir`) gated in CI |

---

## 3. Container & Dockerfile Compliance Summary

Full service-by-service audit table generated automatically by [`audit_containers.py`](../../../security/supply_chain/audit_containers.py): [`security/supply_chain/reports/container_audit_table.md`](../../supply_chain/reports/container_audit_table.md).

- **Docker Compose Services (`docker-compose.yml`):** **`21/21` COMPLIANT** (every service non-root, `read_only: true`, `cap_drop: [ALL]`, `cap_add: []`, `no-new-privileges:true`, pinned tag/build, zero hardcoded default passwords). *(Dev-only overlay [`docker-compose.dev.yml`](../../../docker-compose.dev.yml) explicitly scopes `read_only: false` strictly to `web` and `grafana` for local hot-reload.)*
- **Dockerfiles (`13/13`):** **`13/13` COMPLIANT** (pinned base tags, non-root `USER`, `HEALTHCHECK`, `.dockerignore` blocking `.env*`/`*.key`/`*.pem`).
- **Git & Gitleaks Hygiene:** `0` tracked `.env` or private key files (`.key`, `.pem`, `.p12`, `.pfx`) in `git ls-files`; `.gitleaks.toml` extends upstream defaults (`useDefault = true`). `Gitleaks Secret Scan` (`v8.30.1`) passed (`0` leaks) on `main` (`b54444e`), and re-runs both `gitleaks detect` and `gitleaks dir` automatically on this PR in GitHub Actions (note: `gitleaks` and `trivy` binaries and Docker daemon are not present locally on Windows, so runtime CLI image/working-tree scans execute in GitHub Actions CI).

---

## 4. Verification Commands

```bash
python security/supply_chain/audit_containers.py --strict --markdown-out security/supply_chain/reports/container_audit_table.md --json-out security/supply_chain/reports/container_audit_report.json
pytest security/tests/test_container_secret_audit.py security/tests/test_supply_chain_hardening.py security/tests/test_default_secrets_refusal.py security/tests/test_required_security_ci_gates.py security/tests/test_month3_pentest.py security/tests/test_full_mtls_mesh.py -v -rs
```
