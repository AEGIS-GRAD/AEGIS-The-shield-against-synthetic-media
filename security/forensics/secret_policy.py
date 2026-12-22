"""
AEGIS secret policy for evidence signing keys — Month 4 Cyber Task 4 (M3-L18)
==============================================================================

Before this module the evidence vault fell back to a signing key committed to
the repository (``b"aegis_surveillance_node_secret_key_v1"``) whenever
``AEGIS_VAULT_SIGNING_KEY`` was unset, and only *logged* in the prod profile.
Anyone with the source tree could therefore mint evidence that verified.

Rules enforced here (one place, so every service applies the same policy):

* Key sources, in order: an explicit key passed by the caller, a secret-mount
  file named by ``AEGIS_VAULT_SIGNING_KEY_FILE`` (e.g. ``/run/secrets/...``),
  then the ``AEGIS_VAULT_SIGNING_KEY`` environment variable.
* **prod** (``AEGIS_SECURITY_PROFILE=prod``): no key, the published development
  key, a known placeholder, or a key shorter than ``MIN_KEY_BYTES`` raises
  :class:`InsecureSecretError`. Services call this at startup, so a
  misconfigured deployment fails loudly instead of signing forgeable evidence.
* **dev**: with no key configured, a random per-install key is generated once
  under ``<vault_dir>/.keys/vault_hmac.key`` (mode 0600) and reused. The public
  development key is never chosen implicitly any more.
* Every key has a **key ID** (``hk-`` + 16 hex). Ledger entries and bundle
  signatures record it, so a verifier can tell which key signed what and a
  rotated-out key can still verify old records (``AEGIS_VAULT_RETIRED_SIGNING_KEYS_FILE``,
  one key per line).

The key ID is derived with HMAC(key, label), so it identifies a key without
revealing it; it is a routing hint, not a trust anchor (a wrong ID only makes
verification fail).

Generate deployment secrets at install time with::

    python -m security.forensics.secret_policy init --env-file .env
"""

from __future__ import annotations

import argparse
import hashlib
import hmac
import logging
import os
import secrets
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, List, Optional, Sequence

logger = logging.getLogger("aegis.forensics.secret_policy")

# The key that shipped in the repository until Month 4. It is public: it is kept
# only so the policy can recognise and refuse it, and so verifiers can label
# legacy bundles signed with it as "authenticity not established".
PUBLIC_DEV_HMAC_KEY = b"aegis_surveillance_node_secret_key_v1"

MIN_KEY_BYTES = 32
KID_LABEL = b"AEGIS-VAULT-HMAC-KID-V1"

ENV_PROFILE = "AEGIS_SECURITY_PROFILE"
ENV_KEY = "AEGIS_VAULT_SIGNING_KEY"
ENV_KEY_FILE = "AEGIS_VAULT_SIGNING_KEY_FILE"
ENV_RETIRED_KEYS_FILE = "AEGIS_VAULT_RETIRED_SIGNING_KEYS_FILE"

DEV_KEY_RELPATH = Path(".keys") / "vault_hmac.key"

# Values that appear in .env.example, docs or tests and must never sign in prod.
KNOWN_PLACEHOLDERS = frozenset({
    PUBLIC_DEV_HMAC_KEY,
    b"your_secure_token_here",
    b"change-grafana-admin-password",
    b"changeme",
    b"change-me",
    b"secret",
    b"ci_test_key_123",
})

INIT_HINT = (
    "Generate deployment secrets with "
    "`python -m security.forensics.secret_policy init --env-file .env` "
    f"or mount one at the path named by {ENV_KEY_FILE}."
)


class InsecureSecretError(RuntimeError):
    """Raised when a service would start with a default, missing or weak secret in prod."""


def is_prod(profile: Optional[str] = None) -> bool:
    value = profile if profile is not None else os.environ.get(ENV_PROFILE, "dev")
    return (value or "dev").strip().lower() == "prod"


def hmac_key_id(key: bytes) -> str:
    """Stable, non-reversible identifier for an HMAC key."""
    return "hk-" + hmac.new(key, KID_LABEL, hashlib.sha256).hexdigest()[:16]


PUBLIC_DEV_KEY_ID = hmac_key_id(PUBLIC_DEV_HMAC_KEY)


def weak_key_reason(key: Optional[bytes]) -> Optional[str]:
    """Why a key must not sign production evidence, or None if it is acceptable."""
    if not key or not key.strip():
        return "the key is empty"
    if key.strip() in KNOWN_PLACEHOLDERS or key.strip().lower() in KNOWN_PLACEHOLDERS:
        return "the key is a published default/placeholder value"
    if len(key) < MIN_KEY_BYTES:
        return f"the key is {len(key)} bytes; at least {MIN_KEY_BYTES} are required"
    return None


@dataclass
class HmacKeySet:
    """The active signing key plus retired keys that may still verify old records."""

    active: bytes
    source: str
    retired: Dict[str, bytes] = field(default_factory=dict)

    @property
    def active_kid(self) -> str:
        return hmac_key_id(self.active)

    @property
    def uses_public_dev_key(self) -> bool:
        return hmac.compare_digest(self.active, PUBLIC_DEV_HMAC_KEY)

    def key_for(self, kid: Optional[str]) -> Optional[bytes]:
        """Key for a record's key ID; None if that key is not configured."""
        if kid is None or kid == self.active_kid:
            return self.active
        return self.retired.get(kid)


def _read_key_file(path: Path) -> bytes:
    try:
        return path.read_bytes().strip()
    except OSError as exc:
        raise InsecureSecretError(f"Cannot read vault signing key file '{path}': {exc}") from exc


def _load_or_create_dev_key(vault_dir: Path) -> bytes:
    """Per-install dev key: generated once, then reused, never committed."""
    key_path = vault_dir / DEV_KEY_RELPATH
    if key_path.is_file():
        key = key_path.read_bytes().strip()
        if key:
            return key
    key_path.parent.mkdir(parents=True, exist_ok=True)
    key = secrets.token_urlsafe(48).encode("ascii")
    try:
        fd = os.open(str(key_path), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    except FileExistsError:
        # Another process created it between our check and open; use theirs.
        return key_path.read_bytes().strip()
    with os.fdopen(fd, "wb") as fh:
        fh.write(key + b"\n")
    logger.warning(
        "No vault signing key configured: generated a per-install development key at %s "
        "(kid=%s). Bundles signed with it verify only with that key file. %s",
        key_path, hmac_key_id(key), INIT_HINT,
    )
    return key


def _load_retired_keys(prod: bool) -> Dict[str, bytes]:
    path = os.environ.get(ENV_RETIRED_KEYS_FILE, "").strip()
    if not path:
        return {}
    retired: Dict[str, bytes] = {}
    for raw in _read_key_file(Path(path)).splitlines():
        key = raw.strip()
        if not key or key.startswith(b"#"):
            continue
        reason = weak_key_reason(key)
        if reason and prod:
            raise InsecureSecretError(f"Retired vault key in {ENV_RETIRED_KEYS_FILE} rejected: {reason}.")
        retired[hmac_key_id(key)] = key
    return retired


def resolve_vault_hmac_keys(
    explicit: Optional[bytes] = None,
    vault_dir: Optional[Path | str] = None,
    profile: Optional[str] = None,
) -> HmacKeySet:
    """Resolves the vault HMAC key under the profile's policy.

    Raises InsecureSecretError in prod for a missing, default or weak key.
    """
    prod = is_prod(profile)
    key: Optional[bytes] = None
    source = ""
    if explicit:
        key, source = explicit, "explicit"
    elif os.environ.get(ENV_KEY_FILE, "").strip():
        path = Path(os.environ[ENV_KEY_FILE].strip())
        key, source = _read_key_file(path), f"file:{path}"
    elif os.environ.get(ENV_KEY, "").strip():
        key, source = os.environ[ENV_KEY].strip().encode("utf-8"), f"env:{ENV_KEY}"

    if key is None:
        if prod:
            raise InsecureSecretError(
                "Refusing to start in the prod profile: no evidence-vault signing key is configured "
                f"({ENV_KEY_FILE} / {ENV_KEY}). {INIT_HINT}"
            )
        if vault_dir is None:
            raise InsecureSecretError("No vault signing key configured and no vault directory to keep a dev key in.")
        key, source = _load_or_create_dev_key(Path(vault_dir)), "generated-dev"

    reason = weak_key_reason(key)
    if reason:
        if prod:
            raise InsecureSecretError(
                f"Refusing to start in the prod profile: evidence-vault signing key from {source} "
                f"is unacceptable ({reason}). {INIT_HINT}"
            )
        logger.warning("Vault signing key from %s is not production-grade (%s). Allowed only in dev.", source, reason)

    return HmacKeySet(active=key, source=source, retired=_load_retired_keys(prod))


def startup_check(service: str, vault_dir: Optional[Path | str] = None) -> HmacKeySet:
    """Call once at service start; exits the process loudly on an insecure prod config."""
    try:
        keys = resolve_vault_hmac_keys(vault_dir=vault_dir)
    except InsecureSecretError as exc:
        logger.critical("[%s] %s", service, exc)
        raise
    logger.info("[%s] vault signing key active: kid=%s (source=%s)", service, keys.active_kid,
                keys.source.split(":", 1)[0])
    return keys


# ── Install-time secret generation ──────────────────────────────────────────

# (env var, description, bytes of entropy)
_GENERATED_SECRETS: Sequence[tuple] = (
    ("INTERNAL_API_KEY", "orchestrator / detector internal API key", 32),
    (ENV_KEY, "evidence-vault HMAC signing key", 48),
    ("AEGIS_ANALYST_API_KEY", "analyst ground-truth feedback key", 32),
    ("AEGIS_TELEMETRY_INJECT_TOKEN", "SOC demo attack-injection token", 32),
    ("GF_SECURITY_ADMIN_PASSWORD", "Grafana UI administrator password", 24),
)


def _mcp_tokens_json() -> str:
    import json

    tokens = {
        secrets.token_urlsafe(32): {"principal_id": "mcp-admin", "scopes": ["mcp:*"], "is_admin": True},
        secrets.token_urlsafe(32): {
            "principal_id": "mcp-analyst",
            "scopes": [
                "mcp:capabilities:read", "mcp:arbitrate:execute", "mcp:verify:submit",
                "mcp:report:read", "mcp:integrity:verify",
            ],
        },
    }
    return json.dumps(tokens, separators=(",", ":"))


def _parse_env_file(path: Path) -> Dict[str, str]:
    values: Dict[str, str] = {}
    if not path.is_file():
        return values
    for line in path.read_text(encoding="utf-8").splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#") or "=" not in stripped:
            continue
        name, _, value = stripped.partition("=")
        values[name.strip()] = value.strip()
    return values


def init_env_file(env_file: Path, force: bool = False) -> List[str]:
    """Fills missing/placeholder secrets in an .env file with fresh random values.

    Existing strong values are kept unless ``force``. Returns the names written
    (never the values).
    """
    current = _parse_env_file(env_file)
    lines = env_file.read_text(encoding="utf-8").splitlines() if env_file.is_file() else []
    updates: Dict[str, str] = {}
    for name, _desc, nbytes in _GENERATED_SECRETS:
        existing = current.get(name, "")
        if force or weak_key_reason(existing.encode("utf-8")) is not None:
            updates[name] = secrets.token_urlsafe(nbytes)
    if force or not current.get("AEGIS_MCP_TOKENS_JSON", "").strip():
        updates["AEGIS_MCP_TOKENS_JSON"] = "'" + _mcp_tokens_json() + "'"

    written: List[str] = []
    out: List[str] = []
    for line in lines:
        name = line.split("=", 1)[0].strip() if "=" in line and not line.lstrip().startswith("#") else None
        if name in updates:
            out.append(f"{name}={updates.pop(name)}")
            written.append(name)
        else:
            out.append(line)
    for name, value in updates.items():
        out.append(f"{name}={value}")
        written.append(name)
    env_file.parent.mkdir(parents=True, exist_ok=True)
    env_file.write_text("\n".join(out) + "\n", encoding="utf-8")
    try:
        os.chmod(env_file, 0o600)
    except OSError:
        pass
    return written


def _cli(argv: Optional[Sequence[str]] = None) -> int:
    ap = argparse.ArgumentParser(description="AEGIS deployment secret policy")
    sub = ap.add_subparsers(dest="cmd", required=True)
    p_init = sub.add_parser("init", help="Generate missing deployment secrets into an .env file")
    p_init.add_argument("--env-file", default=".env")
    p_init.add_argument("--force", action="store_true", help="Regenerate every secret (rotates them)")
    p_key = sub.add_parser("gen-key", help="Write a fresh vault signing key to a secret file")
    p_key.add_argument("--out", required=True)
    sub.add_parser("check", help="Exit non-zero if the current environment would refuse to start in prod")
    sub.add_parser("kid", help="Print the key ID of the configured vault signing key")
    args = ap.parse_args(argv)

    if args.cmd == "init":
        written = init_env_file(Path(args.env_file), force=args.force)
        print(f"Wrote {len(written)} secret(s) to {args.env_file}: {', '.join(written) or 'none needed'}")
        return 0
    if args.cmd == "gen-key":
        out = Path(args.out)
        out.parent.mkdir(parents=True, exist_ok=True)
        key = secrets.token_urlsafe(48).encode("ascii")
        fd = os.open(str(out), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "wb") as fh:
            fh.write(key + b"\n")
        print(f"Wrote vault signing key to {out} (kid={hmac_key_id(key)})")
        return 0
    if args.cmd == "check":
        try:
            keys = resolve_vault_hmac_keys(profile="prod")
        except InsecureSecretError as exc:
            print(f"FAIL: {exc}", file=sys.stderr)
            return 1
        print(f"OK: vault signing key kid={keys.active_kid}")
        return 0
    if args.cmd == "kid":
        keys = resolve_vault_hmac_keys(vault_dir=os.environ.get("AEGIS_VAULT_DIR"))
        print(keys.active_kid)
        return 0
    return 2


if __name__ == "__main__":
    sys.exit(_cli())
