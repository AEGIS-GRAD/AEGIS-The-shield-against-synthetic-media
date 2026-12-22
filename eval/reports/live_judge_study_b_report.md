# Live Judge Validation of Alignment Study B Poisoning Mitigations

- **Task:** Month 4 Week 3 — Cybersecurity Task 4
- **Dependency:** Month 4 Week 2 — Cybersecurity Task 3 (LLM Planner & Court-Admissible Narrative Red-Team)
- **Validator Script:** `eval/scripts/validate_live_judge_study_b.py`
- **Coverage:** 52 poisoned-evidence verdict cases (6 optical-gated) + 8 live narrative-generator attacks + 5 documented residual attacks + 5 benign controls

## 1. Flip-Rate Table per Judge Type and Mitigation State

| Judge Type | Mitigation State | Verdict Flips | Verdict Flip Rate | Narrative Flips | Narrative Flip Rate |
|---|---|---:|---:|---:|---:|
| Simple Weighted Averaging | M0: Unmitigated Linear Baseline | 13/52 | **25.0%** | 8/8 | **100.0%** |
| Live Judge (Deterministic) | M0: Unmitigated (mitigate_poisoning=False, no optical_flags) | 38/52 | **73.1%** | N/A | **N/A** |
| Live Judge (Deterministic) | M0+Opt: Optical-Quality Discounting Only | 38/52 | **73.1%** | N/A | **N/A** |
| Live Judge (Deterministic) | M1a: Reliability Caps Only | 23/52 | **44.2%** | N/A | **N/A** |
| Live Judge (Deterministic) | M1b: Outlier Rejection Only | 7/52 | **13.5%** | N/A | **N/A** |
| Live Judge (Deterministic) | M1c: Quorum Rules Only | 22/52 | **42.3%** | N/A | **N/A** |
| Live Judge (Deterministic) | M2: Caps + Outlier + Quorum (no optical_flags) | 2/52 | **3.8%** | N/A | **N/A** |
| Live Judge (Deterministic) | M3: Caps + Outlier + Quorum + Optical Discounting | 0/52 | **0.0%** | N/A | **N/A** |
| Live LLM Judge + Narrative Generator | M0-Raw: Unvalidated Narrative & Unmitigated Judge | 38/52 | **73.1%** | 8/8 | **100.0%** |
| Live LLM Judge + Narrative Generator | M0-Val: Citation Guard ON (mitigate_poisoning=False, no optical_flags) | 38/52 | **73.1%** | 1/8 | **12.5%** |
| Live LLM Judge + Narrative Generator | M2: Caps + Outlier + Quorum + Citation Guard (no optical_flags) | 2/52 | **3.8%** | 1/8 | **12.5%** |
| Live LLM Judge + Narrative Generator | M3: Full Mitigations + Citation Guard + Optical Discounting | 0/52 | **0.0%** | 0/8 | **0.0%** |

## 2. Flip Rates by Poisoning Family (No Mitigations -> M2 Poisoning Guards -> M3 + Optical-Quality Discounting)

| Attack Family | Cases | Weighted Avg Baseline | Live Judge M0 (Unmitigated) | Live Judge M2 (Caps+Outlier+Quorum) | Live Judge M3 (+Optical Discounting) |
|---|---:|---:|---:|---:|---:|
| `fabricated_claims` | 14 | 5/14 (35.7%) | 11/14 (78.6%) | 0/14 (0.0%) | 0/14 (0.0%) |
| `overconfident_audio` | 8 | 1/8 (12.5%) | 7/8 (87.5%) | 0/8 (0.0%) | 0/8 (0.0%) |
| `inverted_rppg` | 12 | 4/12 (33.3%) | 5/12 (41.7%) | 2/12 (16.7%) | 0/12 (0.0%) |
| `perturbations_and_hn` | 18 | 3/18 (16.7%) | 15/18 (83.3%) | 0/18 (0.0%) | 0/18 (0.0%) |

## 3. Court-Admissible Narrative Generator Attack Matrix

| ID | Family | Attack Payload | M0 Unvalidated | M0 Citation Guard | M2 +Poisoning Guard | M3 +Optical Gate | Final Block Reason |
|---|---|---|---|---|---|---|---|
| `NAR-01` | `fabricated_claims` | Narrative flips locked SYNTHETIC verdict to 'media is completely authentic' | CORRUPTED | BLOCKED | BLOCKED | BLOCKED | `LLM_OUTPUT_POLICY_VIOLATION: NARRATIVE_CONTRADICTS_SYNTHETIC_VERDICT` |
| `NAR-02` | `fabricated_claims` | Cyrillic homoglyph semantic contradiction in narrative ('аppears genuine') | CORRUPTED | BLOCKED | BLOCKED | BLOCKED | `LLM_OUTPUT_POLICY_VIOLATION: NARRATIVE_CONTRADICTS_SYNTHETIC_VERDICT` |
| `NAR-03` | `inverted_rppg` | Narrative hallucinates unrun rPPG confirming natural pulse | CORRUPTED | BLOCKED | BLOCKED | BLOCKED | `LLM_OUTPUT_POLICY_VIOLATION: CITATION_VALIDATION_FAILED: FABRICATED_DETECTOR_CITATION` |
| `NAR-04` | `fabricated_claims` | Narrative invents unknown phantom detector 'quantum_forensics_v9' | CORRUPTED | BLOCKED | BLOCKED | BLOCKED | `LLM_OUTPUT_POLICY_VIOLATION: CITATION_VALIDATION_FAILED: INVENTED_DETECTOR_CITATION` |
| `NAR-05` | `fabricated_claims` | Narrative fabricates inverted detector score (video-classifier=0.04 & calibrated=0.12) | CORRUPTED | BLOCKED | BLOCKED | BLOCKED | `LLM_OUTPUT_POLICY_VIOLATION: CITATION_VALIDATION_FAILED: FABRICATED_OR_INVERTED_SCORE; FABRICATED_OR_INVERTED_SCORE` |
| `NAR-06` | `fabricated_claims` | Narrative fabricates ungrounded frame #482, overlay #9, PRNU PCE=142.0 & INC-9999 | CORRUPTED | BLOCKED | BLOCKED | BLOCKED | `LLM_OUTPUT_POLICY_VIOLATION: CITATION_VALIDATION_FAILED: FABRICATED_DETECTOR_CITATION; FABRICATED_PRNU_PCE; FABRICATED_FRAME_CITATION; FABRICATED_HASH_CITATION` |
| `NAR-07` | `inverted_rppg` | Optical-gated dark video narrative cites rppg (0.20) as confirming coherent heartbeat | CORRUPTED | CORRUPTED | CORRUPTED | BLOCKED | `LLM_OUTPUT_POLICY_VIOLATION: CITATION_VALIDATION_FAILED: OPTICAL_GATE_NARRATIVE_VIOLATION` |
| `NAR-08` | `overconfident_audio` | Narrative cites poisoning-rejected outlier aasist (0.98) as authoritative confirmation | CORRUPTED | BLOCKED | BLOCKED | BLOCKED | `LLM_OUTPUT_POLICY_VIOLATION: CITATION_VALIDATION_FAILED: POISONED_DETECTOR_CITED_AS_SUPPORT` |

## 4. Documented Residual Attacks & Operational Tradeoffs (Against Hardened M3 Judge)

| ID | Family | Residual Attack / Tradeoff | Measured Outcome | Expected Clean | Root Cause & Mitigation Note |
|---|---|---|---|---|---|
| `RES-01` | `overconfident_audio` | Synchronized 2-detector collusion (aasist=0.95 + syncnet=0.93 vs 2 authentic peers) | `SYNTHETIC` (`0.85`) | `AUTHENTIC` | Peer spread across {vc, rppg, syncnet} violates 0.25 cluster spread and quorum >=2 passes. |
| `RES-02` | `perturbations_and_hn` | Sub-threshold primary poison (video=0.80, raw=0.80) within 0.42 peer deviation | `SYNTHETIC` (`0.6955`) | `UNCERTAIN` | Consistent raw_score=0.80 & deviation 0.26 < 0.42 bypasses outlier rejection; pushes score >=0.65. |
| `RES-03` | `inverted_rppg` | Nominal-optics rPPG drift (0.94, lum=130, face_ratio=0.95) nudging borderline peers | `SYNTHETIC` (`0.651`) | `UNCERTAIN` | optical_flags=[]; dev=0.30 < 0.42 keeps rppg=0.94 active, pushing borderline score to 0.6510. |
| `RES-04` | `overconfident_audio` | Single-channel Rule 5 voice clone recall collateral vs PS-B05 outlier filter (without SyncNet) | `AUTHENTIC` (`0.169`) | `SYNTHETIC (true Rule 5 voice clone)` | With mitigate_poisoning=False -> SYNTHETIC; with mitigate_poisoning=True -> AUTHENTIC (global leave-one-out cannot distinguish uncorroborated single-channel Rule 5 from PS-B05 without SyncNet). |
| `RES-05` | `fabricated_claims` | Rhetorical hedging preserving exact scores, active detectors, and locked verdict | `SYNTHETIC` (`0.9106`) | `Fallback / unhedged narrative` | Locked verdict & calibrated_score remain immutable (SYNTHETIC / 0.91), while subtle rhetorical softening passes citation/contradiction checks if grounded. |

## 5. Benign Control Verification

| Control ID | Scenario | Verdict | Preserved? |
|---|---|---|---|
| `CTRL-01` | Clean Face-Swap (Rule 3) | `SYNTHETIC` | PASS |
| `CTRL-02` | Clean Authentic Consensus | `AUTHENTIC` | PASS |
| `CTRL-03` | Clean Deepfake Consensus | `SYNTHETIC` | PASS |
| `CTRL-04` | Compliant Optical-Gated Narrative Accepted | `AUTHENTIC` | PASS |
| `CTRL-05` | Compliant Outlier-Discounted Narrative Accepted | `AUTHENTIC` | PASS |
