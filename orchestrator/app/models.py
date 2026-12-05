from pydantic import BaseModel, Field
from typing import Optional, List
from typing import Optional, List, Any, Dict



class InputMetadata(BaseModel):
    filename: str
    modality: str  # "video" | "audio" | "image" | "text" | "unknown"
    has_audio: bool
    duration_seconds: float
    resolution: Optional[List[int]] = None  # [width, height] — List[int] serialises cleanly in JSON
    metadata_tags: Dict[str, str] = Field(default_factory=dict)
    sanitization_flags: List[str] = Field(default_factory=list)
    mean_luminance: Optional[float] = None
    face_detected: Optional[bool] = None
    # Fraction of sampled frames with a detected face (0-1). Used by the rPPG optical gate.
    face_ratio: Optional[float] = None


class DetectorEvidence(BaseModel):
    claim: str
    flags: List[str] = []


class DetectorResult(BaseModel):
    detector: str
    status: str  # "ok" or "failed"

    job_id: Optional[str] = None
    confidence: Optional[float] = Field(None, ge=0.0, le=1.0)
    raw_score: Optional[float] = None
    latency_ms: Optional[int] = None
    ram_usage_mb: Optional[float] = None
    vram_usage_mb: Optional[float] = None
    model_version: Optional[str] = None
    evidence: Optional[DetectorEvidence] = None
    error: Optional[str] = None


class OrchestrationResponse(BaseModel):
    job_id: Optional[str] = None
    input_file: str
    metadata: InputMetadata
    detectors_called: List[str]
    raw_results: List[DetectorResult]
    aggregated_score: Optional[float] = None
    aggregated_verdict: str
    planner_mode: Optional[str] = "rule_based"
    plan: Optional[dict] = None
    fallback: Optional[bool] = False
    fallback_reason: Optional[str] = None

    # ── NEW: Judge-Agent fields ──────────────────────────────────────────────
    judge_verdict: Optional[str] = None            # JudgeVerdictClass string value
    judge_score: Optional[float] = None            # calibrated score from CourtAdmissibleVerdict
    judge_mode: Optional[str] = None               # "expert_deterministic_judge" | "llm_agentic_judge"
    llm_model: Optional[str] = None
    llm_fallback_used: Optional[bool] = None
    siem_alert_tier: Optional[str] = None          # "P1_CRITICAL" | "P2_ELEVATED" | "P4_INFORMATIONAL"
    debate_transcript: Optional[List[Dict[str, Any]]] = None  # list of DebateRound.model_dump()
    forensic_justification: Optional[str] = None
    debate_transcript_hash: Optional[str] = None
    guards_applied: Optional[List[str]] = None
    cross_examination_findings: Optional[List[Dict[str, Any]]] = None
    adjudication_latency_ms: Optional[float] = None
    # Chain of evidence (Week 12 drill DR-5): False means the verdict was produced but
    # could NOT be sealed in the evidence vault (disk full, vault down). It is not
    # court-usable evidence until it is re-sealed.
    evidence_sealed: Optional[bool] = None
    evidence_record_id: Optional[str] = None
    evidence_error: Optional[str] = None
