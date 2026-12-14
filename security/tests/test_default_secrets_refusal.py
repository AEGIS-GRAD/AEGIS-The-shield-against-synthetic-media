"""
Month 4 Cyber Task 4 — no default vault signing keys, no default MCP auth (M3-L18, M3-L19)
========================================================================================

Negative-boot tests: every service that signs evidence or serves MCP tools must
refuse to start in the prod profile with a missing, published-default or weak
secret, and must fail with a non-zero exit and a clear message (never a silent
fallback). Positive controls prove a correctly provisioned deployment still boots,
and the rotation tests prove key IDs let old records verify after a key change.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import zipfile
from pathlib import Path

import pytest

_REPO = Path(__file__).resolve().parents[2]
_MCP_DIR = _REPO / "mcp"
_VERIFIER_DIR = _REPO / "tools" / "evidence_verifier"
for _p in (str(_REPO), str(_VERIFIER_DIR)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from security.forensics import secret_policy as sp  # noqa: E402
from security.forensics.evidence_vault import DEFAULT_SIGNING_KEY, UnifiedEvidenceVault  # noqa: E402
from security.forensics.secret_policy import InsecureSecretError  # noqa: E402

import aegis_verify  # noqa: E402

STRONG_KEY = "t4-strong-vault-signing-key-" + "a" * 24
OTHER_STRONG_KEY = "t4-rotated-vault-signing-key-" + "b" * 24
STRONG_TOKEN = "t4-operator-mcp-token-" + "c" * 24
EX_CONFIG = 78

_SECRET_ENV = (
    "AEGIS_SECURITY_PROFILE", "AEGIS_VAULT_SIGNING_KEY", "AEGIS_VAULT_SIGNING_KEY_FILE",
    "AEGIS_VAULT_RETIRED_SIGNING_KEYS_FILE", "AEGIS_VAULT_KEYRING_DIR",
    "AEGIS_MCP_TOKENS_JSON", "AEGIS_MCP_TOKENS_FILE", "AEGIS_MCP_REQUIRE_AUTH",
    "AEGIS_MCP_DEMO_TOKENS", "AEGIS_MCP_DISABLE_DEMO_TOKENS", "AEGIS_MCP_CLIENT_TOKEN",
)


@pytest.fixture(autouse=True)
def _clean_secret_env(monkeypatch):
    for name in _SECRET_ENV:
        monkeypatch.delenv(name, raising=False)


def _store(vault: UnifiedEvidenceVault, tag: str = "x"):
    return vault.store_verification(
        job_id=f"job-t4-{tag}",
        modality="video",
        input_filename=f"{tag}.mp4",
        input_bytes=f"bytes-{tag}".encode() * 8,
        verdict="SYNTHETIC",
        calibrated_score=0.91,
        detector_outputs=[],
        model_versions={"video-classifier": "df40-effb0"},
    )


def _ledger(vault: UnifiedEvidenceVault):
    return [json.loads(l) for l in vault.ledger_path.read_text(encoding="utf-8").splitlines() if l.strip()]


def _child_env(**extra: str) -> dict:
    env = {k: v for k, v in os.environ.items() if k not in _SECRET_ENV}
    env["PYTHONPATH"] = os.pathsep.join([str(_REPO), str(_REPO / "security")])
    env.update(extra)
    return env


# ─────────────────────────────────────────────────────────────────────────────
# Vault signing key policy
# ─────────────────────────────────────────────────────────────────────────────
def test_prod_vault_refuses_to_start_without_a_key(tmp_path, monkeypatch):
    monkeypatch.setenv("AEGIS_SECURITY_PROFILE", "prod")
    with pytest.raises(InsecureSecretError, match="no evidence-vault signing key"):
        UnifiedEvidenceVault(vault_dir=tmp_path / "v")
    assert not (tmp_path / "v" / ".keys").exists(), "prod must never fall back to a generated key"


@pytest.mark.parametrize("bad_key", [
    DEFAULT_SIGNING_KEY.decode(),     # the key that shipped in the repo
    "your_secure_token_here",         # .env.example placeholder
    "ci_test_key_123",                # CI placeholder
    "short-but-random-91f3",          # < 32 bytes
    "   ",                            # whitespace only
])
def test_prod_vault_refuses_default_placeholder_or_weak_keys(tmp_path, monkeypatch, bad_key):
    monkeypatch.setenv("AEGIS_SECURITY_PROFILE", "prod")
    monkeypatch.setenv("AEGIS_VAULT_SIGNING_KEY", bad_key)
    if not bad_key.strip():
        with pytest.raises(InsecureSecretError):
            UnifiedEvidenceVault(vault_dir=tmp_path / "v")
        return
    with pytest.raises(InsecureSecretError, match="unacceptable"):
        UnifiedEvidenceVault(vault_dir=tmp_path / "v")


def test_prod_refuses_public_key_even_when_passed_explicitly(tmp_path, monkeypatch):
    monkeypatch.setenv("AEGIS_SECURITY_PROFILE", "prod")
    with pytest.raises(InsecureSecretError):
        UnifiedEvidenceVault(vault_dir=tmp_path / "v", signing_key=DEFAULT_SIGNING_KEY)


def test_prod_accepts_secret_mount_and_records_key_id(tmp_path, monkeypatch):
    secret = tmp_path / "run" / "secrets" / "vault_key"
    secret.parent.mkdir(parents=True)
    secret.write_text(STRONG_KEY + "\n", encoding="utf-8")
    monkeypatch.setenv("AEGIS_SECURITY_PROFILE", "prod")
    monkeypatch.setenv("AEGIS_VAULT_SIGNING_KEY_FILE", str(secret))

    vault = UnifiedEvidenceVault(vault_dir=tmp_path / "v")
    kid = sp.hmac_key_id(STRONG_KEY.encode())
    assert vault.signing_key == STRONG_KEY.encode()
    assert vault.hmac_kid == kid and kid.startswith("hk-") and len(kid) == 19
    assert STRONG_KEY not in kid

    rec = _store(vault)
    assert _ledger(vault)[0]["hmac_kid"] == kid
    bundle = vault.export_signed_bundle(rec.verification_id, tmp_path / "b.zip")
    with zipfile.ZipFile(bundle) as zf:
        assert json.loads(zf.read("bundle_signature.sig"))["key_id"] == kid
    assert vault.verify_vault_integrity().is_valid


def test_secret_file_takes_precedence_over_env(tmp_path, monkeypatch):
    secret = tmp_path / "key"
    secret.write_text(STRONG_KEY, encoding="utf-8")
    monkeypatch.setenv("AEGIS_VAULT_SIGNING_KEY_FILE", str(secret))
    monkeypatch.setenv("AEGIS_VAULT_SIGNING_KEY", OTHER_STRONG_KEY)
    assert sp.resolve_vault_hmac_keys(profile="prod").active == STRONG_KEY.encode()


def test_dev_generates_per_install_key_instead_of_public_default(tmp_path):
    v1 = UnifiedEvidenceVault(vault_dir=tmp_path / "v")
    assert v1.signing_key != DEFAULT_SIGNING_KEY
    assert len(v1.signing_key) >= sp.MIN_KEY_BYTES
    key_file = tmp_path / "v" / ".keys" / "vault_hmac.key"
    assert key_file.read_bytes().strip() == v1.signing_key
    if os.name == "posix":
        assert (key_file.stat().st_mode & 0o777) == 0o600
    # Reused, not regenerated: a second process on the same vault signs with the same key.
    v2 = UnifiedEvidenceVault(vault_dir=tmp_path / "v")
    assert v2.hmac_kid == v1.hmac_kid
    _store(v1, "a")
    _store(v2, "b")
    assert v1.verify_vault_integrity().is_valid
    # Two installs never share a key.
    assert UnifiedEvidenceVault(vault_dir=tmp_path / "other").hmac_kid != v1.hmac_kid


# ─────────────────────────────────────────────────────────────────────────────
# Rotation-ready key IDs
# ─────────────────────────────────────────────────────────────────────────────
def test_rotated_key_still_verifies_old_records_via_retired_key_file(tmp_path, monkeypatch):
    monkeypatch.setenv("AEGIS_VAULT_SIGNING_KEY", STRONG_KEY)
    old = UnifiedEvidenceVault(vault_dir=tmp_path / "v")
    _store(old, "before-rotation")

    monkeypatch.setenv("AEGIS_VAULT_SIGNING_KEY", OTHER_STRONG_KEY)
    rotated_without_old_key = UnifiedEvidenceVault(vault_dir=tmp_path / "v")
    _store(rotated_without_old_key, "after-rotation")
    audit = rotated_without_old_key.verify_vault_integrity()
    assert not audit.is_valid
    assert any(sp.hmac_key_id(STRONG_KEY.encode()) in e and "not configured" in e for e in audit.errors)

    retired = tmp_path / "retired_keys"
    retired.write_text(f"# rotated 2026-12-07\n{STRONG_KEY}\n", encoding="utf-8")
    monkeypatch.setenv("AEGIS_VAULT_RETIRED_SIGNING_KEYS_FILE", str(retired))
    rotated = UnifiedEvidenceVault(vault_dir=tmp_path / "v")
    audit = rotated.verify_vault_integrity()
    assert audit.is_valid, audit.errors
    kids = [e["hmac_kid"] for e in _ledger(rotated)]
    assert kids == [sp.hmac_key_id(STRONG_KEY.encode()), sp.hmac_key_id(OTHER_STRONG_KEY.encode())]


def test_prod_rejects_weak_retired_key(tmp_path, monkeypatch):
    retired = tmp_path / "retired"
    retired.write_text(DEFAULT_SIGNING_KEY.decode() + "\n", encoding="utf-8")
    monkeypatch.setenv("AEGIS_VAULT_RETIRED_SIGNING_KEYS_FILE", str(retired))
    monkeypatch.setenv("AEGIS_VAULT_SIGNING_KEY", STRONG_KEY)
    with pytest.raises(InsecureSecretError, match="Retired"):
        sp.resolve_vault_hmac_keys(profile="prod")


def test_legacy_public_key_prefix_warns_but_cannot_be_appended_to(tmp_path, monkeypatch):
    vdir = tmp_path / "v"
    legacy = UnifiedEvidenceVault(vault_dir=vdir, signing_key=DEFAULT_SIGNING_KEY)
    _store(legacy, "legacy")
    # Simulate a pre-Month-4 ledger: no key IDs on its records.
    lines = [json.loads(l) for l in legacy.ledger_path.read_text(encoding="utf-8").splitlines() if l.strip()]
    for e in lines:
        e.pop("hmac_kid", None)
    legacy.ledger_path.write_text("".join(json.dumps(e) + "\n" for e in lines), encoding="utf-8")

    monkeypatch.setenv("AEGIS_VAULT_SIGNING_KEY", STRONG_KEY)
    current = UnifiedEvidenceVault(vault_dir=vdir)
    _store(current, "new")
    audit = current.verify_vault_integrity()
    assert audit.is_valid, audit.errors
    assert any("public development key" in w for w in audit.warnings)

    # An attacker with the public key appends a kid-less record after the switch: rejected.
    attacker = UnifiedEvidenceVault(vault_dir=vdir, signing_key=DEFAULT_SIGNING_KEY)
    _store(attacker, "forged")
    lines = [json.loads(l) for l in attacker.ledger_path.read_text(encoding="utf-8").splitlines() if l.strip()]
    lines[-1].pop("hmac_kid", None)
    attacker.ledger_path.write_text("".join(json.dumps(e) + "\n" for e in lines), encoding="utf-8")
    audit = current.verify_vault_integrity()
    assert not audit.is_valid
    assert any("signature mismatch" in e for e in audit.errors)


# ─────────────────────────────────────────────────────────────────────────────
# Offline verifier: no silent default key
# ─────────────────────────────────────────────────────────────────────────────
@pytest.fixture
def deployment_bundle(tmp_path, monkeypatch):
    monkeypatch.setenv("AEGIS_VAULT_SIGNING_KEY", STRONG_KEY)
    vault = UnifiedEvidenceVault(vault_dir=tmp_path / "v")
    rec = _store(vault)
    monkeypatch.delenv("AEGIS_VAULT_SIGNING_KEY")
    return vault.export_signed_bundle(rec.verification_id, tmp_path / "bundle.zip")


def test_verifier_without_key_refuses_deployment_bundle(deployment_bundle):
    res = aegis_verify.verify_bundle(deployment_bundle)
    assert not res.is_valid
    assert sp.hmac_key_id(STRONG_KEY.encode()) in res.error_reason
    assert "no default key" in res.error_reason


def test_verifier_reports_key_id_mismatch_for_wrong_key(deployment_bundle):
    res = aegis_verify.verify_bundle(deployment_bundle, signing_key=OTHER_STRONG_KEY.encode())
    assert not res.is_valid and "key ID mismatch" in res.error_reason


def test_verifier_with_deployment_key_passes_as_shared_secret(deployment_bundle):
    res = aegis_verify.verify_bundle(deployment_bundle, signing_key=STRONG_KEY.encode())
    assert res.is_valid, res.error_reason
    assert res.summary.authenticity == aegis_verify.AUTH_SHARED_SECRET
    assert res.summary.hmac_key_id == sp.hmac_key_id(STRONG_KEY.encode())


def test_verifier_cli_exit_codes(deployment_bundle):
    cli = [sys.executable, str(_VERIFIER_DIR / "aegis_verify.py"), str(deployment_bundle)]
    env = _child_env()
    assert subprocess.run(cli, env=env, capture_output=True, text=True).returncode == aegis_verify.EXIT_INVALID
    env["AEGIS_VAULT_SIGNING_KEY"] = STRONG_KEY
    proc = subprocess.run(cli, env=env, capture_output=True, text=True)
    assert proc.returncode == aegis_verify.EXIT_VALID, proc.stdout + proc.stderr


def test_embedded_verifier_matches_key_id_logic(deployment_bundle):
    from security.forensics.verify_bundle import verify_bundle as embedded_verify

    ok, msg = embedded_verify(deployment_bundle)
    assert not ok and "no default key" in msg
    ok, msg = embedded_verify(deployment_bundle, signing_key=STRONG_KEY.encode())
    assert ok, msg


def test_key_id_derivation_is_identical_in_all_three_implementations():
    from security.forensics import verify_bundle as embedded

    for key in (STRONG_KEY.encode(), DEFAULT_SIGNING_KEY):
        assert sp.hmac_key_id(key) == aegis_verify.hmac_key_id(key) == embedded.hmac_key_id(key)


def test_legacy_public_key_sample_bundles_still_verify_but_not_as_authentic():
    samples = sorted((_VERIFIER_DIR / "sample_bundles").glob("genuine_*.zip"))
    assert samples
    for z in samples:
        res = aegis_verify.verify_bundle(z)
        assert res.is_valid, (z.name, res.error_reason)
        assert res.summary.authenticity == aegis_verify.AUTH_NOT_ESTABLISHED
        assert not aegis_verify.verify_bundle(z, require_authenticity=True).is_valid


# ─────────────────────────────────────────────────────────────────────────────
# Install-time secret generation
# ─────────────────────────────────────────────────────────────────────────────
def test_init_fills_placeholders_keeps_strong_values_and_passes_prod_check(tmp_path, monkeypatch):
    env_file = tmp_path / ".env"
    keep = "kept-strong-analyst-key-" + "z" * 20
    env_file.write_text(
        "# AEGIS\nINTERNAL_API_KEY=your_secure_token_here\nAEGIS_VAULT_SIGNING_KEY=\n"
        f"AEGIS_ANALYST_API_KEY={keep}\nAEGIS_SECURITY_PROFILE=prod\n",
        encoding="utf-8",
    )
    proc = subprocess.run(
        [sys.executable, "-m", "security.forensics.secret_policy", "init", "--env-file", str(env_file)],
        cwd=_REPO, env=_child_env(), capture_output=True, text=True,
    )
    assert proc.returncode == 0, proc.stderr
    values = dict(l.split("=", 1) for l in env_file.read_text(encoding="utf-8").splitlines()
                  if l and not l.startswith("#"))
    assert values["AEGIS_ANALYST_API_KEY"] == keep
    assert sp.weak_key_reason(values["INTERNAL_API_KEY"].encode()) is None
    assert sp.weak_key_reason(values["AEGIS_VAULT_SIGNING_KEY"].encode()) is None
    tokens = json.loads(values["AEGIS_MCP_TOKENS_JSON"].strip("'"))
    assert tokens and all(len(t) >= 32 for t in tokens)
    # Secrets are written to the file, never echoed.
    for name in ("INTERNAL_API_KEY", "AEGIS_VAULT_SIGNING_KEY"):
        assert values[name] not in proc.stdout + proc.stderr

    check = subprocess.run(
        [sys.executable, "-m", "security.forensics.secret_policy", "check"],
        cwd=_REPO, env=_child_env(AEGIS_VAULT_SIGNING_KEY=values["AEGIS_VAULT_SIGNING_KEY"]),
        capture_output=True, text=True,
    )
    assert check.returncode == 0, check.stderr
    bad = subprocess.run(
        [sys.executable, "-m", "security.forensics.secret_policy", "check"],
        cwd=_REPO, env=_child_env(), capture_output=True, text=True,
    )
    assert bad.returncode == 1 and "FAIL" in bad.stderr


# ─────────────────────────────────────────────────────────────────────────────
# Negative boot: real service entry points
# ─────────────────────────────────────────────────────────────────────────────
@pytest.mark.parametrize("key", [None, DEFAULT_SIGNING_KEY.decode(), "too-short"])
def test_ingestion_gateway_refuses_to_boot_in_prod(tmp_path, key):
    extra = {"AEGIS_SECURITY_PROFILE": "prod", "AEGIS_VAULT_DIR": str(tmp_path / "vault"),
             "AEGIS_DISABLE_TELEMETRY": "1"}
    if key is not None:
        extra["AEGIS_VAULT_SIGNING_KEY"] = key
    proc = subprocess.run(
        [sys.executable, str(_REPO / "security" / "gateway" / "ingestion" / "server.py")],
        env=_child_env(**extra), capture_output=True, text=True, timeout=120,
    )
    assert proc.returncode == EX_CONFIG, proc.stdout[-2000:] + proc.stderr[-2000:]
    assert "startup refused" in proc.stderr


def test_ingestion_gateway_cli_prod_override_is_also_checked(tmp_path):
    """Env says dev (so the import-time vault generated a dev key) but --profile prod: refuse."""
    proc = subprocess.run(
        [sys.executable, str(_REPO / "security" / "gateway" / "ingestion" / "server.py"), "--profile", "prod"],
        env=_child_env(AEGIS_SECURITY_PROFILE="dev", AEGIS_VAULT_DIR=str(tmp_path / "vault"),
                       AEGIS_DISABLE_TELEMETRY="1"),
        capture_output=True, text=True, timeout=120,
    )
    assert proc.returncode == EX_CONFIG, proc.stdout[-2000:] + proc.stderr[-2000:]
    assert "startup refused" in proc.stderr


_ORCH_BOOT = (
    "import sys; sys.path.insert(0, 'orchestrator/app'); import main;"
    "from fastapi.testclient import TestClient;"
    "c = TestClient(main.app); c.__enter__(); print('BOOTED'); c.__exit__(None, None, None)"
)


@pytest.mark.parametrize("key", [None, DEFAULT_SIGNING_KEY.decode()])
def test_orchestrator_refuses_to_boot_in_prod(tmp_path, key):
    extra = {"AEGIS_SECURITY_PROFILE": "prod", "AEGIS_DB_PATH": str(tmp_path / "fr.db"),
             "INTERNAL_API_KEY": "t4-internal-api-key-" + "d" * 24}
    if key is not None:
        extra["AEGIS_VAULT_SIGNING_KEY"] = key
    proc = subprocess.run([sys.executable, "-c", _ORCH_BOOT], cwd=_REPO, env=_child_env(**extra),
                          capture_output=True, text=True, timeout=180)
    assert proc.returncode != 0 and "BOOTED" not in proc.stdout
    assert "startup refused" in proc.stderr


def test_orchestrator_boots_in_prod_with_a_real_key(tmp_path):
    proc = subprocess.run(
        [sys.executable, "-c", _ORCH_BOOT], cwd=_REPO,
        env=_child_env(AEGIS_SECURITY_PROFILE="prod", AEGIS_DB_PATH=str(tmp_path / "fr.db"),
                       INTERNAL_API_KEY="t4-internal-api-key-" + "d" * 24, AEGIS_VAULT_SIGNING_KEY=STRONG_KEY),
        capture_output=True, text=True, timeout=180,
    )
    assert proc.returncode == 0 and "BOOTED" in proc.stdout, proc.stderr[-2000:]


def _mcp_boot(**extra: str) -> subprocess.CompletedProcess:
    # stdin closed: if the startup check passes, the stdio server sees EOF and exits.
    return subprocess.run(
        [sys.executable, str(_MCP_DIR / "server.py")], cwd=_REPO, stdin=subprocess.DEVNULL,
        env=_child_env(AEGIS_SECURITY_PROFILE="prod", **extra), capture_output=True, text=True, timeout=180,
    )


@pytest.mark.parametrize("tokens,vault_key,needle", [
    (None, STRONG_KEY, "no MCP tokens configured"),
    ({"aegis-mcp-admin-token": {"principal_id": "x", "scopes": ["mcp:*"]}}, STRONG_KEY, "published demo token"),
    ({"short-operator-token": {"principal_id": "x", "scopes": ["mcp:*"]}}, STRONG_KEY, "shorter than"),
    ({STRONG_TOKEN: {"principal_id": "x", "scopes": ["mcp:*"]}}, None, "MCP audit vault"),
    ({STRONG_TOKEN: {"principal_id": "x", "scopes": ["mcp:*"]}}, DEFAULT_SIGNING_KEY.decode(), "MCP audit vault"),
])
def test_mcp_server_refuses_to_boot_in_prod(tokens, vault_key, needle):
    extra = {}
    if tokens is not None:
        extra["AEGIS_MCP_TOKENS_JSON"] = json.dumps(tokens)
    if vault_key is not None:
        extra["AEGIS_VAULT_SIGNING_KEY"] = vault_key
    proc = _mcp_boot(**extra)
    assert proc.returncode == EX_CONFIG, proc.stderr[-2000:]
    assert needle in proc.stderr


def test_mcp_server_refuses_prod_auth_disable_override():
    proc = _mcp_boot(AEGIS_MCP_REQUIRE_AUTH="0", AEGIS_VAULT_SIGNING_KEY=STRONG_KEY,
                     AEGIS_MCP_TOKENS_JSON=json.dumps({STRONG_TOKEN: {"principal_id": "x", "scopes": ["mcp:*"]}}))
    assert proc.returncode == EX_CONFIG and "AEGIS_MCP_REQUIRE_AUTH=0" in proc.stderr


def test_mcp_tokens_from_secret_mount_file_pass_startup_check(tmp_path, monkeypatch):
    sys.path.insert(0, str(_MCP_DIR))
    import mcp_security

    tokens_file = tmp_path / "mcp_tokens.json"
    tokens_file.write_text(json.dumps({STRONG_TOKEN: {"principal_id": "ops", "scopes": ["mcp:*"]}}), encoding="utf-8")
    monkeypatch.setenv("AEGIS_SECURITY_PROFILE", "prod")
    monkeypatch.setenv("AEGIS_MCP_TOKENS_FILE", str(tokens_file))
    monkeypatch.setenv("AEGIS_VAULT_SIGNING_KEY", STRONG_KEY)
    report = mcp_security.mcp_startup_check()
    assert report == {"profile": "prod", "configured_tokens": 1, "auth": "required"}
    principal = mcp_security.MCPAuthManager().authenticate_and_authorize("capabilities", auth_token=STRONG_TOKEN)
    assert principal.principal_id == "ops"


# ─────────────────────────────────────────────────────────────────────────────
# MCP auth defaults (dev)
# ─────────────────────────────────────────────────────────────────────────────
@pytest.fixture
def mcp_security_mod():
    sys.path.insert(0, str(_MCP_DIR))
    import mcp_security

    return mcp_security


def test_mcp_requires_auth_by_default_in_dev(mcp_security_mod):
    mgr = mcp_security_mod.MCPAuthManager()
    assert mgr.require_auth is True
    with pytest.raises(mcp_security_mod.MCPSecurityError) as exc:
        mgr.authenticate_and_authorize("capabilities", auth_token=None)
    assert exc.value.error_code == "AUTH_REQUIRED"


def test_mcp_demo_tokens_rejected_unless_explicitly_enabled(mcp_security_mod, monkeypatch):
    mgr = mcp_security_mod.MCPAuthManager()
    with pytest.raises(mcp_security_mod.MCPSecurityError):
        mgr.authenticate_and_authorize("capabilities", auth_token="aegis-mcp-admin-token")
    monkeypatch.setenv("AEGIS_MCP_DEMO_TOKENS", "1")
    assert mgr.authenticate_and_authorize("capabilities", auth_token="aegis-mcp-admin-token").is_admin
    monkeypatch.setenv("AEGIS_SECURITY_PROFILE", "prod")
    with pytest.raises(mcp_security_mod.MCPSecurityError):
        mgr.authenticate_and_authorize("capabilities", auth_token="aegis-mcp-admin-token")


def test_mcp_dev_auth_override_is_explicit_and_audited(mcp_security_mod, monkeypatch, tmp_path):
    monkeypatch.setenv("AEGIS_MCP_REQUIRE_AUTH", "0")
    monkeypatch.setenv("AEGIS_MCP_VAULT_DIR", str(tmp_path / "mcp_vault"))
    assert mcp_security_mod.mcp_startup_check()["auth"] == "DISABLED (dev override)"
    gateway = mcp_security_mod.MCPSecurityGateway()
    res = gateway.execute_guarded("capabilities", {}, None, lambda _p, _f: {"status": "ok"})
    assert res["status"] == "ok"
    audit = gateway.get_vault().get_mcp_audit(res["audit_record_id"])
    assert audit.principal_id == "local-default"
    assert "auth_disabled_override" in audit.security_flags
