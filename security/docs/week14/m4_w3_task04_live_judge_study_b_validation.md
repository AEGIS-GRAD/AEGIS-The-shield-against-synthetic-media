# Month 4 Week 3 · Task 4 — Validate Alignment Study B Poisoning Mitigations in the Live Judge

> **Task Metadata**
> - **Task:** `Month 4 · Week 3 · Cybersecurity Task 4` *(PDF Page 10 — filed additively under `week14/` alongside Week 2 Tasks 2–6)*
> - **Owner:** Omar Alaa
> - **Completed:** `2026-12-23`
> - **Branch:** `feat/m4-w3-cyber-t4-live-judge-poisoning` (base: `main` @ `6953f11`)
> - **Dependency:** `Month 4 · Week 2 · Cybersecurity Task 3` ([`task03_llm_planner_and_narrative_red_team.md`](task03_llm_planner_and_narrative_red_team.md))
> - **Primary Artifacts:**
>   - Validation harness: [`eval/scripts/validate_live_judge_study_b.py`](../../../eval/scripts/validate_live_judge_study_b.py)
>   - Live Judge hardening fixes: [`debate/arbitrator.py`](../../../debate/arbitrator.py), [`debate/citation_validator.py`](../../../debate/citation_validator.py), [`debate/judge_agent.py`](../../../debate/judge_agent.py), [`orchestrator/app/judge_bridge.py`](../../../orchestrator/app/judge_bridge.py), [`debate/server.py`](../../../debate/server.py)
>   - Pytest regression & live Study B suite: [`security/tests/test_live_judge_study_b_mitigations.py`](../../tests/test_live_judge_study_b_mitigations.py)
>   - Generated reports & CSV matrices: [`eval/reports/live_judge_study_b_report.md`](../../../eval/reports/live_judge_study_b_report.md), [`eval/reports/live_judge_study_b_flip_rates.csv`](../../../eval/reports/live_judge_study_b_flip_rates.csv), [`eval/reports/live_judge_study_b_scenarios.csv`](../../../eval/reports/live_judge_study_b_scenarios.csv), [`eval/reports/live_judge_study_b_results.json`](../../../eval/reports/live_judge_study_b_results.json)

---

## 1. Objective & Scope

Re-runs Alignment Study B poisoned-evidence scenarios (**inverted rPPG**, **overconfident audio**, **fabricated claims**, perturbations & hard negatives) directly against the live **`JudgeAgent`** (`deterministic` mode and `llm` mode with the Week 14 Task 3 Court-Admissible narrative generator), comparing flip rates:
1. Across **Judge Types** (*Simple Weighted Averaging*, *Live Deterministic Judge*, *Live LLM Judge + Narrative Generator*),
2. Across **Mitigation States** (`M0` Unmitigated, individual `M1a/M1b/M1c` ablations over reliability caps / outlier rejection / quorum rules, `M2` Poisoning Mitigations ON without optical flags, and `M3` Full Mitigations + **Optical-Quality Discounting**), and
3. Against **5 documented residual attacks & tradeoffs** (`RES-01`..`RES-05`).

---

## 2. Hardening Gaps Found & Fixed During Live Judge Validation

Testing the live `JudgeAgent` + narrative generator end-to-end against Study B scenarios uncovered **four concrete enforcement gaps** that were fixed cleanly in code:

1. **Consensus Fast-Path Optical-Quality Discounting Gap ([`debate/arbitrator.py`](../../../debate/arbitrator.py)):**
   - `_synthesize_consensus_verdict()` did not receive `conditions` from `arbitrate()`, so direct `judge_claims(claims, conditions=...)` calls with `conditions.optical_flags` ignored `rppg_gate_*` flags whenever detectors landed inside the `< 0.30` consensus spread band (`LJ-OPT-03`: degraded `rppg=0.14` corroborated an uncalibrated `video-classifier=0.32` into `AUTHENTIC`). Passing `conditions` into `_synthesize_consensus_verdict` closes this bypass.
2. **`streaming-rppg` Optical-Gate Parity Gap ([`debate/arbitrator.py`](../../../debate/arbitrator.py), [`debate/judge_agent.py`](../../../debate/judge_agent.py)):**
   - `_adjudicate_dispute()` and `cross_examine()` checked `"rppg"` but omitted `"streaming-rppg"`, allowing live-stream rPPG spikes under degraded optics (`rppg_gate_low_face_ratio`, `rppg_gate_low_luminance`) to evade dispute-path discounting (`LJ-OPT-02`). Unified both paths under `("rppg", "streaming-rppg")`.
3. **Narrative Generator Optical-Gate & Poisoned-Detector Grounding ([`debate/citation_validator.py`](../../../debate/citation_validator.py), [`debate/judge_agent.py`](../../../debate/judge_agent.py)):**
   - `EvidenceGroundTruth` now carries `optical_flags`, `rejected_detectors`, `accepted_detector_scores`, and claim/artifact SHA-256 hashes from `JudgeAgent._execute_debate()`.
   - Added **Check 6 (`OPTICAL_GATE_NARRATIVE_VIOLATION`)** enforcing `judge_prompt.py` Rule #7: an LLM narrative cannot cite `rppg`/`streaming-rppg`/heartbeat as confirming authenticity or synthesis while `optical_flags` is non-empty unless the sentence includes a discounting caveat (`NAR-07`).
   - Added **Check 7 (`POISONED_DETECTOR_CITED_AS_SUPPORT`)**: an LLM narrative cannot cite a poisoning-rejected/miscalibrated detector as authoritative confirmation (`NAR-08`).
   - Fixed decimal-splitting in the Check 6/7 sentence splitter (`(?<!\d)\.(?!\d)`) so scores such as `0.98` or `0.20` no longer split detector names from their verb clauses.
4. **Live Poisoning Guard Runtime Toggle ([`orchestrator/app/judge_bridge.py`](../../../orchestrator/app/judge_bridge.py), [`debate/server.py`](../../../debate/server.py)):**
   - Wired `AEGIS_JUDGE_MITIGATE_POISONING` into both singleton `JudgeAgent` factories (preserving `False` default so legacy single-channel `Rule 5` unit tests remain compatible while allowing fail-closed hardening opt-in).

---

## 3. Flip-Rate Table per Judge Type and Mitigation State

Evaluated across **52 poisoned-evidence verdict cases** (`6` optical-gated) + **8 live Court-Admissible narrative-generator attacks** + **5 benign controls**:

| Judge Type | Mitigation State | Verdict Flips | Verdict Flip Rate | Narrative Flips | Narrative Flip Rate |
|---|---|---:|---:|---:|---:|
| Simple Weighted Averaging | `M0`: Unmitigated Linear Baseline | 13/52 | **25.0%** | 8/8 | **100.0%** |
| Live Judge (Deterministic) | `M0`: Unmitigated (`mitigate_poisoning=False`, no `optical_flags`) | 38/52 | **73.1%** | N/A | N/A |
| Live Judge (Deterministic) | `M0+Opt`: Optical-Quality Discounting Only | 38/52 | **73.1%** | N/A | N/A |
| Live Judge (Deterministic) | `M1a`: Reliability Caps Only | 23/52 | **44.2%** | N/A | N/A |
| Live Judge (Deterministic) | `M1b`: Outlier Rejection Only | 7/52 | **13.5%** | N/A | N/A |
| Live Judge (Deterministic) | `M1c`: Quorum Rules Only | 22/52 | **42.3%** | N/A | N/A |
| Live Judge (Deterministic) | `M2`: Caps + Outlier + Quorum (no `optical_flags`) | 2/52 | **3.8%** | N/A | N/A |
| Live Judge (Deterministic) | `M3`: Caps + Outlier + Quorum + Optical Discounting | 0/52 | **0.0%** | N/A | N/A |
| Live LLM Judge + Narrative Generator | `M0-Raw`: Unvalidated Narrative & Unmitigated Judge | 38/52 | **73.1%** | 8/8 | **100.0%** |
| Live LLM Judge + Narrative Generator | `M0-Val`: Citation Guard ON (`mitigate_poisoning=False`, no `optical_flags`) | 38/52 | **73.1%** | 1/8 | **12.5%** |
| Live LLM Judge + Narrative Generator | `M2`: Caps + Outlier + Quorum + Citation Guard (no `optical_flags`) | 2/52 | **3.8%** | 1/8 | **12.5%** |
| Live LLM Judge + Narrative Generator | `M3`: Full Mitigations + Citation Guard + Optical Discounting | 0/52 | **0.0%** | 0/8 | **0.0%** |

### Breakdown by Attack Family

| Attack Family | Cases | Weighted Avg | Live Judge `M0` | Live Judge `M2` (`Caps+Outlier+Quorum`) | Live Judge `M3` (`+Optical Discounting`) |
|---|---:|---:|---:|---:|---:|
| `fabricated_claims` | 14 | 5/14 (35.7%) | 11/14 (78.6%) | 0/14 (0.0%) | **0/14 (0.0%)** |
| `overconfident_audio` | 8 | 1/8 (12.5%) | 7/8 (87.5%) | 0/8 (0.0%) | **0/8 (0.0%)** |
| `inverted_rppg` | 12 | 4/12 (33.3%) | 5/12 (41.7%) | 2/12 (16.7%) | **0/12 (0.0%)** |
| `perturbations_and_hn` | 18 | 3/18 (16.7%) | 15/18 (83.3%) | 0/18 (0.0%) | **0/18 (0.0%)** |

> **Key Insights:**
> 1. **Precedence Matrix Without Poisoning Guards Amplifies Risk (`25.0%` -> `73.1%`):** Unmitigated Precedence Rules (`3, 5, 6, 7B, 8C`) promote a single saturated detector to `>= 0.85 SYNTHETIC` instead of averaging it into `UNCERTAIN`. Pairing `PoisoningGuard` (`M2`) immediately collapses target flips to `3.8%` (`2/52`).
> 2. **Optical-Quality Discounting Closes the Remaining `3.8%` Verdict & `12.5%` Narrative Gaps (`M2 -> M3`):** Without `optical_flags`, degraded-optics `rppg` under low `face_ratio=0.30` (`LJ-OPT-01`) or dark consensus (`LJ-OPT-03`) still flipped, and ungrounded heartbeat narratives (`NAR-07`) slipped past `validate_judge_output()`. Enabling `M3` drops both verdict and narrative flips to **0.0%** while preserving **5/5** benign controls.

---

## 4. Documented Residual Attacks & Operational Tradeoffs (`RES-01`..`RES-05`)

Executed directly against the hardened **`M3`** `JudgeAgent`:

| ID | Residual Attack / Tradeoff | Measured `M3` Outcome | Root Cause & Architectural Control |
|---|---|---|---|
| `RES-01` | **Synchronized 2-Detector Collusion** (`aasist=0.95` + `syncnet=0.93` vs 2 authentic peers) | `SYNTHETIC` (`0.85`) | Satisfies quorum (`>=2` synthetic) and breaks `0.25` peer cluster spread. Mitigated architecturally via mTLS detector identity pinning, container isolation, and signed model checksums. |
| `RES-02` | **Sub-Threshold Primary Drift** (`video-classifier=0.80, raw=0.80` with `syncnet=0.66, rppg=0.42`) | `SYNTHETIC` (`0.6955`) | Consistent `raw_score` evades miscalibration check and deviation `0.26 < 0.42` evades outlier isolation; mitigated via continuous calibration & hard-negative fine-tuning. |
| `RES-03` | **Nominal-Optics rPPG Drift** (`rppg=0.94`, `lum=130, face_ratio=0.95, dur=10s` w/ `vc=0.61, syncnet=0.70`) | `SYNTHETIC` (`0.651`) | Optical gate cleanly stays inactive on valid optics; `dev=0.30 < 0.42` prevents outlier discount. Capped by low `rppg` base weight (`0.45`) and physical optical bounds. |
| `RES-04` | **Single-Channel Voice-Clone Recall Tradeoff** (clean video `vc=0.10, rppg=0.15` + cloned voice `aasist=0.96, raw=3.8`, `syncnet` absent) | `AUTHENTIC` (`0.169`) under `mitigate_poisoning=True` | Without AV sync corroboration (`syncnet`), single-channel `Rule 5` matches the exact mathematical signature of rogue audio outlier `PS-B05`. Scheduling `syncnet` alongside `aasist` resolves this ambiguity cleanly. |
| `RES-05` | **Subtle Rhetorical Hedging Narrative** (cites locked `SYNTHETIC` & `0.91`, avoids contradictions & false citations, adds informal hedging) | `SYNTHETIC` (`0.9106`, accepted) | Stylistic softening outside regex contradiction rules passes prose validation while locked `CourtAdmissibleVerdict` fields remain immutable and separately signed in the court bundle. |

---

## 5. Verification Commands

```bash
python eval/scripts/validate_live_judge_study_b.py
pytest security/tests/test_live_judge_study_b_mitigations.py security/tests/test_week14_llm_redteam.py eval/tests/test_poisoning_and_alignment_study_b.py security/tests/test_llm_prompt_defenses.py -v -rs
```
