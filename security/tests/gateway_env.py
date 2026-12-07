"""Environment for a test-spawned ingestion gateway (Month 4 Cyber Task 4, M3-L18).

The gateway refuses to boot in the prod profile without a strong evidence-vault
signing key. Tests and load scripts that start a real gateway get:

* a random key generated once per process, never a shared constant, so no fixed
  key can become a de facto default again. A key already in the caller's
  environment (``AEGIS_VAULT_SIGNING_KEY`` or ``_FILE``) is kept.
* their own temporary vault directory, unless ``AEGIS_VAULT_DIR`` is set. Records
  signed with a throwaway key must never land in a developer's real vault, where
  they would fail the integrity audit.

The negative-boot tests in test_default_secrets_refusal.py deliberately do NOT use
this helper.
"""
from __future__ import annotations

import atexit
import os
import secrets
import shutil
import tempfile
from typing import Mapping, Optional

_KEY = "AEGIS_VAULT_SIGNING_KEY"
_KEY_FILE = "AEGIS_VAULT_SIGNING_KEY_FILE"
_VAULT_DIR = "AEGIS_VAULT_DIR"

_process_key: Optional[str] = None


def _test_key() -> str:
    global _process_key
    if _process_key is None:
        _process_key = secrets.token_hex(32)
    return _process_key


def _fresh_vault_dir() -> str:
    path = tempfile.mkdtemp(prefix="aegis_test_vault_")
    atexit.register(shutil.rmtree, path, True)
    return path


def gateway_env(overrides: Optional[Mapping[str, str]] = None,
                base: Optional[Mapping[str, str]] = None) -> dict:
    """A copy of ``base`` (default: os.environ) plus ``overrides``, with a vault key and dir filled in."""
    env = dict(os.environ if base is None else base)
    env.update(overrides or {})
    if not env.get(_KEY) and not env.get(_KEY_FILE):
        env[_KEY] = _test_key()
    if not env.get(_VAULT_DIR):
        env[_VAULT_DIR] = _fresh_vault_dir()
    return env
