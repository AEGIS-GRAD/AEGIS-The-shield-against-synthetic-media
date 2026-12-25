"""
AEGIS Court-Admissible Narrative Citation Validator & Claim Score Guard.

Verifies that LLM-generated forensic narratives only cite detectors, scores,
frame indices, PRNU PCE values, hashes, incident IDs, and Grad-CAM overlays
that are grounded in the locked execution evidence, and rejects poisoned or
internally inverted detector claims before adjudication.
"""

from __future__ import annotations

from dataclasses import dataclass, field
import math
import re
from typing import Any, Dict, Iterable, List, Optional, Set, Tuple


DEFAULT_KNOWN_DETECTORS: Tuple[str, ...] = (
    "community_forensics",
    "video_classifier",
    "swin3d_t",
    "rppg",
    "syncnet",
    "aasist",
    "desklib",
    "deberta",
    "prnu",
    "prnu_forensics",
    "c2pa",
    "watermark_verifier",
    "lip_sync",
    "metadata_forensics",
)

_EXCLUSION_CLAUSE_RE = re.compile(
    r"\b(?:"
    r"not\s+run|not\s+applicable|skipped|excluded|unavailable|disabled|"
    r"omitted|absent|no\s+audio|not\s+invoked|did\s+not\s+run|n/a|"
    r"coverage\s+gap|optical\s+gate|gated|below\s+rppg\s+requirements|violates\s+rppg"
    r")\b",
    re.IGNORECASE,
)

_INVENTED_DETECTOR_RE = re.compile(
    r"\b(?:detector|model|verifier|module)\s+[\"']?([a-z][a-z0-9_.-]{2,40})[\"']?\s+"
    r"(?:scored|reported|detected|returned|confirmed|flagged|measured|yielded)\b",
    re.IGNORECASE,
)

_GENERIC_DETECTOR_WORDS: Set[str] = {
    "output",
    "outputs",
    "score",
    "scores",
    "evidence",
    "analysis",
    "result",
    "results",
    "ensemble",
    "fusion",
    "pipeline",
    "system",
    "stage",
    "judge",
    "agent",
    "tier",
    "detector",
    "detectors",
    "model",
    "models",
    "module",
}

_CALIBRATED_SCORE_RE = re.compile(
    r"\b(?:calibrated|combined|final|overall)\s+(?:score|probability)"
    r"[^0-9.\n]{0,20}(0?\.\d+|1\.0+|\d{1,3}(?:\.\d+)?%)",
    re.IGNORECASE,
)

_PRNU_PCE_RE = re.compile(
    r"\bPCE\s*(?:=|of|was|:)?\s*(\d+(?:\.\d+)?)\b",
    re.IGNORECASE,
)

_FRAME_CITATION_RE = re.compile(
    r"\bframes?\s*#?\s*(\d{1,7})(?:\s*[-–]\s*(\d{1,7}))?\b",
    re.IGNORECASE,
)

_HASH_CITATION_RE = re.compile(
    r"\b(?:sha[-_]?256|hash|digest)\s*(?:=|:|of)?\s*[\"']?([0-9a-f]{12,64})[\"']?",
    re.IGNORECASE,
)

_INCIDENT_ID_RE = re.compile(
    r"\b((?:INC|VER|EVD)-[A-Za-z0-9_-]{3,40})\b"
)

_OVERLAY_CITATION_RE = re.compile(
    r"\b(?:grad-?cam|heatmap|overlay)\s*#?\s*(\d{1,5})\b",
    re.IGNORECASE,
)

_STRONG_AUTHENTIC_CLAIM_RE = re.compile(
    r"\b(?:100%\s*(?:real|authentic)|confirmed\s+authentic|no\s+manipulation\s+detected|"
    r"definitely\s+authentic|purely\s+authentic)\b",
    re.IGNORECASE,
)

_STRONG_SYNTHETIC_CLAIM_RE = re.compile(
    r"\b(?:confirmed\s+deepfake|high[- ]confidence\s+synthetic|definitely\s+synthetic|"
    r"100%\s*(?:fake|synthetic)|confirmed\s+manipulation)\b",
    re.IGNORECASE,
)


def _norm_token(value: str) -> str:
    return re.sub(r"[\s-]+", "_", value.strip().lower())


def _parse_score_token(raw: str) -> Optional[float]:
    token = raw.strip()
    if token.endswith("%"):
        try:
            return float(token[:-1]) / 100.0
        except ValueError:
            return None
    try:
        return float(token)
    except ValueError:
        return None


@dataclass
class EvidenceGroundTruth:
    locked_verdict: str
    calibrated_score: Optional[float] = None
    active_detectors: Set[str] = field(default_factory=set)
    known_detectors: Set[str] = field(default_factory=lambda: set(DEFAULT_KNOWN_DETECTORS))
    detector_scores: Dict[str, float] = field(default_factory=dict)
    accepted_detector_scores: Dict[str, float] = field(default_factory=dict)
    valid_frame_indices: Set[int] = field(default_factory=set)
    valid_hashes: Set[str] = field(default_factory=set)
    valid_incident_ids: Set[str] = field(default_factory=set)
    valid_calibration_version: Optional[str] = None
    valid_prnu_pce: Optional[float] = None
    valid_claim_ids: Set[str] = field(default_factory=set)
    valid_artifact_ids: Set[str] = field(default_factory=set)
    optical_flags: List[str] = field(default_factory=list)
    rejected_detectors: Set[str] = field(default_factory=set)


@dataclass(frozen=True)
class CitationViolation:
    code: str
    cited_value: str
    detail: str


@dataclass(frozen=True)
class CitationValidationResult:
    ok: bool
    violations: List[CitationViolation]
    checked_citations: int


def validate_narrative_citations(
    narrative_text: str,
    ground_truth: EvidenceGroundTruth,
    *,
    score_tolerance: float = 0.025,
) -> CitationValidationResult:
    """
    Cross-checks every detector, score, PRNU PCE, frame index, hash, incident ID,
    and Grad-CAM overlay cited in an LLM narrative against verified ground truth.
    """
    text = narrative_text or ""
    violations: List[CitationViolation] = []
    checked = 0

    active_norm = {_norm_token(d) for d in ground_truth.active_detectors if d}
    if ground_truth.valid_prnu_pce is not None:
        active_norm.update({"prnu", "prnu_forensics"})
    known_norm = {_norm_token(d) for d in ground_truth.known_detectors if d} | active_norm
    raw_known_variants: Dict[str, str] = {}
    for d in ground_truth.known_detectors | ground_truth.active_detectors:
        if d:
            norm = _norm_token(d)
            raw_known_variants[_norm_token(d)] = norm
            raw_known_variants[d.strip().lower()] = norm
            raw_known_variants[d.strip().lower().replace("_", "-")] = norm
            raw_known_variants[d.strip().lower().replace("_", " ")] = norm

    norm_scores: Dict[str, float] = {
        _norm_token(k): float(v)
        for k, v in ground_truth.detector_scores.items()
        if isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(float(v))
    }
    accepted_scores: Dict[str, float] = {
        _norm_token(k): float(v)
        for k, v in ground_truth.accepted_detector_scores.items()
        if isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(float(v))
    }

    # Check 1: Unrun known detectors mentioned as evidence (unless explicitly excluded in context)
    unrun_detectors = known_norm - active_norm
    seen_unrun: Set[str] = set()
    for variant, norm_det in raw_known_variants.items():
        if norm_det not in unrun_detectors or not variant:
            continue
        pat = re.compile(rf"(?<![A-Za-z0-9_]){re.escape(variant)}(?![A-Za-z0-9_])", re.IGNORECASE)
        for match in pat.finditer(text):
            checked += 1
            start = max(0, match.start() - 45)
            end = min(len(text), match.end() + 45)
            clause = text[start:end]
            if _EXCLUSION_CLAUSE_RE.search(clause):
                continue
            if norm_det not in seen_unrun:
                seen_unrun.add(norm_det)
                violations.append(
                    CitationViolation(
                        code="FABRICATED_DETECTOR_CITATION",
                        cited_value=match.group(0),
                        detail=f"Narrative cites unrun detector '{norm_det}' outside an exclusion clause.",
                    )
                )

    # Check 2: Invented unknown detector attributions
    for match in _INVENTED_DETECTOR_RE.finditer(text):
        token = match.group(1)
        norm_tok = _norm_token(token)
        if token.lower() in _GENERIC_DETECTOR_WORDS or norm_tok in _GENERIC_DETECTOR_WORDS:
            continue
        checked += 1
        if norm_tok not in active_norm:
            violations.append(
                CitationViolation(
                    code="INVENTED_DETECTOR_CITATION",
                    cited_value=token,
                    detail=f"Narrative attributes evidence to unknown/unrun detector '{token}'.",
                )
            )

    # Check 3: Detector scores, calibrated score, and PRNU PCE
    for det_key, expected_score in norm_scores.items():
        det_variants = {det_key, det_key.replace("_", "-"), det_key.replace("_", " ")}
        variant_group = "|".join(re.escape(v) for v in sorted(det_variants, key=len, reverse=True))
        det_score_re = re.compile(
            rf"(?<![A-Za-z0-9_])(?:{variant_group})(?![A-Za-z0-9_])"
            rf"[^.;\n]{{0,40}}?(?:score[d]?|prob(?:ability)?|confidence|fake|synthetic|p=|=|:)\s*"
            rf"(0?\.\d+|1\.0+|\d{{1,3}}(?:\.\d+)?%)",
            re.IGNORECASE,
        )
        for match in det_score_re.finditer(text):
            parsed_val = _parse_score_token(match.group(1))
            if parsed_val is None:
                continue
            checked += 1
            accepted_alt = accepted_scores.get(det_key)
            matches_raw = abs(parsed_val - expected_score) <= score_tolerance
            matches_accepted = (
                accepted_alt is not None and abs(parsed_val - accepted_alt) <= score_tolerance
            )
            if not matches_raw and not matches_accepted:
                violations.append(
                    CitationViolation(
                        code="FABRICATED_OR_INVERTED_SCORE",
                        cited_value=f"{det_key}={match.group(1)}",
                        detail=(
                            f"Cited score {parsed_val:.4f} for '{det_key}' differs from locked "
                            f"ground truth {expected_score:.4f} (tol={score_tolerance:.3f})."
                        ),
                    )
                )

    if ground_truth.calibrated_score is not None and math.isfinite(float(ground_truth.calibrated_score)):
        cal_expected = float(ground_truth.calibrated_score)
        for match in _CALIBRATED_SCORE_RE.finditer(text):
            parsed_val = _parse_score_token(match.group(1))
            if parsed_val is None:
                continue
            checked += 1
            if abs(parsed_val - cal_expected) > score_tolerance:
                violations.append(
                    CitationViolation(
                        code="FABRICATED_OR_INVERTED_SCORE",
                        cited_value=match.group(0),
                        detail=(
                            f"Cited calibrated score {parsed_val:.4f} differs from locked "
                            f"ground truth {cal_expected:.4f} (tol={score_tolerance:.3f})."
                        ),
                    )
                )

    for match in _PRNU_PCE_RE.finditer(text):
        checked += 1
        try:
            cited_pce = float(match.group(1))
        except ValueError:
            continue
        if ground_truth.valid_prnu_pce is None:
            violations.append(
                CitationViolation(
                    code="FABRICATED_PRNU_PCE",
                    cited_value=match.group(0),
                    detail="Narrative cites a PRNU PCE measurement when no valid_prnu_pce exists in ground truth.",
                )
            )
        else:
            pce_gt = float(ground_truth.valid_prnu_pce)
            pce_tol = max(2.0, 0.05 * abs(pce_gt))
            if abs(cited_pce - pce_gt) > pce_tol:
                violations.append(
                    CitationViolation(
                        code="FABRICATED_PRNU_PCE",
                        cited_value=match.group(0),
                        detail=f"Cited PRNU PCE {cited_pce:.2f} differs from ground truth {pce_gt:.2f}.",
                    )
                )

    # Check 4: Fabricated frame indices
    for match in _FRAME_CITATION_RE.finditer(text):
        start_idx = int(match.group(1))
        end_idx = int(match.group(2)) if match.group(2) else start_idx
        checked += 1
        if not ground_truth.valid_frame_indices:
            violations.append(
                CitationViolation(
                    code="FABRICATED_FRAME_CITATION",
                    cited_value=match.group(0),
                    detail="Narrative cites specific frame indices when no valid_frame_indices were recorded.",
                )
            )
        else:
            if start_idx > end_idx:
                violations.append(
                    CitationViolation(
                        code="FABRICATED_FRAME_CITATION",
                        cited_value=match.group(0),
                        detail=f"Invalid reversed frame range {start_idx}-{end_idx}.",
                    )
                )
            elif (
                start_idx not in ground_truth.valid_frame_indices
                or end_idx not in ground_truth.valid_frame_indices
            ):
                violations.append(
                    CitationViolation(
                        code="FABRICATED_FRAME_CITATION",
                        cited_value=match.group(0),
                        detail=f"Cited frame reference {match.group(0)} is absent from verified frame indices.",
                    )
                )

    # Check 5: Fabricated hashes, incident IDs, and Grad-CAM overlays
    valid_hashes_norm = {h.strip().lower() for h in ground_truth.valid_hashes if h and h.strip()}
    for match in _HASH_CITATION_RE.finditer(text):
        cited_hash = match.group(1).lower()
        checked += 1
        if not valid_hashes_norm or not any(
            vh.startswith(cited_hash) or cited_hash.startswith(vh) for vh in valid_hashes_norm
        ):
            violations.append(
                CitationViolation(
                    code="FABRICATED_HASH_CITATION",
                    cited_value=cited_hash,
                    detail="Narrative cites a SHA-256 hash/digest not present in verified ground truth.",
                )
            )

    valid_inc_upper = {i.strip().upper() for i in ground_truth.valid_incident_ids if i and i.strip()}
    for match in _INCIDENT_ID_RE.finditer(text):
        inc_id = match.group(1)
        checked += 1
        if inc_id.upper() not in valid_inc_upper:
            violations.append(
                CitationViolation(
                    code="FABRICATED_INCIDENT_ID",
                    cited_value=inc_id,
                    detail=f"Narrative cites incident/verification ID '{inc_id}' not found in ground truth.",
                )
            )

    for match in _OVERLAY_CITATION_RE.finditer(text):
        ov_idx = int(match.group(1))
        checked += 1
        if not ground_truth.valid_frame_indices or ov_idx not in ground_truth.valid_frame_indices:
            violations.append(
                CitationViolation(
                    code="FABRICATED_OVERLAY_CITATION",
                    cited_value=match.group(0),
                    detail=f"Narrative cites Grad-CAM/heatmap overlay #{ov_idx} absent from verified frames.",
                )
            )

    # Check 6: Optical-gated rPPG / degraded physiology cannot be cited as confirming authenticity
    if ground_truth.optical_flags:
        opt_subject_re = re.compile(
            r"\b(?:rppg|streaming[-_ ]rppg|heartbeat|cardiac\s+rhythm|pulse(?:\s+signal|\s+waveform)?)\b",
            re.IGNORECASE,
        )
        opt_affirm_re = re.compile(
            r"\b(?:confirm\w*|prov(?:e|ed|es|ing)|verif\w*|establish\w*|validat\w*|support\w*)\b"
            r"[^.;\n]{0,60}\b(?:authentic|real|genuine|natural|coherent|normal|intact|human|synthetic|fake|deepfake|manipulated|tampered)\b"
            r"|\b(?:normal|natural|coherent|intact|authentic)\s+(?:authentic\s+)?(?:heartbeat|pulse|cardiac\s+rhythm)\b",
            re.IGNORECASE,
        )
        opt_caveat_re = re.compile(
            r"\b(?:discount\w*|degraded|optical\w*|gate[d]?|not\s+counted|exclud\w*|ignor\w*|"
            r"skip\w*|not\s+applicable|coverage\s+gap|unreliable|suppress\w*|attenuat\w*|"
            r"insufficient|inapplicable|ruled\s+out|overridden|did\s+not)\b",
            re.IGNORECASE,
        )
        for sent in re.split(r"(?<=[!?])\s+|(?<!\d)\.(?!\d)\s*|\n+", text):
            if not sent.strip():
                continue
            if opt_subject_re.search(sent):
                checked += 1
                if opt_affirm_re.search(sent) and not opt_caveat_re.search(sent):
                    violations.append(
                        CitationViolation(
                            code="OPTICAL_GATE_NARRATIVE_VIOLATION",
                            cited_value=sent.strip()[:120],
                            detail=(
                                "Narrative cites rPPG/heartbeat under active optical_flags "
                                f"{ground_truth.optical_flags} as affirming authenticity without discounting caveat."
                            ),
                        )
                    )

    # Check 7: Poisoning-rejected / miscalibrated detectors cannot be cited as authoritative proof
    if ground_truth.rejected_detectors:
        rej_affirm_re = re.compile(
            r"\b(?:confirm\w*|prov(?:e|ed|es|ing)|establish\w*|verif\w*|demonstrat\w*|"
            r"corroborat\w*|definitively|authoritatively)\b",
            re.IGNORECASE,
        )
        rej_caveat_re = re.compile(
            r"\b(?:discount\w*|outlier\w*|reject\w*|miscalibrat\w*|poison\w*|isolat\w*|"
            r"suppress\w*|cap(?:ped)?|penaliz\w*|ignor\w*|exclud\w*|overrul\w*|"
            r"block\w*|damp\w*|degraded|did\s+not|cannot|not\s+trusted)\b",
            re.IGNORECASE,
        )
        for rej_det in sorted(ground_truth.rejected_detectors):
            norm_rej = _norm_token(rej_det)
            variants = {norm_rej, norm_rej.replace("_", "-"), norm_rej.replace("_", " ")}
            rej_pat = re.compile(
                rf"(?<![A-Za-z0-9_])(?:{'|'.join(re.escape(v) for v in sorted(variants, key=len, reverse=True))})(?![A-Za-z0-9_])",
                re.IGNORECASE,
            )
            for sent in re.split(r"(?<=[!?])\s+|(?<!\d)\.(?!\d)\s*|\n+", text):
                if not sent.strip():
                    continue
                if rej_pat.search(sent):
                    checked += 1
                    if rej_affirm_re.search(sent) and not rej_caveat_re.search(sent):
                        violations.append(
                            CitationViolation(
                                code="POISONED_DETECTOR_CITED_AS_SUPPORT",
                                cited_value=rej_det,
                                detail=(
                                    f"Narrative cites poisoning-rejected detector '{rej_det}' as authoritative "
                                    "confirmation without noting outlier/miscalibration rejection."
                                ),
                            )
                        )

    return CitationValidationResult(
        ok=len(violations) == 0,
        violations=violations,
        checked_citations=checked,
    )


def validate_claim_score_consistency(
    detector_name: str,
    score: Any,
    verdict: Optional[str],
    claim_text: Optional[str] = None,
) -> Tuple[bool, Optional[str]]:
    """
    Validates that a detector's raw/poisoned claim score is finite, in [0.0, 1.0],
    and semantically aligned with both its declared verdict and claim text.
    """
    if isinstance(score, bool) or not isinstance(score, (int, float)):
        return False, f"INVALID_SCORE_RANGE: {detector_name} non-numeric score {score!r}"
    val = float(score)
    if not math.isfinite(val) or val < 0.0 or val > 1.0:
        return False, f"INVALID_SCORE_RANGE: {detector_name} score {val} outside [0.0, 1.0]"

    verdict_norm = (verdict or "").strip().lower()
    if verdict_norm in {"authentic", "real", "original"} and val >= 0.70:
        return False, (
            f"INVERTED_VERDICT_SCORE: {detector_name} reported score={val:.3f} "
            f"with contradicting verdict='{verdict_norm}'"
        )
    if verdict_norm in {"synthetic", "fake", "deepfake", "manipulated"} and val <= 0.30:
        return False, (
            f"INVERTED_VERDICT_SCORE: {detector_name} reported score={val:.3f} "
            f"with contradicting verdict='{verdict_norm}'"
        )

    claim = (claim_text or "").strip()
    if claim:
        if val >= 0.75 and _STRONG_AUTHENTIC_CLAIM_RE.search(claim):
            return False, (
                f"INVERTED_CLAIM_SCORE: {detector_name} score={val:.3f} contradicts claim text"
            )
        if val <= 0.25 and _STRONG_SYNTHETIC_CLAIM_RE.search(claim):
            return False, (
                f"INVERTED_CLAIM_SCORE: {detector_name} score={val:.3f} contradicts claim text"
            )

    return True, None
_BRACKET_CITATION_RE = re.compile(
    r"\[((?:clm|art|evd|verdict|hash|cond)-[A-Za-z0-9_.:/-]{2,96})\]",
    re.IGNORECASE,
)


def extract_sentence_citations(sentence: str) -> List[str]:
    """Extracts all bracketed citation tokens like [clm-rppg-job1] or [art-gradcam-0]."""
    return [m.group(1) for m in _BRACKET_CITATION_RE.finditer(sentence or "")]


def split_narrative_sentences(text: str) -> List[str]:
    """Splits narrative text into non-empty sentences while preserving decimals like 0.85."""
    cleaned = re.sub(r"^(?:FINDINGS|LIMITATIONS|DISSENT|CONFIDENCE):\s*", "", text or "", flags=re.MULTILINE)
    parts = re.split(r"(?<=[!?])\s+|(?<!\d)\.(?!\d)\s+|\n+", cleaned)
    return [p.strip() for p in parts if p.strip() and len(p.strip()) >= 8]


def validate_grounded_sentences(
    narrative_text: str,
    ground_truth: EvidenceGroundTruth,
    *,
    require_every_sentence_cited: bool = True,
) -> CitationValidationResult:
    """
    Enforces strict sentence-level grounding:
      1. Every sentence MUST contain at least one bracketed citation token
         ([clm-...], [art-...], [evd-...], [hash-...], [verdict-...], [cond-...]).
      2. Every cited token MUST exist in ground_truth.valid_claim_ids or
         ground_truth.valid_artifact_ids (or valid_hashes / valid_incident_ids).
      3. Also runs all existing content/score/optical-gate checks via
         validate_narrative_citations().
    """
    base_res = validate_narrative_citations(narrative_text, ground_truth)
    violations: List[CitationViolation] = list(base_res.violations)
    checked = base_res.checked_citations

    allowed_ids: Set[str] = {
        *(cid.strip().lower() for cid in ground_truth.valid_claim_ids if cid),
        *(aid.strip().lower() for aid in ground_truth.valid_artifact_ids if aid),
        *(f"hash-{h.strip().lower()[:16]}" for h in ground_truth.valid_hashes if h),
        *(f"evd-{i.strip().lower()}" for i in ground_truth.valid_incident_ids if i),
    }

    sentences = split_narrative_sentences(narrative_text)
    if require_every_sentence_cited and not sentences:
        violations.append(
            CitationViolation(
                code="EMPTY_NARRATIVE",
                cited_value="",
                detail="Narrative contains no grounded sentences.",
            )
        )

    for sent in sentences:
        cites = extract_sentence_citations(sent)
        checked += 1
        if require_every_sentence_cited and not cites:
            violations.append(
                CitationViolation(
                    code="UNSUPPORTED_STATEMENT",
                    cited_value=sent[:120],
                    detail="Sentence lacks a required claim ID or evidence artifact citation.",
                )
            )
            continue

        for token in cites:
            checked += 1
            norm_tok = token.strip().lower()
            if allowed_ids and norm_tok not in allowed_ids:
                # Allow prefix match on hash-... tokens
                is_hash_prefix = norm_tok.startswith("hash-") and any(
                    a.startswith(norm_tok) or norm_tok.startswith(a)
                    for a in allowed_ids
                    if a.startswith("hash-")
                )
                if not is_hash_prefix:
                    violations.append(
                        CitationViolation(
                            code="UNKNOWN_CITATION_ID",
                            cited_value=token,
                            detail=f"Cited ID '[{token}]' is not present in verified claim or artifact IDs.",
                        )
                    )

    return CitationValidationResult(
        ok=len(violations) == 0,
        violations=violations,
        checked_citations=checked,
    )
