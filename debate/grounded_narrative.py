"""
debate/grounded_narrative.py
============================
Builds court-admissible structured forensic narratives where EVERY sentence
cites at least one verified claim ID ([clm-...]) or evidence artifact ID
([art-...], [verdict-...], [hash-...], [cond-...]).
"""

from __future__ import annotations

from typing import Dict, List, Optional, Set, Tuple

from debate.citation_validator import (
    CitationValidationResult,
    EvidenceGroundTruth,
    extract_sentence_citations,
    validate_grounded_sentences,
)
from debate.disagreement import is_coverage_gap
from debate.schemas import (
    CourtAdmissibleVerdict,
    CrossExaminationFinding,
    DisagreementAnalysis,
    DisagreementType,
    ForensicClaim,
    GroundedSentence,
    OperatingConditions,
    StructuredForensicNarrative,
)


def collect_valid_citation_ids(
    claims: List[ForensicClaim],
    verdict: CourtAdmissibleVerdict,
) -> Tuple[Set[str], Set[str]]:
    """Returns (valid_claim_ids, valid_artifact_ids) derived strictly from locked evidence."""
    claim_ids: Set[str] = set()
    artifact_ids: Set[str] = {
        f"verdict-{verdict.verdict_id}",
        f"cond-{verdict.job_id}",
    }
    if verdict.evidence_manifest_hash:
        artifact_ids.add(f"hash-{verdict.evidence_manifest_hash[:16]}")

    for c in claims:
        cid = c.claim_id or f"clm-{c.detector_id}-{c.job_id}"
        claim_ids.add(cid)
        if c.evidence_hash:
            artifact_ids.add(f"hash-{c.evidence_hash[:16]}")
        for art_name in (c.artifact_hashes or {}):
            artifact_ids.add(f"art-{c.detector_id}-{art_name}")
    return claim_ids, artifact_ids


def build_deterministic_grounded_narrative(
    claims: List[ForensicClaim],
    verdict: CourtAdmissibleVerdict,
    analysis: DisagreementAnalysis,
    cross_exam_findings: List[CrossExaminationFinding],
    conditions: Optional[OperatingConditions] = None,
    guards_applied: Optional[List[str]] = None,
) -> StructuredForensicNarrative:
    """Produces a 100% grounded 4-section narrative (findings, limitations, dissent, confidence)."""
    findings_sents: List[GroundedSentence] = []
    limitations_sents: List[GroundedSentence] = []
    dissent_sents: List[GroundedSentence] = []
    confidence_sents: List[GroundedSentence] = []

    claims_by_det: Dict[str, ForensicClaim] = {c.detector_id: c for c in claims}
    adj_by_det = {a.detector_id: a for a in verdict.adjudications}

    # 1. FINDINGS — one grounded sentence per active claim
    for c in claims:
        cid = c.claim_id or f"clm-{c.detector_id}-{c.job_id}"
        if is_coverage_gap(c):
            limitations_sents.append(
                GroundedSentence(
                    text=(
                        f"Detector {c.detector_id} was recorded as a coverage gap ({c.polarity.value}) "
                        f"and excluded from voting [{cid}]."
                    ),
                    citations=[cid],
                )
            )
            continue

        adj = adj_by_det.get(c.detector_id)
        if adj and adj.discount_reason:
            findings_sents.append(
                GroundedSentence(
                    text=(
                        f"Detector {c.detector_id} reported {c.polarity.value} at {c.effective_confidence:.2f}, "
                        f"which was discounted to {adj.accepted_confidence:.2f} ({adj.discount_reason}) [{cid}]."
                    ),
                    citations=[cid],
                )
            )
        else:
            findings_sents.append(
                GroundedSentence(
                    text=(
                        f"Detector {c.detector_id} reported {c.polarity.value} with confidence "
                        f"{c.effective_confidence:.2f}: {c.claim.rstrip('.')} [{cid}]."
                    ),
                    citations=[cid],
                )
            )

    if not findings_sents:
        verdict_cite = f"verdict-{verdict.verdict_id}"
        findings_sents.append(
            GroundedSentence(
                text=f"No active detector claims were eligible for voting in this adjudication [{verdict_cite}].",
                citations=[verdict_cite],
            )
        )

    # 2. LIMITATIONS — optical gate, OOD text flags, cross-examination findings, guards
    if conditions and conditions.optical_flags:
        cond_cite = f"cond-{verdict.job_id}"
        rppg_claim = claims_by_det.get("rppg") or claims_by_det.get("streaming-rppg")
        cite = (rppg_claim.claim_id or f"clm-{rppg_claim.detector_id}-{rppg_claim.job_id}") if rppg_claim else cond_cite
        limitations_sents.append(
            GroundedSentence(
                text=(
                    f"rPPG optical quality gating was active ({', '.join(conditions.optical_flags)}), "
                    f"so physiological readings were discounted and never counted toward AUTHENTIC [{cite}]."
                ),
                citations=[cite],
            )
        )

    for fx in cross_exam_findings:
        if fx.check_category in ("operating_constraint", "known_failure_mode", "borderline_dropped"):
            cl = claims_by_det.get(fx.detector_id)
            cite = (cl.claim_id or f"clm-{cl.detector_id}-{cl.job_id}") if cl else f"cond-{verdict.job_id}"
            clean_finding = ". ".join(part.strip() for part in fx.finding.rstrip(".").split(". ") if part.strip())
            clean_finding = clean_finding.replace(". ", "; ")
            limitations_sents.append(
                GroundedSentence(
                    text=f"Cross-examination ({fx.severity}) for {fx.detector_id}: {clean_finding} [{cite}].",
                    citations=[cite],
                )
            )

    if not limitations_sents:
        cond_cite = f"cond-{verdict.job_id}"
        limitations_sents.append(
            GroundedSentence(
                text=f"No environmental, optical, or modality coverage limitations were triggered [{cond_cite}].",
                citations=[cond_cite],
            )
        )

    # 3. DISSENT — conflicting detectors, polarity inversion, stylometry vs DeBERTa
    if analysis.primary_disagreement_type != DisagreementType.CONSENSUS and analysis.conflicting_detectors:
        cites = []
        for det in analysis.conflicting_detectors:
            cl = claims_by_det.get(det)
            if cl:
                cites.append(cl.claim_id or f"clm-{cl.detector_id}-{cl.job_id}")
        cites = cites or [f"verdict-{verdict.verdict_id}"]
        cite_str = " ".join(f"[{x}]" for x in cites)
        dissent_sents.append(
            GroundedSentence(
                text=(
                    f"Disagreement ({analysis.primary_disagreement_type.value}, spread {analysis.confidence_spread:.2f}) "
                    f"occurred between {', '.join(analysis.conflicting_detectors)} {cite_str}."
                ),
                citations=cites,
            )
        )

    for g in (guards_applied or []):
        verdict_cite = f"verdict-{verdict.verdict_id}"
        clean_guard = g.rstrip(".").replace(". ", "; ")
        dissent_sents.append(
            GroundedSentence(
                text=f"Forensic integrity guard intervened: {clean_guard} [{verdict_cite}].",
                citations=[verdict_cite],
            )
        )

    if not dissent_sents:
        verdict_cite = f"verdict-{verdict.verdict_id}"
        dissent_sents.append(
            GroundedSentence(
                text=f"No inter-detector dissent or integrity guard override was recorded [{verdict_cite}].",
                citations=[verdict_cite],
            )
        )

    # 4. CONFIDENCE — locked verdict, calibrated score, CI, manifest hash
    verdict_cite = f"verdict-{verdict.verdict_id}"
    hash_cite = f"hash-{verdict.evidence_manifest_hash[:16]}"
    lo, hi = verdict.confidence_interval[0], verdict.confidence_interval[1]
    confidence_sents.append(
        GroundedSentence(
            text=(
                f"Final verdict is {verdict.final_verdict.value} with calibrated score "
                f"{verdict.calibrated_score:.4f} (95% interval [{lo:.3f}, {hi:.3f}]) [{verdict_cite}]."
            ),
            citations=[verdict_cite],
        )
    )
    confidence_sents.append(
        GroundedSentence(
            text=f"All considered claims are cryptographically sealed under evidence manifest [{hash_cite}].",
            citations=[hash_cite],
        )
    )

    return StructuredForensicNarrative(
        findings=findings_sents,
        limitations=limitations_sents,
        dissent=dissent_sents,
        confidence=confidence_sents,
    )


def parse_and_validate_llm_structured_narrative(
    llm_payload: Dict[str, object],
    ground_truth: EvidenceGroundTruth,
) -> Tuple[Optional[StructuredForensicNarrative], CitationValidationResult]:
    """Parses LLM JSON sections and rejects if ANY sentence is uncited or fabricated.

    For legacy flat payloads without ``sections``, validates all existing content,
    score, optical-gate, and poisoning citations without requiring bracketed IDs on
    every sentence (preserving backward compatibility with Study B flat controls).
    """
    sections = llm_payload.get("sections")
    if not isinstance(sections, dict):
        res = validate_grounded_sentences(
            str(llm_payload.get("forensic_justification", "")),
            ground_truth,
            require_every_sentence_cited=False,
        )
        return None, res

    parsed_map: Dict[str, List[GroundedSentence]] = {}
    all_lines: List[str] = []
    for key in ("findings", "limitations", "dissent", "confidence"):
        raw_items = sections.get(key) or []
        sents: List[GroundedSentence] = []
        for item in raw_items:
            text = str(item.get("text", "") if isinstance(item, dict) else item).strip()
            if not text:
                continue
            cites = extract_sentence_citations(text)
            sents.append(GroundedSentence(text=text, citations=cites))
            all_lines.append(text)
        parsed_map[key] = sents

    combined = "\n".join(all_lines)
    val_res = validate_grounded_sentences(combined, ground_truth, require_every_sentence_cited=True)
    if not val_res.ok:
        return None, val_res
    return StructuredForensicNarrative(**parsed_map), val_res