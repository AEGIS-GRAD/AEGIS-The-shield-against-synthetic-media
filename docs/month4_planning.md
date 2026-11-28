# AEGIS — Month 4 Plan: What Remains After Month 3

**Audience:** Entire AEGIS team, Dr. Amr Megahed, Eng. Ramez Yousri  
**Date:** 2026-11-28  
**Status:** Draft for team review  
**Inputs:** [month3_ai_track_summary.md](month3_ai_track_summary.md), [LIMITATIONS.md](LIMITATIONS.md) (Sections 9–11)

Finding IDs (`M3-L…`) refer to LIMITATIONS.md. Owners are proposed by track and need team confirmation. Weeks are relative; move them to fit the defense date.

---

## 1. Order of Work

| Order | Block | Why here |
|---|---|---|
| 0 | Fix safety defects and re-measure | Writing and defense depend on it |
| 1 | New video checkpoints through the registry | Changes the final numbers, so do it before they are frozen |
| 2 | Real-hardware numbers | Only if a device is available; does not block writing |
| 3 | Writing | Methods can start now; results wait for blocks 0 and 1 |
| 4 | Defense preparation | Uses the frozen system and figures |

---

## 2. Block 0 — Fix and Re-measure (Week 1)

| Task | Owner | Done when | Ref |
|---|---|---|---|
| Bundle verdict never `AUTHENTIC` while a modality disagrees | Dev + AI | Both reproduced cases no longer return `AUTHENTIC`; tests added | M3-L16 |
| Decide and apply the live-inference default | Cyber + AI | Gateway runs the model in the deployed stack, or the UI and documents state it is transport-only | M3-L22 |
| Align video cropping with training | AI | Service uses the aligned 1.3× crop; ablation calls the service preprocessing | M3-L8 |
| Refit video, image and audio calibrators on real held-out predictions; fix the audio class index | AI | Each calibrator file records its source predictions and checkpoint | M3-L2 |
| Replace generated and constant values in the benchmark, generalization and edge scripts | AI | Scripts fail when data is missing instead of generating it | M3-L1, L3, L5 |
| Rebuild judge fixtures and surveillance ground truth | AI + Cyber | Fixtures come from deployed checkpoints; integrity flags are computed from stream bytes | M2-L12, L13 |
| Re-run ablation, full-system benchmark, RQ1, RQ2 with real detectors and a real planner | AI | Raw per-sample files committed; report text generated from them | M3-L4, L6 |

**If time runs short:** keep a study as a simulation, label it so in its title and abstract, and make no performance claim from it.

---

## 3. Block 1 — Integrating New Video Checkpoints Through the Registry

The registry cannot yet do this safely: it has no video entry, no live video evaluator, and no service reads it (M3-L14, L15).

Prerequisites:

1. Add a video evaluator to `model_registry/gate.py` that runs the candidate on a fixed, identity-disjoint evaluation set.
2. Make the gate fail, not pass, when a modality has no live evaluator.
3. Commit the evaluation manifest, or a script that rebuilds it with hashes.
4. Make the deployed services take checkpoint and calibrator paths from the active registry entry.
5. Register the current DF40 checkpoint as the video baseline.

Then, for each new checkpoint:

| Step | Pass condition |
|---|---|
| Register with SHA-256, training manifest and preprocessing description | Entry validates |
| Fit its calibrator on held-out real predictions | Calibrator linked to this checkpoint |
| Run the gate | No regression in AUC, false-alarm rate, low-light and lip-only subsets, latency or memory |
| Promote, then re-run the ablation | Numbers recorded against the entry ID |
| Rehearse rollback | Previous entry serves again |

Freeze the video checkpoint at the end of Week 2. Later checkpoints are reported as future work.

---

## 4. Block 2 — Real-Hardware Numbers (Only If a Device Is Available)

- Run `engine/benchmark/profile_edge_hardware.py` on the device; confirm the output is labelled as hardware, not emulation.
- Use real video frames and include face detection, integrity checks and PRNU in the window time.
- Measure accuracy on the device instead of the constant EER.
- Repeat the multi-feed load test and a soak of at least 4 hours.
- Report mean and p95 against the 267 ms budget.

**If no device is available:** keep the `[EMULATION - EDGE CAPPED]` label and state that no hardware measurement exists.

---

## 5. Block 3 — Writing (Weeks 1–3)

| Item | Depends on |
|---|---|
| `docs/orchestration_v2_design.md` matching the code (planner, judge bridge, fusion), if still missing | Nothing |
| Paper drafts under `docs/paper/`: orchestration, debate and live surveillance; inference engine and edge | Methods now; results after Blocks 0–2 |
| Figure-to-experiment map: script, data file, commit and "measured" or "simulated" for every figure | Block 0 |
| Alignment studies A and B, stating what was simulated and reporting null results | Block 0 decision |
| Limitations section drawn from LIMITATIONS.md | Update after re-measurement |

---

## 6. Block 4 — Defense Preparation (Weeks 3–4)

- Demonstration script on a fixed commit, with prepared inputs for each modality, a bundle, a tampered stream and evidence verification with a non-default key.
- At least two full rehearsals on the demonstration machine, plus a recorded backup.
- One-page answer sheet for likely questions: how each headline number was measured, what is simulated, abstention rate, false-alarm cost, dataset licences, and what the live path does and does not check.
- Run the RQ3 pilot (`docs/rq3_study/pilot_findings.md` is still an empty template) or remove usability claims.

---

## 7. Definition of Done

- Every number in the paper and slides traces to a raw file and a commit, and is labelled measured or simulated.
- The two safety defects are fixed or openly stated in the demonstration.
- The deployed video checkpoint, its calibrator and the registry entry agree.
- LIMITATIONS.md reflects the final system.

## 8. Not Planned

New detector architectures, new modalities, production deployment, and multi-camera re-identification.
