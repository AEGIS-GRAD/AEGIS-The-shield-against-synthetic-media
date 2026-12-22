"""
AEGIS Container & Secret-Hygiene Audit Utility (Month 4 · Week 16 · Task 5)
===========================================================================

Audits every Compose service, Dockerfile, `.dockerignore` build context,
Gitleaks policy configuration, and tracked repository tree for:
  1. Non-root execution (`user:` in Compose or final `USER != root/0` in Dockerfile)
  2. Read-only root filesystems (`read_only: true` in production Compose)
  3. Dropped Linux capabilities (`cap_drop: [ALL]` and `cap_add` empty)
  4. `no-new-privileges:true` security option and pinned base image tags
  5. Zero baked dev/default secrets in Dockerfiles, Compose defaults, build contexts
     (`.dockerignore` excludes `.env*`, `*.key`, `*.pem`, `.keys/`), or tracked files.

Usage:
  python security/supply_chain/audit_containers.py --strict \
    --markdown-out security/supply_chain/reports/container_audit_table.md \
    --json-out security/supply_chain/reports/container_audit_report.json
"""

from __future__ import annotations

import argparse
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
import json
from pathlib import Path
import re
import subprocess
import sys
from typing import Any, Dict, List, Optional, Sequence, Tuple

import yaml

REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))


class _ComposeLoader(yaml.SafeLoader):
    """YAML loader handling Docker Compose `!reset` tags."""


def _reset_constructor(loader: yaml.SafeLoader, node: yaml.Node) -> Any:
    if isinstance(node, yaml.SequenceNode):
        return loader.construct_sequence(node)
    if isinstance(node, yaml.MappingNode):
        return loader.construct_mapping(node)
    return None


_ComposeLoader.add_constructor("!reset", _reset_constructor)

# Official upstream third-party images whose default USER is known non-root;
# we still verify explicit `user:` in docker-compose.yml as well.
KNOWN_NON_ROOT_IMAGE_PREFIXES: Dict[str, str] = {
    "nginx/nginx-unprivileged:": "101:101 (nginx)",
    "prom/prometheus:": "65534:65534 (nobody)",
    "grafana/grafana:": "472:472 (grafana)",
}

SECRET_ENV_NAMES = {
    "INTERNAL_API_KEY",
    "AEGIS_ANALYST_API_KEY",
    "AEGIS_VAULT_SIGNING_KEY",
    "AEGIS_MCP_TOKENS_JSON",
    "AEGIS_TELEMETRY_INJECT_TOKEN",
    "AEGIS_SOC_TOKEN",
    "GF_SECURITY_ADMIN_PASSWORD",
}

FORBIDDEN_DEFAULT_VALUES = (
    "aegis_surveillance_node_secret_key_v1",
    "aegis-secret-key-change-in-prod",
    "your_secure_token_here",
    "change-grafana-admin-password",
    "dev_default_key",
    "ci_test_key_123",
    "changeme",
    "change-me",
    "password",
)

# Dockerfiles built using repository root `.` instead of their own parent directory.
ROOT_CONTEXT_DOCKERFILES = {
    "security/gateway/ingestion/Dockerfile",
    "engine/docker/Dockerfile.edge_profile",
}

NON_TAG_FLOATERS = ("latest", "slim", "alpine", "bullseye", "bookworm", "noble")


@dataclass
class ServiceAuditRow:
    service: str
    image_or_build: str
    user_effective: str
    non_root: bool
    read_only: bool
    cap_drop_all: bool
    cap_add: List[str]
    no_new_privileges: bool
    pinned_image: bool
    compose_secrets_clean: bool
    compliant: bool
    issues: List[str] = field(default_factory=list)


@dataclass
class DockerfileAuditRow:
    path: str
    base_images: List[str]
    final_user: str
    has_healthcheck: bool
    pinned_base: bool
    build_context: str
    dockerignore_blocks_secrets: bool
    no_hardcoded_secrets: bool
    compliant: bool
    issues: List[str] = field(default_factory=list)


@dataclass
class SecretHygieneResult:
    gitleaks_config_valid: bool
    use_default_rules: bool
    tracked_secret_files: List[str]
    compose_dev_overrides_scoped: bool
    compliant: bool
    issues: List[str] = field(default_factory=list)


@dataclass
class FullAuditReport:
    generated_at_utc: str
    services: List[ServiceAuditRow]
    dockerfiles: List[DockerfileAuditRow]
    secret_hygiene: SecretHygieneResult
    all_compliant: bool

    def to_markdown(self) -> str:
        status = "PASS (100% Compliant)" if self.all_compliant else "FAIL (Violations Found)"
        lines = [
            "# AEGIS Container & Secret Hygiene Audit Table",
            "",
            f"- **Generated At (UTC):** `{self.generated_at_utc}`",
            f"- **Overall Status:** **{status}**",
            f"- **Compose Services Compliant:** `{sum(1 for s in self.services if s.compliant)}/{len(self.services)}`",
            f"- **Dockerfiles Compliant:** `{sum(1 for d in self.dockerfiles if d.compliant)}/{len(self.dockerfiles)}`",
            f"- **Repo Secret Hygiene Compliant:** `{self.secret_hygiene.compliant}`",
            "",
            "## 1. Docker Compose Production Service Compliance (`docker-compose.yml`)",
            "",
            "| Service | Image / Build | Effective User | Non-Root | `read_only` | `cap_drop: ALL` | `cap_add` | `no-new-privileges` | No Default Secrets | Status |",
            "| :--- | :--- | :--- | :---: | :---: | :---: | :--- | :---: | :---: | :---: |",
        ]
        for s in self.services:
            caps = ", ".join(s.cap_add) if s.cap_add else "None"
            lines.append(
                f"| `{s.service}` | `{s.image_or_build}` | `{s.user_effective}` | "
                f"{'PASS' if s.non_root else 'FAIL'} | {'PASS' if s.read_only else 'FAIL'} | "
                f"{'PASS' if s.cap_drop_all else 'FAIL'} | `{caps}` | "
                f"{'PASS' if s.no_new_privileges else 'FAIL'} | "
                f"{'PASS' if s.compose_secrets_clean else 'FAIL'} | "
                f"**{'COMPLIANT' if s.compliant else 'FAIL'}** |"
            )

        lines.extend([
            "",
            "## 2. Dockerfile & Build-Context Secret Isolation Audit",
            "",
            "| Dockerfile | Final `USER` | `HEALTHCHECK` | Pinned `FROM` | Context `.dockerignore` Blocks `.env*/.key/.pem` | Status |",
            "| :--- | :--- | :---: | :---: | :---: | :---: |",
        ])
        for d in self.dockerfiles:
            lines.append(
                f"| `{d.path}` | `{d.final_user}` | {'PASS' if d.has_healthcheck else 'FAIL'} | "
                f"{'PASS' if d.pinned_base else 'FAIL'} | "
                f"{'PASS' if (d.dockerignore_blocks_secrets and d.no_hardcoded_secrets) else 'FAIL'} | "
                f"**{'COMPLIANT' if d.compliant else 'FAIL'}** |"
            )

        lines.extend([
            "",
            "## 3. Repository Secret Hygiene & Gitleaks Config Check",
            "",
            f"- `.gitleaks.toml` valid & extends default rules: `{self.secret_hygiene.gitleaks_config_valid and self.secret_hygiene.use_default_rules}`",
            f"- Tracked `.env` / private key (`.key`, `.pem`, `.p12`, `.pfx`) files in git index: `{len(self.secret_hygiene.tracked_secret_files)}`",
            f"- `docker-compose.dev.yml` writable overrides strictly dev-scoped: `{self.secret_hygiene.compose_dev_overrides_scoped}`",
            "",
        ])
        return "\n".join(lines)


def _env_to_dict(env_spec: Any) -> Dict[str, str]:
    result: Dict[str, str] = {}
    if isinstance(env_spec, dict):
        for k, v in env_spec.items():
            result[str(k)] = "" if v is None else str(v)
    elif isinstance(env_spec, list):
        for item in env_spec:
            s = str(item)
            if "=" in s:
                k, v = s.split("=", 1)
                result[k] = v
            else:
                result[s] = ""
    return result


def _parse_dockerfile_users(df_path: Path) -> List[str]:
    text = df_path.read_text(encoding="utf-8")
    return [
        line.strip().split()[1]
        for line in text.splitlines()
        if re.match(r"^\s*USER\s+\S+", line)
    ]


def _is_pinned_tag(image: str) -> bool:
    if ":" not in image:
        return False
    tag = image.rsplit(":", 1)[-1].lower()
    if tag in NON_TAG_FLOATERS or tag.endswith(":latest"):
        return False
    # Accept specific numeric version tags (e.g., 3.11.18-slim, 1.31.8-alpine, v3.16.0)
    return bool(re.search(r"\d+\.\d+", tag))


def _extract_effective_default(expr: str) -> str:
    """Return any literal/fallback value supplied by a Compose env expression."""
    val = expr.strip()
    if not val:
        return ""
    if re.fullmatch(r"\$\{[A-Za-z0-9_]+(?::\?[^}]*)?\}", val):
        return ""
    m = re.fullmatch(r"\$\{[A-Za-z0-9_]+:-(.*)\}", val)
    if m:
        return m.group(1).strip()
    return val


def _is_parameterized_or_empty(expr: str) -> bool:
    return _extract_effective_default(expr) == ""


def _resolve_build_dockerfile(repo_root: Path, svc_cfg: Dict[str, Any]) -> Optional[Path]:
    build = svc_cfg.get("build")
    if isinstance(build, str):
        cand = repo_root / build / "Dockerfile"
        return cand if cand.is_file() else None
    if isinstance(build, dict):
        ctx = build.get("context", ".")
        df = build.get("dockerfile", "Dockerfile")
        cand = repo_root / ctx / df
        return cand if cand.is_file() else None
    return None


def audit_compose_services(repo_root: Path = REPO_ROOT) -> List[ServiceAuditRow]:
    compose_path = repo_root / "docker-compose.yml"
    compose = yaml.load(compose_path.read_text(encoding="utf-8"), Loader=_ComposeLoader) or {}
    services = compose.get("services") or {}
    rows: List[ServiceAuditRow] = []

    for svc_name, cfg in services.items():
        cfg = cfg or {}
        issues: List[str] = []

        image = cfg.get("image")
        if image:
            image_or_build = str(image)
            pinned_image = _is_pinned_tag(image_or_build)
            if not pinned_image:
                issues.append(f"Unpinned or floating image tag: {image_or_build}")
        else:
            df_path = _resolve_build_dockerfile(repo_root, cfg)
            image_or_build = (
                f"build:{df_path.relative_to(repo_root).as_posix()}" if df_path else "build:unknown"
            )
            pinned_image = df_path is not None

        explicit_user = cfg.get("user")
        if explicit_user is not None:
            user_str = str(explicit_user).strip()
            user_effective = f"compose:{user_str}"
            non_root = user_str.lower() not in {"", "0", "0:0", "root"}
            if not non_root:
                issues.append(f"Compose `user` runs as root: {user_str}")
        else:
            df_path = _resolve_build_dockerfile(repo_root, cfg)
            if df_path is not None:
                users = _parse_dockerfile_users(df_path)
                final_u = users[-1] if users else "MISSING"
                user_effective = f"dockerfile:{final_u}"
                non_root = bool(users) and final_u.lower() not in {"root", "0", "0:0"}
                if not non_root:
                    issues.append(f"Dockerfile USER is root/missing: {final_u}")
            else:
                matched = next(
                    (label for prefix, label in KNOWN_NON_ROOT_IMAGE_PREFIXES.items() if str(image).startswith(prefix)),
                    None,
                )
                if matched:
                    user_effective = f"image:{matched}"
                    non_root = True
                else:
                    user_effective = "UNKNOWN (root default)"
                    non_root = False
                    issues.append("No explicit compose `user:` or local Dockerfile `USER`")

        read_only = cfg.get("read_only") is True
        if not read_only:
            issues.append("Missing `read_only: true`")

        cap_drop = [str(c).upper() for c in (cfg.get("cap_drop") or [])]
        cap_drop_all = "ALL" in cap_drop
        if not cap_drop_all:
            issues.append("Missing `cap_drop: [ALL]`")

        cap_add = [str(c) for c in (cfg.get("cap_add") or [])]
        if cap_add:
            issues.append(f"Service retains added capabilities: {cap_add}")

        sec_opts = [str(o) for o in (cfg.get("security_opt") or [])]
        no_new_privs = "no-new-privileges:true" in sec_opts
        if not no_new_privs:
            issues.append("Missing `security_opt: no-new-privileges:true`")

        env_dict = _env_to_dict(cfg.get("environment"))
        compose_secrets_clean = True
        for k, v in env_dict.items():
            eff_default = _extract_effective_default(v)
            lower_v = eff_default.lower()
            if eff_default and any(bad in lower_v for bad in FORBIDDEN_DEFAULT_VALUES):
                compose_secrets_clean = False
                issues.append(f"Forbidden placeholder/default in env `{k}`")
            elif k in SECRET_ENV_NAMES and eff_default != "":
                compose_secrets_clean = False
                issues.append(f"Hardcoded non-empty default secret on `{k}`: `{eff_default}`")

        compliant = (
            non_root
            and read_only
            and cap_drop_all
            and not cap_add
            and no_new_privs
            and pinned_image
            and compose_secrets_clean
        )
        rows.append(
            ServiceAuditRow(
                service=svc_name,
                image_or_build=image_or_build,
                user_effective=user_effective,
                non_root=non_root,
                read_only=read_only,
                cap_drop_all=cap_drop_all,
                cap_add=cap_add,
                no_new_privileges=no_new_privs,
                pinned_image=pinned_image,
                compose_secrets_clean=compose_secrets_clean,
                compliant=compliant,
                issues=issues,
            )
        )
    return rows


def _dockerignore_blocks_secrets(ignore_path: Path) -> Tuple[bool, List[str]]:
    if not ignore_path.is_file():
        return False, [f"Missing `.dockerignore` at {ignore_path.relative_to(REPO_ROOT).as_posix()}"]
    lines = {line.strip() for line in ignore_path.read_text(encoding="utf-8").splitlines() if line.strip() and not line.strip().startswith("#")}
    has_env = (".env*" in lines) or (".env" in lines and (".env.*" in lines or ".env*" in lines))
    has_key = "*.key" in lines
    has_pem = "*.pem" in lines
    missing: List[str] = []
    if not has_env:
        missing.append("missing `.env` / `.env*` ignore rule")
    if not has_key:
        missing.append("missing `*.key` ignore rule")
    if not has_pem:
        missing.append("missing `*.pem` ignore rule")
    return not missing, missing


def audit_dockerfiles(repo_root: Path = REPO_ROOT) -> List[DockerfileAuditRow]:
    dockerfiles = sorted(
        p
        for p in repo_root.rglob("Dockerfile*")
        if p.is_file()
        and "venv" not in p.parts
        and "node_modules" not in p.parts
        and "Community-Forensics" not in p.parts
    )
    rows: List[DockerfileAuditRow] = []

    for df in dockerfiles:
        rel = df.relative_to(repo_root).as_posix()
        text = df.read_text(encoding="utf-8")
        issues: List[str] = []

        base_images = [
            line.strip().split()[1]
            for line in text.splitlines()
            if re.match(r"^\s*FROM\s+\S+", line, re.IGNORECASE)
        ]
        pinned_base = bool(base_images) and all(_is_pinned_tag(img) for img in base_images)
        if not pinned_base:
            issues.append(f"Unpinned base image in FROM: {base_images}")

        users = _parse_dockerfile_users(df)
        final_user = users[-1] if users else "MISSING"
        non_root = bool(users) and final_user.lower() not in {"root", "0", "0:0"}
        if not non_root:
            issues.append(f"Final USER is root or missing: {final_user}")

        has_healthcheck = bool(re.search(r"^\s*HEALTHCHECK\s+", text, re.MULTILINE))
        if not has_healthcheck:
            issues.append("Missing HEALTHCHECK instruction")

        if rel in ROOT_CONTEXT_DOCKERFILES:
            ctx_dir = repo_root
            ctx_label = "."
        else:
            ctx_dir = df.parent
            ctx_label = df.parent.relative_to(repo_root).as_posix()

        ignore_ok, ignore_missing = _dockerignore_blocks_secrets(ctx_dir / ".dockerignore")
        if not ignore_ok:
            issues.extend(ignore_missing)

        lower_text = text.lower()
        no_hardcoded = True
        for bad in FORBIDDEN_DEFAULT_VALUES:
            if bad in lower_text:
                no_hardcoded = False
                issues.append(f"Hardcoded secret/placeholder `{bad}` found in Dockerfile")
        if re.search(r"^\s*(ADD|COPY)\s+.*\.(env|key|pem)\b", text, re.MULTILINE | re.IGNORECASE):
            no_hardcoded = False
            issues.append("Dockerfile directly COPY/ADDs secret `.env`/`.key`/`.pem` file")

        compliant = non_root and has_healthcheck and pinned_base and ignore_ok and no_hardcoded
        rows.append(
            DockerfileAuditRow(
                path=rel,
                base_images=base_images,
                final_user=final_user,
                has_healthcheck=has_healthcheck,
                pinned_base=pinned_base,
                build_context=ctx_label,
                dockerignore_blocks_secrets=ignore_ok,
                no_hardcoded_secrets=no_hardcoded,
                compliant=compliant,
                issues=issues,
            )
        )
    return rows


def audit_repo_secrets_hygiene(repo_root: Path = REPO_ROOT) -> SecretHygieneResult:
    issues: List[str] = []
    gitleaks_path = repo_root / ".gitleaks.toml"
    gitleaks_valid = False
    use_default = False

    if not gitleaks_path.is_file():
        issues.append("Missing `.gitleaks.toml`")
    else:
        raw_toml = gitleaks_path.read_text(encoding="utf-8")
        try:
            import tomllib  # Python 3.11+

            parsed = tomllib.loads(raw_toml)
            gitleaks_valid = isinstance(parsed, dict)
            use_default = bool((parsed.get("extend") or {}).get("useDefault"))
        except ImportError:
            gitleaks_valid = "[allowlist]" in raw_toml and "[extend]" in raw_toml
            use_default = bool(re.search(r"useDefault\s*=\s*true", raw_toml))
        except Exception as exc:
            issues.append(f"Invalid `.gitleaks.toml`: {exc}")
        if gitleaks_valid and not use_default:
            issues.append("`.gitleaks.toml` does not enable `[extend] useDefault = true`")

    tracked_secrets: List[str] = []
    try:
        ls = subprocess.run(
            ["git", "ls-files"],
            cwd=str(repo_root),
            capture_output=True,
            text=True,
            timeout=20,
            check=True,
        )
        for rel in ls.stdout.splitlines():
            p = rel.strip()
            if not p:
                continue
            name = Path(p).name
            if name.endswith(".example"):
                continue
            if name == ".env" or name.startswith(".env.") or p.endswith((".key", ".pem", ".p12", ".pfx")):
                tracked_secrets.append(p)
    except Exception as exc:
        issues.append(f"`git ls-files` check failed: {exc}")

    if tracked_secrets:
        issues.append(f"Tracked secret/key files in git index: {tracked_secrets}")

    # Verify docker-compose.dev.yml only relaxes read_only on explicit dev-mode containers
    dev_compose_path = repo_root / "docker-compose.dev.yml"
    dev_scoped = True
    if dev_compose_path.is_file():
        dev_data = yaml.load(dev_compose_path.read_text(encoding="utf-8"), Loader=_ComposeLoader) or {}
        for svc_name, cfg in (dev_data.get("services") or {}).items():
            cfg = cfg or {}
            if cfg.get("read_only") is False and svc_name not in {"web", "grafana"}:
                dev_scoped = False
                issues.append(f"Unexpected `read_only: false` in docker-compose.dev.yml for `{svc_name}`")

    compliant = gitleaks_valid and use_default and not tracked_secrets and dev_scoped
    return SecretHygieneResult(
        gitleaks_config_valid=gitleaks_valid,
        use_default_rules=use_default,
        tracked_secret_files=tracked_secrets,
        compose_dev_overrides_scoped=dev_scoped,
        compliant=compliant,
        issues=issues,
    )


def audit_all(repo_root: Path = REPO_ROOT) -> FullAuditReport:
    services = audit_compose_services(repo_root)
    dockerfiles = audit_dockerfiles(repo_root)
    secret_hygiene = audit_repo_secrets_hygiene(repo_root)
    all_compliant = (
        all(s.compliant for s in services)
        and all(d.compliant for d in dockerfiles)
        and secret_hygiene.compliant
    )
    return FullAuditReport(
        generated_at_utc=datetime.now(timezone.utc).isoformat(timespec="seconds"),
        services=services,
        dockerfiles=dockerfiles,
        secret_hygiene=secret_hygiene,
        all_compliant=all_compliant,
    )


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="AEGIS container & secret hygiene auditor")
    parser.add_argument("--markdown-out", type=Path, default=None, help="Write Markdown audit table")
    parser.add_argument("--json-out", type=Path, default=None, help="Write JSON audit report")
    parser.add_argument("--strict", action="store_true", help="Exit non-zero if any violation is found")
    args = parser.parse_args(argv)

    report = audit_all(REPO_ROOT)
    print(
        f"=== AEGIS Container & Secret Hygiene Audit | services="
        f"{sum(1 for s in report.services if s.compliant)}/{len(report.services)} "
        f"| dockerfiles={sum(1 for d in report.dockerfiles if d.compliant)}/{len(report.dockerfiles)} "
        f"| secret_hygiene={report.secret_hygiene.compliant} ==="
    )
    for s in report.services:
        if not s.compliant:
            print(f"  [SERVICE FAIL] {s.service}: {s.issues}")
    for d in report.dockerfiles:
        if not d.compliant:
            print(f"  [DOCKERFILE FAIL] {d.path}: {d.issues}")
    for issue in report.secret_hygiene.issues:
        print(f"  [SECRET HYGIENE FAIL] {issue}")

    if args.markdown_out is not None:
        args.markdown_out.parent.mkdir(parents=True, exist_ok=True)
        args.markdown_out.write_text(report.to_markdown(), encoding="utf-8")
        print(f"Saved Markdown report: {args.markdown_out}")

    if args.json_out is not None:
        args.json_out.parent.mkdir(parents=True, exist_ok=True)
        payload = {
            "generated_at_utc": report.generated_at_utc,
            "all_compliant": report.all_compliant,
            "services": [asdict(s) for s in report.services],
            "dockerfiles": [asdict(d) for d in report.dockerfiles],
            "secret_hygiene": asdict(report.secret_hygiene),
        }
        args.json_out.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
        print(f"Saved JSON report: {args.json_out}")

    if args.strict and not report.all_compliant:
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
