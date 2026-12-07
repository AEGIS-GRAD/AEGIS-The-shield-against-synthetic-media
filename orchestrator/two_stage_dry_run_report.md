# Two-Stage Planner: 20-Sample Dry Run (Month 4, Task 4)

> **Status: DRY RUN, routing logic only.** Tier-1 scores are *replayed* from the recorded 60-clip ablation (`multimodal_ablation_results.csv`); no detector or LLM was executed. Those scores predate the M3-L8 crop alignment and use calibrators not yet refit on real held-out data, so the rate below describes this score distribution, **not** the deployed system. Do not quote it as a result until re-run after the Month 4 re-measure.

- Score source: `vc_cal / aasist_cal (calibrated)`
- Band: [0.35, 0.65] inclusive; conflict = opposite sides of 0.5 with gap >= 0.3
- Decisions: `mode=rule_based` (the floor; the LLM planner can only escalate *more*)
- Sample: 20 clips, stratified by condition, deterministic (`two_stage_dry_run.csv`)

## Escalation rate

**6/20 (30%) of the 20 sampled clips escalate to Tier-2.** On all 60 recorded clips: 24/60 (40%).

| Condition | Escalated |
|---|---|
| dubbed_audio | 2/5 (40%) |
| low_light | 2/5 (40%) |
| no_face | 2/5 (40%) |
| nominal | 0/5 (0%) |

| Reason | Clips |
|---|---|
| `confident_skip_synthetic` | 10 |
| `conflict` | 6 |
| `confident_skip_authentic` | 4 |

## Confident skips: were they right?

14 clips skip Tier-2. Against the ablation labels, **2 of 14 confident skips would have produced a wrong decisive verdict.**
- `dubbed_synth_05` (dubbed_audio): true SYNTHETIC, Tier-1 score 0.001 -> AUTHENTIC (recorded all-four fusion C8 said: UNCERTAIN)
- `dubbed_synth_14` (dubbed_audio): true SYNTHETIC, Tier-1 score 0.272 -> AUTHENTIC (recorded all-four fusion C8 said: UNCERTAIN)

On all 60 clips: 4 wrong confident skips out of 36 skips.
The recorded all-four fusion (C8) on those 4 clips: {'UNCERTAIN': 3, 'same wrong verdict': 1}. An UNCERTAIN is the safe outcome; a confident-skip replaces it with a confident wrong verdict, which is the risk the two-stage design takes in exchange for the compute it saves.

Escalation here fires only through `conflict`: the recorded calibrated scores are close to 0 or 1, so a disagreement is visible before the combined score can land in the band. The band trigger needs less saturated calibrators to be exercised (see Sensitivity).

## Compute (summed per-detector latency, ablation convention)

| | ms over 20 clips | per clip |
|---|---|---|
| Single stage (video + AASIST + SyncNet + rPPG when valid) | 64126 | 3206 |
| Two stage | 40499 | 2025 |
| Change | -37% | |

Grad-CAM is charged as one extra video-classifier pass per escalated clip (assumption). The single-stage figure omits Grad-CAM, so this comparison is slightly unfavourable to two-stage.

## Sensitivity

Same clips, uncalibrated raw scores: 6/20 (30%) escalate. The rate moves with the calibrator, which is why Month 4 task M3-L2 (refit calibrators on real held-out predictions) must land first.

## Per-clip decisions

| clip | condition | truth | video | AASIST | combined | conflict | escalate | reason | Tier-2 run |
|---|---|---|---|---|---|---|---|---|---|
| dubbed_synth_02 | dubbed_audio | SYNTHETIC | 0.009 | 1.000 | 0.406 | yes | yes | `conflict` | syncnet+rppg+gradcam |
| dubbed_synth_05 | dubbed_audio | SYNTHETIC | 0.002 | 0.000 | 0.001 |  | no | `confident_skip_authentic` | - |
| dubbed_synth_08 | dubbed_audio | SYNTHETIC | 0.820 | 0.999 | 0.892 |  | no | `confident_skip_synthetic` | - |
| dubbed_synth_11 | dubbed_audio | SYNTHETIC | 1.000 | 0.000 | 0.600 | yes | yes | `conflict` | syncnet+rppg+gradcam |
| dubbed_synth_14 | dubbed_audio | SYNTHETIC | 0.453 | 0.000 | 0.272 |  | no | `confident_skip_authentic` | - |
| lowlight_auth_02 | low_light | AUTHENTIC | 1.000 | 0.000 | 0.600 | yes | yes | `conflict` | syncnet+gradcam |
| lowlight_auth_05 | low_light | AUTHENTIC | 1.000 | 0.000 | 0.600 | yes | yes | `conflict` | syncnet+gradcam |
| lowlight_synth_01 | low_light | SYNTHETIC | 1.000 | 0.996 | 0.999 |  | no | `confident_skip_synthetic` | - |
| lowlight_synth_04 | low_light | SYNTHETIC | 1.000 | 1.000 | 1.000 |  | no | `confident_skip_synthetic` | - |
| lowlight_synth_07 | low_light | SYNTHETIC | 1.000 | 1.000 | 1.000 |  | no | `confident_skip_synthetic` | - |
| noface_auth_02 | no_face | AUTHENTIC | 0.500 | 0.000 | 0.300 | yes | yes | `conflict` | syncnet+gradcam |
| noface_auth_04 | no_face | AUTHENTIC | 0.500 | 0.000 | 0.300 | yes | yes | `conflict` | syncnet+gradcam |
| noface_synth_01 | no_face | SYNTHETIC | 0.500 | 1.000 | 0.700 |  | no | `confident_skip_synthetic` | - |
| noface_synth_03 | no_face | SYNTHETIC | 0.500 | 1.000 | 0.700 |  | no | `confident_skip_synthetic` | - |
| noface_synth_05 | no_face | SYNTHETIC | 0.500 | 1.000 | 0.700 |  | no | `confident_skip_synthetic` | - |
| nominal_auth_03 | nominal | AUTHENTIC | 0.038 | 0.000 | 0.023 |  | no | `confident_skip_authentic` | - |
| nominal_auth_07 | nominal | AUTHENTIC | 0.005 | 0.000 | 0.003 |  | no | `confident_skip_authentic` | - |
| nominal_synth_01 | nominal | SYNTHETIC | 0.999 | 1.000 | 1.000 |  | no | `confident_skip_synthetic` | - |
| nominal_synth_05 | nominal | SYNTHETIC | 1.000 | 1.000 | 1.000 |  | no | `confident_skip_synthetic` | - |
| nominal_synth_09 | nominal | SYNTHETIC | 0.999 | 1.000 | 1.000 |  | no | `confident_skip_synthetic` | - |
