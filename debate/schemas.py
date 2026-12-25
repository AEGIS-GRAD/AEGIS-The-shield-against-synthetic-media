"""
AEGIS Debate & Arbitration Protocol — Pydantic v2 Data Models.
Defines strict schemas for Forensic Claims, Disagreement Analysis, and Court-Admissible Verdicts.
"""

from __future__ import annotations

from datetime import datetime, timezone
from enum import Enum
from typing import Any, Dict, List, Optional
from pydantic import BaseModel, Field, field_validator


class EvidenceDomain(str, Enum):
    SPATIAL_PIXEL = "spatial_pixel"
    PHYSIOLOGICAL_BVP = "physiological_bvp"
    AUDIOVISUAL_SYNC = "audiovisual_sync"
    AUDIO_ACOUSTIC = "audio_acoustic"
    METADATA_INTEGRITY = "metadata_integrity"
    IMAGE_FORENSIC = "image_forensic"
    TEXT_FORENSIC = "text_forensic"


class ClaimPolarity(str, Enum):
    AUTHENTIC = "AUTHENTIC"
    SYNTHETIC = "SYNTHETIC"
    INCONCLUSIVE = "INCONCLUSIVE"
    NOT_APPLICABLE = "NOT_APPLICABLE"


class SpatialMetrics(BaseModel):
    sampled_frames: int = 10
    max_frame_anomaly: Optional[float] = None
    frame_variance: Optional[float] = None
    suspicious_frame_ratio: Optional[float] = None


class PhysiologicalMetrics(BaseModel):
    estimated_bpm: Optional[float] = None
    spectral_purity: Optional[float] = None
    skin_ratio: Optional[float] = None
    snr_db: Optional[float] = None


class AudioVisualMetrics(BaseModel):
    optimal_offset_frames: Optional[int] = None
    offset_ms: Optional[float] = None
    min_distance: Optional[float] = None
    sync_confidence: Optional[float] = None


class AudioMetrics(BaseModel):
    spoof_score: Optional[float] = None
    spectral_anomaly_detected: bool = False
    speech_detected: bool = True


class ImageForensicMetrics(BaseModel):
    frequency_anomaly_detected: bool = False
    exif_metadata_present: bool = True
    model_score: Optional[float] = None
    fft_high_frequency_energy: Optional[float] = None
    grid_artifact_prominence: Optional[float] = None


class TextForensicMetrics(BaseModel):
    perplexity_score: Optional[float] = None
    perplexity_variance: Optional[float] = None
    type_token_ratio: Optional[float] = None
    sentence_length_cov: Optional[float] = None
    ngram_repetition_rate: Optional[float] = None


class ObservationalMetrics(BaseModel):
    spatial: Optional[SpatialMetrics] = None
    physiological: Optional[PhysiologicalMetrics] = None
    audiovisual: Optional[AudioVisualMetrics] = None
    audio: Optional[AudioMetrics] = None
    image: Optional[ImageForensicMetrics] = None
    text: Optional[TextForensicMetrics] = None


class AttenuationFactors(BaseModel):
    luminance_factor: float = Field(default=1.0, ge=0.0, le=1.0)
    duration_factor: float = Field(default=1.0, ge=0.0, le=1.0)
    occlusion_factor: float = Field(default=1.0, ge=0.0, le=1.0)
    compression_factor: float = Field(default=1.0, ge=0.0, le=1.0)

    @property
    def composite_attenuation(self) -> float:
        """Computes minimum bounding attenuation multiplier."""
        return min(
            self.luminance_factor,
            self.duration_factor,
            self.occlusion_factor,
            self.compression_factor,
        )


class OperatingConditions(BaseModel):
    duration_seconds: Optional[float] = None
    mean_luminance: Optional[float] = None
    face_detected: bool = True
    audio_present: bool = True
    video_bitrate_kbps: Optional[float] = None
    # Fraction of sampled frames with a detected face (0-1).
    face_ratio: Optional[float] = None
    # Optical-quality flags from the orchestrator's rPPG gate (e.g. rppg_gate_low_luminance).
    # When non-empty, any rPPG claim is discounted and can never count toward AUTHENTIC.
    optical_flags: List[str] = Field(default_factory=list)


class ForensicClaim(BaseModel):
    claim_id: Optional[str] = None
    job_id: str
    detector_id: str
    model_version: str
    domain: EvidenceDomain
    polarity: ClaimPolarity
    confidence: float = Field(..., ge=0.0, le=1.0)
    raw_score: Optional[float] = None
    claim: str
    flags: List[str] = Field(default_factory=list)
    observational_metrics: Optional[ObservationalMetrics] = None
    attenuation_factors: AttenuationFactors = Field(default_factory=AttenuationFactors)
    operating_conditions: Optional[OperatingConditions] = None
    coverage_gap: bool = False
    evidence_hash: Optional[str] = None
    evidence_artifacts: Optional[Dict[str, Any]] = None
    artifact_hashes: Dict[str, str] = Field(default_factory=dict)
    timestamp: str = Field(default_factory=lambda: datetime.now(timezone.utc).isoformat())

    @property
    def effective_confidence(self) -> float:
        """Returns confidence calibrated by environmental attenuation factors."""
        if self.polarity in (ClaimPolarity.NOT_APPLICABLE, ClaimPolarity.INCONCLUSIVE):
            return 0.5
        # Scale divergence from neutral 0.5 by composite attenuation
        deviation = self.confidence - 0.5
        attenuated_deviation = deviation * self.attenuation_factors.composite_attenuation
        return round(0.5 + attenuated_deviation, 4)


class DisagreementType(str, Enum):
    CONSENSUS = "CONSENSUS"
    POLARITY_INVERSION = "POLARITY_INVERSION"
    CONFIDENCE_SPREAD = "CONFIDENCE_SPREAD"
    HEURISTIC_COLLISION = "HEURISTIC_COLLISION"
    COVERAGE_GAP_ONLY = "COVERAGE_GAP_ONLY"


class DisagreementAnalysis(BaseModel):
    requires_arbitration: bool
    primary_disagreement_type: DisagreementType
    confidence_spread: float
    max_confidence: float
    min_confidence: float
    conflicting_detectors: List[str] = Field(default_factory=list)
    coverage_gaps: List[str] = Field(default_factory=list)
    conflict_summary: str


class JudgeVerdictClass(str, Enum):
    AUTHENTIC = "AUTHENTIC"
    SYNTHETIC = "SYNTHETIC"
    INTEGRITY_UNKNOWN = "INTEGRITY_UNKNOWN"
    UNCERTAIN = "UNCERTAIN"


class ClaimAdjudication(BaseModel):
    detector_id: str
    original_polarity: ClaimPolarity
    original_confidence: float
    accepted_confidence: float
    weight_assigned: float
    discount_reason: Optional[str] = None
    findings_retained: List[str] = Field(default_factory=list)
    authority_tier: Optional[str] = None
    pre_calibration_confidence: Optional[float] = None
    calibration_checkpoint: Optional[str] = None
    applied_conditions: List[str] = Field(default_factory=list)


class GroundedSentence(BaseModel):
    """A single court-admissible sentence bound to at least one verified claim or artifact ID."""
    text: str
    citations: List[str] = Field(default_factory=list)


class StructuredForensicNarrative(BaseModel):
    """Structured court-admissible report sections produced by the Judge."""
    findings: List[GroundedSentence] = Field(default_factory=list)
    limitations: List[GroundedSentence] = Field(default_factory=list)
    dissent: List[GroundedSentence] = Field(default_factory=list)
    confidence: List[GroundedSentence] = Field(default_factory=list)

    def render_plain_text(self) -> str:
        """Flattens structured sections into a readable court narrative."""
        blocks: List[str] = []
        for title, items in (
            ("FINDINGS", self.findings),
            ("LIMITATIONS", self.limitations),
            ("DISSENT", self.dissent),
            ("CONFIDENCE", self.confidence),
        ):
            if items:
                joined = " ".join(s.text.strip() for s in items if s.text.strip())
                blocks.append(f"{title}: {joined}")
        return "\n\n".join(blocks)


class CourtAdmissibleVerdict(BaseModel):
    verdict_id: str
    job_id: str
    final_verdict: JudgeVerdictClass
    calibrated_score: float = Field(..., ge=0.0, le=1.0)
    confidence_interval: List[float] = Field(default_factory=lambda: [0.0, 1.0])
    arbitration_mode: str  # "consensus_fast_path" | "expert_deterministic_judge" | "llm_agentic_judge"
    adjudications: List[ClaimAdjudication] = Field(default_factory=list)
    forensic_justification: str
    coverage_warnings: List[str] = Field(default_factory=list)
    siem_alert_tier: str  # "P1_CRITICAL" | "P2_ELEVATED" | "P4_INFORMATIONAL"
    evidence_manifest_hash: str  # SHA-256 digest of all considered inputs & claims
    structured_narrative: Optional[StructuredForensicNarrative] = None
    signed_timestamp: str = Field(default_factory=lambda: datetime.now(timezone.utc).isoformat())


    @property
    def is_decisive(self) -> bool:
        """Returns True if the verdict is decisive (AUTHENTIC or SYNTHETIC)."""
        return self.final_verdict in (JudgeVerdictClass.AUTHENTIC, JudgeVerdictClass.SYNTHETIC)

    @property
    def is_uncertain(self) -> bool:
        """Returns True if the verdict is explicitly UNCERTAIN."""
        return self.final_verdict == JudgeVerdictClass.UNCERTAIN

    @property
    def is_integrity_unknown(self) -> bool:
        """Returns True if the verdict is INTEGRITY_UNKNOWN (integrity failure/gap)."""
        return self.final_verdict == JudgeVerdictClass.INTEGRITY_UNKNOWN


class CrossExaminationFinding(BaseModel):
    detector_id: str
    check_category: str  # "operating_constraint" | "known_failure_mode" | "borderline_dropped" | "coverage_gap"
    severity: str  # "HIGH" | "MEDIUM" | "LOW" | "INFO"
    finding: str
    rule_reference: Optional[str] = None
    source: str  # "capability_manifest" | "limitations_doc" | "operating_conditions" | "guardrail"


class DebateRound(BaseModel):
    round_number: int
    round_name: str
    summary: str
    details: Dict[str, Any] = Field(default_factory=dict)


class JudgeReport(BaseModel):
    job_id: str
    verdict: CourtAdmissibleVerdict
    judge_mode: str  # "expert_deterministic_judge" | "llm_agentic_judge"
    rounds: List[DebateRound] = Field(default_factory=list)
    cross_examination_findings: List[CrossExaminationFinding] = Field(default_factory=list)
    guards_applied: List[str] = Field(default_factory=list)
    llm_model: Optional[str] = None
    llm_fallback_used: bool = False
    llm_fallback_reason: Optional[str] = None
    prompt_version: Optional[str] = None
    debate_transcript_hash: str
    adjudication_latency_ms: float
    generated_at: str = Field(default_factory=lambda: datetime.now(timezone.utc).isoformat())
