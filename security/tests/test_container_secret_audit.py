"""
Week 16 Task 5 — Secrets Hygiene & Non-Root Container Compliance Tests
======================================================================

Verifies across all Compose services, Dockerfiles, `.dockerignore` build contexts,
`.gitleaks.toml`, and `docker-compose.yml` defaults that:
  1. Every service runs non-root with `read_only: true`, `cap_drop: [ALL]`,
     zero `cap_add` exceptions, and `no-new-privileges:true`.
  2. Every Dockerfile uses a pinned base image, non-root `USER`, and `HEALTHCHECK`,
     and its build context `.dockerignore` excludes `.env*`, `*.key`, and `*.pem`.
  3. Zero dev/default keys or passwords exist in Compose defaults, Dockerfiles,
     or git-tracked files, and `api_gateway` listens unprivileged on `:8080`.
"""

from __future__ import annotations

from pathlib import Path
import sys

REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from security.forensics import secret_policy as sp  # noqa: E402
from security.supply_chain import audit_containers as ac  # noqa: E402


def test_all_compose_services_strictly_non_root_readonly_zero_cap_add():
    services = ac.audit_compose_services(REPO_ROOT)
    assert len(services) >= 18
    failures = [(s.service, s.issues) for s in services if not s.compliant]
    assert not failures, f"Non-compliant Compose services: {failures}"


def test_all_dockerfiles_and_build_contexts_block_secret_leaks():
    dockerfiles = ac.audit_dockerfiles(REPO_ROOT)
    assert len(dockerfiles) >= 13
    failures = [(d.path, d.issues) for d in dockerfiles if not d.compliant]
    assert not failures, f"Non-compliant Dockerfiles or .dockerignore contexts: {failures}"


def test_repo_secret_hygiene_and_gitleaks_config():
    hygiene = ac.audit_repo_secrets_hygiene(REPO_ROOT)
    assert hygiene.compliant, f"Secret hygiene violations: {hygiene.issues}"


def test_api_gateway_runs_unprivileged_without_cap_add():
    services = {s.service: s for s in ac.audit_compose_services(REPO_ROOT)}
    gw = services["api_gateway"]
    assert "nginx-unprivileged" in gw.image_or_build
    assert gw.non_root and gw.cap_drop_all and gw.cap_add == []

    for tpl_name in ("nginx.conf.template", "nginx.mtls.conf.template"):
        tpl = (REPO_ROOT / "security" / "gateway" / tpl_name).read_text(encoding="utf-8")
        assert "listen 8080;" in tpl, f"{tpl_name} must listen on unprivileged port 8080"
        assert 'if ($http_x_internal_token = "")' in tpl


def test_grafana_default_password_placeholder_is_banned():
    assert sp.weak_key_reason(b"change-grafana-admin-password") is not None
    gen_names = {entry[0] for entry in sp._GENERATED_SECRETS}
    assert "GF_SECURITY_ADMIN_PASSWORD" in gen_names
