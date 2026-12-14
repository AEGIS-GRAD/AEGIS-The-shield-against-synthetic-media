import hashlib
import hmac
import logging
import os
import shutil
import sys
import tempfile
import time
import uuid
import traceback
from pathlib import Path
from judge_bridge import run_judge
from contextlib import asynccontextmanager

from typing import Optional
from fastapi import FastAPI, File, UploadFile, HTTPException, Depends, Security, Query, Header, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from fastapi.security.api_key import APIKeyHeader
from pydantic import BaseModel, Field
from starlette.status import HTTP_403_FORBIDDEN
try:
    from starlette.status import HTTP_413_CONTENT_TOO_LARGE as HTTP_413_TOO_LARGE
except ImportError:
    from starlette.status import HTTP_413_REQUEST_ENTITY_TOO_LARGE as HTTP_413_TOO_LARGE

# Shared upload policy (security/gateway/upload_policy.py, cyber-owned). The repo root is
# on PYTHONPATH as /repo in the container and via conftest in tests.
for _candidate_root in (Path("/repo"), Path(__file__).resolve().parent.parent.parent):
    if (_candidate_root / "security" / "gateway" / "upload_policy.py").exists():
        if str(_candidate_root) not in sys.path:
            sys.path.append(str(_candidate_root))
        break
from security.gateway.upload_policy import (  # noqa: E402
    SNIFF_BYTES,
    UploadPolicyError,
    check_upload,
    safe_identifier,
)

from media_metadata import get_input_metadata
from rules import decide_detectors_to_call
from planner import plan_detectors, resolve_planner_mode, get_configured_planner_mode
from dispatch import call_all_detectors, get_all_breakers
from rppg_gate import make_not_applicable_result
from aggregate import aggregate_results
from db import init_db, log_decision, log_judge_report
from models import OrchestrationResponse
from reliability_feedback import ReliabilityFeedbackEngine
from telemetry import (
    metrics_app,
    PLANNER_LATENCY,
    PLANNER_FALLBACKS,
    CIRCUIT_BREAKER_STATE,
    CIRCUIT_BREAKER_FAILURES,
    DETECTOR_CALLS_TOTAL,
    DETECTOR_CALL_LATENCY,
    JUDGE_ADJUDICATION_LATENCY,
    ORCHESTRATOR_REQUESTS_TOTAL,
    DETECTOR_OVERRULES_TOTAL,
    DETECTOR_CONFIRMED_WRONG_TOTAL,
    EVIDENCE_SEAL_FAILURES_TOTAL,
    update_circuit_breaker_metrics,
    update_reliability_metrics,
)
from bundle_parser import parse_bundle
from bundle_router import route_bundle
from bundle_fusion import fuse_bundle, BundleFusionResult
from bundle_agreement import compute_agreement, BundleAgreement


# Configure vibrant terminal logging
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] [AEGIS-Orchestrator] %(message)s",
    datefmt="%H:%M:%S",
)
logger = logging.getLogger("aegis.orchestrator")

API_KEY = os.environ.get("INTERNAL_API_KEY", "dev_default_key")
api_key_header = APIKeyHeader(name="X-API-Key", auto_error=False)

MAX_FILE_SIZE = 100 * 1024 * 1024  # 100MB limit

# Security Profile: "dev" (permissive for friction-free local dev) vs "prod" (strict zero-trust)
AEGIS_SECURITY_PROFILE = os.environ.get("AEGIS_SECURITY_PROFILE", "dev").lower()

# Month 3 pen-test PT3-F04: keys published in the repo (.env.example, source) or too
# short to resist guessing. In prod the orchestrator refuses to serve with them.
_PUBLIC_PLACEHOLDER_KEYS = {
    "", "your_secure_token_here", "dev_default_key", "aegis-secret-key-change-in-prod",
    "changeme", "change-me", "secret", "password",
}
_MIN_PROD_KEY_LENGTH = 12


def _key_fingerprint(value: Optional[str]) -> str:
    """Short, non-reversible tag for logs (PT3-F14: never log presented key values)."""
    if not value:
        return "<none>"
    return "sha256:" + hashlib.sha256(value.encode("utf-8")).hexdigest()[:10]


def _keys_match(presented: Optional[str], expected: Optional[str]) -> bool:
    """Constant-time comparison (PT3-F13)."""
    if not presented or not expected:
        return False
    return hmac.compare_digest(presented.encode("utf-8"), expected.encode("utf-8"))


def _prod_key_is_weak(key: Optional[str]) -> bool:
    return (key or "").strip() in _PUBLIC_PLACEHOLDER_KEYS or len(key or "") < _MIN_PROD_KEY_LENGTH


async def get_api_key(api_key_header: str = Security(api_key_header)):
    # Dual-profile authentication:
    # In 'dev' mode (default), allow requests through without credentials to facilitate local development and frontend testing.
    profile = os.environ.get("AEGIS_SECURITY_PROFILE", "dev").lower()
    if profile != "prod":
        valid_keys = {API_KEY, "dev_default_key", "aegis-secret-key-change-in-prod"}
        if api_key_header and api_key_header not in valid_keys and API_KEY != "dev_default_key":
            logger.warning(f"Unauthorized API key attempt in dev mode ({_key_fingerprint(api_key_header)})")
            raise HTTPException(status_code=HTTP_403_FORBIDDEN, detail="Could not validate credentials")
        return api_key_header or "dev_permissive_key"

    # Prod profile: strict authentication required
    expected_key = os.environ.get("INTERNAL_API_KEY", API_KEY)
    if _prod_key_is_weak(expected_key):
        logger.critical(
            "INTERNAL_API_KEY is a published placeholder or shorter than %d characters; "
            "refusing authenticated requests until it is rotated.", _MIN_PROD_KEY_LENGTH,
        )
        raise HTTPException(status_code=503, detail="Service misconfigured: API key must be rotated.")
    if not api_key_header:
        logger.error("Missing X-API-Key header in production security mode.")
        raise HTTPException(status_code=HTTP_403_FORBIDDEN, detail="Authentication required: X-API-Key header missing")
    if not _keys_match(api_key_header, expected_key):
        logger.warning(f"Invalid API key attempt in prod mode ({_key_fingerprint(api_key_header)})")
        raise HTTPException(status_code=HTTP_403_FORBIDDEN, detail="Could not validate credentials")
    return api_key_header


async def get_analyst_key(
    api_key: str = Depends(get_api_key),
    x_analyst_key: Optional[str] = Header(None, alias="X-Analyst-Key"),
):
    """Ground-truth feedback rewrites detector reliability (the closed loop), so in prod it
    needs a second, analyst-only key. The shared service key alone is not enough
    (Month 3 pen-test PT3-D02: that key is also held by the web frontend)."""
    if os.environ.get("AEGIS_SECURITY_PROFILE", "dev").lower() != "prod":
        return api_key
    expected = os.environ.get("AEGIS_ANALYST_API_KEY", "")
    if _prod_key_is_weak(expected):
        raise HTTPException(status_code=HTTP_403_FORBIDDEN, detail="Ground-truth feedback is disabled (no analyst key configured).")
    if not _keys_match(x_analyst_key, expected):
        logger.warning(f"Rejected ground-truth feedback without a valid analyst key ({_key_fingerprint(x_analyst_key)})")
        raise HTTPException(status_code=HTTP_403_FORBIDDEN, detail="Analyst credentials required for ground-truth feedback.")
    return api_key


def _enforce_upload_policy(filename: Optional[str], fileobj, size: int, modality: Optional[str] = None) -> None:
    """SCHEMA.md section 1: extension allowlist + magic bytes (PT3-F05/F07/F15).

    Enforced in prod; in dev the violation is logged so local experiments keep working.
    """
    head = fileobj.read(SNIFF_BYTES)
    fileobj.seek(0)
    try:
        check_upload(filename, head, size, max_bytes=MAX_FILE_SIZE, modality=modality)
    except UploadPolicyError as exc:
        if os.environ.get("AEGIS_SECURITY_PROFILE", "dev").lower() == "prod" or exc.status_code == 413:
            logger.warning(f"Upload rejected by policy: {exc.detail}")
            raise HTTPException(status_code=exc.status_code, detail=exc.detail)
        logger.warning(f"DEV AUDIT: upload would be rejected in prod: {exc.detail}")

@asynccontextmanager
async def lifespan(app: FastAPI):
    logger.info("Starting AEGIS Orchestrator service... Database initializing.")
    _vault_secret_startup_check()
    init_db()
    configured_mode = get_configured_planner_mode()
    # Initialize circuit breaker gauges in Prometheus
    update_circuit_breaker_metrics(get_all_breakers())
    logger.info(f"AEGIS Orchestrator ready on port 8000 (default planning mode: {configured_mode}).")
    yield
    logger.info("Shutting down AEGIS Orchestrator.")

app = FastAPI(title="AEGIS Multi-Modal Orchestrator", lifespan=lifespan)

# Mount Prometheus metrics endpoint
app.mount("/metrics", metrics_app)

# Enable CORS for browser frontend access.
# Month 3 pen-test PT3-F12: "*" + allow_credentials let any web page drive the API from a
# victim's browser. Origins now come from AEGIS_CORS_ORIGINS; auth is a header, not a
# cookie, so credentials are not needed.
_CORS_ORIGINS = [
    o.strip()
    for o in os.environ.get("AEGIS_CORS_ORIGINS", "http://localhost:3000,http://127.0.0.1:3000").split(",")
    if o.strip() and o.strip() != "*"
]
app.add_middleware(
    CORSMiddleware,
    allow_origins=_CORS_ORIGINS,
    allow_credentials=False,
    allow_methods=["GET", "POST", "OPTIONS"],
    allow_headers=["Content-Type", "X-API-Key", "X-Analyst-Key", "X-Planner-Mode"],
)

@app.get("/health")
def health():
    return {
        "status": "ok",
        "service": "aegis-orchestrator",
        "planner_mode": get_configured_planner_mode(),
    }


_evidence_vault_instance = None


def _vault_secret_startup_check() -> None:
    """Month 4 Task 4 (M3-L18): refuse to start in prod with a default/missing/weak
    evidence-vault signing key, instead of silently signing forgeable evidence or
    disabling the vault at first use."""
    if os.environ.get("AEGIS_SECURITY_PROFILE", "dev").lower() != "prod":
        return
    for candidate_root in (Path("/repo"), Path(__file__).resolve().parent.parent.parent):
        if (candidate_root / "security" / "forensics" / "secret_policy.py").exists():
            if str(candidate_root) not in sys.path:
                sys.path.insert(0, str(candidate_root))
            break
    from security.forensics.secret_policy import InsecureSecretError, resolve_vault_hmac_keys

    try:
        keys = resolve_vault_hmac_keys(profile="prod")
    except InsecureSecretError as exc:
        logger.critical(f"Orchestrator startup refused: {exc}")
        raise RuntimeError(f"AEGIS orchestrator startup refused: {exc}") from exc
    logger.info(f"Evidence vault signing key kid={keys.active_kid}")


def _get_evidence_vault():
    """Lazy-loads UnifiedEvidenceVault from security/forensics if available."""
    global _evidence_vault_instance
    if _evidence_vault_instance is not None:
        return _evidence_vault_instance
    for candidate_root in (Path("/repo"), Path(__file__).resolve().parent.parent.parent):
        if (candidate_root / "security" / "forensics" / "evidence_vault.py").exists():
            if str(candidate_root) not in sys.path:
                sys.path.insert(0, str(candidate_root))
            break
    try:
        from security.forensics.evidence_vault import UnifiedEvidenceVault
        vault_dir = os.environ.get("AEGIS_VAULT_DIR")
        _evidence_vault_instance = UnifiedEvidenceVault(vault_dir=vault_dir) if vault_dir else UnifiedEvidenceVault()
        return _evidence_vault_instance
    except Exception as exc:
        logger.warning(f"UnifiedEvidenceVault unavailable: {exc}")
        return None


@app.get("/vault/export/{record_id}")
def export_evidence_bundle(record_id: str, api_key: str = Depends(get_api_key)):
    """Exports a signed, offline-verifiable forensic evidence bundle ZIP for a verification or incident."""
    try:
        record_id = safe_identifier(record_id, "record_id")  # PT3-E02: confine to the vault
    except UploadPolicyError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.detail)
    vault = _get_evidence_vault()
    if vault is None:
        raise HTTPException(status_code=503, detail="Forensic evidence vault is not configured.")
    try:
        zip_path = vault.export_signed_bundle(record_id)
        return FileResponse(
            path=str(zip_path),
            filename=zip_path.name,
            media_type="application/zip",
        )
    except ValueError:
        raise HTTPException(status_code=404, detail=f"Record '{record_id}' not found in forensic vault.")
    except Exception as exc:
        error_id = uuid.uuid4().hex[:12]
        logger.error(f"[error_id={error_id}] Failed to export evidence bundle for '{record_id}': {exc}")
        raise HTTPException(status_code=500, detail=f"Export failed (error_id={error_id}).")


_reliability_engine_instance: Optional[ReliabilityFeedbackEngine] = None


def _get_reliability_engine() -> ReliabilityFeedbackEngine:
    global _reliability_engine_instance
    if _reliability_engine_instance is None:
        _reliability_engine_instance = ReliabilityFeedbackEngine(
            manifests_dir=None,
            telemetry_hook=update_reliability_metrics,
        )
    return _reliability_engine_instance


class GroundTruthFeedbackRequest(BaseModel):
    ground_truth_label: str = Field(..., max_length=32, description="Confirmed label: AUTHENTIC/REAL or SYNTHETIC/FAKE")
    # PT3-D05: attribution is written into the audit trail; keep it one short printable line.
    confirmed_by: str = Field(default="analyst", min_length=1, max_length=128, pattern=r"^[A-Za-z0-9 _.@:-]+$")
    apply_to_manifests: bool = Field(default=True)


@app.post("/feedback/{job_id}")
def submit_ground_truth_feedback(
    job_id: str,
    payload: GroundTruthFeedbackRequest,
    api_key: str = Depends(get_analyst_key),
):
    """
    Records post-hoc ground-truth confirmation for an orchestration job, marks
    confirmed-wrong overruled claims, recomputes rolling per-condition reliability,
    and writes updates back into capability manifests.
    """
    engine = _get_reliability_engine()
    try:
        from db import GroundTruthAlreadyConfirmedError
    except ImportError:
        try:
            from app.db import GroundTruthAlreadyConfirmedError
        except ImportError:
            GroundTruthAlreadyConfirmedError = ValueError

    try:
        result = engine.confirm_and_update(
            job_id=job_id,
            ground_truth_label=payload.ground_truth_label,
            confirmed_by=payload.confirmed_by,
            apply_to_manifests=payload.apply_to_manifests,
        )
    except GroundTruthAlreadyConfirmedError as exc:
        raise HTTPException(status_code=409, detail=str(exc))
    except ValueError as exc:
        if "already confirmed" in str(exc) or "409" in str(exc):
            raise HTTPException(status_code=409, detail=str(exc))
        raise HTTPException(status_code=422, detail=str(exc))

    if not result.get("updated_claims"):
        raise HTTPException(status_code=404, detail=f"No detector claim outcomes found for job_id='{job_id}'")

    for claim in result["updated_claims"]:
        if claim.get("confirmed_overrule"):
            for cond in claim.get("condition_tags") or ["nominal"]:
                DETECTOR_CONFIRMED_WRONG_TOTAL.labels(
                    detector=claim["detector_name"],
                    condition=cond,
                ).inc()

    return result


@app.get("/reliability/summary")
def get_reliability_summary(api_key: str = Depends(get_api_key)):
    """Returns rolling per-detector, per-condition reliability metrics."""
    engine = _get_reliability_engine()
    return {"reliability_summary": engine.get_summary()}

@app.post("/orchestrate", response_model=OrchestrationResponse)
async def orchestrate(
    file: UploadFile = File(...),
    planner_mode: Optional[str] = Query(None, description="Planning mode override: 'llm' or 'rule_based'"),
    risk_profile: Optional[str] = Query("standard", description="Risk profile: 'low', 'standard', 'high'"),
    compute_budget_s: Optional[float] = Query(None, description="Compute budget ceiling in seconds"),
    x_planner_mode: Optional[str] = Header(None, alias="X-Planner-Mode"),
    api_key: str = Depends(get_api_key)
):
    logger.info(f"Incoming media upload: '{file.filename}' (content_type={file.content_type})")
    
    # Enforce payload size limits
    file.file.seek(0, os.SEEK_END)
    file_size = file.file.tell()
    if file_size > MAX_FILE_SIZE:
        logger.error(f"Upload failed: File size {file_size} exceeds 100MB limit.")
        raise HTTPException(status_code=HTTP_413_TOO_LARGE, detail="File too large (exceeds 100MB)")
    file.file.seek(0)

    # Path traversal protection: sanitize filename and strip Windows/POSIX separators
    raw_upload_name = file.filename or "unknown_media"
    safe_filename = os.path.basename(raw_upload_name.replace("\\", "/")) or "unknown_media"

    # In prod profile, prevent arbitrary executable uploads
    profile = os.environ.get("AEGIS_SECURITY_PROFILE", "dev").lower()
    suffix = os.path.splitext(safe_filename)[1].lower() if safe_filename else ""
    DISALLOWED_DANGEROUS_EXTS = {".exe", ".bat", ".cmd", ".sh", ".bash", ".bin", ".elf", ".ps1", ".vbs", ".dll", ".so"}
    if profile == "prod" and suffix in DISALLOWED_DANGEROUS_EXTS:
        logger.error(f"Rejected executable file upload in prod mode: '{safe_filename}'")
        raise HTTPException(status_code=415, detail=f"Unsupported media type: executable files are prohibited ({suffix})")
    # Allowlist + magic bytes (the blocklist above alone let ELF-as-.mp4 and .html through).
    _enforce_upload_policy(safe_filename, file.file, file_size)

    metadata = None
    with tempfile.NamedTemporaryFile(delete=False, suffix=suffix) as tmp:
        shutil.copyfileobj(file.file, tmp)
        tmp_path = tmp.name

    try:
        logger.info(f"Extracting metadata from temporary file '{tmp_path}'...")
        metadata = get_input_metadata(tmp_path, original_filename=raw_upload_name)
        logger.info(f"Extracted metadata: Modality={metadata.modality}, Duration={metadata.duration_seconds}s, HasAudio={metadata.has_audio}")

        # Determine effective planning mode (query param > header > environment config)
        effective_mode = resolve_planner_mode(planner_mode or x_planner_mode)
        logger.info(f"Orchestrator Planning Mode: '{effective_mode}'")

        # Measure planner latency
        t_plan_start = time.perf_counter()
        planning_result = plan_detectors(
            metadata=metadata,
            mode=effective_mode,
            risk_profile=risk_profile or "standard",
            budget_s=compute_budget_s,
        )
        plan_duration_sec = time.perf_counter() - t_plan_start
        detectors_to_call = planning_result.detectors_to_call
        plan_data = planning_result.plan
        is_fallback = planning_result.fallback
        fallback_reason = planning_result.fallback_reason
        rationale = plan_data.get("rationale") if plan_data else None

        PLANNER_LATENCY.labels(
            planner_mode=planning_result.planner_mode,
            fallback=str(is_fallback).lower()
        ).observe(plan_duration_sec)

        if is_fallback:
            PLANNER_FALLBACKS.labels(reason=fallback_reason or "unknown").inc()
            logger.warning(f"LLM Planner fallback triggered ({fallback_reason}). Dispatched baseline detectors: {detectors_to_call}")
        else:
            logger.info(f"Planner Selected Detectors [{planning_result.planner_mode}]: {detectors_to_call}")

        job_id = str(uuid.uuid4())
        logger.info(f"Dispatching async requests for job {job_id} to detectors...")
        results = await call_all_detectors(detectors_to_call, job_id, metadata.modality, tmp_path)
        # rPPG optical gate: report skipped rPPG as not_applicable (with reason), never as a score.
        already_reported = {r.detector for r in results}
        for gated in getattr(planning_result, "gated_detectors", None) or []:
            if gated["detector_name"] in already_reported:
                continue
            results.append(
                make_not_applicable_result(gated["detector_name"], gated["reason"], gated["flags"], job_id=job_id)
            )

        for res in results:
            DETECTOR_CALLS_TOTAL.labels(detector=res.detector, status=res.status).inc()
            if res.latency_ms is not None:
                DETECTOR_CALL_LATENCY.labels(detector=res.detector).observe(res.latency_ms / 1000.0)
            if res.status == "not_applicable":
                logger.info(f"Detector [{res.detector}] NOT_APPLICABLE: {res.evidence.claim if res.evidence else ''}")
            elif res.status != "ok":
                logger.error(f"Detector [{res.detector}] FAILED: {res.error}")
            else:
                logger.info(f"Detector [{res.detector}] SUCCESS: score={res.raw_score}, latency={res.latency_ms}ms")

        # Update circuit breaker states in Prometheus gauge
        update_circuit_breaker_metrics(get_all_breakers())

        # ── Month 2: Judge-Agent Debate Layer ────────────────────────────────
        # Replaces Month 1's simple weighted average (aggregate.py).
        # Produces a 3-round debate transcript + CourtAdmissibleVerdict.
        judge_report = run_judge(results=results, metadata=metadata, job_id=job_id)
        aggregated_score = judge_report.verdict.calibrated_score
        aggregated_verdict = judge_report.verdict.final_verdict.value
        
        JUDGE_ADJUDICATION_LATENCY.labels(
            judge_mode=judge_report.judge_mode,
            verdict=aggregated_verdict
        ).observe((judge_report.adjudication_latency_ms or 0) / 1000.0)

        ORCHESTRATOR_REQUESTS_TOTAL.labels(
            modality=metadata.modality,
            status="success",
            verdict=aggregated_verdict
        ).inc()

        logger.info(
            f"Final Decision: Verdict={aggregated_verdict}, "
            f"Score={aggregated_score:.4f}, "
            f"Mode={judge_report.verdict.arbitration_mode}, "
            f"SIEM={judge_report.verdict.siem_alert_tier}"
        )

        log_decision(
            job_id=job_id,
            input_file=metadata.filename,
            metadata=metadata.model_dump(),
            detectors_called=detectors_to_call,
            raw_results=[r.model_dump() for r in results],
            aggregated_score=aggregated_score,
            aggregated_verdict=aggregated_verdict,
            planner_mode=planning_result.planner_mode,
            plan=plan_data,
            rationale=rationale,
            fallback=is_fallback,
            fallback_reason=fallback_reason,
        )
        log_judge_report(job_id=job_id, report=judge_report)

        try:
            outcome_records = _get_reliability_engine().record_adjudication(
                job_id=job_id,
                metadata=metadata,
                raw_results=results,
                judge_report=judge_report,
            )
            for rec in outcome_records:
                if rec.get("overruled_by_judge"):
                    for cond in rec.get("condition_tags") or ["nominal"]:
                        DETECTOR_OVERRULES_TOTAL.labels(
                            detector=rec["detector_name"],
                            condition=cond,
                        ).inc()
        except Exception as rel_exc:
            logger.warning(f"Failed to log detector claim outcomes: {rel_exc}")

        # Persist full verification, input hash, model versions, calibration version,
        # and debate transcript into the tamper-evident UnifiedEvidenceVault.
        evidence_sealed = False
        evidence_record_id = None
        evidence_error = None
        vault = _get_evidence_vault()
        if vault is None:
            evidence_error = "Evidence vault unavailable"
            EVIDENCE_SEAL_FAILURES_TOTAL.labels(reason="vault_unavailable").inc()
            logger.critical(f"[{job_id}] Verdict returned WITHOUT sealed evidence: {evidence_error}")
        if vault is not None:
            try:
                input_bytes = Path(tmp_path).read_bytes()
                model_versions = {
                    r.detector: (r.model_version or "unknown-v0") for r in results
                }
                calibration_version = os.environ.get(
                    "AEGIS_CALIBRATION_VERSION",
                    judge_report.prompt_version or "aegis-calibrator-v1.0",
                )
                judge_transcript = {
                    "judge_mode": judge_report.judge_mode,
                    "prompt_version": judge_report.prompt_version,
                    "llm_model": judge_report.llm_model,
                    "llm_fallback_used": judge_report.llm_fallback_used,
                    "debate_transcript_hash": judge_report.debate_transcript_hash,
                    "guards_applied": judge_report.guards_applied,
                    "forensic_justification": judge_report.verdict.forensic_justification,
                    "cross_examination_findings": [
                        f.model_dump() for f in judge_report.cross_examination_findings
                    ],
                    "rounds": [r.model_dump() for r in judge_report.rounds],
                    "adjudication_latency_ms": judge_report.adjudication_latency_ms,
                }
                sealed_record = vault.store_verification(
                    job_id=job_id,
                    modality=metadata.modality,
                    input_filename=metadata.filename,
                    input_bytes=input_bytes,
                    verdict=aggregated_verdict,
                    calibrated_score=aggregated_score,
                    detector_outputs=[r.model_dump() for r in results],
                    model_versions=model_versions,
                    calibration_version=calibration_version,
                    judge_transcript=judge_transcript,
                    siem_alert_tier=judge_report.verdict.siem_alert_tier,
                )
                evidence_sealed = True
                evidence_record_id = getattr(sealed_record, "verification_id", None)
            except Exception as vault_exc:
                # Week 12 drill DR-5: the analysis still answers, but says plainly that this
                # verdict is not sealed evidence (was a silent warning before).
                reason = "disk_full" if getattr(vault_exc, "errno", None) == 28 else "io_error"
                evidence_error = f"Evidence could not be sealed: {vault_exc}"
                EVIDENCE_SEAL_FAILURES_TOTAL.labels(reason=reason).inc()
                logger.critical(f"[{job_id}] Verdict returned WITHOUT sealed evidence: {vault_exc}")

        return OrchestrationResponse(
            job_id=job_id,
            input_file=metadata.filename,
            metadata=metadata,
            detectors_called=detectors_to_call,
            raw_results=results,
            aggregated_score=aggregated_score,
            aggregated_verdict=aggregated_verdict,
            planner_mode=planning_result.planner_mode,
            plan=plan_data,
            fallback=is_fallback,
            fallback_reason=fallback_reason,
            # ── Judge-Agent fields ────────────────────────────────────────────
            judge_verdict=judge_report.verdict.final_verdict.value,
            judge_score=judge_report.verdict.calibrated_score,
            judge_mode=judge_report.judge_mode,
            llm_model=judge_report.llm_model,
            llm_fallback_used=judge_report.llm_fallback_used,
            siem_alert_tier=judge_report.verdict.siem_alert_tier,
            debate_transcript=[r.model_dump() for r in judge_report.rounds],
            forensic_justification=judge_report.verdict.forensic_justification,
            debate_transcript_hash=judge_report.debate_transcript_hash,
            guards_applied=judge_report.guards_applied,
            cross_examination_findings=[f.model_dump() for f in judge_report.cross_examination_findings],
            adjudication_latency_ms=judge_report.adjudication_latency_ms,
            evidence_sealed=evidence_sealed,
            evidence_record_id=evidence_record_id,
            evidence_error=evidence_error,
        )
    except Exception as exc:
        err_name = metadata.filename if metadata is not None else safe_filename
        m_type = metadata.modality if metadata is not None else "unknown"
        ORCHESTRATOR_REQUESTS_TOTAL.labels(modality=m_type, status="error", verdict="error").inc()
        # PT3-F11: the exception text stays in the server log, the client gets a correlation id.
        error_id = uuid.uuid4().hex[:12]
        logger.error(f"[error_id={error_id}] EXCEPTIONAL FAILURE during orchestration processing for file '{err_name}': {exc}")
        logger.error(traceback.format_exc())
        raise HTTPException(status_code=500, detail=f"Orchestration Error (error_id={error_id}). Check server logs.")
    finally:
        if os.path.exists(tmp_path):
            os.remove(tmp_path)


@app.post("/orchestrate/bundle")
async def orchestrate_bundle(
    request: Request,
    planner_mode: Optional[str] = Query(None),
    api_key: str = Depends(get_api_key),
):
    
    upload_dir = tempfile.mkdtemp(prefix="aegis_bundle_")
    try:
        # 1. Parse the incoming bundle (policy: PT3-B01..B04)
        bundle = await parse_bundle(
            request,
            upload_dir,
            max_file_bytes=MAX_FILE_SIZE,
            enforce_types=os.environ.get("AEGIS_SECURITY_PROFILE", "dev").lower() == "prod",
        )
        job_id = str(uuid.uuid4())
        logger.info(f"Bundle job {job_id}: modalities={list(bundle.items.keys())}")
        # 2. Route each modality to its detector(s)
        modality_results = await route_bundle(bundle, job_id)
        # 3. Fuse per-modality results → bundle verdict
        fusion = fuse_bundle(bundle.bundle_id, modality_results)
        # 4. Compute cross-modal agreement view
        agreement = compute_agreement(fusion)
        # 5. Build response
        return {
            "bundle_id":    bundle.bundle_id,
            "job_id":       job_id,
            "bundle_verdict": fusion.bundle_verdict,
            "bundle_score": fusion.bundle_score,
            "fusion_rule":  fusion.fusion_rule,
            "weighted_average_score": fusion.weighted_average_score,
            "num_modalities": fusion.num_modalities,
            "verdict_drivers": fusion.verdict_drivers,
            "attribution_summary": fusion.attribution_summary,
            "per_modality": [
                {
                    "modality":             s.modality,
                    "detector":             s.detector,
                    "score":                s.score,
                    "verdict":              s.verdict,
                    "claim":                s.claim,
                    "flags":                s.flags,
                    "threshold_breached":   s.threshold_breached,
                    "breach_type":          s.breach_type,
                    "hard_integrity_flags": s.hard_integrity_flags,
                    "drove_verdict":        s.drove_verdict,
                    "attribution_reasons":  s.attribution_reasons,
                }
                for s in fusion.modality_scores
            ],
            "item_attributions": [a.to_dict() for a in fusion.item_attributions],
            "cross_modal_agreement": {
                "state":                  agreement.state,
                "agreement_score":        agreement.agreement_score,
                "summary":                agreement.summary,
                "fake_votes":             agreement.fake_votes,
                "real_votes":             agreement.real_votes,
                "conflicting_modalities": agreement.conflicting_modalities,
            },
            "status": "ok",
        }
    except UploadPolicyError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.detail)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except Exception as exc:
        error_id = uuid.uuid4().hex[:12]
        logger.error(f"[error_id={error_id}] Bundle orchestration error: {exc}")
        raise HTTPException(status_code=500, detail=f"Bundle orchestration error (error_id={error_id}).")
    finally:
        # Clean up temp files
        import shutil as _shutil
        _shutil.rmtree(upload_dir, ignore_errors=True)


