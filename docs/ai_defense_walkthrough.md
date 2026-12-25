# AEGIS AI Interactive Defense Walkthrough Script (10 Minutes)

**Target Duration:** `10:00` (with built-in `±45 s` buffer for examiner questions)  
**Frozen Model Baseline:** `m4-w4-model-freeze-v1.1` ([`docs/MODEL_FREEZE_STATEMENT.md`](MODEL_FREEZE_STATEMENT.md))  
**Rehearsal Runner:** [`scripts/run_ai_defense_walkthrough.py`](../scripts/run_ai_defense_walkthrough.py)  
**Latest Rehearsal Proof:** [`eval/reports/ai_defense_walkthrough_rehearsal.md`](../eval/reports/ai_defense_walkthrough_rehearsal.md) (`CUDA`, Case 1 total `4.09 s`, Case 2 `5.03 ms`, fallback load `30.24 ms`)

---

## 1. Pre-Staged Inputs & Integrity Manifest (`demo/defense_walkthrough/manifest.json`)

Every demo file is pre-staged locally and pinned by SHA-256 so the walkthrough runs identically with or without external internet/LLM access:

| Artifact | Path | Purpose | SHA-256 (16-hex) |
| :--- | :--- | :--- | :--- |
| **Case 1 Video (Real FaceSwap)** | `demo/defense_walkthrough/inputs/case1_faceswap_synthetic.mp4` | Clear manipulated case (`raw=0.9940`, `cal=0.9990`, `peak=0.9990` @ frame 9) | `0c4b1c5a077b87b2` |
| **Case 1 Grad-CAM Overlay** | `demo/defense_walkthrough/case1_gradcam_overlay.png` | Real EfficientNet-B0 (`v2.1`) Grad-CAM spatial attention overlay on peak frame 9 | `191e04efb1251402` |
| **Signed Court Bundle** | `tools/evidence_verifier/court_demo/bundles/genuine_video.zip` | Signed Ed25519 + RFC 3161 TSA + HMAC court bundle verified offline via `aegis_verify.py` | `0ef25d5218591df5` |
| **Fallback Snapshot (Case 1)** | `demo/defense_walkthrough/fallback_snapshots/case1_snapshot.json` | Verified real-run output if a live container exceeds the `8.0 s` latency budget | Verified in `manifest.json` |
| **Fallback Snapshot (Case 2)** | `demo/defense_walkthrough/fallback_snapshots/case2_snapshot.json` | Verified Task 4 edge-case escalations (`EC-01`, `EC-05`, `EC-07`) | Verified in `manifest.json` |

### Pre-Flight Checklist (5 Minutes Before Defense)
1. Confirm GPU stack or offline runner works:
   ```powershell
   & "D:\Gpu-shit\nasa\Scripts\python.exe" scripts/run_ai_defense_walkthrough.py --mode rehearsal --slow-threshold-s 8.0
   ```
2. Open 3 browser tabs (if running Docker UI) + 1 terminal:
   - Tab 1: `http://localhost:3000/analyze` (Case 1 upload & live report)
   - Tab 2: `http://localhost:3000/study?facilitator=1` (optional RQ3 Evidence vs Single-Score comparison)
   - Tab 3: `demo/defense_walkthrough/case1_gradcam_overlay.png` (ready for instant zoom-in)
   - Terminal: `d:\DeepFake_Grad` ready for offline bundle verification & Case 2 escalation demo.

---

## 2. Minute-by-Minute 10:00 Defense Script

| Time | Segment | Screen / Action | Talking Points & Key Proof |
| :--- | :--- | :--- | :--- |
| **0:00 – 0:45** | **Opening & Frozen Baseline** | Show [`docs/MODEL_FREEZE_STATEMENT.md`](MODEL_FREEZE_STATEMENT.md) | *"Every number in this demo comes from our frozen `m4-w4-model-freeze-v1.1` registry—SHA-256 pinned weights and real held-out v2.x calibrators, locked behind a fail-closed Promotion Gate. Over the next nine minutes I will walk through one clear manipulated video end-to-end, then intentionally try to break the system with hard edge cases so you can see how AEGIS escalates honestly to `UNCERTAIN`."* |
| **0:45 – 2:15** | **Case 1A: Two-Stage Orchestration** | Submit `case1_faceswap_synthetic.mp4` on `/analyze` (or show `two_stage_plan` in runner output) | *"Rather than blindly running every heavy detector on every file, our orchestrator reads validated capability manifests (`capability_manifests/*.json`) and filters ineligible detectors deterministically (`eligibility.py`). Stage 1 dispatches cheap primary screening (`video-classifier`); only when confidence is uncertain, high-stakes, or needs cross-modal corroboration does Stage 2 invoke secondary detectors (`rppg`, `syncnet`, `aasist`)."* |
| **2:15 – 3:30** | **Case 1B: rPPG Optical Gating** | Point to `rppg_gate` metadata (`duration`, `mean_luminance`, `face_ratio`) | *"In Month 3 we found rPPG failed on 27 of 60 ablation clips because it ran on dark, short, or no-face videos. Our deterministic optical gate (`orchestrator/app/rppg_gate.py`) now enforces `luminance >= 40`, `face_ratio >= 0.5`, and `duration >= 3.0 s` before dispatching rPPG. Here Case 1 passes the optical gate, so rPPG runs cleanly; in Case 2 we'll watch this exact gate block a dark clip."* |
| **3:30 – 5:00** | **Case 1C: Frozen Classifier + Grad-CAM Evidence** | Open the **Grad-CAM Scrubber** on `/reports/<id>` (or `demo/defense_walkthrough/case1_gradcam_overlay.png`) | *"Our hard-negative fine-tuned EfficientNet-B0 (`video-classifier@2.1.0-hardneg-finetuned`) scores all 12 sampled face crops with 1.3× DF40-aligned parity preprocessing (`raw=0.9940`, temperature-calibrated `0.9990`, peak frame 9 = `0.9990`). Grad-CAM localizes the manipulation boundary directly onto the facial swap region rather than returning an opaque black-box score."* |
| **5:00 – 6:30** | **Case 1D: 3-Round Judge Debate, Grounded Narrative & Court Bundle** | Expand **Judge Debate** + **Forensic Narrative** in report; then run offline verifier in terminal:<br>`python tools/evidence_verifier/aegis_verify.py tools/evidence_verifier/court_demo/bundles/genuine_video.zip --trusted-keys tools/evidence_verifier/court_demo/trust/trusted_keys.json --tsa-cert tools/evidence_verifier/court_demo/trust/tsa.crt --verbose` | *"The Judge runs 3 structured rounds: Claim Collection, Cross-Examination (including dubbing checks on SyncNet), and Final Adjudication (`SYNTHETIC`, calibrated score `0.8990`, `P1_CRITICAL`). Every sentence in the forensic narrative cites an explicit claim or verdict ID validated by `citation_validator.py`—zero hallucinated detectors. Finally, our zero-dependency offline verifier confirms all 14 SHA-256 hashes, HMAC signature, Ed25519 node seal, and RFC 3161 trusted timestamp in ~0.24 s."* |
| **6:30 – 8:15** | **Case 2A: Deliberately Hard Case — Low-Light Optical Gating (`EC-01`)** | Run `Case 2` output (`EC-01_low_light_rppg_gate`) from `scripts/run_ai_defense_walkthrough.py` or [`eval/reports/final_edge_case_matrix.md`](../eval/reports/final_edge_case_matrix.md) | *"Now let's try to trick AEGIS into over-claiming. On `EC-01` (mean luminance = 20, borderline visual score `0.50`), `rppg_gate_low_luminance` immediately marks rPPG `not_applicable`. Crucially, the Judge never treats a skipped rPPG as an authentic heartbeat—it logs the optical coverage gap and escalates to `INTEGRITY_UNKNOWN` (`score=0.50`)."* |
| **8:15 – 9:30** | **Case 2B: Escalation to `UNCERTAIN` — OOD Technical Text (`EC-05`) & Conflicting Bundle (`EC-07`)** | Show `EC-05` and `EC-07` verdicts in runner / Task 4 matrix | *"Two more known failure modes from our Limitations audit: first, on `EC-05` (code/technical human text where Desklib over-fires at `0.81`), Judge Rule 8d catches the OOD + stylometry divergence and abstains as `UNCERTAIN` (`0.6202`). Second, on `EC-07` (a multi-file bundle with authentic image `0.10`, authentic text `0.12`, and cloned audio `0.91`), flag-dominant bundle fusion refuses to average away the cloned voice—it escalates to `UNCERTAIN` (`0.91`) and explicitly names `audio` as the driver."* |
| **9:30 – 10:00** | **Wrap-Up & Q&A Handoff** | Summary slide / [`docs/LIMITATIONS.md`](LIMITATIONS.md) | *"To summarize: frozen reproducible weights, two-stage cost-aware orchestration, optical gating, Grad-CAM + cited Judge narratives, cryptographic court bundles, and honest abstention when optics or modalities conflict. Happy to take questions."* |

---

## 3. Slow-Model & Live-Failure Fallback Branches

Never let a slow GPU container, rate-limited API, or Wi-Fi drop stall the 10-minute clock. Trigger the corresponding branch immediately when the threshold is crossed:

| Trigger Condition | Fallback Branch | Exact Action (< 5 seconds to switch) | What to Say Honestly to the Committee |
| :--- | :--- | :--- | :--- |
| **Branch A: Live model inference > `8.0 s`** (e.g., cold container load or CPU contention) | **Pre-Staged Snapshot + Real Grad-CAM** | Run `python scripts/run_ai_defense_walkthrough.py --mode fallback-only` (loads verified real-run snapshots in `~30 ms`) and switch to Tab 3 (`case1_gradcam_overlay.png`). | *"This container is cold-starting past our 8-second demo budget; I am switching to the SHA-256-verified snapshot recorded from the exact same frozen `v2.1` checkpoint during pre-flight rehearsal."* |
| **Branch B: External LLM Planner / Judge API timeout or 429 rate-limit** | **Deterministic Rule-Engine Fallback** | Built into `orchestrator/app/planner.py` (`rules.py` fallback) and `JudgeAgent(mode="deterministic")`; zero manual change needed (`llm_fallback_used=true` is logged honestly). | *"Notice our deterministic fallback engaged automatically when the external LLM timed out—AEGIS is fail-closed and never drops a verdict or hallucinates an unverified narrative."* |
| **Branch C: Docker Desktop unavailable / no GPU on defense podium laptop** | **Self-Contained Offline CLI Rehearsal** | Run `python scripts/run_ai_defense_walkthrough.py --mode fallback-only` + `python eval/scripts/run_final_edge_case_verification.py` + `aegis_verify.py` (all pure local Python, zero Docker required). | *"We pre-staged the full offline verification path—including the zero-dependency court bundle verifier—so the entire forensic chain can be audited air-gapped."* |

---

## 4. Recorded Rehearsal Summary (Executed Once on Local RTX 4060 CUDA)

- **Command Rehearsed:** `& "D:\Gpu-shit\nasa\Scripts\python.exe" scripts/run_ai_defense_walkthrough.py --mode rehearsal --slow-threshold-s 8.0`
- **Total Compute Time (Case 1 + Case 2 + Offline Bundle Verify + Fallback Check):** **`4.13 s`** (leaving > 9 minutes 55 seconds of pure explanation/interaction time inside the 10:00 budget).
- **All Assertions Verified:** Case 1 `SYNTHETIC` (`raw=0.9940`, `cal=0.9990`, real Grad-CAM PNG generated, court bundle `VERIFIED`), Case 2A `INTEGRITY_UNKNOWN` (`rppg_gate_low_luminance`), Case 2B `UNCERTAIN` (Rule 8d), Case 2C `UNCERTAIN` (`drivers=['audio']`), Fallback load `30.24 ms`.
